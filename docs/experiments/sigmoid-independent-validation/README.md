# NSUAI-39 고정 Sigmoid 독립 분포 검증: 사전 등록

> **현재 적용하는 설계는 [사전 등록 v2](PREREGISTRATION_V2.md)다.** 아래는 실제 데이터로 실행한 적이 없는 v1 기록이며 본문은 그대로 보존했다. 현재 검증 도구는 v2만 지원한다. v2는 실험 설계의 버전이며 유사도 변환식의 버전이 아니다.

## 목적과 현재 상태

기존 Calibration에서 정한 Sigmoid 표시 점수 변환을 **다시 맞추지 않고** 새로운 실제 음악에 적용했을 때 점수 분포가 사전에 정한 기준을 만족하는지 확인한다. 이 문서는 데이터를 보기 전에 조건과 판정 기준을 고정하기 위한 사전 등록이다.

| 단계 | 내용 | 상태 |
| --- | --- | --- |
| 1단계 | 조건·기준 고정, 오프라인 검증 도구, 후보곡 메타데이터 조사 | 이 작업에서 작성 |
| 2단계 | 음원 취득, 임베딩 생성, 실제 분포 검증 | **미실행. 별도 승인 필요** |
| 3단계 | 사람의 청취 평가 | **미실행. 기준도 정하지 않음** |

지금까지 검증 도구는 합성 벡터로만 시험했다. 합성 벡터는 코드 테스트용이며 **실제 검증 결과가 아니다.** AI로 만든 더미 음원도 검증 데이터로 쓰지 않는다.

분포가 더 좋다고 해서 **추천 정확도가 더 좋은 것은 아니다.** 표시 점수는 확률이 아니다. 이 검증을 통과해도 v1으로 채택하거나 의미적 품질을 검증한 것은 아니다.

### 근거

- NSUAI-39의 남은 조건: threshold, breakpoint, 파라미터, 최종 식을 실험 근거로 정한다.
- [ADR-0008](../../adr/ADR-0008-music-similarity-transformation-and-ranking.md) D1·D2·D4·D5와 [ADR-0009](../../adr/ADR-0009-spring-canonical-search-input-mapping.md)
- Linear 서버 협의 012·016·017(Accepted). 017에서 변환식과 `resultVersion` 형식은 미정이다.
- [고정 변환 비교](../similarity-transform-comparison/README.md), [기존 독립 검증 제안](../similarity-transform-comparison/INDEPENDENT_VALIDATION_PROTOCOL.md), [NSUAI-54](../canonical-keyphrase-comparison/README.md)

기존 독립 검증 제안은 수정하지 않았다. 이 문서는 그중 분포 검증의 조건을 구체화한다. 기존 제안의 청취 평가 설계는 여기서 확정하지 않는다.

## 고정 조건

- **비교 수:** 12개 질의 × 30곡 = 360건
- **곡 구성:** POP, BALLAD, ROCK, HIPHOP, RNB_SOUL, JAZZ, ELECTRONIC, ACOUSTIC, CLASSICAL, TROT에서 각 3곡. 아티스트 30팀은 서로 달라야 하며 참여자도 겹치지 않아야 한다.
- **비교할 변환:** 기존 5개. 커밋된 `comparison.json`의 파라미터를 그대로 읽고 파일 SHA-256도 확인한다.
- **Sigmoid:** `100 / (1 + exp(-k(c-m)))`, `m = 0.25044742710888385`, `k = 16.433160890404157`. 두 값은 정확히 일치해야 한다.
- **파라미터 재학습 금지:** 검증 도구는 기존 파라미터 적합 함수를 가져오거나 호출하지 않는다. 어떤 판정이 나와도 다시 맞추지 않는다.
- **순위:** raw cosine만 사용한다. 값이 정확히 같으면 확정된 manifest 순서를 따른다. 이 순서는 오프라인 분석에만 쓰며 서비스의 동점 처리 정책이 아니다.
- **반올림:** AI API는 기존 합의대로 반올림하지 않은 점수를 유지한다. 이 실험의 반올림은 분석에만 쓰며 NumPy의 nearest/ties-to-even 방식을 따른다.

## 데이터 분리

