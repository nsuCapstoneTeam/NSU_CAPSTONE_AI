"""서버 협의 013 검증: 압축 음원 형식의 decode 가능 여부와 MSCLAP Audio Embedding 생성 여부를 측정한다.

세 경로를 비교한다. 운영 코드(app/)는 수정하지 않고 그대로 호출한다.

- P1 현재 운영 경로: ``AudioEmbeddingGenerator.generate(upload_path)`` (torchaudio 2.1.2 → soundfile backend)
- P2 후보 Decoder 경로: 이미지 ``ffmpeg`` 로 원본 sample rate·channel 그대로 전체 길이 PCM float32 WAV 변환
  → 같은 ``AudioEmbeddingGenerator.generate(converted_wav)``
- P3 lossless 기준: 같은 합성 master의 PCM float32 WAV

P2 성공은 운영 지원이 아니다. 결과는 "현재 운영 경로 / 후보 Decoder 경로 / 운영 지원 계약 미확정"으로 구분한다.
합성 fixture 결과를 실제 음악 검증으로 표현하지 않는다. 새 허용 오차를 만들지 않는다.

Subcommands: run, reload(내부), timing, tempfiles, bomb, aggregate, plot
"""

import argparse
import hashlib
import json
import os
import platform
import resource
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DATA_ROOT = ROOT / 'datasets' / 'audio-format-validation'
DOC_ROOT = ROOT / 'docs' / 'experiments' / 'audio-format-decoding-validation'
MANIFEST = DOC_ROOT / 'manifest.json'
FINAL_NORM_ABS_TOLERANCE = 1e-6  # 기존 generator unit test의 final norm 기준. 새 기준을 만들지 않는다.
CHUNK_PREFIX = 'msclap-audio-chunks-'
REPEAT_CASES = [  # (fixture id, path) — 같은 process 2회 + 별도 process reload 표본
    ('M1-58.0s-wav_f32', 'P1'), ('M1-58.0s-mp3_cbr128', 'P1'), ('M1-58.0s-mp3_cbr128', 'P2'),
    ('M1-58.0s-aac_lc_128k', 'P2'), ('M1-58.0s-he_aac_v1_mf64k', 'P2'),
]
TIMING_CASES = {
    'p3_wav_58': ('M1-58.0s-wav_f32', 'P1'),
    'p1_mp3_cbr128_58': ('M1-58.0s-mp3_cbr128', 'P1'),
    'p2_mp3_cbr128_58': ('M1-58.0s-mp3_cbr128', 'P2'),
    'p2_aac_lc_128k_58': ('M1-58.0s-aac_lc_128k', 'P2'),
    'p2_he_aac_v1_58': ('M1-58.0s-he_aac_v1_mf64k', 'P2'),
}
CATEGORY = {
    'p1': '현재 운영 경로 지원 확인', 'p2': '후보 Decoder 경로 지원 확인', 'fail': '실패',
    'unverified': '미검증', 'excluded': '지원 제외 제안 형식 식별 확인',
}


# ---------------------------------------------------------------- 공통 유틸

def sha256_file(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1, allow_nan=False) + '\n',
                    encoding='utf-8', newline='\n')


def load_manifest(path=MANIFEST):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def fixture_path(entry):
    return DATA_ROOT / entry['filename']


def configure_offline_cache(cache):
    """고정 model cache를 read-only로 사용하고 network 접근을 끈다."""
    os.environ['HF_HUB_CACHE'] = str(cache)
    os.environ['HUGGINGFACE_HUB_CACHE'] = str(cache)
    os.environ['TRANSFORMERS_CACHE'] = str(cache)
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'


def max_rss_mib():
    # Linux ru_maxrss 단위는 KiB이다.
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def cgroup_memory():
    base = Path('/sys/fs/cgroup')
    result = {}
    for name in ('memory.max', 'memory.peak', 'memory.current', 'memory.swap.max', 'memory.swap.peak'):
        try:
            raw = (base / name).read_text().strip()
            result[name] = raw if raw == 'max' else int(raw)
        except OSError:
            result[name] = None
    try:
        result['memory.events'] = dict(line.split() for line in (base / 'memory.events').read_text().splitlines())
        result['memory.events'] = {k: int(v) for k, v in result['memory.events'].items()}
    except OSError:
        result['memory.events'] = None
    return result


def duration_verdict(frames, rate):
    """운영 `_validate_duration_frames`를 그대로 호출해 accept/below/above를 판정한다."""
    from app.embedding.audio_embedding import _validate_duration_frames

    if frames is None or not rate:
        return None
    try:
        _validate_duration_frames(frames, rate)
        return 'accept'
    except ValueError as error:
        return {'audio_duration_below_minimum': 'below', 'audio_duration_above_maximum': 'above'}.get(str(error), str(error))


def expected_verdict(entry):
    samples, rate = entry.get('source_pcm_samples'), entry.get('source_sample_rate')
    if samples is None or not rate:
        return None
    return 'below' if samples < 56 * rate else 'above' if samples > 60 * rate else 'accept'


def sample_delta(decoded_samples, decoded_rate, entry):
    """decoder 출력 sample 수와 source PCM sample 수의 차이. sample rate가 다르면 시간으로만 비교한다."""
    source, source_rate = entry.get('source_pcm_samples'), entry.get('source_sample_rate')
    if decoded_samples is None or source is None or not decoded_rate:
        return None
    seconds = decoded_samples / decoded_rate - source / source_rate
    return {'samples': decoded_samples - source if decoded_rate == source_rate else None,
            'milliseconds': round(seconds * 1000, 6), 'same_sample_rate': decoded_rate == source_rate}


