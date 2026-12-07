"""추천 검색 HTTP API 실측 도구(실험 전용). production 코드는 바꾸지 않고 기록용 wrapper만 설치한다.

하위 명령:
  serve        실제 uvicorn으로 app.main:app을 띄운다. 모델 READY 뒤 음원 폴더의 실제 Audio Embedding을
               일회용 DB에 musicId 여러 개로 저장하고 ready 파일을 쓴다. 요청별 내부 구간 시간을
               요청 ID 기준 JSONL로 남긴다.
  client       별도 process(별도 container)에서 실제 HTTP로 계약 확인·추천 회귀·부하 측정을 한다.
  guard-check  fake 모델로 실제 uvicorn을 띄워, client timeout 뒤에도 inference guard가 추론 종료 전에
               풀리지 않는지와 client가 끊긴 뒤 DB 검색이 계속되는지 사실을 기록한다.

내부 구간(서버): guard_wait(guard 대기), text_generation(Text 생성 − guard 대기), db_and_checks(후보 검증·
ranking·검사, CandidateSearch.search − Text 생성), service_total, asgi_total(앱 진입~응답 마지막 byte).
outside_service = asgi_total − service_total(요청 ID·인증·본문·schema 검증·응답 조립·직렬화).
HTTP(클라이언트): 요청 시작~응답 수신 완료.
"""

import argparse
import functools
import json
import math
import os
import resource
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PATH = "/internal/v1/recommendations/search"
BACKEND_PROVISIONAL = {"connect_seconds": 1.0, "read_seconds": 5.0, "total_seconds": 10.0, "retries": 1}
PROTECTED_DB_HOSTS = ("nsuai47-9701-db",)


def music_id(index):
    return f"01890a5d-ac96-774b-8cce-{index:012x}"