| 데이터 | 용도 |
| --- | --- |
| Calibration 50곡 | 개발용 참고 자료. 독립 검증의 건수와 판정에 넣지 않음 |
| NSUAI-54 32곡 | 개발용 참고 자료. 독립 검증의 건수와 판정에 넣지 않음 |
| 새로운 실제 음악 30곡 | 2단계 독립 검증. 아직 확정하지 않음 |
| 합성 벡터 | 코드 테스트. 결과는 항상 `SYNTHETIC_ONLY` |

NSUAI-54의 32곡 중 30곡은 Calibration 곡이다. 나머지 `Cipher`(USUAN1100844)와 `Funkorama`(USUAN1100474)는 Calibration에도 있는 Kevin MacLeod의 곡이다. 도구는 이 두 곡도 중복으로 거부한다.

Calibration 원본은 기존 `load_evidence()`로 검증해 읽는다. 보고서에서는 별도의 `calibration_reference`에만 사용한다.

### 선곡 규칙

1. [후보곡 목록](candidate-tracks.md)은 최종 manifest가 아니다. **cosine을 하나라도 계산하기 전에 30곡을 확정하고, 점수를 본 뒤에는 바꾸지 않는다.**
2. Calibration 및 NSUAI-54와 다음 항목이 겹치면 사용할 수 없다: 파일 SHA-256, 공급자+곡 ID, ISRC, 정규화한 제목+아티스트, 아티스트.
3. `feat.`, 쉼표, 괄호 등으로 묶인 이름은 나누고 참여자도 아티스트로 본다. 이름을 많이 나누면 실제로는 다른 사람도 중복으로 거부할 수 있다. 이때 규칙을 풀지 않고 사람이 확인해 보고한다.
4. 자동 검사로는 모든 별칭, 공동 참여자, 리믹스 원본을 찾을 수 없다. 그래서 곡마다 사람이 확인한 기록이 필요하다.
5. 원본의 길이는 60초 이상이어야 한다. **디코딩한 원본의 한가운데에서 정확히 60초를 준비하고, 모델은 그중 처음 56초를 7초씩 겹치지 않게 8개로 나누어 사용한다.**
6. 이용 권리, 출처표기, AI 생성 근거가 불확실하면 선택하지 않는다. 다른 장르나 AI 생성 음원으로 빈자리를 채우지 않는다.

후보 조사에서는 17곡의 메타데이터를 확인했다. RNB_SOUL의 초과분 1곡을 빼면 장르당 3곡 기준으로 쓸 수 있는 곡은 16곡이고 14곡이 부족하다. 특히 BALLAD, ACOUSTIC, TROT는 확인된 곡이 없다. **30곡을 확정하기 전에는 실제 검증을 실행할 수 없다.**

## 질의와 그룹

정확한 문자열, 선택 조건, 그룹, UTF-8 SHA-256은 [`queries.json`](queries.json)에 있다. 이 파일의 SHA-256은 검증 도구에 고정돼 있다.

| 그룹 | 질의 | 의미 |
| --- | --- | --- |
| `current_event_input` | Q01~Q04 | 현재의 행사 추천 입력(행사 유형과 장르만 사용) |
| `post_nsu121_extended_input` | Q05~Q12 | NSU-121 이후의 확장 입력. Spring PR #263은 2026-11-30 기준으로 열려 있으며 **지금 사용할 수 있는 입력이 아니다.** |

| ID | 행사 유형 | 장르 | 분위기 | 템포 | 보컬 | 문장 |
| --- | --- | --- | --- | --- | --- | --- |
| Q01 | CORPORATE_EVENT | POP | - | - | - | pop music for a corporate event |
| Q02 | LOCAL_FESTIVAL | TROT | - | - | - | Korean trot music for a local festival |
| Q03 | CONCERT | ROCK, HIPHOP | - | - | - | rock or hip hop music for a concert |
| Q04 | SMALL_VENUE | BALLAD, JAZZ, ACOUSTIC | - | - | - | ballad, jazz, or acoustic folk music for a small cafe performance |
| Q05 | UNIVERSITY_FESTIVAL | ELECTRONIC | ENERGETIC | FAST | WITH_VOCALS | energetic fast-tempo electronic music with vocals for a university festival |
| Q06 | CAMPUS_EVENT | HIPHOP | CHEERFUL | MEDIUM | MALE_VOCALS | cheerful mid-tempo hip hop music with male vocals for a campus event |
| Q07 | WEDDING | JAZZ | CALM | SLOW | INSTRUMENTAL | calm slow-tempo instrumental jazz music for a wedding |
| Q08 | WEDDING | POP, BALLAD | ROMANTIC | MEDIUM | FEMALE_VOCALS | romantic mid-tempo pop or ballad music with female vocals for a wedding |
| Q09 | CONCERT | CLASSICAL | GRAND | - | INSTRUMENTAL | grand instrumental classical music for a concert |
| Q10 | SMALL_VENUE | RNB_SOUL | EMOTIONAL | SLOW | FEMALE_VOCALS | emotional slow-tempo R&B music with female vocals for a small cafe performance |
| Q11 | LOCAL_FESTIVAL | ACOUSTIC | CHEERFUL | - | WITH_VOCALS | cheerful acoustic folk music with vocals for a local festival |
| Q12 | UNIVERSITY_FESTIVAL | ROCK | ENERGETIC | FAST | MALE_VOCALS | energetic fast-tempo rock music with male vocals for a university festival |

