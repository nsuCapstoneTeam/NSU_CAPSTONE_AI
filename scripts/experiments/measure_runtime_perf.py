"""W2 ModelRuntime을 실제 uvicorn으로 띄워 startup·메모리·지연·guard 대기를 재는 실험 도구(실험 전용).

측정 대상은 production ``app.main.app``(lifespan → ``ModelRuntime``)이다. HTTP 업무 API가 없으므로
측정 요청은 같은 process의 측정 thread가 ``app.state.model_runtime``의 생성기를 직접 호출해 넣는다.
따라서 HTTP 계층·직렬화 성능이 아니며 AWS 성능도 아니다.

production 코드는 바꾸지 않는다. 계측은 harness가 설치하는 기록용 wrapper뿐이다.
  - ``InferenceGuard.__enter__``/``__exit__``: 대기·guard 안 시간, 획득 순서, 추론 thread의
    ``torch.get_num_threads()``를 기록하고 원래 함수를 그대로 호출한다(예외도 그대로 전파).
  - ``ModelRuntime._load``: 시작·종료 시각과 loader thread의 ``torch.get_num_threads()``를 기록한다.
  - ``app.inference.model_runtime`` logger handler: READY 로그 시각을 기록한다.
  - msclap ``CLAP.__init__``: W1과 같은 모델 생성 횟수 counter.

하위 명령:
  probe     별도 process. ``/health/live``·``/health/ready``를 polling해 첫 200 시각을 기록한다.
  serve     계측 설치 → uvicorn 실행 → 측정 thread workload → graceful shutdown.
  overhead  guard 계측 wrapper의 호출당 overhead를 잰다(모델 불필요).
  app-tree  app/ 디렉터리의 git tree id를 파일 내용으로 계산한다(git 불필요).
  aggregate run 디렉터리들을 results.json/summary.csv로 합친다.
  render    results.json으로 README의 생성 표 블록을 다시 쓴다.
  verify    README 생성 표·summary.csv가 results.json과 일치하는지 확인한다.

sampler와 격리 DB 적재는 W1(``measure_demo_memory``)의 ``sample``·``prepare-db``를 그대로 쓴다.
"""

import argparse
import csv
import functools
import hashlib
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

from scripts.experiments import measure_demo_memory as w1

HARNESS_START_TIME = time.time()

# 실험 기준 production 코드: commit 323c949의 app/ tree (PR #105 Head f6b9ff5의 app/ tree와 동일, Main 확인).
EXPECTED_APP_TREE = 'b95b1b34ab789751eb74eb03619636b271062ece'
EXPECTED_CPU_MAX = '200000 100000'
MEMORY_CONDITIONS = ('B', 'C')
THREAD_CONDITIONS = ('unset', '1', '2', '4')
READY_LOG_MESSAGE = 'MSCLAP model runtime is ready.'
READY_CROSSCHECK_TOLERANCE_SECONDS = 0.1
STATE_POLL_SECONDS = 0.02
IDLE_SECONDS = 10.0
RUNTIME_WAIT_SECONDS = 60.0


# ---------------------------------------------------------------- small helpers

def torch_threads():
    """현재 thread에서 본 torch intra-op thread 설정값. OS thread 수나 CPU 사용량이 아니다."""
    try:
        import torch
    except ImportError:
        return None
    return torch.get_num_threads()


def process_start_epoch(proc=Path('/proc'), pid='self'):
    """커널 기록 process 시작 시각(epoch 초, clock tick 해상도)."""
    stat = (Path(proc) / str(pid) / 'stat').read_text()
    fields = stat[stat.rindex(')') + 2:].split()
    start_ticks = int(fields[19])
    btime = next(int(line.split()[1]) for line in (Path(proc) / 'stat').read_text().splitlines()
                 if line.startswith('btime '))
    return btime + start_ticks / os.sysconf('SC_CLK_TCK')


def git_tree_id(path):
    """디렉터리의 git tree object id를 파일 내용으로 계산한다(모든 파일을 100644 blob으로 본다)."""
    path = Path(path)
    entries = []
    for child in path.iterdir():
        if child.is_dir():
            entries.append((child.name + '/', b'40000', child.name, bytes.fromhex(git_tree_id(child))))
        else:
            data = child.read_bytes()
            blob = hashlib.sha1(b'blob %d\0' % len(data) + data).digest()
            entries.append((child.name, b'100644', child.name, blob))
    body = b''.join(mode + b' ' + name.encode() + b'\0' + digest
                    for _, mode, name, digest in sorted(entries, key=lambda e: e[0].encode()))
    return hashlib.sha1(b'tree %d\0' % len(body) + body).hexdigest()


def validate_runtime_condition(snapshot, condition):
    """W1 cgroup 판정에 cpu quota와 B의 시작 시 VM swap 사용량 0 확인을 더한다."""
    reasons = list(w1.validate_condition(snapshot, condition))
    if snapshot.get('cpu.max') != EXPECTED_CPU_MAX:
        reasons.append(f"cpu.max={snapshot.get('cpu.max')!r} != {EXPECTED_CPU_MAX!r}")
    if w1.CONDITIONS[condition]['swap_max'] > 0:
        used = sum(d['used_bytes'] for d in snapshot.get('proc_swaps', []))
        if used:
            reasons.append(f'VM swap already used at start: {used} bytes')
    return reasons


def parse_thread_condition(value):
    if value not in THREAD_CONDITIONS:
        raise ValueError(f'thread condition must be one of {THREAD_CONDITIONS}')
    return None if value == 'unset' else int(value)


def check_thread_application(expected, inference_values, loader_after):
    """명시적 설정이 있으면 실제 추론 thread와 loader의 값이 모두 같아야 한다."""
    if expected is None:
        return {'applicable': False, 'ok': True, 'mismatches': []}
    mismatches = [{'where': label, 'value': value} for label, values in sorted(inference_values.items())
                  for value in values if value != expected]
    if loader_after != expected:
        mismatches.append({'where': 'loader_after_load', 'value': loader_after})
    if not inference_values:
        mismatches.append({'where': 'inference', 'value': None, 'note': 'no inference thread observed'})
    return {'applicable': True, 'ok': not mismatches, 'mismatches': mismatches}


# ---------------------------------------------------------------- guard instrumentation