def summarize(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    return {"n": len(values), "min": values[0], "p50": statistics.median(values),
            "p95": values[min(len(values) - 1, math.ceil(0.95 * len(values)) - 1)], "max": values[-1]}


# ---------------------------------------------------------------- server

class TimingRecorder:
    """요청 ID별 내부 구간 시간을 모은다. 원래 함수의 동작·예외는 그대로 둔다."""

    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.Lock()
        self.records = {}

    def add(self, request_id, key, value):
        if request_id:
            with self.lock:
                record = self.records.setdefault(request_id, {})
                record[key] = record.get(key, 0.0) + value

    def finish(self, request_id, **values):
        with self.lock:
            record = self.records.pop(request_id, {})
        record.update(values, request_id=request_id, max_rss_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
        with self.lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")


def _timed(recorder, key, function):
    from app.api.request_id import current_request_id

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        started = time.perf_counter()
        try:
            return function(*args, **kwargs)
        finally:
            recorder.add(current_request_id(), key, time.perf_counter() - started)

    return wrapper


def install_timing(recorder):
    from app.embedding.text_embedding import TextEmbeddingGenerator
    from app.inference.model_runtime import InferenceGuard
    from app.matching.candidate_search import CandidateSearch
    from app.matching.recommendation_service import RecommendationSearchService

    original_enter = InferenceGuard.__enter__

    def enter(guard):
        from app.api.request_id import current_request_id
        started = time.perf_counter()
        result = original_enter(guard)
        recorder.add(current_request_id(), "guard_wait", time.perf_counter() - started)
        return result

    InferenceGuard.__enter__ = enter
    TextEmbeddingGenerator.generate = _timed(recorder, "generate_total", TextEmbeddingGenerator.generate)
    CandidateSearch.search = _timed(recorder, "search_total", CandidateSearch.search)
    RecommendationSearchService.search = _timed(recorder, "service_total", RecommendationSearchService.search)


class AsgiTiming:
    """가장 바깥에서 앱 진입~응답 마지막 byte를 잰다. 요청 ID는 안쪽 middleware가 scope에 채운다."""

    def __init__(self, app, recorder):
        self.app = app
        self.recorder = recorder

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") != PATH:
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = {}

        async def timed_send(message):
            if message["type"] == "http.response.start":
                status["status"] = message["status"]
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                request_id = scope.get("state", {}).get("request_id")
                self.recorder.finish(request_id, asgi_total=time.perf_counter() - started,
                                     status=status.get("status"))

        await self.app(scope, receive, timed_send)


def populate(app, audio_dir, total, ready_file):
    """모델 READY 뒤 실제 Audio Embedding을 저장한다. 같은 vector를 여러 musicId로 복제한다."""
    from app.core.database import connect_database
    from app.core.migrations import apply_migrations
    from app.inference.model_runtime import ModelState
    from app.repository.embedding_repository import AudioEmbeddingRepository

    started = time.perf_counter()
    while getattr(app.state, "model_runtime", None) is None or app.state.model_runtime.state is not ModelState.READY:
        if time.perf_counter() - started > 900:
            raise SystemExit("model not ready")
        time.sleep(0.5)
    ready_seconds = time.perf_counter() - started
    files = sorted(Path(audio_dir).glob("*.wav"))
    generator = app.state.model_runtime.audio_generator()
    audio = [generator.generate(path) for path in files]
    apply_migrations()
    repository = AudioEmbeddingRepository()
    profiles = set()
    with connect_database() as connection:
        for index in range(total):
            saved = repository.save(connection, music_id(index), 1, audio[index % len(audio)])
            profiles.add(saved.generation_profile_sha256)
    Path(ready_file).write_text(json.dumps({
        "candidates": total, "audio_files": [p.name for p in files], "audio_generation_profiles": sorted(profiles),
        "model_ready_seconds_after_serve_start": ready_seconds,
        "populate_seconds": time.perf_counter() - started - ready_seconds}), encoding="utf-8")


def serve(args):
    import uvicorn

    if os.environ.get("DB_HOST") in PROTECTED_DB_HOSTS:
        raise SystemExit("refusing protected database host")
    import app.main as main_module

    recorder = TimingRecorder(args.timings)
    install_timing(recorder)
    thread = threading.Thread(target=populate, args=(main_module.app, args.audio_dir, args.candidates, args.ready_file),
                              daemon=True)
    thread.start()
    uvicorn.Server(uvicorn.Config(AsgiTiming(main_module.app, recorder), host=args.host, port=args.port,
                                  log_level="warning", lifespan="on")).run()


# ---------------------------------------------------------------- client

def _payload(count, text="calm piano", start=0):
    return {"canonicalText": text,
            "candidates": [{"musicId": music_id(start + i), "audioRevision": 1} for i in range(count)]}


def _timeout():
    import httpx
    return httpx.Timeout(BACKEND_PROVISIONAL["read_seconds"], connect=BACKEND_PROVISIONAL["connect_seconds"])


def contract_checks(base, token, model_loaded):
    """실제 HTTP 계약 확인. 각 항목은 기대값과 실제값을 함께 남긴다."""
    import httpx

    auth = {"Authorization": f"Bearer {token}"}
    rid = str(uuid.uuid4())
    checks = []

    def check(name, response, status, code=None, **expect):
        body = None
        try:
            body = response.json()
        except ValueError:
            pass
        ok = response.status_code == status
        if code is not None:
            ok = ok and isinstance(body, dict) and body.get("code") == code \
                and body.get("requestId") == response.headers.get("x-request-id")
        for key, value in expect.items():
            ok = ok and value(response, body)
        checks.append({"name": name, "status": response.status_code, "expected_status": status,
                       "code": body.get("code") if isinstance(body, dict) else None, "expected_code": code,
                       "retry_after": response.headers.get("retry-after"), "pass": bool(ok)})

    with httpx.Client(base_url=base, timeout=_timeout()) as client:
        check("health_live_without_token", client.get("/health/live"), 200,
              has_id=lambda r, b: "x-request-id" in r.headers)
        check("no_token", client.post(PATH, json=_payload(2)), 401, "UNAUTHORIZED")
        check("wrong_token", client.post(PATH, json=_payload(2), headers={"Authorization": "Bearer x"}),
              401, "UNAUTHORIZED")
        check("no_token_beats_422", client.post(PATH, json={"canonicalText": "bad 1", "candidates": []}),
              401, "UNAUTHORIZED")
        big = b"x" * (2 * 1024 * 1024)
        check("no_token_beats_413", client.post(PATH, content=big, headers={"Content-Type": "application/json"}),
              401, "UNAUTHORIZED")
        check("413_content_length", client.post(PATH, content=big, headers={**auth, "Content-Type": "application/json"}),
              413, "REQUEST_TOO_LARGE")

        def chunks():
            for _ in range(32):
                yield b"x" * (64 * 1024 + 1)

        check("413_chunked", client.post(PATH, content=chunks(), headers={**auth, "Content-Type": "application/json"}),
              413, "REQUEST_TOO_LARGE")
        check("400_malformed", client.post(PATH, content=b"{", headers={**auth, "Content-Type": "application/json"}),
              400, "INVALID_REQUEST_BODY")
        check("422_empty", client.post(PATH, json=_payload(0), headers=auth), 422, "EMPTY_CANDIDATES")
        check("422_too_many", client.post(PATH, json=_payload(5001), headers=auth), 422, "TOO_MANY_CANDIDATES")
        check("422_text", client.post(PATH, json=_payload(2, text="calm 2"), headers=auth), 422,
              "INVALID_CANONICAL_TEXT")
        check("request_id_kept", client.get("/health/live", headers={"X-Request-Id": rid}), 200,
              same=lambda r, b: r.headers.get("x-request-id") == rid)
        check("request_id_generated", client.get("/health/live", headers={"X-Request-Id": "bad"}), 200,
              generated=lambda r, b: r.headers.get("x-request-id") not in (None, "bad"))
        if model_loaded:
            check("422_unusable", client.post(PATH, json=_payload(2, start=10 ** 9), headers=auth), 422,
                  "CANDIDATE_UNUSABLE",
                  reasons=lambda r, b: [c["reason"] for c in b["invalidCandidates"]] == ["NOT_FOUND", "NOT_FOUND"])
            check("422_token_limit", client.post(PATH, json=_payload(2, text=" ".join(["calm"] * 80)), headers=auth),
                  422, "INVALID_CANONICAL_TEXT")
        else:
            check("503_model_not_ready", client.post(PATH, json=_payload(2), headers=auth), 503, "MODEL_NOT_READY",
                  retry=lambda r, b: r.headers.get("retry-after") == "1" and b.get("retryable") is True)
    return checks


def regression(base, token):
    """실모델 추천 1회 회귀: 10개 후보, 응답 계약과 같은 요청 반복의 동일성."""
    import httpx

    auth = {"Authorization": f"Bearer {token}"}
    with httpx.Client(base_url=base, timeout=_timeout()) as client:
        first = client.post(PATH, json=_payload(10), headers=auth)
        second = client.post(PATH, json=_payload(10), headers=auth)
    body = first.json()
    scores = [r["musicSimilarity"] for r in body.get("results", [])]
    return {
        "status": first.status_code,
        "result_version": body.get("resultVersion"),
        "result_count": len(scores),
        "ranks_consecutive": [r["rank"] for r in body.get("results", [])] == list(range(1, len(scores) + 1)),
        "scores_in_range": all(0 <= s <= 100 for s in scores),
        "scores_non_increasing": scores == sorted(scores, reverse=True),
        "details_all_null": all(r["details"] is None for r in body.get("results", [])),
        # resultVersion 값에 "rawcos"가 들어 있으므로 본문 문자열이 아니라 결과 key로 확인한다.
        "result_keys_are_contract_only": all(
            set(r) == {"rank", "musicId", "audioRevision", "musicSimilarity", "details"}
            for r in body.get("results", [])),
        "repeat_identical": first.json() == second.json(),
        "results": body.get("results"),
    }


def load(base, token, counts, concurrency, rounds, warmup):
    import httpx

    auth = {"Authorization": f"Bearer {token}"}
    rows = []
    with httpx.Client(base_url=base, timeout=_timeout(), limits=httpx.Limits(max_connections=16)) as client:
        def one(count, level, round_index, measured):
            request_id = str(uuid.uuid4())
            wall = time.time()
            started = time.perf_counter()
            error = None
            status = None
            try:
                response = client.post(PATH, json=_payload(count), headers={**auth, "X-Request-Id": request_id})
                status = response.status_code
            except httpx.TimeoutException as exc:
                error = type(exc).__name__
            except httpx.HTTPError as exc:
                error = type(exc).__name__
            return {"count": count, "concurrency": level, "round": round_index, "measured": measured,
                    "request_id": request_id, "status": status, "error": error, "started_at": wall,
                    "client_total": time.perf_counter() - started}

        with ThreadPoolExecutor(max_workers=max(concurrency)) as pool:
            for count in counts:
                for level in concurrency:
                    for round_index in range(-warmup, rounds):
                        futures = [pool.submit(one, count, level, round_index, round_index >= 0)
                                   for _ in range(level)]
                        rows.extend(f.result() for f in futures)
    return rows


def client(args):
    ready = Path(args.ready_file) if args.ready_file else None
    started = time.time()
    while ready is not None and not ready.exists():
        if time.time() - started > 1200:
            raise SystemExit("server not ready")
        time.sleep(1)
    token = os.environ["AI_SERVICE_TOKEN"]
    output = {"backend_provisional": BACKEND_PROVISIONAL, "base_url": args.base_url,
              "server_ready": json.loads(ready.read_text()) if ready else None,
              "contract": contract_checks(args.base_url, token, args.model_loaded)}
    if args.model_loaded:
        output["regression"] = regression(args.base_url, token)
        rows = load(args.base_url, token, args.counts, args.concurrency, args.rounds, args.warmup)
        time.sleep(1)
        timings = {}
        if args.timings and Path(args.timings).is_file():
            for line in Path(args.timings).read_text(encoding="utf-8").splitlines():
                record = json.loads(line)
                timings[record.get("request_id")] = record
        for row in rows:
            server = timings.get(row["request_id"], {})
            for key in ("asgi_total", "service_total", "search_total", "generate_total", "guard_wait", "max_rss_mib"):
                row[key] = server.get(key)
            if row["generate_total"] is not None:
                row["text_generation"] = row["generate_total"] - (row["guard_wait"] or 0.0)
            if row["search_total"] is not None and row["generate_total"] is not None:
                row["db_and_checks"] = row["search_total"] - row["generate_total"]
            if row["asgi_total"] is not None and row["service_total"] is not None:
                row["outside_service"] = row["asgi_total"] - row["service_total"]
        output["load_rows"] = rows
        output["load_summary"] = summarize_load(rows)
    Path(args.output).write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"contract_pass": sum(c["pass"] for c in output["contract"]),
                      "contract_total": len(output["contract"])}))


