# 추천 응답 validation·오류 계약 테스트 대응 (NSUAI-35)

NSUAI-35 완료 조건마다 이미 있는 테스트를 찾아 대응표를 만들고, 없거나 부족한 항목만 테스트를 더했다.

> - **실제 MSCLAP은 실행하지 않았다.** 새 테스트는 fake 모델을 쓴다. DB 테스트 2건만 실제 PostgreSQL/pgvector와 합성 벡터를 쓴다.
>   실제 모델 연결 확인은 [NSUAI-49 검증](../ai-api-boundary-integration/README.md)의 결과를 그대로 쓴다.
> - **오류 code 이름은 024 Proposed다.** 확정 계약으로 검사한 것은 Accepted 010·012·015·017 범위다.
>   code 비교는 "현재 구현 회귀"다.
> - **표시 변환은 시연 한정 provisional이다**(`rec1.msclap2023.rawcos.lin0-0.4.provisional`,
>   `app/matching/music_similarity.py`). 정식 Calibration 변환(NSUAI-39)은 아직 없다.
>   변환식에 묶인 검사와 변환과 무관한 성질(범위·단조·후보 독립)을 아래 표에서 나눴다.

## 요약

| 실행 | 결과 |
| --- | --- |
| CI 기본(`pytest tests`, opt-in 없음) | 1996 passed, 203 skipped, 1 failed(기존 worktree 환경 제한 1건, 아래 "CI 기본") |
| 새·관련 API 테스트(fake 모델·fake DB) | 152 passed |
| opt-in 실제 PostgreSQL(fake 모델) | 31 passed, 1 skipped(실제 MSCLAP 케이스, 별도 opt-in) |
| mutation 확인 | AI 순위 검증(`_validate_ranking`)을 끄면 새 결함 테스트 13건 중 5건이 실패. 나머지 8건은 응답 schema나 변환 입력 검사가 이어서 막는다(아래 "방어 층") |
| `app/` 결함 | 발견하지 않음 |

새·보강 테스트:

- [`tests/api/test_recommendation_response_contract.py`](../../../tests/api/test_recommendation_response_contract.py) (새 파일, CI 기본 실행)
- [`tests/api/test_recommendations_http_postgres.py`](../../../tests/api/test_recommendations_http_postgres.py) 2건 추가 (opt-in)
- [`tests/api/test_recommendations_http.py`](../../../tests/api/test_recommendations_http.py)의 `assert_error` 보강.
  이 helper를 쓰는 오류 테스트 전부에 010 검사가 붙는다.

## 대응표

대응 수준: **HTTP**(실제 `app.main` app에 HTTP 요청), **서비스**(`CandidateSearch`·`RecommendationSearchService`), **단위**(schema·조립기·변환 함수), **없음**.
`(DB)`는 opt-in 실제 PostgreSQL 테스트다. CI 기본 실행에서는 skip된다.
파일 약칭: `http`=`tests/api/test_recommendations_http.py`, `pg`=`tests/api/test_recommendations_http_postgres.py`,
`boundary`=`tests/api/test_http_boundary_integration.py`, `schema`=`tests/api/test_recommendations_search.py`,
`contract`=`tests/api/test_recommendation_response_contract.py`(새), `cs`=`tests/matching/test_candidate_search.py`,
`result`=`tests/matching/test_recommendation_result.py`, `ranking`=`tests/embedding/test_candidate_ranking.py`.

