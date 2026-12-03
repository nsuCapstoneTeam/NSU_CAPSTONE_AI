"""measure_demo_memory harness의 model 없는 단위 테스트(실제 측정 아님)."""

import csv
import json
import threading
import time

import pytest

from scripts.experiments import measure_demo_memory as harness

GIB = 1024 ** 3


def write_cgroup(base, memory_max, swap_max, events='oom 0\noom_kill 0\n'):
    base.mkdir(parents=True, exist_ok=True)
    files = {
        'memory.max': str(memory_max), 'memory.swap.max': str(swap_max), 'memory.current': '1000',
        'memory.peak': '2000', 'memory.swap.current': '30', 'memory.swap.peak': '40',
        'memory.events': events, 'memory.swap.events': 'max 0\nfail 0\n',
        'memory.stat': 'anon 10\nfile 20\npgmajfault 3\nunrelated 9\n',
        'cpu.max': '200000 100000', 'cpu.stat': 'usage_usec 500\n',
    }
    for name, value in files.items():
        (base / name).write_text(value)
    return base


def write_proc(base, swap_size_kib=2097152, swap_used_kib=0):
    base.mkdir(parents=True, exist_ok=True)
    (base / 'swaps').write_text(
        'Filename\tType\tSize\tUsed\tPriority\n'
        f'/dev/sdc   partition\t{swap_size_kib}\t{swap_used_kib}\t-2\n')
    (base / 'meminfo').write_text('MemTotal: 100 kB\nMemAvailable: 50 kB\nSwapTotal: 8 kB\nSwapFree: 4 kB\n'
                                  'Cached: 1 kB\n')
    return base


def test_percentile_uses_linear_interpolation_like_nsuai32():
    assert harness.percentile([4, 1, 3, 2], 0.5) == 2.5
    assert harness.percentile([1, 2, 3, 4, 5], 0.95) == pytest.approx(4.8)
    assert harness.percentile([], 0.5) is None


def test_summarize_keeps_failures_and_marks_small_p95_exploratory():
    summary = harness.summarize([1.0, 3.0], failures=2)
    assert summary['n'] == 2 and summary['failed'] == 2
    assert summary['p50'] == 2.0 and summary['max'] == 3.0
    assert summary['p95_exploratory'] is True
    assert harness.summarize([1.0] * 81)['p95_exploratory'] is False
    assert harness.summarize([], failures=1)['p50'] is None


def test_parsers_read_cgroup_and_proc_formats():
    assert harness.parse_key_values('oom 1\noom_kill 2\nbad\n') == {'oom': 1, 'oom_kill': 2}
    swaps = harness.parse_proc_swaps('Filename Type Size Used Priority\n/dev/sdc partition 4 1 -2\n')
    assert swaps == [{'filename': '/dev/sdc', 'type': 'partition', 'size_bytes': 4096, 'used_bytes': 1024}]
    assert harness.parse_meminfo('MemTotal: 2 kB\nCached: 9 kB\n') == {'MemTotal_bytes': 2048}


def test_cgroup_snapshot_reads_limits_events_and_selected_stats(tmp_path):
    base = write_cgroup(tmp_path / 'cg', 1 * GIB, 'max', events='oom 1\noom_kill 1\n')
    proc = write_proc(tmp_path / 'proc')
    snapshot = harness.cgroup_snapshot(base, proc)
    assert snapshot['memory.max'] == GIB
    assert snapshot['memory.swap.max'] == 'max'
    assert snapshot['memory.swap.peak_exists'] is True
    assert snapshot['memory.events'] == {'oom': 1, 'oom_kill': 1}
    assert snapshot['memory.stat'] == {'anon': 10, 'file': 20, 'pgmajfault': 3}
    assert snapshot['cpu.stat'] == {'usage_usec': 500}
    assert snapshot['proc_swaps'][0]['size_bytes'] == 2097152 * 1024
    assert snapshot['meminfo']['SwapFree_bytes'] == 4096


def test_missing_swap_peak_is_reported_not_assumed(tmp_path):
    base = write_cgroup(tmp_path / 'cg', GIB, 0)
    (base / 'memory.swap.peak').unlink()
    snapshot = harness.cgroup_snapshot(base, write_proc(tmp_path / 'proc'))
    assert snapshot['memory.swap.peak_exists'] is False
    assert snapshot['memory.swap.peak'] is None