### 매핑의 출처와 한계

- **출처:** `nsuCapstoneTeam/NSU_CAPSTONE` main `2a26e9b2a97cef9269f2ed794c6942227488b43a`의 `KeyphraseVocabulary.java`
- **상태:** `MAPPING_VERSION = 1`, `VERIFIED_MAPPING_VERSION = 0`. v1은 현재 구현이지만 **운영용으로 검증되지 않았다.**
- **자동 테스트:** Spring의 `KeyphraseMappingVersionTest`에 고정된 v1 출력 SHA-256 `fe06985eced7883bafe69bb3e0fa6a3c2fc34846ec02c064f447d1742d1289b7`을 Python 테스트에서 다시 계산한다. 같은 규칙과 저장된 조건으로 12개 문장도 만들어 비교한다. 매핑 구현은 테스트에만 있다.
- **확인하지 못한 것:** 이 테스트는 **규칙과 해시를 비교한 것이지 Java 실행 검증이 아니다.** JDK 25를 사용할 수 없었다. 해당 Spring commit의 main CI도 lint와 log-safety 테스트만 실행했다.
- **바뀔 수 있는 문구:** 트로트, R&B, 템포, 소규모 공연장 문구가 보류 중이거나 바뀔 수 있다. Q02, Q04~Q08, Q10, Q12가 해당한다. 매핑이 바뀌면 **v1 결과를 새 버전의 결과로 보고하지 않는다.** 이 30곡의 결과를 본 뒤에 매핑이 바뀌면, 이 곡들을 새 버전의 독립 데이터로 계속 쓸 수 있는지 **다시 결정해야 한다.**
- **이전에 사용한 질의:** Q07과 Q09는 NSUAI-54에서도 사용했다. 처음 쓰는 질의는 아니지만 Sigmoid 파라미터를 정하는 데는 쓰지 않았다.

## 판정 기준

아래 값은 사용자가 승인한 pilot 기준이다. 일반적으로 통하는 기준이거나 통계적으로 입증된 기준은 아니다. 부동소수점 반올림으로 판정이 바뀌지 않도록 정수 건수로 비교한다. **판정에는 항상 360건 전체를 사용한다.** 그룹별 결과는 판정에 쓰지 않는다.

### A. 정확성

하나라도 만족하지 못하면 `INVALID`다.

- 360개 비교가 모두 있고 raw cosine이 유한하며 `[-1, 1]` 안에 있다.
- 곡, 질의, 임베딩의 식별 정보가 올바르다.
- 고정 파라미터가 정확히 같다.
- 5개 변환 모두 점수가 유한하고 `[0, 100]` 안에 있으며, 단조성 위반과 순위 역전이 0건이다.
- 후보곡을 빼거나 순서를 바꿔도 남은 곡의 점수가 같다. 임베딩에서 다시 계산해 비교한다.

단조성은 `[-1, 1]`의 10,001개 점과 관측 데이터로 검사하며 수학적 증명을 대신하지 않는다. 정확히 0점이나 100점이 되는 포화와 단조성은 Sigmoid에서는 거의 당연히 문제가 없다. 따라서 구현 오류를 찾는 데만 쓰며 **채택 근거로 쓰지 않는다.**

### B. Sigmoid 점수 분포

세 기준을 모두 만족해야 한다. 하나라도 만족하지 못하면 `HOLD`이며 다시 맞추지 않는다. 점수는 반올림하기 전 값이고 모든 경계값을 포함한다.

