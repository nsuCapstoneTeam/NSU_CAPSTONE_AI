"""measure_runtime_perf harness의 model 없는 단위 테스트(실제 측정 아님)."""

import csv
import json
import threading
import time

import pytest

from app.inference.model_runtime import (
    InferenceBusy,
    InferenceGuard,
    InferenceGuardReentry,
    ModelNotReady,
)
from scripts.experiments import measure_demo_memory as w1
from scripts.experiments import measure_runtime_perf as perf

GIB = 1024 ** 3


@pytest.fixture
def recorder():
    instance = perf.GuardRecorder(thread_probe=lambda: 7).install(InferenceGuard)
    yield instance
    instance.uninstall()


def make_guard(timeout=None, ready=lambda: True):
    return InferenceGuard(timeout_seconds=timeout, is_ready=ready)


# ---------------------------------------------------------------- guard wrapper

def test_guard_wrapper_keeps_serialization_and_records_wait_and_hold(recorder):
    guard = make_guard()
    active, max_active = [0], [0]
    lock = threading.Lock()

    def work(label):
        with recorder.collect(label):
            with guard:
                with lock:
                    active[0] += 1
                    max_active[0] = max(max_active[0], active[0])
                time.sleep(0.05)
                with lock:
                    active[0] -= 1

    threads = [threading.Thread(target=work, args=(f'r{i}',)) for i in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert max_active[0] == 1
    entries = sorted(recorder.records, key=lambda e: e['lock_order'])
    assert [e['lock_order'] for e in entries] == [1, 2, 3]
    assert all(e['in_guard'] >= 0.04 for e in entries)
    assert entries[-1]['lock_wait'] >= 0.08
    assert {e['torch_threads_at_acquire'] for e in entries} == {7}
    assert recorder.threads_by_label() == {'r0': [7], 'r1': [7], 'r2': [7]}


def test_guard_wrapper_propagates_not_ready_busy_and_reentry(recorder):
    with pytest.raises(ModelNotReady):
        with make_guard(ready=lambda: False):
            pass
    guard = make_guard(timeout=0.05)
    holding, release = threading.Event(), threading.Event()

    def holder():
        with guard:
            holding.set()
            release.wait(2)

    thread = threading.Thread(target=holder)
    thread.start()
    holding.wait(2)
    with pytest.raises(InferenceBusy):
        with guard:
            pass
    release.set()
    thread.join()
    with guard:
        with pytest.raises(InferenceGuardReentry):
            with guard:
                pass
    failed = [e['error_type'] for e in recorder.records if not e['ok']]
    assert failed == ['ModelNotReady', 'InferenceBusy', 'InferenceGuardReentry']


def test_guard_wrapper_releases_lock_after_body_exception(recorder):
    guard = make_guard(timeout=0.5)
    with pytest.raises(ValueError):
        with recorder.collect('x'):
            with guard:
                raise ValueError('boom')
    with guard:
        pass
    assert recorder.records[0]['body_error'] == 'ValueError'


def test_guard_wrapper_install_is_reversible_and_single():
    original_enter, original_exit = InferenceGuard.__enter__, InferenceGuard.__exit__
    instance = perf.GuardRecorder(thread_probe=lambda: None).install(InferenceGuard)
    with pytest.raises(RuntimeError):
        instance.install(InferenceGuard)
    instance.uninstall()
    assert InferenceGuard.__enter__ is original_enter and InferenceGuard.__exit__ is original_exit


def test_request_fields_requires_exactly_one_entry():
    entries = [{'label': 'search', 'ok': True, 'lock_wait': 0.1, 'in_guard': 0.2, 'lock_order': 2,
                'torch_threads_at_acquire': 2}]
    fields = perf.request_fields(0.5, entries, 'search')
    assert fields['after_text'] == pytest.approx(0.2) and fields['lock_order'] == 2
    with pytest.raises(RuntimeError):
        perf.request_fields(0.5, entries * 2, 'search')


# ---------------------------------------------------------------- startup instrumentation

def test_load_timer_calls_original_once_and_propagates_error():
    calls = []

    class Runtime:
        state = None

        def _load(self):
            calls.append(1)
            raise KeyError('x')

    record = {}
    restore = perf.install_load_timer(Runtime, record, thread_probe=lambda: 3)
    with pytest.raises(KeyError):
        Runtime()._load()
    restore()
    assert calls == [1] and record['torch_threads_before'] == 3 and record['seconds'] >= 0
    assert Runtime._load.__name__ == '_load' and 'timed_load' not in repr(Runtime._load)


def test_log_recorder_and_ready_crosscheck():
    log = perf.attach_runtime_log_recorder('perf-test-logger')
    import logging
    logging.getLogger('perf-test-logger').info(perf.READY_LOG_MESSAGE)
    ready = log.first_time(perf.READY_LOG_MESSAGE)
    assert ready is not None
    assert perf.ready_crosscheck(ready, ready + 0.03)['ok']
    assert not perf.ready_crosscheck(ready, ready + 0.5)['ok']
    assert not perf.ready_crosscheck(ready, ready - 0.5)['ok']
    assert not perf.ready_crosscheck(None, ready)['ok']


def test_wait_for_returns_when_predicate_holds_or_times_out():
    flag = threading.Event()
    threading.Timer(0.05, flag.set).start()
    assert perf.wait_for(flag.is_set, 2.0)
    assert not perf.wait_for(lambda: False, 0.02)


def test_state_poller_records_first_seen_once():
    states = iter(['LOADING', 'LOADING', 'READY'])
    clock = iter([1.0, 2.0, 3.0])
    poller = perf.StatePoller(lambda: next(states), clock=lambda: next(clock))
    for _ in range(3):
        poller.poll_once()
    assert poller.first_seen == {'LOADING': 1.0, 'READY': 2.0}  # clock은 새 상태일 때만 읽는다


def test_process_start_epoch_reads_proc(tmp_path, monkeypatch):
    (tmp_path / 'self').mkdir()
    fields = ['S'] + ['0'] * 18 + ['250'] + ['0'] * 5
    (tmp_path / 'self' / 'stat').write_text('1 (python (x)) ' + ' '.join(fields))
    (tmp_path / 'stat').write_text('cpu 1 2\nbtime 1000\n')
    monkeypatch.setattr(perf.os, 'sysconf', lambda name: 100, raising=False)
    assert perf.process_start_epoch(tmp_path) == pytest.approx(1002.5)


def test_git_tree_id_matches_git_write_tree(tmp_path):
    (tmp_path / 'a.py').write_bytes(b'x\n')
    (tmp_path / 'sub').mkdir()
    (tmp_path / 'sub' / 'b.txt').write_bytes(b'y')
    (tmp_path / 'sub' / 'c').write_bytes(b'')
    # 같은 파일 구성에 대해 git write-tree가 준 값
    assert perf.git_tree_id(tmp_path) == '45521794a20d6ab51b7d13668a784e487f3feadc'


# ---------------------------------------------------------------- probe

def test_probe_records_first_200_and_slows_down_after_both(tmp_path):
    now = [0.0]
    responses = {'live': [None, 200, 200, 200], 'ready': [503, 200, 200]}

    def request(url, timeout):
        endpoint = url.rsplit('/', 1)[1]
        queue = responses[endpoint]
        status = queue.pop(0) if len(queue) > 1 else queue[0]
        return status, 0.001, None if status else 'URLError'

    def sleep(seconds):
        now[0] += 0.05

    summary = perf.run_probe('http://x', tmp_path / 'p.csv', tmp_path / 'p.json', tmp_path / 'stop',
                             request=request, clock=lambda: now[0], sleep=sleep, max_iterations=40)
    assert summary['first_200_time']['live'] is not None and summary['first_200_time']['ready'] is not None
    rows = list(csv.DictReader((tmp_path / 'p.csv').open()))
    assert rows[0]['status'] == '' and rows[0]['error'] == 'URLError'
    late = [float(r['time']) for r in rows if r['endpoint'] == 'live' and float(r['time']) > 0.5]
    assert all(b - a >= 0.99 for a, b in zip(late, late[1:]))
    assert json.loads((tmp_path / 'p.json').read_text())['attempts']['live'] == summary['attempts']['live']


# ---------------------------------------------------------------- mixed round

def test_mixed_round_starts_text_only_after_audio_holds_guard(recorder):
    guard = make_guard()

    def audio_request(on_acquire):
        with recorder.collect('audio_mixed', on_acquire=on_acquire):
            with guard:
                time.sleep(0.15)
        return {'total': 0.15}

    def text_request():
        with recorder.collect('search_mixed') as entries:
            started = time.perf_counter()
            with guard:
                time.sleep(0.01)
            total = time.perf_counter() - started
        return perf.request_fields(total, entries, 'search_mixed')

    outcome = perf.run_mixed_round(audio_request, text_request, 3, 5)
    assert outcome['audio_guard_acquired'] and outcome['audio']['ok']
    assert outcome['common_start'] >= outcome['audio_acquired']
    assert 0 <= outcome['audio_acquired_to_common_start'] < 0.1
    assert len(outcome['requests']) == 3 and all(q['ok'] for q in outcome['requests'])
    assert min(q['lock_wait'] for q in outcome['requests']) >= outcome['audio_remaining_after_common_start'] - 0.01
    assert max(q['end'] for q in outcome['requests']) >= outcome['audio_released']
    assert sorted(q['lock_order'] for q in outcome['requests']) == [2, 3, 4]


def test_mixed_round_reports_audio_failure_before_guard():
    def audio_request(on_acquire):
        raise OSError('decode failed')

    outcome = perf.run_mixed_round(audio_request, lambda: {'total': 0}, 2, 1)
    assert not outcome['audio_guard_acquired'] and outcome['requests'] == []
    assert outcome['audio']['error_type'] == 'OSError'
    rounds = [dict(outcome, round=0)]
    summary = perf.summarize_mixed_rounds(rounds)
    assert summary['audio_guard_not_acquired'] == 1 and summary['audio_total']['failed'] == 1


def test_mixed_round_audio_failure_after_guard_is_failed_contention(recorder):
    guard = make_guard()

    def audio_request(on_acquire):
        with recorder.collect('audio_mixed', on_acquire=on_acquire):
            with guard:
                time.sleep(0.05)
                raise RuntimeError('audio embedding failed')

    def text_request():
        with recorder.collect('search_mixed') as entries:
            started = time.perf_counter()
            with guard:
                pass
            total = time.perf_counter() - started
        return perf.request_fields(total, entries, 'search_mixed')

    outcome = perf.run_mixed_round(audio_request, text_request, 2, 5)
    # Audio는 guard를 잡은 뒤 실패했고 Text는 성공했다: raw에는 그대로 남는다.
    assert outcome['audio_guard_acquired'] and not outcome['audio']['ok']
    assert outcome['audio']['error_type'] == 'RuntimeError'
    assert len(outcome['requests']) == 2 and all(q['ok'] for q in outcome['requests'])
    assert not perf.mixed_round_valid(outcome)

    good = {'round': 1, 'requests': [{'ok': True, 'total': 0.5, 'lock_wait': 0.3, 'text_in_lock': 0.1,
                                      'after_text': 0.1, 'lock_order': 2, 'schedule_delay': 0.0}] * 2,
            'round_total': 0.6, 'timed_out': False, 'audio': {'ok': True, 'total': 4.0, 'in_guard': 3.5},
            'audio_guard_acquired': True}
    summary = perf.summarize_mixed_rounds([dict(outcome, round=0), good])
    assert summary['rounds'] == 2 and summary['failed_contention_rounds'] == 1
    assert summary['audio_failed_after_guard'] == 1 and summary['audio_guard_not_acquired'] == 0
    assert summary['excluded_text_requests'] == 2
    assert summary['failed_contention'] == [{'round': 0, 'audio_guard_acquired': True, 'error_type': 'RuntimeError',
                                             'error': 'audio embedding failed', 'text_requests': 2}]
    # 실패 round의 Text 시간은 성공 통계에서 빠지고 실패로 센다.
    assert summary['total']['n'] == 2 and summary['total']['failed'] == 2
    assert summary['round_total_to_last_completion'] == {**summary['round_total_to_last_completion'],
                                                         'n': 1, 'failed': 1, 'p50': 0.6}
    assert summary['audio_total']['n'] == 1 and summary['audio_total']['failed'] == 1


def test_summarize_mixed_rounds_keeps_text_failures():
    requests = [{'ok': True, 'total': 0.5, 'lock_wait': 0.3, 'text_in_lock': 0.1, 'after_text': 0.1,
                 'lock_order': 2, 'schedule_delay': 0.0},
                {'ok': False, 'error_type': 'Timeout', 'index': 1}]
    rounds = [{'round': -1, 'requests': [], 'round_total': None, 'timed_out': False, 'audio': {'ok': True},
               'audio_guard_acquired': True},
              {'round': 0, 'requests': requests, 'round_total': 0.6, 'timed_out': False,
               'audio': {'ok': True, 'total': 4.0, 'in_guard': 3.5}, 'audio_guard_acquired': True,
               'audio_remaining_after_common_start': 0.3, 'audio_acquired_to_common_start': 0.001}]
    summary = perf.summarize_mixed_rounds(rounds)
    assert summary['total']['failed'] == 1 and summary['round_total_to_last_completion']['failed'] == 1
    assert summary['audio_total']['n'] == 1 and summary['audio_remaining_after_common_start']['p50'] == 0.3


# ---------------------------------------------------------------- validity rules

def snapshot(memory_max, swap_max, cpu='200000 100000', swap_used=0, swap_size=2 * GIB):
    return {'memory.max': memory_max, 'memory.swap.max': swap_max, 'cpu.max': cpu,
            'proc_swaps': [{'size_bytes': swap_size, 'used_bytes': swap_used}]}


def test_runtime_condition_accepts_b_and_c():
    assert perf.validate_runtime_condition(snapshot(GIB, 2 * GIB), 'B') == []
    assert perf.validate_runtime_condition(snapshot(2 * GIB, 0), 'C') == []


def test_runtime_condition_rejects_cpu_limit_and_used_vm_swap():
    assert any('cpu.max' in r for r in perf.validate_runtime_condition(snapshot(2 * GIB, 0, cpu='max 100000'), 'C'))
    reasons = perf.validate_runtime_condition(snapshot(GIB, 2 * GIB, swap_used=4096), 'B')
    assert any('already used' in r for r in reasons)
    assert perf.validate_runtime_condition(snapshot(GIB, 0), 'C')


def test_thread_check_flags_any_inference_or_loader_mismatch():
    assert perf.check_thread_application(None, {'search': [4]}, 4) == {
        'applicable': False, 'ok': True, 'mismatches': []}
    assert perf.check_thread_application(2, {'search': [2], 'audio_single': [2]}, 2)['ok']
    check = perf.check_thread_application(2, {'search': [2, 8]}, 2)
    assert not check['ok'] and check['mismatches'] == [{'where': 'search', 'value': 8}]
    assert not perf.check_thread_application(1, {'search': [1]}, 4)['ok']
    assert not perf.check_thread_application(1, {}, 1)['ok']
    assert perf.parse_thread_condition('unset') is None and perf.parse_thread_condition('4') == 4
    with pytest.raises(ValueError):
        perf.parse_thread_condition('3')


def test_p95_is_exploratory_up_to_80_samples_like_w1():
    assert w1.summarize(list(range(80)))['p95_exploratory'] is True
    assert w1.summarize(list(range(81)))['p95_exploratory'] is False


# ---------------------------------------------------------------- aggregate / render / verify

def write_runtime_run(base, condition, label, threads, *, status='COMPLETED', thread_ok=True, round_totals=(0.3,),
                      mixed_audio_failed_round=None):
    directory = base / condition / label
    directory.mkdir(parents=True)
    with (directory / 'samples.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=w1.SAMPLE_FIELDS)
        writer.writeheader()
        for t, memory, swap in ((100.0, 10 * 2**20, 0), (101.0, 900 * 2**20, 5), (102.0, 800 * 2**20, 7),
                                (103.0, 700 * 2**20, 0)):
            writer.writerow({'time': t, 'memory_current': memory, 'swap_current': swap, 'rss_total': memory,
                             'vmswap_total': 0, 'rss_largest': memory, 'pgmajfault': 1, 'cpu_usage_usec': t})
    (directory / 'sampler-final.json').write_text(json.dumps({
        'memory.peak': 1000 * 2**20, 'memory.swap.peak': 8, 'memory.events': {'oom': 0, 'oom_kill': 0}}))
    (directory / 'probe.json').write_text(json.dumps({'first_200_time': {'live': 99.5, 'ready': 99.6}}))
    (directory / 'exit_code').write_text('0\n')

    def rounds(n):
        return [{'round': r, 'timed_out': False, 'round_total': total,
                 'requests': [{'ok': True, 'total': total, 'lock_wait': 0.1, 'text_in_lock': 0.1,
                               'after_text': 0.1, 'lock_order': i + 1, 'schedule_delay': 0.0}
                              for i in range(n)]} for r, total in enumerate((0.9, *round_totals), start=-1)]

    concurrency = {str(n): {'rounds': rounds(n), 'summary': w1.summarize_rounds(rounds(n))} for n in (1, 2, 4)}
    mixed_rounds = {str(n): [dict(r, audio={'ok': True, 'total': 4.0, 'in_guard': 3.0}, audio_guard_acquired=True,
                                  audio_remaining_after_common_start=2.0, audio_acquired_to_common_start=0.001)
                             for r in rounds(n)] for n in (1, 2, 4)}
    if mixed_audio_failed_round is not None:
        for value in mixed_rounds.values():
            for r in value:
                if r['round'] == mixed_audio_failed_round:
                    r['audio'] = {'ok': False, 'error_type': 'RuntimeError', 'error': 'boom'}
    text_samples = [{'iteration': i, 'ok': True, 'seconds': 0.2 + i / 100} for i in range(-1, 3)]
    result = {
        'condition': condition, 'mode': 'runtime', 'thread_condition': threads,
        'env_torch_threads': None if threads == 'unset' else threads, 'status': status, 'errors': [],
        'process_start_time': 98.0, 'process_start_to_ready_seconds': 4.0, 'model_load_seconds': 3.0,
        'condition_validity': {'valid': status != 'INVALID', 'reasons': [] if status != 'INVALID' else ['x']},
        'phases': [{'name': 'startup', 'start_time': 98.0, 'end_time': 102.0, 'completed': True},
                   {'name': 'idle_after_ready', 'start_time': 101.5, 'end_time': 103.0, 'completed': True}],
        'text': {'samples': text_samples, 'summary': w1.summarize_samples(text_samples)},
        'audio': {'samples': text_samples, 'summary': w1.summarize_samples(text_samples)},
        'concurrency': concurrency,
        'mixed': {n: {'rounds': value, 'summary': perf.summarize_mixed_rounds(value)}
                  for n, value in mixed_rounds.items()},
        'threads': {'inference': {'search': [int(threads) if threads != 'unset' else 4]}},
        'thread_check': {'applicable': threads != 'unset', 'ok': thread_ok, 'mismatches': []},
        'clap_construction_total': 1,
    }
    (directory / 'result.json').write_text(json.dumps(result))
    return directory


README_TEMPLATE = ''.join(f'## {name}\n<!-- BEGIN generated:{name} -->\nold\n<!-- END generated:{name} -->\n'
                          for name in ('validity', 'threads', 'startup', 'memory', 'latency', 'concurrency', 'mixed'))


def test_aggregate_separates_runs_excludes_invalid_and_thread_mismatch(tmp_path):
    runs = tmp_path / 'runs'
    write_runtime_run(runs, 'B', 'unset-r1', 'unset', round_totals=(0.3,))
    write_runtime_run(runs, 'B', 'unset-r2', 'unset', round_totals=(0.5,))
    write_runtime_run(runs, 'B', 't2-r1', '2', thread_ok=False)
    write_runtime_run(runs, 'C', 't1-r1', '1', status='INVALID')
    assert perf.main(['aggregate', '--runs', str(runs), '--output', str(tmp_path / 'out')]) == 0
    payload = json.loads((tmp_path / 'out' / 'results.json').read_text(encoding='utf-8'))
    b_unset = payload['conditions']['B-unset']
    assert b_unset['included_runs'] == ['unset-r1', 'unset-r2']
    assert b_unset['per_run']['concurrency1_round_total_p50'] == [0.3, 0.5]
    assert b_unset['pooled_reference']['concurrency1_round_total']['n'] == 2
    assert b_unset['per_run']['startup_to_live_seconds'] == [pytest.approx(1.5), pytest.approx(1.5)]
    assert b_unset['per_run']['steady_memory_median_bytes'] == [750 * 2**20, 750 * 2**20]
    assert payload['conditions']['B-2']['included_runs'] == []
    assert payload['conditions']['B-2']['excluded'][0]['thread_check']['ok'] is False
    assert payload['conditions']['C-1']['invalid_runs'] == 1


def test_aggregate_recomputes_mixed_from_raw_and_excludes_audio_failed_rounds(tmp_path):
    runs = tmp_path / 'runs'
    directory = write_runtime_run(runs, 'C', '2-r1', '2', round_totals=(0.3, 0.7), mixed_audio_failed_round=1)
    # 수정 전 harness처럼 저장 summary가 실패 round를 정상으로 센 경우에도 aggregate는 raw에서 다시 계산한다.
    result = json.loads((directory / 'result.json').read_text())
    for value in result['mixed'].values():
        value['summary'] = w1.summarize_rounds(value['rounds'])
    (directory / 'result.json').write_text(json.dumps(result))
    assert perf.main(['aggregate', '--runs', str(runs), '--output', str(tmp_path / 'out')]) == 0
    payload = json.loads((tmp_path / 'out' / 'results.json').read_text(encoding='utf-8'))
    c2 = payload['conditions']['C-2']
    assert c2['per_run']['mixed1_round_total_p50'] == [0.3]
    assert c2['per_run']['mixed4_failed_contention_rounds'] == [1]
    assert c2['per_run']['mixed4_failures'] == [4]
    assert c2['pooled_reference']['mixed4_round_total']['n'] == 1
    assert c2['pooled_reference']['mixed4_total']['n'] == 4
    assert c2['pooled_reference']['concurrency4_round_total']['n'] == 2
    mixed_rows = [line for line in perf.render_tables(payload)['mixed'].splitlines() if line.startswith('| C-2 |')]
    assert len(mixed_rows) == 3 and all(line.endswith(' 1 |') for line in mixed_rows)


def test_render_then_verify_detects_drift(tmp_path):
    runs = tmp_path / 'runs'
    write_runtime_run(runs, 'C', 't4-r1', '4')
    perf.main(['aggregate', '--runs', str(runs), '--output', str(tmp_path / 'out')])
    readme = tmp_path / 'README.md'
    readme.write_text(README_TEMPLATE, encoding='utf-8')
    results, csv_path = tmp_path / 'out' / 'results.json', tmp_path / 'out' / 'summary.csv'
    assert perf.main(['render', '--results', str(results), '--readme', str(readme)]) == 0
    assert '| C-4 |' in readme.read_text(encoding='utf-8')
    args = ['verify', '--results', str(results), '--readme', str(readme), '--summary-csv', str(csv_path)]
    assert perf.main(args) == 0
    readme.write_text(readme.read_text(encoding='utf-8').replace('| C-4 |', '| C-4x |', 1), encoding='utf-8')
    assert perf.main(args) == 1
    perf.main(['render', '--results', str(results), '--readme', str(readme)])
    csv_path.write_text(csv_path.read_text(encoding='utf-8').replace('0.3', '0.31', 1), encoding='utf-8')
    assert perf.main(args) == 1


def test_comparison_runs_render_side_by_side_and_mark_not_run(tmp_path):
    runs, original = tmp_path / 'runs', tmp_path / 'original'
    write_runtime_run(runs, 'C', '4-r1', '4')
    write_runtime_run(original, 'C', '4-r1', '4', round_totals=(0.7,))
    write_runtime_run(original, 'C', '4-r3', '4')
    extra = tmp_path / 'extra.json'
    extra.write_text(json.dumps({'not_run': [{'condition': 'C-4', 'run': '4-r3', 'reason': 'host memory'}]}))
    perf.main(['aggregate', '--runs', str(runs), '--output', str(tmp_path / 'out'), '--extra', str(extra),
               '--comparison-runs', str(original)])
    payload = json.loads((tmp_path / 'out' / 'results.json').read_text(encoding='utf-8'))
    assert payload['conditions']['C-4']['included_runs'] == ['4-r1']
    assert [r['run'] for r in payload['comparison']['runs']] == ['4-r1', '4-r3']
    tables = perf.render_tables(payload)
    assert '| C-4-r3 | 재측정 | NOT_RUN |' in tables['low-memory-comparison']
    assert '| C-4 | 1/1 | 0 | 1 |' in tables['validity']
    assert '| C-4 | 4 |' in tables['threads']