class GuardRecorder:
    """InferenceGuard 진입·해제를 기록만 하는 wrapper. guard의 lock·예외 동작은 원래 함수가 그대로 수행한다."""

    def __init__(self, clock=time.perf_counter, thread_probe=torch_threads):
        self.records = []
        self._clock = clock
        self._thread_probe = thread_probe
        self._lock = threading.Lock()
        self._order = 0
        self._local = threading.local()
        self._installed = None

    # 요청 thread가 자기 label과 수집 목록을 지정한다.
    @contextmanager
    def collect(self, label, on_acquire=None):
        previous = getattr(self._local, 'context', None)
        context = {'label': label, 'entries': [], 'on_acquire': on_acquire}
        self._local.context = context
        try:
            yield context['entries']
        finally:
            self._local.context = previous

    def reset_order(self):
        with self._lock:
            self._order = 0

    def install(self, guard_class):
        if self._installed is not None:
            raise RuntimeError('GuardRecorder is already installed')
        original_enter, original_exit = guard_class.__enter__, guard_class.__exit__
        recorder = self

        @functools.wraps(original_enter)
        def enter(guard):
            context = getattr(recorder._local, 'context', None)
            requested = recorder._clock()
            try:
                result = original_enter(guard)
            except BaseException as error:
                recorder._append({'label': context['label'] if context else 'unlabeled', 'ok': False,
                                  'error_type': type(error).__name__, 'requested': requested,
                                  'failed_at': recorder._clock(), 'thread': threading.current_thread().name},
                                 context)
                raise
            acquired = recorder._clock()
            with recorder._lock:
                recorder._order += 1
                order = recorder._order
            entry = {'label': context['label'] if context else 'unlabeled', 'ok': True, 'requested': requested,
                     'acquired': acquired, 'lock_wait': acquired - requested, 'lock_order': order,
                     'thread': threading.current_thread().name,
                     'torch_threads_at_acquire': recorder._thread_probe()}
            stack = getattr(recorder._local, 'stack', None)
            if stack is None:
                stack = recorder._local.stack = []
            stack.append((entry, context))
            if context and context['on_acquire'] is not None:
                context['on_acquire'](entry)
            return result

        @functools.wraps(original_exit)
        def exit_(guard, exc_type, exc, traceback):
            stack = getattr(recorder._local, 'stack', None)
            item = stack.pop() if stack else None
            if item is not None:
                entry, context = item
                entry['released'] = recorder._clock()
                entry['in_guard'] = entry['released'] - entry['acquired']
                entry['torch_threads_at_release'] = recorder._thread_probe()
                entry['body_error'] = exc_type.__name__ if exc_type else None
            try:
                return original_exit(guard, exc_type, exc, traceback)
            finally:
                if item is not None:
                    recorder._append(entry, context)

        guard_class.__enter__, guard_class.__exit__ = enter, exit_
        self._installed = (guard_class, original_enter, original_exit)
        return self

    def uninstall(self):
        if self._installed is None:
            return
        guard_class, original_enter, original_exit = self._installed
        guard_class.__enter__, guard_class.__exit__ = original_enter, original_exit
        self._installed = None

    def _append(self, entry, context):
        with self._lock:
            self.records.append(entry)
        if context is not None:
            context['entries'].append(entry)

    def threads_by_label(self):
        values = {}
        for entry in list(self.records):
            for key in ('torch_threads_at_acquire', 'torch_threads_at_release'):
                if entry.get(key) is not None:
                    values.setdefault(entry['label'], set()).add(entry[key])
        return {label: sorted(found) for label, found in values.items()}


def install_load_timer(runtime_class, record, clock=time.time, thread_probe=torch_threads):
    """ModelRuntime._load를 감싸 시작·종료 시각과 loader thread의 torch thread 값을 기록한다."""
    original = runtime_class._load

    @functools.wraps(original)
    def timed_load(runtime):
        record['start'] = clock()
        record['thread'] = threading.current_thread().name
        record['torch_threads_before'] = thread_probe()
        try:
            return original(runtime)
        finally:
            record['end'] = clock()
            record['seconds'] = record['end'] - record['start']
            record['torch_threads_after'] = thread_probe()
            record['state_after'] = getattr(getattr(runtime, 'state', None), 'value', None)

    runtime_class._load = timed_load
    return lambda: setattr(runtime_class, '_load', original)


class LogRecorder(logging.Handler):
    """runtime logger의 record 시각과 메시지를 기록한다(출력 형식은 바꾸지 않는다)."""

    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append({'time': record.created, 'level': record.levelname, 'message': record.getMessage()})

    def first_time(self, message):
        return next((r['time'] for r in self.records if r['message'] == message), None)


def attach_runtime_log_recorder(logger_name='app.inference.model_runtime'):
    recorder = LogRecorder()
    logger = logging.getLogger(logger_name)
    logger.addHandler(recorder)
    if logger.level == logging.NOTSET or logger.level > logging.INFO:
        # root에는 handler가 없으므로 INFO record는 기존 출력(lastResort, WARNING 이상)에 영향이 없다.
        logger.setLevel(logging.INFO)
    return recorder


class StatePoller:
    """runtime.state를 주기적으로 읽어 각 상태를 처음 본 시각을 기록한다(READY 교차 검증용)."""

    def __init__(self, read_state, interval=STATE_POLL_SECONDS, clock=time.time):
        self._read_state = read_state
        self._interval = interval
        self._clock = clock
        self.first_seen = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name='perf-state-poller', daemon=True)

    def start(self):
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._thread.join(2)

    def poll_once(self):
        state = self._read_state()
        name = getattr(state, 'value', state)
        if name is not None and name not in self.first_seen:
            self.first_seen[name] = self._clock()
        return name

    def _loop(self):
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self._interval)


def wait_for(predicate, timeout, interval=0.005):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            return False
        time.sleep(interval)
    return True


def ready_crosscheck(log_ready_time, polled_ready_time, tolerance=READY_CROSSCHECK_TOLERANCE_SECONDS):
    if log_ready_time is None or polled_ready_time is None:
        return {'ok': False, 'difference_seconds': None}
    difference = polled_ready_time - log_ready_time
    # state 전이 직후 lock 밖에서 로그를 남기므로 polling이 로그보다 약간 앞설 수도 있다.
    # 차이가 polling 간격+여유를 넘으면 두 판정 근거가 어긋난 것으로 본다.
    return {'ok': abs(difference) <= tolerance, 'difference_seconds': difference}


# ---------------------------------------------------------------- health probe (separate process)

def http_status(url, timeout):
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            response.read()
            return response.status, time.perf_counter() - started, None
    except urllib.error.HTTPError as error:
        return error.code, time.perf_counter() - started, None
    except Exception as error:  # 연결 거부·timeout은 시도로 기록한다.
        return None, time.perf_counter() - started, type(error).__name__


PROBE_FIELDS = ('time', 'endpoint', 'status', 'latency', 'error')


def run_probe(base_url, output, summary_output, stop_file, live_interval=0.05, ready_interval=0.1,
              slow_interval=1.0, timeout=1.0, request=http_status, clock=time.time, sleep=time.sleep,
              max_iterations=None):
    """첫 200을 볼 때까지 live 50ms·ready 100ms로, 둘 다 본 뒤에는 1초 간격으로 polling한다."""
    intervals = {'live': live_interval, 'ready': ready_interval}
    next_due = {'live': 0.0, 'ready': 0.0}
    first_200 = {'live': None, 'ready': None}
    attempts = {'live': 0, 'ready': 0}
    iterations = 0
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=PROBE_FIELDS)
        writer.writeheader()
        while not Path(stop_file).exists() and (max_iterations is None or iterations < max_iterations):
            iterations += 1
            for endpoint in ('live', 'ready'):
                now = clock()
                if now < next_due[endpoint]:
                    continue
                status, latency, error = request(f'{base_url}/health/{endpoint}', timeout)
                attempts[endpoint] += 1
                writer.writerow({'time': now, 'endpoint': endpoint, 'status': status, 'latency': latency,
                                 'error': error})
                if status == 200 and first_200[endpoint] is None:
                    first_200[endpoint] = now
                slow = all(value is not None for value in first_200.values())
                next_due[endpoint] = now + (slow_interval if slow else intervals[endpoint])
            stream.flush()
            sleep(min(intervals.values()) / 2)
    summary = {'first_200_time': first_200, 'attempts': attempts,
               'intervals': {'live': live_interval, 'ready': ready_interval, 'after_first_200': slow_interval},
               'timeout': timeout}
    Path(summary_output).write_text(json.dumps(summary, indent=2), encoding='utf-8')
    return summary


# ---------------------------------------------------------------- workload helpers

def request_fields(total, entries, label):
    """요청 하나의 guard 기록을 W1 동시성 필드명(lock_wait, text_in_lock, after_text, lock_order)으로 맞춘다."""
    own = [e for e in entries if e['label'] == label and e.get('ok')]
    if len(own) != 1:
        raise RuntimeError(f'expected one {label} guard entry, got {len(own)}')
    entry = own[0]
    return {'total': total, 'lock_wait': entry['lock_wait'], 'text_in_lock': entry['in_guard'],
            'after_text': total - entry['lock_wait'] - entry['in_guard'], 'lock_order': entry['lock_order'],
            'torch_threads': entry.get('torch_threads_at_acquire')}


