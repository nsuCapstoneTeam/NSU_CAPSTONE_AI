# 추천 응답 계약 제안 — NSUAI-33

## 상태와 범위

> **2026-12-01 갱신:** 확정된 계약은 Accepted [015](https://linear.app/nsu-capstone/document/015-audiorevision-타입이름증가-규칙과-musicid-타입-75e01dadc3f4), [017](https://linear.app/nsu-capstone/document/017-spring-canonical-검색-입력-기반-ai-recommend-server-요청응답-계약-f96a57425124)의 "2026-12-01 확정 내용"과 [OpenAPI](openapi.yaml)를 따른다.
> 자유 형식 `musicId`, 문자열 `audioRevision`, `details` 생략, `resultVersion` 형식 미정은 **대체된 과거 제안**이다.
> 이 문서는 내부 조립기 설명, 남은 TBD와 당시 제안의 이력을 보존한다. 업무 HTTP API와 `resultVersion` 발급은 여전히 구현하지 않았다.

**PROPOSED / 검토용**. 이 문서는 Accepted 서버 협의의 미정 상세를 검토하기 위한 제안이다.
JSON의 타입·예시 값·새 field를 Accepted 계약으로 승격하지 않는다.
업무 HTTP endpoint, serializer, 최종 HTTP DTO, `resultVersion` 발급·registry는 구현하지 않았다.
현행 FastAPI route는 health API뿐이다. [OpenAPI](openapi.yaml)의 미정 schema를 이 제안으로 구체화하지 않는다.

근거는 [Accepted 012](https://linear.app/nsu-capstone/document/012-clap-음악-유사도-기반-곡-추천-흐름-c7c809f92cba),
[Accepted 016](https://linear.app/nsu-capstone/document/016-spring-canonical-검색-입력-생성-및-ai-입력-책임-분리-29ac49c33ada),
[Accepted 017](https://linear.app/nsu-capstone/document/017-spring-canonical-검색-입력-기반-ai-recommend-server-요청응답-계약-f96a57425124),
[Accepted 018](https://linear.app/nsu-capstone/document/018-016-이후-추천-결과-저장-항목과-행사-snapshot-정리-5fbe9ec72fa5),
[ADR-0008](../adr/ADR-0008-music-similarity-transformation-and-ranking.md),
[ADR-0010](../adr/ADR-0010-audio-revision-and-embedding-generation-identity.md),
[Roadmap](../AI_DEVELOPMENT_ROADMAP.md) 및 [점수 Guide](../guides/SEMANTIC_SCORE_NORMALIZATION.md)다.
018은 Spring 내부 저장과 행사 snapshot 책임의 근거이며 AI 응답 field 추가 근거가 아니다.

## Accepted 경계

- `POST /internal/v1/recommendations/search`는 계약 정의 상태이며 구현 전이다.
- Spring이 predefined mapping으로 `canonicalText`를 생성한다. AI는 번역·재작성·의미 재해석 없이 검증 후 MSCLAP에 입력한다.
- 허용 문자는 ASCII 영문자, 공백, `&`, `-`, `,`다. control character는 금지한다.
  GPT-2 기준 AI가 붙이는 end marker를 포함해 최대 77 token이며 초과는 truncation 없이 HTTP 422다.
- Spring의 최종 통과 ACTIVE `(musicId, audioRevision)` 후보 전부가 존재·호환성 검증에 성공해야 한다.
  한 건이라도 누락·비호환·삭제이면 부분 성공이나 다른 revision/profile fallback을 허용하지 않는다.
- 결과는 raw cosine 내림차순, 정확히 `min(검증 성공한 전체 후보 수, 100)`개다.
  raw cosine은 내부 전용이며 Spring은 AI 순서를 보존한다.
  Accepted 012는 동점 tie-break 자체를 정하지 않았다. 기존 Repository의
  `music_id COLLATE "C"`, `audio_revision`, embedding UUID 순서는 현행 내부 구현의 결정 순서로만 유지한다.
- `musicSimilarity`는 후보 집합에 독립적인 고정 0~100 표시 지표다. 확률이나 종합 적합도가 아니다.
  반올림하지 않은 소수를 전달하고 Spring은 그대로 저장하며 화면에서만 정수 반올림한다.
  실험의 1dp 표시는 전달 정밀도 계약이 아니다. 최종 변환식·calibration은 미정이다.
- AI는 결과 의미의 `resultVersion`을 담당하고 Spring은 `mappingVersion`을 별도로 저장한다.
  `mappingVersion`은 AI 요청 입력이 아니다. `resultVersion`의 문자열 형식은 017에서 확정했고(2026-12-01), 발급·registry는 미정이다.
- Spring 사용자 응답의 503/504를 AI endpoint의 확정 오류 매핑으로 간주하지 않는다.

## 이번 내부 구현

[recommendation_result.py](../../app/matching/recommendation_result.py)는 순수 결과 조립 검증이다.
입력은 요청 pair, 기존 Repository의 `CandidateCompatibilityResult` 전부,
`CompatibleCandidate` exact identity, `CandidateRankingResult`, identity에 결합된 명시적 `DisplayScore`, 내부 provenance다.
검증 흐름은 다음과 같다.

```text
전체 요청 pair와 0-based 진단 ordinal 검증
→ 모든 후보 COMPATIBLE 및 요청/진단/embedding identity 일치
→ 전체 후보 profile provenance 대조
→ 정확한 결과 수·중복·rank/array 순서·raw cosine/기존 tie 순서 검증
→ 명시 점수의 exact identity·유한 숫자 0..100·단조성·동일 cosine 동일 점수 검증
→ 불변 내부 결과 / 별도의 안전한 field 투영
```

내부 `music_id`는 기존 TEXT이며 UUID 형식을 검사하지 않는다. 015의 API 경계 검사는 아직 구현하지 않았다. 내부 `audio_revision` 검증은 기존 BIGINT 기준을 재사용한다.
embedding UUID는 기존 ranking과 동일하게 대소문자를 정규화해 비교한다.
100개를 넘는 입력에서도 나머지 진단을 생략하거나 실패 후보를 무시하지 않는다.
점수 누락/초과/중복/잘못된 identity 검증은 ranking 결과 개수 검증과 독립적이다.
표시 점수가 같아도 raw cosine 순서는 보존한다. 점수 계산·정렬·반올림·기본 변환을 수행하지 않는다.

`GenerationProvenance`는 실제 generation profile을 canonical JSON 불변 snapshot과 hash로 추적한다.
model/model version/checkpoint 정보를 보존하고 Audio profile hash를 전체 검증 후보와 대조한다.
Text generation version은 실제 Text profile에서 읽어 중복 version의 불일치를 피한다.
실재하는 경우에만 caller가 ranking/transformation/calibration/details/response contract version을 공급할 수 있고,
미구현 값은 `None`으로 남는다. 임의 version이나 검색 입력해석 version을 만들지 않는다.
외부 `resultVersion`을 생성하거나 version 간 대응을 등록하지 않는다.

내부 provenance에는 profile 상세나 경로가 포함될 수 있으므로 외부 직렬화 대상으로 사용하지 않는다.
`safe_items()`는 `rank`, `music_id`, `audio_revision`, `music_similarity`만 가진 별도 불변 값을 반환한다.
raw cosine, vector, embedding PK, profile 상세/hash, 경로, 인증정보, 내부 오류, DB 정보를 노출하지 않는다.
이 값은 미래 외부 projection의 안전한 재료이며 실제 JSON serializer나 확정 HTTP DTO가 아니다.
`details`는 내부 결과에 없으며 자유형 dict로 추가하지 않는다. 외부 응답의 `details` 처리는 017을 따르며 아직 구현하지 않았다.

## 검증 한계

이 조립기는 공급된 값의 정합성을 확인하며 실제 DB·ACTIVE·현재 삭제 상태를 재조회하지 않는다.
삭제 경쟁이나 snapshot 경계를 새로 보장하지 않는다.
호환성 검사와 ranking 사이 identity가 사라지면 기존 `rank_candidates`의 count/identity 검증이 전체 실패시킨다.
향후 요청 orchestration의 transaction/snapshot 경계와 삭제 이전 snapshot 응답 보장 한계는 NSUAI-48 범위다.

caller가 실제 profile/실행 근거와 일치하는 metadata 및 고정 변환 점수를 공급할 책임을 가진다.
단일 응답의 단조성·동일 cosine 동일 점수만으로 후보 독립 변환의 올바름을 증명할 수 없다.
이번 테스트는 synthetic ranking/명시 점수와 기존 metadata fixture를 사용하며 모델 inference나 최종 calibration 검증이 아니다.
내부 빈 결과 허용과 중복 pair 거부는 HTTP empty/duplicate 정책 확정을 뜻하지 않는다.
100개 밖 후보의 raw cosine을 받지 않으므로 Top100 집합 선정 자체는 기존 Repository의 책임이며,
조립기는 반환된 exact identity·개수·순서만 검증한다.

## Proposed JSON 예시

> **과거 제안(2026-12-01 일부 대체):** 예시의 `musicId`·`audioRevision` 표현과 `details` 생략은 현재 계약과 다르다. 구현이나 테스트 예시로 쓰지 않고 [OpenAPI](openapi.yaml)를 따른다. 오류 예시는 계속 미확정 제안이며, 그 안의 식별자 표현도 과거 형식이다.

**다음 JSON은 전부 제안이다.** 예시의 문자열 revision·music ID·version과 숫자 점수는 타입/변환의 합의가 아니다.
score 값은 임의 설명용이며 특정 cosine에서 계산한 값이 아니다. OpenAPI schema나 런타임 구현에 반영하지 않는다.

요청 예시(PROPOSED):

```json
{
  "canonicalText": "Acoustic, warm & calm",
  "candidates": [
    {"musicId": "music-example", "audioRevision": "2"}
  ]
}
```

성공 응답 예시(PROPOSED):

```json
{
  "resultVersion": "semantic-version-proposal-only",
  "results": [
    {"rank": 1, "musicId": "music-example", "audioRevision": "2", "musicSimilarity": 63.1234567}
  ]
}
```

당시에는 `details`의 schema/nullability가 미정이어서 예시에서 생략했다. 이 생략은 2026-12-01에 확정된 017로 대체됐다.
Accepted 012 §4.3에 따라 결과 기준 변경 시 새 `resultVersion`을 사용하고 세부 기준 대응관계를 덮어쓰지 않고 보존한다. 문자열 형식은 017에서 확정했고(2026-12-01), registry 운영 방식은 제안이다.
model/checkpoint, generation/preprocessing, ranking, 고정 transformation/calibration 또는 details 의미가 바뀌면
새 외부 의미 version에 연결하고 과거 세부 기준 대응관계를 보존해야 한다.
발급 책임은 AI지만 실제 발급 절차·registry·내부 version과의 연결 및 배포 시점은 후속 합의/구현이다.

오류 응답 예시(PROPOSED, 미구현):

```json
{
  "code": "CANDIDATE_VALIDATION_FAILED_PROPOSAL",
  "message": "Candidate validation failed.",
  "retryable": false,
  "requestId": "spring-correlation-example",
  "invalidCandidates": [
    {"musicId": "music-example", "audioRevision": "2", "reason": "UNAVAILABLE_PROPOSAL"}
  ]
}
```

Accepted 010의 `code`, `retryable`, `requestId` 공통 원칙을 유지한다. `message`를 포함한 구체 body는 017의 제안을 참고한 Proposed이며 세부 schema는 TBD다.
위 구체 code/reason·false 값·`invalidCandidates` 추가 field·식별자 타입은 전부 신규 제안이다.
`message`는 안전한 일반 설명으로 제한하고 profile·embedding PK·DB·경로·인증·stack trace를 넣지 않는다.
`invalidCandidates` 제공 여부와 reason 분류는 내부 진단을 노출하지 않는 별도 계약으로 결정한다.
HTTP status는 이 예시로 정하지 않는다. Accepted 010의 최대 1회 retry 원칙을 완화하지 않는다.

## 결정용 선택안 — 모두 Proposed

> **당시 선택안(2026-12-01 일부 대체):** `musicId`/`audioRevision` 타입, 중복 판단 기준, 기능 제공 전 `details`, `resultVersion` 문자열 형식은 015·017에서 확정했다. 해당 행의 권장안은 이력이며, 확정되지 않은 나머지만 제안으로 남는다.

| 항목 | 선택안과 권장 근거 |
| --- | --- |
| musicId/audioRevision | 문자열/정수 중 서버 합의 필요. musicId는 opaque string 권장(UUID 강제 없음). revision은 JSON integer 또는 decimal string 중 선택하며 BIGINT 정밀도 유지를 위해 decimal string 검토 권장. 범위는 별도 합의 |
| 빈 후보 | 정상 빈 결과 또는 validation 실패. 불필요한 inference를 피하는 정상 빈 결과 권장, HTTP 정책은 합의 전 미구현 |
| 중복 후보 | 중복 제거 또는 전체 실패. 입력 오류와 결과 개수 모호성을 숨기지 않는 전체 실패 권장. 구체 HTTP/code는 미정 |
| details | 필수 typed object, optional typed object, null 허용 중 선택. 분석 기능별 typed schema를 먼저 합의하고 사용 가능한 정보만 optional 제공 권장. 자유형 dict 비권장 |
| requestId 누락 | AI 생성 또는 요청 거부. 누락 시 AI가 correlation 값을 생성해 응답/log에 동일 사용 권장. 형식/생성규칙은 미정, UUID 강제 없음 |
| 후보 실패 진단 | 공통 안전 오류만 반환 또는 제한된 invalidCandidates 추가. Backend 진단 필요성이 확인되면 pair와 coarse reason만 허용하는 후자 검토, 내부 profile/row 정보 제외 |
| retryable | 일시적 의존성 실패와 입력/identity 실패를 구분하는 명시 code별 표 권장. 동일 입력 재시도로 고쳐지지 않는 validation은 false 제안. 최종 status/code/retryable 대응은 미정 |
| resultVersion | opaque string과 불변 registry mapping 제안. Accepted 불변 보존 원칙을 지원하되 format·발급 시점·registry 운영은 후속 결정 |

## 미결정과 후속 협의

| 항목 | 현재 상태 |
| --- | --- |
| musicId/audioRevision wire type·범위 | 2026-12-01 확정(015·017). API 경계 검사는 미구현. 내부 TEXT/BIGINT 규칙과 별개 |
| 입력 후보 최대치·자원 제한 | TBD. NSUAI-15 실측 후 결정, 결과 상한 100과 별개 |
| 빈 후보·중복 입력 HTTP 정책 | 중복 기준은 2026-12-01 확정(017). 빈 후보 처리와 중복 오류의 HTTP 표현은 TBD |
| details fields/schema/nullability/생략 | 기능 제공 전 표현은 2026-12-01 확정(017), 미구현. 기능 제공 후 객체 schema와 실패 표현은 TBD. BPM/Rhythm은 이번 응답 기반 범위 밖 |
| musicSimilarity 고정 변환·calibration | TBD. 후보 독립성 검증·독립 validation 필요 |
| resultVersion | 기준 변경 시 새 version과 불변 세부 대응 보존은 Accepted. 문자열 형식은 2026-12-01 확정(017). 발급절차/registry는 TBD. 이번 발급 구현 없음 |
| invalid candidate 외부 identity/reason·HTTP/code/retryable | TBD. 내부 진단을 그대로 노출하지 않음 |
| 공통 오류 | Accepted 010의 code/retryable/requestId 공통 원칙 유지. message 포함 구체 body는 Proposed. 상세 codes/status/schema·timeout은 TBD, Spring 사용자 503/504와 별도 |
| requestId 누락 시 생성/전달 규칙 | TBD. UUID 전제 없음 |
| 인증/인가·자원·동시성·timeout·snapshot | TBD. 내부 순수 조립의 보장 밖 |
| Spring mappingVersion 검증 | 2026-11-29 조회, commit 1718a4f 기준 MAPPING_VERSION=1, VERIFIED_MAPPING_VERSION=0, 미검증, NSU-159 Todo |

Spring mapping 수치는 2026-11-29 Main이 조회한 [KeyphraseVocabulary.java 고정 commit](https://github.com/nsuCapstoneTeam/NSU_CAPSTONE/blob/1718a4feffeb1ebade6559e78b549444a701cef8/backend/src/main/java/com/nsu/capstone/event/domain/KeyphraseVocabulary.java) 기준이다. 이후 상태를 자동으로 최신이라고 주장하지 않는다.

NSUAI-39 Sigmoid는 실험 후보로만 남는다.
`m=0.25044742710888385`, `k=16.433160890404157`에서 baseline 포화 59/800(7.375%),
Sigmoid 포화 0, 1dp 평균 동점 비율 0.137755%를 관찰했다.
이는 독립 validation·최종 채택·서비스 정밀도 계약이 아니다.
기존 normalization 및 experiment artifact는 변경하지 않았다.

## Slack 협의 초안 — 미발송

**당시 작성한 초안이며 보내지 않았다.** 아래 미정 항목 가운데 일부는 2026-12-01에 015·017에서 확정됐다. 현재 상태는 위 표를 따른다.

> NSUAI-33 내부 추천 결과 검증 기반과 계약 제안 검토 부탁드립니다.
> 012/016/017의 canonicalText 책임, 전체 ACTIVE 후보 exact validation, raw cosine 순서,
> Top100/count, 반올림 없는 0~100 점수 전달과 Spring 저장 원칙은 유지합니다.
> 018은 Spring 결과 저장·행사 snapshot 정책으로 참고하며 AI 응답 field를 추가하지 않았습니다.
> 확정이 필요한 항목은 musicId/audioRevision wire type·범위, 입력 후보 최대치와 자원 제한,
> 빈 입력·중복의 HTTP 정책, details schema/nullability/생략, 고정 transformation/calibration,
> resultVersion 형식·불변 의미 mapping·발급·registry, invalid 후보 외부 진단과 오류 code/status/retryable,
> requestId 누락 규칙, 인증/timeout/동시성/snapshot 경계입니다.
> Spring 사용자 503/504는 AI 오류 매핑과 별도이며 mappingVersion은 AI 입력이 아닙니다.
> Spring의 MAPPING_VERSION=1 / VERIFIED_MAPPING_VERSION=0은 2026-11-29 조회 commit 1718a4f 기준 미검증(NSU-159 Todo)입니다.
> Sigmoid와 1dp 결과는 실험이며 production 채택 또는 전달 반올림 근거로 사용하지 않습니다.
> JSON 예시는 Proposed이며 HTTP 구현과 resultVersion 발급은 보류 상태입니다.
