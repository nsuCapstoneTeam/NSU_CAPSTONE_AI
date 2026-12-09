"""NSUAI-49: 등록·상태 조회·추천을 실제 HTTP 경계에서 이어서 검증한다.

- 앱: `app.main.app`을 실제 uvicorn으로 띄운다. lifespan, Router, Middleware, 오류 handler, 등록 서비스,
  CandidateSearch, Repository, PostgreSQL/pgvector는 모두 production component다.
- 모델: 기본 테스트는 `ModelRuntime`의 로더와 생성기만 fake로 바꾼다. 상태 전이(LOADING→READY), 공유
  InferenceGuard, 등록 slot은 실제 `ModelRuntime`이 처리한다. fake 결과는 실제 MSCLAP 검증이 아니다.
- DB: `migration_database`가 만든 무작위 이름의 격리 DB만 쓰고 끝나면 지운다.
- 응답 schema: 상태 코드가 `docs/api/openapi.yaml`의 해당 operation에 문서화돼 있는지, 본문이 그 schema를
  만족하는지 jsonschema로 검사한다. 오류 status·code 다수는 Proposed(017 후속·019·024)이며, 여기서는 현재
  구현의 회귀로만 확인한다. 계약을 확정하지 않는다.

opt-in: `RUN_IDENTITY_MIGRATION_TESTS=1`과 DB_* (CI 기본 실행에서는 skip).
실제 MSCLAP 대표 경로(`test_real_msclap_*`)는 추가로 `RUN_REAL_MSCLAP_SEARCH_TESTS=1`, `HF_HUB_OFFLINE=1`,
`TRANSFORMERS_OFFLINE=1`, `HF_HUB_CACHE`(read-only model cache), `MSCLAP_HTTP_MP3`(56~60초 MP3 1개)가 필요하다.
"""

import copy
import hashlib
import os
import re
import socket
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import jsonschema
import pytest
import torch
import uvicorn
import yaml

import app.main as main_module
from app.core.database import connect_database
from app.core.migrations import apply_migrations
from app.embedding.audio_embedding import PREPROCESSING_VERSION, AudioEmbeddingError, AudioEmbeddingResult
from app.embedding.text_embedding import TextEmbeddingError
from app.inference.model_runtime import ModelRuntime, ModelState
from app.matching.music_similarity import RESULT_VERSION, provisional_music_similarity
from app.repository.audio_lifecycle_repository import AudioLifecycleRepository
from app.repository.embedding_repository import AudioEmbeddingRepository, prepare_embedding
from tests.embedding.test_audio_identity_migrations import migration_database  # noqa: F401
from tests.embedding.test_candidate_ranking import store, vector
from tests.embedding.test_embedding_database import result as audio_result
from tests.embedding.test_text_embedding_storage import make_result as text_result
from tests.helpers.mp3_frames import mp3_stream

pytestmark = pytest.mark.skipif(os.environ.get('RUN_IDENTITY_MIGRATION_TESTS') != '1',
                                reason='Explicit isolated migration database opt-in required')

SEARCH = '/internal/v1/recommendations/search'
AUDIO = '/internal/v1/audio-embeddings/{}'
TOKEN = 'test-only.' + 'h' * 86  # 테스트 전용 96자 b64token. 실제 비밀이 아니다.
AUTH = {'Authorization': f'Bearer {TOKEN}'}
UUID_PATTERN = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
OPENAPI = yaml.safe_load((Path(__file__).resolve().parents[2] / 'docs/api/openapi.yaml').read_text('utf-8'))


def music_id(index):
    return f'01890a5d-ac96-774b-8cce-{index:012x}'


def mp3(index):
    """허용 형식 사전 검사를 통과하는 서로 다른 synthetic MP3 프레임 열(fake 생성기는 decode하지 않는다)."""
    return mp3_stream(20 + index, vbr=False)


# ---------------------------------------------------------------------------
# OpenAPI 응답 schema 검사