def run_mixed_round(audio_request, text_request, concurrency, timeout, clock=time.perf_counter):
    """Audio가 공유 guard를 실제 획득한 직후 공통 시작 시각을 찍고 Text N개를 출발시킨다.

    audio_request(on_acquire)는 guard 획득 때 on_acquire(entry)를 호출해야 한다.
    Text 쪽은 W1 ``run_concurrent_round``(공통 시작 시각 → 마지막 완료)를 그대로 쓴다.
    """
    acquired = threading.Event()
    holder = {}
    audio = {}

    def on_acquire(entry):
        # 같은 dict를 보관해 guard 해제 시각(released)도 나중에 읽는다.
        holder['entry'] = entry
        acquired.set()

    def audio_worker():
        start = clock()
        try:
            audio.update(ok=True, **(audio_request(on_acquire) or {}))
        except Exception as error:  # 실험 기록용
            audio.update(ok=False, error_type=type(error).__name__, error=str(error)[:200])
        audio.update(start=start, end=clock())

    thread = threading.Thread(target=audio_worker, name='perf-mixed-audio', daemon=True)
    thread.start()
    if not acquired.wait(timeout):
        thread.join(timeout)
        return {'concurrency': concurrency, 'audio_guard_acquired': False, 'audio': audio, 'requests': [],
                'timed_out': thread.is_alive(), 'round_total': None, 'common_start': None}
    outcome = w1.run_concurrent_round(lambda _index: text_request(), concurrency, timeout, clock)
    thread.join(max(0.0, timeout))
    entry = holder['entry']
    outcome['audio_guard_acquired'] = True
    outcome['audio_acquired'] = entry['acquired']
    outcome['audio_released'] = entry.get('released')
    outcome['audio_acquired_to_common_start'] = outcome['common_start'] - entry['acquired']
    outcome['audio'] = audio
    outcome['audio_remaining_after_common_start'] = (
        entry['released'] - outcome['common_start'] if entry.get('released') is not None else None)
    if thread.is_alive():
        outcome['timed_out'] = True
    return outcome


def mixed_round_valid(outcome):
    """Audio가 guard를 잡고 끝까지 성공한 round만 정상 경합 측정이다."""
    return bool(outcome.get('audio_guard_acquired')) and bool((outcome.get('audio') or {}).get('ok'))


def summarize_mixed_rounds(rounds):
    """Audio가 실패한(guard 미획득 포함) round는 실패한 경합 측정으로 세고 Text 통계에서 뺀다.

    round raw는 그대로 두고, 실패 사유와 빠진 Text 요청 수를 summary에 남긴다.
    """
    measured = [r for r in rounds if r['round'] >= 0]
    failed_rounds = [r for r in measured if not mixed_round_valid(r)]
    summary = w1.summarize_rounds([r for r in measured if mixed_round_valid(r)])
    excluded_requests = sum(len(r.get('requests') or []) for r in failed_rounds)
    for key in ('total', 'lock_wait', 'text_in_lock', 'after_text', 'schedule_delay'):
        if key in summary:
            summary[key]['failed'] += excluded_requests
    summary['round_total_to_last_completion']['failed'] += len(failed_rounds)
    summary['rounds'] = len(measured)
    summary['failed_contention_rounds'] = len(failed_rounds)
    summary['excluded_text_requests'] = excluded_requests
    summary['failed_contention'] = [
        {'round': r['round'], 'audio_guard_acquired': bool(r.get('audio_guard_acquired')),
         'error_type': (r.get('audio') or {}).get('error_type'), 'error': (r.get('audio') or {}).get('error'),
         'text_requests': len(r.get('requests') or [])} for r in failed_rounds]
    audio_ok = [r['audio'] for r in measured if r['audio'].get('ok')]
    summary['audio_total'] = w1.summarize([a['total'] for a in audio_ok if 'total' in a],
                                          len(measured) - len(audio_ok))
    summary['audio_in_guard'] = w1.summarize([a['in_guard'] for a in audio_ok if a.get('in_guard') is not None])
    summary['audio_remaining_after_common_start'] = w1.summarize(
        [r['audio_remaining_after_common_start'] for r in measured
         if r.get('audio_remaining_after_common_start') is not None])
    summary['audio_acquired_to_common_start'] = w1.summarize(
        [r['audio_acquired_to_common_start'] for r in measured if r.get('audio_acquired_to_common_start') is not None])
    summary['audio_guard_not_acquired'] = sum(1 for r in measured if not r.get('audio_guard_acquired'))
    summary['audio_failed_after_guard'] = sum(1 for r in measured
                                              if r.get('audio_guard_acquired') and not r['audio'].get('ok'))
    summary['timeouts'] = sum(1 for r in measured if r.get('timed_out'))
    return summary


# ---------------------------------------------------------------- fake model (dry-run only)

class _FakeTextResult:
    def __init__(self):
        import torch
        self.vector = torch.zeros((1, 4))
        self.metadata = {'fake': True}


class FakeTextGenerator:
    """사전 실행 전용. 주입된 production guard를 잡고 잠시 멈춘다. 실제 Embedding이 아니다."""

    def __init__(self, model=None, *, inference_guard, seconds=0.05):
        self._guard = inference_guard
        self._seconds = seconds

    def generate(self, query_text):
        with self._guard:
            import torch
            torch.ones(64, 64) @ torch.ones(64, 64)
            time.sleep(self._seconds)
        return _FakeTextResult()


class FakeAudioGenerator:
    def __init__(self, model=None, *, inference_guard, decode_seconds=0.2, seconds=0.6):
        self._guard = inference_guard
        self._decode_seconds = decode_seconds
        self._seconds = seconds

    def generate(self, audio_path, *, expected_sha256=None):
        time.sleep(self._decode_seconds)
        with self._guard:
            import torch
            torch.ones(64, 64) @ torch.ones(64, 64)
            time.sleep(self._seconds)
        return _FakeTextResult()


class FakeSearch:
    """사전 실행 전용 검색: fake Text 생성 + 격리 DB에서 후보 행 수 확인(DB 연결 검증)."""

    def __init__(self, generator):
        self.generator = generator

    def search(self, canonical_text, candidates):
        from app.core.database import connect_database
        self.generator.generate(canonical_text)
        with connect_database() as connection:
            count = connection.execute(
                'SELECT count(*) FROM ai_embeddings.audio_embeddings WHERE music_id = ANY(%s)',
                ([music_id for music_id, _ in candidates],)).fetchone()[0]
        if count != len(candidates):
            raise ValueError('fake search candidate count mismatch')
        return list(range(count))


def fake_model_loader(seconds):
    time.sleep(seconds)
    from types import SimpleNamespace
    return SimpleNamespace(model=None)


# ---------------------------------------------------------------- serve

def environment_checks(args, result):
    """실행 전 판정. 사유가 있으면 서버를 띄우지 않는다."""
    reasons = []
    snapshot = w1.cgroup_snapshot(args.cgroup)
    result['cgroup_start'] = snapshot
    reasons += validate_runtime_condition(snapshot, args.condition)
    result['app_tree'] = {'expected': EXPECTED_APP_TREE, 'host_reported': os.environ.get('APP_TREE'),
                          'computed_in_container': git_tree_id(Path(args.workspace) / 'app')}
    for key in ('host_reported', 'computed_in_container'):
        if result['app_tree'][key] != EXPECTED_APP_TREE:
            reasons.append(f"app tree {key}={result['app_tree'][key]} != {EXPECTED_APP_TREE}")
    env_threads = os.environ.get('AI_TORCH_NUM_THREADS')
    expected = parse_thread_condition(args.threads)
    if (env_threads is None) != (expected is None) or (expected is not None and env_threads.strip() != str(expected)):
        reasons.append(f'AI_TORCH_NUM_THREADS={env_threads!r} does not match thread condition {args.threads}')
    for name in ('AI_MODEL_PRELOAD', 'AI_INFERENCE_LOCK_TIMEOUT_SECONDS', 'AI_MODEL_LOAD_FAILURE_EXIT'):
        if name in os.environ:
            reasons.append(f'{name} must stay unset (production default)')
    if not args.fake_model:
        probe = Path(args.cache) / '.perf-write-probe'
        try:
            probe.write_text('x')
        except OSError as error:
            result['cache_write_blocked'] = type(error).__name__
        else:
            probe.unlink()
            result['cache_write_blocked'] = False
            reasons.append('model cache is writable (must be a read-only mount)')
        versions = w1.installed_package_versions()
        result['packages'] = versions
        mismatch = w1.check_package_versions(versions)
        if mismatch:
            reasons.append(f'package mismatch: {mismatch}')
    return reasons


