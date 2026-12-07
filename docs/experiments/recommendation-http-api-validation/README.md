# 추천 검색 HTTP API 실측 (W4 4단계)

> 로컬 Docker Desktop(WSL2)에서 잰 값이다.
> - AI 서버 container는 `--cpus=2`, `AI_TORCH_NUM_THREADS=2`이고 메모리 제한은 두지 않았다.
> - AWS 성능이 아니고 운영 sizing을 보장하지 않는다.
> - 시간 한도·SLA·재시도 정책은 정하지 않는다.
> - 오류 분류와 code는 Proposed이고, 표시 점수와 resultVersion은 시연 한정 임시값이다([가이드](../../guides/RECOMMENDATION_SEARCH_API.md)).

## 요약

| 항목 | 결과 |
| --- | --- |
| 실 HTTP 계약, 모델 미적재 | 14/14 PASS ([contract-no-model.json](contract-no-model.json)) |
| 실 HTTP 계약, 실 MSCLAP | 15/15 PASS ([real-model.json](real-model.json) `contract`) |
| 실 MSCLAP 추천 1회 회귀 | 200, 결과 10건, resultVersion `rec1.msclap2023.rawcos.lin0-0.4.provisional`, rank 연속, 0~100, 비증가, `details=null`, 같은 요청 2회 동일 |
| 부하(실 HTTP) | 1,170 요청 모두 200. 429 0건, client 오류 0건 |
| 서버 max RSS | 1,794 MiB |
| fake 모델 guard 확인 | client timeout 뒤에도 guard가 추론 종료까지 유지됐다. 다음 요청은 해제 뒤에 진행됐다. 끊긴 요청의 DB 검색도 끝까지 수행됐다 |
| Backend 임시값 대비 | 최악 왕복 4.792 s(후보 5000, 동시 2). 읽기 5 s 대비 여유 0.21 s |

## 환경

| 항목 | 값 |
| --- | --- |
| commit | 실행 기준 `74e67bb6264c68c57bf275638d15025d6e9d8255`. app 코드는 `3eeccff`와 같다 |
| image | `nsu-capstone-ai:dev` `sha256:b39ae3956a28e7e8c84a013be0c35298e4dd950ae3608e9493b2dac866b15bda` |
| 서버 | `python -m scripts.experiments.measure_recommendation_http serve`. 실제 uvicorn이 `app.main:app`을 lifespan과 함께 띄운다. `--cpus=2` |
| client | 별도 container(모델 없음)에서 같은 도구의 `client`를 실행했다. httpx 연결 1 s, 읽기 5 s |
| 인증·본문 한도 | 실행 중 `AI_SERVICE_AUTH_ENABLED=true`(테스트 전용 토큰), `AI_REQUEST_BODY_LIMIT_ENABLED=true` |
| model | `HF_HUB_CACHE`·`TRANSFORMERS_CACHE` read-only, offline, `AI_TORCH_NUM_THREADS=2`. 모델 READY 22.67 s |
| DB | 일회용 `pgvector/pgvector:0.8.6-pg18` container(`--rm`, 전용 network) |
| 후보 | `NSUAI-54-recovery/prepared/*.wav` 30개를 실제 Audio Embedding으로 만들어 musicId 5,000개에 복제 저장했다(audioRevision 1, 저장 51.5 s). 이전 검증과 같은 음원이다 |
| Audio profile | `d4f339d816b89637532a45bd0045ad2fdea893374af5734f4b1252c5687a4216` (단일) |
| 실행 시각 | 2026-12-07T09:40:10Z – 10:10:19Z. 직전 가용 메모리 3,507 MB, 종료 직후 2,631 MB |

## 측정 구간

| 이름 | 측정 위치 | 의미 |
| --- | --- | --- |
| client_total | client process | HTTP 왕복(요청 전송 시작~응답 수신 완료). 연결 재사용 |
| asgi_total | 서버 가장 바깥 ASGI wrapper | 앱 진입~응답 마지막 byte |
| guard_wait | `InferenceGuard.__enter__` | 추론 guard 대기 |
| text_generation | `TextEmbeddingGenerator.generate` − guard_wait | 토큰 검사와 MSCLAP Text 추론 |
| db_and_checks | `CandidateSearch.search` − generate | DB 연결, 후보 전체 검증, raw cosine 순위, 결과 검사 |
| outside_service | asgi_total − `RecommendationSearchService.search` | 요청 ID, 인증, 본문 읽기, schema 검증, 응답 조립·직렬화 |

