# AI HTTP 경계 통합 검증 (NSUAI-49)

등록(PUT)·상태 조회(GET)·추천(POST)을 하나의 실제 앱(`app.main:app`)에 HTTP로 이어서 보냈다.
Router, Middleware, 오류 handler, 등록 서비스, CandidateSearch, Repository, PostgreSQL/pgvector는 모두
production component다.

> - **가짜 모델 결과와 실제 모델 결과를 구분한다.** 23건은 `ModelRuntime`의 로더·생성기만 fake로 바꿨다.
>   실제 MSCLAP은 대표 경로 1건에서만 실행했다.
> - 오류 status·code 다수와 인증·본문 한도는 **Proposed**다. 이 문서는 현재 구현의 회귀 결과이며 계약을 확정하지 않는다.
> - 성능 측정이 아니다. 실측 성능은 [추천 HTTP 실측](../recommendation-http-api-validation/README.md)과
>   [Audio 등록 HTTP 검증](../audio-registration-http-validation/README.md)에 있다. 이번에는 반복하지 않았다.

## 요약

| 실행 | 결과 |
| --- | --- |
| CI 기본(`pytest tests`, opt-in 없음) | `2cdcf63`에서 1979 passed, 195 skipped, 0 failed (아래 "CI 기본" 참고). 추가 commit은 같은 opt-in skip 표시 아래 테스트만 더해 다시 실행하지 않았다 |
| 새 opt-in 테스트, 실제 PostgreSQL, fake 모델 | **23 passed**, 1 skipped(실제 MSCLAP 케이스, 별도 opt-in). 1차(`2cdcf63`)는 18 passed, 검증 후 identity 변경 5건을 추가했다 |
| 실제 MSCLAP 대표 경로 | **1 passed** (2회 실행, 아래 표). 실제 MP3 등록 201 `ready` → GET `ready` → 실제 Text 검색 결과 rank 1에 그 곡 |
| `app/` 결함 | 발견하지 않음 |

새 테스트: [`tests/api/test_http_boundary_integration.py`](../../../tests/api/test_http_boundary_integration.py)

## 실행 환경

| 항목 | 값 |
| --- | --- |
| 기준 commit | `28344fc` (origin/main). 이번 변경은 테스트·문서만이며 `app/`은 같다 |
| 이미지 | `nsu-capstone-ai:w3-dev` `sha256:3db2ef0119c0b83cc6c7099bdf7af388e07687e61caac99187c5ae75f09d36ba` |
| 이미지 선택 이유 | `nsu-capstone-ai:dev`(`b39ae39…`)에는 `python-multipart`가 없어 Audio 등록 route를 실행할 수 없다. `w3-dev`는 그 위에 `python-multipart` 0.0.34만 더했다 |
| 패키지 | Python 3.11, FastAPI 0.162.2, Starlette 1.10.0, uvicorn 0.54.0, httpx 0.28.1, psycopg 3.3.8, torch 2.1.2+cpu, jsonschema 4.26.0, PyYAML 6.0.3 |
| 소스 | worktree 전체를 `/workspace`에 `:ro` mount |
| DB | 일회용 `pgvector/pgvector:0.8.6-pg18` (`sha256:2ba9ca5f2e7d…`), PostgreSQL 18.6, `vector` 0.8.6. 전용 network, `--rm` |
| DB 격리 | 테스트마다 `migration_database`가 무작위 이름 DB를 만들고 migration 0001~0005를 적용한 뒤 `DROP … WITH (FORCE)`. 실행 후 남은 테스트 DB 0개 확인 |
| DB 비밀번호 | 실행할 때만 만든 값을 환경변수로 넘겼다. 이 문서와 commit에는 없다 |
| 서비스 토큰 | 테스트 코드의 test-only 96자 값. 실제 비밀이 아니다 |
| 실행일 | 2026-12-09 |

실제 MSCLAP 실행만의 추가 설정:

| 항목 | 값 |
| --- | --- |
| model cache | `NSUAI-54-recovery/supplement-v2/model-cache`를 `:ro` mount, `HF_HUB_CACHE`·`TRANSFORMERS_CACHE`, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1` |
| thread | `AI_TORCH_NUM_THREADS=2` |
| 입력 | `datasets/w3-audio-registration/w3-registration-mp3/M1-58.0s-mp3_cbr128.mp3` (`:ro`, git-ignored, commit하지 않음). 929,166 bytes, SHA-256 `d7162ffe8b565ac87796b192d39f9302492bf1e707063ead3f35372e08e8242e` |
| 동시 실행 | 이 컨테이너와 일회용 DB만 실행. 실제 모델 실행은 1회 |

## 명령

DB 비밀번호는 `<pw>`로 줄였다. `<worktree>`는 이 저장소 checkout 경로다.

```powershell
# 일회용 DB
docker network create w5a-net
docker run -d --rm --name w5a-pg --network w5a-net -e POSTGRES_USER=capstone -e POSTGRES_DB=capstone_db `
  -e POSTGRES_PASSWORD=<pw> pgvector/pgvector:0.8.6-pg18

# opt-in, fake 모델
docker run --rm --network w5a-net -v <worktree>:/workspace:ro -w /workspace `
  -e RUN_IDENTITY_MIGRATION_TESTS=1 -e DB_HOST=w5a-pg -e DB_PASSWORD=<pw> `
  nsu-capstone-ai:w3-dev python -m pytest tests/api/test_http_boundary_integration.py -v -p no:cacheprovider

# 실제 MSCLAP 대표 경로
docker run --rm --network w5a-net -v <worktree>:/workspace:ro `
  -v <datasets>/w3-audio-registration/w3-registration-mp3:/fixtures:ro `
  -v <NSUAI-54-recovery>/supplement-v2/model-cache:/model-cache:ro -w /workspace `
  -e RUN_IDENTITY_MIGRATION_TESTS=1 -e RUN_REAL_MSCLAP_SEARCH_TESTS=1 `
  -e HF_HUB_OFFLINE=1 -e TRANSFORMERS_OFFLINE=1 -e HF_HUB_CACHE=/model-cache -e TRANSFORMERS_CACHE=/model-cache `
  -e AI_TORCH_NUM_THREADS=2 -e MSCLAP_HTTP_MP3=/fixtures/M1-58.0s-mp3_cbr128.mp3 `
  -e DB_HOST=w5a-pg -e DB_PASSWORD=<pw> `
  nsu-capstone-ai:w3-dev python -m pytest tests/api/test_http_boundary_integration.py -k real_msclap -v -s -p no:cacheprovider

# 정리: 이번에 만든 컨테이너·network만 지운다
docker stop w5a-pg; docker network rm w5a-net
```

### opt-in 변수

- `RUN_IDENTITY_MIGRATION_TESTS=1`: 기존 격리 DB 테스트와 같은 변수다. 없으면 파일 전체가 skip된다.
  **CI 기본 실행에서는 이 파일의 24건이 모두 skip된다.** CI 성공은 이 검증을 대신하지 않는다.
- 실제 MSCLAP 케이스는 기존 `RUN_REAL_MSCLAP_SEARCH_TESTS=1`, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`,
  `HF_HUB_CACHE`를 재사용한다. 기존 `MSCLAP_SEARCH_AUDIO_DIR`은 WAV 폴더를 뜻하므로, MP3 파일 1개를 가리키는
  `MSCLAP_HTTP_MP3`만 새로 두었다.

## 방법

- uvicorn을 테스트 프로세스 안의 thread로 띄우고 httpx로 실제 socket 요청을 보낸다. lifespan이 설정을 읽고
  `ModelRuntime`을 만든다. 테스트는 `app.main`의 `ModelRuntime` 이름만 바꿔 fake 로더·생성기를 넣는다.
  상태 전이(LOADING→READY), 공유 InferenceGuard, 등록 slot은 실제 `ModelRuntime`이 처리한다.