def serve(args):
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    recorder = w1.RunRecorder(output / 'result.json', args.cgroup)
    result = recorder.result
    result.update(condition=args.condition, thread_condition=args.threads, label=args.label, mode='runtime',
                  fake_model=args.fake_model, harness_start_time=HARNESS_START_TIME,
                  process_start_time=process_start_epoch(),
                  env_torch_threads=os.environ.get('AI_TORCH_NUM_THREADS'),
                  repository_commit=os.environ.get('REPO_COMMIT'), image_id=os.environ.get('IMAGE_ID'),
                  container_name=os.environ.get('CONTAINER_NAME'),
                  harness_sha256=w1.sha256_file(__file__), w1_harness_sha256=w1.sha256_file(w1.__file__),
                  query_text=w1.QUERY_TEXT, request_timeout_seconds=w1.REQUEST_TIMEOUT_SECONDS,
                  model_load_timeout_seconds=w1.MODEL_LOAD_TIMEOUT_SECONDS,
                  note='requests are injected in-process (no HTTP business API); not HTTP or AWS performance')
    if args.fake_model:
        result['note_fake'] = 'FAKE model dry-run: not evidence'
    reasons = environment_checks(args, result)
    result['condition_validity'] = {'valid': not reasons, 'reasons': reasons}
    recorder.write()
    if reasons:
        result['status'] = 'INVALID'
        recorder.write()
        print(json.dumps({'status': 'INVALID', 'reasons': reasons}, ensure_ascii=False))
        return 2

    if not args.fake_model:
        w1.configure_offline_cache(args.cache)
    result['threads'] = {'main_before_start': torch_threads()}
    counts = w1.install_construction_counter()
    from app.inference import model_runtime as runtime_module
    guard_recorder = GuardRecorder().install(runtime_module.InferenceGuard)
    load_record = {}
    install_load_timer(runtime_module.ModelRuntime, load_record)
    log_recorder = attach_runtime_log_recorder()

    import app.main as app_main
    if args.fake_model:
        app_main.ModelRuntime = functools.partial(
            runtime_module.ModelRuntime, model_loader=lambda: fake_model_loader(args.fake_load_seconds),
            text_generator_factory=FakeTextGenerator, audio_generator_factory=FakeAudioGenerator)

    import uvicorn
    config = uvicorn.Config(app_main.app, host='127.0.0.1', port=args.port, workers=1, lifespan='on',
                            log_level='info', access_log=False)
    server = uvicorn.Server(config)
    context = {'counts': counts, 'guard': guard_recorder, 'load': load_record, 'log': log_recorder,
               'app': app_main.app}
    measurement = threading.Thread(target=measure, args=(server, recorder, context, args),
                                   name='perf-measurement', daemon=True)
    measurement.start()
    server.run()
    result['server_returned_time'] = time.time()
    measurement.join(30)
    result['threads']['main_after_shutdown'] = torch_threads()
    result['runtime_log'] = log_recorder.records
    result['guard_records'] = guard_recorder.records
    if result.get('status') == 'running':
        result['status'] = 'ERROR'
        result['errors'].append({'type': 'measurement_incomplete'})
    recorder.write()
    return 0 if result['status'] in ('COMPLETED', 'THREAD_MISMATCH') else 3


def measure(server, recorder, context, args):
    result = recorder.result
    try:
        _measure(server, recorder, context, args)
    except Exception as error:
        result['status'] = 'ERROR'
        result['errors'].append({'type': type(error).__name__, 'message': str(error)[:500]})
        result['cgroup_end'] = w1.cgroup_snapshot(args.cgroup)
        recorder.write()
    finally:
        server.should_exit = True