def ffmpeg_decode_to_wav(source, target):
    """P2: 원본 rate/channel 유지, trimming·resampling 없이 첫 audio stream을 PCM float32 WAV로 변환."""
    command = ['ffmpeg', '-hide_banner', '-nostdin', '-y', '-v', 'error', '-i', str(source),
               '-map', '0:a:0', '-c:a', 'pcm_f32le', '-f', 'wav', str(target)]
    start = time.perf_counter()
    completed = subprocess.run(command, capture_output=True, text=True)
    elapsed = time.perf_counter() - start
    result = {'command': ['ffmpeg'] + command[1:-2] + ['<converted.wav>'], 'returncode': completed.returncode,
              'stderr': completed.stderr.strip()[-600:], 'decode_seconds': elapsed}
    if completed.returncode == 0 and Path(target).is_file():
        import soundfile as sf
        info = sf.info(str(target))
        result.update(converted_wav_samples=info.frames, converted_wav_sample_rate=info.samplerate,
                      converted_wav_channels=info.channels, converted_wav_subtype=info.subtype,
                      converted_wav_sha256=sha256_file(target), converted_wav_bytes=Path(target).stat().st_size)
    return result


# ---------------------------------------------------------------- 모델 관측 wrapper

class ObservingModel:
    """원래 모델을 그대로 호출하고 입력 chunk 정보와 출력 복제본만 기록한다. 입력·출력을 바꾸지 않는다."""

    def __init__(self, model):
        self.model = model
        self.last = None
        self.fail_injection = False
        self.on_call = None

    def __getattr__(self, name):
        return getattr(self.model, name)

    def get_audio_embeddings(self, paths, *, resample):
        import soundfile as sf

        chunks = [{'frames': info.frames, 'sample_rate': info.samplerate, 'channels': info.channels,
                   'subtype': info.subtype} for info in (sf.info(p) for p in paths)]
        if self.on_call is not None:
            self.on_call(paths)
        if self.fail_injection:
            raise RuntimeError('injected_model_failure_for_tempfile_experiment')
        result = self.model.get_audio_embeddings(paths, resample=resample)
        self.last = {'chunks': chunks, 'resample_argument': resample, 'raw': result.detach().cpu().clone()}
        return result


def make_generator():
    """운영 lazy loader를 관측 wrapper로 감싼 generator. load 경로(RNG 복원 등)는 그대로 유지한다."""
    from app.embedding import audio_embedding

    holder = {}
    original = audio_embedding._load_calibration_pinned_msclap_model

    def factory():
        holder['observer'] = ObservingModel(original())
        return holder['observer']

    audio_embedding._load_calibration_pinned_msclap_model = factory
    return audio_embedding.AudioEmbeddingGenerator(), holder


def embed(generator, holder, path):
    """운영 generate() 호출 결과를 검사 가능한 record로 만든다."""
    import torch
    from app.embedding.audio_embedding import AudioEmbeddingError

    if 'observer' in holder:
        holder['observer'].last = None
    start = time.perf_counter()
    try:
        result = generator.generate(path)
    except AudioEmbeddingError as error:
        cause = error.__cause__
        return {'status': 'failure', 'reason': error.reason,
                'cause': f'{type(cause).__name__}: {cause}'[:400] if cause is not None else None,
                'elapsed_seconds': time.perf_counter() - start}, None
    elapsed = time.perf_counter() - start
    observed = holder['observer'].last
    vector = result.vector
    raw = observed['raw']
    d_proj = getattr(getattr(holder['observer'], 'args', None), 'd_proj', None)
    norm = float(torch.linalg.vector_norm(vector.double()))
    metadata = result.metadata
    record = {
        'status': 'success', 'reason': None, 'elapsed_seconds': elapsed,
        'decoded_samples': round(metadata['source_duration_seconds'] * metadata['source_sample_rate']),
        'decoded_sample_rate': metadata['source_sample_rate'], 'decoded_channels': metadata['source_channels'],
        'chunk_count': len(observed['chunks']),
        'chunk_frames': sorted({c['frames'] for c in observed['chunks']}),
        'chunk_sample_rates': sorted({c['sample_rate'] for c in observed['chunks']}),
        'analysis_samples': sum(c['frames'] for c in observed['chunks']),
        'resample_argument': observed['resample_argument'],
        'raw_batch_shape': list(raw.shape),
        'embedding_shape': list(vector.shape), 'model_d_proj': d_proj,
        'dimension_matches_d_proj': d_proj is not None and vector.shape[1] == d_proj,
        'finite': bool(torch.isfinite(vector).all()), 'zero_vector': bool(torch.count_nonzero(vector) == 0),
        'l2_norm': norm, 'abs_norm_minus_one': abs(norm - 1.0),
        'final_norm_within_existing_tolerance': abs(norm - 1.0) <= FINAL_NORM_ABS_TOLERANCE,
        'final_norm_tolerance': FINAL_NORM_ABS_TOLERANCE,
        'vector_sha256_float32_le': hashlib.sha256(vector.numpy().astype('<f4').tobytes()).hexdigest(),
        'preprocessing_version': metadata['preprocessing_version'],
        'checkpoint_revision': metadata['checkpoint_revision'], 'checkpoint_sha256': metadata['checkpoint_sha256'],
    }
    return record, {'vector': vector.numpy().copy(), 'raw': raw.numpy().copy()}


def p1_decode_observation(path):
    """운영 decode 호출(torchaudio.load)의 결과만 관측한다(실패 시 예외 종류)."""
    import torchaudio

    start = time.perf_counter()
    try:
        waveform, rate = torchaudio.load(str(path))
        return {'ok': True, 'samples': int(waveform.shape[1]), 'sample_rate': int(rate),
                'channels': int(waveform.shape[0]), 'seconds': time.perf_counter() - start}
    except Exception as error:  # 실패 원인 기록이 목적이다.
        return {'ok': False, 'error_type': type(error).__name__, 'error': str(error)[:300],
                'seconds': time.perf_counter() - start}