def summarize_load(rows):
    keys = ("client_total", "asgi_total", "outside_service", "guard_wait", "text_generation", "db_and_checks")
    groups = {}
    for row in rows:
        if row["measured"]:
            groups.setdefault((row["count"], row["concurrency"]), []).append(row)
    summary = []
    for (count, level), group in sorted(groups.items()):
        worst = max(r["client_total"] for r in group)
        summary.append({
            "count": count, "concurrency": level, "requests": len(group),
            "non_200": sum(r["status"] != 200 for r in group),
            "client_errors": sum(r["error"] is not None for r in group),
            **{key: summarize([r.get(key) for r in group]) for key in keys},
            "max_rss_mib": max((r.get("max_rss_mib") or 0) for r in group),
            "read_timeout_margin_seconds": BACKEND_PROVISIONAL["read_seconds"] - worst,
            "total_with_one_retry_worst_seconds": 2 * worst,
        })
    return summary


# ---------------------------------------------------------------- guard-check (fake 모델)

def guard_check(args):
    """fake 모델: client timeout 뒤 guard 유지·해제 순서와 끊긴 뒤 DB 검색 진행 여부를 기록한다."""
    import httpx
    import uvicorn

    import app.main as main_module
    from app.api.request_id import current_request_id
    from app.core.config import HttpSettings, RecommendationSettings
    from app.inference.model_runtime import InferenceGuard
    from app.matching import candidate_search
    from app.repository.embedding_repository import (
        CandidateCompatibilityResult,
        CandidateCompatibilityStatus,
        CandidateRankingResult,
        CompatibleCandidate,
    )

    timeline = []
    lock = threading.Lock()

    def stamp(event):
        with lock:
            timeline.append({"t": time.perf_counter(), "event": event, "request_id": current_request_id()})

    guard = InferenceGuard(timeout_seconds=None, is_ready=lambda: True)
    original_enter, original_exit = InferenceGuard.__enter__, InferenceGuard.__exit__

    def enter(self):
        stamp("guard_requested")
        result = original_enter(self)
        stamp("guard_acquired")
        return result

    def exit_(self, *exc):
        stamp("guard_releasing")
        return original_exit(self, *exc)

    InferenceGuard.__enter__, InferenceGuard.__exit__ = enter, exit_
    release = threading.Event()

    class Generator:
        def generate(self, text):
            with guard:
                stamp("encode_start")
                release.wait(30)
                stamp("encode_end")
            return object()

    class Runtime:
        def text_generator(self):
            return Generator()

    class Connection:
        def __enter__(self):
            stamp("db_connect")
            return self

        def __exit__(self, *exc):
            stamp("db_close")
            return False

        def execute(self, statement):
            pass

    class Repository:
        def check_candidate_compatibility(self, connection, pairs, query):
            stamp("db_candidate_check")
            return [CandidateCompatibilityResult(i, m, r, CandidateCompatibilityStatus.COMPATIBLE,
                                                 CompatibleCandidate(m, r, str(uuid.UUID(int=i + 1)), "a" * 64))
                    for i, (m, r) in enumerate(pairs)]

        def rank_candidates(self, connection, selected, query):
            stamp("db_rank")
            return [CandidateRankingResult(i, c.music_id, c.audio_revision, c.embedding_id,
                                           c.generation_profile_sha256, 0.3)
                    for i, c in enumerate(selected[:100], start=1)]

    candidate_search.prepare_text_embedding = lambda query: None
    candidate_search.connect_database = Connection
    candidate_search.AudioEmbeddingRepository = Repository
    app = main_module.app
    app.state.model_runtime = Runtime()
    app.state.http_settings = HttpSettings()
    app.state.recommendation_settings = RecommendationSettings()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    base = f"http://127.0.0.1:{args.port}"
    id_a, id_b = str(uuid.uuid4()), str(uuid.uuid4())
    facts = {"request_a": id_a, "request_b": id_b, "client_timeout_seconds": args.client_timeout}

    try:
        with httpx.Client(base_url=base, timeout=httpx.Timeout(args.client_timeout)) as client:
            client.post(PATH, json=_payload(2), headers={"X-Request-Id": id_a})
            facts["client_a"] = "completed_unexpectedly"
    except httpx.TimeoutException as exc:
        facts["client_a"] = type(exc).__name__
    facts["after_timeout_guard_locked"] = guard._lock.locked()
    facts["after_timeout_encode_finished"] = any(e["event"] == "encode_end" for e in timeline)

    result_b = {}

    def request_b():
        with httpx.Client(base_url=base, timeout=httpx.Timeout(30)) as client:
            response = client.post(PATH, json=_payload(2), headers={"X-Request-Id": id_b})
            result_b["status"] = response.status_code

    b_thread = threading.Thread(target=request_b)
    b_thread.start()
    time.sleep(0.5)
    facts["b_acquired_before_release"] = any(e["event"] == "guard_acquired" and e["request_id"] == id_b
                                             for e in timeline)
    facts["b_requested_before_release"] = any(e["event"] == "guard_requested" and e["request_id"] == id_b
                                              for e in timeline)
    release.set()
    b_thread.join(30)
    time.sleep(0.5)
    facts["b_status"] = result_b.get("status")
    server.should_exit = True
    thread.join(10)

    def first(event, request_id):
        return next((e["t"] for e in timeline if e["event"] == event and e["request_id"] == request_id), None)

    a_end, a_release, b_acquire = first("encode_end", id_a), first("guard_releasing", id_a), first("guard_acquired", id_b)
    facts["a_encode_end_before_guard_release"] = a_end is not None and a_release is not None and a_end <= a_release
    facts["a_guard_release_before_b_acquire"] = a_release is not None and b_acquire is not None and a_release <= b_acquire
    facts["a_db_after_client_disconnect"] = [e["event"] for e in timeline
                                             if e["request_id"] == id_a and e["event"].startswith("db_")]
    origin = timeline[0]["t"] if timeline else 0
    facts["timeline"] = [{**e, "t": round(e["t"] - origin, 4)} for e in timeline]
    Path(args.output).write_text(json.dumps(facts, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in facts.items() if k != "timeline"}, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("serve")
    p.add_argument("--audio-dir", required=True)
    p.add_argument("--candidates", type=int, default=5000)
    p.add_argument("--ready-file", required=True)
    p.add_argument("--timings", required=True)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(handler=serve)
    p = sub.add_parser("client")
    p.add_argument("--base-url", required=True)
    p.add_argument("--ready-file")
    p.add_argument("--timings", default="")
    p.add_argument("--output", required=True)
    p.add_argument("--model-loaded", action="store_true")
    p.add_argument("--counts", type=int, nargs="+", default=[10, 5000])
    p.add_argument("--concurrency", type=int, nargs="+", default=[1, 2, 4])
    p.add_argument("--rounds", type=int, default=20)
    p.add_argument("--warmup", type=int, default=2)
    p.set_defaults(handler=client)
    p = sub.add_parser("guard-check")
    p.add_argument("--output", required=True)
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--client-timeout", type=float, default=0.5)
    p.set_defaults(handler=guard_check)
    args = parser.parse_args(argv)
    args.handler(args)


if __name__ == "__main__":
    main()
