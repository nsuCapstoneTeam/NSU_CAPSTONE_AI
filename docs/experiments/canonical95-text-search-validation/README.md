# 시연 범위 canonicalText 95개 Text Embedding·검색 기술 검증

> **기술 검증 ≠ 음악적 품질 검증.**
> 이 문서는 문장 95개가 다음 세 가지를 통과하는지만 확인한다.
> - 앱의 Text 검증 경로
> - 실제 MSCLAP Text Embedding 생성
> - 일회용 PostgreSQL 검색
>
> 검색 결과가 음악적으로 맞는지, Spring의 매핑 품질이 적절한지는 **미검증**이다.
> 새 calibration 공식·임계값은 정하거나 적용하지 않았다. 표시 점수(musicSimilarity)도 계산하지 않았다.

## 요약

| 항목 | 결과 |
| --- | --- |
| 판정 | **95 PASS / 0 FAIL** |
| 요청 schema 검증(`RecommendationSearchRequest`) | 95개 통과 |
| ASCII | 95개 모두 ASCII, 최대 71자 |
| 토큰 수(GPT-2, 종료 marker·special 포함) | 최소 4, 중앙값 9, 최대 14 (상한 77). 잘린 문장 0 |
| Text Embedding | 95개 생성. dimension 1024, NaN·Inf 0, zero vector 0 |
| L2 norm (raw, 정규화 전) | 32.105–33.420 (중앙값 32.738) |
| Text generation profile SHA-256 | 95개 모두 `cedd4a6d9ee1a987688cffd5d7d69e66a6f5fa7c22373589cb86cfa656073dea` (기대값과 일치) |
| 후보 전체 검증 | 95개 질의 모두 후보 120개 전부 COMPATIBLE |
| raw cosine | 95개 질의 모두 결과 raw cosine이 float64 독립 계산과 1e-5 이내로 일치 |
| 순위 | rank 1..100 연속, 내림차순. 독립 계산 상위 100개와 같은 값 |
| Top100 | 후보 120개 → 결과 정확히 100개 |
| 0건과 실패의 구분 | 후보 0개 → 결과 0건(정상, 오류 없음). 저장되지 않은 revision 포함 → `CandidateValidationFailed`, 진단 `[COMPATIBLE, MISSING_SOURCE]` |
| 질의당 Text 생성 | p50 0.104 s, p95 0.135 s, max 0.429 s |
| 질의당 Text 이후 DB 검색·검사 | p50 0.023 s, p95 0.030 s, max 0.032 s |
| 질의당 전체 | p50 0.128 s, p95 0.161 s, max 0.452 s |
| process max RSS | 1,787.1 MiB |

시간은 아래 조건에서 `perf_counter`로 잰 AI 내부 값이다.
- 로컬 Docker Desktop(WSL2)
- `AI_TORCH_NUM_THREADS=2`
- container CPU·메모리 제한 없음

HTTP 시간도 아니고 운영 성능도 아니다.
- max 0.429 s는 첫 질의(`music for a wedding`)에서 나왔다. warm-up으로 보이지만 원인은 따로 확인하지 않았다.
- max RSS는 첫 질의 직후 이미 최종값이었다. 모델 로드와 Audio 생성 단계의 peak로 보인다. 질의를 처리하는 동안에는 늘지 않았다.

## 입력

- **문장 파일:** [canonical95.json](canonical95.json)
  - 95행, sha256 `8a0cc0a68a6abfd9feb4a161dcb571e6facf9c0a90430aed5e09e02f54377ecd`(Main 기준값과 일치 확인)
  - Main이 확정한 파일을 그대로 복사했다. 새 문구는 만들지 않았다.
  - 위 sha256은 실행에 쓴 원본(CRLF)의 값이다. 저장소 `.gitattributes`(`eol=lf`) 때문에 commit된 사본은 줄바꿈만 LF로 바뀌었고, sha256은 `9452efd21052c224f8937d51e2d8e7f82fd2addb1cf0fa42098bdb8f21826bb6`이다. 두 파일을 JSON으로 읽으면 95행이 같다.
- **출처:** NSU_CAPSTONE origin/main `317095a`의 `KeyphraseVocabulary.sentence(new MusicConditions(...))`
  - Main이 실제 Java 열거 결과와 Python 재현 목록이 95개 모두 같다고 확인했다.
- **시연 범위**
  - 분위기: {없음, CALM, GRAND}
  - 보컬: {없음, INSTRUMENTAL}
  - 장르: {없음, JAZZ, CLASSICAL, JAZZ+CLASSICAL}
  - 행사: {없음/OTHER, WEDDING, CONCERT, SMALL_VENUE}
  - 템포: 없음(HOLD)
  - 모든 칸이 빈 조합은 제외했다.
