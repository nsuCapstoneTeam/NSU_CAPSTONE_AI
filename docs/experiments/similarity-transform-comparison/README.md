# NSUAI-39 고정 표시 점수 변환 비교

## 범위와 결론

기존 Calibration 16 Query × 50곡 = 800 raw cosine을 재사용한 **오프라인 분포 비교**다. Production 변환을 변경하거나 v1을 선정하지 않았다. 모델·음원 다운로드, 재추론, 신규 청취 평가를 실행하지 않았다. Ranking은 raw cosine 내림차순이며 표시 점수로 재정렬하지 않는다. 최대 100곡 정책도 그대로다.

후속 독립 평가의 우선 비교 후보로 **고정 sigmoid**를 제안한다. 관측 데이터에서 정확한 0·100 포화와 정확값 동점이 없고, 소수점 1자리 동점 비율이 가장 작았다. 이는 의미적 적합성 또는 추천 정확도 개선의 근거가 아니다. 이론적 선형도 정확값 동점이 없지만 관측 범위를 압축하고 정수 반올림에서 동점이 늘었다. 최종 채택은 별도 승인 및 독립 평가가 필요하다.

## 입력 무결성과 재현

입력 위치: `../audio-similarity-calibration/`. 이전 evidence를 변경하지 않았다.

- Audio NPZ `(50,1024) float32`, Text NPZ `(16,1024) float32`의 SHA-256, finite, ID 중복·순서, manifest·active Query 순서, Audio decoded content digest를 확인한다.
- manifest와 Query 파일의 hash를 기존 evidence와 대조한다. 입력별 전체 hash는 `comparison.json/input_sha256`에 기록한다.
- 기존 Text embedding을 L2 정규화한 후 Audio embedding 전치행렬과 곱한다. 최초 로컬 float32 BLAS 실행은 기존 JSON 대비 최대 절대 오차 **0**이었다. 이 값은 해당 실행 환경의 진단이며 다른 CPU kernel의 bitwise 재현 보장이 아니다. 현재 검증은 BLAS에 의존하지 않는 Python binary64 `math.fsum`·`math.sqrt`의 독립 reference를 사용하며 기존 절대 오차 `1e-7`, 상대 오차 0 기준을 그대로 유지한다. 원본 JSON byte SHA-256도 고정해 허용 오차 안의 데이터 변조까지 거절한다. 실제 점수 지표는 기존 JSON의 고정 raw 값을 사용한다.
- 모든 Query의 50곡 raw ranking ID·순서·값을 확인한다. 기준선 100점 59건을 확인한다.
- Audio content digest: `5df11eec6c0046ccb61cda9f36138d504a0056398cffcba53f5202bcd1595d0e`.
- raw JSON SHA-256: `457154066e63df37c3f4afa874d1a72506f0944ada6d187ea0dc712c8f7e38da`.
- Audio NPZ SHA-256: `f342f0f355ef7fcd22ec1444f30c54708971cd0530297c2aee81862d3dd87943`.
- Text NPZ SHA-256: `eb370847471982448e0532665729ecd834a0fabd61fc4541ab15c710db497a1f`.

Raw 범위 `0.0022089295~0.5958193541`, 평균 `0.2483774153`, 모집단 표준편차 `0.1018229760`.
기존 16 Query는 synthetic 행사 문장이며 현행 Spring canonical mapping 조합과 다르다. 이전 Calibration 입력 승인과 현재 서비스 계약을 혼동하지 않는다. 기존 Audio 전처리·model provenance는 원본 evidence를 따르며 현재 생성 정책의 성능 검증으로 확장하지 않는다.

## 재현 방법 및 환경

Repository 루트에서 다음을 실행한다.

```bash
# 실험용 plotting 의존성. 서비스 requirements에는 추가하지 않았다.
python -m pip install matplotlib==3.10.8
python -m scripts.matching.compare_similarity_transforms
python -m pytest tests/matching/test_compare_similarity_transforms.py -q
```

`--input`과 `--output`으로 별도 경로를 지정할 수 있다. 기존 입력 폴더와 그 하위에는 출력할 수 없다. 기본 출력은 이 디렉터리다. 재실행 시 이 실험의 생성 산출물만 갱신한다.