# ---------------------------------------------------------------- run

def process_fixture(entry, generator, holder, vectors, keep_wav=False):
    path = fixture_path(entry)
    row = {'id': entry['id'], 'role': entry['role'], 'master': entry.get('master'),
           'intended_length': entry.get('intended_length'), 'classification': entry.get('classification'),
           'format_group': entry.get('format_group'),
           'source': {'sha256': entry.get('sha256'), 'file_size_bytes': entry.get('file_size_bytes'),
                      'source_pcm_samples': entry.get('source_pcm_samples'),
                      'source_sample_rate': entry.get('source_sample_rate'),
                      'container_duration_seconds': entry.get('container_duration_seconds'),
                      'stream_duration_seconds': entry.get('stream_duration_seconds')},
           'expected_verdict_from_source_pcm': expected_verdict(entry)}
    if entry.get('sha256') and sha256_file(path) != entry['sha256']:
        raise RuntimeError(f"{entry['id']}: fixture SHA changed since manifest")
    # P1
    decode = p1_decode_observation(path)
    p1, vec = embed(generator, holder, path)
    p1['decode_observation'] = decode
    if decode['ok']:
        p1['decoded_samples'] = decode['samples']
        p1['decoded_sample_rate'] = decode['sample_rate']
        p1['decoded_channels'] = decode['channels']
        p1['duration_verdict'] = duration_verdict(decode['samples'], decode['sample_rate'])
        p1['delta_vs_source_pcm'] = sample_delta(decode['samples'], decode['sample_rate'], entry)
    if vec is not None:
        vectors[f"{entry['id']}|P1|vector"] = vec['vector']
        vectors[f"{entry['id']}|P1|raw"] = vec['raw']
    row['P1'] = p1
    # P2 (lossless baseline WAV에는 적용하지 않는다)
    if entry['role'] == 'lossless_baseline':
        row['P2'] = {'status': 'not_applicable', 'reason': 'P3 lossless baseline'}
        return row
    wav = DATA_ROOT / 'p2-wav' / f"{entry['id']}.wav"
    wav.parent.mkdir(parents=True, exist_ok=True)
    conversion = ffmpeg_decode_to_wav(path, wav)
    p2 = {'conversion': conversion, 'upload_source_sha256': entry.get('sha256')}
    if conversion['returncode'] == 0 and wav.is_file():
        samples, rate = conversion['converted_wav_samples'], conversion['converted_wav_sample_rate']
        p2['decoded_samples'] = samples
        p2['decoded_sample_rate'] = rate
        p2['decoded_channels'] = conversion['converted_wav_channels']
        p2['duration_verdict'] = duration_verdict(samples, rate)
        p2['delta_vs_source_pcm'] = sample_delta(samples, rate, entry)
        record, vec = embed(generator, holder, wav)
        # 변환 WAV의 metadata는 upload source metadata와 섞지 않는다.
        p2['generate'] = record
        p2['status'] = record['status']
        p2['reason'] = record['reason']
        if vec is not None:
            vectors[f"{entry['id']}|P2|vector"] = vec['vector']
            vectors[f"{entry['id']}|P2|raw"] = vec['raw']
        if not keep_wav:
            wav.unlink()
    else:
        p2['status'] = 'failure'
        p2['reason'] = 'ffmpeg_decode_failed'
        wav.unlink(missing_ok=True)
    row['P2'] = p2
    return row


def compare_vectors(first, second):
    import numpy as np

    a, b = np.asarray(first, dtype=np.float32), np.asarray(second, dtype=np.float32)
    delta = a.astype(np.float64) - b.astype(np.float64)
    return {'bitwise_equal': bool(np.array_equal(a, b)) and a.tobytes() == b.tobytes(),
            'max_abs_difference': float(np.abs(delta).max()),
            'within_existing_tolerance': None,
            'tolerance_note': '벡터 원소 차이에 대한 기존 프로젝트 허용 오차가 없어 판정하지 않는다(bitwise만 판정).'}


def cosine(a, b):
    import numpy as np

    a, b = np.asarray(a, dtype=np.float64).ravel(), np.asarray(b, dtype=np.float64).ravel()
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))


def per_chunk_cosines(raw_a, raw_b):
    import numpy as np

    a, b = np.asarray(raw_a, dtype=np.float64), np.asarray(raw_b, dtype=np.float64)
    return [cosine(a[i], b[i]) for i in range(min(len(a), len(b)))]


def repeat_vector(entry, path_kind, generator, holder):
    path = fixture_path(entry)
    if path_kind == 'P2':
        wav = DATA_ROOT / 'p2-wav' / f"repeat-{entry['id']}.wav"
        conversion = ffmpeg_decode_to_wav(path, wav)
        record, vec = embed(generator, holder, wav)
        wav.unlink(missing_ok=True)
        return vec, conversion.get('converted_wav_sha256'), record
    record, vec = embed(generator, holder, path)
    return vec, None, record


def run_reload(args):
    """별도 process에서 표본을 다시 생성해 npz로 저장한다."""
    import numpy as np

    configure_offline_cache(args.cache)
    manifest = {e['id']: e for e in load_manifest()['fixtures']}
    generator, holder = make_generator()
    vectors, wav_hashes = {}, {}
    for fid, kind in REPEAT_CASES:
        vec, wav_sha, _ = repeat_vector(manifest[fid], kind, generator, holder)
        vectors[f'{fid}|{kind}|vector'] = vec['vector']
        vectors[f'{fid}|{kind}|raw'] = vec['raw']
        wav_hashes[f'{fid}|{kind}'] = wav_sha
    np.savez(args.output, **vectors)
    write_json(Path(str(args.output) + '.json'), {'pid': os.getpid(), 'converted_wav_sha256': wav_hashes})
    return 0