@pytest.mark.parametrize('condition, memory_max, swap_max', [
    ('A', GIB, 0), ('B', GIB, 2 * GIB), ('C', 2 * GIB, 0), ('D', 4 * GIB, 0)])
def test_validate_condition_accepts_intended_limits(tmp_path, condition, memory_max, swap_max):
    snapshot = harness.cgroup_snapshot(write_cgroup(tmp_path / 'cg', memory_max, swap_max),
                                       write_proc(tmp_path / 'proc'))
    assert harness.validate_condition(snapshot, condition) == []


def test_validate_condition_marks_limit_mismatch_invalid(tmp_path):
    snapshot = harness.cgroup_snapshot(write_cgroup(tmp_path / 'cg', GIB, 0), write_proc(tmp_path / 'proc'))
    reasons = harness.validate_condition(snapshot, 'B')
    assert any('memory.swap.max' in reason for reason in reasons)


def test_validate_condition_requires_vm_swap_headroom_for_b(tmp_path):
    snapshot = harness.cgroup_snapshot(write_cgroup(tmp_path / 'cg', GIB, 2 * GIB),
                                       write_proc(tmp_path / 'proc', swap_used_kib=1024))
    reasons = harness.validate_condition(snapshot, 'B')
    assert any('VM swap free' in reason for reason in reasons)


class SlowGenerator:
    def __init__(self):
        self.active = 0
        self.max_active = 0
        self.calls = 0
        self.guard = threading.Lock()

    def generate(self, text):
        with self.guard:
            self.active += 1
            self.calls += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.02)
        with self.guard:
            self.active -= 1
        return text


def test_shared_runtime_serializes_one_generator_and_splits_wait_from_processing():
    generator = SlowGenerator()
    runtime = harness.SharedModelRuntime(generator)

    def request(_index):
        assert runtime.generate('q') == 'q'
        return runtime.pop_timing()

    outcome = harness.run_concurrent_round(request, 4, timeout=10)
    assert generator.max_active == 1 and generator.calls == 4
    timings = [r for r in outcome['requests'] if r['ok']]
    assert len(timings) == 4
    assert sorted(r['lock_order'] for r in timings) == [1, 2, 3, 4]
    assert all(r['in_lock'] >= 0.015 for r in timings)
    last = max(timings, key=lambda r: r['lock_order'])
    assert last['lock_wait'] >= 0.04
    assert outcome['round_total'] >= 0.07
    assert runtime.pop_timing() is None


def test_concurrent_round_counts_failures_instead_of_dropping_them():
    def request(index):
        if index == 1:
            raise RuntimeError('boom')
        return {'value': index}

    outcome = harness.run_concurrent_round(request, 2, timeout=5)
    failed = [r for r in outcome['requests'] if not r['ok']]
    assert len(outcome['requests']) == 2 and len(failed) == 1
    assert failed[0]['error_type'] == 'RuntimeError' and 'total' in failed[0]
    assert outcome['timed_out'] is False


def test_concurrent_round_flags_timeout():
    release = threading.Event()
    outcome = harness.run_concurrent_round(lambda _i: release.wait(5) and {}, 1, timeout=0.05)
    release.set()
    assert outcome['timed_out'] is True
    assert outcome['requests'][0]['error_type'] == 'Timeout'


def test_summarize_rounds_excludes_warmup_and_counts_failed_rounds():
    def req(order, total, ok=True):
        base = {'ok': ok, 'total': total}
        if ok:
            base.update(lock_wait=0.0, text_in_lock=0.1, after_text=0.0, lock_order=order)
        return base
    rounds = [
        {'round': -1, 'timed_out': False, 'round_total': 99.0, 'requests': [req(1, 99.0)]},
        {'round': 0, 'timed_out': False, 'round_total': 0.3, 'requests': [req(1, 0.1), req(2, 0.3)]},
        {'round': 1, 'timed_out': False, 'round_total': 0.4, 'requests': [req(1, 0.2), req(None, 0.4, ok=False)]},
    ]
    summary = harness.summarize_rounds(rounds)
    assert summary['rounds'] == 2
    assert summary['total']['n'] == 3 and summary['total']['failed'] == 1
    assert summary['round_total_to_last_completion'] == harness.summarize([0.3], 1)
    assert summary['total_by_lock_order']['2']['n'] == 1


