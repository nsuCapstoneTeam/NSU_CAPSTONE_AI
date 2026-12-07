"""시연 범위 canonicalText 95개의 실제 MSCLAP Text Embedding 생성과 일회용 DB 검색을 확인하는 기술 검증 도구.

음악적 적합도·매핑 품질은 판단하지 않는다. 새 calibration 공식이나 임계값도 적용하지 않는다.
app 기능(ModelRuntime, RecommendationSearchRequest, CandidateSearch, AudioEmbeddingRepository)을 호출하고,
시간은 Text generator를 감싼 기록용 wrapper로만 나눈다.

필요 조건: 일회용 PostgreSQL(vector extension 생성 완료) DB_* 환경변수, offline model cache, 음원 폴더.
"""

import argparse
import hashlib
import json
import math
import os
import resource
import statistics
import sys
import time
from pathlib import Path

PROTECTED_DB_HOSTS = ('nsuai47-9701-db',)
LOAD_TIMEOUT_SECONDS = 600
COSINE_TOLERANCE = 1e-5
TOP_LIMIT = 100


def music_id(index):
    """tests/matching/test_recommendation_service_msclap_integration.py와 같은 UUIDv7 형식."""
    return f'01890a5d-ac96-774b-8cce-{index:012x}'


def load_canonical(path):
    data = Path(path).read_bytes()
    rows = json.loads(data)
    if not isinstance(rows, list) or not rows:
        raise ValueError('canonical input must be a non-empty list')
    texts = [row['text'] for row in rows]
    if len(set(texts)) != len(texts):
        raise ValueError('canonical input has duplicate text')
    return hashlib.sha256(data).hexdigest(), rows


def max_rss_mib():
    # Linux ru_maxrss 단위는 KiB이다.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


class TimedGenerator:
    """generate 호출 시간과 결과를 기록만 하고 그대로 반환한다."""

    def __init__(self, generator):
        self._generator = generator
        self.calls = []

    def generate(self, text):
        started = time.perf_counter()
        result = self._generator.generate(text)
        self.calls.append((time.perf_counter() - started, result))
        return result


def vector_facts(vector):
    import torch
    tensor = vector.detach().to(torch.float64).reshape(-1)
    return {
        'dimension': int(tensor.numel()),
        'finite': bool(torch.isfinite(tensor).all()),
        'zero_vector': bool((tensor == 0).all()),
        'l2_norm': float(torch.linalg.vector_norm(tensor)),
    }


def independent_cosines(query_vector, stored):
    import torch
    query = query_vector.detach().to(torch.float64).reshape(-1)
    return {music: torch.nn.functional.cosine_similarity(
        query, vector.detach().to(torch.float64).reshape(-1), dim=0).item() for music, vector in stored}


def check_ranking(results, expected, limit=TOP_LIMIT):
    """순위 번호·내림차순·독립 cosine 일치·Top100 경계를 확인한다. 문제 목록을 반환한다."""
    problems = []
    if len(results) != min(len(expected), limit):
        problems.append(f'result_count {len(results)} != {min(len(expected), limit)}')
    if [row.rank for row in results] != list(range(1, len(results) + 1)):
        problems.append('rank_sequence')
    cosines = [row.raw_cosine for row in results]
    if cosines != sorted(cosines, reverse=True):
        problems.append('not_descending')
    mismatched = [row.music_id for row in results
                  if row.music_id not in expected or abs(row.raw_cosine - expected[row.music_id]) > COSINE_TOLERANCE]
    if mismatched:
        problems.append(f'cosine_mismatch {len(mismatched)}')
    best = sorted(expected.values(), reverse=True)[:len(results)]
    if any(abs(a - b) > COSINE_TOLERANCE for a, b in zip(cosines, best)):
        problems.append('top_set_differs_from_independent_order')
    return problems


def summarize(values):
    if not values:
        return None
    ordered = sorted(values)
    return {'n': len(ordered), 'min': ordered[0], 'p50': statistics.median(ordered),
            'p95': ordered[min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)], 'max': ordered[-1]}