- fake Audio 생성기는 실제 생성기처럼 `source_path`·`checkpoint_path`를 metadata에 넣는다. 등록 서비스가 이를
  저장 전에 지우는지 확인한다. fake Text·Audio 결과의 generation profile은 실제 호환성 검사(`text_audio_profiles_compatible`)를 통과하는 값이다.
- 100개·500개 후보는 HTTP 등록 대신 같은 production Repository(`AudioEmbeddingRepository.save`)로 저장했다.
  profile은 HTTP 등록과 같다. 등록 흐름 자체는 별도 케이스에서 HTTP로 검증했다.
- 응답 schema: status가 `docs/api/openapi.yaml`의 해당 operation에 문서화돼 있는지와, 본문이 그 schema를
  만족하는지 jsonschema로 검사했다(OpenAPI 3.0 `nullable`만 변환). 잘못된 본문(details 객체, 점수 101, 필드 누락,
  musicId 형식, 모르는 reason)과 문서에 없는 status를 넣으면 검사가 실패하는 것도 따로 확인했다.
- 순위 계산 미호출은 실제 `AudioEmbeddingRepository.rank_candidates`를 감싼 호출 기록으로 확인했다.

## 결과 (fake 모델, 실제 PostgreSQL)

| 테스트 | 확인한 내용 | 근거 상태 |
| --- | --- | --- |
| `register_status_search_flow_is_synchronous_and_schema_valid` | PUT 201 `ready`(응답 시점에 생성 완료), 재전송 200 같은 본문·생성 재호출 없음, GET `ready`·`failure=null`·시각 `Z`, 임시 파일 0, 저장 metadata에 경로 없음, 같은 profile로 POST 200 raw cosine 순서, canonicalText 무수정 전달 | 019 1-1·017 Accepted, 응답의 `generationProfileSha256` 필수는 Proposed |
| `revision_is_not_substituted_and_profile_must_match` | revision 2만 있을 때 3·1 요청은 422 `NOT_FOUND`(대체 없음), GET 404. 다른 profile로 GET 404. 다른 Audio 전처리 profile로 저장된 ready revision은 검색 422 `PROFILE_INCOMPATIBLE`. 순위 계산 0회 | 대체 금지는 017 Accepted, code·reason은 Proposed |
| `failed_registration_and_deleted_revision_fail_search_as_a_whole` | 입력 실패 422 `INVALID_AUDIO_INPUT`+reason, GET failed(input, retryable=false). Embedding 생성 실패 500 `AUDIO_SERVER_ERROR` retryable=true, GET failed(transient, retryable=true). 삭제 revision PUT 409 `AUDIO_DELETED`, GET `deleted`. 이 후보들이 섞인 검색은 422이고 `EMBEDDING_MISSING`·`DELETED`·`NOT_FOUND`를 요청 순서로 반환, `results` 없음 | 019 1-1 오류 표 Accepted(422 INVALID_AUDIO_INPUT), 그 밖 Proposed |
| `100_candidates_with_3_invalid_do_not_return_97` | 100개 중 3개 invalid → 422, `invalidCandidateCount=3`, 97개 정상 응답 없음, 순위 계산 0회 | NSUAI-49, 본문 형식 Proposed |
| `500_candidates_with_some_invalid_fail_even_if_top100_possible` | 500개 중 3개(없는 revision, 없는 음악, 삭제) invalid → 422, Top100 부분 성공 없음, 순위 계산 0회 | NSUAI-49 |
| `more_than_100_invalid_candidates_are_capped_with_total_count` | invalid 150개 → 목록 100개(요청 순서), 개수 150 | Proposed |
| `result_count_is_min_of_candidates_and_100_…` [1, 3, 100, 101, 500] | 결과 수 = min(후보, 100), rank 1..n 연속, raw cosine 순서, 표시 점수 비증가·임시식과 일치, `details=null`, 요청 밖 identity(더 높은 cosine의 다른 음악, 같은 음악의 revision 2) 제외, 순위 계산 1회 | 017 Accepted, 점수·resultVersion은 시연 임시값 |
| `change_after_validation_never_substitutes_or_partially_succeeds` [logical_delete, physical_delete, second_profile, vector_update, newer_revision] | 실제 후보 검증 직후·순위 계산 전에, 요청 처리 thread 안에서 다른 DB 연결로 변경을 commit했다. 그 요청은 같은 snapshot의 검증된 identity로 변경 전과 같은 200 본문을 냈다(대체·부분 성공 없음). 다음 요청에만 반영됐다: 논리 삭제 422 `DELETED`, embedding 행 삭제 422 `EMBEDDING_MISSING`, 같은 revision의 두 번째 호환 profile 500 `INTERNAL_ERROR`(`AMBIGUOUS_PROFILE`), vector 변경은 순서만 바뀜, 더 높은 cosine의 새 revision은 요청한 revision을 대신하지 않음. 실패 요청은 `results` 없음, 순위 계산 미호출 | NSUAI-49. 422 reason·500 분류는 Proposed |
| `empty_and_invalid_inputs_do_not_reach_model_or_database` | 0건: 빈 후보 422 `EMPTY_CANDIDATES`, 없는 상태 404. 잘못된 입력: 400 JSON 문법·필드 누락, 422 canonicalText·musicId·audioRevision(0, 문자열)·중복, PUT 422 musicId·SHA 불일치·`unsupported_format`, 400 revision·비 multipart, 409 revision source 충돌, GET 400 profile 누락. 모델·순위 호출 0, 임시 파일 0 | 015·019 1-1 일부 Accepted, code 다수 Proposed |
| `text_embedding_failure_is_500_without_ranking` | Text Embedding 실패 500 `INFERENCE_FAILED` retryable=false, 순위 계산 0회, 이후 정상 회복 | Proposed |
| `database_failure_is_503_for_all_business_routes_and_health_ready` | DB 연결 불가: POST·GET·PUT 모두 503 `DATABASE_UNAVAILABLE` + `Retry-After`, 임시 파일 0. `/health/ready` 503 `not_ready`, `/health/live` 200 | 019 1-1(503+Retry-After) Accepted, code Proposed |
| `auth_401_on_business_routes_and_health_is_excluded` | 인증을 켜면 세 업무 route 모두 토큰 없음·불일치·Basic에 401 `UNAUTHORIZED` + `WWW-Authenticate: Bearer`, 모델 호출 0, 임시 파일 0, 토큰 비노출. `/health/live`·`/health/ready`는 토큰 없이 200. 올바른 토큰이면 등록→조회→검색 통과 | 023 Accepted(머리글·401·길이·값 비노출) |
| `body_limit_413_applies_to_search_only` | 본문 한도를 켜면 추천 1MiB 초과 413(`Content-Length`, chunked 모두). 무토큰이면 401이 먼저. 1MiB 넘는 Audio 업로드는 이 한도 대상이 아님(201) | 017 후속, Proposed |
| `request_id_is_kept_when_valid_and_generated_when_invalid` | 정상 UUID(대문자 포함)는 header와 오류 `requestId`에 그대로, 형식 오류·빈 값은 새 UUID. Health·422·401·404 모두. 요청마다 새 값 | Slack 합의 12-07 |
| `health_and_503_while_model_is_loading` | 모델 LOADING 중 `/health/live` 200, `/health/ready` 200(DB만 확인), POST·PUT 503 `MODEL_NOT_READY` + `Retry-After`, READY 뒤 등록 201 | 019 1-1(503) Accepted. ready의 모델 반영은 021 Proposed라 기대하지 않음 |