- 내부 구간(서버 `perf_counter`)과 HTTP 왕복(client)은 다른 process에서 잰 값이다. 요청 ID로 짝지었다.
- 각 조건은 warm-up 2 round를 뺀 20 round다. 동시 c면 round마다 c개를 동시에 보낸다.

## 결과 (초, p50 / p95 / max)

| 후보 | 동시 | 요청 | HTTP 왕복 | asgi_total | guard_wait | text_generation | db_and_checks | outside_service | 읽기 5 s 여유 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 10 | 1 | 20 | 0.118 / 0.136 / 0.138 | 0.115 / 0.133 / 0.135 | 0 / 0 / 0 | 0.100 / 0.118 / 0.120 | 0.014 / 0.014 / 0.016 | 0.001 / 0.001 / 0.001 | 4.86 |
| 10 | 2 | 40 | 0.185 / 0.244 / 0.262 | 0.182 / 0.241 / 0.260 | 0.043 / 0.112 / 0.129 | 0.109 / 0.130 / 0.138 | 0.016 / 0.023 / 0.026 | 0.001 / 0.002 / 0.002 | 4.74 |
| 10 | 4 | 80 | 0.307 / 0.465 / 0.484 | 0.304 / 0.464 / 0.480 | 0.155 / 0.335 / 0.358 | 0.117 / 0.135 / 0.152 | 0.018 / 0.025 / 0.031 | 0.002 / 0.003 / 0.015 | 4.52 |
| 100 | 1 | 20 | 0.124 / 0.141 / 0.149 | 0.122 / 0.138 / 0.147 | 0 / 0 / 0 | 0.098 / 0.115 / 0.123 | 0.022 / 0.024 / 0.024 | 0.002 / 0.002 / 0.002 | 4.85 |
| 100 | 2 | 40 | 0.194 / 0.260 / 0.266 | 0.192 / 0.259 / 0.263 | 0.042 / 0.109 / 0.115 | 0.117 / 0.124 / 0.142 | 0.026 / 0.034 / 0.041 | 0.002 / 0.003 / 0.008 | 4.73 |
| 100 | 4 | 80 | 0.328 / 0.491 / 0.630 | 0.325 / 0.488 / 0.628 | 0.150 / 0.337 / 0.426 | 0.123 / 0.141 / 0.186 | 0.027 / 0.040 / 0.044 | 0.003 / 0.005 / 0.016 | 4.37 |
| 500 | 1 | 20 | 0.167 / 0.189 / 0.282 | 0.164 / 0.187 / 0.279 | 0 / 0 / 0 | 0.103 / 0.123 / 0.128 | 0.058 / 0.061 / 0.170 | 0.002 / 0.002 / 0.003 | 4.72 |
| 500 | 2 | 40 | 0.291 / 0.321 / 0.408 | 0.287 / 0.319 / 0.404 | 0.043 / 0.112 / 0.119 | 0.133 / 0.155 / 0.214 | 0.065 / 0.084 / 0.169 | 0.004 / 0.005 / 0.005 | 4.59 |
| 500 | 4 | 80 | 0.403 / 0.611 / 0.702 | 0.397 / 0.607 / 0.700 | 0.169 / 0.381 / 0.401 | 0.142 / 0.166 / 0.265 | 0.067 / 0.086 / 0.199 | 0.006 / 0.009 / 0.019 | 4.30 |
| 1000 | 1 | 20 | 0.204 / 0.317 / 0.339 | 0.200 / 0.313 / 0.336 | 0 / 0 / 0 | 0.099 / 0.119 / 0.128 | 0.094 / 0.204 / 0.204 | 0.003 / 0.003 / 0.004 | 4.66 |
| 1000 | 2 | 40 | 0.335 / 0.465 / 0.494 | 0.331 / 0.461 / 0.491 | 0.042 / 0.114 / 0.126 | 0.144 / 0.262 / 0.285 | 0.108 / 0.220 / 0.223 | 0.005 / 0.007 / 0.008 | 4.51 |
| 1000 | 4 | 80 | 0.526 / 0.805 / 0.841 | 0.521 / 0.794 / 0.838 | 0.179 / 0.498 / 0.567 | 0.165 / 0.276 / 0.311 | 0.113 / 0.234 / 0.248 | 0.009 / 0.016 / 0.121 | 4.16 |
| 5000 | 1 | 20 | 0.651 / 0.925 / 1.035 | 0.644 / 0.919 / 1.028 | 0 / 0 / 0 | 0.097 / 0.114 / 0.119 | 0.525 / 0.798 / 0.925 | 0.010 / 0.013 / 0.115 | 3.96 |
| 5000 | 2 | 40 | 1.225 / 3.563 / 4.792 | 1.219 / 3.556 / 4.453 | 0.042 / 0.135 / 1.352 | 0.143 / 0.349 / 1.378 | 0.949 / 2.624 / 3.072 | 0.036 / 0.151 / 0.212 | **0.21** |
| 5000 | 4 | 80 | 1.699 / 2.436 / 2.829 | 1.693 / 2.411 / 2.793 | 0.179 / 1.176 / 1.447 | 0.258 / 0.939 / 1.095 | 0.791 / 1.073 / 1.156 | 0.054 / 0.226 / 0.255 | 2.17 |