def environment_info(cache=None):
    import importlib.metadata
    import soundfile as sf
    import torch
    import torchaudio

    ffmpeg = subprocess.run(['ffmpeg', '-hide_banner', '-version'], capture_output=True, text=True).stdout.splitlines()
    info = {
        'python': platform.python_version(), 'platform': platform.platform(),
        'packages': {n: importlib.metadata.version(n) for n in
                     ('torch', 'torchaudio', 'msclap', 'numpy', 'soundfile', 'transformers')},
        'libsndfile': sf.__libsndfile_version__, 'torchaudio_backends': torchaudio.list_audio_backends(),
        'ffmpeg': ffmpeg[0] if ffmpeg else None, 'torch_threads': torch.get_num_threads(),
        'cpu_count': os.cpu_count(), 'cgroup': cgroup_memory(),
        'torchaudio_ffmpeg_extension': torchaudio_ffmpeg_diagnosis(),
    }
    try:
        with open('/proc/meminfo') as stream:
            info['meminfo_total'] = stream.readline().strip()
        with open('/etc/debian_version') as stream:
            info['debian_version'] = stream.read().strip()
    except OSError:
        pass
    if cache is not None:
        info['model_cache'] = str(cache)
    return info


def torchaudio_ffmpeg_diagnosis():
    """torchaudio FFmpeg extension이 왜 비활성인지 read-only로 관측한다."""
    import ctypes
    import glob
    import torchaudio
    from torchaudio._extension import utils

    lib = Path(torchaudio.__file__).parent / 'lib'
    result = {'bundled_extensions': sorted(p.name for p in lib.glob('*torchaudio_ffmpeg*.so')),
              'tried_versions': list(getattr(utils, '_FFMPEG_VERS', [])),
              'system_libavutil': sorted(Path(p).name for p in glob.glob('/usr/lib/*/libavutil.so.*')),
              'libavutil_dlopen': {}}
    for soname in (56, 57, 58, 59):
        try:
            ctypes.CDLL(f'libavutil.so.{soname}')
            result['libavutil_dlopen'][soname] = 'ok'
        except OSError as error:
            result['libavutil_dlopen'][soname] = str(error)
    for version in ('6', '5', '4'):
        try:
            utils._find_versionsed_ffmpeg_extension(version)
            result[f'load_ffmpeg{version}'] = 'ok'
        except Exception as error:
            result[f'load_ffmpeg{version}'] = f'{type(error).__name__}: {error}'[:300]
    return result


def select_repeat_cases(entries_by_id, vectors, cases=REPEAT_CASES):
    """반복 표본 중 이번 실행에 포함되고 첫 벡터가 있는 것만 고른다. 나머지는 사유와 함께 반환한다."""
    selected, skipped = [], []
    for fid, kind in cases:
        if fid not in entries_by_id:
            skipped.append({'fixture': fid, 'path': kind, 'reason': 'fixture_not_in_this_run'})
        elif f'{fid}|{kind}|vector' not in vectors or f'{fid}|{kind}|raw' not in vectors:
            skipped.append({'fixture': fid, 'path': kind, 'reason': 'first_generation_has_no_vector'})
        else:
            selected.append((fid, kind))
    return selected, skipped


def run_main(args):
    import numpy as np

    configure_offline_cache(args.cache)
    manifest = load_manifest()
    entries = [e for e in manifest['fixtures'] if e.get('generated') and e['role'] != 'decode_bomb'
               and (args.only is None or args.only in e['id'])]
    generator, holder = make_generator()
    vectors, rows = {}, []
    started = datetime.now(timezone.utc).isoformat()
    for index, entry in enumerate(entries, 1):
        row = process_fixture(entry, generator, holder, vectors)
        rows.append(row)
        print(f"[{index}/{len(entries)}] {entry['id']}: P1={row['P1']['status']}"
              f"({row['P1'].get('reason')}) P2={row['P2'].get('status')}({row['P2'].get('reason')})", flush=True)
    by_id = {e['id']: e for e in entries}
    # 같은 process 반복. `--only`로 빠졌거나 첫 생성이 실패한 표본은 건너뛰고 기록한다.
    repeat_cases, repeat_skipped = select_repeat_cases(by_id, vectors)
    same_process = []
    for fid, kind in repeat_cases:
        first = vectors.get(f'{fid}|{kind}|vector')
        vec, wav_sha, _ = repeat_vector(by_id[fid], kind, generator, holder)
        comparison = compare_vectors(first, vec['vector'])
        comparison['chunk_raw_bitwise_equal'] = bool(np.array_equal(vectors[f'{fid}|{kind}|raw'], vec['raw']))
        comparison.update(fixture=fid, path=kind, converted_wav_sha256_repeat=wav_sha)
        same_process.append(comparison)
    npz = DATA_ROOT / 'run-vectors.npz'
    np.savez(npz, **vectors)
    # cosine (참고값, threshold 없음)
    cosines = []
    for row in rows:
        if row['role'] == 'lossless_baseline' or not row.get('master') or not row.get('intended_length'):
            continue
        baseline = f"{row['master']}-{row['intended_length']}s-wav_f32|P1"
        if f'{baseline}|vector' not in vectors:
            continue
        for kind in ('P1', 'P2'):
            key = f"{row['id']}|{kind}"
            if f'{key}|vector' in vectors:
                cosines.append({'fixture': row['id'], 'path': kind, 'baseline': baseline,
                                'representative_cosine': cosine(vectors[f'{key}|vector'], vectors[f'{baseline}|vector']),
                                'per_chunk_cosine': per_chunk_cosines(vectors[f'{key}|raw'], vectors[f'{baseline}|raw'])})
    breadth = sorted({k.rsplit('|', 1)[0] for k in vectors if k.startswith('M1-58.0s-') and k.endswith('|vector')})
    codec_matrix = {'keys': breadth, 'cosine': [[cosine(vectors[a + '|vector'], vectors[b + '|vector'])
                                                 for b in breadth] for a in breadth]}
    evidence = {
        'tool': 'scripts/embedding/validate_audio_format_decoding.py run', 'started_at_utc': started,
        'finished_at_utc': datetime.now(timezone.utc).isoformat(),
        # container에서는 worktree의 .git 경로가 보이지 않으므로 host가 REPO_COMMIT으로 전달한다.
        'repository_commit': os.environ.get('REPO_COMMIT'),
        'tool_sha256': sha256_file(Path(__file__)),
        'generator_sha256': sha256_file(ROOT / 'app/embedding/audio_embedding.py'),
        'manifest_sha256': sha256_file(MANIFEST), 'environment': environment_info(args.cache),
        'peak_rss_mib': max_rss_mib(), 'rows': rows,
        'same_process_repeat': same_process, 'same_process_repeat_skipped': repeat_skipped,
        'cosine_vs_lossless': cosines,
        'codec_vs_codec_cosine_58s_M1': codec_matrix,
        'local_vectors': {'run': npz.relative_to(ROOT).as_posix(), 'run_sha256': sha256_file(npz),
                          'git_tracked': False},
    }
    write_json(DATA_ROOT / 'evidence' / 'run.json', evidence)
    print('run evidence written', flush=True)
    return 0


