# 추천 검색 HTTP API

`POST /internal/v1/recommendations/search`의 현재 구현과 설정을 설명한다.
요청·응답 형식은 Accepted 017과 [OpenAPI](../api/openapi.yaml)를 따른다.

**계약 상태**
- 아래 오류 분류와 code는 017 후속 Slack 합의(2026-12-07)와 Linear 024에 근거하며, 상태는 **Proposed**다.
- 표시 점수와 resultVersion은 **시연 한정 임시값**이다.
- 확정된 계약처럼 쓰지 않는다.

## 처리 순서

```text
요청 ID(RequestIdMiddleware)
→ 서비스 토큰(ServiceAuthMiddleware, 023 Proposed, 기본 꺼짐)
→ 본문 크기(BodyLimitMiddleware, 1 MiB, 기본 꺼짐)
→ schema 검증(400·422)
→ 빈 후보·후보 상한(422)
→ ModelRuntime Text Embedding(공유 inference guard)
→ PostgreSQL 후보 전체 검증 → raw cosine 순위 → Top100
→ 임시 표시 점수·resultVersion → 응답
```

- 인증에 실패하면 본문을 읽지 않는다. schema 검증, 모델, DB에도 도달하지 않는다.
- 후보 하나라도 쓸 수 없으면 전체 요청이 422 `CANDIDATE_UNUSABLE`이다. 다른 revision이나 profile로 대체하지 않는다.
- 순위는 raw cosine으로 정한다. 표시 점수로 다시 정렬하지 않으며, raw cosine은 응답에 넣지 않는다.

## 설정

| 환경변수 | 기본값 | 의미 |
| --- | --- | --- |
| `AI_SERVICE_AUTH_ENABLED` | `false` | `true`이면 `/internal/v1/**`에 `Authorization: Bearer` 토큰이 필요하다. `/health/*`는 제외한다 |
| `AI_SERVICE_TOKEN` | 없음 | 인증을 켜면 96~512자 b64token(`[A-Za-z0-9._~+/-]+=*`)이어야 한다. 아니면 서버가 시작되지 않는다 |
| `AI_REQUEST_BODY_LIMIT_ENABLED` | `false` | `true`이면 추천 검색 본문 1 MiB 초과를 413으로 거절한다. `Content-Length`, 실제 읽은 byte, chunked 모두 해당한다. 017 후속이 Accepted되지 않아 기본값은 꺼짐이다 |
| `AI_RETRY_AFTER_SECONDS` | `1` | 429·503의 `Retry-After`. 시연용 임시값이며 측정 후 조정한다 |
| `AI_RECOMMENDATION_MAX_CANDIDATES` | `5000` | 후보 상한. 시연 설정값이며 검증된 운영 한계가 아니다 |

잘못된 값은 서버 시작 시 오류가 된다. 조용히 기본값으로 바꾸지 않는다.
토큰은 로그, 응답, 설정 repr에 나오지 않는다.

## 요청 ID

- `X-Request-Id`가 8-4-4-4-12 hex UUID 표기이면 그대로 쓴다.
- 없거나, 형식이 틀리거나, 여러 개 오면 AI가 UUID를 새로 만든다. 이 이유로 요청을 거절하지 않는다.
- 같은 값을 응답 header, 오류 body의 `requestId`, AI 로그(`request_id=`)에 쓴다.
- 거절한 외부 값의 원문은 로그에 남기지 않는다. 중복 제거 키로도 쓰지 않는다.

## 오류 (Proposed)

