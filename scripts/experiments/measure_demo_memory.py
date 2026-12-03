"""시연 서버 sizing용 메모리·Swap 조건별 내부 경로 성능 측정 도구(실험 전용).

측정 대상은 MSCLAP model load, Text/Audio Embedding, 실제 pgvector DB 시간,
``CandidateSearch.search()`` 내부 경로, 하나의 model을 공유하는 동시 요청이다.
HTTP 성능이나 AWS 성능을 측정하지 않는다.

공유 model 동시 요청 구조(``SharedModelRuntime``)는 이 harness에만 있으며 production 코드가
아니다. production Text 경로에는 lock이 없으므로, 제안 단계인 ModelRuntime 직렬화를 흉내 내는
harness 수준 ``threading.Lock`` 하나로 생성 호출을 감싼다. model은 process당 하나만 만든다.

하위 명령:
  sample     cgroup memory/swap을 주기적으로 기록한다(별도 process, torch 미사용).
  prepare-db 격리 DB에 실제 32개 저장 벡터와 SYNTHETIC 확장 벡터를 넣는다.
  run        model을 load하고 mode(load-only/core/extended)별 측정을 수행한다.
  aggregate  run 결과 디렉터리들을 요약 JSON/CSV로 합친다(stdlib만 사용).

model/torch/numpy/DB import는 함수 안에서만 수행해 sampler·aggregate·unit test가 가볍게 동작한다.
"""

import argparse
import csv
import hashlib
import json
import os
import sys
import threading
import time
from pathlib import Path

CGROUP = Path('/sys/fs/cgroup')
GIB = 1024 ** 3
MODEL_LOAD_TIMEOUT_SECONDS = 1200
REQUEST_TIMEOUT_SECONDS = 60
EXPLORATORY_P95_MAX_SAMPLES = 80
QUERY_TEXT = 'calm instrumental jazz music for a wedding'
AUDIO_FIXTURE_ID = 'M1-58.0s-mp3_cbr128'
SYNTHETIC_SEED = 20261203
SYNTHETIC_PREFIX = 'synthetic-'
DIMENSION = 1024
POOL_SHA256 = 'b7bd3522762fd83463bcef37fa3f27afa8d40f82267b0629b5b7e00bd7efd67a'
EXPECTED_PACKAGES = {
    'msclap': '1.3.3', 'torch': '2.1.2+cpu', 'torchaudio': '2.1.2+cpu', 'transformers': '4.35.2',
}
# 실험 조건 정의. 값은 docker run 인자에서 기대하는 cgroup 결과다.
CONDITIONS = {
    'A': {'memory_max': 1 * GIB, 'swap_max': 0},
    'B': {'memory_max': 1 * GIB, 'swap_max': 2 * GIB},
    'C': {'memory_max': 2 * GIB, 'swap_max': 0},
    'D': {'memory_max': 4 * GIB, 'swap_max': 0},
}


# ---------------------------------------------------------------- statistics

def percentile(values, quantile):
    """NSUAI-32와 같은 (n-1)q 위치의 선형 보간 percentile."""
    ordered = sorted(values)
    if not ordered:
        return None
    position = (len(ordered) - 1) * quantile
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def summarize(values, failures=0):
    """성공 표본 통계와 실패 수를 함께 반환한다. 실패를 표본에서 조용히 빼지 않도록 분리 기록한다."""
    values = list(values)
    return {
        'n': len(values), 'failed': failures,
        'mean': sum(values) / len(values) if values else None,
        'min': min(values) if values else None,
        'p50': percentile(values, 0.5), 'p95': percentile(values, 0.95),
        'max': max(values) if values else None,
        'p95_exploratory': len(values) <= EXPLORATORY_P95_MAX_SAMPLES,
    }


# ---------------------------------------------------------------- cgroup / host readers

def _read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return None


def _int_or_max(raw):
    if raw is None or raw == 'max':
        return raw
    return int(raw)


def parse_key_values(raw):
    """``key value`` 줄 형식(memory.events, memory.stat, cpu.stat)을 dict로 바꾼다."""
    result = {}
    for line in (raw or '').splitlines():
        parts = line.split()
        if len(parts) == 2:
            result[parts[0]] = int(parts[1])
    return result


def parse_proc_swaps(raw):
    """/proc/swaps의 장치별 크기·사용량(KiB)을 byte로 바꾼다."""
    devices = []
    for line in (raw or '').splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 4:
            devices.append({'filename': parts[0], 'type': parts[1],
                            'size_bytes': int(parts[2]) * 1024, 'used_bytes': int(parts[3]) * 1024})
    return devices


def parse_meminfo(raw):
    result = {}
    for line in (raw or '').splitlines():
        name, _, value = line.partition(':')
        if name in ('MemTotal', 'MemAvailable', 'SwapTotal', 'SwapFree'):
            result[name + '_bytes'] = int(value.split()[0]) * 1024
    return result


def cgroup_snapshot(base=CGROUP, proc=Path('/proc')):
    base = Path(base)
    stat = parse_key_values(_read(base / 'memory.stat'))
    return {
        'time': time.time(),
        'memory.max': _int_or_max(_read(base / 'memory.max')),
        'memory.swap.max': _int_or_max(_read(base / 'memory.swap.max')),
        'memory.current': _int_or_max(_read(base / 'memory.current')),
        'memory.peak': _int_or_max(_read(base / 'memory.peak')),
        'memory.swap.current': _int_or_max(_read(base / 'memory.swap.current')),
        'memory.swap.peak_exists': (base / 'memory.swap.peak').exists(),
        'memory.swap.peak': _int_or_max(_read(base / 'memory.swap.peak')),
        'memory.events': parse_key_values(_read(base / 'memory.events')),
        'memory.swap.events': parse_key_values(_read(base / 'memory.swap.events')),
        'memory.stat': {key: stat[key] for key in (
            'anon', 'file', 'kernel', 'shmem', 'pgfault', 'pgmajfault', 'pswpin', 'pswpout',
            'workingset_refault_anon', 'workingset_refault_file') if key in stat},
        'cpu.max': _read(base / 'cpu.max'),
        'cpu.stat': parse_key_values(_read(base / 'cpu.stat')),
        'proc_swaps': parse_proc_swaps(_read(Path(proc) / 'swaps')),
        'meminfo': parse_meminfo(_read(Path(proc) / 'meminfo')),
    }