**관찰 (해석은 후보일 뿐 보장이 아니다)**
- 후보 1,000개 이하에서는 Text 생성이 가장 큰 구간이다(약 0.1 s). 동시 요청이 늘면 guard 대기가 더해진다. 추론은 guard로 직렬화된다.
- 후보 5,000개에서는 DB 구간(후보 검증과 ranking)이 가장 크다. 동시 1에서 p50 0.53 s였다.
- 동시 2의 최대 왕복 4.79 s는 Backend 임시 읽기 한도 5 s에 근접했다. 같은 조건의 p50은 1.23 s다.
  - 동시 4보다 동시 2의 꼬리가 더 길었다. 표본 40개 중 2 s를 넘은 것은 5건이고, 모두 round 4·5·19에 몰렸다.
  - 단계별로 보면 다음과 같다(정상 round는 DB 약 0.8~1.0 s, Text 약 0.13 s).

    | round | HTTP 왕복 | guard_wait | text_generation | db_and_checks | 왕복 − asgi |
    | --- | --- | --- | --- | --- | --- |
    | 4 | 3.155 | 0 | 0.128 | **2.971** | 0.013 |
    | 4 | 3.563 | 0.109 | 0.349 | **3.072** | 0.007 |
    | 5 | 4.422 | 0 | **1.378** | **2.624** | 0.341 |
    | 5 | 4.792 | **1.352** | 0.736 | **2.304** | 0.339 |
    | 19 | 2.097 | 0.176 | 0.281 | 1.406 | 0.021 |

  - round 4는 DB 구간만 약 3배로 길었다.
  - round 5는 DB 구간과 Text 생성이 함께 길었다. 4.792 s 요청의 guard 대기 1.352 s는 같은 round 다른 요청의 Text 생성(1.378 s)을 기다린 시간이다.
  - 같은 round에서 서버 밖 지연(왕복 − asgi 약 0.34 s)도 함께 늘었다.
  - 여러 구간이 동시에 느려졌으므로 특정 단계 하나보다 일시적인 CPU 경합으로 보인다. 경합 후보는 서버 container의 2 CPU 또는 Docker/WSL 호스트다.
  - 다만 PostgreSQL 쪽 원인(page cache, autovacuum, checkpoint)과 호스트 부하는 측정하지 않았다. 추가 실행도 하지 않았으므로 원인은 확정하지 않는다.
  - db_and_checks에는 PostgreSQL 질의 시간과 서버 Python의 5,000행 진단·profile JSON 처리가 함께 들어 있다. 둘을 나눠 재지 않았다.
- 재시도 1회를 포함하면 최악 경우는 왕복 시간의 약 2배다(동시 2·후보 5000에서 9.58 s). Backend 임시 전체 한도 10 s에 근접한다. 재시도 시나리오 자체는 실행하지 않았다.
- 1,170 요청 동안 429는 0건이었다. `AI_INFERENCE_LOCK_TIMEOUT_SECONDS`를 설정하지 않아 guard 대기에 상한이 없기 때문이다.

