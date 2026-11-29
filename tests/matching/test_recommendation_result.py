from dataclasses import FrozenInstanceError, asdict, fields, replace
from unittest.mock import patch

import pytest

from app.matching.recommendation_result import (
    DisplayScore, GenerationProvenance, RecommendationProvenance,
    assemble_recommendation_result,
)
from app.repository.embedding_repository import (
    CandidateCompatibilityResult, CandidateCompatibilityStatus,
    CandidateRankingResult, CompatibleCandidate, prepare_embedding, prepare_text_embedding,
)
from tests.embedding.test_embedding_database import result as audio_result
from tests.embedding.test_text_embedding_storage import make_result


@pytest.fixture
def inputs():
    # 기존 생성 metadata fixture를 재사용한다. 모델 inference 결과가 아니다.
    _, profile, _ = prepare_embedding(audio_result())
    audio = GenerationProvenance.from_profile(profile)
    _, text_profile, _, _ = prepare_text_embedding(make_result())
    provenance = RecommendationProvenance(
        GenerationProvenance.from_profile(text_profile), (audio,),
        ranking_version='test-ranking', transformation_version='test-transform',
        calibration_version='test-calibration', details_version=None, response_contract_version=None)
    candidates = [CompatibleCandidate(
        name, 1, f'00000000-0000-7000-8000-{index:012x}', audio.profile_sha256)
        for index, name in enumerate(('music-A', 'music-a', '음악'), start=1)]
    rows = [CandidateRankingResult(index, c.music_id, c.audio_revision,
                                   c.embedding_id, c.generation_profile_sha256, cosine)
            for index, (c, cosine) in enumerate(zip(candidates, (0.8, 0.5, 0.1)), start=1)]
    return dict(
        request_candidates=[(c.music_id, c.audio_revision) for c in candidates],
        compatibility_results=[CandidateCompatibilityResult(
            index, c.music_id, c.audio_revision, CandidateCompatibilityStatus.COMPATIBLE, c)
            for index, c in enumerate(candidates)],
        ranking_results=rows,
        display_scores=[DisplayScore(c, score) for c, score in zip(candidates, (81.1234567, 60, 20))],
        provenance=provenance)


def assemble(inputs, **changes):
    return assemble_recommendation_result(**dict(inputs, **changes))


def candidate(inputs, index=0):
    return inputs['compatibility_results'][index].compatible_candidate


def test_preserves_exact_raw_ranking_and_unrounded_explicit_scores(inputs):
    # 점수는 identity로 결합하며 점수 입력 순서로 순위를 변경하지 않는다.
    inputs['display_scores'].reverse()
    with patch('app.matching.normalization.normalize_semantic_score', side_effect=AssertionError):
        result = assemble(inputs)
    assert [item.ranking for item in result.items] == inputs['ranking_results']
    assert [item.music_similarity for item in result.items] == [81.1234567, 60, 20]
    assert not hasattr(result, 'result_version')
    assert 'resultVersion' not in asdict(result)
    with pytest.raises(TypeError):
        assemble_recommendation_result(**{k: v for k, v in inputs.items() if k != 'display_scores'})


def test_safe_projection_structurally_excludes_private_information(inputs):
    result = assemble(inputs)
    safe = result.safe_items()
    assert len(safe) == 3
    assert {f.name for f in fields(safe[0])} == {'rank', 'music_id', 'audio_revision', 'music_similarity'}
    assert asdict(safe[0]) == dict(rank=1, music_id='music-A', audio_revision=1,
                                 music_similarity=81.1234567)
    for item in safe:
        assert not any(name in asdict(item) for name in (
            'raw_cosine', 'vector', 'embedding_id', 'profile_json', 'provenance',
            'generation_profile_sha256', 'path', 'authorization', 'error', 'database'))
    with pytest.raises(FrozenInstanceError):
        safe[0].rank = 2
    with pytest.raises(FrozenInstanceError):
        result.items = ()


def test_provenance_is_detached_immutable_and_tracks_actual_profile(inputs):
    profile = {'model': 'MSCLAP', 'model_version': '2023',
               'checkpoint_revision': 'a' * 40, 'checkpoint_sha256': 'b' * 64,
               'preprocessing': {'chunks': [7, 7]}}
    reference = GenerationProvenance.from_profile(profile)
    before = reference.profile_sha256
    profile['preprocessing']['chunks'].append(8)
    assert reference.profile_sha256 == before
    with pytest.raises(FrozenInstanceError):
        reference.profile_json = '{}'
    assert inputs['provenance'].audio_generations[0].profile_sha256 == candidate(inputs).generation_profile_sha256