def validate_one(text, runtime, pairs, stored_vectors, expected_profile):
    from app.api.schemas.recommendations import RecommendationSearchRequest
    from app.matching.candidate_search import CandidateSearch, CandidateValidationFailed
    from app.repository.embedding_repository import generation_profile_sha256, prepare_text_embedding

    row = {'text': text, 'ascii': text.isascii(), 'characters': len(text), 'problems': []}
    try:
        RecommendationSearchRequest.model_validate(
            {'canonicalText': text, 'candidates': [{'musicId': m, 'audioRevision': r} for m, r in pairs]})
        row['request_schema_valid'] = True
    except Exception as error:  # noqa: BLE001 - 실패 유형을 그대로 기록한다.
        row['request_schema_valid'] = False
        row['problems'].append(f'request_schema: {type(error).__name__}')

    timed = TimedGenerator(runtime.text_generator())
    search = CandidateSearch(timed)
    started = time.perf_counter()
    try:
        results = search.search(text, pairs)
    except Exception as error:  # noqa: BLE001
        row['search_ok'] = False
        row['problems'].append(f'search: {type(error).__name__}: {error}')
        row['max_rss_mib_after'] = max_rss_mib()
        return row
    total = time.perf_counter() - started
    text_seconds, query = timed.calls[0]
    row['search_ok'] = True
    row['timing_seconds'] = {'text_generation': text_seconds, 'after_text_db_and_checks': total - text_seconds,
                             'total': total}
    preprocessing = query.metadata['text_preprocessing']
    row['token_count'] = preprocessing['token_count_including_model_end_marker_and_specials']
    row['token_limit'] = preprocessing['token_limit']
    row.update(vector_facts(query.vector))
    _, profile, _, _ = prepare_text_embedding(query)
    row['text_generation_profile_sha256'] = generation_profile_sha256(profile)
    if row['text_generation_profile_sha256'] != expected_profile:
        row['problems'].append('text_profile_mismatch')
    if not row['finite'] or row['zero_vector']:
        row['problems'].append('invalid_vector')

    expected = independent_cosines(query.vector, stored_vectors)
    row['candidate_count'] = len(pairs)
    row['result_count'] = len(results)
    row['top1'] = {'music_id': results[0].music_id, 'raw_cosine': results[0].raw_cosine} if results else None
    row['last_raw_cosine'] = results[-1].raw_cosine if results else None
    row['problems'].extend(check_ranking(results, expected))

    # 후보 0개는 정상 0건, 저장되지 않은 revision은 전체 실패여야 한다.
    empty = CandidateSearch(runtime.text_generator()).search(text, [])
    row['empty_candidates_result_count'] = len(empty)
    if empty:
        row['problems'].append('empty_candidates_returned_rows')
    try:
        CandidateSearch(runtime.text_generator()).search(text, [pairs[0], (pairs[1][0], 2)])
        row['missing_candidate'] = 'no_error'
        row['problems'].append('missing_candidate_not_rejected')
    except CandidateValidationFailed as error:
        row['missing_candidate'] = [d.status.value for d in error.diagnostics]
    row['max_rss_mib_after'] = max_rss_mib()
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--canonical', required=True)
    parser.add_argument('--audio-dir', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--expected-text-profile', required=True)
    parser.add_argument('--copies', type=int, default=4)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--image', required=True)
    args = parser.parse_args(argv)

    if os.environ.get('DB_HOST') in PROTECTED_DB_HOSTS:
        parser.error('refusing to use a protected database host')

    from app.core.config import ModelRuntimeSettings
    from app.core.database import connect_database
    from app.core.migrations import apply_migrations
    from app.inference.model_runtime import ModelRuntime, ModelState
    from app.repository.embedding_repository import AudioEmbeddingRepository

    canonical_sha, canonical_rows = load_canonical(args.canonical)
    run_started = time.perf_counter()
    runtime = ModelRuntime(ModelRuntimeSettings.from_environment())
    runtime.start()
    deadline = time.monotonic() + LOAD_TIMEOUT_SECONDS
    while runtime.state is ModelState.LOADING and time.monotonic() < deadline:
        time.sleep(0.5)
    if runtime.state is not ModelState.READY:
        raise SystemExit(f'model runtime not ready: {runtime.state}')
    ready_seconds = time.perf_counter() - run_started

    try:
        files = sorted(Path(args.audio_dir).glob('*.wav'))
        audio_generator = runtime.audio_generator()
        audio = []
        for path in files:
            started = time.perf_counter()
            result = audio_generator.generate(path)
            audio.append((path, result, time.perf_counter() - started))
        apply_migrations()
        repository = AudioEmbeddingRepository()
        stored_vectors, pairs, audio_inputs = [], [], []
        with connect_database() as connection:
            for copy in range(args.copies):
                for index, (path, result, _) in enumerate(audio):
                    music = music_id(copy * len(audio) + index)
                    saved = repository.save(connection, music, 1, result)
                    stored_vectors.append((music, result.vector))
                    pairs.append((music, 1))
                    if copy == 0:
                        audio_inputs.append({
                            'file': path.name, 'file_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                            'generation_profile_sha256': saved.generation_profile_sha256})
        audio_seconds = [seconds for _, _, seconds in audio]

        rows = []
        for item in canonical_rows:
            row = validate_one(item['text'], runtime, pairs, stored_vectors, args.expected_text_profile)
            row['conditions'] = {key: item.get(key) for key in ('mood', 'vocal', 'genres', 'event')}
            row['pass'] = not row['problems']
            rows.append(row)
            print(f"{'PASS' if row['pass'] else 'FAIL'} {row['text']!r} {row['problems']}", flush=True)
    finally:
        runtime.shutdown()

    timed_rows = [row for row in rows if 'timing_seconds' in row]
    output = {
        'scope': 'technical validation only; musical fit and mapping quality are not evaluated',
        'commit': args.commit,
        'image': args.image,
        'input': {'path_name': Path(args.canonical).name, 'sha256': canonical_sha, 'rows': len(canonical_rows)},
        'expected_text_generation_profile_sha256': args.expected_text_profile,
        'environment': {key: os.environ.get(key) for key in (
            'HF_HUB_OFFLINE', 'TRANSFORMERS_OFFLINE', 'AI_TORCH_NUM_THREADS')},
        'model_ready_seconds': ready_seconds,
        'audio': {'files': len(audio_inputs), 'copies': args.copies, 'candidates': len(pairs),
                  'audio_generation_profiles': sorted({a['generation_profile_sha256'] for a in audio_inputs}),
                  'generation_seconds': summarize(audio_seconds), 'inputs': audio_inputs},
        'summary': {
            'pass': sum(row['pass'] for row in rows), 'fail': sum(not row['pass'] for row in rows),
            'token_count': summarize([row['token_count'] for row in rows if 'token_count' in row]),
            'l2_norm': summarize([row['l2_norm'] for row in rows if 'l2_norm' in row]),
            'text_profiles': sorted({row['text_generation_profile_sha256'] for row in rows
                                     if 'text_generation_profile_sha256' in row}),
            'timing_seconds': {key: summarize([row['timing_seconds'][key] for row in timed_rows])
                               for key in ('text_generation', 'after_text_db_and_checks', 'total')},
            'process_max_rss_mib': max_rss_mib(),
        },
        'rows': rows,
    }
    Path(args.output).write_text(json.dumps(output, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(json.dumps(output['summary'], indent=2))
    return 0 if output['summary']['fail'] == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