실행은 기존 `nsu-capstone-ai:dev` 이미지 기반 전용 컨테이너 `nsuai39-comparison-runtime`을 사용했다. Python 3.11, NumPy 1.26.4, Matplotlib 3.10.8이다. 정확한 Python patch 버전, source 기준 Commit 및 script SHA-256은 `comparison.json/provenance`에 기록한다. 생성 직전의 Commit과 실행한 script hash를 분리하여 아직 Commit되지 않은 실험 코드도 식별한다. 그래프는 Matplotlib Agg backend로 생성한다. 폰트·렌더러 환경이 달라지면 PNG byte hash는 달라질 수 있으나 JSON·CSV 수치는 고정된다. 선택적 formatter Black 25.12.0은 이 두 신규 Python 파일에만 사용했다.

## 함수와 고정 파라미터

`c`는 raw cosine, `clamp`는 `[0,100]` 제한이다. 분위수는 NumPy 기본 linear interpolation으로 전체 800개에서 **한 번만 산출**하고 고정한다. Query별·요청별·후보별로 다시 fitting하지 않는다. Calibration 분위수는 사람의 평가값이나 percent relevance가 아니다.

| 후보 | 정의 및 고정 파라미터 | 특성 |
| --- | --- | --- |
| baseline | 기존 `normalize_semantic_score(c)` = clamp(250c) | 기울기 250, c≤0/≥0.4에서 평탄 |
| theoretical_linear | 50(c+1), c∈[-1,1] | 기울기 50, 이론 범위에서 엄격 증가 |
| quantile_linear | clamp(100(c-L)/(U-L)), L=0.09503325112164021, U=0.4218072146177292 | 내부 기울기 약306.02, 양 끝 평탄 |
| piecewise | knots=[0.09503325112164021,0.1733742654323578,0.24326550215482712,0.318283386528492,0.4218072146177292] → [0,25,50,75,100], 구간별 선형 보간 | 연속·비감소, 양 끝 평탄, 내부 기울기는 25/각 knot 간격 |
| sigmoid | 100/(1+exp(-k(c-m))), m=0.25044742710888385, k=16.433160890404157 | global Q10→10, Q90→90; 수학적으로 엄격 증가, 양 끝 압축 |

Sigmoid 계산은 `exp(-abs(z))`를 사용해 overflow를 피한다. 수학적 엄격 증가와 finite precision의 동점을 구분한다. 실제 800개 및 domain grid의 결과를 JSON에 기록한다. 모든 입력은 finite `[-1,1]`이어야 한다. NaN·Infinity·범위 밖·퇴화 분위수·잘못된 파라미터는 거절한다. 관측 범위 밖도 고정 함수를 적용하며 extrapolation fitting은 하지 않는다.

## 정량 결과

표준편차는 모집단 기준 `ddof=0`이다. 모든 후보에 동일한 800개를 적용했다. JSON에는 min/max를 포함한 0·5·25·50·75·95·100 분위수, 10점 단위 histogram, Query별 평균·표준편차·최솟값·최댓값도 있다. Histogram은 왼쪽 포함·오른쪽 제외이며 마지막 `[90,100]`은 오른쪽도 포함한다.

| 후보 | 평균 | 표준편차 | 0점 | 100점 | ≤1점 | ≥99점 | 평균 Top1–2 간격 | 평균 Top1–5 간격 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline | 61.0982 | 23.4145 | 0 | 59 (7.375%) | 1 | 66 | 1.6133 | 10.6894 |
| theoretical_linear | 62.4189 | 5.0911 | 0 | 0 | 0 | 0 | 2.5286 | 6.0452 |
| quantile_linear | 46.5499 | 28.5371 | 40 (5%) | 40 (5%) | 43 | 42 | 3.0035 | 16.2733 |
| piecewise | 49.5834 | 29.5845 | 40 (5%) | 40 (5%) | 43 | 42 | 2.3714 | 13.8840 |
| sigmoid | 48.6017 | 29.0128 | 0 | 0 | 0 | 4 | 2.8089 | 14.3692 |

`≤1/≥99`는 엄밀한 endpoint 포화와 구분한 near-tail 지표다. 각 건수/800이 비율이다.
두 quantile 후보는 상단 포화를 59→40으로 줄였지만 하단 40건 포화를 새로 만든다. 포화 제거의 일반 해법으로 해석할 수 없다. Piecewise는 중앙 구간을 확장하지만 anchor 의미는 분포 탐색에 한정된다. Sigmoid는 관측 양 끝을 부드럽게 압축하고 정수 반올림하면 여전히 동점을 만든다.

### 동점과 반올림

정확값은 binary float64의 `==`이며 epsilon 동점이 아니다. 반올림은 NumPy의 nearest/ties-to-even으로 소수점 1자리 또는 정수에 적용한다. 브라우저·Spring의 표시 반올림 정책 확정이 아니며 다른 방식은 후속 응답 계약에서 확인한다. Query별 동점 pair 수는 각 동일값 그룹의 `n(n−1)/2` 합계, 분모는 `50C2=1225`; 아래는 16 Query 비율의 평균이다. global 고유 표시 점수 개수와 Query별 pair 수도 JSON에 별도 기록한다.