| 항목 | 통과 조건 | 360건 기준 |
| --- | --- | --- |
| 중간 구간 | `10 <= s <= 90`이 60% 이상 | **216건 이상** |
| 양 끝 | `s <= 1` 또는 `s >= 99`가 5% 이하 | **18건 이하** |
| 소수점 첫째 자리 동점 | Sigmoid의 동점 쌍이 기존 clamp(baseline)보다 많지 않음 | 같은 데이터에서 Sigmoid `<=` baseline. **같아도 통과** |

동점 쌍은 질의별로 센 뒤 더한다. 질의마다 `30C2 = 435`쌍이고 12개 질의는 모두 5,220쌍이다.

### 판정

| 판정 | 조건과 다음 행동 |
| --- | --- |
| `SYNTHETIC_ONLY` | 합성 데이터로 선언된 경우. 지표가 좋아도 실제 검증 결과가 아님 |
| `INVALID` | A 실패 또는 입력 오류. 원인을 고쳐 기록한 뒤 **같은 입력과 기준으로** 다시 실행할 수 있음 |
| `HOLD` | A는 통과하고 B는 실패. 파라미터를 다시 맞추지 않음 |
| `DISTRIBUTION_PASS` | A와 B를 모두 통과. **분포 검증만 통과한 것**이며 v1 채택이나 품질 향상을 뜻하지 않음 |

- 파라미터를 바꾸면 이 30곡은 개발 데이터가 되며 새로운 holdout이 필요하다.
- 다른 변환의 결과가 더 좋아도 이 데이터를 보고 그 변환으로 바꾸지 않는다.
- 합성으로 선언한 입력이 거부되어도 판정은 `SYNTHETIC_ONLY`이고 오류가 기록되며 종료 코드는 1이다. manifest에서 데이터 종류를 읽을 수 없으면 `INVALID`다.

## 추가 보고 항목(판정에 사용하지 않음)

5개 변환 모두에 대해 전체 360건, Q01~Q04의 120건, Q05~Q12의 240건을 따로 보고한다.

- 반올림 전, 소수점 첫째 자리, 정수의 동점률. **정수 동점률은 UI 참고용이며 통과 기준이 아니다.**
- 각 보고서의 `query_ids`. 같은 보고서에 있는 질의별 목록은 모두 이 순서를 따른다.
- 질의별 분포와 양 끝 점수 비율
- Top1–Top5 점수 차이
- 정확히 0점인 건수와 100점인 건수

또한 전체 360건과 Calibration의 raw cosine 및 점수 분포(평균, 모집단 표준편차, 분위수)를 비교한다. Calibration 값은 참고용이며 이 검증의 결과가 아니다.

질의와 곡이 여러 번 쓰이므로 **360건은 서로 독립된 표본이 아니다.** 360개의 독립 관측처럼 신뢰구간이나 유의성을 해석하지 않는다.

## 2단계 입력 형식

입력 폴더에는 파일 4개가 있어야 한다. 검증 도구는 음원이나 모델을 열지 않고 네트워크도 사용하지 않는다.

```text
<bundle>/
├── manifest.json
├── audio-embeddings.npz
├── text-embeddings.npz
└── evidence.json
```

### `manifest.json`

| 필드 | 내용 |
| --- | --- |
| `schema_version` | `1` |
| `data_kind` | `independent_real` 또는 `synthetic` |
| `segment_rule` | `center_exact_60_seconds_model_uses_first_56_seconds` |
| `tracks` | 30곡. 배열 순서가 곡의 기준 순서 |

각 곡에는 아래 필드만 있어야 한다.

- **비어 있지 않은 문자열:** `track_id`, `title`, `artist`, `provider`, `provider_track_id`, `genre`, `source_url`, `license_url`
- **`contributors`:** 참여자와 리믹스·샘플 원작자 이름의 배열. 없으면 `[]`
- **`isrc`:** 올바른 ISRC 또는 `null`. 공백, 하이픈, 대소문자 차이를 없앤 뒤 비교한다. `isrc`와 ISRC 형식의 `provider_track_id`를 함께 비교해 서로 다른 두 곡에 같은 코드가 있으면 거부한다. 한 곡의 두 필드가 같은 것은 허용한다.
- **`source_sha256`, `prepared_sha256`:** 원본과 준비된 60초 음원의 SHA-256(소문자 64자리). 도구는 기록된 값만 검사하며 실제 음원과 대조하지 않는다.
- **`identity_review`:** 사람이 확인한 기록
  - `result`: `no_overlap_found`
  - `reviewed_on`: `YYYY-MM-DD`
  - `checked`: `artist_aliases`, `shared_contributors`, `remix_and_sample_sources`, `ai_generation_evidence`를 모두 포함한 배열
  - `notes`: 확인한 내용과 근거