def _measure(server, recorder, context, args):
    result = recorder.result

    def abort(label):
        result['status'] = 'TIMEOUT'
        result['errors'].append({'type': 'timeout', 'label': label})
        result['cgroup_at_abort'] = w1.cgroup_snapshot(args.cgroup)
        recorder.write()
        os._exit(5)

    watchdog = w1.Watchdog(abort).start()
    deadline = time.monotonic() + RUNTIME_WAIT_SECONDS
    while getattr(context['app'].state, 'model_runtime', None) is None:
        if time.monotonic() > deadline:
            raise RuntimeError('app.state.model_runtime did not appear')
        time.sleep(0.005)
    runtime = context['app'].state.model_runtime
    poller = StatePoller(lambda: runtime.state).start()

    watchdog.arm('model_load', w1.MODEL_LOAD_TIMEOUT_SECONDS)
    while runtime.state.value not in ('READY', 'FAILED', 'SHUTTING_DOWN'):
        time.sleep(STATE_POLL_SECONDS)
    watchdog.disarm()
    poller.poll_once()
    # READY 전이는 _load 안 lock 블록에서 일어나고, READY 로그와 _load wrapper 종료 기록은 그 직후다.
    # state를 먼저 본 경우 두 기록이 남을 때까지 기다린다(1차 run에서 경쟁으로 누락됨).
    wait_for(lambda: 'end' in context['load'] and (
        runtime.state.value != 'READY' or context['log'].first_time(READY_LOG_MESSAGE) is not None), 10.0)
    log_ready = context['log'].first_time(READY_LOG_MESSAGE)
    result['startup'] = {
        'process_start_time': result['process_start_time'], 'load': dict(context['load']),
        'ready_log_time': log_ready, 'state_first_seen': dict(poller.first_seen),
        'ready_crosscheck': ready_crosscheck(log_ready, poller.first_seen.get('READY')),
    }
    if log_ready is not None:
        result['process_start_to_ready_seconds'] = log_ready - result['process_start_time']
    result['model_load_seconds'] = context['load'].get('seconds')
    result['clap_constructions'] = dict(context['counts'])
    result['phases'].append({'name': 'startup', 'start_time': result['process_start_time'],
                             'end_time': log_ready or time.time(), 'completed': log_ready is not None})
    recorder.write()
    if runtime.state.value != 'READY':
        result['status'] = 'LOAD_FAILED'
        result['errors'].append({'type': 'runtime_not_ready', 'state': runtime.state.value})
        poller.stop()
        recorder.write()
        return

    if not args.fake_model:
        hashes, mismatched = w1.model_file_hashes(args.cache)
        result['model_file_sha256'] = hashes
        if mismatched:
            result['errors'].append({'type': 'model_sha_mismatch', 'files': mismatched})
    with recorder.phase('idle_after_ready'):
        time.sleep(args.idle_seconds)

    guard = context['guard']
    text = runtime.text_generator()
    audio = runtime.audio_generator()
    fixture = audio_fixture(args, result)
    pairs = w1.candidate_pairs(32)
    if args.fake_model:
        search = FakeSearch(text)
    else:
        from app.matching.candidate_search import CandidateSearch
        search = CandidateSearch(generator=text)

    def text_once():
        with guard.collect('text_single') as entries:
            started = time.perf_counter()
            text.generate(w1.QUERY_TEXT)
            total = time.perf_counter() - started
        fields = request_fields(total, entries, 'text_single')
        return {'lock_wait': fields['lock_wait'], 'in_guard': fields['text_in_lock'],
                'torch_threads': fields['torch_threads']}

    def audio_once(label='audio_single', on_acquire=None):
        with guard.collect(label, on_acquire=on_acquire) as entries:
            started = time.perf_counter()
            audio.generate(fixture['path'], expected_sha256=fixture['sha256'])
            total = time.perf_counter() - started
        own = [e for e in entries if e['label'] == label and e.get('ok')]
        last = own[-1]
        return {'total': total, 'lock_wait': last['lock_wait'], 'in_guard': last['in_guard'],
                'before_guard': last['requested'] - started, 'guard_entries': len(own),
                'torch_threads': last.get('torch_threads_at_acquire')}

    def search_once(label='search'):
        with guard.collect(label) as entries:
            started = time.perf_counter()
            ranking = search.search(w1.QUERY_TEXT, pairs)
            total = time.perf_counter() - started
        if len(ranking) != 32:
            raise ValueError('unexpected ranking length')
        return request_fields(total, entries, label)

    with recorder.phase('text_single'):
        samples = w1.sequential_samples('text', text_once, args.text_warmup, args.text_repetitions, watchdog)
        result['text'] = {'samples': samples, 'summary': w1.summarize_samples(
            samples, ('seconds', 'lock_wait', 'in_guard'))}
    recorder.write()

    with recorder.phase('audio_single'):
        samples = w1.sequential_samples('audio', audio_once, args.audio_warmup, args.audio_repetitions, watchdog)
        result['audio'] = {'samples': samples, 'fixture': {k: v for k, v in fixture.items() if k != 'path'},
                           'summary': w1.summarize_samples(samples, ('seconds', 'lock_wait', 'in_guard',
                                                                    'before_guard'))}
    recorder.write()

    result['concurrency'] = {}
    for concurrency in args.concurrency:
        with recorder.phase(f'concurrency_{concurrency}'):
            rounds = []
            for round_index in range(-1, args.concurrency_rounds):
                guard.reset_order()
                outcome = w1.run_concurrent_round(lambda _index: search_once('search'), concurrency,
                                                  w1.REQUEST_TIMEOUT_SECONDS)
                outcome['round'] = round_index
                rounds.append(outcome)
                if outcome['timed_out']:
                    result['concurrency'][str(concurrency)] = {'rounds': rounds}
                    watchdog.fire(f'concurrency_{concurrency}#round{round_index}')
            result['concurrency'][str(concurrency)] = {'rounds': rounds, 'summary': w1.summarize_rounds(rounds)}
        recorder.write()

    result['mixed'] = {}
    for concurrency in args.concurrency:
        with recorder.phase(f'mixed_{concurrency}'):
            rounds = []
            for round_index in range(-1, args.mixed_rounds):
                guard.reset_order()

                def audio_request(on_acquire):
                    with runtime.registration_slot():
                        return audio_once('audio_mixed', on_acquire)
                outcome = run_mixed_round(audio_request, lambda: search_once('search_mixed'), concurrency,
                                          w1.REQUEST_TIMEOUT_SECONDS)
                outcome['round'] = round_index
                rounds.append(outcome)
                if outcome['timed_out']:
                    result['mixed'][str(concurrency)] = {'rounds': rounds}
                    watchdog.fire(f'mixed_{concurrency}#round{round_index}')
            result['mixed'][str(concurrency)] = {'rounds': rounds, 'summary': summarize_mixed_rounds(rounds)}
        recorder.write()

    with recorder.phase('idle_after_workload'):
        time.sleep(args.idle_seconds)

    poller.stop()
    inference = {label: values for label, values in guard.threads_by_label().items()}
    result['threads'].update(loader_before=context['load'].get('torch_threads_before'),
                             loader_after=context['load'].get('torch_threads_after'),
                             measurement_thread=torch_threads(), inference=inference)
    result['thread_check'] = check_thread_application(parse_thread_condition(args.threads), inference,
                                                      context['load'].get('torch_threads_after'))
    result['clap_constructions'] = dict(context['counts'])
    result['clap_construction_total'] = sum(context['counts'].values())
    expected_counts = {} if args.fake_model else {'PinnedMSCLAP': 1}
    if dict(context['counts']) != expected_counts:
        result['errors'].append({'type': 'unexpected_model_constructions', 'detail': dict(context['counts'])})
    if not result['startup']['ready_crosscheck']['ok']:
        result['errors'].append({'type': 'ready_crosscheck_failed', 'detail': result['startup']['ready_crosscheck']})
    result['cgroup_end'] = w1.cgroup_snapshot(args.cgroup)
    if result['errors']:
        result['status'] = 'COMPLETED_WITH_ERRORS'
    elif not result['thread_check']['ok']:
        result['status'] = 'THREAD_MISMATCH'
    else:
        result['status'] = 'COMPLETED'
    result['shutdown_requested_time'] = time.time()
    watchdog.stop()
    recorder.write()


def audio_fixture(args, result):
    if args.fake_model:
        return {'id': 'fake', 'path': '/dev/null', 'sha256': None, 'synthetic': True}
    manifest = json.loads(Path(args.audio_manifest).read_text(encoding='utf-8'))
    entry = next(item for item in manifest['fixtures'] if item['id'] == w1.AUDIO_FIXTURE_ID)
    path = Path(args.audio_root) / Path(entry['filename']).name
    actual = w1.sha256_file(path)
    if actual != entry['sha256']:
        raise ValueError('audio fixture SHA-256 mismatch')
    return {'id': w1.AUDIO_FIXTURE_ID, 'path': str(path), 'sha256': actual, 'synthetic': True}


# ---------------------------------------------------------------- overhead

def measure_overhead(iterations=20000):
    """guard 진입·해제 1회당 계측 wrapper의 추가 시간(모델 없이, 경쟁 없는 상태)."""
    from app.inference.model_runtime import InferenceGuard
    guard = InferenceGuard(timeout_seconds=None, is_ready=lambda: True)

    def loop():
        started = time.perf_counter()
        for _ in range(iterations):
            with guard:
                pass
        return (time.perf_counter() - started) / iterations

    baseline = min(loop() for _ in range(3))
    recorder = GuardRecorder().install(InferenceGuard)
    try:
        with recorder.collect('overhead'):
            instrumented = min(loop() for _ in range(3))
    finally:
        recorder.uninstall()
    return {'iterations': iterations, 'baseline_seconds_per_call': baseline,
            'instrumented_seconds_per_call': instrumented, 'overhead_seconds_per_call': instrumented - baseline,
            'torch_threads_probe_included': True}


# ---------------------------------------------------------------- aggregate

def steady_window(samples, phase):
    if not phase or not samples:
        return None
    values = [s for s in samples if phase['start_time'] <= s['time'] <= (phase.get('end_time') or 0)]
    if not values:
        return None
    ram = sorted(s['memory_current'] for s in values if s['memory_current'] is not None)
    swap = sorted(s['swap_current'] for s in values if s['swap_current'] is not None)
    return {'samples': len(values), 'memory_current_median_bytes': w1.percentile(ram, 0.5),
            'memory_current_max_bytes': max(ram) if ram else None,
            'swap_current_median_bytes': w1.percentile(swap, 0.5), 'swap_current_max_bytes': max(swap) if swap else None}


def thread_condition_status(result):
    """정상 집계 포함 여부. 명시 thread 설정이 실제 추론 thread에 적용되지 않으면 제외한다."""
    check = result.get('thread_check') or {}
    return bool(check.get('ok', False))