def test_watchdog_fires_after_deadline_with_fake_clock():
    now = [0.0]
    fired = []
    watchdog = harness.Watchdog(fired.append, clock=lambda: now[0])
    watchdog.arm('model_load', 10)
    assert watchdog.check() is False
    now[0] = 11
    assert watchdog.check() is True and fired == ['model_load']
    watchdog.disarm()
    assert watchdog.check() is False


def test_package_mismatch_is_reported():
    versions = dict(harness.EXPECTED_PACKAGES)
    assert harness.check_package_versions(versions) == {}
    versions['torch'] = '2.2.0'
    assert harness.check_package_versions(versions) == {'torch': {'expected': '2.1.2+cpu', 'actual': '2.2.0'}}


def test_candidate_pairs_put_real_vectors_first_and_label_synthetic_extension():
    assert harness.candidate_pairs(32)[0] == ('candidate-001', 1)
    assert harness.candidate_pairs(32)[-1] == ('candidate-032', 1)
    hundred = harness.candidate_pairs(100)
    assert len(hundred) == 100 and len(set(hundred)) == 100
    assert hundred[32][0].startswith(harness.SYNTHETIC_PREFIX)
    assert sum(not p[0].startswith(harness.SYNTHETIC_PREFIX) for p in harness.candidate_pairs(1000)) == 32


def test_sampler_writes_csv_and_final_snapshot(tmp_path):
    base = write_cgroup(tmp_path / 'cg', GIB, 0)
    output = tmp_path / 'samples.csv'
    count = harness.run_sampler(output, tmp_path / 'stop', 0.0, tmp_path / 'final.json', base=base,
                                max_samples=3)
    rows = list(csv.DictReader(output.open()))
    assert count == 3 and len(rows) == 3
    assert rows[0]['memory_current'] == '1000' and rows[0]['swap_current'] == '30'
    assert json.loads((tmp_path / 'final.json').read_text())['memory.max'] == GIB


def write_run(directory, result=None, events='oom 0\noom_kill 0'):
    directory.mkdir(parents=True)
    with (directory / 'samples.csv').open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=harness.SAMPLE_FIELDS)
        writer.writeheader()
        for t, memory, swap in ((10.0, 100, 0), (11.0, 900, 50), (12.0, 400, 700), (13.0, 300, 10)):
            writer.writerow({'time': t, 'memory_current': memory, 'swap_current': swap, 'rss_total': memory,
                             'vmswap_total': 0, 'rss_largest': memory, 'pgmajfault': t, 'cpu_usage_usec': t * 1e6})
    (directory / 'sampler-final.json').write_text(json.dumps({
        'memory.peak': 1000, 'memory.swap.peak': 800, 'memory.max': GIB, 'memory.swap.max': 2 * GIB,
        'cpu.max': '200000 100000', 'memory.events': harness.parse_key_values(events)}))
    (directory / 'exit_code').write_text('0\n')
    if result is not None:
        (directory / 'result.json').write_text(json.dumps(result))


def test_aggregate_run_reports_peaks_separately_and_windows_phases(tmp_path):
    result = {'condition': 'B', 'mode': 'core', 'status': 'COMPLETED', 'errors': [],
              'phases': [{'name': 'model_load', 'start_time': 10.5, 'end_time': 11.5, 'completed': True},
                         {'name': 'text_warm', 'start_time': 11.5, 'end_time': 12.5, 'completed': True}],
              'text': {'summary': {'seconds': harness.summarize([0.1, 0.2])}, 'max_abs_diff_vs_first': 0.0}}
    write_run(tmp_path / 'B' / 'core-1', result)
    summary = harness.aggregate_run(tmp_path / 'B' / 'core-1')
    assert summary['memory_peak_bytes'] == 1000 and summary['swap_peak_bytes'] == 800
    assert summary['sampled_max_memory_current_bytes'] == 900
    assert summary['sampled_max_swap_current_bytes'] == 700
    assert 'memory_plus_swap' not in json.dumps(summary)
    assert summary['phases'][0]['max_memory_current_bytes'] == 900
    assert summary['phases'][1]['max_swap_current_bytes'] == 700
    assert summary['cpu_usage_seconds'] == pytest.approx(3.0)
    rows = harness.summary_rows([summary])
    assert rows[0]['metric'] == 'text_seconds' and rows[0]['n'] == 2


def test_aggregate_run_marks_oom_kill_without_result(tmp_path):
    write_run(tmp_path / 'A' / 'load-1', None, events='oom 1\noom_kill 1')
    summary = harness.aggregate_run(tmp_path / 'A' / 'load-1')
    assert summary['status'] == 'OOM_KILLED' and summary['oom_kill'] == 1