### NPZ 파일

두 파일 모두 `allow_pickle=False`로 읽으며 아래 배열만 있어야 한다.

| 파일 | 배열 | 조건 |
| --- | --- | --- |
| `audio-embeddings.npz` | `embeddings` | `(30, 1024)`, `float32`, 유한값, L2 norm 1(`atol=1e-6`, 기존 Calibration과 같은 기준) |
| | `track_ids`, `prepared_sha256` | manifest의 값 및 순서와 일치 |
| `text-embeddings.npz` | `embeddings` | `(12, 1024)`, `float32`, 유한값, 0이 아닌 norm |
| | `query_ids`, `text_sha256` | `queries.json`의 값 및 순서와 일치 |

같은 파일에 모든 값이 정확히 같은 임베딩 행이 있으면 생성 과정이나 ID가 뒤섞였을 수 있으므로 거부한다(`0.0`과 `-0.0`은 같은 값으로 본다). 유사도 기준은 쓰지 않는다. 따라서 **값이 조금만 다르거나, 방향은 같고 크기만 다른 행은 찾지 못한다.** 예를 들어 크기만 다른 텍스트 행은 거부하지 않는다.

ID와 해시 배열은 object가 아닌 문자열 배열이어야 한다. raw cosine은 이 벡터들로부터 BLAS에 의존하지 않는 기존 binary64 `math.fsum` 방식으로 계산한다.

### `evidence.json`

| 필드 | 내용 |
| --- | --- |
| `schema_version` | `1` |
| `data_kind` | manifest와 같은 값 |
| `repository_commit` | 임베딩 생성에 쓴 전체 commit SHA. 도구는 형식만 검사함 |
| `queries_sha256` | 고정된 `queries.json` SHA-256: `63ba58470ed496be1e1eb754615985a84d7ee8b560381be351f8eb3c01b973e2` |
| `sha256` | 다른 입력 파일 3개의 이름과 SHA-256 |
| `audio_profile` | `model`, `model_version`, `checkpoint_revision`, `checkpoint_sha256`, `msclap_implementation`, `preprocessing_version` |
| `text_profile` | `model`, `model_version`, `checkpoint_revision`, `checkpoint_sha256`, `msclap_implementation`, `generation_version`, `embedding_generation_profile` |

두 profile의 `msclap_implementation`에는 `package_version`, `source_file_count`, `source_sha256`, `config_sha256`만 있어야 한다. 생성 metadata에 있는 같은 이름의 값을 옮기고, 그 안의 `config_file`은 넣지 않는다.

두 profile은 `app/embedding`의 상수에서 만든 `AUDIO_PROFILE`, `TEXT_PROFILE`과 정확히 같아야 한다. 이 상수를 가져와도 모델은 로드되지 않는다. `data_kind`와 profile(`msclap_implementation` 포함)은 제공자가 선언한 값이며 증명이 아니다. 도구는 실제 음원인지, 해당 모델과 MSCLAP 구현으로 생성했는지 증명하지 못한다. 2단계 생성 기록을 따로 검토해야 한다.

### 실행과 출력

```bash
python -m scripts.matching.validate_sigmoid_independent --bundle <bundle> --output <새 출력 폴더>
```

`--output`은 새 폴더이거나 빈 폴더여야 한다. 도구는 링크와 `..`를 실제 경로로 바꾼 뒤 다음 위치를 거부한다.

- 입력 폴더 자체, 그 안, 또는 입력 폴더를 포함하는 폴더
- 기존 evidence 폴더 3개(`audio-similarity-calibration`, `similarity-transform-comparison`, `canonical-keyphrase-comparison`)와 그 안

| 종료 코드 | 의미 |
| ---: | --- |
| 0 | 정확성 검사 통과. 판정은 `DISTRIBUTION_PASS`, `HOLD`, `SYNTHETIC_ONLY` 중 하나이므로 **보고서를 반드시 확인** |
| 1 | 입력 또는 정확성 오류. 오류만 담은 `report.json`을 저장하며 점수, 그래프, B 기준 결과는 만들지 않음 |
| 2 | 출력 위치를 사용할 수 없음. 파일을 쓰지 않음. 명령행 인자가 잘못된 경우도 포함 |