| 항목 | 근거 | 기존 테스트 | 수준 | 이번 추가·보강 |
| --- | --- | --- | --- | --- |
| 순위 연속성(1..N) | 012·017 Accepted | `http::test_top_100_for_more_than_100_candidates`, `boundary::test_result_count_is_min_…`(DB), `schema::test_response_rejects_contract_violations`, `result::test_rank_is_consecutive_integer_in_array_order` | HTTP·단위 | `contract::test_ranking_defect_…[rank_gap, rank_from_zero]`: 순위 결과에 불연속이 생기면 HTTP 500 |
| 결과 중복 방지(musicId) | 017 2026-12-01 확정 2 | `schema::test_response_rejects_contract_violations`(같은 musicId), `cs::test_ranking_outside_the_selected_result_is_rejected` | 서비스·단위 | `contract::test_ranking_defect_…[duplicate_music]` → HTTP |
| 결과 중복 방지((musicId, audioRevision)) | 017 2026-12-01 확정 2 | `result::test_ranking_requires_exact_unique_…[duplicate]`, `cs::test_ranking_outside_…` | 서비스·단위 | `contract::test_ranking_defect_…[duplicate_pair]` → HTTP |
| 요청 후보 범위 밖 결과 금지 | 017 Accepted(전달 후보만 검색, exact pair) | `boundary::test_result_count_is_min_…`(DB, 요청 밖 음악·revision 제외), `boundary::test_change_after_validation_…[newer_revision]`(DB), `cs::test_ranking_outside_…` | HTTP(DB)·서비스 | `contract::test_ranking_defect_…[outside_music, other_revision, other_embedding]`: CI 기본 실행에서 HTTP로 확인 |
| 최대 100곡, 개수 = min(후보, 100) | 012·017 Accepted | `http::test_top_100_…`, `boundary::test_result_count_is_min_…[1,3,100,101,500]`(DB), `pg::test_http_returns_top_100`(DB), `cs::test_result_count_is_exactly_the_smaller_…`, `schema::test_response_requires_details_key_and_caps_results_at_100` | HTTP·서비스·단위 | `contract::test_ranking_defect_…[missing_row, extra_row]`: 개수 불일치는 HTTP 500 |
| raw cosine 순위 보존(표시값으로 재정렬하지 않음) | 012·017 Accepted | `http::test_raw_cosine_orders_results_and_ties_keep_equal_scores`(0.4 이상 포화 구간), `pg::test_http_ranks_by_raw_cosine_with_provisional_score`(DB), `result::test_wrong_cosine_order_is_rejected_even_with_sorted_scores` | HTTP·단위 | `contract::test_ranking_defect_…[raw_order_reversed]` → HTTP |
| musicSimilarity 0~100, 유한값 | 012 Accepted(0~100), 017 | 변환 무관: `schema::test_response_rejects_contract_violations`(NaN·inf·-0.1·100.1·bool·문자열), `result::test_display_score_must_be_finite_…`. provisional: `http::test_provisional_formula_boundaries`, `http::test_provisional_formula_rejects_invalid_cosine` | 단위 | `contract::test_display_properties_hold_for_any_candidate_set`: HTTP 응답에서 변환 무관하게 확인. `[nan_cosine, cosine_above_one]`: 잘못된 raw cosine은 clamp하지 않고 500 |
| 후보 집합과 독립적인 표시값 | 012·017 Accepted(후보 집합 독립 고정 변환) | **없음**(provisional 식이 cosine만 받는 순수 함수라는 사실뿐) | 없음 | `contract::test_display_properties_hold_…`(후보 150·47·1·5개 집합에서 같은 곡 = 단독 요청 값), `pg::test_http_music_similarity_is_independent_of_candidate_set`(DB) |
| 표시값 단조성(순위를 따라 증가하지 않음) | 012 Accepted, ADR-0008 | 변환 무관: `schema::test_response_rejects_contract_violations`, `result::test_scores_cannot_reverse_raw_order_…`, `result::test_same_cosine_requires_same_score`. provisional: `http::test_provisional_formula_is_unrounded_and_monotone`, `http::test_top_100_…` | HTTP·단위 | `contract::test_display_properties_hold_…`: 같은 raw cosine이면 같은 값도 HTTP로 확인 |
| 정상 0건과 시스템 실패 구분 | 010 Accepted(실패를 0건으로 돌려주지 않음) | 실패 쪽: 각 오류 테스트가 status·code만 확인, `boundary`의 일부 케이스만 `results` 없음 확인. 0건 쪽: `result::test_empty_internal_result_does_not_define_http_empty_input_policy`(내부 빈 결과), [canonical95 검증](../canonical95-text-search-validation/README.md)(`CandidateSearch` 후보 0개 → 0건) | 단위·서비스 | `http::assert_error` 보강: 모든 오류 응답에 `results` 없음. `contract::test_ranking_defect_…`: 순위 결함도 빈 결과가 아니라 500. HTTP의 "정상 0건"은 아래 한계 참고 |
| 오류 계약(Accepted 010) | 010 Accepted: 본문 `code`·`retryable`·`requestId`, 400·401·403·413·415·422는 재시도 안 함, 429는 `Retry-After` | `http::assert_error`(code·retryable·requestId=header·Retry-After), `tests/api/test_errors.py::test_error_response_requires_every_field_with_strict_types`, `boundary`의 401·413·429/503 케이스(DB) | HTTP·단위 | `http::assert_error` 보강: `retryable`은 bool, 위 4xx는 `false` |
| 오류 code 이름 | **024 Proposed** — 현재 구현 회귀 | `http::test_content_errors_are_422_…`, `http::test_unusable_candidates_…`, `http::test_runtime_errors` 등 | HTTP | 변경 없음. 계약으로 표시하지 않음 |
| 019 | 019 1-1·Audio 오류 표 | 추천 응답에는 해당 없음. Audio 쪽은 `boundary`가 다룬다 | — | 없음 |
| Spring이 AI 순서를 재정렬하지 않음 | 012·017 Accepted | AI 쪽 전제: 응답 순서 = rank(`schema::test_response_rejects_contract_violations`), 동점 결정 순서(`ranking::test_postgres_top100_and_deterministic_ties`(DB), `cs::test_tie_order_uses_utf8_bytes_then_numeric_revision`) | 단위·서비스 | `pg::test_http_order_is_rank_order_and_deterministic_with_ties`(DB): 동점 포함, 요청 순서를 바꿔 세 번 보내도 응답 본문이 같고 rank 1..N. `contract::test_ranking_defect_…[tie_order_swapped]`. **Spring 쪽 동작은 AI에서 검증 불가** |
| BPM/Rhythm 상세 validation | NSUAI-35에서 보류 | — | — | 범위 밖 |

