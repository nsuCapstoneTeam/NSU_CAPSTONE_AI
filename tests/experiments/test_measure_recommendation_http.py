import json

import pytest

from scripts.experiments import measure_recommendation_http as tool


def test_payload_uses_valid_lowercase_uuidv7_ids():
    from app.api.schemas.recommendations import RecommendationSearchRequest

    request = RecommendationSearchRequest.model_validate(tool._payload(3, start=7))
    assert [m for m, _ in request.candidate_pairs()] == [tool.music_id(7), tool.music_id(8), tool.music_id(9)]


def test_summarize_load_groups_measured_rows_and_reports_margin():
    rows = [
        {"count": 10, "concurrency": 1, "measured": False, "status": 200, "error": None, "client_total": 9.0},
        {"count": 10, "concurrency": 1, "measured": True, "status": 200, "error": None, "client_total": 0.2,
         "asgi_total": 0.15, "max_rss_mib": 100},
        {"count": 10, "concurrency": 1, "measured": True, "status": 429, "error": None, "client_total": 0.4,
         "asgi_total": 0.35, "max_rss_mib": 120},
    ]
    [group] = tool.summarize_load(rows)
    assert (group["requests"], group["non_200"], group["client_errors"]) == (2, 1, 0)
    assert group["client_total"]["max"] == 0.4
    assert group["read_timeout_margin_seconds"] == tool.BACKEND_PROVISIONAL["read_seconds"] - 0.4
    assert group["total_with_one_retry_worst_seconds"] == 0.8
    assert group["max_rss_mib"] == 120
    assert group["text_generation"] is None


def test_timing_recorder_writes_one_line_per_request(tmp_path):
    recorder = tool.TimingRecorder(tmp_path / "t.jsonl")
    recorder.add("r1", "guard_wait", 0.1)
    recorder.add("r1", "guard_wait", 0.2)
    recorder.add(None, "guard_wait", 5.0)
    recorder.finish("r1", asgi_total=1.0, status=200)
    [line] = (tmp_path / "t.jsonl").read_text().splitlines()
    import json
    record = json.loads(line)
    assert record["guard_wait"] == 0.30000000000000004 and record["status"] == 200
    assert record["request_id"] == "r1"


# ---------------------------------------------------------------- client() --timings 처리

_SERVER_KEYS = ("asgi_total", "service_total", "search_total", "generate_total", "guard_wait", "max_rss_mib")
_DERIVED_KEYS = ("text_generation", "db_and_checks", "outside_service")


@pytest.fixture
def fake_client(monkeypatch):
    """HTTP 호출 없이 client()를 돌린다. load는 request_id가 있는 측정 행 2개를 돌려준다."""
    monkeypatch.setenv("AI_SERVICE_TOKEN", "test-only-token")
    monkeypatch.setattr(tool, "contract_checks", lambda base, token, loaded: [{"name": "fake", "pass": True}])
    monkeypatch.setattr(tool, "regression", lambda base, token: {"status": 200})
    monkeypatch.setattr(tool.time, "sleep", lambda seconds: None)

    def fake_load(base, token, counts, concurrency, rounds, warmup):
        return [{"count": 10, "concurrency": 1, "round": i, "measured": True, "request_id": f"req-{i}",
                 "status": 200, "error": None, "started_at": 0.0, "client_total": 0.2 + i}
                for i in range(2)]

    monkeypatch.setattr(tool, "load", fake_load)


def _run_client(tmp_path, *timings_args):
    output = tmp_path / "out.json"
    tool.main(["client", "--base-url", "http://fake", "--output", str(output), "--model-loaded", *timings_args])
    return json.loads(output.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", ["omitted", "empty", "missing_file", "directory"])
def test_client_saves_output_without_usable_timings_file(fake_client, tmp_path, case):
    timings_args = {
        "omitted": (),
        "empty": ("--timings", ""),
        "missing_file": ("--timings", str(tmp_path / "absent.jsonl")),
        "directory": ("--timings", str(tmp_path)),
    }[case]
    result = _run_client(tmp_path, *timings_args)
    rows = result["load_rows"]
    assert [row["client_total"] for row in rows] == [0.2, 1.2]
    for row in rows:
        assert all(row.get(key) is None for key in _SERVER_KEYS + _DERIVED_KEYS)
    [group] = result["load_summary"]
    assert group["requests"] == 2 and group["client_total"]["max"] == 1.2


def test_client_merges_server_timings_by_request_id(fake_client, tmp_path):
    timings = tmp_path / "timings.jsonl"
    records = [
        {"request_id": "req-0", "asgi_total": 1.0, "service_total": 0.9, "search_total": 0.8,
         "generate_total": 0.3, "guard_wait": 0.1, "max_rss_mib": 500.0},
        {"request_id": "req-1", "asgi_total": 2.0, "service_total": 1.5, "search_total": 1.25,
         "generate_total": 0.5, "guard_wait": None, "max_rss_mib": 600.0},
    ]
    timings.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    rows = _run_client(tmp_path, "--timings", str(timings))["load_rows"]
    for row, record in zip(rows, records):
        assert {key: row[key] for key in _SERVER_KEYS} == {key: record[key] for key in _SERVER_KEYS}
        assert row["text_generation"] == pytest.approx(record["generate_total"] - (record["guard_wait"] or 0.0))
        assert row["db_and_checks"] == pytest.approx(record["search_total"] - record["generate_total"])
        assert row["outside_service"] == pytest.approx(record["asgi_total"] - record["service_total"])
