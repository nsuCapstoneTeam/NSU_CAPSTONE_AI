# 기능 사용·검증 가이드

서비스 기능 실행 방법과 개발 검증 절차를 모았습니다.
현재 구현과 향후 계약은 각 문서에서 구분합니다.

| 관심 기능 | 문서 |
| --- | --- |
| Docker 개발/runtime·최초 준비 | [개발 환경](DEVELOPMENT_ENVIRONMENT.md) |
| AWS 배포 담당자 인수인계(이미지·환경 변수·모델 캐시·토큰·사양·장애 대응) | [배포 인수인계](AI_SERVER_DEPLOYMENT_HANDOFF.md) |
| 공통 Audio 임베딩·전처리 | [Audio 생성](AUDIO_EMBEDDING.md) |
| 모델 1개 소유·추론 직렬화·생명주기 | [ModelRuntime](MODEL_RUNTIME.md) |
| 테이블 생성·음악 ID별 저장 | [임베딩 저장](EMBEDDING_STORAGE.md) |
| Audio 등록(PUT)·상태 조회(GET) HTTP API | [Audio 등록 API](AUDIO_REGISTRATION_API.md) |
| 파일 목록을 이용한 후보 검색 | [Audio 검색](AUDIO_SEARCH.md) |
| DB 저장 벡터를 이용한 후보 검색 | [DB 검색](DATABASE_AUDIO_SEARCH.md) |
| 추천 검색 HTTP API·오류·인증·설정 | [추천 검색 API](RECOMMENDATION_SEARCH_API.md) |
| 등록·상태 조회·추천 HTTP 경계 통합 검증(NSUAI-49) | [검증 기록](../experiments/ai-api-boundary-integration/README.md) |
| 추천 응답 validation·오류 계약 테스트 대응표(NSUAI-35) | [검증 기록](../experiments/recommendation-response-contract/README.md) |
| 유사도 점수의 변환·해석 | [점수 정규화](SEMANTIC_SCORE_NORMALIZATION.md) |
| FMA Historical PoC 안내 | [FMA 검증](FMA_VALIDATION.md) |

프로젝트 루트에서 명령을 실행합니다. 문서 폴더 이동은 CLI 실행 위치를 바꾸지 않습니다.
설계 이유는 [ADR](../adr/README.md), 상세 연동 계약은 [API](../api/README.md),
실험 결과는 [전체 문서 목록](../README.md)의 experiments 항목을 참고하세요.