def _json_schema(node):
    """OpenAPI 3.0의 nullable을 JSON Schema로 바꾼다. 나머지 keyword는 그대로 둔다."""
    if isinstance(node, list):
        return [_json_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    node = {key: _json_schema(value) for key, value in node.items()}
    if node.pop('nullable', False):
        if 'type' in node:
            node['type'] = [node['type'], 'null']
        if 'enum' in node and None not in node['enum']:
            node['enum'] = [*node['enum'], None]
    return node


_COMPONENTS = _json_schema(OPENAPI['components'])


def assert_documented(response, path, method):
    """status가 openapi.yaml의 operation에 있고 본문이 그 schema를 만족하는지 검사한다."""
    responses = OPENAPI['paths'][path][method]['responses']
    status = str(response.status_code)
    assert status in responses, f'{method.upper()} {path} {status} is not documented'
    schema = responses[status]['content']['application/json']['schema']
    jsonschema.Draft202012Validator(
        {**_json_schema(schema), 'components': _COMPONENTS},
        format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER,
    ).validate(response.json())


def assert_error(response, path, method, status, code, retryable, *, retry_after=False):
    assert response.status_code == status, response.text
    assert_documented(response, path, method)
    body = response.json()
    assert (body['code'], body['retryable']) == (code, retryable)
    # 010: requestId는 응답 header와 같다.
    assert body['requestId'] == response.headers['x-request-id']
    assert ('retry-after' in response.headers) is retry_after
    for secret in (TOKEN, '/tmp', '/workspace', 'Traceback'):
        assert secret not in response.text
    return body


# ---------------------------------------------------------------------------
# fake 모델: ModelRuntime의 로더·생성기 factory 자리에만 들어간다.

def audio_metadata(source_sha, **changes):
    metadata = copy.deepcopy(audio_result().metadata)
    metadata.update(preprocessing_version=PREPROCESSING_VERSION, source_sha256=source_sha)
    metadata.update(changes)
    return metadata


class FakeModel:
    """테스트가 생성 결과와 실패를 정한다. 추론은 실제 InferenceGuard 안에서 실행된다."""

    def __init__(self):
        self.query = (1, 0)
        self.text_error = None
        self.audio_error = None
        self.audio_values = {}  # source sha → vector 값
        self.audio_changes = {}  # source sha → metadata 변경(profile 비호환 등)
        self.texts = []
        self.audio_calls = 0
        self.load_gate = threading.Event()
        self.load_gate.set()

    def runtime(self, settings):
        return ModelRuntime(settings, model_loader=self._load,
                            text_generator_factory=lambda *, model, inference_guard: FakeText(self, inference_guard),
                            audio_generator_factory=lambda *, model, inference_guard: FakeAudio(self, inference_guard))

    def _load(self):
        assert self.load_gate.wait(60), 'fake model load was not released'
        return SimpleNamespace(model=object())


class FakeText:
    def __init__(self, model, guard):
        self.model, self.guard = model, guard

    def generate(self, text):
        with self.guard:
            self.model.texts.append(text)
            if self.model.text_error is not None:
                raise self.model.text_error
            return text_result(vector(*self.model.query))


class FakeAudio:
    def __init__(self, model, guard):
        self.model, self.guard = model, guard

    @staticmethod
    def _sha(path):
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()

    def generation_profile(self, audio_path):
        sha = self._sha(audio_path)
        result = AudioEmbeddingResult(vector(1), audio_metadata(sha, **self.model.audio_changes.get(sha, {})))
        return prepare_embedding(result)[1]

    def generate(self, audio_path, *, expected_sha256=None):
        with self.guard:
            self.model.audio_calls += 1
            sha = self._sha(audio_path)
            assert sha == expected_sha256
            if self.model.audio_error is not None:
                raise self.model.audio_error
            values = self.model.audio_values.get(sha, (1, 0))
            metadata = audio_metadata(sha, **self.model.audio_changes.get(sha, {}))
            # 실제 생성기처럼 로컬 경로 key를 넣는다. 등록 서비스가 저장 전에 지워야 한다.
            metadata.update(source_path=str(audio_path), checkpoint_path='/models/checkpoint.pt')
            return AudioEmbeddingResult(vector(*values), metadata)


# ---------------------------------------------------------------------------
# 실제 uvicorn 서버

def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@contextmanager
def running_server(monkeypatch, tmp_path, env, runtime_factory=None, wait_ready=True):
    temp_dir = tmp_path / 'uploads'
    temp_dir.mkdir()
    values = {'AI_MODEL_PRELOAD': 'true', 'AI_AUDIO_UPLOAD_TEMP_DIR': str(temp_dir),
              'AI_AUDIO_UPLOAD_LIMIT_ENABLED': 'false', 'AI_SERVICE_AUTH_ENABLED': 'false',
              'AI_REQUEST_BODY_LIMIT_ENABLED': 'false'}
    values.update(env)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    for name in ('AI_SERVICE_TOKEN', 'AI_RETRY_AFTER_SECONDS', 'AI_RECOMMENDATION_MAX_CANDIDATES',
                 'AI_INFERENCE_LOCK_TIMEOUT_SECONDS'):
        if name not in env:
            monkeypatch.delenv(name, raising=False)
    if runtime_factory is not None:
        # lifespan이 만드는 ModelRuntime만 바꾼다. 그 밖의 앱 구성은 그대로다.
        monkeypatch.setattr(main_module, 'ModelRuntime', runtime_factory)
    port = free_port()
    instance = uvicorn.Server(uvicorn.Config(main_module.app, host='127.0.0.1', port=port, log_level='warning'))
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 30
    while not instance.started:
        assert time.monotonic() < deadline and thread.is_alive(), 'uvicorn did not start'
        time.sleep(0.05)
    try:
        if wait_ready:
            wait_model_ready(timeout=600)
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=600) as http:
            yield http, temp_dir
    finally:
        instance.should_exit = True
        thread.join(timeout=60)
        if hasattr(main_module.app.state, 'audio_registration_service'):
            del main_module.app.state.audio_registration_service