# ---------------------------------------------------------------- timing

def run_timing(args):
    from app.embedding.audio_embedding import _decode_and_chunk

    configure_offline_cache(args.cache)
    fid, kind = TIMING_CASES[args.case]
    entry = {e['id']: e for e in load_manifest()['fixtures']}[fid]
    source = fixture_path(entry)
    out = {'case': args.case, 'fixture': fid, 'path': kind, 'label': args.label, 'pid': os.getpid(),
           'stages': {}, 'rss_mib_after': {}, 'cgroup_start': cgroup_memory()}
    t0 = time.perf_counter()
    target = source
    if kind == 'P2':
        target = DATA_ROOT / 'p2-wav' / f'timing-{args.case}-{args.label}.wav'
        target.parent.mkdir(parents=True, exist_ok=True)
        conversion = ffmpeg_decode_to_wav(source, target)
        out['stages']['ffmpeg_decode_seconds'] = conversion['decode_seconds']
    start = time.perf_counter()
    temporary, paths, frames, rate, channels = _decode_and_chunk(target)
    out['stages']['decode_preprocess_seconds'] = time.perf_counter() - start
    temporary.cleanup()
    out['rss_mib_after']['decode_preprocess'] = max_rss_mib()
    print(f'stage_done decode_preprocess rss_mib={max_rss_mib():.1f}', flush=True)  # OOM 시 마지막 완료 단계 확인용
    generator, holder = make_generator()
    print('stage_start model_load', flush=True)
    start = time.perf_counter()
    generator._ensure_model(target)
    out['stages']['model_load_seconds'] = time.perf_counter() - start
    out['rss_mib_after']['model_load'] = max_rss_mib()
    print(f'stage_done model_load rss_mib={max_rss_mib():.1f}', flush=True)  # OOM 시 마지막 완료 단계 확인용
    start = time.perf_counter()
    result = generator.generate(target)
    out['stages']['first_generate_seconds'] = time.perf_counter() - start
    out['rss_mib_after']['first_generate'] = max_rss_mib()
    print(f'stage_done first_generate rss_mib={max_rss_mib():.1f}', flush=True)  # OOM 시 마지막 완료 단계 확인용
    warm = []
    for _ in range(args.warm):
        start = time.perf_counter()
        generator.generate(target)
        warm.append(time.perf_counter() - start)
    out['stages']['warm_generate_seconds'] = warm
    out['rss_mib_after']['warm_generate'] = max_rss_mib()
    out['total_seconds'] = time.perf_counter() - t0
    out['embedding_shape'] = list(result.vector.shape)
    out['embedding_success'] = True
    out['peak_rss_mib'] = max_rss_mib()
    out['cgroup_end'] = cgroup_memory()
    out['torch_threads'] = __import__('torch').get_num_threads()
    if kind == 'P2':
        target.unlink(missing_ok=True)
    write_json(DATA_ROOT / 'evidence' / f'timing-{args.case}-{args.label}.json', out)
    print(json.dumps({k: out[k] for k in ('case', 'label', 'stages', 'peak_rss_mib')}, ensure_ascii=False), flush=True)
    return 0


# ---------------------------------------------------------------- temp files

def count_chunk_dirs(directory):
    return sorted(p.name for p in Path(directory).glob(CHUNK_PREFIX + '*'))