- **022 baseline:** 5개 문장(G01-0, G02-0, V01-0, J01-0, J01-1)이 포함돼 있다. 나머지 90개는 이번에 처음 검색했다.
- **후보 Audio:**
  - `NSUAI-54-recovery/prepared/*.wav` 30개를 썼다. `tests/matching/test_recommendation_service_msclap_integration.py`와 같은 폴더와 생성 경로다.
  - 각 Audio Embedding을 서로 다른 musicId 4개로 저장해 후보 120개(audioRevision 1)를 만들었다. 새 음원은 추가하지 않았다.
  - 파일별 sha256은 `results.json`의 `audio.inputs`에 있다.
  - Audio generation profile SHA-256: `d4f339d816b89637532a45bd0045ad2fdea893374af5734f4b1252c5687a4216` (30개 단일)
  - 곡당 Audio 생성 시간: p50 1.41 s

## 환경

| 항목 | 값 |
| --- | --- |
| repository commit | `e8fd629df775b82f87efa40518075f75c963c155` (스크립트 commit, app/ 변경 없음) |
| image | `nsu-capstone-ai:dev` `sha256:b39ae3956a28e7e8c84a013be0c35298e4dd950ae3608e9493b2dac866b15bda` |
| DB | 일회용 `pgvector/pgvector:0.8.6-pg18` container(`--rm`), 전용 network. 실행 후 container·network 제거 |
| model cache | `NSUAI-54-recovery/supplement-v2/model-cache`를 `HF_HUB_CACHE`·`TRANSFORMERS_CACHE`로 read-only mount, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `HF_HOME` 미사용 |
| thread | `AI_TORCH_NUM_THREADS=2` |
| 모델 READY까지 | 22.68 s |
| 실행 시각 | 2026-12-07T09:05:17Z – 09:07:02Z |

운영 DB와 다른 Worker의 DB에는 접근하지 않았다.

## 방법

[`scripts/experiments/validate_canonical95_text_search.py`](../../../scripts/experiments/validate_canonical95_text_search.py)를 실행했다. 이 스크립트는 app 기능을 호출만 한다.

```text
ModelRuntime READY
→ Audio 30개 생성·저장 (AudioEmbeddingRepository.save, 후보 120개)
→ 문장마다
   1. RecommendationSearchRequest 검증 (canonicalText 형식, 후보 형식)
   2. CandidateSearch.search(text, 후보 120개)
      = canonicalText 검증 → 실제 Text 생성(77토큰 검사 포함) → 후보 전체 호환성 검증 → raw cosine 순위 → Top100 검사
   3. 반환된 Text Embedding으로 dimension·NaN/Inf·zero·L2 norm·profile SHA 확인
   4. 저장된 Audio vector 120개와 float64 cosine을 따로 계산해 결과와 대조(1e-5)
   5. CandidateSearch.search(text, []) → 0건이어야 함
   6. 저장되지 않은 revision을 섞은 검색 → CandidateValidationFailed여야 함
```

시간은 Text 생성기를 감싼 기록용 wrapper(`TimedGenerator`)로 나눴다.
- `after_text_db_and_checks` = 전체 − Text 생성
- 여기에는 `prepare_text_embedding`, DB 연결, 후보 검증, ranking과 그 검사가 포함된다.

**PASS 조건(문장별):** 위 1~6이 모두 기대대로 나오고 문제 목록이 비어 있어야 한다. 실패해도 기대값을 바꾸지 않고 그대로 기록한다. 이번 실행에서는 실패가 없었다.

## 관찰 (해석하지 않음)

95개 질의의 1위 후보는 아래처럼 일부 곡에 몰렸다.

| 1위 곡 | 질의 수 |
| --- | --- |
| cal-incompetech-lasting-hope | 48 |
| cal-commons-zero-project-missing | 11 |
| cal-commons-migfus20-background-music | 9 |
| cal-commons-zero-project-moon-waltz | 9 |
| 그 밖 | 18 |

1위 raw cosine 범위는 0.202–0.531이다. 이것이 음악적으로 적절한지는 이 검증의 범위가 아니다(미검증).

## 한계

- 음악적 적합도, 매핑 품질, 한국어 요청 의도와의 일치는 평가하지 않았다.
- 후보는 실제 Audio 30개를 4번 복제했다. 서로 다른 곡 120개의 분포와 다르다. 같은 vector 사본끼리의 동점은 musicId 순서로 정해진다.
- HTTP 경로는 아직 BLOCKED라 거치지 않았다. musicSimilarity, resultVersion, 오류 매핑은 검증 대상이 아니다.
- `RecommendationSearchService`는 빈 후보를 정책 미결정(C8)으로 거부한다. 그래서 0건 확인은 `CandidateSearch`에서 했다.
- 반복 실행 재현성(같은 문장의 vector가 실행마다 같은지)은 측정하지 않았다.
- 시간은 한 번 실행한 로컬 값이다. 동시성, 후보 수 변화, 운영 환경은 측정하지 않았다.

## 파일

| 파일 | 내용 |
| --- | --- |
| `canonical95.json` | 입력 문장 95개 (Main 확정본 복사, LF 사본 sha256 `9452efd2…26bb6`) |
| `results.json` | 문장별 결과, 요약, Audio 입력 identity (sha256 `90ca4ac07d30c903d7a6525c5e6ca3c3b33bf7e29675b4095893582989ccfcb7`) |
