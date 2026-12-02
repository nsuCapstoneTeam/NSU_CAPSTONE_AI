# Python AI 서버 API

> 검색 입력 처리 방향은 Spring predefined mapping으로 canonical English input을 구성해 AI에 전달하는 것이다. AI 업무 API는 구현 전이며, 012의 다른 검색/랭킹 정책은 유지한다. Spring이 추천 이유 템플릿을 구성한다. 상세 내용은 [AI 작업 기준](CLAP_RECOMMENDATION_DIRECTION.md)을 따른다.


FastAPI 서버와 health API는 구현되어 있다.
임베딩 저장·DB 후보 검색은 동기 서비스와 CLI로 검증했으며 업무 HTTP API는 구현 전이다.
① AI에서 먼저 설계하고 백엔드가 검토하는 방식으로 진행한다.
등록·검색은 처리 완료 후 결과를 반환하는 동기 방식을 사용한다.
[초기 연동 제안 이력](AUDIO_JOB_CONTRACT.md)은 현행 개발 기준이 아니다. 당시 필드·엔드포인트·추천 경로 제안을 보존한 기록이다.
현행 개발 목표는 [AI 작업 기준](CLAP_RECOMMENDATION_DIRECTION.md)을 따른다.

2026-10-04 [백엔드 전달용 권장안](AUDIO_SYNC_BACKEND_HANDOFF.md)을 구체화했다.
파일 직접 전달(multipart), 등록·교체 통합 PUT, 버전·삭제 기록과 상태 조회를 권장한다.
동기 연동 설계·인터페이스 검토는 백엔드 전달용 권장안을 참고하며, Accepted 원칙과 미확정 상세 제안을 구분한다. 업무 API 구현은 다음 단계다.

백엔드 피드백으로 audioRevision·모델 버전 분리와 PROCESSING→ACTIVE 전환,
당시 최종 추천용 50~100개 retrieval 후보를 계획했다. 이 retrieval 범위는 Accepted 012에서 대체됐다. 현재 AI 결과 반환 상한은 최대 100곡이며, 입력 후보 최대치는 NSUAI-15의 성능·메모리·동시성 실측 후 별도로 정한다.
processing/ready/failed/deleted 조회, revision별 벡터 보관, ACTIVE revision 쌍 후보 제한을 반영했다.
v1·v2를 함께 보관하고 Backend v2 ACTIVE 커밋 확인 후 v1을 정리한다. 모두 구현 전이다.
활성 확인·정리 API, 정리 유예기간, stale 기준 및 세부 DTO는 추가 설계가 필요하다.