| 상황 | status | code | retryable | Retry-After |
| --- | --- | --- | --- | --- |
| JSON 문법 오류, 필수 필드 누락(어느 깊이든), 본문이 객체가 아님 | 400 | `INVALID_REQUEST_BODY` | false | - |
| 인증 실패 | 401 | `UNAUTHORIZED` | false | - |
| 본문 1 MiB 초과(켠 경우) | 413 | `REQUEST_TOO_LARGE` | false | - |
| canonicalText 문자 위반, 77토큰 초과 | 422 | `INVALID_CANONICAL_TEXT` | false | - |
| musicId·audioRevision 형식, candidates 타입 | 422 | `INVALID_CANDIDATE_FORMAT` | false | - |
| musicId 중복 | 422 | `DUPLICATE_CANDIDATE` | false | - |
| 빈 후보 | 422 | `EMPTY_CANDIDATES` | false | - |
| 후보 상한 초과 | 422 | `TOO_MANY_CANDIDATES` | false | - |
| 없는 후보, Embedding 누락, profile 비호환, 삭제된 후보 | 422 | `CANDIDATE_UNUSABLE` | false | - |
| 추론 혼잡(guard 대기 한도 초과) | 429 | `INFERENCE_BUSY` | true | 있음 |
| 모델 준비 안 됨 | 503 | `MODEL_NOT_READY` | true | 있음 |
| DB 일시 장애 | 503 | `DATABASE_UNAVAILABLE` | true | 있음 |
| Text Embedding 실패 | 500 | `INFERENCE_FAILED` | false | - |
| 그 밖의 내부 오류 | 500 | `INTERNAL_ERROR` | false | - |
| AI 내부 시간 초과 | 504 | `AI_TIMEOUT` | false | - |

- **422 내용 오류가 여러 개일 때:** canonicalText → 중복 → 후보 형식 순으로 code를 하나 고른다.
- **`CANDIDATE_UNUSABLE` 본문:** `invalidCandidates`(`{musicId, audioRevision, reason}`, 요청 순서, 최대 100개)와 전체 개수 `invalidCandidateCount`를 함께 보낸다.
- **reason 매핑(Proposed):** 내부 진단을 다음처럼 바꾼다.

  | 내부 진단 | reason |
  | --- | --- |
  | `MISSING_SOURCE` | `NOT_FOUND` |
  | `MISSING_EMBEDDING` | `EMBEDDING_MISSING` |
  | `INCOMPATIBLE_PROFILE`, `INVALID_DIMENSION` | `PROFILE_INCOMPATIBLE` |
  | `DELETED` | `DELETED` |

  - `AMBIGUOUS_PROFILE`(데이터 불일치)는 reason 목록에 넣지 않고 500 `INTERNAL_ERROR`로 보낸다. 서버 로그에는 진단 상태만 남긴다.
  - `DUPLICATE`는 HTTP에서 먼저 422로 걸러져 도달하지 않는다.
- **504:** AI 내부 요청 시간 한도가 정해지지 않아 한도를 설정하지 않았다. 따라서 504는 매핑만 있고 실제로 나오지 않는다.

## 표시 점수와 resultVersion (시연 한정)

```text
musicSimilarity = clamp(100 × rawCosine / 0.4, 0, 100)
resultVersion   = rec1.msclap2023.rawcos.lin0-0.4.provisional   (43자)
```

- 정식 calibration이 아니다. 정확도나 확률로 표현하지 않는다.
- AI는 반올림하지 않은 값을 보낸다. 정수 표시는 Spring이 한다.
- raw cosine 0.4 이상은 모두 100이다. 그래도 순서는 raw cosine이 정한다.

### resultVersion과 generation profile 대응

| resultVersion | Audio generation profile SHA-256 | Text generation profile SHA-256 |
| --- | --- | --- |
| `rec1.msclap2023.rawcos.lin0-0.4.provisional` | `d4f339d816b89637532a45bd0045ad2fdea893374af5734f4b1252c5687a4216` | `cedd4a6d9ee1a987688cffd5d7d69e66a6f5fa7c22373589cb86cfa656073dea` |

두 SHA는 실제 MSCLAP 실행으로 측정했다.
- 근거: [canonical95 검증](../experiments/canonical95-text-search-validation/README.md), 2단계 실모델 회귀
- 다른 profile로 검색하려면 새 resultVersion이 필요하다.
- 현재 코드는 profile SHA를 resultVersion 발급 조건으로 검사하지 않는다. 호환성은 기존 `text_audio_profiles_compatible`가 검사한다.

## 시간 초과와 inference guard

endpoint는 `def`라 threadpool에서 실행된다. client가 끊겨도 이미 시작한 처리는 끝까지 진행된다.
- fake 모델 실서버 확인 결과:
  - client timeout 뒤에도 guard는 추론이 끝날 때까지 유지됐다.
  - 다음 요청은 guard 해제 뒤에 진행됐다.
  - 끊긴 요청의 DB 검색도 끝까지 수행됐다.
- 근거: [실측 문서](../experiments/recommendation-http-api-validation/README.md)
- 끊긴 뒤 후처리를 계속할지 여부는 정책으로 정하지 않았다.
