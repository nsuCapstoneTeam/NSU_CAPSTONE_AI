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
