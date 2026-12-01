# 현재 AI 작업 기준: 음악 유사도 기반 추천

## 상태와 출처

2026-10-10 현재 서버 간 계약 기준은 [Accepted 012](https://linear.app/nsu-capstone/document/012-clap-음악-유사도-기반-곡-추천-흐름-c7c809f92cba)다. 이 상태는 정책 합의를 뜻하며 AI 업무 API 및 추천 흐름의 구현 완료를 뜻하지 않는다.

2026-12-01 현재는 012와 함께 다음 Accepted 협의를 따른다. 모두 합의 상태이며 구현 완료를 뜻하지 않는다.

- [015](https://linear.app/nsu-capstone/document/015-audiorevision-타입이름증가-규칙과-musicid-타입-75e01dadc3f4): `musicId`와 `audioRevision`
- [016](https://linear.app/nsu-capstone/document/016-spring-canonical-검색-입력-생성-및-ai-입력-책임-분리-29ac49c33ada): Spring의 검색 입력 생성 책임. 012의 검색 입력 생성과 AI 의미 해석 책임을 대체
- [017](https://linear.app/nsu-capstone/document/017-spring-canonical-검색-입력-기반-ai-recommend-server-요청응답-계약-f96a57425124): 추천 요청·응답 계약. HTTP 형식은 [OpenAPI](openapi.yaml)에 있으며 "추가 협의 중(현재 계약 아님)"은 계약이 아님
- [018](https://linear.app/nsu-capstone/document/018-016-이후-추천-결과-저장-항목과-행사-snapshot-정리-5fbe9ec72fa5): Spring 내부의 결과 저장, 추천 이유 재료, 행사 snapshot. 012·014의 해당 부분을 대체하며 AI 요청·응답 형식은 바꾸지 않음

서버 간 정책은 [Linear 서버 협의 목록](https://linear.app/nsu-capstone/document/000-server-agreements-목록-7e0bf3793fd3)의 **Accepted** 문서를, 용어는 [Linear 용어집](https://linear.app/nsu-capstone/document/용어집-context-475370673105)을 먼저 확인합니다.
012는 raw cosine 순위와 후보 독립 고정 0~100 음악 유사도 변환을 정하고, AI가 최대 100곡을 반환한다. Spring은 AI가 정한 순서를 재정렬하지 않고 구조적 응답 조건을 확인한다. 012의 합의 상태와 미구현된 서비스 흐름은 구분한다.
012가 005의 retrieval 50~100/Backend Top10, 008의 별도 AI Explanation API 호출, 009의 의미/BPM/Rhythm 평균 순위 범위를 대체했다. 006 신규 아티스트 전용 retrieval 제안은 철회됐다. 010은 유지되고, 011은 012 §4.3에 의해 기존 Superseded 상태를 유지한다. 013은 Proposed 상태의 별도 MP3/M4A 검증 협의이며 이번 문서의 기준으로 섞지 않는다.

2026-10-18 calibration cohort 분석에서 raw cosine과 사람 평가 평균의 중간 정도 양의 관계(Pearson 0.502, Spearman 0.524)와 rank 기반 상대적 분별력이 관찰됐다. 이는 정확도나 사람 판단과의 일치율이 아니며, 높은 cosine 구간의 사람 평가가 단조 증가하지 않아 최종 display calibration은 미확정이다. 현재 비교용 후보 `clamp(100 * cosine / 0.4, 0, 100)`는 provisional일 뿐 최종 수식으로 선정되지 않았다. 자세한 수치와 한계는 [ADR-0008](../adr/ADR-0008-music-similarity-transformation-and-ranking.md) 및 [calibration 실험 요약](../experiments/audio-similarity-calibration/README.md)을 참조한다. 이번 calibration 자료와 독립 validation 자료는 구분하며, 독립 validation은 수행하지 않았다.

## 현행 처리 흐름

Spring의 추천 진입 경로는 다음 두 가지다. 두 경로는 같은 검색 문구 생성과 AI 호출을 쓰므로 Spring→AI 계약은 같다.

- **행사 추천:** 등록한 행사를 기준으로 추천한다. 자세한 흐름은 아래에 있다.
- **검색창 즉시 추천(NSU-122):** 행사를 등록하지 않고 음악 조건으로 추천받는다. 메인 SSOT v1.17에서 추가됐다. 허용 역할, 필수 조건, 결과 저장, 요청 제한, 재생 방식 등은 NSU-122 설계에서 정하며 이 문서에서 정하지 않는다.

행사 추천 요청은 행사를 먼저 등록해 발급받은 `eventId`로 보낸다. Spring API는 `POST /api/v1/events/{eventId}/recommendations`이며 요청 본문은 없다. 등록한 `EVENT_PARTNER`만 요청할 수 있고, 조건을 바꾸려면 행사를 수정한 뒤 다시 요청한다. 이 경로에서는 저장된 행사를 기준으로 추천 입력을 만든다([NSU_CAPSTONE 행사 API §8](https://github.com/nsuCapstoneTeam/NSU_CAPSTONE/blob/main/docs/api/03_events.md#8-%EC%B6%94%EC%B2%9C-%EC%9A%94%EC%B2%AD%EA%B3%BC%EC%9D%98-%EC%97%B0%EB%8F%99-nsu-58), [추천 API §0.1](https://github.com/nsuCapstoneTeam/NSU_CAPSTONE/blob/main/docs/api/02_recommendation_trust_and_new_artist.md#01-%EC%B6%94%EC%B2%9C-api)).

아래는 행사 추천 흐름이다.

```text
event 등록 → 발급된 eventId로 추천 요청(본문 없음)
→ Spring이 등록자 권한·행사 상태를 확인하고 저장된 행사 snapshot을 고정
→ 같은 snapshot으로 Eligibility와 canonical English AI 입력을 구성
→ Spring이 canonical input과 eligible ACTIVE 후보 쌍 (music_id, audioRevision)을 전달
→ AI가 raw cosine으로 정렬하고 최대 100곡 반환
→ Spring이 순서를 유지하고 응답 구조·범위를 검증
→ Spring이 구조화된 근거로 템플릿 설명을 구성
→ 결과 저장·응답; 화면은 상위 10곡부터 표시
```

- 새 검색 입력 결정에 따라 Spring은 사용자 입력의 의미를 소유하고 predefined mapping으로 canonical English input을 구성한다. AI는 Event Description에서 mood/tempo/Genre를 재추출하거나 입력을 번역하지 않는다. 요청·응답 계약은 017과 OpenAPI를 따르며, 남은 TBD는 협의 대상이다. AI 업무 API와 DTO는 아직 구현하지 않았다. 기존 Accepted 012의 다른 책임은 유지한다.
- 행사 추천 API의 `eventId`는 Spring이 저장 행사를 찾는 식별자다. Spring→AI 요청은 017의 별도 계약을 따른다. 이를 `eventId` 단독 조회 요청으로 바꾸거나 AI 요청에 `eventId`를 새 필수 필드로 정하지 않는다. AI는 행사 CRUD, 등록자 권한, 행사 상태 정책을 소유하지 않는다.
- Spring은 Eligibility, 권한 및 ACTIVE revision 재검증, AI 응답의 구조적 검사, 곡/Artist 연결, 신뢰 정보 결합, 템플릿 설명, 저장과 응답을 담당한다.
- Spring은 Eligibility 통과 곡의 모든 eligible ACTIVE `(music_id, audioRevision)` 쌍을 보낸다. 입력 최대치는 아직 숫자로 확정하지 않았으며 NSUAI-15의 성능·메모리·동시성 실측 후 정한다. 후보 상한 초과 시 503과 운영 경보를 사용하며 임의 절단이나 분할 호출을 하지 않는다.
- AI는 처리 가능한 후보를 raw cosine 내림차순으로 정렬해 최대 100곡을 반환한다. 100곡은 반환 상한이며 입력 후보 최대치와 구분한다. Spring은 순서를 재정렬하지 않는다.
- 로컬 CLI와 과거 실험은 해당 실험의 frozen input pipeline을 유지하지만, 이는 현행 서비스 검색 입력 계약이 아니다.
- raw cosine은 ranking signal이다. 사용자 표시용 0~100 음악 유사도는 별도 표현 계층이며 ranking 기준을 대체하지 않는다. 표시 변환은 고정·단조 증가·candidate-independent여야 하고, 후보 집합 min/max·query별 normalization·softmax·rank 기반 상대점수는 사용하지 않는다. 최종 calibration status는 not finalized이며 현재 선형 후보는 provisional이다.
- Spring은 rank/order 연속성, 중복, 후보 범위, 결과 개수, score 범위와 표시 score의 단조성을 검사한다. Spring 계약에는 raw cosine을 추가하지 않으므로 raw cosine 순위 자체는 AI 측 테스트가 검증한다.
- 곡→아티스트 집계를 하지 않는다. Artist별 대표 곡 선정이나 집계 순위를 만들지 않는다.
- 후보 간 비교 설명·항목 diff 문장은 폐기한다. 기준곡과 추천곡의 직접 청취는 별개이며 기능 승인 범위를 확대하지 않는다.
- 검색 결과 표시 자체가 매칭 성사가 아니다. 사용자가 곡에 연결된 Artist를 선택해 별도 매칭 동작을 수행한다.
  버튼의 API·Offer 처리·동의 절차는 Backend/Frontend에서 별도 설계한다.
- 호환되는 저장 벡터의 재사용과 필요한 생성의 구체 실행 방식은 후속 구현에서 정한다.
  전체 곡을 대상으로 한다는 것이 모든 후보를 매 검색마다 강제로 재생성한다는 뜻은 아니다.

## Accepted 서버 정책과 역할 구분

- [001](https://linear.app/nsu-capstone/document/001-audio-revision과-생성-버전-분리-c5c95e36f3e2)·[002](https://linear.app/nsu-capstone/document/002-revision별-벡터-보관과-active-전환-후-정리-e974a4620c8f)·[003](https://linear.app/nsu-capstone/document/003-ai-처리-상태와-backend-활성-상태-분리-3a0c0ca81f50)·[004](https://linear.app/nsu-capstone/document/004-timeout-후-상태-확인과-stale-재처리-bc71a0dcdffd):
  원본 revision/생성 버전 분리, ACTIVE 전환 전 기존 벡터 보존, 상태 조회·stale 복구 원칙 유지.
- [007](https://linear.app/nsu-capstone/document/007-추천-단위는-곡-69137a45b2c6): 곡 단위와 아티스트 집계 없음의 관련 Accepted 근거.
  결과 최대 100곡 및 신규 슬롯 미적용은 Accepted 012의 현재 범위에 따른다.
- [009](https://linear.app/nsu-capstone/document/009-종합-적합도의-항목-구성-85e281c843cd): BPM/Rhythm 측정·요청 비교 상세와 `null`+reason, 공연 형태 Hard Filter 등 유지되는 부분만 참조한다. 의미/BPM/Rhythm 평균은 음악 순위 기준에서 대체됐다.
- [008](https://linear.app/nsu-capstone/document/008-추천-이유-생성-흐름-ae6cde7df2de): 별도 AI Explanation API 호출 범위는 대체됐다. Spring이 AI의 구조화된 상세 정보·Spring이 확정한 canonical 행사 요청 의미·실제 통과 조건을 근거로 템플릿 설명을 만든다. 검색 입력 의미는 AI가 재해석하지 않으며 LLM은 필수가 아니다.
- [010](https://linear.app/nsu-capstone/document/010-ai-곡-검색-실패시간-초과-시-추천-api-응답-46a63dece138): 검색 장애를 결과 0건으로 숨기지 않는다.
  오류의 `code`·`retryable`·`requestId`, 제한적 재시도 및 503/504 정책을 따른다.

처리 가능한 입력 상한의 수치와 세부 DTO/schema는 실측·인터페이스 설계가 남아 있다. 호환되지 않는 곡이나 실패를 조용히 생략해 정상 처리처럼 보고하지 않는다.
신뢰 정보는 음악 유사도 순위와 분리한다. 음악 유사도를 확률·일치율로 표현하지 않는다.

## 현재 구현과 남은 계약

현재 AI 공통 AudioEmbeddingGenerator는 ADR-0007에 기록한 저장소 범위의 56~60초 inclusive validation과 처음 56초의 고정 8 Chunk 집계를 적용한다. 2026-12-01 확인 결과 메인 SSOT AI-033의 "v1.17 변경"과 NSU-89도 56~60초(경계 포함)를 기준으로 한다. AI-033 앞부분에 남은 60~80초 문장은 v1.17 변경으로 대체됐다. 이 확인은 Spring 업로드 검사의 구현 완료를 뜻하지 않는다. 파일/DB 검색 CLI, 임시 표시 점수, Health API도 구현되어 있다.
전체 통과 ACTIVE 후보 쌍 입력을 받는 HTTP 흐름, 최대 100곡 반환, 화면·매칭 버튼은 아직 구현 전이다. 전체 후보 입력은 전체 결과 반환을 뜻하지 않는다.
현재 CLI Top5·DB `top_k` 상한·과거 측정값은 로컬 검증 범위이며 새 서비스 목표의 반환 정책으로 취급하지 않는다.

추천 endpoint와 확정된 요청·응답 형식은 017과 OpenAPI를 따르며 구현은 남아 있다. 입력 최대치·자원 한도·동시성·timeout, 오류 표현, 기능 제공 후의 `details` 형식, `resultVersion` 발급 규칙은 아직 정하지 않았다. `mappingVersion`은 Spring이 저장하며 AI 요청에 넣지 않는다.
외부 결과는 단일 `resultVersion`으로 식별하고 AI 내부에서는 model/checkpoint, Embedding generation/preprocessing, transformation/calibration 및 상세 분석 버전을 분리 추적한다. Spring mapping version은 별도 계약 항목이며 구체 metadata 구현 완료를 뜻하지 않는다.

## 변경 이력

- 2026-10-05: AI 측 CLAP 중심 변경 방향을 제안했다. 당시 반환 개수·팀 합의는 미정이었다.
- 2026-10-10: Linear 서버 협의 012 Accepted에 따라 최대 100곡 결과 반환, raw cosine 순위, Spring의 순서 유지·검증, 요청 원문 해석, Spring 템플릿 설명, 후보 독립 고정 점수, 버전 분리 및 BPM/Rhythm 비순위 상세 범위를 반영했다. 구현 전 상태와 입력 후보 상한의 실측 미결정을 유지한다.
- 2026-10-28: 후속 검색 입력 결정에 따라 Spring predefined mapping과 canonical English input 방향을 반영했다. AI 업무 API 및 mapping은 구현 전이며, 기존 012의 나머지 책임은 변경하지 않는다.
- 2026-12-01: Accepted 015~018을 반영하고 행사 추천과 검색창 즉시 추천(NSU-122)을 구분했다. AI-033·NSU-89의 길이 안내도 현재 기준에 맞췄다. 업무 API는 구현하지 않았다.
- 당시 논거·청취/피드백 제안은 [과거 회의 자료](../협업-가이드/CLAP_RECOMMENDATION_MEETING_PROPOSAL.md)에 보존한다.
