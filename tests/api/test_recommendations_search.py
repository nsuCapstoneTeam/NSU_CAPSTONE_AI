"""POST /internal/v1/recommendations/search 경계 테스트.

실제 MSCLAP과 실제 DB를 쓰지 않는다. fake 모델·fake repository·fake 연결만 사용한다.
router는 app/main.py에 등록하지 않으므로 테스트 전용 app에 mount한다.
"""

import json
import math

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.main as main_module
from app.api.routes import recommendations as route_module
from app.api.routes.recommendations import get_recommendation_service
from app.api.schemas.recommendations import (
    RecommendationResult,
    RecommendationSearchRequest,
    RecommendationSearchResponse,
    build_search_response,
)
from app.embedding.text_embedding import TextTokenLimitExceeded
from app.inference.model_runtime import ModelNotReady, ModelRuntime, ModelState
from app.matching import candidate_search
from app.matching.candidate_search import CandidateValidationFailed
from app.matching.recommendation_result import (
    GenerationProvenance,
    InternalRecommendationItem,
    InternalRecommendationResult,
    RecommendationProvenance,
)
from app.matching.recommendation_service import (
    RecommendationSearchBlocked,
    RecommendationSearchService,
)
from app.repository.embedding_repository import (
    CandidateCompatibilityResult,
    CandidateCompatibilityStatus as Status,
    CandidateRankingResult,
)
from tests.helpers.model_runtime import (
    join_loader_threads,
    make_fake_wrapper,
    patch_identity_checks,
    runtime_settings,
    wait_until,
)
from tests.matching.test_candidate_search import Fakes, identity


PATH = "/internal/v1/recommendations/search"
ID_A = "01890a5d-ac96-774b-bcce-b302099a8057"
ID_B = "01890a5d-ac96-774b-8cce-b302099a8058"
ID_C = "01890a5d-ac96-774b-acce-b302099a8059"
TEXT = "Calm Piano, R&B - lofi"


def body(text=TEXT, candidates=None):
    if candidates is None:
        candidates = [{"musicId": ID_A, "audioRevision": 1}, {"musicId": ID_B, "audioRevision": 7}]
    return {"canonicalText": text, "candidates": candidates}


class RecordingService:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def rank(self, canonical_text, candidates):
        self.calls.append((canonical_text, candidates))
        if self.error is not None:
            raise self.error
        return ()


def client_with(service):
    app = FastAPI()
    app.include_router(route_module.router)
    app.dependency_overrides[get_recommendation_service] = lambda: service
    return TestClient(app)


# ---------------------------------------------------------------- 요청 schema

def test_valid_request_keeps_text_and_pair_order_unchanged():
    request = RecommendationSearchRequest.model_validate(body())
    assert request.canonicalText == TEXT
    assert request.candidate_pairs() == ((ID_A, 1), (ID_B, 7))


@pytest.mark.parametrize(
    "text",
    ["", " ", "   ", "calm piano 2", "잔잔한 피아노", "calm\tpiano", "calm piano\n", "calm\x00piano",
     "calm_piano", "calm.piano", "café", None, 1, ["calm"]],
)
def test_rejects_canonical_text_outside_agreed_character_set(text):
    with pytest.raises(ValidationError):
        RecommendationSearchRequest.model_validate(body(text=text))


@pytest.mark.parametrize("text", ["a", "&", "-", ",", " piano ", "Hip-Hop, R&B"])
def test_accepts_agreed_character_set(text):
    assert RecommendationSearchRequest.model_validate(body(text=text)).canonicalText == text


@pytest.mark.parametrize(
    "music_id",
    [
        ID_A.upper(),
        "01890a5d-ac96-474b-bcce-b302099a8057",  # UUIDv4
        "01890a5d-ac96-774b-7cce-b302099a8057",  # variant 오류
        "01890a5dac96774bbcceb302099a8057",
        ID_A + "\n",
        " " + ID_A,
        "",
        1,
        None,
    ],
)
def test_rejects_music_id_that_is_not_lowercase_uuidv7(music_id):
    with pytest.raises(ValidationError):
        RecommendationSearchRequest.model_validate(
            body(candidates=[{"musicId": music_id, "audioRevision": 1}])
        )