def aggregate_runtime_run(directory):
    directory = Path(directory)
    summary = w1.aggregate_run(directory)
    result = json.loads((directory / 'result.json').read_text(encoding='utf-8')) \
        if (directory / 'result.json').exists() else {}
    samples = w1.load_samples_csv(directory / 'samples.csv') if (directory / 'samples.csv').exists() else []
    probe = json.loads((directory / 'probe.json').read_text(encoding='utf-8')) \
        if (directory / 'probe.json').exists() else {}
    start = result.get('process_start_time')
    first = probe.get('first_200_time') or {}
    startup = result.get('startup') or {}
    phases = {p['name']: p for p in result.get('phases', [])}
    summary.update({
        'thread_condition': result.get('thread_condition'),
        'env_torch_threads': result.get('env_torch_threads'),
        'fake_model': result.get('fake_model', False),
        'repository_commit': result.get('repository_commit'), 'image_id': result.get('image_id'),
        'container_name': result.get('container_name'), 'app_tree': result.get('app_tree'),
        'harness_sha256': result.get('harness_sha256'), 'w1_harness_sha256': result.get('w1_harness_sha256'),
        'model_file_sha256': result.get('model_file_sha256'), 'packages': result.get('packages'),
        'cache_write_blocked': result.get('cache_write_blocked'),
        'startup_to_live_seconds': first['live'] - start if first.get('live') and start else None,
        'startup_to_ready_db_seconds': first['ready'] - start if first.get('ready') and start else None,
        'startup_to_runtime_ready_seconds': result.get('process_start_to_ready_seconds'),
        'ready_crosscheck': startup.get('ready_crosscheck'),
        'state_first_seen': startup.get('state_first_seen'),
        'probe': probe,
        'steady_after_ready': steady_window(samples, phases.get('idle_after_ready')),
        'steady_after_workload': steady_window(samples, phases.get('idle_after_workload')),
        'threads': result.get('threads'), 'thread_check': result.get('thread_check'),
        'thread_applied': thread_condition_status(result),
        'clap_construction_total': result.get('clap_construction_total'),
    })
    if 'mixed' in result:
        # 저장된 summary 대신 round raw에서 다시 계산해 실패 경합 round 처리 규칙을 기존 raw에도 적용한다.
        summary['mixed'] = {n: summarize_mixed_rounds(value['rounds']) if value.get('rounds') is not None
                            else value.get('summary') for n, value in result['mixed'].items()}
    summary['included'] = (summary['status'] == 'COMPLETED' and not summary['fake_model']
                           and (summary.get('condition_validity') or {}).get('valid', False)
                           and summary['thread_applied'])
    return summary


def collect_values(run, path):
    value = run
    for key in path:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def request_values(directory, section, n, key):
    """조건별 합산(참고값)을 위해 run raw에서 요청 표본을 다시 읽는다."""
    result = json.loads((Path(directory) / 'result.json').read_text(encoding='utf-8'))
    if section in ('text', 'audio'):
        return [s[key] for s in result.get(section, {}).get('samples', [])
                if s['iteration'] >= 0 and s['ok'] and key in s]
    rounds = result.get(section, {}).get(str(n), {}).get('rounds', [])
    measured = [r for r in rounds if r['round'] >= 0 and (section != 'mixed' or mixed_round_valid(r))]
    if key == 'round_total':
        return [r['round_total'] for r in measured if r.get('round_total') is not None
                and r['requests'] and all(q.get('ok') for q in r['requests'])]
    return [q[key] for r in measured for q in r['requests'] if q.get('ok') and key in q]


CONDITION_METRICS = (
    ('startup_to_live_seconds', ('startup_to_live_seconds',)),
    ('startup_to_ready_db_seconds', ('startup_to_ready_db_seconds',)),
    ('startup_to_runtime_ready_seconds', ('startup_to_runtime_ready_seconds',)),
    ('model_load_seconds', ('model_load_seconds',)),
    ('memory_peak_bytes', ('memory_peak_bytes',)),
    ('swap_peak_bytes', ('swap_peak_bytes',)),
    ('steady_memory_median_bytes', ('steady_after_ready', 'memory_current_median_bytes')),
    ('steady_swap_median_bytes', ('steady_after_ready', 'swap_current_median_bytes')),
)


def aggregate_conditions(runs, run_dirs):
    conditions = {}
    for memory in MEMORY_CONDITIONS:
        for threads in THREAD_CONDITIONS:
            group = [r for r in runs if r['condition'] == memory and r['thread_condition'] == threads
                     and not r.get('fake_model')]
            if not group:
                continue
            included = [r for r in group if r['included']]
            entry = {'condition': memory, 'thread_condition': threads, 'runs': [r['run'] for r in group],
                     'included_runs': [r['run'] for r in included],
                     'excluded': [{'run': r['run'], 'status': r['status'],
                                   'reasons': (r.get('condition_validity') or {}).get('reasons'),
                                   'thread_check': r.get('thread_check')} for r in group if not r['included']],
                     'oom_kill_runs': sum(1 for r in group if (r.get('oom_kill') or 0) > 0),
                     'timeout_runs': sum(1 for r in group if r['status'] == 'TIMEOUT'),
                     'invalid_runs': sum(1 for r in group if r['status'] == 'INVALID'),
                     'per_run': {}, 'pooled_reference': {}}
            for name, path in CONDITION_METRICS:
                entry['per_run'][name] = [collect_values(r, path) for r in included]
            entry['per_run']['torch_threads_inference'] = [
                sorted({v for values in ((r.get('threads') or {}).get('inference') or {}).values() for v in values})
                for r in included]
            for section, key in (('text', 'seconds'), ('audio', 'seconds')):
                entry['per_run'][f'{section}_p50'] = [collect_values(r, (section, 'seconds', 'p50')) for r in included]
                values = [v for r in included for v in request_values(run_dirs[r['run_path']], section, None, key)]
                entry['pooled_reference'][f'{section}_seconds'] = w1.summarize(values)
            for n in ('1', '2', '4'):
                for section in ('concurrency', 'mixed'):
                    entry['per_run'][f'{section}{n}_round_total_p50'] = [
                        collect_values(r, (section, n, 'round_total_to_last_completion', 'p50')) for r in included]
                    entry['per_run'][f'{section}{n}_round_total_max'] = [
                        collect_values(r, (section, n, 'round_total_to_last_completion', 'max')) for r in included]
                    for key in ('round_total', 'lock_wait', 'total'):
                        values = [v for r in included
                                  for v in request_values(run_dirs[r['run_path']], section, n, key)]
                        entry['pooled_reference'][f'{section}{n}_{key}'] = w1.summarize(values)
                entry['per_run'][f'mixed{n}_failures'] = [
                    collect_values(r, ('mixed', n, 'total', 'failed')) for r in included]
                entry['per_run'][f'mixed{n}_failed_contention_rounds'] = [
                    collect_values(r, ('mixed', n, 'failed_contention_rounds')) for r in included]
            conditions[f'{memory}-{threads}'] = entry
    return conditions


EXTRA_CSV_KEYS = ('startup_to_live_seconds', 'startup_to_ready_db_seconds', 'startup_to_runtime_ready_seconds',
                  'model_load_seconds')


def runtime_summary_rows(runs):
    rows = []
    for row in w1.summary_rows(runs):
        rows.append(row)
    for run in runs:
        base = {'condition': f"{run['condition']}-{run['thread_condition']}", 'run': run['run'], 'mode': run['mode']}
        for n, value in (run.get('mixed') or {}).items():
            for key, stats in (value or {}).items():
                if isinstance(stats, dict) and 'n' in stats:
                    rows.append({**base, 'metric': f'mixed{n}_{key}_seconds',
                                 **{k: stats.get(k) for k in ('n', 'failed', 'p50', 'p95', 'max', 'mean',
                                                              'p95_exploratory')}})
        for key in EXTRA_CSV_KEYS:
            if run.get(key) is not None:
                rows.append({**base, 'metric': key, 'n': 1, 'failed': 0, 'p50': run[key], 'p95': None,
                             'max': run[key], 'mean': run[key], 'p95_exploratory': None})
    for row in rows:
        if '-' not in str(row['condition']):
            match = next(r for r in runs if r['run'] == row['run'] and r['condition'] == row['condition'])
            row['condition'] = f"{match['condition']}-{match['thread_condition']}"
    return rows