## 결과 (실제 MSCLAP 대표 경로)

| 항목 | 값 |
| --- | --- |
| 서버 | 실제 uvicorn + lifespan + 실제 `ModelRuntime`. 인증 켬 |
| 모델 READY | 1차 24.3 s, 2차 27.2 s (서버 시작부터) |
| PUT | 201, `state=ready`, `sourceSha256` = 입력 SHA-256 |
| Audio generation profile SHA-256 | `d4f339d816b89637532a45bd0045ad2fdea893374af5734f4b1252c5687a4216` (기존 실측과 같음) |
| GET | 200 `ready` |
| POST `calm piano`, 후보 1개 | 200, `[(1, 그 곡, revision 1)]`, `resultVersion=rec1.msclap2023.rawcos.lin0-0.4.provisional`, musicSimilarity 57.656 |
| schema | 세 응답 모두 openapi.yaml 통과. 임시 파일 0 |

이 1건은 연결 확인이다. 음악적 품질이나 순위 품질을 검증하지 않는다.

2차 실행(위 "명령"의 실제 MSCLAP 명령 그대로) 출력 끝부분:

```text
collecting ... collected 24 items / 23 deselected / 1 selected

tests/api/test_http_boundary_integration.py::test_real_msclap_register_status_and_search_over_http REAL_MSCLAP_HTTP model_ready_s=27.2 source_sha256=d7162ffe8b565ac87796b192d39f9302492bf1e707063ead3f35372e08e8242e audio_profile_sha256=d4f339d816b89637532a45bd0045ad2fdea893374af5734f4b1252c5687a4216 music_similarity=57.65563757261555
PASSED

====================== 1 passed, 23 deselected in 32.14s =======================
```