@pytest.mark.parametrize('field', ['ranking_version', 'transformation_version', 'calibration_version',
                                   'details_version', 'response_contract_version'])
@pytest.mark.parametrize('value', ['', ' ', 1])
def test_supplied_internal_versions_must_be_valid(inputs, field, value):
    with pytest.raises(ValueError):
        replace(inputs['provenance'], **{field: value})


@pytest.mark.parametrize('profile', [{}, [], {'model': 'MSCLAP'}, {
    'model': 'MSCLAP', 'model_version': '2023', 'checkpoint_revision': 'a', 'checkpoint_sha256': 'b'}])
def test_incomplete_generation_metadata_is_rejected(profile):
    with pytest.raises(ValueError):
        GenerationProvenance.from_profile(profile)


@pytest.mark.parametrize('status', [s for s in CandidateCompatibilityStatus
                                    if s != CandidateCompatibilityStatus.COMPATIBLE])
def test_any_candidate_failure_prevents_partial_success(inputs, status):
    diagnostics = inputs['compatibility_results'].copy()
    diagnostics[-1] = replace(diagnostics[-1], status=status, compatible_candidate=None)
    with pytest.raises(ValueError, match='candidate_validation_failed'):
        assemble(inputs, compatibility_results=diagnostics)


@pytest.mark.parametrize('change', ['missing', 'extra', 'order', 'ordinal', 'boolordinal', 'pair', 'identity', 'none'])
def test_full_diagnostics_must_match_exact_request(inputs, change):
    diagnostics = inputs['compatibility_results'].copy()
    if change == 'missing':
        diagnostics.pop()
    elif change == 'extra':
        diagnostics.append(diagnostics[0])
    elif change == 'order':
        diagnostics.reverse()
    elif change in ('ordinal', 'boolordinal'):
        diagnostics[0] = replace(diagnostics[0], ordinal=1 if change == 'ordinal' else False)
    elif change == 'pair':
        diagnostics[0] = replace(diagnostics[0], audio_revision=2)
    elif change == 'identity':
        diagnostics[0] = replace(diagnostics[0], compatible_candidate=replace(candidate(inputs), audio_revision=2))
    else:
        diagnostics[0] = replace(diagnostics[0], compatible_candidate=None)
    with pytest.raises(ValueError):
        assemble(inputs, compatibility_results=diagnostics)


@pytest.mark.parametrize('change', ['duplicate', 'invalidrevision', 'invalidmusic', 'malformed'])
def test_request_identity_validation(inputs, change):
    pairs = inputs['request_candidates'].copy()
    pairs[0] = {'duplicate': pairs[1], 'invalidrevision': ('music-A', True),
                'invalidmusic': (' ', 1), 'malformed': ('music-A',)}[change]
    with pytest.raises(ValueError):
        assemble(inputs, request_candidates=pairs)


@pytest.mark.parametrize('rank', [0, 2, -1, True, 1.0])
def test_rank_is_consecutive_integer_in_array_order(inputs, rank):
    rows = inputs['ranking_results'].copy()
    rows[0] = replace(rows[0], rank=rank)
    with pytest.raises(ValueError, match='invalid_rank'):
        assemble(inputs, ranking_results=rows)


@pytest.mark.parametrize('change', ['revision', 'profile', 'embedding', 'outside', 'duplicate', 'missing', 'extra'])
def test_ranking_requires_exact_unique_validated_identities_and_count(inputs, change):
    rows = inputs['ranking_results'].copy()
    if change == 'missing':
        rows.pop()
    elif change == 'extra':
        rows.append(rows[0])
    elif change == 'duplicate':
        rows[1] = replace(rows[0], rank=2)
    else:
        changes = {'revision': {'audio_revision': 2}, 'profile': {'generation_profile_sha256': 'f' * 64},
                   'embedding': {'embedding_id': '00000000-0000-7000-8000-000000000099'},
                   'outside': {'music_id': 'not-requested'}}
        rows[0] = replace(rows[0], **changes[change])
    with pytest.raises(ValueError):
        assemble(inputs, ranking_results=rows)