### 변환에 묶인 검사와 무관한 검사

| 구분 | 테스트 |
| --- | --- |
| provisional 변환에 묶임(변환이 바뀌면 기대값이 바뀜) | `http::test_provisional_formula_*`, `http::test_success_response_contract`(50·100), `http::test_raw_cosine_orders_results_and_ties_keep_equal_scores`(100·25), `http::test_result_version_is_fixed_43_characters_in_contract_format`, `pg::test_http_ranks_by_raw_cosine_with_provisional_score`, `boundary::test_result_count_is_min_…`의 점수 비교 |
| 변환과 무관(정식 Calibration에서도 유지돼야 함) | `contract::test_display_properties_hold_for_any_candidate_set`, `pg::test_http_music_similarity_is_independent_of_candidate_set`, `schema::test_response_rejects_contract_violations`, `result::test_display_score_*`·`test_scores_cannot_reverse_*`·`test_same_cosine_requires_same_score` |

새 변환 테스트는 기대값을 식으로 계산하지 않는다. 같은 곡을 단독으로 보낸 응답과 비교하고, 범위·유한값·비증가·동점 동일값만 본다.

### 방어 층 (mutation 확인)

`CandidateSearch._validate_ranking`을 실행 중에만 no-op으로 바꿔(`app/` 파일은 고치지 않음) 새 결함 테스트를 돌렸다.

| 결과 | 결함 |
| --- | --- |
| 실패(AI 순위 검증만 막음) | `outside_music`, `other_revision`, `other_embedding`, `missing_row`, `tie_order_swapped` |
| 통과(다음 층이 막음) | 응답 schema: `rank_gap`, `rank_from_zero`, `duplicate_pair`, `duplicate_music`, `extra_row`, `raw_order_reversed`(표시값 증가). provisional 변환 입력 검사: `nan_cosine`, `cosine_above_one` |

뒤의 8건은 응답 schema나 provisional 변환이 바뀌면 AI 순위 검증 하나만 남는다. 그래도 같은 테스트가 500을 요구하므로 회귀를 잡는다.

## 실행 환경

| 항목 | 값 |
| --- | --- |
| 기준 commit | `e04d285` (origin/main). 이번 변경은 테스트·문서만이며 `app/`은 같다 |
| 이미지 | `nsu-capstone-ai:w3-dev` (`3db2ef0119c0`). [NSUAI-49 검증](../ai-api-boundary-integration/README.md)과 같은 이미지 |
| 소스 | worktree 전체를 `/workspace`에 `:ro` mount |
| DB | 일회용 `pgvector/pgvector:0.8.6-pg18`, 전용 network, `--rm`. 테스트마다 무작위 이름 DB를 만들고 지운다. 실행 후 남은 테스트 DB 0개, 컨테이너·network 삭제 확인 |
| DB 비밀번호 | 실행할 때만 무작위로 만들어 환경변수로 넘겼다. 이 문서와 commit에는 없다 |
| 실행일 | 2026-12-11 |

## 명령