@pytest.mark.parametrize("revision", ["1", 1.0, True, 0, -1, 9223372036854775808, None])
def test_rejects_audio_revision_that_is_not_positive_json_integer(revision):
    with pytest.raises(ValidationError):
        RecommendationSearchRequest.model_validate(
            body(candidates=[{"musicId": ID_A, "audioRevision": revision}])
        )


def test_accepts_audio_revision_upper_bound():
    request = RecommendationSearchRequest.model_validate(
        body(candidates=[{"musicId": ID_A, "audioRevision": 9223372036854775807}])
    )
    assert request.candidate_pairs() == ((ID_A, 9223372036854775807),)


@pytest.mark.parametrize("second_revision", [1, 2])
def test_rejects_repeated_music_id_without_removing_it(second_revision):
    with pytest.raises(ValidationError, match="musicId must not repeat"):
        RecommendationSearchRequest.model_validate(body(candidates=[
            {"musicId": ID_A, "audioRevision": 1},
            {"musicId": ID_A, "audioRevision": second_revision},
        ]))


@pytest.mark.parametrize("missing", ["canonicalText", "candidates"])
def test_rejects_missing_required_field(missing):
    payload = body()
    del payload[missing]
    with pytest.raises(ValidationError):
        RecommendationSearchRequest.model_validate(payload)


def test_rejects_candidate_with_missing_fields_and_non_list_candidates():
    for candidates in ([{"musicId": ID_A}], [{"audioRevision": 1}], {"musicId": ID_A}, "x"):
        with pytest.raises(ValidationError):
            RecommendationSearchRequest.model_validate(body(candidates=candidates))


# ---------------------------------------------------------------- 응답 DTO

def provenance():
    profile = {"model": "m", "model_version": "v", "generation_version": "g",
               "checkpoint_revision": "a" * 40, "checkpoint_sha256": "b" * 64}
    return RecommendationProvenance(GenerationProvenance.from_profile(profile), ())


def internal_result(scores):
    items = []
    for rank, (music_id, score) in enumerate(scores, start=1):
        candidate = identity(rank, (music_id, rank))
        ranking = CandidateRankingResult(rank, candidate.music_id, candidate.audio_revision,
                                         candidate.embedding_id, candidate.generation_profile_sha256,
                                         0.9 - rank / 100)
        items.append(InternalRecommendationItem(ranking, score))
    # build_search_response는 safe_items만 읽는다. 점수 값은 테스트 전용이며 승인된 공식이 아니다.
    return InternalRecommendationResult(tuple(items), provenance())


def test_response_contains_only_contract_fields_and_null_details():
    response = build_search_response(internal_result([(ID_A, 80.5), (ID_B, 80.5)]), "test.v-1_0")
    payload = json.loads(response.model_dump_json())
    assert payload == {
        "resultVersion": "test.v-1_0",
        "results": [
            {"rank": 1, "musicId": ID_A, "audioRevision": 1, "musicSimilarity": 80.5, "details": None},
            {"rank": 2, "musicId": ID_B, "audioRevision": 2, "musicSimilarity": 80.5, "details": None},
        ],
    }
    assert "rawCosine" not in response.model_dump_json() and "raw_cosine" not in response.model_dump_json()


def test_response_preserves_unrounded_music_similarity():
    response = build_search_response(internal_result([(ID_A, 66.66666666666667)]), "v")
    assert json.loads(response.model_dump_json())["results"][0]["musicSimilarity"] == 66.66666666666667


@pytest.mark.parametrize("version", ["", "a" * 65, "v 1", "v/1", "v1\n", "버전"])
def test_response_rejects_result_version_format(version):
    with pytest.raises(ValidationError):
        RecommendationSearchResponse(resultVersion=version, results=[])


def result_row(rank=1, music_id=ID_A, similarity=50.0, **overrides):
    values = {"rank": rank, "musicId": music_id, "audioRevision": 1,
              "musicSimilarity": similarity, "details": None}
    values.update(overrides)
    return values