## NSUAI-49 완료 조건과 테스트 대응

| 완료 조건 | HTTP 검증 테스트 | 상태 |
| --- | --- | --- |
| 요청 validation, route/service/repository 연결, response schema | `register_status_search_flow_…`, `empty_and_invalid_inputs_…`, 모든 응답의 openapi.yaml 검사, `real_msclap_…` | HTTP 검증 |
| 정상·0건·잘못된 입력 | `register_status_search_flow_…`, `empty_and_invalid_inputs_…`(빈 후보 422, 상태 없음 404) | HTTP 검증 |
| Embedding·DB 실패 | `failed_registration_…`(Audio), `text_embedding_failure_…`, `database_failure_…` | HTTP 검증 |
| revision identity·candidate compatibility end-to-end | `revision_is_not_substituted_…`, `result_count_is_min_…` | HTTP 검증 |
| Health 회귀·동기 응답 | `database_failure_…`, `auth_401_…`, `request_id_…`, `health_and_503_while_model_is_loading`, `register_status_search_flow_…` | HTTP 검증 |
| 미확정 계약 비확정, 환경·isolation 기록 | 이 문서의 "실행 환경", "Proposed 계약에 의존하는 항목" | 기록 |
| A/revision 2만 있을 때 revision 3 요청은 fallback 없음 | `revision_is_not_substituted_…` | HTTP 검증 |
| 100개 중 3개 invalid → 97개 정상 응답 없음 | `100_candidates_with_3_invalid_…` | HTTP 검증 |
| 500개 중 일부 invalid → Top100 정상 응답 없음 | `500_candidates_with_some_invalid_…` | HTTP 검증 |
| 진단에 invalid가 있으면 ranking 미호출 | 위 두 테스트와 `failed_registration_…`, `revision_is_not_substituted_…`의 `rank_calls == []` | HTTP 검증 |
| 요청 밖 revision/profile·미선택 identity가 결과에 없음 | `result_count_is_min_…`, `change_after_validation_…`[newer_revision] | HTTP 검증 |
| 검증 이후 identity 소실 시 대체·부분 성공 없음 | `change_after_validation_…` 5건 | HTTP 검증. 같은 내용의 내부 테스트: `tests/matching/test_candidate_search_integration.py`의 `test_change_after_diagnostics_affects_only_new_requests`, `test_vector_update_after_diagnostics_keeps_the_original_cosine`, `test_new_revision_after_diagnostics_keeps_the_selected_identity` |
| 결과 수 min(후보, 100), identity·rank·순서 유지 | `result_count_is_min_…` [1, 3, 100, 101, 500] | HTTP 검증 |