| 후보 | 정확값 pair 동점률 | 소수점1자리 | 정수 | Top1=Top2 Query 수: 정확/1자리/정수 |
| --- | ---: | ---: | ---: | --- |
| baseline | 0.8776% | 1.0765% | 2.3878% | 10 / 10 / 11 |
| theoretical_linear | 0% | 0.6786% | 7.2143% | 0 / 0 / 4 |
| quantile_linear | 0.8622% | 1.0255% | 2.0051% | 9 / 9 / 9 |
| piecewise | 0.8622% | 1.0510% | 1.9490% | 9 / 9 / 9 |
| sigmoid | 0% | 0.1378% | 1.3469% | 0 / 0 / 2 |

모든 후보의 raw-order inversion 0건. Clamp는 순서를 역전시키지 않지만 동점으로 엄격한 구분을 잃는다. 그대로 raw ranking을 보존하므로 표시 점수 tie breaker가 필요하지 않다. 후보 추가·제거·순서 변경 후 동일 cosine 점수가 동일한지 테스트한다. 유효 범위 `[-1,1]` 10,001점 grid에서 비감소 위반 0건과 `[0,100]` 범위를 확인한다. 이 grid만으로 수학적 증명을 대신하지 않으며 위 함수 정의와 제약조건이 단조성을 보장한다.

## 산출물과 그래프

- `comparison.json`: provenance, input hashes, 고정 파라미터, 지표, Query별 결과, domain 검사.
- `scores.csv`: 800행, Query·곡 ID·raw rank·cosine·후보별 정확 점수. raw rank 순서로 출력한다.
- `01_raw_histogram.png`: 원본 분포.
- `02_candidate_curves.png`: 공통 비교 구간의 후보 곡선.
- `03_full_domain.png`: 유효 cosine 전체 범위 곡선.
- `04_observed_domain.png`: 실제 관측 범위 곡선.
- `05_score_histograms.png`: 동일 구간의 점수 histogram.
- `06_query_boxplots.png`: Query별 분포.
- `07_saturation.png`: 정확 0·100 포화율.
- `08_ties.png`: 정확값·반올림별 동점률.
- `09_top5.png`: 16 Query의 raw Top1–5 점수.
- `10_top_gaps.png`: 상위 간격 분포.

JSON·CSV·모든 그래프는 동일한 `scores` 배열에서 생성된다. 함수 정의·고정 파라미터·표본수·조건을 각 그래프 하단과 PNG metadata에 기록한다.

## CI 수치 재현 문제와 수정

PR #95 첫 CI에서 float32 matrix와 원본 raw의 차이가 기존 `1e-7` gate를 초과했다. 원본 NPZ·JSON hash는 동일했다. 독립 프로세스에서 `OPENBLAS_CORETYPE`만 변경해 다음 최대 절대 차이를 재현했다.

| float32 kernel | 원본 raw 대비 최대 차이 |
| --- | ---: |
| 기존 로컬 기본 kernel | 0 |
| Haswell | 1.4901161193847656e-7 |
| Prescott | 5.960464477539063e-8 |
| Sandybridge | 1.7881393432617188e-7 |

같은 float32 입력도 BLAS reduction 순서에 따라 달라지므로 이 matrix를 그대로 원본 검증 기준으로 사용할 수 없었다. 허용 오차를 확대하지 않고 reference 계산을 분리했다. `math.fsum`으로 binary64 제곱합과 정규화 후 내적을 계산한 독립 reference의 원본 대비 최대 차이는 **9.109150345132377e-8**로 기존 `atol=1e-7, rtol=0`을 통과한다. 현재 float32 BLAS 차이는 `comparison.json/numerical_validation`의 diagnostic 항목으로만 기록한다.

binary64 reference 자체의 roundoff는 `u=eps64/2`, `gamma_n=n*u/(1-n*u)`, `n=3*d+16`, `d=1024`로 정규화·내적의 일반 순차 연산까지 보수적으로 포함한 `gamma_n * sum(abs(products))` 상한을 계산한다. 이 데이터의 최대 상한은 **2.581100997275326e-13**이며 기존 gate의 여유보다 훨씬 작다. `fsum`은 일반 누적합보다 오차를 줄이지만 해당 보수적 상한을 유지한다. 이 bound는 reference의 정밀도 근거이며 raw 허용 오차를 새로 설정하는 기준이 아니다. 실제 gate는 변경하지 않은 `1e-7` 검사와 원본 raw byte SHA pin이다.