## 실 HTTP 계약 확인

**모델 미적재(`AI_MODEL_PRELOAD=false`) 14건:**
- `/health/live` 무토큰 200
- 무토큰 401, 잘못된 토큰 401
- 무토큰이 422보다 먼저, 무토큰이 413보다 먼저
- 413(`Content-Length`), 413(chunked)
- 400 문법 오류
- 422 `EMPTY_CANDIDATES`, `TOO_MANY_CANDIDATES`(5001), `INVALID_CANONICAL_TEXT`
- 요청 ID 유지·생성
- 503 `MODEL_NOT_READY` + `Retry-After: 1`

**실 MSCLAP 15건:** 위의 503을 뺀 13건에 다음 2건을 더했다.
- 422 `CANDIDATE_UNUSABLE`(`NOT_FOUND` 2건)
- 422 `INVALID_CANONICAL_TEXT`(실제 tokenizer의 77토큰 초과)

## 504 이후 guard (fake 모델, 실제 uvicorn)

[guard-check.json](guard-check.json): fake 모델의 Text 생성은 신호를 받을 때까지 guard 안에서 대기한다.

| 확인 | 결과 |
| --- | --- |
| client A, 읽기 timeout 0.5 s | `ReadTimeout` |
| timeout 직후 guard | 잡혀 있음, 추론 미종료 |
| client B | guard를 요청했지만 A가 끝날 때까지 얻지 못함 |
| 순서 | A 추론 종료 → A guard 해제 → B guard 획득 |
| A의 끊긴 뒤 처리 | `db_connect` → `db_candidate_check` → `db_rank` → `db_close` (계속 수행) |
| B | 200 |

client가 끊긴 뒤 DB 검색을 계속할지 건너뛸지는 정책으로 정하지 않았다. 위 표는 현재 동작을 기록한 것이다.

## 한계와 미실행

- 504 `AI_TIMEOUT`은 매핑만 있고 내는 곳이 없다. AI 내부 시간 한도 값이 정해지지 않았기 때문이다. 시간 값은 측정만 하고 확정하지 않는다.
- 재시도 1회 시나리오, Audio 등록과 섞인 부하, 메모리 제한 조건, 장시간 부하는 측정하지 않았다.
- **회귀 check 오류:** 실행 당시 회귀 check `no_raw_cosine_field`는 본문 문자열에 "raw"가 없는지 봤다. 그런데 resultVersion 값 자체에 `rawcos`가 들어 있어 False가 기록됐다.
  - 저장된 결과의 key는 모두 `rank, musicId, audioRevision, musicSimilarity, details`였다. raw cosine은 응답에 없다.
  - 도구는 실행 뒤 key 비교(`result_keys_are_contract_only`)로 고쳤다. 고친 도구로 다시 실행하지는 않았다.
- **설명되지 않은 실행 시간:** 전체 실행은 30분이 걸렸다. 그러나 요청별 측정 시간의 합은 수 분이다. 차이의 원인(container 간 bind mount의 ready 파일 확인 지연 등)은 확인하지 않았다. 측정 행에 시각이 없었기 때문이며, 도구에 `started_at`을 추가했다.
- 후보는 실제 Audio 30개를 복제했다. 서로 다른 5,000곡의 분포와 다르다.
- 결과는 한 번 실행한 값이다.

## 파일

| 파일 | 내용 | sha256 |
| --- | --- | --- |
| `contract-no-model.json` | 모델 미적재 실 HTTP 계약 | `110e07a549c2aff68054f72cd99a02764d7f4b03a2e4ae9e2c72d02fe6243723` |
| `guard-check.json` | fake 모델 guard 순서·끊긴 뒤 DB 진행 | `3542739685cb9040fe7a1ddc1469039c247d667f88d471d7d0767b9de72d6ac2` |
| `real-model.json` | 실 MSCLAP 계약·회귀·부하(요청별 행과 요약) | `2048d45828edb7cc0b2865fe298ebba8a9899dc708a93ec65dd52fa1d8675758` |
