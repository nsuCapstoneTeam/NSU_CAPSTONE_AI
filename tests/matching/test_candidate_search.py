"""fake generator/repository/connection으로 CandidateSearch의 경계를 검증한다. 모델과 DB는 쓰지 않는다."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
import torch

from app.embedding.text_embedding import TEXT_EMBEDDING_DIMENSION, TextEmbeddingError
from app.matching import candidate_search
from app.matching.candidate_search import CandidateSearch, CandidateValidationFailed
from app.repository.embedding_repository import (
    CandidateCompatibilityResult,
    CandidateCompatibilityStatus as Status,
    CandidateRankingResult,
    CompatibleCandidate,
    EmbeddingConflict,
)
from tests.embedding.test_text_embedding_storage import make_result


TEXT = 'calm piano'
PAIRS = [('music-a', 1), ('music-b', 2), ('music-c', 3)]


def identity(index, pair):
    # 문자 a~f가 있어야 대소문자가 다른 UUID 표기를 비교할 수 있다.
    return CompatibleCandidate(*pair, f'abcdefab-0000-7000-8000-{index:012x}', 'a' * 64)


def diagnose(pairs):
    return [CandidateCompatibilityResult(index, *pair, Status.COMPATIBLE, identity(index, pair))
            for index, pair in enumerate(pairs)]


def rank(selected):
    return [CandidateRankingResult(index, c.music_id, c.audio_revision, c.embedding_id,
                                   c.generation_profile_sha256, 0.5)
            for index, c in enumerate(selected[:100], start=1)]


class Fakes:
    """generator, repository, connection 호출을 한 목록에 순서대로 기록한다."""

    def __init__(self):
        self.events = []
        self.query = make_result()
        self.diagnose = diagnose
        self.rank = rank
        self.on_generate = lambda: None
        self.errors = {}

    def record(self, name, *details):
        self.events.append((name, *details))
        if name in self.errors:
            raise self.errors[name]

    @property
    def names(self):
        return [event[0] for event in self.events]

    def generate(self, text):
        self.record('generate', text)
        self.on_generate()
        return self.query

    def connect(self):
        self.record('connect')
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        self.record('exit', exc_type)
        return False

    def execute(self, statement):
        self.record('execute', statement)

    def check_candidate_compatibility(self, connection, pairs, query):
        self.record('check', connection, pairs, query)
        return self.diagnose(pairs)

    def rank_candidates(self, connection, selected, query):
        self.record('rank', connection, selected, query)
        self.ranked = self.rank(selected)
        return self.ranked


@pytest.fixture
def fakes(monkeypatch):
    value = Fakes()
    monkeypatch.setattr(candidate_search, 'connect_database', value.connect)
    return value


def search(fakes, text=TEXT, candidates=PAIRS):
    return CandidateSearch(fakes, fakes).search(text, candidates)


def test_default_dependencies_are_the_existing_generator_and_repository(monkeypatch):
    generator, repository = object(), object()
    monkeypatch.setattr(candidate_search, 'TextEmbeddingGenerator', lambda: generator)
    monkeypatch.setattr(candidate_search, 'AudioEmbeddingRepository', lambda: repository)
    service = CandidateSearch()
    assert service.generator is generator and service.repository is repository


def test_generates_before_one_repeatable_read_transaction(fakes):
    results = search(fakes)
    assert results is fakes.ranked
    assert fakes.names == ['generate', 'connect', 'execute', 'check', 'rank', 'exit']
    assert fakes.events[0] == ('generate', TEXT)
    assert fakes.events[2] == (
        'execute', 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
    _, connection, pairs, query = fakes.events[3]
    assert connection is fakes and pairs == tuple(PAIRS) and query is fakes.query
    _, connection, selected, query = fakes.events[4]
    assert connection is fakes and query is fakes.query
    assert selected == [identity(index, pair) for index, pair in enumerate(PAIRS)]
    assert fakes.events[5] == ('exit', None)


@pytest.mark.parametrize('text', [
    'abcdefghijklmnopqrstuvwxyz', 'ABCDEFGHIJKLMNOPQRSTUVWXYZ',
    'Hip-Hop, R&B and Lo-fi', '  surrounding  spaces  ', 'a', '&-,',
])
def test_allowed_text_is_passed_unchanged(fakes, text):
    search(fakes, text)
    assert fakes.events[0] == ('generate', text)


@pytest.mark.parametrize('text', [
    None, 1, b'calm', ['calm'], '', ' ', '   ', '\t', '\n', 'calm\tpiano', 'calm\npiano',
    'calm piano\n', '\ncalm piano', 'calm piano\r\n', 'calm\x00', '\x7fcalm', 'calm 90', 'calm.',
    "don't", 'a/b', 'a_b', '잔잔한 piano', 'café',
    'c\u0430lm',  # 키릴 문자 a
    '\uff43alm',  # 전각 c
    'calm\u00a0piano',  # NBSP
    'lo\u2010fi',  # 유니코드 하이픈
    'lo\u2013fi',  # en dash
    'a\uff0cb',  # 전각 쉼표
    'calm\u200b',  # 폭 없는 공백
])
def test_invalid_text_is_rejected_before_generation(fakes, text):
    with pytest.raises(ValueError, match='^invalid_canonical_text$'):
        search(fakes, text)
    assert fakes.events == []


@pytest.mark.parametrize('candidates', [
    None, 'music', {'music': 1}, {('music', 1)}, iter([('music', 1)]),
    [None], ['ab'], [('music',)], [('music', 1, 'extra')], [{'music': 1, 'other': 2}],
    [(None, 1)], [('', 1)], [(' music', 1)], [('a' * 201, 1)],
    [('music', None)], [('music', True)], [('music', 0)], [('music', 1.0)], [('music', '1')],
    [('music', 9223372036854775808)], [('music', 1), ('other', -1)],
])
def test_invalid_candidate_shape_is_rejected_before_generation(fakes, candidates):
    with pytest.raises((TypeError, ValueError)):
        search(fakes, candidates=candidates)
    assert fakes.events == []


def test_input_mutation_during_generation_does_not_change_the_request(fakes):
    candidates = [['music-a', 1], ['music-b', 2]]

    def mutate():
        candidates[0][:] = ['changed', 9]
        candidates.append(['added', 1])

    fakes.on_generate = mutate
    results = search(fakes, candidates=candidates)
    assert candidates == [['changed', 9], ['music-b', 2], ['added', 1]]
    assert fakes.events[3][2] == (('music-a', 1), ('music-b', 2))
    assert [(row.music_id, row.audio_revision) for row in results] == [('music-a', 1), ('music-b', 2)]


def test_generation_failure_does_not_open_database(fakes):
    fakes.errors['generate'] = TextEmbeddingError('query_text exceeds the MSCLAP token limit')
    with pytest.raises(TextEmbeddingError) as caught:
        search(fakes)
    assert caught.value is fakes.errors['generate']
    assert fakes.names == ['generate']


@pytest.mark.parametrize('query', [
    None,
    make_result(dimension=512),
    make_result(generation_version=''),
    make_result(torch.zeros((1, TEXT_EMBEDDING_DIMENSION))),
    make_result(torch.full((1, TEXT_EMBEDDING_DIMENSION), float('nan'))),
])
def test_invalid_text_result_does_not_open_database(fakes, query):
    fakes.query = query
    with pytest.raises(ValueError):
        search(fakes)
    assert fakes.names == ['generate']


@pytest.mark.parametrize('position', [0, 1, 2])
@pytest.mark.parametrize('status', [status for status in Status if status != Status.COMPATIBLE])
def test_any_failed_candidate_keeps_all_diagnostics_and_skips_ranking(fakes, status, position):
    diagnostics = diagnose(PAIRS)
    diagnostics[position] = replace(diagnostics[position], status=status, compatible_candidate=None)
    fakes.diagnose = lambda pairs: diagnostics
    with pytest.raises(CandidateValidationFailed) as caught:
        search(fakes)
    assert caught.value.diagnostics == tuple(diagnostics)
    assert caught.value.args == ('candidate_validation_failed',)
    assert str(caught.value) == 'candidate_validation_failed'
    assert fakes.names == ['generate', 'connect', 'execute', 'check', 'exit']
    assert fakes.events[-1] == ('exit', CandidateValidationFailed)


def change_diagnostic(**changes):
    return lambda rows: [rows[0], replace(rows[1], **changes), rows[2]]


def change_identity(**changes):
    return lambda rows: [rows[0], replace(
        rows[1], compatible_candidate=replace(rows[1].compatible_candidate, **changes)), rows[2]]


@pytest.mark.parametrize('change', [
    lambda rows: None,
    lambda rows: iter(rows),
    lambda rows: [],
    lambda rows: rows[:-1],
    lambda rows: rows + rows[-1:],
    lambda rows: rows[::-1],
    lambda rows: [rows[0], None, rows[2]],
    lambda rows: [rows[0], SimpleNamespace(**vars(rows[1])), rows[2]],
    change_diagnostic(ordinal=True),
    change_diagnostic(ordinal=1.0),
    change_diagnostic(ordinal=0),
    change_diagnostic(music_id='other'),
    change_diagnostic(audio_revision=9),
    change_diagnostic(audio_revision=2.0),
    change_diagnostic(status='COMPATIBLE'),
    change_diagnostic(status=None),
    change_diagnostic(compatible_candidate=None),
    change_diagnostic(compatible_candidate=('music-b', 2)),
    change_diagnostic(status=Status.DELETED),
    change_identity(music_id='other'),
    change_identity(audio_revision=9),
    change_identity(audio_revision=2.0),
    change_identity(embedding_id='invalid'),
    change_identity(embedding_id=None),
    # 서로 다른 pair가 같은 embedding을 가리킬 수 없다. 표기만 다른 UUID도 같은 값이다.
    change_identity(embedding_id=identity(0, PAIRS[0]).embedding_id.upper()),
    change_identity(generation_profile_sha256='A' * 64),
    change_identity(generation_profile_sha256=None),
])
def test_diagnostics_not_matching_the_request_are_an_internal_failure(fakes, change):
    fakes.diagnose = lambda pairs: change(diagnose(pairs))
    with pytest.raises(EmbeddingConflict, match='^candidate_diagnostics_mismatch$'):
        search(fakes)
    assert 'rank' not in fakes.names
    assert fakes.events[-1] == ('exit', EmbeddingConflict)


def test_internal_mismatch_after_a_failed_candidate_is_not_reported_as_candidate_failure(fakes):
    def diagnostics(pairs):
        rows = diagnose(pairs)
        return [replace(rows[0], status=Status.DELETED, compatible_candidate=None),
                rows[1], replace(rows[2], ordinal=9)]

    fakes.diagnose = diagnostics
    with pytest.raises(EmbeddingConflict, match='^candidate_diagnostics_mismatch$'):
        search(fakes)
    assert 'rank' not in fakes.names


def change_row(index=1, **changes):
    def change(rows):
        rows[index] = replace(rows[index], **changes)
        return rows
    return change


@pytest.mark.parametrize('change', [
    lambda rows: None,
    lambda rows: [],
    lambda rows: rows[:-1],
    lambda rows: rows + [replace(rows[-1], rank=4)],
    lambda rows: [rows[0], replace(rows[0], rank=2), rows[2]],
    lambda rows: [rows[0], replace(
        rows[0], rank=2, embedding_id=rows[0].embedding_id.upper()), rows[2]],
    lambda rows: [rows[0], None, rows[2]],
    lambda rows: [rows[0], SimpleNamespace(**vars(rows[1])), rows[2]],
    lambda rows: rows[::-1],
    change_row(music_id='other'),
    change_row(audio_revision=9),
    change_row(audio_revision=2.0),
    change_row(embedding_id='abcdefab-0000-7000-8000-0000000000ff'),
    change_row(embedding_id='invalid'),
    change_row(embedding_id=None),
    change_row(generation_profile_sha256='b' * 64),
    change_row(generation_profile_sha256=None),
    change_row(rank=1),
    change_row(rank=3),
    change_row(rank=2.0),
    change_row(0, rank=True),
    change_row(0, rank=0),
    change_row(raw_cosine=0.6),
    # 동점에서 music_id 순서가 뒤바뀐 경우
    lambda rows: [replace(rows[1], rank=1), replace(rows[0], rank=2), rows[2]],
])
def test_ranking_outside_the_selected_result_is_rejected(fakes, change):
    fakes.rank = lambda selected: change(rank(selected))
    with pytest.raises(EmbeddingConflict, match='^candidate_ranking_mismatch$'):
        search(fakes)
    assert fakes.events[-1] == ('exit', EmbeddingConflict)


@pytest.mark.parametrize('position', [0, 1, 2])
@pytest.mark.parametrize('value', [
    float('nan'), float('inf'), float('-inf'), 1.0000001, -1.0000001, 10 ** 400,
    True, False, None, '0.5',
])
def test_invalid_cosine_fails_the_whole_request_without_clamping(fakes, value, position):
    fakes.rank = lambda selected: change_row(position, raw_cosine=value)(rank(selected))
    with pytest.raises(ValueError, match='^invalid_database_cosine$'):
        search(fakes)
    assert fakes.events[-1] == ('exit', ValueError)


@pytest.mark.parametrize('values', [(1, 0, -1), (1.0, 0.0, -1.0), (0.0, -0.0, 0)])
def test_cosine_boundaries_are_allowed_and_preserved(fakes, values):
    fakes.rank = lambda selected: [replace(row, raw_cosine=value)
                                   for row, value in zip(rank(selected), values)]
    results = search(fakes)
    assert results is fakes.ranked
    assert [repr(row.raw_cosine) for row in results] == [repr(value) for value in values]


@pytest.mark.parametrize('pairs', [
    # UTF-16 code unit 순서로는 U+1F3B5가 U+FF5E보다 앞서지만 UTF-8 byte 순서로는 뒤다.
    [('B', 1), ('a', 1), ('음악', 1), ('～', 1), ('\U0001f3b5', 1)],
    [('music', 2), ('music', 10)],
])
def test_tie_order_uses_utf8_bytes_then_numeric_revision(fakes, pairs):
    assert [(row.music_id, row.audio_revision) for row in search(fakes, candidates=pairs)] == pairs
    with pytest.raises(EmbeddingConflict, match='^candidate_ranking_mismatch$'):
        search(fakes, candidates=pairs[::-1])


def test_uuid_spelling_does_not_change_identity(fakes):
    fakes.rank = lambda selected: [replace(row, embedding_id=row.embedding_id.upper())
                                   for row in rank(selected)]
    results = search(fakes)
    assert results is fakes.ranked
    assert results[0].embedding_id == identity(0, PAIRS[0]).embedding_id.upper()


@pytest.mark.parametrize('count', [1, 100, 101])
def test_result_count_is_exactly_the_smaller_of_candidates_and_100(fakes, count):
    pairs = [(f'music-{index:03}', 1) for index in range(count)]
    expected = min(count, 100)
    assert len(search(fakes, candidates=pairs)) == expected
    fakes.rank = lambda selected: rank(selected)[:-1]
    with pytest.raises(EmbeddingConflict, match='^candidate_ranking_mismatch$'):
        search(fakes, candidates=pairs)
    fakes.rank = lambda selected: rank(selected) + [replace(rank(selected)[-1], rank=expected + 1)]
    with pytest.raises(EmbeddingConflict, match='^candidate_ranking_mismatch$'):
        search(fakes, candidates=pairs)


@pytest.mark.parametrize('stage,expected', [
    ('connect', ['generate', 'connect']),
    ('execute', ['generate', 'connect', 'execute', 'exit']),
    ('check', ['generate', 'connect', 'execute', 'check', 'exit']),
    ('rank', ['generate', 'connect', 'execute', 'check', 'rank', 'exit']),
    # 정상 종료 시 __exit__이 commit하므로 commit 오류도 성공으로 바꾸지 않는다.
    ('exit', ['generate', 'connect', 'execute', 'check', 'rank', 'exit']),
])
def test_database_errors_propagate_without_retry(fakes, stage, expected):
    fakes.errors[stage] = RuntimeError('database unavailable')
    with pytest.raises(RuntimeError) as caught:
        search(fakes)
    assert caught.value is fakes.errors[stage]
    assert fakes.names == expected