def wait_model_ready(timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        runtime = getattr(main_module.app.state, 'model_runtime', None)
        if runtime is not None and runtime.state is ModelState.READY:
            return
        assert runtime is None or runtime.state in (ModelState.NOT_STARTED, ModelState.LOADING), runtime.state
        time.sleep(0.05)
    pytest.fail('model runtime did not become READY')


@pytest.fixture
def model():
    return FakeModel()


@pytest.fixture
def server(migration_database, monkeypatch, tmp_path, model):  # noqa: F811
    """인증·본문 한도를 끈 기본 설정(현재 기본값)."""
    apply_migrations()
    with running_server(monkeypatch, tmp_path, {}, model.runtime) as (http, temp_dir):
        yield SimpleNamespace(http=http, temp_dir=temp_dir, model=model)


@pytest.fixture
def secured(migration_database, monkeypatch, tmp_path, model):  # noqa: F811
    """인증(023 Proposed)과 추천 본문 한도(017 후속 미Accepted)를 켠 설정."""
    apply_migrations()
    env = {'AI_SERVICE_AUTH_ENABLED': 'true', 'AI_SERVICE_TOKEN': TOKEN, 'AI_REQUEST_BODY_LIMIT_ENABLED': 'true'}
    with running_server(monkeypatch, tmp_path, env, model.runtime) as (http, temp_dir):
        yield SimpleNamespace(http=http, temp_dir=temp_dir, model=model)


@pytest.fixture
def rank_calls(monkeypatch):
    """후보 검증 실패 시 순위 계산이 호출되지 않는지 세기 위해 실제 Repository 메서드를 감싼다."""
    calls = []
    original = AudioEmbeddingRepository.rank_candidates

    def counted(self, *args, **kwargs):
        calls.append(len(args[1]))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(AudioEmbeddingRepository, 'rank_candidates', counted)
    return calls


def put(http, music, content, *, revision=1, sha=None, headers=None):
    return http.put(AUDIO.format(music), headers=headers or {},
                    data={'audioRevision': str(revision), 'sourceSha256': sha or hashlib.sha256(content).hexdigest()},
                    files={'file': ('audio.mp3', content, 'audio/mpeg')})


def get(http, music, profile, *, revision=1, headers=None):
    return http.get(AUDIO.format(music), headers=headers or {},
                    params={'audioRevision': revision, 'generationProfileSha256': profile})


def search(http, *pairs, text='calm piano', headers=None):
    return http.post(SEARCH, headers=headers or {}, json={
        'canonicalText': text,
        'candidates': [{'musicId': music, 'audioRevision': revision} for music, revision in pairs]})


def register(server, index, values, *, revision=1):
    content = mp3(index)
    server.model.audio_values[hashlib.sha256(content).hexdigest()] = values
    response = put(server.http, music_id(index), content, revision=revision)
    assert response.status_code == 201, response.text
    assert_documented(response, '/internal/v1/audio-embeddings/{musicId}', 'put')
    return response.json()


def seed(values_by_index, *, revision=1):
    """대량 후보는 HTTP 대신 같은 production Repository(save)로 저장한다. profile은 HTTP 등록과 같다."""
    with connect_database() as connection:
        for index, values in values_by_index.items():
            store(connection, music_id(index), values, revision=revision)


def cosine(query, values):
    return torch.nn.functional.cosine_similarity(vector(*query), vector(*values)).item()


def assert_ranked(response, expected_pairs_in_order, query, values_by_pair):
    assert response.status_code == 200, response.text
    assert_documented(response, SEARCH, 'post')
    body = response.json()
    assert body['resultVersion'] == RESULT_VERSION
    results = body['results']
    assert [(r['musicId'], r['audioRevision']) for r in results] == expected_pairs_in_order
    assert [r['rank'] for r in results] == list(range(1, len(results) + 1))
    assert all(r['details'] is None for r in results)
    assert [r['musicSimilarity'] for r in results] == pytest.approx(
        [provisional_music_similarity(cosine(query, values_by_pair[pair])) for pair in expected_pairs_in_order],
        abs=1e-4)
    return results


# ---------------------------------------------------------------------------
# 등록 → 상태 조회 → 추천 (동기 응답, schema, revision·profile 정합성)

def test_register_status_search_flow_is_synchronous_and_schema_valid(server):
    http, model = server.http, server.model
    model.query = (1, 0)
    bodies = {index: register(server, index, values)
              for index, values in {1: (0, 1), 2: (1, 0), 3: (1, 1)}.items()}

    # 동기 응답: PUT 응답이 돌아온 시점에 생성이 끝났고 ready다(202·폴링 없음).
    assert model.audio_calls == 3
    assert {body['state'] for body in bodies.values()} == {'ready'}
    profiles = {body['generationProfileSha256'] for body in bodies.values()}
    assert len(profiles) == 1
    profile, = profiles
    for index, body in bodies.items():
        assert (body['musicId'], body['audioRevision']) == (music_id(index), 1)
        assert body['sourceSha256'] == hashlib.sha256(mp3(index)).hexdigest()
        # 같은 내용 재전송은 200 + 같은 본문, 생성기를 다시 부르지 않는다.
        again = put(http, music_id(index), mp3(index))
        assert again.status_code == 200 and again.json() == body
        status = get(http, music_id(index), profile)
        assert status.status_code == 200, status.text
        assert_documented(status, '/internal/v1/audio-embeddings/{musicId}', 'get')
        status = status.json()
        assert (status['state'], status['failure'], status['retryable']) == ('ready', None, None)
        assert (status['generationProfileSha256'], status['sourceSha256']) == (profile, body['sourceSha256'])
        assert status['startedAt'].endswith('Z') and status['finishedAt'].endswith('Z')
    assert model.audio_calls == 3
    # 등록 임시 파일은 응답 시점에 남아 있지 않다.
    assert list(server.temp_dir.iterdir()) == []

    # 저장 metadata에 로컬 경로가 남지 않는다.
    with connect_database() as connection:
        rows = connection.execute('SELECT metadata::text FROM ai_embeddings.audio_embeddings').fetchall()
    assert rows and all('source_path' not in text and 'checkpoint_path' not in text for text, in rows)

    response = search(http, (music_id(3), 1), (music_id(1), 1), (music_id(2), 1), text='calm piano')
    assert_ranked(response, [(music_id(2), 1), (music_id(3), 1), (music_id(1), 1)], (1, 0),
                  {(music_id(1), 1): (0, 1), (music_id(2), 1): (1, 0), (music_id(3), 1): (1, 1)})
    # canonicalText를 번역·수정 없이 그대로 Text 생성기에 넘긴다.
    assert model.texts == ['calm piano']


def test_revision_is_not_substituted_and_profile_must_match(server, rank_calls):
    http, model = server.http, server.model
    first = register(server, 1, (1, 0), revision=2)
    profile = first['generationProfileSha256']

    # A/revision 2만 있을 때 revision 3·1 요청은 revision 2로 대체하지 않는다.
    for revision in (3, 1):
        body = assert_error(search(http, (music_id(1), revision)), SEARCH, 'post', 422, 'CANDIDATE_UNUSABLE', False)
        assert body['invalidCandidates'] == [{'musicId': music_id(1), 'audioRevision': revision, 'reason': 'NOT_FOUND'}]
        assert body['invalidCandidateCount'] == 1
        assert_error(get(http, music_id(1), profile, revision=revision),
                     '/internal/v1/audio-embeddings/{musicId}', 'get', 404, 'AUDIO_NOT_FOUND', False)
    # 상태 조회도 다른 profile로 대체하지 않는다.
    assert_error(get(http, music_id(1), 'f' * 64, revision=2),
                 '/internal/v1/audio-embeddings/{musicId}', 'get', 404, 'AUDIO_NOT_FOUND', False)
    assert rank_calls == []

    # 다른 generation profile(Audio 전처리 버전이 다름)로 저장된 revision은 ready여도 검색 후보가 될 수 없다.
    other = mp3(2)
    model.audio_changes[hashlib.sha256(other).hexdigest()] = {'preprocessing_version': 'other-preprocessing'}
    incompatible = put(http, music_id(2), other)
    assert incompatible.status_code == 201, incompatible.text
    other_profile = incompatible.json()['generationProfileSha256']
    assert other_profile != profile
    assert get(http, music_id(2), other_profile).json()['state'] == 'ready'
    assert_error(get(http, music_id(2), profile), '/internal/v1/audio-embeddings/{musicId}', 'get',
                 404, 'AUDIO_NOT_FOUND', False)
    body = assert_error(search(http, (music_id(1), 2), (music_id(2), 1)), SEARCH, 'post',
                        422, 'CANDIDATE_UNUSABLE', False)
    assert body['invalidCandidates'] == [{'musicId': music_id(2), 'audioRevision': 1,
                                          'reason': 'PROFILE_INCOMPATIBLE'}]
    assert rank_calls == []

    # 정상 후보만이면 등록 응답의 profile과 같은 identity로 순위가 나온다.
    assert_ranked(search(http, (music_id(1), 2)), [(music_id(1), 2)], model.query, {(music_id(1), 2): (1, 0)})


def test_failed_registration_and_deleted_revision_fail_search_as_a_whole(server, rank_calls):
    http, model = server.http, server.model
    profile = register(server, 1, (1, 0))['generationProfileSha256']

    # 입력 문제로 입증된 생성 실패: 422 + 상태 failed(input) + 검색 시 Embedding 없음.
    model.audio_error = AudioEmbeddingError('audio_duration_above_maximum', '/secret/upload.mp3')
    response = put(http, music_id(2), mp3(2))
    body = assert_error(response, '/internal/v1/audio-embeddings/{musicId}', 'put', 422,
                        'INVALID_AUDIO_INPUT', False)
    assert body['reason'] == 'audio_duration_above_maximum'
    status = get(http, music_id(2), profile)
    assert_documented(status, '/internal/v1/audio-embeddings/{musicId}', 'get')
    assert (status.json()['state'], status.json()['failure'], status.json()['retryable']) == (
        'failed', {'kind': 'input', 'reason': 'audio_duration_above_maximum'}, False)

    # Embedding 생성 실패(서버 쪽): 500 + 상태 failed(transient, retryable).
    model.audio_error = AudioEmbeddingError('audio_embedding_failed', '/secret/upload.mp3')
    assert_error(put(http, music_id(3), mp3(3)), '/internal/v1/audio-embeddings/{musicId}', 'put',
                 500, 'AUDIO_SERVER_ERROR', True)
    status = get(http, music_id(3), profile).json()
    assert (status['state'], status['failure'], status['retryable']) == (
        'failed', {'kind': 'transient', 'reason': 'audio_embedding_failed'}, True)
    model.audio_error = None

    register(server, 4, (0, 1))
    with connect_database() as connection:
        AudioLifecycleRepository().delete_through(connection, music_id(4), 1)
    assert_error(put(http, music_id(4), mp3(4)), '/internal/v1/audio-embeddings/{musicId}', 'put',
                 409, 'AUDIO_DELETED', False)
    assert get(http, music_id(4), profile).json()['state'] == 'deleted'

    body = assert_error(search(http, (music_id(1), 1), (music_id(2), 1), (music_id(3), 1), (music_id(4), 1),
                               (music_id(5), 1)), SEARCH, 'post', 422, 'CANDIDATE_UNUSABLE', False)
    assert body['invalidCandidates'] == [
        {'musicId': music_id(2), 'audioRevision': 1, 'reason': 'EMBEDDING_MISSING'},
        {'musicId': music_id(3), 'audioRevision': 1, 'reason': 'EMBEDDING_MISSING'},
        {'musicId': music_id(4), 'audioRevision': 1, 'reason': 'DELETED'},
        {'musicId': music_id(5), 'audioRevision': 1, 'reason': 'NOT_FOUND'},
    ]
    assert body['invalidCandidateCount'] == 4
    assert 'results' not in body
    assert rank_calls == []
    assert list(server.temp_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# NSUAI-49 "후보 전체 검증"

def test_100_candidates_with_3_invalid_do_not_return_97(server, rank_calls):
    seed({index: (1, index / 100) for index in range(97)})
    invalid = {10: 97, 50: 98, 99: 99}  # 요청 위치 → 저장되지 않은 musicId index
    pairs = []
    stored = iter(range(97))
    for position in range(100):
        pairs.append((music_id(invalid[position]) if position in invalid else music_id(next(stored)), 1))
    body = assert_error(search(server.http, *pairs), SEARCH, 'post', 422, 'CANDIDATE_UNUSABLE', False)
    assert body['invalidCandidateCount'] == 3
    assert body['invalidCandidates'] == [{'musicId': music_id(i), 'audioRevision': 1, 'reason': 'NOT_FOUND'}
                                         for i in (97, 98, 99)]
    assert rank_calls == []


def test_500_candidates_with_some_invalid_fail_even_if_top100_possible(server, rank_calls):
    seed({index: (1, index / 500) for index in range(500)})
    with connect_database() as connection:
        AudioLifecycleRepository().delete_through(connection, music_id(450), 1)
    # 나머지 497개로 Top100을 만들 수 있어도 전체 요청이 실패한다.
    pairs = [(music_id(index), 1) for index in range(500)]
    pairs[200] = (music_id(200), 2)  # 없는 revision
    pairs[300] = (music_id(900), 1)  # 없는 음악
    body = assert_error(search(server.http, *pairs), SEARCH, 'post', 422, 'CANDIDATE_UNUSABLE', False)
    assert body['invalidCandidateCount'] == 3
    assert body['invalidCandidates'] == [
        {'musicId': music_id(200), 'audioRevision': 2, 'reason': 'NOT_FOUND'},
        {'musicId': music_id(900), 'audioRevision': 1, 'reason': 'NOT_FOUND'},
        {'musicId': music_id(450), 'audioRevision': 1, 'reason': 'DELETED'},
    ]
    assert rank_calls == []


def test_more_than_100_invalid_candidates_are_capped_with_total_count(server):
    seed({0: (1, 0)})
    pairs = [(music_id(0), 1)] + [(music_id(1000 + index), 1) for index in range(150)]
    body = assert_error(search(server.http, *pairs), SEARCH, 'post', 422, 'CANDIDATE_UNUSABLE', False)
    assert body['invalidCandidateCount'] == 150
    assert [item['musicId'] for item in body['invalidCandidates']] == [music_id(1000 + i) for i in range(100)]


@pytest.mark.parametrize('count', [1, 3, 100, 101, 500])
def test_result_count_is_min_of_candidates_and_100_with_order_and_identity(server, rank_calls, count):
    values = {index: (1, ((index * 37) % count) / count) for index in range(count)}
    seed(values)
    # 요청 밖 identity: 더 높은 cosine의 다른 음악, 같은 음악의 다른 revision.
    seed({5000: (1, 0)})
    seed({index: (1, 0) for index in range(min(count, 5))}, revision=2)
    pairs = [(music_id(index), 1) for index in reversed(range(count))]
    query = (1, 0)
    response = search(server.http, *pairs)
    by_pair = {(music_id(index), 1): v for index, v in values.items()}
    expected = sorted(by_pair, key=lambda pair: (-cosine(query, by_pair[pair]), pair[0]))[:100]
    results = assert_ranked(response, expected, query, by_pair)
    assert len(results) == min(count, 100)
    assert music_id(5000) not in {r['musicId'] for r in results}
    assert {r['audioRevision'] for r in results} == {1}
    assert rank_calls == [count]


@pytest.fixture
def after_check(monkeypatch):
    """실제 후보 검증 직후, 순위 계산 전에 다른 연결에서 변경을 commit한다(요청 처리 thread 안)."""
    changes = []
    original = AudioEmbeddingRepository.check_candidate_compatibility

    def checked(self, *args, **kwargs):
        diagnostics = original(self, *args, **kwargs)
        while changes:
            changes.pop(0)()
        return diagnostics

    monkeypatch.setattr(AudioEmbeddingRepository, 'check_candidate_compatibility', checked)
    return changes


def execute(statement, params=()):
    with connect_database() as connection:
        return connection.execute(statement, params).rowcount


def _logical_delete():
    with connect_database() as connection:
        AudioLifecycleRepository().delete_through(connection, music_id(1), 1)


def _physical_delete():
    assert execute('DELETE FROM ai_embeddings.audio_embeddings WHERE music_id = %s', (music_id(1),)) == 1


def _second_compatible_profile():
    # 같은 revision에 호환되는 다른 profile 행이 생긴다(device만 다름).
    with connect_database() as connection:
        store(connection, music_id(1), (0, 1), device='cuda')


def _vector_update():
    assert execute('UPDATE ai_embeddings.audio_embeddings SET embedding = %s::vector WHERE music_id = %s',
                   (str(vector(0, 1)[0].tolist()), music_id(1))) == 1


def _newer_revision():
    # cosine이 더 높은 새 revision이 생겨도 요청한 revision을 대신하지 않는다.
    seed({2: (1, 0)}, revision=2)


@pytest.mark.parametrize('change,next_status,next_code,next_reason', [
    (_logical_delete, 422, 'CANDIDATE_UNUSABLE', 'DELETED'),
    (_physical_delete, 422, 'CANDIDATE_UNUSABLE', 'EMBEDDING_MISSING'),
    # AMBIGUOUS_PROFILE은 외부 reason이 없어 500 INTERNAL_ERROR다(Main 승인 12-07, Proposed).
    (_second_compatible_profile, 500, 'INTERNAL_ERROR', None),
    (_vector_update, 200, None, None),
    (_newer_revision, 200, None, None),
], ids=['logical_delete', 'physical_delete', 'second_profile', 'vector_update', 'newer_revision'])
def test_change_after_validation_never_substitutes_or_partially_succeeds(
        server, after_check, rank_calls, change, next_status, next_code, next_reason):
    http = server.http
    seed({1: (1, 0), 2: (1, 1)})
    pairs = ((music_id(1), 1), (music_id(2), 1))
    before = search(http, *pairs)
    assert_ranked(before, list(pairs), (1, 0), {pairs[0]: (1, 0), pairs[1]: (1, 1)})

    # 검증과 순위 계산 사이에 identity가 바뀌어도 같은 snapshot의 검증된 identity로 전체 결과를 낸다.
    after_check.append(change)
    during = search(http, *pairs)
    assert after_check == []
    assert during.status_code == 200, during.text
    assert during.json() == before.json()
    assert rank_calls == [2, 2]

    # 바뀐 상태는 다음 요청에만 반영되고, 다른 revision·profile로 대체되거나 일부만 성공하지 않는다.
    after = search(http, *pairs)
    if next_status == 200:
        assert after.status_code == 200, after.text
        results = [(r['musicId'], r['audioRevision']) for r in after.json()['results']]
        assert sorted(results) == sorted(pairs)
        if change is _vector_update:
            assert results == [pairs[1], pairs[0]]
        else:
            assert after.json() == before.json()
            newer = search(http, (music_id(2), 2))
            assert [(r['musicId'], r['audioRevision']) for r in newer.json()['results']] == [(music_id(2), 2)]
    else:
        body = assert_error(after, SEARCH, 'post', next_status, next_code, False)
        assert 'results' not in body
        if next_reason is not None:
            assert body['invalidCandidates'] == [{'musicId': music_id(1), 'audioRevision': 1,
                                                  'reason': next_reason}]
        assert rank_calls == [2, 2]


# ---------------------------------------------------------------------------
# 0건·잘못된 입력·Embedding 실패·DB 실패

def test_empty_and_invalid_inputs_do_not_reach_model_or_database(server, rank_calls):
    http, model = server.http, server.model
    profile = register(server, 1, (1, 0))['generationProfileSha256']
    model.texts.clear()
    calls_before = model.audio_calls

    # 0건: 빈 후보는 200 빈 결과가 아니라 422다(OpenAPI: 성공 응답은 결과 1건 이상).
    assert_error(search(http), SEARCH, 'post', 422, 'EMPTY_CANDIDATES', False)
    cases = [
        (http.post(SEARCH, content=b'{', headers={'Content-Type': 'application/json'}), 400, 'INVALID_REQUEST_BODY'),
        (http.post(SEARCH, json={'canonicalText': 'calm piano'}), 400, 'INVALID_REQUEST_BODY'),
        (search(http, (music_id(1), 1), text='조용한 피아노'), 422, 'INVALID_CANONICAL_TEXT'),
        (search(http, ('not-a-uuid', 1)), 422, 'INVALID_CANDIDATE_FORMAT'),
        (search(http, (music_id(1), 0)), 422, 'INVALID_CANDIDATE_FORMAT'),
        (search(http, (music_id(1), '1')), 422, 'INVALID_CANDIDATE_FORMAT'),
        (search(http, (music_id(1), 1), (music_id(1), 2)), 422, 'DUPLICATE_CANDIDATE'),
    ]
    for response, status, code in cases:
        assert_error(response, SEARCH, 'post', status, code, False)
    assert model.texts == [] and rank_calls == []

    audio_path = '/internal/v1/audio-embeddings/{musicId}'
    assert_error(put(http, 'not-a-uuid', mp3(2)), audio_path, 'put', 422, 'INVALID_MUSIC_ID', False)
    assert_error(put(http, music_id(2), mp3(2), revision=0), audio_path, 'put', 400, 'INVALID_AUDIO_REQUEST', False)
    assert_error(put(http, music_id(2), mp3(2), sha='0' * 64), audio_path, 'put', 422, 'SOURCE_SHA_MISMATCH', False)
    assert_error(http.put(AUDIO.format(music_id(2)), json={'audioRevision': 1}), audio_path, 'put',
                 400, 'INVALID_AUDIO_REQUEST', False)
    body = assert_error(put(http, music_id(2), b'RIFF' + bytes(4000)), audio_path, 'put',
                        422, 'INVALID_AUDIO_INPUT', False)
    assert body['reason'] == 'unsupported_format'
    assert_error(put(http, music_id(1), mp3(3)), audio_path, 'put', 409, 'REVISION_SOURCE_CONFLICT', False)
    # 상태 조회 0건과 형식 오류
    assert_error(get(http, music_id(9), profile), audio_path, 'get', 404, 'AUDIO_NOT_FOUND', False)
    assert_error(http.get(AUDIO.format(music_id(1)), params={'audioRevision': 1}), audio_path, 'get',
                 400, 'INVALID_AUDIO_REQUEST', False)
    assert model.audio_calls == calls_before
    assert list(server.temp_dir.iterdir()) == []


def test_text_embedding_failure_is_500_without_ranking(server, rank_calls):
    register(server, 1, (1, 0))
    server.model.text_error = TextEmbeddingError('/secret/model raised')
    assert_error(search(server.http, (music_id(1), 1)), SEARCH, 'post', 500, 'INFERENCE_FAILED', False)
    assert rank_calls == []
    server.model.text_error = None
    assert search(server.http, (music_id(1), 1)).status_code == 200


def test_database_failure_is_503_for_all_business_routes_and_health_ready(server, monkeypatch):
    http = server.http
    profile = register(server, 1, (1, 0))['generationProfileSha256']
    monkeypatch.setenv('DB_HOST', '127.0.0.1')
    monkeypatch.setenv('DB_PORT', '1')
    audio_path = '/internal/v1/audio-embeddings/{musicId}'
    assert_error(search(http, (music_id(1), 1)), SEARCH, 'post', 503, 'DATABASE_UNAVAILABLE', True, retry_after=True)
    assert_error(get(http, music_id(1), profile), audio_path, 'get', 503, 'DATABASE_UNAVAILABLE', True,
                 retry_after=True)
    assert_error(put(http, music_id(2), mp3(2)), audio_path, 'put', 503, 'DATABASE_UNAVAILABLE', True,
                 retry_after=True)
    assert list(server.temp_dir.iterdir()) == []
    ready = http.get('/health/ready')
    assert ready.status_code == 503
    assert_documented(ready, '/health/ready', 'get')
    assert ready.json()['status'] == 'not_ready'
    live = http.get('/health/live')
    assert (live.status_code, live.json()) == (200, {'status': 'ok'})


# ---------------------------------------------------------------------------
# 공통 경계: 인증·본문 한도·요청 ID·Health

def test_auth_401_on_business_routes_and_health_is_excluded(secured):
    http, model = secured.http, secured.model
    content = mp3(1)
    audio_path = '/internal/v1/audio-embeddings/{musicId}'
    for headers in ({}, {'Authorization': 'Bearer wrong'}, {'Authorization': f'Basic {TOKEN}'}):
        assert_error(search(http, (music_id(1), 1), headers=headers), SEARCH, 'post', 401, 'UNAUTHORIZED', False)
        assert_error(put(http, music_id(1), content, headers=headers), audio_path, 'put', 401, 'UNAUTHORIZED', False)
        response = get(http, music_id(1), 'a' * 64, headers=headers)
        assert_error(response, audio_path, 'get', 401, 'UNAUTHORIZED', False)
        assert response.headers['www-authenticate'] == 'Bearer'
    assert model.audio_calls == 0 and model.texts == []
    assert list(secured.temp_dir.iterdir()) == []

    # Health는 토큰 없이 응답한다(인증 대상 제외).
    for path in ('/health/live', '/health/ready'):
        response = http.get(path)
        assert response.status_code == 200, response.text
        assert_documented(response, path, 'get')
        assert UUID_PATTERN.fullmatch(response.headers['x-request-id'])
    assert http.get('/health/ready').json()['database'] == 'ok'

    # 올바른 토큰이면 같은 흐름이 통과한다.
    secured.model.audio_values[hashlib.sha256(content).hexdigest()] = (1, 0)
    registered = put(http, music_id(1), content, headers=AUTH)
    assert registered.status_code == 201, registered.text
    profile = registered.json()['generationProfileSha256']
    assert get(http, music_id(1), profile, headers=AUTH).json()['state'] == 'ready'
    assert search(http, (music_id(1), 1), headers=AUTH).status_code == 200


def test_body_limit_413_applies_to_search_only(secured):
    http = secured.http
    over = {'canonicalText': 'calm piano', 'candidates': [], 'pad': 'x' * (1024 * 1024)}
    assert_error(http.post(SEARCH, json=over, headers=AUTH), SEARCH, 'post', 413, 'REQUEST_TOO_LARGE', False)

    def chunks():
        yield b'{"canonicalText": "calm piano", "candidates": ['
        for _ in range(64):
            yield b' ' * (17 * 1024)
        yield b']}'

    assert_error(http.post(SEARCH, content=chunks(), headers={**AUTH, 'Content-Type': 'application/json'}),
                 SEARCH, 'post', 413, 'REQUEST_TOO_LARGE', False)
    # 인증이 본문 한도보다 먼저다.
    assert_error(http.post(SEARCH, json=over), SEARCH, 'post', 401, 'UNAUTHORIZED', False)
    # 1MiB를 넘는 Audio 업로드는 추천 본문 한도의 대상이 아니다(업로드 상한은 기본 꺼짐).
    big = mp3_stream(3000, vbr=False)
    assert len(big) > 1024 * 1024
    secured.model.audio_values[hashlib.sha256(big).hexdigest()] = (1, 0)
    response = put(http, music_id(1), big, headers=AUTH)
    assert response.status_code == 201, response.text


def test_request_id_is_kept_when_valid_and_generated_when_invalid(secured):
    http = secured.http
    given = str(uuid.uuid4()).upper()
    calls = [
        lambda h: http.get('/health/live', headers=h),
        lambda h: search(http, headers={**AUTH, **h}),  # 422
        lambda h: search(http, headers=h),  # 401
        lambda h: get(http, music_id(9), 'a' * 64, headers={**AUTH, **h}),  # 404
    ]
    for call in calls:
        response = call({'X-Request-Id': given})
        assert response.headers['x-request-id'] == given
        if response.status_code >= 400:
            assert response.json()['requestId'] == given
        for invalid in ('not-a-uuid', given + '0', ''):
            response = call({'X-Request-Id': invalid})
            generated = response.headers['x-request-id']
            assert UUID_PATTERN.fullmatch(generated) and generated != invalid
            if response.status_code >= 400:
                assert response.json()['requestId'] == generated
    # 요청마다 새로 만든다.
    first, second = (http.get('/health/live').headers['x-request-id'] for _ in range(2))
    assert first != second


def test_health_and_503_while_model_is_loading(migration_database, monkeypatch, tmp_path, model):  # noqa: F811
    apply_migrations()
    model.load_gate.clear()
    with running_server(monkeypatch, tmp_path, {}, model.runtime, wait_ready=False) as (http, temp_dir):
        try:
            live = http.get('/health/live')
            assert (live.status_code, live.json()) == (200, {'status': 'ok'})
            # 현재 /health/ready는 DB만 본다. 모델 readiness 반영(021)은 Proposed라 여기서 기대하지 않는다.
            ready = http.get('/health/ready')
            assert ready.status_code == 200 and ready.json()['database'] == 'ok'
            assert main_module.app.state.model_runtime.state is ModelState.LOADING
            assert_error(search(http, (music_id(1), 1)), SEARCH, 'post', 503, 'MODEL_NOT_READY', True,
                         retry_after=True)
            assert_error(put(http, music_id(1), mp3(1)), '/internal/v1/audio-embeddings/{musicId}', 'put',
                         503, 'MODEL_NOT_READY', True, retry_after=True)
            assert list(temp_dir.iterdir()) == []
        finally:
            model.load_gate.set()
        wait_model_ready(timeout=30)
        assert put(http, music_id(1), mp3(1)).status_code == 201


# ---------------------------------------------------------------------------
# 실제 MSCLAP 대표 경로: 실제 MP3 1곡 등록 → ready → 실제 Text 검색 결과에 그 곡이 있음

REAL_MSCLAP = pytest.mark.skipif(
    os.environ.get('RUN_REAL_MSCLAP_SEARCH_TESTS') != '1'
    or os.environ.get('HF_HUB_OFFLINE') != '1'
    or os.environ.get('TRANSFORMERS_OFFLINE') != '1'
    or not os.environ.get('HF_HUB_CACHE')
    or not os.environ.get('MSCLAP_HTTP_MP3'),
    reason='Explicit real MSCLAP, offline model cache and MP3 opt-in required')


@REAL_MSCLAP
def test_real_msclap_register_status_and_search_over_http(migration_database, monkeypatch, tmp_path):  # noqa: F811
    apply_migrations()
    content = Path(os.environ['MSCLAP_HTTP_MP3']).read_bytes()
    sha = hashlib.sha256(content).hexdigest()
    target = music_id(1)
    env = {'AI_SERVICE_AUTH_ENABLED': 'true', 'AI_SERVICE_TOKEN': TOKEN}
    started = time.monotonic()
    with running_server(monkeypatch, tmp_path, env) as (http, temp_dir):
        loaded = time.monotonic() - started
        registered = put(http, target, content, headers=AUTH)
        assert registered.status_code == 201, registered.text
        assert_documented(registered, '/internal/v1/audio-embeddings/{musicId}', 'put')
        body = registered.json()
        assert (body['musicId'], body['audioRevision'], body['sourceSha256'], body['state']) == (
            target, 1, sha, 'ready')
        status = get(http, target, body['generationProfileSha256'], headers=AUTH)
        assert status.status_code == 200, status.text
        assert_documented(status, '/internal/v1/audio-embeddings/{musicId}', 'get')
        assert status.json()['state'] == 'ready'
        response = search(http, (target, 1), text='calm piano', headers=AUTH)
        assert response.status_code == 200, response.text
        assert_documented(response, SEARCH, 'post')
        results = response.json()['results']
        assert [(r['rank'], r['musicId'], r['audioRevision']) for r in results] == [(1, target, 1)]
        assert response.json()['resultVersion'] == RESULT_VERSION
        assert list(temp_dir.iterdir()) == []
    print(f'REAL_MSCLAP_HTTP model_ready_s={loaded:.1f} source_sha256={sha} '
          f'audio_profile_sha256={body["generationProfileSha256"]} '
          f'music_similarity={results[0]["musicSimilarity"]!r}')