@pytest.mark.parametrize('cosine', [float('nan'), float('inf'), -float('inf'), True, '0.8', None, -1.1, 1.1])
def test_invalid_raw_cosine(inputs, cosine):
    rows = inputs['ranking_results'].copy()
    rows[0] = replace(rows[0], raw_cosine=cosine)
    with pytest.raises(ValueError, match='invalid_raw_cosine'):
        assemble(inputs, ranking_results=rows)


def test_wrong_cosine_order_is_rejected_even_with_sorted_scores(inputs):
    rows = inputs['ranking_results'].copy()
    rows[1] = replace(rows[1], raw_cosine=0.9)
    with pytest.raises(ValueError, match='invalid_raw_cosine_order'):
        assemble(inputs, ranking_results=rows)


def test_equal_cosine_preserves_repository_c_collation_and_equal_score(inputs):
    rows = [replace(row, raw_cosine=0.5) for row in inputs['ranking_results']]
    scores = [DisplayScore(candidate(inputs, i), 51.123456) for i in range(3)]
    assert len(assemble(inputs, ranking_results=rows, display_scores=scores).items) == 3
    rows[0], rows[1] = replace(rows[1], rank=1), replace(rows[0], rank=2)
    with pytest.raises(ValueError, match='invalid_raw_cosine_order'):
        assemble(inputs, ranking_results=rows, display_scores=scores)


def test_equal_cosine_orders_revisions_numerically(inputs):
    c = candidate(inputs)
    candidates = [replace(c, audio_revision=i) for i in (2, 10)]
    kwargs = dict(request_candidates=[(c.music_id, c.audio_revision) for c in candidates],
                  compatibility_results=[CandidateCompatibilityResult(i, c.music_id, c.audio_revision,
                      CandidateCompatibilityStatus.COMPATIBLE, c) for i, c in enumerate(candidates)],
                  ranking_results=[CandidateRankingResult(i, c.music_id, c.audio_revision, c.embedding_id,
                      c.generation_profile_sha256, 0.5) for i, c in enumerate(candidates, 1)],
                  display_scores=[DisplayScore(c, 50) for c in candidates])
    assert len(assemble(inputs, **kwargs).items) == 2
    rows = kwargs['ranking_results']
    kwargs['ranking_results'] = [replace(rows[1], rank=1), replace(rows[0], rank=2)]
    with pytest.raises(ValueError, match='invalid_raw_cosine_order'):
        assemble(inputs, **kwargs)


@pytest.mark.parametrize('score', [float('nan'), float('inf'), -float('inf'), True, '80', None, -0.1, 100.1])
def test_display_score_must_be_finite_numeric_zero_to_hundred(inputs, score):
    scores = inputs['display_scores'].copy()
    scores[0] = replace(scores[0], music_similarity=score)
    with pytest.raises(ValueError, match='invalid_music_similarity'):
        assemble(inputs, display_scores=scores)


@pytest.mark.parametrize('change', ['missing', 'extra', 'duplicate', 'wrongrevision', 'wrongprofile', 'wrongembedding'])
def test_score_identity_mapping_is_independent_of_ranking_count(inputs, change):
    scores = inputs['display_scores'].copy()
    if change == 'missing':
        scores.pop()
    elif change == 'extra':
        scores.append(DisplayScore(replace(candidate(inputs), music_id='outside'), 50))
    elif change == 'duplicate':
        scores[1] = scores[0]
    else:
        changes = {'wrongrevision': {'audio_revision': 2}, 'wrongprofile': {'generation_profile_sha256': 'f' * 64},
                   'wrongembedding': {'embedding_id': '00000000-0000-7000-8000-000000000099'}}
        scores[0] = replace(scores[0], candidate=replace(candidate(inputs), **changes[change]))
    with pytest.raises(ValueError):
        assemble(inputs, display_scores=scores)


def test_scores_cannot_reverse_raw_order_but_display_ties_are_allowed(inputs):
    scores = [DisplayScore(candidate(inputs, i), score) for i, score in enumerate((50, 60, 20))]
    with pytest.raises(ValueError, match='nonmonotonic_music_similarity'):
        assemble(inputs, display_scores=scores)
    scores = [replace(score, music_similarity=0) for score in scores]
    assert [item.ranking.raw_cosine for item in assemble(inputs, display_scores=scores).items] == [0.8, 0.5, 0.1]