def test_aggregate_writes_json_and_csv(tmp_path):
    write_run(tmp_path / 'runs' / 'C' / 'load-2', {'condition': 'C', 'mode': 'load-only',
                                                    'status': 'COMPLETED', 'phases': []})
    assert harness.main(['aggregate', '--runs', str(tmp_path / 'runs'), '--output', str(tmp_path / 'out')]) == 0
    payload = json.loads((tmp_path / 'out' / 'results.json').read_text())
    assert [run['run'] for run in payload['runs']] == ['load-2']
    assert (tmp_path / 'out' / 'summary.csv').read_text().startswith('condition,run,mode,metric')


class PerThreadClock:
    """main thread는 항상 0, worker thread는 첫 호출 순서대로 늦게 깨어난 것처럼 start 시각을 준다."""

    def __init__(self, start_times, duration):
        self.main = threading.main_thread()
        self.start_times = list(start_times)
        self.duration = duration
        self.calls = {}
        self.guard = threading.Lock()

    def __call__(self):
        thread = threading.current_thread()
        if thread is self.main:
            return 0.0
        with self.guard:
            if thread not in self.calls:
                self.calls[thread] = self.start_times.pop(0)
                return self.calls[thread]
            return self.calls[thread] + self.duration


def test_round_total_uses_common_start_so_late_wakeup_is_not_hidden():
    clock = PerThreadClock([0.0, 5.0], duration=1.0)
    outcome = harness.run_concurrent_round(lambda _i: {}, 2, timeout=10, clock=clock)
    requests = outcome['requests']
    # 요청별 자기 시작 기준 total은 둘 다 1초지만, 늦게 깨어난 요청의 5초 지연까지 round_total에 포함한다.
    assert sorted(r['total'] for r in requests) == [1.0, 1.0]
    assert sorted(r['schedule_delay'] for r in requests) == [0.0, 5.0]
    assert outcome['common_start'] == 0.0
    assert outcome['round_total'] == 6.0
    assert max(r['total'] for r in requests) < outcome['round_total']
    assert all({'start', 'end'} <= set(r) for r in requests)


def test_summarize_rounds_reports_schedule_delay_when_present():
    rounds = [{'round': 0, 'timed_out': False, 'round_total': 0.5, 'requests': [
        {'ok': True, 'total': 0.2, 'lock_wait': 0.0, 'text_in_lock': 0.1, 'after_text': 0.1,
         'lock_order': 1, 'schedule_delay': 0.3}]}]
    assert harness.summarize_rounds(rounds)['schedule_delay']['max'] == 0.3


@pytest.mark.parametrize('checkpoint, events, exit_code, expected', [
    ('running', {'oom_kill': 1}, '137', 'OOM_KILLED'),
    ('running', {'oom_kill': 0}, '137', 'OOM_KILLED'),
    ('running', {'oom_kill': 1}, '0', 'OOM_KILLED'),
    (None, {'oom_kill': 0}, '1', 'FAILED'),
    ('', {}, '5', 'FAILED'),
    ('running', {'oom_kill': 0}, '0', 'INCOMPLETE'),
    ('running', {}, None, 'INCOMPLETE'),
    ('COMPLETED', {'oom_kill': 0}, '0', 'COMPLETED'),
    ('TIMEOUT', {}, '5', 'TIMEOUT'),
])
def test_final_run_status_branches(checkpoint, events, exit_code, expected):
    assert harness.final_run_status(checkpoint, events, exit_code) == expected


def test_concurrency_only_option_is_opt_in():
    base = ['run', '--condition', 'B', '--mode', 'core', '--label', 'x', '--output', 'o']
    assert harness.build_parser().parse_args(base).concurrency_only is False
    assert harness.build_parser().parse_args([*base, '--concurrency-only']).concurrency_only is True


def test_aggregate_run_resolves_running_checkpoint_after_oom(tmp_path):
    write_run(tmp_path / 'A' / 'load-1', {'condition': 'A', 'mode': 'load-only', 'status': 'running',
                                           'phases': [], 'errors': []}, events='oom 2\noom_kill 1')
    (tmp_path / 'A' / 'load-1' / 'exit_code').write_text('137\n')
    summary = harness.aggregate_run(tmp_path / 'A' / 'load-1')
    assert summary['status'] == 'OOM_KILLED'
    assert summary['checkpoint_status'] == 'running'
