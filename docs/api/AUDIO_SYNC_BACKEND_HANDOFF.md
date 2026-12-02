# 백엔드 전달용 Audio 동기 연동 계약

> **2026-12-01 갱신 — 내용의 상태를 다음과 같이 구분한다.**
>
> - **합의:** `musicId`와 `audioRevision`은 Accepted [015](https://linear.app/nsu-capstone/document/015-audiorevision-타입이름증가-규칙과-musicid-타입-75e01dadc3f4)를 따른다. Audio 등록·상태·삭제는 [019](https://linear.app/nsu-capstone/document/019-audio-embedding-등록상태-조회논리-삭제-api-8428a04cba48), ACTIVE 통지와 이전 revision 정리는 [020](https://linear.app/nsu-capstone/document/020-active-전환-통지와-이전-revision-정리-600c19112960), Health는 [021](https://linear.app/nsu-capstone/document/021-ai-서버-health와-readiness-e447c70d8054)에서 협의한다. 세 문서는 Proposed이며 각 문서의 "기존 합의 원칙"만 합의된 내용이다. 021의 Readiness 모델 준비 확인과 Liveness 유지는 "1-1"에 있다. 이 방향은 양측 의견이 일치했지만 공식적인 최종 합의는 확인되지 않았다. 세부 조건은 협의 중이며 Accepted 계약이 아니다.
> - **Backend 제안:** 019~021의 "Backend 신규 제안"은 AI 측 동의를 기다리고 있다. 임시값은 구현 기준이 아니므로 여기에 옮기지 않는다.
> - **예전 AI 제안:** 이 문서의 경로·필드·오류·조회 방식 가운데 위 합의에 포함되지 않은 내용은 예전 AI 제안이며 계약이 아니다.
>
> 합의는 구현 완료를 뜻하지 않는다. 업무 HTTP API, ACTIVE 통지, 물리 정리는 구현하지 않았고 현재 Health 응답도 바꾸지 않았다.

> 현행 원본 버전 명칭은 `audioRevision`이며 과거 `source_version` 제안과 같은 개념이다. 별도 runtime 필드로 유지하지 않는다. 아래 과거 제안의 HTTP 경로·상태 흐름은 구현 완료를 뜻하지 않으며 최신 017의 계약과 구분한다. 내부 UUIDv7 PK는 Backend wire 필드가 아니다.

> 현행 추천 HTTP 계약은 [Accepted 017](https://linear.app/nsu-capstone/document/017-spring-canonical-검색-입력-기반-ai-recommend-server-요청응답-계약-f96a57425124)을 따른다. 012의 ranking 원칙과 016의 Spring canonical 입력 책임을 유지하며, 업무 HTTP 구현 완료를 뜻하지 않는다.


상태: **NSUAI-43 저장 identity·NSUAI-44 기존 revision 보존·NSUAI-45 attempt 안전 처리·NSUAI-30 후보 진단·NSUAI-31 내부 ranking 구현 완료. NSUAI-48은 진단과 ranking을 잇는 내부 `CandidateSearch`만 선행 구현. 업무 HTTP와 ACTIVE lifecycle은 후속 구현**.
기존 벡터 단일 교체안은 revision별 보관·ACTIVE 전환 확인 후 정리 방식으로 대체한다.
아래 처리 원칙과 미정인 API 세부 제안을 구분한다. 현재 CLI가 이 계약을 구현한 것은 아니다.

결정 배경·이유·서버별 책임의 현행 관리 위치는 [Linear 서버 협의](https://linear.app/nsu-capstone/document/000-server-agreements-목록-7e0bf3793fd3)이다.
[로컬 목록](../adr/server-agreements/readme.md)은 과거 기록이다. 이 문서는 Accepted 원칙과 상세 인터페이스 제안을 구분한다.
2026-10-07의 전체 결과 반환 제안은 당시 이력이다. 현행 정책은 Accepted 012에 따라 전체 통과 ACTIVE 후보 쌍을 입력으로 받고 최대 100곡을 반환하며, 입력 상한은 NSUAI-15 실측 후 정한다. 상세 내용은 [작업 기준](CLAP_RECOMMENDATION_DIRECTION.md)을 따른다.

## 1. 책임과 식별자

백엔드는 음악 Sample ID·아티스트 소유 관계·권한·원본 파일·ACTIVE revision을 관리한다.
AI는 임베딩·처리 상태·생성 조건을 관리한다. 개인정보를 벡터 테이블에 복제하지 않는다.
등록 음악에 행사 Request ID를 붙이지 않으며 검색 입력은 후보 음악으로 저장하지 않는다.

| 식별 정보 | 의미 |
| --- | --- |
| musicId / music_id | API/JSON은 musicId, DB는 music_id. AI 내부 저장은 text이며 1~200자·앞뒤 공백 금지 규칙 유지. 외부 형식과 API 경계 검사는 015를 따르며 검사는 미구현. 내부 저장 규칙과 별개 |
| audioRevision / audio_revision | API/JSON은 audioRevision, DB는 audio_revision. Backend가 발급하는 1 이상의 원본 Audio revision이며 AI는 발급·증가시키지 않음. JSON과 multipart의 표현은 015를 따름 |
| source_sha256 | 정확한 source 파일 bytes의 SHA-256. 전역 unique가 아니며 같은 music_id + audio_revision의 SHA 불일치는 conflict |
| generation_profile / generation_profile_sha256 | model·checkpoint·전처리·생성 조건 JSON과 결정적인 SHA-256. audioRevision과 독립이며 같은 revision에 여러 profile 보존 가능 |
| attempt_id | stale 재처리 시 이전 시도의 결과 반영을 막기 위한 처리 소유권 식별값 제안 |

모델 변경은 model_version·checkpoint revision, 전처리 변경은 preprocessing_version으로 관리한다.
모델 재생성 때문에 audioRevision을 증가시키지 않는다.
재사용 조건은 revision + SHA-256 + 생성 조건 일치다. 같은 파일도 생성 조건이 다르면 재생성한다.

## 2. 등록·교체·활성 전환

```text
Backend: v1 ACTIVE 유지, v2 원본 보관·PROCESSING 커밋
AI: v2 처리 기록 커밋 → 모델 실행 → 최신 요청·삭제·attempt 검사 → v2 ready 커밋
AI: v1 + v2 벡터 함께 보관 → 동기 완료 응답
Backend: v2가 여전히 최신인지 검사 → v2 ACTIVE, v1 INACTIVE를 한 트랜잭션으로 커밋
Backend: 커밋된 활성 전환 정보를 AI에 명시적으로 전달
AI: 전환 확인·유예/검색 재시도 정책에 따라 v1 벡터 정리
```

v2 ready는 백엔드 ACTIVE와 다르다. AI 생성 성공만으로 v1을 덮어쓰거나 삭제하지 않는다.
백엔드 전환 실패·응답 timeout·활성 확인 전달 실패에도 기존 ACTIVE 쌍의 벡터를 유지한다.
새 생성 실패 시 기존 ACTIVE를 유지한다. 최초 등록 실패에는 기존 ACTIVE가 없다.
원본 보관과 두 DB의 처리는 분산 트랜잭션이며 Spring @Transactional로 AI 작업이 묶이지 않는다.

저장 identity는 NSUAI-43에서 이미 구현했다. `audio_sources`의 PK는 `(music_id, audio_revision)`, UNIQUE는 `(music_id, audio_revision, source_sha256)`이다.
`audio_embeddings`는 내부 UUIDv7 PK와 `(music_id, audio_revision, generation_profile_sha256)` UNIQUE를 가지며, source의 세 컬럼을 복합 FK로 참조한다.
원본 revision과 generation 저장 모델의 근거는 [ADR-0010](../adr/ADR-0010-audio-revision-and-embedding-generation-identity.md)이다. NSUAI-44는 기존 revision 보존을 검증했고 NSUAI-45는 attempt 획득·인수·완료의 원자성을 구현했다. NSUAI-47 선행 구현은 정확한 profile의 내부 상태를 단일 SELECT snapshot에서 조회한다. NSUAI-46은 내부 삭제 경계·fencing·deleted 조회를 구현했다. HTTP 등록·조회·삭제와 이전 revision 물리 정리는 후속 범위다.
모델 실행은 DB 트랜잭션 밖에서 수행하고, 최신 revision·삭제·attempt 재검증과 결과 저장은 같은 트랜잭션에서 수행한다.
이미 저장된 이전 ACTIVE 벡터는 신규 생성 요청이 더 최신이라는 이유만으로 검색에서 제외하지 않는다.

## 3. 활성 확인·이전 revision 정리·음악 삭제

**이전 revision 정리와 음악 자체 삭제는 서로 다른 작업이다.**

- 이전 revision 정리는 백엔드 ACTIVE 전환 커밋 확인 후 해당 이전 벡터만 제거한다. 음악 삭제 기록을 만들지 않는다.
- 활성 확인·정리 요청에는 전환된 revision을 명시하고 오래된 요청이 최신 벡터를 지우지 않도록 검사한다.
- 활성 확인·정리 실패는 재요청 가능해야 한다. 확인되지 않은 기존 벡터는 조기 삭제하지 않는다.
- 전환 전에 시작한 검색이 v1 후보를 보낼 수 있으므로 정리 유예 또는 revision 불일치 재검색 정책이 필요하다.
- 음악 자체 삭제는 삭제 revision을 기록하고 해당 음악 벡터를 검색에서 제거한다. 삭제 기록은 유지해 과거 시도의 재등록을 막는다.
- 같은 삭제 요청은 중복 반영하지 않고 오래된 삭제 요청은 최신 revision을 제거하지 못하도록 한다.

활성 확인/정리 엔드포인트·확인 데이터·유예 기간·검색 재시도 규칙은 아직 미정이며 [020](https://linear.app/nsu-capstone/document/020-active-전환-통지와-이전-revision-정리-600c19112960)(Proposed)에서 협의한다.
이미 시작한 검색까지 항상 성공한다는 보장은 이 세부 정책을 구현·검증한 후 판단한다.

## 4. 상태·timeout·stale 재처리

AI GET은 대상 music_id + audioRevision의 processing / ready / failed / deleted를 반환한다.
동일 revision의 모델 재생성도 구분할 수 있도록 응답에 생성 조건 식별값을 포함하는 방향으로 설계한다.
ready는 특정 생성 조건의 벡터 저장 완료다. 벡터·로컬 경로·비밀값은 상태 응답에 포함하지 않는다.

| timeout 이후 상태 | 백엔드 처리 |
| --- | --- |
| ready | 최신 요청 확인 후 ACTIVE 전환 복구, AI 활성 확인 전달 |
| processing·유효기간 내 | 즉시 중복 실행하지 않고 상태 재조회 |
| processing·stale | 동일 revision·SHA-256으로 제한적 재처리 |
| failed | 입력 오류와 일시적 오류 구분 후 수정 또는 제한적 재처리 |
| deleted | 과거 생성 요청 재전송 금지 |

processing 기록은 모델 실행 전에 짧은 트랜잭션으로 커밋한다. 모델 실행 동안 DB 잠금을 유지하지 않는다.
stale 재처리는 새 attempt 소유권을 부여하고 과거 시도의 뒤늦은 완료·실패 기록을 차단한다.
실패·삭제·최신 revision 검사도 최종 저장 시 수행한다.
stale 임계 시간·상태 조회 간격·재시도 횟수는 측정 후 확정한다. stale=true 필드 표현은 AI 제안이다.

## 5. 검색과 최종 추천 책임

Spring은 ACTIVE `(musicId, audioRevision)` pair를 먼저 수집하고 Eligibility로 필터링한 뒤 최종 통과 pair를 AI에 전달한다. Eligibility가 ACTIVE revision을 확정하지 않는다.
AI는 두 값이 모두 일치하고 생성 조건이 호환되는 벡터만 **유사도 계산·정렬 전에** 검색 후보로 제한한다.
ID 집합과 revision 집합을 각각 비교하면 잘못된 쌍이 포함될 수 있으므로 쌍 자체를 검사한다.
AI는 요청 revision이 없거나 사용할 수 없어도 같은 musicId의 다른 audioRevision으로 대체하지 않는다. 현재 검색 조건과 비호환인 generation profile로 fallback하거나 검증에서 선택한 embedding identity를 다른 profile/row로 임의 대체하지 않는다.

NSUAI-30은 모든 입력 후보의 상태를 진단한다. 전체 요청 성공/실패는 NSUAI-48 orchestration의 책임이며, 하나라도 정상 진단이 아니면 NSUAI-31 ranking을 호출하지 않고 전체 요청을 실패시킨다. invalid 후보만 제외한 정상 부분 응답은 허용하지 않는다.
100개 중 3개 invalid일 때 97개 정상 반환, 500개 중 3개 invalid일 때 나머지의 Top100 정상 반환 모두 금지한다.
성공 응답 수는 `min(전달 후보 pair 수, 100)`이다. 검증과 ranking 사이 변경으로 partial success가 생기지 않도록 내부 `CandidateSearch`는 하나의 REPEATABLE READ, READ ONLY 트랜잭션에서 두 조회를 실행한다. snapshot은 첫 후보 검증 SQL에서 생긴다. 그 뒤 commit된 삭제는 진행 중인 요청의 결과에 포함될 수 있으므로, Spring은 012 §5.2에 따라 AI 응답을 받은 뒤 삭제 여부와 ACTIVE revision을 확인해 해당 곡을 제외하고 순위를 다시 매긴다. Spring을 포함한 전체 흐름은 아직 검증되지 않았다.
AI 후보 오류의 HTTP status/code·retryable 값·invalid pair 및 reason의 외부 schema는 TBD다. Spring 사용자 응답의 `503 RECOMMENDATION_UNAVAILABLE`을 AI 내부 오류 mapping으로 간주하지 않는다.
내부 primitive는 빈 후보에 빈 목록을 반환하지만 HTTP 빈 후보 정책은 017의 TBD로 유지한다. 후보 제한을 생략하거나 전체 DB 검색으로 fallback하지 않는다.
Spring의 호출 중 ACTIVE 변경 등 사후 재검증은 AI 응답 자체의 후보 범위·개수 검사 이후 수행하는 책임과 구분한다.

현행 추천 요청의 후보 field 이름은 017을 따른다. 아래 `musicId`는 구조만 보여 주는 예시로 015의 형식에 맞지 않는다. 실제 형식은 015와 [OpenAPI](openapi.yaml)를 따른다. multipart 후보 전달은 과거 제안이다.

```json
[
  {"musicId": "music-example-001", "audioRevision": 1},
  {"musicId": "music-example-002", "audioRevision": 3}
]
```

기존 CLI Top5는 Audio 연동 확인용이다. Accepted 012에 따라 Spring은 통과한 모든 ACTIVE 후보 쌍을 AI에 전달하고, AI는 raw cosine 순위로 최대 100곡을 반환한다. 입력 후보 최대치는 NSUAI-15에서 성능·메모리·동시성 실측 후 결정하며 결과 반환 상한 100곡과 구분한다. Spring은 응답 순서를 재정렬하지 않는다.
AI의 raw cosine 순위는 AI 측에서 검증한다. Spring은 rank/order 연속성, 중복, 후보 범위, 결과 개수, 0~100 점수 유효성 및 표시 점수의 단조성을 확인하며 raw cosine은 Spring 계약에 포함하지 않는다.
AI 추천 결과의 API field는 017의 musicId·audioRevision·rank·resultVersion을 따른다. 2026-12-01에 확정된 형식은 015·017과 [OpenAPI](openapi.yaml)에 있고, 나머지 TBD는 그대로 남긴다. 외부 `resultVersion`은 하나이며 AI 내부 model/checkpoint, Embedding generation/preprocessing, transformation/calibration 및 상세 분석 정보와 구분한다. 검색 입력 의미와 predefined mapping은 Spring 책임이다.
005의 retrieval 50~100/Backend Top10, 009의 의미/BPM/Rhythm 평균 음악 순위, 008의 별도 AI Explanation API 호출은 Accepted 012의 범위로 대체됐다. BPM/Rhythm 측정과 요청 비교는 순위에 반영하지 않는 상세 정보다.
점수는 후보 독립 고정 0~100 음악 유사도이며 확률·적합 가능성이 아니다. 구체 변환/calibration은 NSUAI-12에서 정한다. 장애/timeout은 Accepted 010을 따른다.
**Reliability는 최종 추천 순위에 반영하지 않는다.** Risk Signal과 함께 별도 결과 정보로 표시한다.
현재 표시 점수는 음악 간 유사도이며 종합 적합도나 신뢰 확률이 아니다.

## 6. 내부 API·파일 전달 제안

> 이 절은 예전 AI 제안이다. 등록 경로, multipart 전달, 신규 저장과 재사용의 성공 status는 2026-12-01에 합의됐다(019의 "기존 합의 원칙"). 세부 요청·응답 형식, 오류, 상태 조회, 삭제 API의 형식은 확정되지 않았다. 추천 API는 017을 따른다.

요청은 완료 또는 실패까지 기다리는 동기 방식이다. 큐·worker·202 작업 접수 방식으로 바꾸지 않는다.
파일 직접 전달(multipart)은 초기 연동 권장안이며 인증·파일 상한·세부 DTO는 추가 검토한다.
백엔드가 원본을 보관하고 AI는 관리되는 임시 파일을 성공·실패 후 정리하는 안이다. 업로드 파일 처리는 구현하지 않았으며 정리 주체와 장애 후 처리는 아래 C10에서 다룬다.
사용자가 임의 서버 경로·URL을 지정하도록 허용하지 않는다.

| API 제안 | 목적 |
| --- | --- |
| PUT /internal/v1/audio-embeddings/{music_id} | 파일·audioRevision·source_sha256 전달, revision별 생성·저장 |
| GET /internal/v1/audio-embeddings/{music_id}?audioRevision=2 | 특정 revision 처리 상태 확인 |
| POST /internal/v1/recommendations/search | 017의 현행 계약. canonicalText와 최종 후보 pair 전달, 전체 후보 검증 성공 후 raw cosine 상위 최대 100곡 반환. HTTP 구현은 후속 범위 |
| DELETE /internal/v1/audio-embeddings/{music_id}?audioRevision=3 | 음악 자체 삭제와 삭제 기록 유지 |
| 활성 전환 확인·이전 revision 정리 | 신규 계약 필요. 위 음악 삭제 API를 재사용하지 않음 |

신규 저장과 동일 결과 재사용의 성공 status는 019의 합의 원칙을 따른다. DB 커밋 이후 응답하는 것은 예전 AI 제안이다.
오래된 요청·해시 충돌·유효한 processing 중복 요청은 구분 가능한 409를 제안한다.
해시/디코딩 입력 오류·용량 제한·일시적 장애·예상치 못한 장애를 각각 구분한다.
오류 응답에 비밀번호·DB 접속 문자열·원본 스택을 포함하지 않는다.
서비스 인증은 전용 토큰과 HTTPS/사설망을 권장하되 공급 방식과 오류 스키마는 검토가 필요하다.

## 7. 구현 순서와 이슈

1. NSUAI-43: revision/source/profile 저장 identity와 정확 조회 완료. 처리 상태·시도 소유권은 NSUAI-45, 내부 삭제 기록은 NSUAI-46에서 구현했다. 외부 lifecycle 연동은 후속 범위
2. NSUAI-44/45/46: ACTIVE 확인·기존 revision 보존·재시도·음악 삭제·이전 revision 정리
3. NSUAI-30 진단·NSUAI-31 ranking은 완료. NSUAI-48은 내부 `CandidateSearch`의 전체 성공/실패 제어를 선행 구현했고, 동기 업무 API는 후속 범위
4. 동시 갱신/삭제·stale·timeout·전환 확인 실패·검색 중 정리 테스트
5. 실제 등록→v2 ready→ACTIVE 커밋 확인→검색→v1 정리→음악 삭제 통합 검증

기존 `0001_audio_embeddings.sql` 체크섬은 유지하고 추가 마이그레이션으로 변경한다.
기존 row의 revision은 추정 backfill하지 않는다. 0003은 Backend revision 매핑이 없는 기존 Audio row가 있으면 안전하게 차단하며 데이터를 삭제하지 않는다.
현재 저장소는 동일 music_id의 여러 revision과 동일 revision의 여러 generation profile을 보존한다. 업무 HTTP·ACTIVE lifecycle이 완료됐다는 뜻은 아니다.
Text Embedding 생성·저장 기반(NSUAI-41·42)은 구현됐지만 Spring predefined mapping, canonical input 업무 API 연동은 후속 작업이다. Spring은 UI/요청 값을 검증하고 사전 정의 mapping으로 canonical 의미를 만든다. AI는 전달된 canonical text를 Text Embedding에 사용하며 OPUS-MT/M2M100/Qwen/LLM으로 번역하거나 의미를 재해석하지 않는다. BPM/Rhythm은 측정값과 요청 비교 상세 정보로 다루며 0~100 순위 점수가 아니다. Spring의 추천 이유 템플릿과 미래 LLM 가능성은 별도 범위이며 [설명 계약 문서](RECOMMENDATION_EXPLANATION_CONTRACT.md)를 참조한다.

2026-10-04 Linear NSUAI-25·26·27, NSU-63과 연결 GitHub AI #18·19·20, Backend #68에 이 기준을 반영했다.
기존 단일 벡터 교체안은 더 이상 현재 구현 목표로 사용하지 않는다.

## 변경 이력 — 현행 목표와 이전 계약의 차이

과거 구현 기준에는 "현재 구현은 음악 ID당 벡터 하나의 최초 저장/동일 결과 재사용" 및 `POST /internal/v1/audio-search`·multipart 후보 전달 제안이 있었다. 이는 NSUAI-43/30/31 및 017 이전 이력으로 보존하며 현행 저장·추천 계약이 아니다.

2026-10-04의 retrieval 50~100 → Backend Ranker Top10과 아티스트 집계 계획은 당시 기록이다.
2026-10-07 제안 방향은 2026-10-10 Accepted 서버 협의 012에 따라 동기화했다. 결과 최대 100곡, 모든 ACTIVE 후보 쌍 전달, raw cosine 순위 유지, Spring의 순서 재정렬 금지, Spring 템플릿 설명을 반영했다. API 구현은 별도 상태다.

## NSUAI-47 선행 구현과 Audio API 검토안

현재 내부 조회는 `AudioProcessingRepository.get_status(connection, music_id, audio_revision, profile_sha256)`다. 필수 profile SHA를 생략하거나 다른 profile/revision으로 대체하지 않는다. 하나의 SELECT로 source·embedding·현재 processing 또는 가장 최근 종료 attempt를 읽는다. 쓰기·소유권 획득·모델 로딩·추론은 발생하지 않는다. 없는 revision/profile에는 내부적으로 `None`을 반환한다. 이 값의 HTTP 표현은 아래 제안에 대한 협의 대상이다.

정확한 embedding이 있으면 ready이며 attempt가 없는 기존 embedding도 조회한다. 과거 failed 이력을 ready의 실패 사유로 표시하지 않는다. embedding이 없으면 현재 processing을 우선하며 processing이 없을 때 가장 최근 종료 attempt의 failed를 읽는다. ready attempt만 남고 embedding이 없으면 `ready_embedding_missing` 오류로 일관성 문제를 알린다. 결과는 identity·상태·관련 attempt의 시각·분류된 사유만 담으며 vector·metadata·로컬 경로·접속 정보를 담지 않는다. failure reason은 저장 경로에서 사용하는 분류 코드만 허용하고 그 밖의 값은 `unclassified_failure`로 표시한다.

아래 문서는 예전 AI 측 **Proposed 초안**이다. 2026-12-01부터 이 주제는 [019](https://linear.app/nsu-capstone/document/019-audio-embedding-등록상태-조회논리-삭제-api-8428a04cba48)에서 협의한다. HTTP route·schema는 구현하지 않았다. 기존 Accepted 결정의 지위는 유지하며 제안에 대한 양 서버 확인 후 별도 HTTP 구현을 진행한다.

### 서버 협의 문서 초안

제목은 `Audio Embedding 동기 등록 및 정확한 revision/profile 상태 조회 계약`을 제안한다. 상태는 Proposed다.

확정 근거는 서버 협의 001~004의 identity·revision 보존·AI ready와 Backend ACTIVE 분리·동기 처리·timeout 후 상태 확인 원칙이다. 초안을 작성할 때 Proposed였던 015는 2026-12-01에 전체가 Accepted됐으며 musicId 형식도 확정됐다. 013의 MP3/M4A(AAC)·10MB는 검증 및 최종 동의 전 제안이다. 업로드 길이 56~60초는 별도 합의와 현재 구현 기준이다.

### 요청 제안

> 아래 표와 예시는 예전 AI 제안이다. ID와 revision의 표현은 015, 등록 경로와 multipart 전달은 019의 합의 원칙을 따른다. 나머지 세부 항목은 확정되지 않았다. 이후 예시의 `music-example-001`은 015의 형식에 맞지 않는 구조 설명용 값이다.

| 항목 | Proposed 검토안 |
| --- | --- |
| 등록 | `PUT /internal/v1/audio-embeddings/{musicId}` |
| 상태 조회 | `GET /internal/v1/audio-embeddings/{musicId}?audioRevision=2&generationProfileSha256=<sha>` |
| 추적 Header | `X-Request-Id` 문자열을 가능한 경우 응답·로그에 유지. 누락 시 생성 여부는 결정 필요 |
| 인증 Header | `Authorization: Bearer <service-token>`을 후보로 검토. 실제 인증·회전·공급 정책은 보안 협의 필요 |
| 등록 Content-Type | `multipart/form-data` |
| 파일 part | `audio`에 실제 파일 bytes. 서버 경로나 임의 URL은 입력받지 않는 안 |
| revision part | `audioRevision`의 multipart·JSON 표현은 015에서 확정. multipart 수신 후 정수로 검증하는 처리는 미구현 |
| source part | `sourceSha256`에 소문자 64자리 hex. AI가 받은 bytes의 SHA-256과 일치하는지 검사 |
| 생성 profile | AI가 검증된 설정에서 구성. 등록 요청의 임의 모델/profile 지정은 허용하지 않는 안. 응답의 `generationProfileSha256`을 이후 조회에 사용 |
| musicId | 형식과 API 경계 검사는 015에서 확정. 검사는 미구현 |

파일 형식은 MP3/M4A(AAC)와 10MB 상한을 013의 제안으로 함께 검토한다. 확장자만 검사하지 않고 실제 내용·codec·decode를 확인해야 한다. 실제 Docker decoder와 모델 검증 전 지원 완료로 표현하지 않는다. 크기 산정의 decimal MB/MiB 및 multipart overhead 포함 여부도 결정해야 한다. 길이는 56~60초이고 분석은 처음 56초다.

등록 입력 예시는 다음과 같다. `audioRevision`의 이름과 표현은 015를 따르며, 파일과 SHA의 part 이름·표현은 Proposed다.

```text
PUT /internal/v1/audio-embeddings/music-example-001
Content-Type: multipart/form-data; boundary=<boundary>
X-Request-Id: audio-request-example
Authorization: Bearer <service-token>

audioRevision = "2"
sourceSha256 = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
audio = <actual file bytes>
```

### 성공·상태 응답 제안

새 결과 저장과 기존 결과 재사용의 성공 status는 019의 합의 원칙을 따른다. 모두 DB 커밋 후 응답하는 안이며 응답 본문은 확정되지 않았다. 다음 JSON은 외부 계약 검토용이며 내부 dataclass를 그대로 직렬화하는 정책이 아니다. 내부 embedding UUID와 attempt UUID의 외부 노출은 제외하는 안이다.

```json
{
  "musicId": "music-example-001",
  "audioRevision": 2,
  "sourceSha256": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "generationProfileSha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "state": "ready",
  "reused": false
}
```

재사용 응답은 같은 identity와 `state: "ready"`, `reused: true`를 반환하는 안이다. `reused`는 등록 응답에서만 사용한다.

상태 GET의 processing 응답 예시는 다음과 같다. timestamp는 UTC RFC3339 문자열을 제안한다.

```json
{
  "musicId": "music-example-001",
  "audioRevision": 2,
  "generationProfileSha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "state": "processing",
  "startedAt": "2026-11-29T01:00:00Z",
  "finishedAt": null,
  "failure": null
}
```

ready는 해당 identity의 실제 embedding 저장 완료다. 기존 데이터에 attempt가 없으면 시각을 추정하지 않고 null로 반환하는 안이다. Backend ACTIVE 여부는 이 응답으로 발급하거나 추정하지 않는다.

```json
{
  "musicId": "music-example-001",
  "audioRevision": 2,
  "generationProfileSha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "state": "failed",
  "startedAt": "2026-11-29T01:00:00Z",
  "finishedAt": "2026-11-29T01:00:10Z",
  "failure": {"kind": "transient", "reason": "audio_storage_failed"}
}
```

**현재 구현과 제안의 차이(2026-12-01):** 내부 상태 조회에는 profile SHA가 필수다. 반면 Backend는 019에서 HTTP 조회 때 생략할 수 있게 하고, 생략하면 profile별 목록을 반환하자고 제안했다. AI 측은 아직 동의하지 않았으며 HTTP 조회 방식은 정해지지 않았다. 아래 문단은 예전 AI 제안이다.

GET에는 profile SHA를 필수로 하여 여러 profile 중 하나를 임의 선택하지 않는 안을 권장한다. 없는 revision/profile은 404를 제안하고, profile 생략은 400을 제안한다. profile 목록 조회가 필요하면 별도 목록 계약을 정한다. 조회를 위해 모델을 로딩하지 않는다. timeout으로 등록 응답의 profile SHA를 받지 못한 경우가 남으므로, **profile 식별값을 사전에 공유할 방식 또는 별도 조회 방식**을 Backend와 결정해야 한다. 임의 최신 profile 선택으로 해결하지 않는다.

### 오류 응답 제안

> 아래 표와 예시는 예전 AI 제안이다. Backend의 오류 제안과 남은 쟁점(C9)은 019에서 확인한다. `musicId` 형식 오류의 status는 015가 정하므로 아래 표의 "잘못된 ID"에 있는 400을 적용하지 않는다. 오류 본문과 code는 아직 정하지 않았다.

| 상황 | Proposed HTTP / code | 검토할 동작 |
| --- | --- | --- |
| 잘못된 ID·revision·profile·multipart | 400 / `INVALID_AUDIO_REQUEST` | 입력 수정 후 요청 |
| 전달 SHA와 실제 bytes 불일치 | 422 / `SOURCE_SHA_MISMATCH` | 동일 잘못된 요청 자동 재시도 금지 |
| 같은 revision의 다른 SHA | 409 / `REVISION_SOURCE_CONFLICT` | 기존 원본 보존 |
| 유효한 processing 중복 요청 | 409 / `AUDIO_PROCESSING` | 상태 조회 |
| decode·duration 등 입력 오류 | 422 / `INVALID_AUDIO_INPUT` | 입력 수정 |
| 모델 생성 실패 | 503 / `AUDIO_GENERATION_FAILED` | 상태 확인 후 제한적 재시도 협의 |
| DB 저장 실패 | 503 / `AUDIO_STORAGE_FAILED` | commit 불확실성 고려해 상태 확인 |
| ready·embedding 불일치 | 500 / `AUDIO_STATE_INCONSISTENT` | 운영 진단, 정상 ready 응답 금지 |
| 삭제된 revision 재요청 | 409 / `AUDIO_DELETED` | 46 tombstone 구현·계약 이후 적용 |

```json
{
  "code": "REVISION_SOURCE_CONFLICT",
  "requestId": "audio-request-example",
  "message": "The revision is associated with a different source."
}
```

각 code·message·retryable 필드 채택·HTTP 매핑은 새 제안이며 Accepted 오류 계약으로 표현하지 않는다. 서버 협의 010의 Spring 사용자 응답 503/504는 Audio 내부 오류 매핑을 자동 확정하지 않는다. 원문 exception·stack·DB DSN·파일 경로·인증값을 반환하지 않는다.

### timeout·인증·파일 정리·삭제 연동

등록은 동기 실행하며 접수만 성공한 202로 바꾸지 않는 기존 원칙을 따른다. timeout 이후 동일 identity의 상태를 먼저 확인하고 ready면 결과를 재사용한다. processing이면 즉시 중복 추론하지 않는다. stale timeout·polling 간격·재시도 횟수는 미확정이며 운영 자동 인수 기본값을 두지 않는다. 외부 클라이언트가 임의 stale cutoff를 지정하도록 노출하지 않는 안이다.

**현재 상태와 미확정 문제(C10, 019):** HTTP 업로드 처리는 구현하지 않았다. 현재 생성·저장 경로는 원본을 따로 복사해 영구 보관하지 않지만 전달받은 원본을 삭제하지도 않는다. 분석용 임시 WAV는 정상 종료나 오류 때 정리하지만, 프로세스가 강제 종료되면 남을 수 있다. DB metadata에는 `source_path`가 저장되고 오류 메시지에도 경로가 들어간다. 파일 정리 주체, 장애 후 정리, 기존 경로 데이터의 처리는 아직 정하지 않았다. 아래 문단은 예전 AI 제안이다.

AI는 관리되는 임시 디렉터리에 파일을 저장하고 성공·실패·연결 종료 후 finally에서 정리하는 안이다. 연결 종료가 작업 취소를 의미하는지, 프로세스 중단 시 orphan 파일 정리와 업로드 중단 처리, 최대 동시 요청·시간·용량은 추가 결정해야 한다. 원본 보존은 Backend 책임이다. 서비스 토큰·TLS·사설망 정책은 운영 보안 협의 후 구현한다.

NSUAI-46 내부 기반은 tombstone과 삭제 경계 비교·진행 중 attempt fencing을 구현하고 get_status에서 deleted를 반환한다. 이 절의 외부 deleted 응답 및 HTTP 계약은 후속 협의 대상이다. 이전 revision 정리와 음악 삭제를 구분하고, Backend의 ACTIVE 전환 커밋 확인·유예·재검색 조건 확정 전 기존 벡터를 제거하지 않는다.

### Backend 검토 선택 사항

아래는 예전 검토 목록이다. 1번 중 PUT 경로와 multipart 전달은 019의 합의 원칙으로, 2번은 015로 정해졌다(2026-12-01). 나머지는 019·020에서 협의하며, 인증은 019~021의 확정 범위에 없다.

1. PUT/GET 경로와 camelCase 필드, multipart 전달 방식을 채택할지 확인한다.
2. musicId의 UUIDv7 제약과 audioRevision wire 표현을 확정한다.
3. 013의 codec 검증·크기 제한과 지원 범위를 확인한다.
4. profile SHA 사전 공유 또는 timeout 후 발견 방법을 정한다.
5. 오류 code·status·누락 identity·여러 profile·인증 누락 응답을 확정한다.
6. timeout·polling·stale·인증·자원 제한과 임시 파일 복구 정책은 실측 및 보안 검토 후 정한다.
7. 46의 deleted와 이전 revision 정리 API를 별도로 검토한다.

### Slack 공유용 협의 요청 초안

> NSUAI-43~45의 revision/source/profile 저장과 attempt 안전 처리를 바탕으로 Audio 등록·상태 조회 API 검토안을 준비했습니다. 현재 NSUAI-47 선행 범위는 읽기 전용 내부 상태 조회이며 HTTP는 구현 전입니다. PUT multipart 등록과 musicId+audioRevision+profile SHA GET 조회, 신규/재사용 응답, 오류 예시를 `docs/api/AUDIO_SYNC_BACKEND_HANDOFF.md`에 정리했습니다. Backend에서 경로·필드·타입·파일 전달·오류 매핑을 검토 부탁드립니다. 특히 등록 timeout으로 profile SHA 응답을 받지 못한 경우의 조회 식별 방식, 013의 실제 codec 지원·크기 제한, 46의 deleted 연결을 함께 결정해야 합니다. timeout/stale 수치와 인증 정책은 아직 제안 확정 범위에 넣지 않았습니다. 검토안은 Proposed이며 동의된 항목을 기록한 뒤 HTTP 구현으로 이어가겠습니다.

위 초안은 당시 작성한 그대로 보존하며, 이 초안의 Linear 등록과 Slack 전송은 수행하지 않았다. 현재 협의 상태는 019를 따른다. NSUAI-47 전체 AC는 외부 HTTP 구현과 검증까지 남아 있다.

## NSUAI-46 내부 논리 삭제 기반

`AudioLifecycleRepository.delete_through(connection, music_id, d)`는 Backend에서 명시적으로 전달받은 내부 경계 d 이하를 논리 차단한다. 경계는 단조 증가하며 같은 요청과 오래된 요청은 경계·삭제 시각을 변경하지 않는다. source나 embedding이 없어도 삭제 기록을 유지한다. d보다 높은 revision과 다른 음악은 해당 경계의 영향을 받지 않는다. 이 내부 primitive의 범위를 외부 revision 발급이나 음악 재등록 허용 정책으로 확정하지 않는다.

0005 additive migration은 음악별 `audio_lifecycle` guard를 추가한다. 기존 0001~0004와 source·embedding·attempt 이력은 보존한다. 벡터 물리 삭제나 이전 revision 정리를 수행하지 않는다.

모든 Repository Audio 변경은 guard INSERT ON CONFLICT와 row lock으로 최초 생성부터 직렬화한다. 잠금 순서는 lifecycle guard → source → attempt → embedding이다. complete가 save를 호출할 때는 같은 트랜잭션에서 이미 확보한 guard를 재확인하며 새 guard를 뒤늦게 기다리지 않는다. 추론 중에는 DB 연결·잠금을 유지하지 않는다. 명시적인 savepoint는 최초 DB 작업에서도 외부 트랜잭션을 commit하지 않으며, 예외를 호출자가 잡고 commit해도 부분 guard·상태·벡터 변경을 취소한다. 높은 격리 수준의 serialization failure는 호출자에게 전달하며 자동 재시도하지 않는다.

정확 조회·후보 호환성·ranking·Audio 검색·Text→Audio 검색은 삭제 경계를 적용한다. 삭제 후보는 내부 DELETED 진단이며 정상 후보만 골라 정상 부분 결과를 반환할 수 없다. ranking은 요청 identity 전체와 eligible 수를 한 SQL에서 대조해 **그 SQL의 snapshot에서 보이는** 삭제·소실을 거절한다. 내부 `CandidateSearch`는 REPEATABLE READ를 사용하고 모든 후보 진단이 성공한 경우에만 ranking을 호출한다. 따라서 ranking도 첫 후보 검증 SQL의 snapshot을 사용하며, 그 뒤 commit된 삭제·소실은 진행 중인 요청에서 보이지 않는다. 이 변경에 대한 응답 후 확인은 위 5절의 Spring 책임이다.

get_status는 단일 SELECT에서 tombstone을 먼저 판정한다. 삭제 대상은 이전 ready·processing·failed보다 deleted를 우선하며 과거 attempt·실패 사유를 노출하지 않는다. source가 없는 경우 SHA와 처리 시작·종료 시각은 null이다. 이력 보존은 삭제 attempt 재사용을 허용하지 않는다. 조회는 읽기 전용이며 모델·attempt 생성과 저장을 유발하지 않는다.

삭제 commit 이후 시작한 새 snapshot에서는 대상이 제외된다. 삭제 전에 시작한 snapshot의 모든 응답을 취소하는 보장은 제공하지 않는다. 외부 삭제 HTTP, Backend ACTIVE 확인 자료, 유예 기간·검색 재시도, 운영 timeout·stale 수치는 협의가 남아 있다. 기존 ACTIVE는 음악 삭제 경계에 명시적으로 포함된 경우에만 차단하며 신규 생성만으로 제거하지 않는다.

보호 범위는 Repository를 사용하는 업무 경로다. DB PK/CHECK와 row lock은 구조·동시성을 보장하지만, 관리자나 직접 SQL 사용자의 guard 우회 쓰기·조회 또는 경계 수정까지 막는 trigger/RLS는 이번 범위에 없다. 검증 도구의 직접 SQL은 격리 fixture·물리 보존 evidence용이며 서비스 계약 경로가 아니다. 운영 DB migration 적용은 별도 승인 대상이다.