정상 실행하면 다음 파일이 생성된다.

- **`report.json`:** 판정, 기준별 결과, 추가 보고 항목, 입력·스크립트 SHA-256. `v1_adopted`는 항상 `false`, `semantic_quality`는 항상 `not_evaluated`다. `is_real_validation`은 `data_kind`가 실제 데이터로 **선언**됐고 정확성 검사를 통과했는지만 나타낸다.
- **`scores.csv`:** 360행(질의, 그룹, 곡, raw cosine, raw 순위, 5개 점수)
- **PNG 6개:** raw cosine 분포, 변환 곡선과 관측 위치, 변환별 점수 분포, 질의별 boxplot, 양 끝·정확히 0/100점 비율, 동점률. 합성 데이터 그래프에는 `SYNTHETIC DATA`가 표시된다.

matplotlib은 그래프를 그릴 때만 가져온다. 설치되어 있지 않으면 계산과 CSV·JSON 저장은 계속하고 `plots`에 `not_generated_matplotlib_unavailable`을 기록한다. 이 경우 2단계 결과물이 완전하지 않으므로 matplotlib이 있는 환경에서 다시 실행한다. 서비스 requirements는 바꾸지 않았다.

## 테스트

```bash
python -m pytest tests/matching/test_validate_sigmoid_independent.py -q
python -m pytest tests/matching/test_compare_similarity_transforms.py -q
python -m pytest tests -q
```

matplotlib이나 Pillow가 없으면 그래프 테스트는 건너뛴다. 운영체제에서 심볼릭 링크를 만들 수 없으면 링크 테스트도 건너뛴다. 새 테스트는 저장된 Sigmoid 값을 다시 계산해 비교하지 않으므로 PR #97의 `5 * 2**-52` 허용 범위를 쓰지 않는다. 이 범위는 모든 CPU에 적용되는 상한이 아니다. 구간의 경계는 Sigmoid를 역산하지 않고 점수 배열을 직접 넣어 시험한다.

## 한계

- **실제 결과가 아직 없다.** 테스트 통과는 검증 도구의 동작만 확인한 것이다.
- 12개 질의와 30곡은 작은 pilot이며 실제 요청이나 전체 음악을 대표하지 않는다. 장르별 3곡으로 장르 간 차이를 단정할 수 없다.
- v1 매핑은 운영용으로 검증되지 않았고 Java로 실행해 확인하지 않았다. 질의 일부는 NSUAI-54에서 이미 사용했고 일부 문구는 바뀔 수 있다.
- Calibration과 새 데이터는 질의, 음악, 생성 환경이 다를 수 있다. 분포가 달라져도 원인을 하나로 단정할 수 없다.
- 이름 자동 비교와 공개 메타데이터만으로 중복, 권리, AI 생성 여부를 모두 확인할 수 없다.
- Sigmoid는 순위를 바꾸지 않으므로 이 검증으로 추천 순위의 정확도를 평가할 수 없다.

## 다음 단계에 필요한 것

### 2단계

1. 부족한 곡을 찾고, 권리·장르·AI 생성 근거·중복을 사람이 확인한 뒤 음원 취득 승인을 받는다.
2. 취득한 원본의 길이와 SHA-256, 60초 준비 파일을 검증하고 **cosine을 계산하기 전에** 30곡 manifest를 확정한다.
3. 실행 전에 사용할 모델 자원(MSCLAP checkpoint, text encoder, tokenizer)의 **SHA-256이 저장소의 고정값과 같은지 확인한다.**
4. 매핑이 v1에서 바뀌지 않았는지 확인한다. 바뀌었다면 실행을 멈추고 보고한다.
5. 별도 승인을 받아 임베딩을 생성하고 실행 환경, 패키지, commit, 입력·결과의 SHA-256을 기록한 뒤 검증한다.

### 3단계

청취 평가의 질문, 표본, 평가자, 척도, 통과 기준, 제외·결측 처리 방법은 **아직 정하지 않았다.** 응답을 모으기 전에 별도 승인을 받는다. 블라인드 평가 중 곡과 아티스트를 숨기면서 CC 출처표기를 지킬 방법도 그때 정한다. 분포 검증을 통과했다는 이유로 이 과정을 생략하지 않는다.

이 작업은 운영 변환, API, ADR, 서버 계약, Linear를 바꾸지 않는다.