원본 matrix·ranking을 함께 `1e-10` 변경해 수치 gate를 통과할 수 있는 경우도 byte hash가 거절한다. `1e-5` numeric corruption은 hash 검사 전에 수치 검증이 거절한다. ranking 누락·중복·순서·값 변경 검사는 hash 이전에 실행되어 기존 검증 의미를 유지한다. 알려진 `.6/.8` cosine reference 및 float32 진단 변화와 reference gate의 독립성도 테스트한다. 원본 evidence나 production 점수 함수는 수정하지 않았다.

## 검증 결과

- 최초 신규 단위 테스트는 **31 passed**였으며 CI 수치 검증 수정 후 **35 passed**, Main 독립 실행도 **35 passed**다. Haswell·Prescott·Sandybridge kernel의 독립 프로세스에서도 각각 **35 passed**다. JSON 지표와 CSV의 800개 ID·raw rank·cosine·5후보 점수를 고정 파라미터로 재계산해 대조한다.
- 최초 전체 회귀는 **922 passed, 4 skipped, 1 warning** (181.57초)이었으며, CI 수치 검증 수정 후 최종 전체 회귀는 **926 passed, 4 skipped, 1 warning** (171.42초)이다. 기존 PostgreSQL 18+pgvector 격리 DB에서 `RUN_EMBEDDING_DB_TESTS=1`, `RUN_AUDIO_POSTGRES_VALIDATION_TESTS=1`, `RUN_IDENTITY_MIGRATION_TESTS=1`을 활성화했다. NSUAI-43·44·45·46·47, 저장·검색·Health 회귀를 포함한다. DB 변경 기능을 새로 추가하지 않았다.
- Container의 skip 3건은 Docker Compose CLI 부재다. Main이 기존 Windows Python311 및 Docker PATH로 `python -B -m unittest discover -s tests/core -p test_compose_config.py -v`를 별도 실행해 **3 tests OK**를 확인했다. 이를 container에서 실행됐다고 표현하지 않는다.
- 나머지 skip 1건은 pinned GPT-2/MSCLAP 자원 다운로드가 필요한 opt-in 테스트다. 모델 다운로드·실제 checkpoint inference는 이번에 수행하지 않았다.
- 경고 1건은 기존 FastAPI TestClient의 Starlette/httpx deprecation이다. 신규 실험 코드 경고가 아니다.
- 같은 환경에서 CLI를 다시 실행해 JSON·CSV·PNG 10개, 총 12개 생성 파일의 SHA-256이 모두 동일함을 확인했다. Main도 최초 `--output /tmp/nsuai39-main-independent`, CI 수정 후 `--output /tmp/nsuai39-main-revised`로 독립 재현해 각 시점의 12개 파일 byte SHA-256 일치를 확인했다. source script SHA-256과 `comparison.json/provenance`가 일치한다. 그래프 10개를 Worker와 Main이 각각 시각 검토했다. 이번 수치 검증 수정으로 점수·그래프는 변하지 않았으며 JSON의 수치 진단과 provenance만 갱신했다.
- `git diff --check` 통과. 기존 raw evidence, production normalization·ranking·HTTP·DB schema는 변경하지 않았다.

## 의미적 한계와 후속 작업

현재 결과는 Calibration 재사용 분석이며 독립 Validation이 아니다. 이전 청취 평가는 96 pair×3명=288건의 요약만 보존돼 있다. 평가자별 CSV·원래 배정표·blind 자료가 없어 새 함수의 사람 평가 상관이나 평가자 일치도를 재계산할 수 없다. 삭제된 자료를 복원하지 않았다.

엄격 단조 변환은 동일 raw 순서를 유지하므로 사람 평가와의 Spearman·Kendall 상관이 동일할 수 있다. Clamp·반올림으로 동점이 바뀌면 상관이 바뀔 수 있지만 그것만으로 의미적 정확도 향상을 주장할 수 없다. 분포 확대·포화 감소·상위 간격 확대는 모델의 추천 정확도 개선이 아니다.

다음 절차는 `INDEPENDENT_VALIDATION_PROTOCOL.md`에 명시한다. 먼저 현재 후보 파라미터와 평가 계획을 고정하고 현행 canonical Query·독립 음악·실제 평가자로 pilot을 수행한다. Production v1 채택, normalization 변경, mappingVersion/resultVersion 계약, HTTP 구현은 이번 범위 밖이다. NSUAI-39의 최종 선정 근거가 모두 충족됐다고 판단하거나 Done 처리하지 않는다.