@pytest.mark.parametrize(
    "rows",
    [
        [result_row(rank=2)],
        [result_row(1, ID_A), result_row(3, ID_B)],
        [result_row(1, ID_A, 10.0), result_row(2, ID_B, 20.0)],
        [result_row(1, ID_A), result_row(2, ID_A)],
        [result_row(similarity=math.nan)],
        [result_row(similarity=math.inf)],
        [result_row(similarity=-0.1)],
        [result_row(similarity=100.1)],
        [result_row(similarity=True)],
        [result_row(similarity="50")],
        [result_row(details={})],
        [result_row(music_id=ID_A.upper())],
    ],
)
def test_response_rejects_contract_violations(rows):
    with pytest.raises(ValidationError):
        RecommendationSearchResponse(resultVersion="v", results=rows)


def test_response_requires_details_key_and_caps_results_at_100():
    row = result_row()
    del row["details"]
    with pytest.raises(ValidationError):
        RecommendationResult(**row)
    with pytest.raises(ValidationError):
        RecommendationSearchResponse(resultVersion="v", results=[
            result_row(rank, f"01890a5d-ac96-774b-8cce-{rank:012x}", 1.0) for rank in range(1, 102)
        ])


# ---------------------------------------------------------------- HTTP 경계(테스트 전용 app)

def test_router_is_not_registered_in_main_app():
    paths = {getattr(route, "path", None) for route in main_module.app.routes}
    assert PATH not in paths


def test_route_passes_text_and_pairs_unchanged_and_never_returns_success():
    service = RecordingService()
    client = client_with(service)
    with pytest.raises(RecommendationSearchBlocked, match="music_similarity_and_result_version_blocked"):
        client.post(PATH, json=body())
    assert service.calls == [(TEXT, ((ID_A, 1), (ID_B, 7)))]


def test_route_does_not_return_200_for_blocked_response():
    response = TestClient(client_with(RecordingService()).app, raise_server_exceptions=False).post(
        PATH, json=body())
    assert response.status_code == 500


@pytest.mark.parametrize(
    "payload",
    [
        body(text="calm piano 2"),
        body(candidates=[{"musicId": ID_A.upper(), "audioRevision": 1}]),
        body(candidates=[{"musicId": ID_A, "audioRevision": "1"}]),
        body(candidates=[{"musicId": ID_A, "audioRevision": 1}, {"musicId": ID_A, "audioRevision": 2}]),
    ],
)
def test_invalid_request_does_not_reach_service(payload):
    service = RecordingService()
    response = client_with(service).post(PATH, json=payload)
    # FastAPI 기본 검증 응답이다. 010 오류 본문·code 매핑은 BLOCKED.
    assert response.status_code == 422
    assert service.calls == []


@pytest.mark.parametrize(
    "error",
    [ModelNotReady("model is not ready"), TextTokenLimitExceeded("token limit"),
     CandidateValidationFailed([])],
)
def test_service_errors_are_not_mapped_until_codes_are_agreed(error):
    # status·code 매핑이 BLOCKED이므로 handler 없이 그대로 전파된다.
    with pytest.raises(type(error)):
        client_with(RecordingService(error)).post(PATH, json=body())


# ---------------------------------------------------------------- 내부 서비스

