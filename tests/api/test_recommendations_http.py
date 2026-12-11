"""추천 검색 HTTP 계약: app/main.py의 실제 app(middleware·오류 handler·router)과 fake 모델·fake DB.

실제 MSCLAP·PostgreSQL을 쓰지 않는다. 실서버(uvicorn)·실DB·실모델 검증은 별도 실험 문서에 있다.
"""

import json
import logging
import math
import re

import psycopg
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.api.routes import health
from app.core.config import HttpSettings, RecommendationSettings
from app.embedding.text_embedding import TextEmbeddingError, TextTokenLimitExceeded
from app.inference.model_runtime import InferenceBusy, ModelNotReady
from app.matching import candidate_search
from app.matching.music_similarity import RESULT_VERSION, provisional_music_similarity
from app.repository.embedding_repository import (
    CandidateCompatibilityResult,
    CandidateCompatibilityStatus as Status,
    CandidateRankingResult,
    EmbeddingConflict,
)
from tests.matching.test_candidate_search import Fakes, identity

PATH = "/internal/v1/recommendations/search"
# 테스트 전용 토큰(96자 b64token). 실제 비밀이 아니다.
TOKEN = "test-only." + "b" * 86
REQUEST_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


def music_id(index):
    return f"01890a5d-ac96-774b-8cce-{index:012x}"


def payload(count=2, text="calm piano"):
    return {"canonicalText": text,
            "candidates": [{"musicId": music_id(i), "audioRevision": 1} for i in range(count)]}