def validate_condition(snapshot, condition):
    """실제 cgroup 한도와 VM swap 여유가 의도와 같은지 확인하고 INVALID 사유를 반환한다."""
    expected = CONDITIONS[condition]
    reasons = []
    if snapshot.get('memory.max') != expected['memory_max']:
        reasons.append(f"memory.max={snapshot.get('memory.max')} != {expected['memory_max']}")
    if snapshot.get('memory.swap.max') != expected['swap_max']:
        reasons.append(f"memory.swap.max={snapshot.get('memory.swap.max')} != {expected['swap_max']}")
    if expected['swap_max'] > 0:
        free = sum(d['size_bytes'] - d['used_bytes'] for d in snapshot.get('proc_swaps', []))
        if free < expected['swap_max']:
            reasons.append(f'VM swap free {free} < intended container swap {expected["swap_max"]}')
    return reasons


def process_rss():
    """container pid namespace 안의 process별 VmRSS/VmSwap 합과 최대값."""
    total_rss = total_swap = largest = 0
    for status in Path('/proc').glob('[0-9]*/status'):
        try:
            fields = {line.split(':')[0]: int(line.split()[1]) * 1024
                      for line in status.read_text().splitlines()
                      if line.startswith(('VmRSS:', 'VmSwap:'))}
        except (OSError, ValueError, IndexError):
            continue
        total_rss += fields.get('VmRSS', 0)
        total_swap += fields.get('VmSwap', 0)
        largest = max(largest, fields.get('VmRSS', 0))
    return {'rss_total_bytes': total_rss, 'vmswap_total_bytes': total_swap, 'rss_largest_bytes': largest}


def self_rss():
    fields = {}
    for line in Path('/proc/self/status').read_text().splitlines():
        if line.startswith(('VmRSS:', 'VmHWM:', 'VmSwap:')):
            fields[line.split(':')[0]] = int(line.split()[1]) * 1024
    return {'vmrss_bytes': fields.get('VmRSS'), 'vmhwm_bytes': fields.get('VmHWM'),
            'vmswap_bytes': fields.get('VmSwap')}


# ---------------------------------------------------------------- sampler process

SAMPLE_FIELDS = ('time', 'memory_current', 'swap_current', 'rss_total', 'vmswap_total', 'rss_largest',
                 'pgmajfault', 'cpu_usage_usec')


def sample_once(base=CGROUP):
    base = Path(base)
    stat = parse_key_values(_read(base / 'memory.stat'))
    cpu = parse_key_values(_read(base / 'cpu.stat'))
    rss = process_rss()
    return {
        'time': time.time(), 'memory_current': _int_or_max(_read(base / 'memory.current')),
        'swap_current': _int_or_max(_read(base / 'memory.swap.current')),
        'rss_total': rss['rss_total_bytes'], 'vmswap_total': rss['vmswap_total_bytes'],
        'rss_largest': rss['rss_largest_bytes'], 'pgmajfault': stat.get('pgmajfault'),
        'cpu_usage_usec': cpu.get('usage_usec'),
    }