`<worktree>`는 이 저장소 checkout 경로, `<pw>`는 실행 때 만든 비밀번호다.

```powershell
# 새·관련 API 테스트(CI 기본에 포함)
docker run --rm -v <worktree>:/workspace:ro -w /workspace nsu-capstone-ai:w3-dev `
  python -m pytest tests/api/test_recommendation_response_contract.py tests/api/test_recommendations_http.py `
  tests/api/test_recommendations_search.py -q -p no:cacheprovider

# opt-in 실제 PostgreSQL
docker network create nsuai35-net
docker run -d --rm --name nsuai35-pg --network nsuai35-net -e POSTGRES_USER=capstone -e POSTGRES_DB=capstone_db `
  -e POSTGRES_PASSWORD=<pw> pgvector/pgvector:0.8.6-pg18
docker run --rm --network nsuai35-net -v <worktree>:/workspace:ro -w /workspace `
  -e RUN_IDENTITY_MIGRATION_TESTS=1 -e DB_HOST=nsuai35-pg -e DB_PASSWORD=<pw> nsu-capstone-ai:w3-dev `
  python -m pytest tests/api/test_recommendations_http_postgres.py tests/api/test_http_boundary_integration.py `
  tests/matching/test_recommendation_service_integration.py -v -p no:cacheprovider
docker stop nsuai35-pg; docker network rm nsuai35-net

# CI 기본
docker run --rm -v <worktree>:/workspace:ro -w /workspace nsu-capstone-ai:w3-dev python -m pytest tests -q -p no:cacheprovider
```

## 결과

새·관련 API 테스트:

```text
152 passed, 1 warning in 9.93s
```

opt-in 실제 PostgreSQL(새 2건 포함):

```text
tests/api/test_recommendations_http_postgres.py::test_http_order_is_rank_order_and_deterministic_with_ties PASSED
tests/api/test_recommendations_http_postgres.py::test_http_music_similarity_is_independent_of_candidate_set PASSED
...
tests/api/test_http_boundary_integration.py::test_real_msclap_register_status_and_search_over_http SKIPPED
================== 31 passed, 1 skipped, 1 warning in 25.01s ===================
```

### CI 기본

```text
FAILED tests/embedding/test_audio_highlight_msclap_validation.py::test_programming_errors_are_not_hidden
1 failed, 1996 passed, 203 skipped, 1 warning in 257.76s (0:04:17)
```

- 실패 1건은 worktree의 `.git` 포인터만 mount해 `git rev-parse HEAD`가 실패하는 기존 환경 제한이다
  ([tests/README](../../../tests/README.md), [NSUAI-49 기록](../ai-api-boundary-integration/README.md#ci-기본)). 이번 변경과 관계없다.
- skip 203건 중 이번에 늘어난 2건은 `pg`의 opt-in 테스트다.

## 한계

- **HTTP "정상 0건":** 현재 추천 HTTP에서는 성공 응답이 0건일 수 없다. 빈 후보는 422 `EMPTY_CANDIDATES`(Proposed)이고,
  후보가 있으면 전부 검증돼야 하므로 결과는 1건 이상이다. 빈 후보 처리와 최소 결과 개수는 017 "추가 협의 중" C8로 미정이다.
  그래서 이번에는 Accepted 010 쪽(실패를 0건으로 숨기지 않음)만 HTTP로 검사했다. 내부 빈 결과는 단위·서비스 수준 근거만 있다.
- **Spring 재정렬 금지:** AI가 확인할 수 있는 것은 응답 순서와 rank가 같고 같은 입력에 같은 순서를 낸다는 점뿐이다.
  Spring이 순서를 유지하는지는 AI에서 검증할 수 없다. Spring 포함 E2E는 실행하지 않았다.
- **후보 독립 표시값:** fake ranker와 합성 벡터로 확인했다. 실제 MSCLAP 출력으로는 실행하지 않았다.
  응답에는 raw cosine이 없어, 독립성은 "같은 곡의 단독 요청 값과 같다"로 확인했다.
- **결정성:** 같은 프로세스·같은 DB에서 세 번 비교했다. 다른 DB 인스턴스나 pgvector 버전 사이의 결정성은 확인하지 않았다.
- **오류 code:** 024 Proposed라 계약 검사로 쓰지 않았다. 확정되면 기대값을 다시 맞춰야 한다.
- **504:** 시간 한도가 정해지지 않아 나오지 않는다(010 Contract TBD).