def aggregate(args):
    runs, run_dirs = [], {}
    for directory in sorted(Path(args.runs).glob('*/*')):
        if directory.is_dir() and (directory / 'exit_code').exists():
            summary = aggregate_runtime_run(directory)
            summary['run_path'] = f'{directory.parent.name}/{directory.name}'
            run_dirs[summary['run_path']] = directory
            runs.append(summary)
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    payload = {'expected_app_tree': EXPECTED_APP_TREE, 'runs': runs,
               'conditions': aggregate_conditions(runs, run_dirs)}
    if args.extra and Path(args.extra).exists():
        payload['external'] = json.loads(Path(args.extra).read_text(encoding='utf-8'))
    if args.comparison_runs:
        # 주 결과와 분리한 비교용 run(예: 호스트 메모리 압박 중 측정된 원래 run). 조건 집계에는 넣지 않는다.
        payload['comparison'] = {
            'runs_root': str(args.comparison_runs),
            'runs': [compact_run(aggregate_runtime_run(d), f'{d.parent.name}/{d.name}')
                     for d in sorted(Path(args.comparison_runs).glob('*/*'))
                     if d.is_dir() and (d / 'exit_code').exists()]}
    (output / 'results.json').write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str),
                                         encoding='utf-8')
    write_summary_csv(output / 'summary.csv', runtime_summary_rows(runs))
    print(f'aggregated {len(runs)} runs')
    return 0


COMPACT_METRICS = (
    ('startup_to_runtime_ready_seconds', ('startup_to_runtime_ready_seconds',)),
    ('model_load_seconds', ('model_load_seconds',)),
    ('memory_peak_bytes', ('memory_peak_bytes',)),
    ('text_p50', ('text', 'seconds', 'p50')),
    ('audio_p50', ('audio', 'seconds', 'p50')),
    ('concurrency4_round_total_p50', ('concurrency', '4', 'round_total_to_last_completion', 'p50')),
    ('mixed4_round_total_p50', ('mixed', '4', 'round_total_to_last_completion', 'p50')),
)


def compact_run(run, run_path):
    return {'run_path': run_path, 'condition': run['condition'], 'thread_condition': run['thread_condition'],
            'run': run['run'], 'status': run['status'], 'thread_applied': run['thread_applied'],
            **{name: collect_values(run, path) for name, path in COMPACT_METRICS}}