def run_tempfiles(args):
    import shutil

    configure_offline_cache(args.cache)
    manifest = {e['id']: e for e in load_manifest()['fixtures']}
    good = fixture_path(manifest['M1-58.0s-wav_f32'])
    bad = fixture_path(manifest['M1-58.0s-aac_lc_128k'])  # P1 decode 실패 입력
    scenarios = []
    tmp_root = DATA_ROOT / 'tmp-tempfiles'
    shutil.rmtree(tmp_root, ignore_errors=True)  # 이 실험 전용 경로만 정리한다.
    generator, holder = make_generator()

    def scenario(name, path, inject=False):
        directory = tmp_root / name
        directory.mkdir(parents=True)
        tempfile.tempdir = str(directory)
        before = count_chunk_dirs(directory)
        if inject:
            holder['observer'].fail_injection = True
        record, _ = embed(generator, holder, path)
        if inject:
            holder['observer'].fail_injection = False
        after = count_chunk_dirs(directory)
        scenarios.append({'scenario': name, 'status': record['status'], 'reason': record.get('reason'),
                          'chunk_dirs_before': len(before), 'chunk_dirs_after': len(after),
                          'residue': after})
        tempfile.tempdir = None

    scenario('success', good)
    scenario('decode_failure', bad)
    scenario('injected_model_failure', good, inject=True)
    # SIGKILL: 자식 process가 MSCLAP 추론에 들어간 순간 이 실험이 시작한 자식만 kill한다.
    directory = tmp_root / 'sigkill_during_inference'
    directory.mkdir(parents=True)
    marker = directory / 'inference-started.marker'
    env = dict(os.environ, TMPDIR=str(directory))
    child = subprocess.Popen([sys.executable, '-m', 'scripts.embedding.validate_audio_format_decoding',
                              'tempfiles-child', '--cache', str(args.cache), '--input', str(good),
                              '--marker', str(marker)], cwd=ROOT, env=env)
    deadline = time.time() + 600
    while not marker.exists() and child.poll() is None and time.time() < deadline:
        time.sleep(0.2)
    killed = False
    if child.poll() is None and marker.exists():
        os.kill(child.pid, signal.SIGKILL)
        killed = True
    returncode = child.wait()
    residue = count_chunk_dirs(directory)
    files = sorted(p.name for d in residue for p in (directory / d).iterdir())
    scenarios.append({'scenario': 'sigkill_during_inference', 'killed': killed, 'child_returncode': returncode,
                      'chunk_dirs_before': 0, 'chunk_dirs_after': len(residue), 'residue': residue,
                      'residue_files': files,
                      'residue_bytes': sum((directory / d / f).stat().st_size for d in residue
                                           for f in os.listdir(directory / d))})
    evidence = {'scenarios': scenarios, 'tmp_root': tmp_root.relative_to(ROOT).as_posix()}
    shutil.rmtree(tmp_root)
    evidence['experiment_tmp_cleaned'] = not tmp_root.exists()
    write_json(DATA_ROOT / 'evidence' / 'tempfiles.json', evidence)
    print(json.dumps(scenarios, ensure_ascii=False), flush=True)
    return 0


def run_tempfiles_child(args):
    configure_offline_cache(args.cache)
    generator, holder = make_generator()
    generator._ensure_model(args.input)
    holder['observer'].on_call = lambda paths: Path(args.marker).write_text('started')
    generator.generate(args.input)
    return 0


# ---------------------------------------------------------------- decode bomb

def run_bomb(args):
    entry = {e['id']: e for e in load_manifest()['fixtures']}['decode_bomb_30min_mp3']
    source = fixture_path(entry)
    out = {'fixture': entry['id'], 'file_size_bytes': entry['file_size_bytes'], 'mode': args.mode,
           'container_duration_seconds': entry['container_duration_seconds'], 'cgroup_start': cgroup_memory()}
    start = time.perf_counter()
    if args.mode == 'p1':
        generator, holder = make_generator()
        record, _ = embed(generator, holder, source)
        out['p1'] = record
    else:
        wav = DATA_ROOT / 'p2-wav' / 'bomb.wav'
        wav.parent.mkdir(parents=True, exist_ok=True)
        conversion = ffmpeg_decode_to_wav(source, wav)
        out['p2_conversion'] = conversion
        if conversion['returncode'] == 0:
            generator, holder = make_generator()
            record, _ = embed(generator, holder, wav)
            out['p2_generate'] = record
        wav.unlink(missing_ok=True)
    out['elapsed_seconds'] = time.perf_counter() - start
    out['peak_rss_mib'] = max_rss_mib()
    out['cgroup_end'] = cgroup_memory()
    write_json(DATA_ROOT / 'evidence' / f'bomb-{args.mode}.json', out)
    print(json.dumps({k: out[k] for k in ('mode', 'elapsed_seconds', 'peak_rss_mib')}), flush=True)
    return 0


# ---------------------------------------------------------------- aggregate

def path_category(row):
    """fixture별 결과 범주. P2 성공은 운영 지원이 아니다."""
    p1, p2 = row['P1'], row.get('P2', {})
    if row['role'] == 'excluded_format':
        return CATEGORY['excluded']
    if p1['status'] == 'success':
        return CATEGORY['p1']
    if p2.get('status') == 'success':
        return CATEGORY['p2']
    return CATEGORY['fail']


DURATION_REASONS = ('audio_duration_below_minimum', 'audio_duration_above_maximum')


def summarize_path(statuses):
    """한 경로의 (status, reason) 목록을 성공 / decode 성공·길이 거절 / decode 단계 실패로 나눠 요약한다."""
    total = len(statuses)
    success = sum(1 for status, _ in statuses if status == 'success')
    duration, decode = {}, {}
    for status, reason in statuses:
        if status == 'success':
            continue
        bucket = duration if reason in DURATION_REASONS else decode
        bucket[reason] = bucket.get(reason, 0) + 1
    if success == total:
        text, outcome = f'처리 확인 {success}/{total}(합성 fixture 한정)', 'all_success'
    elif success == 0 and not duration:
        text, outcome = f'미지원(decode 단계 실패 {total}/{total})', 'unsupported_decode_failure'
    else:
        parts = [f'decode 성공·길이 검사 거절 {reason} {count}건' for reason, count in sorted(duration.items())]
        parts += [f'decode 단계 실패 {reason} {count}건' for reason, count in sorted(decode.items())]
        text, outcome = f'일부 성공 {success}/{total}(실패: ' + ', '.join(parts) + ')', 'partial_success'
    return {'total': total, 'success': success, 'outcome': outcome,
            'duration_rejections': duration, 'decode_failures': decode, 'text': text}