def run_sampler(output, stop_file, interval, final_output, base=CGROUP, max_samples=None):
    """stop 파일이 생길 때까지 기록한다. OOM으로 측정 process가 죽어도 이 process는 남도록 분리한다."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with output.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=SAMPLE_FIELDS)
        writer.writeheader()
        while not Path(stop_file).exists() and (max_samples is None or count < max_samples):
            writer.writerow(sample_once(base))
            stream.flush()
            count += 1
            time.sleep(interval)
    Path(final_output).write_text(json.dumps(cgroup_snapshot(base), indent=2), encoding='utf-8')
    return count


# ---------------------------------------------------------------- shared model runtime (harness only)

class SharedModelRuntime:
    """하나의 generator를 여러 thread가 공유하도록 harness lock으로 직렬화한다(production 아님).

    lock 대기와 lock 안 처리 시간을 thread-local에 남겨 요청별로 분리 측정한다.
    """

    def __init__(self, generator, clock=time.perf_counter):
        self._generator = generator
        self._lock = threading.Lock()
        self._clock = clock
        self._local = threading.local()
        self._order_lock = threading.Lock()
        self._order = 0

    def generate(self, query_text):
        requested = self._clock()
        with self._lock:
            acquired = self._clock()
            with self._order_lock:
                self._order += 1
                order = self._order
            try:
                return self._generator.generate(query_text)
            finally:
                released = self._clock()
                self._local.timing = {'lock_wait': acquired - requested,
                                      'in_lock': released - acquired, 'lock_order': order}

    def pop_timing(self):
        timing = getattr(self._local, 'timing', None)
        self._local.timing = None
        return timing

    def reset_order(self):
        with self._order_lock:
            self._order = 0


def run_concurrent_round(request, concurrency, timeout, clock=time.perf_counter):
    """N개 thread를 barrier로 동시에 출발시키고 마지막 완료까지의 시간과 요청별 결과를 반환한다.

    request(index)는 dict를 반환해야 한다. 예외는 실패로 기록하고 표본에서 버리지 않는다.
    timeout 안에 끝나지 않은 thread가 있으면 timed_out=True를 반환한다(thread 강제 종료는 불가).

    round_total은 barrier 해제 직전 main thread가 찍은 공통 시작 시각부터 가장 늦은 완료 시각까지다.
    thread 깨어남이 늦은 요청의 대기도 포함하려고 요청별 자기 시작 시각을 쓰지 않는다.
    요청별로 절대 start/end(clock 값), 자기 시작 기준 total, schedule_delay(start - 공통 시작)를 남긴다.
    """
    barrier = threading.Barrier(concurrency + 1)
    results = [None] * concurrency

    def worker(index):
        barrier.wait()
        start = clock()
        try:
            outcome = request(index)
            results[index] = {'ok': True, **outcome, 'start': start, 'end': clock()}
        except Exception as error:  # 실험 기록용: 실패 유형을 남기고 계속 집계한다.
            results[index] = {'ok': False, 'error_type': type(error).__name__,
                              'error': str(error)[:200], 'start': start, 'end': clock()}

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(concurrency)]
    for thread in threads:
        thread.start()
    common_start = clock()
    barrier.wait()
    deadline = common_start + timeout
    for thread in threads:
        thread.join(max(0.0, deadline - clock()))
    timed_out = any(thread.is_alive() for thread in threads)
    requests = []
    for index, outcome in enumerate(results):
        if outcome is None:
            requests.append({'ok': False, 'error_type': 'Timeout', 'index': index})
            continue
        outcome = dict(outcome)
        outcome['index'] = index
        outcome['total'] = outcome['end'] - outcome['start']
        outcome['schedule_delay'] = outcome['start'] - common_start
        requests.append(outcome)
    ends = [r['end'] for r in requests if 'end' in r]
    round_total = max(ends) - common_start if ends else None
    return {'concurrency': concurrency, 'timed_out': timed_out, 'common_start': common_start,
            'round_total': round_total, 'round_total_basis': 'latest end - common start before barrier release',
            'requests': requests}


class Watchdog:
    """순차 요청이 cap을 넘으면 partial 결과를 남기고 process를 끝낸다(실험 중단 cap, 운영 timeout 아님)."""

    def __init__(self, on_timeout, clock=time.monotonic, poll=0.5):
        self._on_timeout = on_timeout
        self._clock = clock
        self._poll = poll
        self._deadline = None
        self._label = None
        self._guard = threading.Lock()
        self._stopped = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def arm(self, label, seconds):
        with self._guard:
            self._label, self._deadline = label, self._clock() + seconds

    def disarm(self):
        with self._guard:
            self._label, self._deadline = None, None

    def stop(self):
        self._stopped.set()

    def check(self):
        with self._guard:
            expired = self._deadline is not None and self._clock() > self._deadline
            label = self._label
        if expired:
            self._on_timeout(label)
        return expired

    def fire(self, label):
        self._on_timeout(label)

    def _loop(self):
        while not self._stopped.wait(self._poll):
            if self.check():
                return


# ---------------------------------------------------------------- input identity

def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def check_package_versions(versions):
    """기대 package와 다른 항목을 반환한다. 불일치 시 측정하지 않는다."""
    return {name: {'expected': expected, 'actual': versions.get(name)}
            for name, expected in EXPECTED_PACKAGES.items() if versions.get(name) != expected}


def installed_package_versions():
    import importlib.metadata as metadata
    versions = {}
    for name in ('msclap', 'torch', 'torchaudio', 'transformers', 'tokenizers', 'numpy', 'psycopg',
                 'soundfile'):
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    return versions


def configure_offline_cache(cache):
    """고정 model cache를 read-only로 사용하고 network 접근을 끈다(기존 실험과 같은 방식)."""
    for name in ('HF_HUB_CACHE', 'HUGGINGFACE_HUB_CACHE', 'TRANSFORMERS_CACHE'):
        os.environ[name] = str(cache)
    os.environ['HF_HUB_OFFLINE'] = '1'
    os.environ['TRANSFORMERS_OFFLINE'] = '1'


def model_file_hashes(cache):
    from app.embedding import text_embedding as text
    snapshot = Path(cache) / 'models--gpt2' / 'snapshots' / text.TEXT_ENCODER_REVISION
    files = {name: sha256_file(snapshot / name)
             for name in [*text.TEXT_ENCODER_TOKENIZER_FILE_SHA256, text.TEXT_ENCODER_MODEL_FILE]}
    checkpoint = (Path(cache) / 'models--microsoft--msclap' / 'snapshots'
                  / text.CALIBRATION_CHECKPOINT_REVISION / 'CLAP_weights_2023.pth')
    files['CLAP_weights_2023.pth'] = sha256_file(checkpoint)
    expected = {**text.TEXT_ENCODER_TOKENIZER_FILE_SHA256,
                text.TEXT_ENCODER_MODEL_FILE: text.TEXT_ENCODER_MODEL_SHA256,
                'CLAP_weights_2023.pth': text.CALIBRATION_CHECKPOINT_SHA256}
    mismatched = sorted(name for name in expected if files.get(name) != expected[name])
    return files, mismatched


def stored_audio_profile():
    """production AudioEmbeddingGenerator._profile과 같은 구조의 저장 profile(모델 load 없이 구성)."""
    import importlib.metadata as metadata
    from app.embedding import text_embedding as text
    from app.embedding.audio_embedding import PREPROCESSING_VERSION, AudioEmbeddingGenerator
    return {
        'model': 'MSCLAP', 'model_version': '2023',
        'checkpoint_revision': text.CALIBRATION_CHECKPOINT_REVISION,
        'checkpoint_sha256': text.CALIBRATION_CHECKPOINT_SHA256,
        'msclap_implementation': {
            'package_version': text.CALIBRATION_MSCLAP_PACKAGE_VERSION,
            'source_file_count': text.CALIBRATION_MSCLAP_SOURCE_FILE_COUNT,
            'source_sha256': text.CALIBRATION_MSCLAP_SOURCE_SHA256,
            'config_file': 'configs/config_2023.yml',
            'config_sha256': text.CALIBRATION_MSCLAP_CONFIG_SHA256,
        },
        'packages': {name: metadata.version(name) for name in ('msclap', 'torch', 'torchaudio')},
        'device': 'cpu', 'dimension': DIMENSION, 'dtype': 'torch.float32',
        'preprocessing_version': PREPROCESSING_VERSION,
        'preprocessing': AudioEmbeddingGenerator._preprocessing(),
    }


def load_real_vectors(pool_path, calibration_npz, new_npz):
    """NSUAI-54 run.py와 같은 규칙으로 후보 32개 저장 벡터를 SHA 검증 후 복원한다."""
    import numpy as np
    if sha256_file(pool_path) != POOL_SHA256:
        raise ValueError('canonical-keyphrase-pool-v2 SHA-256 mismatch')
    pool = json.loads(Path(pool_path).read_text(encoding='utf-8-sig'))
    sources = [Path(calibration_npz), Path(new_npz)]
    actual = [sha256_file(path) for path in sources]
    if actual != pool['embedding_sha256']:
        raise ValueError('stored audio embedding npz SHA-256 mismatch')
    archives = [np.load(path, allow_pickle=False) for path in sources]
    rows = []
    for index, sample in enumerate(pool['samples']):
        archive = archives[int(sample['embedding_source'].endswith('new-audio-embeddings.npz'))]
        row = sample['embedding_row_index']
        if archive['sample_ids'][row] != sample['sample_id'] or sample['candidate_order'] != index + 1:
            raise ValueError('stored audio embedding row identity mismatch')
        rows.append({'music_id': sample['candidate_id'], 'sample_id': sample['sample_id'],
                     'source_sha256': sample['source_sha256'],
                     'vector': archive['embeddings'][row].astype(np.float32)})
    if len(rows) != 32:
        raise ValueError('expected 32 stored audio vectors')
    return pool, rows, actual


def synthetic_vectors(count, seed=SYNTHETIC_SEED):
    import numpy as np
    rng = np.random.default_rng(seed)
    vectors = rng.standard_normal((count, DIMENSION), dtype=np.float32)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    return vectors.astype(np.float32)


def candidate_pairs(count):
    """규모 N 후보: 실제 32개를 먼저, 나머지는 SYNTHETIC 확장으로 채운다."""
    real = [(f'candidate-{i:03}', 1) for i in range(1, 33)]
    if count <= 32:
        return real[:count]
    return real + [(f'{SYNTHETIC_PREFIX}{i:05}', 1) for i in range(count - 32)]


# ---------------------------------------------------------------- prepare-db

def prepare_db(args):
    import numpy as np
    from psycopg.types.json import Jsonb
    from app.core.database import connect_database
    from app.repository.embedding_repository import generation_profile_sha256

    if os.environ.get('DB_HOST') != 'w1-demo-mem-pg':
        raise SystemExit('격리 DB(w1-demo-mem-pg)만 허용한다')
    pool, rows, npz_hashes = load_real_vectors(args.pool, args.calibration_npz, args.new_npz)
    profile = stored_audio_profile()
    pool_profile = pool['profile']
    for key in ('preprocessing_version', 'checkpoint_revision', 'checkpoint_sha256', 'model', 'model_version'):
        if pool_profile.get(key) != profile[key]:
            raise ValueError(f'pool profile {key} differs from current stored audio profile')
    if pool_profile.get('preprocessing') != profile['preprocessing']:
        raise ValueError('pool preprocessing differs from current stored audio profile')
    profile_sha = generation_profile_sha256(profile)
    synthetic = synthetic_vectors(args.synthetic_count)
    entries = [(row['music_id'], row['source_sha256'], row['vector'],
                {'source': 'NSUAI-54 canonical-keyphrase-pool-v2', 'sample_id': row['sample_id'],
                 'synthetic': False}) for row in rows]
    entries += [(f'{SYNTHETIC_PREFIX}{i:05}', hashlib.sha256(f'{SYNTHETIC_PREFIX}{i:05}'.encode()).hexdigest(),
                 vector, {'synthetic': True, 'seed': SYNTHETIC_SEED}) for i, vector in enumerate(synthetic)]
    with connect_database() as connection:
        existing = connection.execute('SELECT count(*) FROM ai_embeddings.audio_embeddings').fetchone()[0]
        if existing:
            raise SystemExit('격리 DB가 비어 있지 않다; 새 DB container에서만 적재한다')
        with connection.cursor() as cursor:
            for music_id, source, _, _ in entries:
                cursor.execute('INSERT INTO ai_embeddings.audio_sources VALUES (%s, 1, %s)', (music_id, source))
            with cursor.copy('''COPY ai_embeddings.audio_embeddings
                (music_id, audio_revision, source_sha256, model, model_version, preprocessing_version,
                 dimension, embedding, generation_profile, generation_profile_sha256, metadata)
                FROM STDIN''') as copy:
                for music_id, source, vector, metadata in entries:
                    copy.write_row((music_id, 1, source, profile['model'], profile['model_version'],
                                    profile['preprocessing_version'], DIMENSION,
                                    json.dumps(np.asarray(vector, dtype=np.float32).tolist()),
                                    Jsonb(profile), profile_sha, Jsonb(metadata)))
        connection.execute('ANALYZE ai_embeddings.audio_sources')
        connection.execute('ANALYZE ai_embeddings.audio_embeddings')
        connection.commit()
        counts = connection.execute('''SELECT
            (SELECT count(*) FROM ai_embeddings.audio_embeddings WHERE metadata->>'synthetic' = 'false'),
            (SELECT count(*) FROM ai_embeddings.audio_embeddings WHERE metadata->>'synthetic' = 'true')''').fetchone()
        versions = {'postgresql': connection.execute('SELECT version()').fetchone()[0],
                    'pgvector': connection.execute(
                        "SELECT extversion FROM pg_extension WHERE extname='vector'").fetchone()[0]}
    result = {'real_rows': counts[0], 'synthetic_rows': counts[1], 'synthetic_seed': SYNTHETIC_SEED,
              'pool_sha256': POOL_SHA256, 'npz_sha256': npz_hashes, 'stored_profile': profile,
              'stored_profile_sha256': profile_sha, **versions}
    Path(args.output).write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding='utf-8')
    print(json.dumps({k: result[k] for k in ('real_rows', 'synthetic_rows', 'pgvector')}))
    return 0


# ---------------------------------------------------------------- run

class RunRecorder:
    """phase별 결과를 즉시 파일에 써서 OOM/timeout으로 process가 죽어도 partial 결과를 남긴다."""

    def __init__(self, path, base):
        self.path = Path(path)
        self.base = base
        self.result = {'phases': [], 'status': 'running', 'errors': []}

    def write(self):
        tmp = self.path.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.result, indent=2, ensure_ascii=False, default=str), encoding='utf-8')
        tmp.replace(self.path)

    def phase(self, name):
        recorder = self

        class _Phase:
            def __enter__(self):
                self.entry = {'name': name, 'start_time': time.time(), 'before': cgroup_snapshot(recorder.base),
                              'rss_before': self_rss()}
                recorder.result['phases'].append(self.entry)
                recorder.write()
                return self.entry

            def __exit__(self, kind, error, _):
                self.entry.update(end_time=time.time(), after=cgroup_snapshot(recorder.base),
                                  rss_after=self_rss(), completed=kind is None)
                if kind is not None:
                    self.entry['error'] = f'{kind.__name__}: {error}'
                recorder.write()
                return False
        return _Phase()


def install_construction_counter():
    """msclap CLAP 생성 횟수를 harness에서 센다(app/ 수정 없음).

    app은 ``from msclap import CLAP``(실제 class는 CLAPWrapper)를 상속한 PinnedMSCLAP을 만들고
    그 __init__은 super().__init__으로 이 class의 __init__을 호출한다.
    """
    import msclap
    counts = {}
    wrapper_class = msclap.CLAP
    original = wrapper_class.__init__

    def counting_init(self, *args, **kwargs):
        name = type(self).__name__
        counts[name] = counts.get(name, 0) + 1
        return original(self, *args, **kwargs)

    wrapper_class.__init__ = counting_init
    return counts


def timed(function, *args):
    started = time.perf_counter()
    value = function(*args)
    return value, time.perf_counter() - started


def measure_db_block(pairs, query):
    """CandidateSearch.search()의 DB 구간을 그대로 재현해 접속·진단·ranking을 분리 측정한다."""
    from app.core.database import connect_database
    from app.matching.candidate_search import _select_all, _validate_ranking
    from app.repository.embedding_repository import AudioEmbeddingRepository
    repository = AudioEmbeddingRepository()
    t0 = time.perf_counter()
    with connect_database() as connection:
        t1 = time.perf_counter()
        connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
        diagnostics = repository.check_candidate_compatibility(connection, pairs, query)
        t2 = time.perf_counter()
        selected = _select_all(pairs, diagnostics)
        results = repository.rank_candidates(connection, selected, query)
        _validate_ranking(selected, results)
        t3 = time.perf_counter()
    t4 = time.perf_counter()
    return results, {'connect': t1 - t0, 'compatibility': t2 - t1, 'ranking': t3 - t2,
                     'close': t4 - t3, 'total': t4 - t0}


def sequential_samples(label, function, warmup, repetitions, watchdog):
    """warm-up 후 반복 측정. 실패도 표본 목록에 남긴다."""
    samples = []
    for iteration in range(-warmup, repetitions):
        watchdog.arm(f'{label}#{iteration}', REQUEST_TIMEOUT_SECONDS)
        started = time.perf_counter()
        try:
            detail = function() or {}
            sample = {'iteration': iteration, 'ok': True, 'seconds': time.perf_counter() - started, **detail}
        except Exception as error:
            sample = {'iteration': iteration, 'ok': False, 'seconds': time.perf_counter() - started,
                      'error_type': type(error).__name__, 'error': str(error)[:200]}
        finally:
            watchdog.disarm()
        samples.append(sample)
    return samples


def summarize_samples(samples, keys=('seconds',)):
    measured = [s for s in samples if s['iteration'] >= 0]
    ok = [s for s in measured if s['ok']]
    failures = len(measured) - len(ok)
    return {key: summarize([s[key] for s in ok if key in s], failures) for key in keys}


def run(args):
    process_start = time.time()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    recorder = RunRecorder(output / 'result.json', args.cgroup)
    result = recorder.result
    result.update(condition=args.condition, mode=args.mode, label=args.label,
                  concurrency_only=getattr(args, 'concurrency_only', False),
                  repository_commit=os.environ.get('REPO_COMMIT'), process_start_time=process_start,
                  container_start_time=args.container_start_time, query_text=QUERY_TEXT,
                  harness_sha256=sha256_file(__file__),
                  request_timeout_seconds=REQUEST_TIMEOUT_SECONDS,
                  model_load_timeout_seconds=MODEL_LOAD_TIMEOUT_SECONDS,
                  harness_note='shared-model lock is harness-only, not production code')
    start = cgroup_snapshot(args.cgroup)
    result['cgroup_start'] = start
    invalid = validate_condition(start, args.condition)
    result['condition_validity'] = {'valid': not invalid, 'reasons': invalid}
    recorder.write()
    if invalid:
        result['status'] = 'INVALID'
        recorder.write()
        return 2

    def abort(label):
        result['status'] = 'TIMEOUT'
        result['errors'].append({'type': 'timeout', 'label': label})
        result['cgroup_at_abort'] = cgroup_snapshot(args.cgroup)
        recorder.write()
        os._exit(5)

    watchdog = Watchdog(abort).start()
    versions = installed_package_versions()
    result['packages'] = versions
    mismatch = check_package_versions(versions)
    if mismatch:
        result['status'] = 'PACKAGE_MISMATCH'
        result['errors'].append({'type': 'package_mismatch', 'detail': mismatch})
        recorder.write()
        return 4
    configure_offline_cache(args.cache)

    with recorder.phase('import'):
        import_start = time.perf_counter()
        import torch
        counts = install_construction_counter()
        from app.embedding.text_embedding import TextEmbeddingGenerator
        result['import_seconds'] = time.perf_counter() - import_start
        result['torch_num_threads'] = torch.get_num_threads()

    with recorder.phase('model_load'):
        watchdog.arm('model_load', MODEL_LOAD_TIMEOUT_SECONDS)
        generator, load_seconds = timed(TextEmbeddingGenerator)
        watchdog.disarm()
        result['model_load_seconds'] = load_seconds
        result['process_start_to_ready_seconds'] = time.time() - process_start
        result['clap_constructions'] = dict(counts)
    result['model_identity'] = {
        'checkpoint_sha256': generator._checkpoint_sha256,
        'msclap_implementation': generator._msclap_implementation_identity,
        'text_encoder': generator._text_encoder_identity,
    }
    hashes, mismatched = model_file_hashes(args.cache)
    result['model_file_sha256'] = hashes
    if mismatched:
        result['status'] = 'MODEL_SHA_MISMATCH'
        result['errors'].append({'type': 'model_sha_mismatch', 'files': mismatched})
        recorder.write()
        return 4
    recorder.write()

    try:
        if args.mode == 'core':
            run_core(generator, recorder, watchdog, args)
        elif args.mode == 'extended':
            run_extended(generator, recorder, watchdog, args)
    except Exception as error:
        result['status'] = 'ERROR'
        result['errors'].append({'type': type(error).__name__, 'message': str(error)[:500]})
        result['cgroup_end'] = cgroup_snapshot(args.cgroup)
        recorder.write()
        raise

    result['clap_constructions'] = dict(counts)
    result['clap_construction_total'] = sum(counts.values())
    if counts != {'PinnedMSCLAP': 1}:
        result['errors'].append({'type': 'unexpected_model_constructions', 'detail': dict(counts)})
    result['cgroup_end'] = cgroup_snapshot(args.cgroup)
    result['status'] = 'COMPLETED' if not result['errors'] else 'COMPLETED_WITH_ERRORS'
    watchdog.stop()
    recorder.write()
    return 0


def run_core(generator, recorder, watchdog, args):
    from app.matching.candidate_search import CandidateSearch
    result = recorder.result
    pairs = candidate_pairs(32)

    runtime = SharedModelRuntime(generator)
    search = CandidateSearch(generator=runtime, repository=None)

    def search_once():
        started = time.perf_counter()
        ranking = search.search(QUERY_TEXT, pairs)
        total = time.perf_counter() - started
        timing = runtime.pop_timing() or {}
        if len(ranking) != 32:
            raise ValueError('unexpected ranking length')
        return {'total': total, 'lock_wait': timing.get('lock_wait'), 'text_in_lock': timing.get('in_lock'),
                'lock_order': timing.get('lock_order'),
                'after_text': total - (timing.get('lock_wait') or 0) - (timing.get('in_lock') or 0)}

    # 동시성 재측정 전용: Text/DB/단일 검색 단계를 건너뛰고 같은 요청 구성으로 동시성만 측정한다.
    if not args.concurrency_only:
        run_core_sequential(generator, recorder, watchdog, args, pairs, search_once)
    result['concurrency'] = {}
    for concurrency in args.concurrency:
        with recorder.phase(f'concurrency_{concurrency}'):
            rounds = []
            # round -1은 warm-up이며 통계에서 제외한다.
            for round_index in range(-1, args.concurrency_rounds):
                runtime.reset_order()
                outcome = run_concurrent_round(lambda _index: search_once(), concurrency,
                                               REQUEST_TIMEOUT_SECONDS)
                outcome['round'] = round_index
                rounds.append(outcome)
                if outcome['timed_out']:
                    result['concurrency'][str(concurrency)] = {'rounds': rounds}
                    watchdog.fire(f'concurrency_{concurrency}#round{round_index}')
            result['concurrency'][str(concurrency)] = {'rounds': rounds,
                                                       'summary': summarize_rounds(rounds)}
        recorder.write()


def run_core_sequential(generator, recorder, watchdog, args, pairs, search_once):
    import torch
    result = recorder.result

    with recorder.phase('text_warm'):
        reference = generator.generate(QUERY_TEXT)
        reference_vector = reference.vector.detach().clone()
        diffs = []

        def text_once():
            value = generator.generate(QUERY_TEXT)
            diffs.append(float((value.vector - reference_vector).abs().max()))
        samples = sequential_samples('text', text_once, args.text_warmup, args.text_repetitions, watchdog)
        result['text'] = {'samples': samples, 'summary': summarize_samples(samples),
                          'max_abs_diff_vs_first': max(diffs) if diffs else None}
    recorder.write()

    with recorder.phase('db_32_real'):
        samples = sequential_samples('db32', lambda: measure_db_block(pairs, reference)[1],
                                     args.db_warmup, args.db_repetitions, watchdog)
        ranking, _ = measure_db_block(pairs, reference)
        vectors = fetch_vectors(pairs)
        expected = torch.nn.functional.cosine_similarity(
            reference_vector.to(torch.float64), torch.tensor(vectors, dtype=torch.float64), dim=1).tolist()
        cosine_error = max(abs(row.raw_cosine - expected[int(row.music_id.split('-')[1]) - 1]) for row in ranking)
        result['db'] = {'32': {'samples': samples, 'kind': 'REAL (NSUAI-54 stored vectors)',
                               'summary': summarize_samples(samples, ('total', 'connect', 'compatibility',
                                                                      'ranking', 'close')),
                               'ranking_rows': len(ranking), 'max_cosine_abs_error_vs_float64': cosine_error,
                               'top3': [row.music_id for row in ranking[:3]]}}
    recorder.write()

    with recorder.phase('full_search'):
        samples = sequential_samples('search', search_once, args.search_warmup, args.search_repetitions, watchdog)
        result['full_search'] = {'samples': samples, 'summary': summarize_samples(
            samples, ('total', 'text_in_lock', 'after_text', 'lock_wait'))}
    recorder.write()


def summarize_rounds(rounds):
    measured = [r for r in rounds if r['round'] >= 0]
    requests = [q for r in measured for q in r['requests']]
    ok = [q for q in requests if q.get('ok')]
    failures = len(requests) - len(ok)
    summary = {key: summarize([q[key] for q in ok], failures)
               for key in ('total', 'lock_wait', 'text_in_lock', 'after_text')}
    # 공통 시작 시각 적용 이후 run에만 있는 필드다(이전 raw에는 없음).
    delays = [q['schedule_delay'] for q in ok if 'schedule_delay' in q]
    if delays:
        summary['schedule_delay'] = summarize(delays, failures)
    summary['round_total_to_last_completion'] = summarize(
        [r['round_total'] for r in measured if r['round_total'] is not None and
         all(q.get('ok') for q in r['requests'])],
        sum(1 for r in measured if not all(q.get('ok') for q in r['requests'])))
    # lock 획득 순서별 총 시간: N번째로 model을 쓴 요청이 얼마나 기다렸는지 본다.
    orders = sorted({q['lock_order'] for q in ok if q.get('lock_order') is not None})
    summary['total_by_lock_order'] = {
        str(order): summarize([q['total'] for q in ok if q.get('lock_order') == order]) for order in orders}
    summary['rounds'] = len(measured)
    summary['timeouts'] = sum(1 for r in measured if r['timed_out'])
    return summary


def fetch_vectors(pairs):
    from app.core.database import connect_database
    with connect_database() as connection:
        rows = connection.execute('''SELECT music_id, embedding::text FROM ai_embeddings.audio_embeddings
            WHERE music_id = ANY(%s) AND audio_revision = 1''', ([p[0] for p in pairs],)).fetchall()
    by_id = {music_id: json.loads(text) for music_id, text in rows}
    return [by_id[music_id] for music_id, _ in pairs]


def run_extended(generator, recorder, watchdog, args):
    from app.embedding.audio_embedding import AudioEmbeddingGenerator
    result = recorder.result
    manifest = json.loads(Path(args.audio_manifest).read_text(encoding='utf-8'))
    entry = next(item for item in manifest['fixtures'] if item['id'] == AUDIO_FIXTURE_ID)
    # manifest filename은 'fixtures/<name>' 형식이며 fixtures 디렉터리를 audio_root로 mount한다.
    audio_path = Path(args.audio_root) / Path(entry['filename']).name
    actual_sha = sha256_file(audio_path)
    result['audio_fixture'] = {'id': AUDIO_FIXTURE_ID, 'sha256': actual_sha,
                               'manifest_sha256': entry['sha256'], 'synthetic': True}
    if actual_sha != entry['sha256']:
        result['errors'].append({'type': 'audio_sha_mismatch'})
        recorder.write()
        return

    # 같은 PinnedMSCLAP instance를 재사용해 두 번째 model을 만들지 않는다.
    audio = AudioEmbeddingGenerator(model=generator._model.model)
    with recorder.phase('audio_warm'):
        samples = sequential_samples('audio', lambda: {'dimension': audio.generate(
            audio_path, expected_sha256=actual_sha).vector.shape[1]}, args.audio_warmup,
            args.audio_repetitions, watchdog)
        result['audio'] = {'samples': samples, 'summary': summarize_samples(samples)}
    recorder.write()

    query = generator.generate(QUERY_TEXT)
    result['db'] = {}
    for count in args.scales:
        pairs = candidate_pairs(count)
        with recorder.phase(f'db_{count}'):
            samples = sequential_samples(f'db{count}', lambda: measure_db_block(pairs, query)[1],
                                         args.db_warmup, args.db_repetitions, watchdog)
            result['db'][str(count)] = {
                'samples': samples,
                'kind': 'REAL (NSUAI-54 stored vectors)' if count <= 32
                else f'32 REAL + {count - 32} SYNTHETIC (seed {SYNTHETIC_SEED})',
                'summary': summarize_samples(samples, ('total', 'connect', 'compatibility', 'ranking', 'close'))}
        recorder.write()


# ---------------------------------------------------------------- aggregate

def load_samples_csv(path):
    with Path(path).open(encoding='utf-8') as stream:
        return [{key: float(value) if value not in ('', None) else None for key, value in row.items()}
                for row in csv.DictReader(stream)]


def window_max(samples, start, end, key):
    values = [s[key] for s in samples if s[key] is not None and start <= s['time'] <= end]
    return max(values) if values else None


def final_run_status(checkpoint_status, memory_events, exit_code):
    """중간 저장 상태가 running/빈 값이면 종료 근거로 최종 상태를 판정한다.

    oom_kill>0 또는 exit 137 → OOM_KILLED, 그 밖의 비정상 exit → FAILED, 근거 부족 → INCOMPLETE.
    측정 process가 직접 기록한 최종 상태(COMPLETED, TIMEOUT 등)는 그대로 둔다.
    """
    if checkpoint_status not in (None, '', 'running'):
        return checkpoint_status
    exit_code = None if exit_code in (None, '') else str(exit_code).strip()
    if (memory_events or {}).get('oom_kill', 0) > 0 or exit_code == '137':
        return 'OOM_KILLED'
    if exit_code is not None and exit_code != '0':
        return 'FAILED'
    return 'INCOMPLETE'


def aggregate_run(directory):
    """run 디렉터리 하나를 요약한다. sampler 최대값과 memory.peak는 서로 더하지 않는다."""
    directory = Path(directory)
    result_path = directory / 'result.json'
    result = json.loads(result_path.read_text(encoding='utf-8')) if result_path.exists() else {}
    samples = load_samples_csv(directory / 'samples.csv') if (directory / 'samples.csv').exists() else []
    final = json.loads((directory / 'sampler-final.json').read_text(encoding='utf-8')) \
        if (directory / 'sampler-final.json').exists() else {}
    exit_code = (directory / 'exit_code').read_text().strip() if (directory / 'exit_code').exists() else None
    events = final.get('memory.events', {})
    summary = {
        'run': directory.name, 'condition': result.get('condition'), 'mode': result.get('mode'),
        'status': final_run_status(result.get('status'), events, exit_code),
        'checkpoint_status': result.get('status'),
        'concurrency_only': result.get('concurrency_only', False),
        'exit_code': exit_code,
        'oom_kill': events.get('oom_kill'), 'oom': events.get('oom'), 'memory_events': events,
        'memory_peak_bytes': final.get('memory.peak'),
        'swap_peak_bytes': final.get('memory.swap.peak'),
        'sampled_max_memory_current_bytes': max((s['memory_current'] for s in samples
                                                 if s['memory_current'] is not None), default=None),
        'sampled_max_swap_current_bytes': max((s['swap_current'] for s in samples
                                               if s['swap_current'] is not None), default=None),
        'sampled_max_rss_total_bytes': max((s['rss_total'] for s in samples if s['rss_total'] is not None),
                                           default=None),
        'sample_count': len(samples),
        'pgmajfault_delta': (samples[-1]['pgmajfault'] - samples[0]['pgmajfault'])
        if len(samples) > 1 and samples[0]['pgmajfault'] is not None else None,
        'cpu_usage_seconds': (samples[-1]['cpu_usage_usec'] - samples[0]['cpu_usage_usec']) / 1e6
        if len(samples) > 1 and samples[0]['cpu_usage_usec'] is not None else None,
        'model_load_seconds': result.get('model_load_seconds'),
        'import_seconds': result.get('import_seconds'),
        'process_start_to_ready_seconds': result.get('process_start_to_ready_seconds'),
        'clap_constructions': result.get('clap_constructions'),
        'condition_validity': result.get('condition_validity'),
        'cgroup_limits': {key: (result.get('cgroup_start') or final).get(key)
                          for key in ('memory.max', 'memory.swap.max', 'cpu.max')},
        'proc_swaps_start': (result.get('cgroup_start') or {}).get('proc_swaps'),
        'phases': [],
    }
    for phase in result.get('phases', []):
        end = phase.get('end_time') or (samples[-1]['time'] if samples else phase['start_time'])
        summary['phases'].append({
            'name': phase['name'], 'completed': phase.get('completed', False),
            'seconds': end - phase['start_time'],
            'max_memory_current_bytes': window_max(samples, phase['start_time'], end, 'memory_current'),
            'max_swap_current_bytes': window_max(samples, phase['start_time'], end, 'swap_current'),
            'error': phase.get('error'),
        })
    for key in ('text', 'full_search', 'audio'):
        if key in result:
            summary[key] = result[key]['summary']
    if 'db' in result:
        summary['db'] = {count: {'kind': value['kind'], **value['summary']} for count, value in result['db'].items()}
    if 'concurrency' in result:
        summary['concurrency'] = {n: value.get('summary') for n, value in result['concurrency'].items()}
    for key in ('text', 'db'):
        if key == 'text' and 'text' in result:
            summary['text_max_abs_diff_vs_first'] = result['text'].get('max_abs_diff_vs_first')
        if key == 'db' and '32' in result.get('db', {}):
            summary['db32_max_cosine_abs_error'] = result['db']['32'].get('max_cosine_abs_error_vs_float64')
    summary['errors'] = result.get('errors', [])
    return summary


SUMMARY_CSV_FIELDS = ('condition', 'run', 'mode', 'metric', 'n', 'failed', 'p50', 'p95', 'max', 'mean',
                      'p95_exploratory')


def summary_rows(runs):
    rows = []

    def add(run, metric, stats):
        if stats and 'n' in stats:
            rows.append({'condition': run['condition'], 'run': run['run'], 'mode': run['mode'], 'metric': metric,
                         **{key: stats.get(key) for key in ('n', 'failed', 'p50', 'p95', 'max', 'mean',
                                                            'p95_exploratory')}})
    for run in runs:
        for key in ('text', 'audio'):
            add(run, f'{key}_seconds', (run.get(key) or {}).get('seconds'))
        for key, stats in (run.get('full_search') or {}).items():
            add(run, f'full_search_{key}_seconds', stats)
        for count, value in (run.get('db') or {}).items():
            for key in ('total', 'compatibility', 'ranking', 'connect'):
                add(run, f'db{count}_{key}_seconds', value.get(key))
        for n, value in (run.get('concurrency') or {}).items():
            for key, stats in (value or {}).items():
                if isinstance(stats, dict):
                    add(run, f'concurrency{n}_{key}_seconds', stats)
            for order, stats in ((value or {}).get('total_by_lock_order') or {}).items():
                add(run, f'concurrency{n}_total_lock_order{order}_seconds', stats)
    return rows


def aggregate(args):
    runs = []
    for directory in sorted(Path(args.runs).glob('*/*')):
        if directory.is_dir() and (directory / 'exit_code').exists():
            runs.append(aggregate_run(directory))
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    payload = {'generated_time': time.time(), 'runs': runs}
    if args.extra and Path(args.extra).exists():
        payload['external'] = json.loads(Path(args.extra).read_text(encoding='utf-8'))
    (output / 'results.json').write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding='utf-8')
    with (output / 'summary.csv').open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=SUMMARY_CSV_FIELDS)
        writer.writeheader()
        writer.writerows(summary_rows(runs))
    print(f'aggregated {len(runs)} runs')
    return 0


# ---------------------------------------------------------------- CLI

def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)

    sample = sub.add_parser('sample')
    sample.add_argument('--output', required=True)
    sample.add_argument('--stop-file', required=True)
    sample.add_argument('--final-output', required=True)
    sample.add_argument('--interval', type=float, default=0.1)

    prepare = sub.add_parser('prepare-db')
    prepare.add_argument('--pool', required=True)
    prepare.add_argument('--calibration-npz', required=True)
    prepare.add_argument('--new-npz', required=True)
    prepare.add_argument('--synthetic-count', type=int, default=968)
    prepare.add_argument('--output', required=True)

    run_parser = sub.add_parser('run')
    run_parser.add_argument('--condition', choices=sorted(CONDITIONS), required=True)
    run_parser.add_argument('--mode', choices=('load-only', 'core', 'extended'), required=True)
    run_parser.add_argument('--label', required=True)
    run_parser.add_argument('--output', required=True)
    run_parser.add_argument('--cache', default='/model-cache')
    run_parser.add_argument('--cgroup', default=str(CGROUP))
    run_parser.add_argument('--container-start-time', type=float)
    run_parser.add_argument('--text-warmup', type=int, default=3)
    run_parser.add_argument('--text-repetitions', type=int, default=30)
    run_parser.add_argument('--db-warmup', type=int, default=3)
    run_parser.add_argument('--db-repetitions', type=int, default=30)
    run_parser.add_argument('--search-warmup', type=int, default=3)
    run_parser.add_argument('--search-repetitions', type=int, default=30)
    run_parser.add_argument('--concurrency', type=int, nargs='+', default=[1, 2, 4])
    run_parser.add_argument('--concurrency-rounds', type=int, default=20)
    run_parser.add_argument('--concurrency-only', action='store_true',
                            help='core mode에서 Text/DB/단일 검색 단계를 건너뛰고 동시성만 측정한다')
    run_parser.add_argument('--audio-warmup', type=int, default=1)
    run_parser.add_argument('--audio-repetitions', type=int, default=10)
    run_parser.add_argument('--scales', type=int, nargs='+', default=[32, 100, 1000])
    run_parser.add_argument('--audio-manifest',
                            default='docs/experiments/audio-format-decoding-validation/manifest.json')
    run_parser.add_argument('--audio-root', default='/audio')

    agg = sub.add_parser('aggregate')
    agg.add_argument('--runs', required=True)
    agg.add_argument('--output', required=True)
    agg.add_argument('--extra')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == 'sample':
        run_sampler(args.output, args.stop_file, args.interval, args.final_output)
        return 0
    if args.command == 'prepare-db':
        return prepare_db(args)
    if args.command == 'run':
        args.cgroup = Path(args.cgroup)
        return run(args)
    return aggregate(args)


if __name__ == '__main__':
    sys.exit(main())