def test_same_cosine_requires_same_score(inputs):
    rows = [replace(row, raw_cosine=0.5) for row in inputs['ranking_results']]
    with pytest.raises(ValueError, match='same_cosine_requires_same_score'):
        assemble(inputs, ranking_results=rows)


def test_embedding_uuid_case_is_normalized_like_repository(inputs):
    c = candidate(inputs)
    upper = replace(c, embedding_id='ABCDEFAB-CDEF-7000-8000-000000000001')
    diagnostics = inputs['compatibility_results'].copy()
    diagnostics[0] = replace(diagnostics[0], compatible_candidate=upper)
    rows = inputs['ranking_results'].copy()
    rows[0] = replace(rows[0], embedding_id=upper.embedding_id.lower())
    scores = inputs['display_scores'].copy()
    scores[0] = replace(scores[0], candidate=upper)
    assert assemble(inputs, compatibility_results=diagnostics, ranking_results=rows, display_scores=scores)


def test_provenance_must_cover_exact_validated_audio_profiles(inputs):
    with pytest.raises(ValueError, match='audio_generation_provenance_mismatch'):
        assemble(inputs, provenance=replace(inputs['provenance'], audio_generations=()))


def test_empty_internal_result_does_not_define_http_empty_input_policy(inputs):
    result = assemble(inputs, request_candidates=[], compatibility_results=[], ranking_results=[], display_scores=[],
                      provenance=replace(inputs['provenance'], audio_generations=()))
    assert result.items == result.safe_items() == ()


def test_top100_still_requires_all_101_diagnostics_to_be_compatible(inputs):
    candidates = [replace(candidate(inputs), music_id=f'music-{i:03d}') for i in range(101)]
    diagnostics = [CandidateCompatibilityResult(i, c.music_id, c.audio_revision,
        CandidateCompatibilityStatus.COMPATIBLE, c) for i, c in enumerate(candidates)]
    rows = [CandidateRankingResult(i, c.music_id, c.audio_revision, c.embedding_id,
        c.generation_profile_sha256, 0.5) for i, c in enumerate(candidates[:100], 1)]
    kwargs = dict(request_candidates=[(c.music_id, c.audio_revision) for c in candidates],
        compatibility_results=diagnostics, ranking_results=rows,
        display_scores=[DisplayScore(c, 50) for c in candidates[:100]])
    assert len(assemble(inputs, **kwargs).items) == 100
    with pytest.raises(ValueError, match='invalid_result_count'):
        assemble(inputs, **dict(kwargs, ranking_results=rows[:-1]))
    with pytest.raises(ValueError, match='invalid_result_count'):
        assemble(inputs, **dict(kwargs, ranking_results=rows + [replace(rows[-1], rank=101)]))
    diagnostics[-1] = replace(diagnostics[-1], status=CandidateCompatibilityStatus.DELETED, compatible_candidate=None)
    with pytest.raises(ValueError, match='candidate_validation_failed'):
        assemble(inputs, **kwargs)

def test_unimplemented_versions_are_not_invented_and_text_version_comes_from_profile(inputs):
    existing = inputs['provenance']
    provenance = RecommendationProvenance(existing.text_generation, existing.audio_generations)
    assert provenance.text_generation_version == make_result().metadata['generation_version']
    assert provenance.ranking_version is provenance.transformation_version is None
    assert provenance.calibration_version is provenance.details_version is provenance.response_contract_version is None
    assert not hasattr(provenance, 'input_interpretation_version')
    assert assemble(inputs, provenance=provenance)
    with pytest.raises(TypeError):
        RecommendationProvenance(existing.text_generation, existing.audio_generations,
                                 text_generation_version='invented')


@pytest.mark.parametrize('revision', [True, 1.0])
def test_diagnostic_revision_requires_internal_integer_type(inputs, revision):
    diagnostics = inputs['compatibility_results'].copy()
    diagnostics[0] = replace(diagnostics[0], audio_revision=revision)
    with pytest.raises(ValueError):
        assemble(inputs, compatibility_results=diagnostics)