def format_summary(rows):
    """제안 형식 group별 P1/P2 결과 요약(입력 PCM이 56–60초인 fixture만). 운영 지원 계약은 항상 미확정이다."""
    grouped = {}
    for row in rows:
        if row['role'] not in ('length_matrix', 'codec_breadth', 'lossless_baseline'):
            continue
        if row['expected_verdict_from_source_pcm'] != 'accept':
            continue
        grouped.setdefault(row['format_group'], []).append(row)
    summary = {}
    for name, members in grouped.items():
        failed = {}
        for row in members:
            for kind in ('P1', 'P2'):
                result = row.get(kind) or {}
                if result.get('status') not in ('success', 'not_applicable', None):
                    failed.setdefault(kind, {}).setdefault(result.get('reason'), []).append(row['id'])
        p1 = summarize_path([(row['P1']['status'], row['P1'].get('reason')) for row in members])
        p2_rows = [row.get('P2') or {} for row in members]
        if all(p2.get('status') == 'not_applicable' for p2 in p2_rows):
            p2 = {'outcome': 'not_applicable', 'text': '해당 없음(P3 기준)'}
        else:
            p2 = summarize_path([(p2.get('status'), p2.get('reason')) for p2 in p2_rows])
        prefix = 'P3 기준(WAV) — ' if name == 'wav_lossless_baseline' else ''
        summary[name] = {
            'fixtures': len(members), 'P1': p1, 'P2': p2, 'failed_fixtures': failed,
            'operational_support_contract': '미확정',
            'report': f"{prefix}현재 운영 경로: {p1['text']} / 후보 Decoder 경로: {p2['text']} / 운영 지원 계약: 미확정",
        }
    return summary


def cross_process_comparison():
    """run(첫 process)과 reload(별도 container process) 벡터를 bitwise 비교한다."""
    import numpy as np

    run_npz, reload_npz = DATA_ROOT / 'run-vectors.npz', DATA_ROOT / 'reload-vectors.npz'
    if not (run_npz.exists() and reload_npz.exists()):
        return {'status': 'NOT_RUN'}
    first, second = np.load(run_npz), np.load(reload_npz)
    meta = json.loads(Path(str(reload_npz) + '.json').read_text(encoding='utf-8'))
    rows = []
    skipped = []
    for fid, kind in REPEAT_CASES:
        key = f'{fid}|{kind}'
        if key + '|vector' not in first.files or key + '|vector' not in second.files:
            skipped.append({'fixture': fid, 'path': kind, 'reason': 'vector_missing_in_run_or_reload'})
            continue
        comparison = compare_vectors(first[key + '|vector'], second[key + '|vector'])
        comparison['chunk_raw_bitwise_equal'] = bool(np.array_equal(first[key + '|raw'], second[key + '|raw']))
        comparison.update(fixture=fid, path=kind, reload_converted_wav_sha256=meta['converted_wav_sha256'].get(key))
        rows.append(comparison)
    result = {'status': 'RUN', 'reload_pid': meta['pid'], 'comparisons': rows,
              'reload_vectors_sha256': sha256_file(reload_npz)}
    if skipped:
        result['skipped'] = skipped
    return result


def run_aggregate(args):
    evidence_dir = DATA_ROOT / 'evidence'
    run = json.loads((evidence_dir / 'run.json').read_text(encoding='utf-8'))
    manifest = load_manifest()
    timing = [json.loads(p.read_text(encoding='utf-8')) for p in sorted(evidence_dir.glob('timing-*.json'))]
    extra = {}
    for name in ('tempfiles', 'bomb-p1', 'bomb-p2'):
        path = evidence_dir / f'{name}.json'
        extra[name] = json.loads(path.read_text(encoding='utf-8')) if path.exists() else None
    wrappers = {}
    for path in sorted(evidence_dir.glob('container-*.txt')):
        wrappers[path.stem] = path.read_text(encoding='utf-8').strip().splitlines()[-40:]
    rows = run['rows']
    for row in rows:
        row['category'] = path_category(row)
    cross_process = cross_process_comparison()
    result = {
        'schema_version': 1, 'experiment': 'audio-format-decoding-validation',
        'authority': 'Linear 서버 협의 013/019 (Proposed) — 이 결과는 정책 결정이 아니라 evidence이다.',
        'synthetic_only': True,
        'not_real_music_validation': True,
        'paths': {'P1': '현재 운영 경로 AudioEmbeddingGenerator.generate(upload)',
                  'P2': '후보 Decoder 경로: image ffmpeg → PCM float32 WAV(원본 rate/channel, trimming 없음) → 같은 generate()',
                  'P3': 'lossless PCM float32 WAV baseline'},
        'repository_commit': run['repository_commit'], 'manifest_sha256': run['manifest_sha256'],
        'tool_sha256': run['tool_sha256'], 'generator_sha256': run['generator_sha256'],
        'environment': run['environment'], 'started_at_utc': run['started_at_utc'],
        'finished_at_utc': run['finished_at_utc'],
        'fixture_counts': manifest['counts'], 'not_generated': manifest['not_generated'],
        'format_summary': format_summary(rows),
        'rows': rows,
        'same_process_repeat': run['same_process_repeat'], 'cross_process_reload': cross_process,
        'cosine_vs_lossless_reference_only': run['cosine_vs_lossless'],
        'codec_vs_codec_cosine_reference_only': run['codec_vs_codec_cosine_58s_M1'],
        'timing': timing, 'tempfiles': extra['tempfiles'],
        'decode_bomb': {'p1': extra['bomb-p1'], 'p2': extra['bomb-p2']},
        'container_wrappers': wrappers, 'local_vectors': run['local_vectors'],
    }
    if 'same_process_repeat_skipped' in run:
        result['same_process_repeat_skipped'] = run['same_process_repeat_skipped']
    output = DOC_ROOT / 'validation-result.json'
    if output.exists():
        # 모델 실행 없이 별도로 계산해 넣은 참고 섹션은 재집계 때 보존한다.
        previous = json.loads(output.read_text(encoding='utf-8'))
        if 'pcm_snr_reference_only' in previous:
            result['pcm_snr_reference_only'] = previous['pcm_snr_reference_only']
    # 측정 시점 tool_sha256과 섞지 않도록 집계 시점 harness hash를 별도 필드로 둔다.
    result['aggregate_tool_sha256'] = sha256_file(Path(__file__))
    write_json(output, result)
    print('aggregate written', flush=True)
    return 0


