"""NSUAI-35 추천 응답 계약 중 기존 테스트에 없던 부분: app/main.py의 실제 app과 fake 모델·fake DB.

- 순위 결과 결함(요청 밖 identity, 중복, rank 불연속, 순서 위반, 개수 불일치, 잘못된 cosine)은
  부분 결과나 빈 결과가 아니라 요청 전체의 500으로 나온다(Accepted 010: 실패를 0건으로 숨기지 않음).
  오류 code `INTERNAL_ERROR`는 024 Proposed이며 현재 구현의 회귀로만 확인한다.
- 표시값 성질(범위·유한·단조·같은 cosine 같은 값·후보 집합 독립)은 변환식과 무관하게 응답끼리 비교한다.
  현재 변환은 시연 한정 provisional이며 정식 Calibration(NSUAI-39)은 아직 없다.

대응표와 한계: docs/experiments/recommendation-response-contract/README.md
"""

import math
from dataclasses import replace
from uuid import UUID

import pytest

from app.repository.embedding_repository import CandidateRankingResult
from tests.api.test_recommendations_http import PATH, assert_error, env, music_id  # noqa: F401


def index_of(music):
    return int(music[-12:], 16)


def ranker_by_music(cosine_of):
    """music index로 raw cosine을 정하고 Repository와 같은 결정 순서로 Top100을 만든다."""

    def rank(selected):
        rows = sorted(selected, key=lambda c: (-cosine_of(index_of(c.music_id)), c.music_id.encode(),
                                               c.audio_revision, UUID(c.embedding_id).int))
        return [CandidateRankingResult(rank, c.music_id, c.audio_revision, c.embedding_id,
                                       c.generation_profile_sha256, cosine_of(index_of(c.music_id)))
                for rank, c in enumerate(rows[:100], start=1)]

    return rank


def request(indexes):
    return {"canonicalText": "calm piano",
            "candidates": [{"musicId": music_id(i), "audioRevision": 1} for i in indexes]}


# ---------------------------------------------------------------- 순위 결과 결함 → 요청 전체 실패

# 0과 1은 동점이다. 정상 순서: 0, 1, 2, 3.
COSINES = {0: 0.3, 1: 0.3, 2: 0.2, 3: 0.1}


def _renumber(rows):
    return [replace(row, rank=rank) for rank, row in enumerate(rows, start=1)]


DEFECTS = {
    # 요청하지 않은 음악
    "outside_music": lambda rows: rows[:-1] + [replace(rows[-1], music_id=music_id(999))],
    # 요청한 음악의 다른 revision(대체)
    "other_revision": lambda rows: rows[:-1] + [replace(rows[-1], audio_revision=2)],
    # 검증하지 않은 embedding(다른 profile row 대체)
    "other_embedding": lambda rows: rows[:-1] + [
        replace(rows[-1], embedding_id="abcdefab-0000-7000-8000-0000000003e7")],
    # 같은 (musicId, audioRevision) 반복
    "duplicate_pair": lambda rows: rows[:-1] + [replace(rows[0], rank=len(rows))],
    # 같은 musicId에 다른 revision 반복
    "duplicate_music": lambda rows: rows[:-1] + [replace(rows[0], rank=len(rows), audio_revision=2)],
    "rank_gap": lambda rows: rows[:-1] + [replace(rows[-1], rank=len(rows) + 1)],
    "rank_from_zero": lambda rows: [replace(row, rank=row.rank - 1) for row in rows],
    "missing_row": lambda rows: rows[:-1],
    "extra_row": lambda rows: rows + [replace(rows[0], rank=len(rows) + 1)],
    # raw cosine 오름차순(표시값만으로는 드러나지 않게 rank는 다시 매긴다)
    "raw_order_reversed": lambda rows: _renumber(rows[::-1]),
    # 동점의 결정 순서(UTF-8 byte) 위반
    "tie_order_swapped": lambda rows: _renumber([rows[1], rows[0]] + rows[2:]),
    "nan_cosine": lambda rows: [replace(rows[0], raw_cosine=math.nan)] + rows[1:],
    "cosine_above_one": lambda rows: [replace(rows[0], raw_cosine=1.5)] + rows[1:],
}


@pytest.mark.parametrize("defect", sorted(DEFECTS))
def test_ranking_defect_fails_whole_request_without_partial_or_empty_results(env, defect):  # noqa: F811
    correct = ranker_by_music(COSINES.__getitem__)
    env.fakes.rank = lambda selected: DEFECTS[defect](correct(selected))
    response = env.client.post(PATH, json=request(COSINES))
    # 010 Accepted: 실패를 정상 0건으로 돌려주지 않는다. code는 024 Proposed(현재 구현 회귀).
    body = assert_error(response, 500, "INTERNAL_ERROR")
    assert "results" not in body and "resultVersion" not in body
    assert env.fakes.names[-1] == "exit"


def test_same_ranker_without_defect_succeeds(env):  # noqa: F811
    # 위 결함 테스트의 대조군: 결함만 빼면 같은 요청이 200이다.
    env.fakes.rank = ranker_by_music(COSINES.__getitem__)
    results = env.client.post(PATH, json=request(COSINES)).json()["results"]
    assert [(r["rank"], r["musicId"]) for r in results] == [(i + 1, music_id(i)) for i in range(4)]


# ---------------------------------------------------------------- 표시값 성질(변환식과 무관)

def spread(index):
    # 두 곡씩 동점, -0.33~0.9. 0.4 이상(provisional 포화)과 0 미만(provisional 하한)을 모두 포함한다.
    return 0.9 - (index // 2) / 60


@pytest.mark.parametrize("indexes", [
    range(150),                 # Top100 잘림
    range(10, 150, 3),          # 다른 후보 집합
    [10],                       # 단독
    [149, 10, 0, 1, 148],       # 포화·하한·동점 혼합, 요청 순서 뒤섞음
])
def test_display_properties_hold_for_any_candidate_set(env, indexes):  # noqa: F811
    env.fakes.rank = ranker_by_music(spread)
    response = env.client.post(PATH, json=request(indexes))
    assert response.status_code == 200, response.text
    results = response.json()["results"]
    assert len(results) == min(len(indexes), 100)
    previous = None
    for result in results:
        score = result["musicSimilarity"]
        # 범위·유한값
        assert type(score) in (int, float) and math.isfinite(score) and 0 <= score <= 100
        # 후보 집합 독립: 같은 곡(같은 raw cosine)은 그 곡만 보낸 요청과 같은 값이다.
        alone = env.client.post(PATH, json=request([index_of(result["musicId"])])).json()["results"]
        assert score == alone[0]["musicSimilarity"]
        if previous is not None:
            # 단조: 순위를 따라 증가하지 않는다. 같은 raw cosine이면 같은 값이다.
            assert score <= previous["musicSimilarity"]
            if spread(index_of(result["musicId"])) == spread(index_of(previous["musicId"])):
                assert score == previous["musicSimilarity"]
        previous = result