def write_summary_csv(path, rows):
    with Path(path).open('w', newline='', encoding='utf-8') as stream:
        writer = csv.DictWriter(stream, fieldnames=w1.SUMMARY_CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


# ---------------------------------------------------------------- README tables (render / verify)

BLOCK = re.compile(r'<!-- BEGIN generated:(?P<name>[\w-]+) -->\n(?P<body>.*?)<!-- END generated:(?P=name) -->',
                   re.S)


def fmt(value, digits=3, scale=1.0):
    if value is None:
        return '—'
    return f'{value / scale:.{digits}f}'


def fmt_range(values, digits=3, scale=1.0):
    present = [v for v in values if v is not None]
    if not present:
        return '—'
    low, high = min(present), max(present)
    if fmt(low, digits, scale) == fmt(high, digits, scale):
        return fmt(low, digits, scale)
    return f'{fmt(low, digits, scale)}–{fmt(high, digits, scale)}'


MIB = 1024 ** 2


def render_tables(payload):
    conditions = payload['conditions']
    order = [f'{m}-{t}' for m in MEMORY_CONDITIONS for t in THREAD_CONDITIONS if f'{m}-{t}' in conditions]
    tables = {}

    not_run = (payload.get('external') or {}).get('not_run', [])
    lines = ['| 조건 | 포함 run | 제외 run | NOT_RUN | OOM run | timeout run | INVALID run | 추론 thread 측정값 |',
             '| --- | --- | --- | --- | --- | --- | --- | --- |']
    for key in order:
        c = conditions[key]
        threads = sorted({v for values in c['per_run']['torch_threads_inference'] for v in values})
        missing = sum(1 for item in not_run if item.get('condition') == key)
        lines.append(f"| {key} | {len(c['included_runs'])}/{len(c['runs'])} | {len(c['excluded'])} | {missing} | "
                     f"{c['oom_kill_runs']} | {c['timeout_runs']} | {c['invalid_runs']} | "
                     f"{', '.join(map(str, threads)) or '—'} |")
    tables['validity'] = lines

    runs_by_path = {r['run_path']: r for r in payload['runs'] if 'run_path' in r}
    lines = ['| 조건 | 환경변수 | main 시작 전 / 종료 후 | loader 로드 전 → 후 | 측정 thread | Text 단일 | Audio 단일 | '
             '동시 검색 | 혼합 Audio | 혼합 Text | 판정 |',
             '| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |']

    def values(runs, getter):
        found = sorted({v for r in runs for v in getter(r) if v is not None})
        return ', '.join(map(str, found)) or '—'
    for key in order:
        c = conditions[key]
        group = [runs_by_path[p] for p in runs_by_path
                 if f"{runs_by_path[p]['condition']}-{runs_by_path[p]['thread_condition']}" == key
                 and not runs_by_path[p].get('fake_model')]
        t = lambda r: r.get('threads') or {}
        inference = lambda label: (lambda r: (t(r).get('inference') or {}).get(label, []))
        verdict = 'run 전부 일치' if all(r.get('thread_applied') for r in group) else '불일치 run 있음'
        if all(not (r.get('thread_check') or {}).get('applicable') for r in group):
            verdict = '검사 대상 아님(미설정)'
        lines.append(f"| {key} | {values(group, lambda r: [r.get('env_torch_threads') or '없음'])} | "
                     f"{values(group, lambda r: [t(r).get('main_before_start')])} / "
                     f"{values(group, lambda r: [t(r).get('main_after_shutdown')])} | "
                     f"{values(group, lambda r: [t(r).get('loader_before')])} → "
                     f"{values(group, lambda r: [t(r).get('loader_after')])} | "
                     f"{values(group, lambda r: [t(r).get('measurement_thread')])} | "
                     f"{values(group, inference('text_single'))} | {values(group, inference('audio_single'))} | "
                     f"{values(group, inference('search'))} | {values(group, inference('audio_mixed'))} | "
                     f"{values(group, inference('search_mixed'))} | {verdict} |")
    tables['threads'] = lines

    if payload.get('comparison'):
        main = {r['run_path']: compact_run(r, r['run_path']) for r in payload['runs'] if 'run_path' in r}
        lines = ['| run | 측정 | start→READY (s) | load (s) | memory.peak (MiB) | Text p50 (s) | Audio p50 (s) | '
                 '동시성 N=4 마지막 완료 p50 (s) | 혼합 N=4 마지막 완료 p50 (s) |',
                 '| --- | --- | --- | --- | --- | --- | --- | --- | --- |']
        for original in payload['comparison']['runs']:
            name = f"{original['condition']}-{original['run']}"
            pairs = [('메모리 압박 원래', original), ('재측정', main.get(original['run_path']))]
            for label, run in pairs:
                if run is None:
                    lines.append(f'| {name} | {label} | NOT_RUN | | | | | | |')
                    continue
                lines.append(f"| {name} | {label} | {fmt(run['startup_to_runtime_ready_seconds'], 2)} | "
                             f"{fmt(run['model_load_seconds'], 2)} | {fmt(run['memory_peak_bytes'], 1, MIB)} | "
                             f"{fmt(run['text_p50'])} | {fmt(run['audio_p50'])} | "
                             f"{fmt(run['concurrency4_round_total_p50'])} | {fmt(run['mixed4_round_total_p50'])} |")
        tables['low-memory-comparison'] = lines

    lines = ['| 조건 | start→live 200 (s) | start→/health/ready 200, DB만 (s) | start→runtime READY (s) | '
             'model load (s) |', '| --- | --- | --- | --- | --- |']
    for key in order:
        p = conditions[key]['per_run']
        lines.append(f"| {key} | {fmt_range(p['startup_to_live_seconds'])} | "
                     f"{fmt_range(p['startup_to_ready_db_seconds'])} | "
                     f"{fmt_range(p['startup_to_runtime_ready_seconds'], 2)} | {fmt_range(p['model_load_seconds'], 2)} |")
    tables['startup'] = lines

    lines = ['| 조건 | memory.peak (MiB) | swap peak (MiB) | READY 후 idle RAM 중앙값 (MiB) | '
             'READY 후 idle swap 중앙값 (MiB) |', '| --- | --- | --- | --- | --- |']
    for key in order:
        p = conditions[key]['per_run']
        lines.append(f"| {key} | {fmt_range(p['memory_peak_bytes'], 1, MIB)} | {fmt_range(p['swap_peak_bytes'], 1, MIB)} | "
                     f"{fmt_range(p['steady_memory_median_bytes'], 1, MIB)} | "
                     f"{fmt_range(p['steady_swap_median_bytes'], 1, MIB)} |")
    tables['memory'] = lines

    lines = ['| 조건 | Text run별 p50 (s) | Text 합산 n / p50 / p95* / max (s) | Audio run별 p50 (s) | '
             'Audio 합산 n / p50 / p95* / max (s) |', '| --- | --- | --- | --- | --- |']
    for key in order:
        c = conditions[key]
        t, a = c['pooled_reference']['text_seconds'], c['pooled_reference']['audio_seconds']
        lines.append(f"| {key} | {fmt_range(c['per_run']['text_p50'])} | {t['n']} / {fmt(t['p50'])} / "
                     f"{fmt(t['p95'])} / {fmt(t['max'])} | {fmt_range(c['per_run']['audio_p50'])} | "
                     f"{a['n']} / {fmt(a['p50'])} / {fmt(a['p95'])} / {fmt(a['max'])} |")
    tables['latency'] = lines

    for section, title in (('concurrency', 'concurrency'), ('mixed', 'mixed')):
        mixed = section == 'mixed'
        lines = ['| 조건 | N | 마지막 완료 run별 p50 (s) | 마지막 완료 run별 max (s) | '
                 '마지막 완료 합산 n / p50 / max (s) | lock 대기 합산 p50 / max (s) |'
                 + (' 실패 경합 round (Audio 실패, 합계) |' if mixed else ''),
                 '| --- | --- | --- | --- | --- | --- |' + (' --- |' if mixed else '')]
        for key in order:
            c = conditions[key]
            for n in ('1', '2', '4'):
                rt = c['pooled_reference'][f'{section}{n}_round_total']
                lw = c['pooled_reference'][f'{section}{n}_lock_wait']
                failed = ''
                if mixed:
                    counts = [v for v in c['per_run'].get(f'mixed{n}_failed_contention_rounds', []) if v is not None]
                    failed = f" {sum(counts) if counts else '—'} |"
                lines.append(f"| {key} | {n} | {fmt_range(c['per_run'][f'{section}{n}_round_total_p50'])} | "
                             f"{fmt_range(c['per_run'][f'{section}{n}_round_total_max'])} | "
                             f"{rt['n']} / {fmt(rt['p50'])} / {fmt(rt['max'])} | {fmt(lw['p50'])} / {fmt(lw['max'])} |"
                             + failed)
        tables[title] = lines
    return {name: '\n'.join(body) + '\n' for name, body in tables.items()}


def render_readme(readme_text, payload):
    tables = render_tables(payload)

    def replace(match):
        name = match.group('name')
        if name not in tables:
            raise KeyError(f'unknown generated block {name}')
        return f'<!-- BEGIN generated:{name} -->\n{tables[name]}<!-- END generated:{name} -->'
    return BLOCK.sub(replace, readme_text)


def verify_documents(readme_text, payload, summary_csv_text):
    """README 생성 블록과 summary.csv가 results.json에서 다시 만든 값과 같은지 확인한다."""
    problems = []
    tables = render_tables(payload)
    found = {m.group('name'): m.group('body') for m in BLOCK.finditer(readme_text)}
    for name, body in tables.items():
        if name not in found:
            problems.append(f'README block {name} missing')
        elif found[name] != body:
            problems.append(f'README block {name} differs from results.json')
    expected_rows = runtime_summary_rows(payload['runs'])
    actual_rows = list(csv.DictReader(summary_csv_text.splitlines()))
    normalize = lambda rows: [{k: ('' if row.get(k) is None else str(row.get(k))) for k in w1.SUMMARY_CSV_FIELDS}
                              for row in rows]
    if normalize(expected_rows) != normalize(actual_rows):
        problems.append('summary.csv differs from results.json runs')
    return problems


# ---------------------------------------------------------------- CLI

def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)

    probe = sub.add_parser('probe')
    probe.add_argument('--base-url', default='http://127.0.0.1:8000')
    probe.add_argument('--output', required=True)
    probe.add_argument('--summary-output', required=True)
    probe.add_argument('--stop-file', required=True)

    serve_parser = sub.add_parser('serve')
    serve_parser.add_argument('--condition', choices=MEMORY_CONDITIONS, required=True)
    serve_parser.add_argument('--threads', choices=THREAD_CONDITIONS, required=True)
    serve_parser.add_argument('--label', required=True)
    serve_parser.add_argument('--output', required=True)
    serve_parser.add_argument('--port', type=int, default=8000)
    serve_parser.add_argument('--workspace', default='.')
    serve_parser.add_argument('--cache', default='/model-cache')
    serve_parser.add_argument('--cgroup', type=Path, default=w1.CGROUP)
    serve_parser.add_argument('--fake-model', action='store_true', help='사전 실행 전용(evidence 아님)')
    serve_parser.add_argument('--fake-load-seconds', type=float, default=3.0)
    serve_parser.add_argument('--idle-seconds', type=float, default=IDLE_SECONDS)
    serve_parser.add_argument('--text-warmup', type=int, default=3)
    serve_parser.add_argument('--text-repetitions', type=int, default=30)
    serve_parser.add_argument('--audio-warmup', type=int, default=1)
    serve_parser.add_argument('--audio-repetitions', type=int, default=10)
    serve_parser.add_argument('--concurrency', type=int, nargs='+', default=[1, 2, 4])
    serve_parser.add_argument('--concurrency-rounds', type=int, default=20)
    serve_parser.add_argument('--mixed-rounds', type=int, default=10)
    serve_parser.add_argument('--audio-manifest',
                              default='docs/experiments/audio-format-decoding-validation/manifest.json')
    serve_parser.add_argument('--audio-root', default='/audio')

    overhead = sub.add_parser('overhead')
    overhead.add_argument('--iterations', type=int, default=20000)

    tree = sub.add_parser('app-tree')
    tree.add_argument('--path', default='app')

    agg = sub.add_parser('aggregate')
    agg.add_argument('--runs', required=True)
    agg.add_argument('--output', required=True)
    agg.add_argument('--extra')
    agg.add_argument('--comparison-runs', type=Path)

    for name in ('render', 'verify'):
        command = sub.add_parser(name)
        command.add_argument('--results', required=True)
        command.add_argument('--readme', required=True)
        command.add_argument('--summary-csv')
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == 'probe':
        run_probe(args.base_url, args.output, args.summary_output, args.stop_file)
        return 0
    if args.command == 'serve':
        return serve(args)
    if args.command == 'overhead':
        print(json.dumps(measure_overhead(args.iterations), indent=2))
        return 0
    if args.command == 'app-tree':
        print(git_tree_id(args.path))
        return 0
    if args.command == 'aggregate':
        return aggregate(args)
    payload = json.loads(Path(args.results).read_text(encoding='utf-8'))
    readme = Path(args.readme).read_text(encoding='utf-8')
    if args.command == 'render':
        Path(args.readme).write_text(render_readme(readme, payload), encoding='utf-8')
        return 0
    problems = verify_documents(readme, payload, Path(args.summary_csv).read_text(encoding='utf-8'))
    print(json.dumps({'ok': not problems, 'problems': problems}, indent=2, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == '__main__':
    sys.exit(main())