# ---------------------------------------------------------------- plot (matplotlib, 다른 image에서 실행 가능)

def run_plot(args):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt

    result = json.loads((DOC_ROOT / 'validation-result.json').read_text(encoding='utf-8'))
    normal = [t for t in result['timing'] if t['label'] == 'normal' and t.get('embedding_success')]
    if normal:
        labels = [t['case'] for t in normal]
        stages = ['ffmpeg_decode_seconds', 'decode_preprocess_seconds', 'model_load_seconds', 'first_generate_seconds']
        fig, ax = plt.subplots(figsize=(9, 4.5))
        width = 0.18
        for i, stage in enumerate(stages + ['warm_mean']):
            values = []
            for t in normal:
                if stage == 'warm_mean':
                    warm = t['stages']['warm_generate_seconds']
                    values.append(sum(warm) / len(warm))
                else:
                    values.append(t['stages'].get(stage, 0.0))
            ax.bar([x + (i - 2) * width for x in range(len(labels))], values, width, label=stage.replace('_seconds', ''))
        ax.set_xticks(range(len(labels)), labels, rotation=15, fontsize=8)
        ax.set_ylabel('seconds')
        ax.set_title('Stage timing per separate process (CPU, Docker, synthetic 58 s)')
        ax.legend(fontsize=7)
        fig.tight_layout()
        fig.savefig(DOC_ROOT / 'timing.png', dpi=110)
        plt.close(fig)
        fig, ax = plt.subplots(figsize=(9, 4))
        rss = [t['peak_rss_mib'] for t in normal]
        peak = [(t['cgroup_end'].get('memory.peak') or 0) / 2**20 for t in normal]
        ax.bar([x - 0.2 for x in range(len(labels))], rss, 0.4, label='process ru_maxrss (MiB)')
        ax.bar([x + 0.2 for x in range(len(labels))], peak, 0.4, label='cgroup memory.peak (MiB)')
        ax.set_xticks(range(len(labels)), labels, rotation=15, fontsize=8)
        ax.set_ylabel('MiB')
        ax.set_title('Peak memory per separate process')
        ax.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(DOC_ROOT / 'memory.png', dpi=110)
        plt.close(fig)
    rows = [r for r in result['rows'] if r['role'] == 'length_matrix']
    if rows:
        fig, axes = plt.subplots(1, 2, figsize=(11, 4.2), sharey=True)
        for ax, master in zip(axes, ('M1', 'M2')):
            for group in sorted({r['format_group'] for r in rows}):
                for kind, marker in (('P1', 'o'), ('P2', 'x')):
                    xs, ys = [], []
                    for r in rows:
                        if r['master'] != master or r['format_group'] != group:
                            continue
                        delta = (r.get(kind) or {}).get('delta_vs_source_pcm')
                        if delta:
                            xs.append(float(r['intended_length']))
                            ys.append(delta['milliseconds'])
                    if xs:
                        ax.plot(xs, ys, marker=marker, linestyle='-' if kind == 'P2' else ':', label=f'{group} {kind}')
            ax.axhline(0, color='grey', linewidth=0.8)
            ax.set_title(f'{master}: decoded − source PCM (ms)')
            ax.set_xlabel('intended length (s)')
        axes[0].set_ylabel('ms')
        axes[1].legend(fontsize=7)
        fig.tight_layout()
        fig.savefig(DOC_ROOT / 'decoded-length-delta.png', dpi=110)
        plt.close(fig)
    print('plots written', flush=True)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('run', 'reload', 'timing', 'tempfiles', 'tempfiles-child', 'bomb'):
        p = sub.add_parser(name)
        p.add_argument('--cache', type=Path, default=Path('/model-cache'))
        if name == 'run':
            p.add_argument('--only', default=None, help='smoke test용 fixture id 부분 문자열 필터')
        if name == 'reload':
            p.add_argument('--output', type=Path, required=True)
        if name == 'timing':
            p.add_argument('--case', choices=sorted(TIMING_CASES), required=True)
            p.add_argument('--label', default='normal')
            p.add_argument('--warm', type=int, default=5)
        if name == 'tempfiles-child':
            p.add_argument('--input', type=Path, required=True)
            p.add_argument('--marker', type=Path, required=True)
        if name == 'bomb':
            p.add_argument('--mode', choices=('p1', 'p2'), required=True)
    sub.add_parser('aggregate')
    sub.add_parser('plot')
    args = parser.parse_args(argv)
    handlers = {'run': run_main, 'reload': run_reload, 'timing': run_timing, 'tempfiles': run_tempfiles,
                'tempfiles-child': run_tempfiles_child, 'bomb': run_bomb, 'aggregate': run_aggregate,
                'plot': run_plot}
    return handlers[args.command](args)


if __name__ == '__main__':
    raise SystemExit(main())