- 검증 직후 변경은 테스트가 `AudioEmbeddingRepository.check_candidate_compatibility`를 감싸 만든 시점이다. 실제 동시 요청의
  타이밍을 재현한 것은 아니다. 동시 thread·lock 경합은 위 내부 테스트가 다룬다.
- 검증 SQL 이전(Text 생성 중)에 commit된 삭제가 거절되는 경우는 내부 테스트
  `test_delete_committed_before_the_first_candidate_query_is_rejected`만 있고 HTTP로는 실행하지 않았다.

## CI 기본

```powershell
docker run --rm -v <worktree>:/workspace:ro -w /workspace nsu-capstone-ai:w3-dev python -m pytest tests -q -p no:cacheprovider
```

- worktree의 `.git` 포인터만 mount하면 `test_audio_highlight_msclap_validation.py::test_programming_errors_are_not_hidden`
  1건이 `git rev-parse HEAD` 실패로 떨어진다(1 failed, 1978 passed, 195 skipped). [tests/README](../../../tests/README.md)에
  적힌 기존 환경 제한이며 이번 변경과 관계없다.
- CI처럼 Git metadata를 읽기 전용으로 주면(`GIT_DIR`=저장소 `.git/worktrees/<이름>`, `:ro`) 같은 suite가 0 failed다.
  수치는 요약 표에 있다.

## 남은 항목

- **Spring 포함 E2E:** 실행하지 않았다.
- **실제 MSCLAP 오류 경로:** 실제 모델로는 정상 경로 1건만 실행했다. 실제 decoder·tokenizer 오류는 기존 검증
  ([Audio 등록](../audio-registration-http-validation/README.md), [추천 HTTP](../recommendation-http-api-validation/README.md))에 있다.
- **업로드 크기 상한 413(`AI_AUDIO_UPLOAD_LIMIT_ENABLED=true`):** 이번에도 실제 HTTP로 실행하지 않았다.
- **429(`INFERENCE_BUSY`·`REGISTRATION_BUSY`), 504:** 이번 파일에서 다루지 않았다. 429 등록 충돌은 기존 통합 테스트에 있다.
  504는 시간 한도가 정해지지 않아 나오지 않는다.
- **다중 프로세스:** uvicorn worker 여러 개는 실행하지 않았다.

## Proposed 계약에 의존하는 항목

다음은 현재 구현의 회귀로만 확인했다. 계약이 바뀌면 테스트 기대값도 바뀐다.

출처는 코드 주석과 [추천 API](../../guides/RECOMMENDATION_SEARCH_API.md)·[Audio 등록 API](../../guides/AUDIO_REGISTRATION_API.md) 가이드의 표시다.

- 021: `/health/ready`의 모델 readiness 반영(현재 DB만 확인)
- 024: 오류 code 이름(`CANDIDATE_UNUSABLE`, `EMPTY_CANDIDATES`, `AUDIO_NOT_FOUND`, `AUDIO_SERVER_ERROR`, `INFERENCE_FAILED`,
  `DATABASE_UNAVAILABLE`, `MODEL_NOT_READY`, `INVALID_MUSIC_ID` 등)
- 017 후속(Slack 12-07): 400/422 구분, `invalidCandidates`·`invalidCandidateCount`와 reason 이름, 추천 본문 1MiB 한도 413
- 019 §2: 등록 응답의 `generationProfileSha256` 필수, 등록 요청 형식 오류 400, GET failure 표현과 reason별 retryable, 404
- 023: 401 응답 전에 본문을 소진할지 여부(현재 읽지 않음). 이번에 확정하지 않았다
- 022, 025: 이 테스트의 기대값으로 쓰지 않았다