class Runtime:
    def __init__(self, generator, error=None):
        self.generator = generator
        self.error = error
        self.calls = 0

    def text_generator(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.generator


def ranker(cosines):
    """선택된 후보 순서대로 주어진 raw cosine을 매겨 Top100을 만든다."""

    def rank(selected):
        rows = [CandidateRankingResult(0, c.music_id, c.audio_revision, c.embedding_id,
                                       c.generation_profile_sha256, cosine)
                for c, cosine in zip(selected, cosines(len(selected)))]
        rows.sort(key=lambda row: (-row.raw_cosine, row.music_id.encode()))
        return [CandidateRankingResult(rank, *(r.music_id, r.audio_revision, r.embedding_id,
                                               r.generation_profile_sha256, r.raw_cosine))
                for rank, r in enumerate(rows[:100], start=1)]

    return rank


@pytest.fixture
def env(monkeypatch):
    fakes = Fakes()
    fakes.rank = ranker(lambda n: [0.5 - i / 1000 for i in range(n)])
    monkeypatch.setattr(candidate_search, "connect_database", fakes.connect)
    monkeypatch.setattr(candidate_search, "AudioEmbeddingRepository", lambda: fakes)
    monkeypatch.setattr(health, "check_database", lambda: "0.8.0")
    state = main_module.app.state
    runtime = Runtime(fakes)
    monkeypatch.setattr(state, "model_runtime", runtime, raising=False)
    monkeypatch.setattr(state, "http_settings", HttpSettings(), raising=False)
    monkeypatch.setattr(state, "recommendation_settings", RecommendationSettings(), raising=False)

    class Env:
        pass

    value = Env()
    value.fakes, value.runtime, value.state = fakes, runtime, state
    value.client = TestClient(main_module.app, raise_server_exceptions=False)
    value.settings = lambda **kw: monkeypatch.setattr(state, "http_settings", HttpSettings(**kw))
    return value


def assert_error(response, status, code, retryable=False, retry_after=None):
    assert response.status_code == status, response.text
    body = response.json()
    assert (body["code"], body["retryable"]) == (code, retryable)
    assert body["requestId"] == response.headers["X-Request-Id"]
    assert response.headers.get("Retry-After") == retry_after
    assert "raw" not in response.text.lower()
    # Accepted 010: 실패를 정상 결과(0건 포함)로 돌려주지 않는다. 요청 오류·인증 실패는 재시도하지 않는다.
    assert "results" not in body
    assert type(body["retryable"]) is bool
    if status in (400, 401, 403, 413, 415, 422):
        assert body["retryable"] is False
    return body


# ---------------------------------------------------------------- 임시식·resultVersion

@pytest.mark.parametrize("cosine,expected", [
    (0.0, 0.0), (0.4, 100.0), (0.1, 25.0), (0.2, 50.0), (0.41, 100.0), (1.0, 100.0),
    (-0.0001, 0.0), (-1.0, 0.0),
])
def test_provisional_formula_boundaries(cosine, expected):
    assert provisional_music_similarity(cosine) == pytest.approx(expected, abs=1e-12)
    assert 0.0 <= provisional_music_similarity(cosine) <= 100.0


def test_provisional_formula_is_unrounded_and_monotone():
    assert provisional_music_similarity(0.123456789) == pytest.approx(30.86419725)
    values = [provisional_music_similarity(c / 1000) for c in range(-1000, 1001)]
    assert values == sorted(values)


@pytest.mark.parametrize("value", [math.nan, math.inf, 1.01, -1.01, "0.1", True, None])
def test_provisional_formula_rejects_invalid_cosine(value):
    with pytest.raises(ValueError):
        provisional_music_similarity(value)


def test_result_version_is_fixed_43_characters_in_contract_format():
    assert RESULT_VERSION == "rec1.msclap2023.rawcos.lin0-0.4.provisional"
    assert len(RESULT_VERSION) == 43
    assert re.fullmatch(r"[A-Za-z0-9._-]{1,64}", RESULT_VERSION)


# ---------------------------------------------------------------- 정상 응답

def test_router_is_registered_in_main_app():
    # FastAPI 0.162는 포함된 router를 app.routes에 펼치지 않으므로 OpenAPI 경로로 확인한다.
    assert "post" in main_module.app.openapi()["paths"][PATH]


def test_success_response_contract(env):
    env.fakes.rank = ranker(lambda n: [0.2, 0.5][:n])
    response = env.client.post(PATH, json=payload(), headers={"X-Request-Id": REQUEST_ID})
    assert response.status_code == 200
    assert response.headers["X-Request-Id"] == REQUEST_ID
    assert response.json() == {
        "resultVersion": RESULT_VERSION,
        "results": [
            {"rank": 1, "musicId": music_id(1), "audioRevision": 1, "musicSimilarity": 100.0, "details": None},
            {"rank": 2, "musicId": music_id(0), "audioRevision": 1, "musicSimilarity": 50.0, "details": None},
        ],
    }
    assert env.fakes.names == ["generate", "connect", "execute", "check", "rank", "exit"]
    assert env.fakes.events[0] == ("generate", "calm piano")


def test_raw_cosine_orders_results_and_ties_keep_equal_scores(env):
    # 0.4 이상은 모두 100이지만 순서는 raw cosine이 정한다.
    env.fakes.rank = ranker(lambda n: [0.45, 0.9, 0.6, 0.1, 0.1][:n])
    results = env.client.post(PATH, json=payload(5)).json()["results"]
    assert [r["musicId"] for r in results] == [music_id(i) for i in (1, 2, 0, 3, 4)]
    assert [r["musicSimilarity"] for r in results] == [100.0, 100.0, 100.0, 25.0, 25.0]


def test_top_100_for_more_than_100_candidates(env):
    results = env.client.post(PATH, json=payload(150)).json()["results"]
    assert len(results) == 100
    assert [r["rank"] for r in results] == list(range(1, 101))
    scores = [r["musicSimilarity"] for r in results]
    assert scores == sorted(scores, reverse=True)


def test_candidate_limit_boundary_5000_accepted_5001_rejected(env):
    assert env.client.post(PATH, json=payload(5000)).status_code == 200
    env.fakes.events.clear()
    body = assert_error(env.client.post(PATH, json=payload(5001)), 422, "TOO_MANY_CANDIDATES")
    assert body["message"]
    assert env.fakes.names == []


def test_candidate_limit_is_a_setting(env, monkeypatch):
    monkeypatch.setattr(env.state, "recommendation_settings", RecommendationSettings(max_candidates=3))
    assert env.client.post(PATH, json=payload(3)).status_code == 200
    assert_error(env.client.post(PATH, json=payload(4)), 422, "TOO_MANY_CANDIDATES")


# ---------------------------------------------------------------- 400 / 422 (추론·DB 전)

@pytest.mark.parametrize("content", [
    b'{"canonicalText": "calm", "candidates": [',
    b'{"candidates": []}',
    b'{"canonicalText": "calm"}',
    b'{"canonicalText": "calm", "candidates": [{"musicId": "01890a5d-ac96-774b-8cce-000000000000"}]}',
    b'[]',
    b'',
])
def test_malformed_or_missing_fields_are_400(env, content):
    response = env.client.post(PATH, content=content, headers={"Content-Type": "application/json"})
    assert_error(response, 400, "INVALID_REQUEST_BODY")
    assert env.runtime.calls == 0 and env.fakes.names == []


@pytest.mark.parametrize("body,code", [
    ({"canonicalText": "calm piano 2", "candidates": payload()["candidates"]}, "INVALID_CANONICAL_TEXT"),
    ({"canonicalText": "  ", "candidates": payload()["candidates"]}, "INVALID_CANONICAL_TEXT"),
    ({"canonicalText": "", "candidates": payload()["candidates"]}, "INVALID_CANONICAL_TEXT"),
    ({"canonicalText": "a" * 200_000 + "!", "candidates": payload()["candidates"]}, "INVALID_CANONICAL_TEXT"),
    ({"canonicalText": 1, "candidates": payload()["candidates"]}, "INVALID_CANONICAL_TEXT"),
    ({"canonicalText": "calm", "candidates": [{"musicId": music_id(0).upper(), "audioRevision": 1}]},
     "INVALID_CANDIDATE_FORMAT"),
    ({"canonicalText": "calm", "candidates": [{"musicId": music_id(0), "audioRevision": "1"}]},
     "INVALID_CANDIDATE_FORMAT"),
    ({"canonicalText": "calm", "candidates": [{"musicId": music_id(0), "audioRevision": 0}]},
     "INVALID_CANDIDATE_FORMAT"),
    ({"canonicalText": "calm", "candidates": "x"}, "INVALID_CANDIDATE_FORMAT"),
    ({"canonicalText": "calm", "candidates": [{"musicId": music_id(0), "audioRevision": 1},
                                              {"musicId": music_id(0), "audioRevision": 2}]},
     "DUPLICATE_CANDIDATE"),
    ({"canonicalText": "calm 2", "candidates": [{"musicId": "bad", "audioRevision": 1}]},
     "INVALID_CANONICAL_TEXT"),
    ({"canonicalText": "calm", "candidates": []}, "EMPTY_CANDIDATES"),
])
def test_content_errors_are_422_before_inference(env, body, code):
    assert_error(env.client.post(PATH, json=body), 422, code)
    assert env.runtime.calls == 0 and env.fakes.names == []


def test_token_limit_is_422_invalid_canonical_text_without_database(env):
    env.fakes.errors["generate"] = TextTokenLimitExceeded("too long")
    assert_error(env.client.post(PATH, json=payload()), 422, "INVALID_CANONICAL_TEXT")
    assert env.fakes.names == ["generate"]


# ---------------------------------------------------------------- 후보 사용 불가

def diagnose_with(statuses):
    def diagnose(pairs):
        return [CandidateCompatibilityResult(i, *pair, statuses.get(i, Status.COMPATIBLE),
                                             identity(i, pair) if statuses.get(i) is None else None)
                for i, pair in enumerate(pairs)]
    return diagnose


def test_unusable_candidates_are_422_with_reasons(env):
    env.fakes.diagnose = diagnose_with({1: Status.MISSING_SOURCE, 2: Status.MISSING_EMBEDDING,
                                        3: Status.INCOMPATIBLE_PROFILE, 4: Status.INVALID_DIMENSION,
                                        5: Status.DELETED})
    body = assert_error(env.client.post(PATH, json=payload(7)), 422, "CANDIDATE_UNUSABLE")
    assert body["invalidCandidateCount"] == 5
    assert body["invalidCandidates"] == [
        {"musicId": music_id(1), "audioRevision": 1, "reason": "NOT_FOUND"},
        {"musicId": music_id(2), "audioRevision": 1, "reason": "EMBEDDING_MISSING"},
        {"musicId": music_id(3), "audioRevision": 1, "reason": "PROFILE_INCOMPATIBLE"},
        {"musicId": music_id(4), "audioRevision": 1, "reason": "PROFILE_INCOMPATIBLE"},
        {"musicId": music_id(5), "audioRevision": 1, "reason": "DELETED"},
    ]
    assert "rank" not in env.fakes.names


def test_unusable_candidates_list_is_capped_at_100_with_total_count(env):
    env.fakes.diagnose = diagnose_with({i: Status.MISSING_SOURCE for i in range(150)})
    body = assert_error(env.client.post(PATH, json=payload(150)), 422, "CANDIDATE_UNUSABLE")
    assert len(body["invalidCandidates"]) == 100 and body["invalidCandidateCount"] == 150
    assert body["invalidCandidates"][0]["musicId"] == music_id(0)


def test_ambiguous_profile_is_internal_error_and_logs_status_only(env, caplog):
    env.fakes.diagnose = diagnose_with({0: Status.AMBIGUOUS_PROFILE, 1: Status.MISSING_SOURCE})
    caplog.set_level(logging.ERROR)
    body = assert_error(env.client.post(PATH, json=payload()), 500, "INTERNAL_ERROR")
    assert "invalidCandidates" not in body
    assert "AMBIGUOUS_PROFILE" in caplog.text and body["requestId"] in caplog.text


# ---------------------------------------------------------------- 모델·DB·내부 오류

@pytest.mark.parametrize("error,status,code,retryable,retry_after", [
    (ModelNotReady("x"), 503, "MODEL_NOT_READY", True, "1"),
    (InferenceBusy("x"), 429, "INFERENCE_BUSY", True, "1"),
])
def test_runtime_errors(env, monkeypatch, error, status, code, retryable, retry_after):
    env.runtime.error = error
    assert_error(env.client.post(PATH, json=payload()), status, code, retryable, retry_after)
    assert env.fakes.names == []


def test_inference_busy_inside_guard_is_429(env):
    env.fakes.errors["generate"] = InferenceBusy("x")
    assert_error(env.client.post(PATH, json=payload()), 429, "INFERENCE_BUSY", True, "1")


def test_database_unavailable_is_503(env):
    env.fakes.errors["connect"] = psycopg.OperationalError("connection to secret-host failed")
    response = env.client.post(PATH, json=payload())
    assert_error(response, 503, "DATABASE_UNAVAILABLE", True, "1")
    assert "secret-host" not in response.text


def test_inference_failure_is_500_inference_failed(env):
    env.fakes.errors["generate"] = TextEmbeddingError("MSCLAP Text Embedding generation failed")
    assert_error(env.client.post(PATH, json=payload()), 500, "INFERENCE_FAILED")
    assert "connect" not in env.fakes.names


def test_internal_inconsistency_is_500_internal_error(env):
    env.fakes.errors["rank"] = EmbeddingConflict("candidate_ranking_mismatch")
    response = env.client.post(PATH, json=payload())
    assert_error(response, 500, "INTERNAL_ERROR")
    assert "candidate_ranking_mismatch" not in response.text


def test_no_504_without_timeout_setting(env):
    # AI 내부 요청 시간 한도가 정해지지 않았으므로 느린 추론도 504가 아니다.
    import time
    env.fakes.on_generate = lambda: time.sleep(0.2)
    assert env.client.post(PATH, json=payload()).status_code == 200


# ---------------------------------------------------------------- 인증 우선순위

@pytest.mark.parametrize("kwargs", [
    {"json": payload()},
    {"json": {"canonicalText": "bad 1", "candidates": []}},
    {"content": b"{", "headers": {"Content-Type": "application/json"}},
    {"content": b"x" * (1024 * 1024 + 1), "headers": {"Content-Type": "application/json"}},
])
def test_auth_failure_precedes_validation_and_body_limit(env, kwargs):
    env.settings(service_auth_enabled=True, service_token=TOKEN, request_body_limit_enabled=True)
    response = env.client.post(PATH, **kwargs)
    assert_error(response, 401, "UNAUTHORIZED")
    assert env.runtime.calls == 0 and env.fakes.names == []


def test_valid_token_succeeds_and_health_needs_no_token(env):
    env.settings(service_auth_enabled=True, service_token=TOKEN)
    response = env.client.post(PATH, json=payload(), headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 200
    assert env.client.get("/health/live").json() == {"status": "ok"}
    ready = env.client.get("/health/ready")
    assert ready.status_code == 200 and "X-Request-Id" in ready.headers


# ---------------------------------------------------------------- 본문 1MiB

def padded_body(size):
    base = json.dumps({"canonicalText": "", "candidates": payload()["candidates"]}).encode()
    return base.replace(b'""', b'"' + b"a" * (size - len(base)) + b'"')


def test_body_limit_boundary_when_enabled(env):
    env.settings(request_body_limit_enabled=True)
    headers = {"Content-Type": "application/json"}
    assert env.client.post(PATH, content=padded_body(1024 * 1024), headers=headers).status_code == 200
    env.fakes.events.clear()
    assert_error(env.client.post(PATH, content=padded_body(1024 * 1024 + 1), headers=headers),
                 413, "REQUEST_TOO_LARGE")

    def chunks(data):
        for start in range(0, len(data), 64 * 1024):
            yield data[start:start + 64 * 1024]

    assert_error(env.client.post(PATH, content=chunks(padded_body(1024 * 1024 + 1)), headers=headers),
                 413, "REQUEST_TOO_LARGE")
    assert env.fakes.names == []


def test_body_limit_off_by_default(env):
    headers = {"Content-Type": "application/json"}
    assert env.client.post(PATH, content=padded_body(1024 * 1024 + 1), headers=headers).status_code == 200