class FakeRuntime:
    def __init__(self, generator=None, error=None):
        self.generator = generator
        self.error = error
        self.calls = 0

    def text_generator(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.generator


@pytest.fixture
def fakes(monkeypatch):
    value = Fakes()
    monkeypatch.setattr(candidate_search, "connect_database", value.connect)
    return value


def test_service_uses_runtime_generator_and_candidate_search(fakes):
    # 기본 fake는 raw cosine이 모두 같으므로 musicId byte 순서로 정렬된 입력을 쓴다.
    pairs = ((ID_B, 7), (ID_C, 3), (ID_A, 1))
    results = RecommendationSearchService(FakeRuntime(fakes), fakes).rank(TEXT, pairs)

    assert fakes.names == ["generate", "connect", "execute", "check", "rank", "exit"]
    assert fakes.events[0] == ("generate", TEXT)
    assert fakes.events[3][2] == pairs
    assert results == tuple(fakes.ranked)


def test_service_returns_top_100_by_raw_cosine(fakes):
    pairs = tuple((f"01890a5d-ac96-774b-8cce-{index:012x}", 1) for index in range(150))
    fakes.rank = lambda selected: [
        CandidateRankingResult(rank, c.music_id, c.audio_revision, c.embedding_id,
                               c.generation_profile_sha256, 1 - rank / 1000)
        for rank, c in enumerate(selected[:100], start=1)
    ]
    results = RecommendationSearchService(FakeRuntime(fakes), fakes).rank(TEXT, pairs)
    assert len(results) == 100
    assert [row.rank for row in results] == list(range(1, 101))


def test_service_fails_whole_request_when_any_candidate_is_incompatible(fakes):
    def diagnose(pairs):
        rows = [CandidateCompatibilityResult(i, *pair, Status.COMPATIBLE, identity(i, pair))
                for i, pair in enumerate(pairs)]
        rows[1] = CandidateCompatibilityResult(1, *pairs[1], Status.INCOMPATIBLE_PROFILE, None)
        return rows

    fakes.diagnose = diagnose
    with pytest.raises(CandidateValidationFailed):
        RecommendationSearchService(FakeRuntime(fakes), fakes).rank(TEXT, ((ID_A, 1), (ID_B, 1)))
    assert "rank" not in fakes.names


def test_service_rejects_model_not_ready_before_database(fakes):
    runtime = FakeRuntime(error=ModelNotReady("model is not ready"))
    with pytest.raises(ModelNotReady):
        RecommendationSearchService(runtime, fakes).rank(TEXT, ((ID_A, 1),))
    assert fakes.names == []


def test_service_blocks_empty_candidates_before_inference(fakes):
    runtime = FakeRuntime(fakes)
    with pytest.raises(RecommendationSearchBlocked, match="empty_candidates_policy_blocked"):
        RecommendationSearchService(runtime, fakes).rank(TEXT, ())
    assert runtime.calls == 0 and fakes.names == []


def test_service_rejects_duplicate_music_id_before_inference(fakes):
    runtime = FakeRuntime(fakes)
    with pytest.raises(ValueError, match="duplicate_music_id"):
        RecommendationSearchService(runtime, fakes).rank(TEXT, ((ID_A, 1), (ID_A, 2)))
    assert runtime.calls == 0 and fakes.names == []


# ---------------------------------------------------------------- 실제 ModelRuntime + fake 모델

@pytest.fixture
def runtime_factory(monkeypatch, tmp_path):
    patch_identity_checks(monkeypatch)
    created = []

    def make(state):
        wrapper, recorder = make_fake_wrapper(tmp_path)
        runtime = ModelRuntime(runtime_settings(), model_loader=lambda: wrapper,
                               request_process_shutdown=lambda: None, exit_process=lambda code: None)
        created.append(runtime)
        if state is ModelState.READY:
            runtime.start()
            assert wait_until(lambda: runtime.state is ModelState.READY)
        return runtime, recorder

    yield make
    for runtime in created:
        runtime.shutdown()
    join_loader_threads()


def test_not_started_runtime_raises_model_not_ready_without_inference(runtime_factory, fakes):
    runtime, recorder = runtime_factory(ModelState.NOT_STARTED)
    with pytest.raises(ModelNotReady):
        RecommendationSearchService(runtime, fakes).rank(TEXT, ((ID_A, 1),))
    assert recorder.calls == [] and fakes.names == []


def test_ready_runtime_runs_text_inference_through_shared_guard(runtime_factory, fakes):
    runtime, recorder = runtime_factory(ModelState.READY)
    # fake 모델은 3차원 벡터를 내므로 DB 경계 직전 검사에서 거부된다. 추론 경로와 guard 연결만 확인한다.
    with pytest.raises(ValueError, match="invalid_embedding_dimension"):
        RecommendationSearchService(runtime, fakes).rank(TEXT, ((ID_A, 1),))
    assert recorder.calls == ["tokenizer", "text"]
    assert recorder.max_active == 1
    assert fakes.names == []