서버 정책·용어는 [Linear 서버 협의](https://linear.app/nsu-capstone/document/000-server-agreements-목록-7e0bf3793fd3)의 Accepted 문서와 [용어집](https://linear.app/nsu-capstone/document/용어집-context-475370673105)을 우선 확인한다.
로컬 서버 기록은 현행 계약의 기준으로 사용하지 않는다. Linear 011은 Superseded이며 012는 2026-10-10 Accepted다. 013은 별도 Proposed 협의이며 MP3/M4A 실제 검증은 미수행이다.
012 Accepted는 정책 합의이며 업무 API 구현 완료를 뜻하지 않는다. 최신 책임·적용 범위는 [AI 작업 기준](CLAP_RECOMMENDATION_DIRECTION.md#상태와-출처)을 참조한다.

## 현재 계약 문서 (2026-12-01)

- **ID와 revision:** Accepted [015](https://linear.app/nsu-capstone/document/015-audiorevision-타입이름증가-규칙과-musicid-타입-75e01dadc3f4)를 따른다.
- **추천 요청·응답:** Accepted [017](https://linear.app/nsu-capstone/document/017-spring-canonical-검색-입력-기반-ai-recommend-server-요청응답-계약-f96a57425124)과 [OpenAPI](openapi.yaml)를 따른다. 017의 "추가 협의 중(현재 계약 아님)"은 계약이 아니다.
- **Audio 등록·상태·삭제, ACTIVE 통지, Health 변경:** [019](https://linear.app/nsu-capstone/document/019-audio-embedding-등록상태-조회논리-삭제-api-8428a04cba48)·[020](https://linear.app/nsu-capstone/document/020-active-전환-통지와-이전-revision-정리-600c19112960)·[021](https://linear.app/nsu-capstone/document/021-ai-서버-health와-readiness-e447c70d8054)은 Proposed다. 각 문서의 "기존 합의 원칙"만 합의된 내용이며, OpenAPI에는 새 경로나 Health 변경을 추가하지 않았다. 021의 Readiness 모델 준비 확인과 Liveness 유지는 "1-1"에 있다. 이 방향은 양측 의견이 일치했지만 공식적인 최종 합의는 확인되지 않았다. 세부 조건은 협의 중이며 Accepted 계약이 아니다.

합의는 구현 완료를 뜻하지 않는다. 업무 HTTP API는 아직 구현하지 않았다.

## 책임 경계

Spring Eligibility 이후 모든 통과 ACTIVE 후보 쌍을 AI에 전달한다. AI는 raw cosine 순으로 최대 100곡을 반환하고 Spring은 그 순서를 재정렬하지 않는다.
Spring은 rank/order 연속성, 중복, 후보 범위, 결과 개수와 표시 점수 조건을 검사하고, AI의 구조화된 곡 정보와 실제 통과 조건 및 Spring canonical input을 바탕으로 템플릿 추천 이유를 구성한다. AI는 검색 입력 의미를 다시 해석하지 않는다. 별도 AI Explanation API는 현행 흐름이 아니며 추천 설명의 미래 LLM 사용 여부는 별도 결정이다.
화면은 상위 10곡부터 최대 100곡까지 표시한다. 입력 후보 최대치는 NSUAI-15에서 실측 후 정한다. 아티스트별 집계·후보 비교 설명은 하지 않는다.

별도 AI 설명 호출을 두지 않는다. 추천 이유 생성은 Spring 책임이며 [설명 상세 설계 참고](RECOMMENDATION_EXPLANATION_CONTRACT.md)에 아직 확정되지 않은 근거 schema와 field를 정리한다.
업무 API 구현은 완료되지 않았다. LLM은 필수 요건이 아니다.

Spring Boot는 음악 ID·아티스트 소유 관계·인증/인가·서비스 화면 연결과 검색 입력 predefined mapping/canonicalization을 담당한다.
Python AI 서버는 전달된 canonical text의 검증·전처리·임베딩·pgvector 저장·유사도 검색을 담당하며 번역/LLM 의미 해석은 하지 않는다. canonical input 업무 endpoint는 구현 전이다.

## 합의할 항목

| 항목 | 관련 이슈 | 상태 |
| --- | --- | --- |
| 동기 처리 방향 | NSUAI-17 | 사용자 동기 결정 반영 |
| Audio revision·수정/삭제·전환 후 정리 | NSUAI-25 / NSUAI-26 | 결정 반영, 구현 전 |
| 요청·응답·오류·타임아웃 | NSUAI-27 / NSU-63 | 추천 요청·응답은 015·017의 확정 범위 반영. 오류·타임아웃 등 남은 TBD 협의와 업무 API 구현 필요 |

저장 책임은 [ADR 0001](../adr/ADR-0001-pgvector-adoption.md),
처리 방식은 [ADR 0006](../adr/ADR-0006-asynchronous-audio-processing.md)을 참고한다.
2026-10-04 Linear NSUAI-25·26·27, NSU-63과 연결 GitHub 이슈에 결정·미완료 기준을 반영했다.
음악 검색 표시 점수는 임시 유사도 지표이며 종합 적합도나 신뢰 확률이 아니다.
`AudioClassifier.classify()`의 `probability`는 비교 라벨 집합의 softmax 상대점수다.

## NSUAI-33 내부 결과 기반과 계약 제안

전체 후보 진단·exact embedding identity·raw cosine 순서·결과 개수와 명시 점수를 검증하는
내부 불변 결과 조립 기반을 구현했다. [추천 응답 계약 제안](RECOMMENDATION_RESPONSE_CONTRACT_PROPOSAL.md)에는
내부 조립기 설명, 대체된 과거 제안, 남은 미결정 항목과 미발송 Slack 초안이 있다. 확정된 계약은 015·017과 [OpenAPI](openapi.yaml)를 따른다.
업무 HTTP API·serializer·최종 DTO·resultVersion 발급은 구현 전이다.
점수 변환이나 반올림 없이 명시 값을 보존하며 내부 provenance와 안전한 field 투영을 분리한다.
Accepted 018은 Spring 내부 저장·행사 snapshot 정책이며 AI wire field를 새로 확정하지 않는다.
