# DB에 저장된 음악으로 Top5 검색

## 새 ADR-0007 개발/검증의 입력 선행조건

FMA Historical PoC의 핵심 실험 근거는 Markdown으로 보존하고, 원본·manifest·상세 결과는 2026-10-09 Cleanup에서 삭제한다.
새 개발/검증에는 **56~60초(양 경계 포함) 입력**을 사용한다.
[Phase A](../experiments/audio-highlight-phase-a/README.md)의 6곡·60초 fixture와 Phase A 범위 출처·라이선스 확인은 완료됐다. [실제 6곡 MSCLAP 생성 경로 기술 검증](../experiments/audio-highlight-msclap-validation/README.md)과 [PostgreSQL/pgvector 통합 검증](../experiments/audio-embedding-postgres-validation/README.md)은 2026-10-09 완료했다. 통합 검증은 승인된 `abs=1e-6`, `rtol=0` cosine 수치 parity와 별개인 정확한 ranking parity를 적용했다. 이는 사용자 표시용 0~100 calibration이나 검색 품질 검증을 완료했다는 뜻이 아니다.
기존 FMA를 임의 반복·padding해서 새 검증 입력으로 바꾸지 않는다.

다른 Dataset의 권리·길이 확인 → 새 생성 규칙/metadata 검증 → 개발 벡터 대상·새 입력 매핑 확인 →
개발/테스트 벡터 삭제·재생성 → 저장/검색 검증 순서를 따른다.
적격 입력을 준비하기 전에 기존 벡터를 삭제하지 않는다.
세부 의존 순서는 [Roadmap Phase 3](../AI_DEVELOPMENT_ROADMAP.md)을 따른다.
ADR-0007의 정책·Decision은 그대로이며 Dataset 절차는 Roadmap/Guide에서 관리한다.


현재 DB 검색은 query 음악도 저장 시와 같은 공통 AudioEmbeddingGenerator로 생성합니다.
56~60초 validation 후 처음 56초를 7초 × 8개 non-overlap Chunk로 나누고,
MSCLAP batch Embedding → Chunk L2 → Mean Pooling(N=8) → Final L2 순서로
단일 대표 벡터를 만듭니다. 아래 실제 검증 결과와 저장된 개발 벡터는 이전 generation의 historical 기록입니다.

현행 서비스 정책은 [Accepted 012](https://linear.app/nsu-capstone/document/012-clap-음악-유사도-기반-곡-추천-흐름-c7c809f92cba)를 따른다.
Spring은 ACTIVE `(musicId, audioRevision)` pair를 수집한 뒤 Eligibility로 필터링하고 최종 통과 pair를 AI에 전달한다. AI는 모든 후보 검증이 성공한 경우에만 raw cosine 순으로 최대 100곡을 반환한다.
Spring은 순서를 유지한다. 후보 입력 상한은 아직 미정이며 NSUAI-15의 성능·메모리·동시성 실측 후 정한다. 입력 후보 전체 전달과 결과 최대 100곡 반환은 별개의 기준이다.
revision 저장 identity, 후보 호환성 판정과 후보 제한 내부 검색을 제공한다. ACTIVE 선택과 업무 HTTP 흐름은 아직 미구현이다.
현재 기본 Top5·실험 수치는 변경하지 않는다. [연동 계약](../api/AUDIO_SYNC_BACKEND_HANDOFF.md)을 참고한다.

음악 파일을 입력으로 받아 PostgreSQL에 저장된 Audio 임베딩 후보와 비교합니다.
검색 입력은 공통 생성기로 한 번 임베딩하고, 후보 파일은 다시 읽거나 추론하지 않습니다.
현재는 곡 단위 CLI이며 백엔드 API·아티스트 집계·행사 종합 적합도는 포함하지 않습니다.

## 처리 흐름과 이유

```text
행사 관계자의 음악 파일
 → 공통 AudioEmbeddingGenerator.generate()
 → 읽기 전용 DB 트랜잭션
 → 호환되는 등록 음악의 벡터만 선택
 → 입력 파일과 SHA-256이 같은 행 제외
 → pgvector 코사인 거리 계산·정렬
 → 상위 5곡과 임시 표시 점수 반환
```

서비스 흐름을 가정하면 후보는 아티스트가 등록해 저장한 음악입니다.
현재 개발 DB의 `dev-*` 음악 ID는 검증용이며 실제 백엔드 음악 등록과 연결하지 않았습니다.

`app/matching/database_audio_search.py`는 입력 생성·DB 호출·점수 반환을 연결합니다.
`app/repository/embedding_repository.py`의 `search()`는 후보 선택과 SQL 계산을 담당합니다.
`scripts/matching/search_database_audio.py`는 CLI 인자·출력·실패 종료 코드를 담당합니다.

### 후보의 생성 조건 확인

현재 개발용 Audio-to-Audio `search()`는 입력 Audio와 저장 Audio의 전체 생성 profile을 비교합니다.
운영 후보를 Text 검색 공간과 대조하는 NSUAI-30은 `text_audio_profiles_compatible()`를 사용해
공유 MSCLAP 모델·버전, checkpoint revision·SHA, implementation/config, dimension,
패키지 및 허용된 Audio `preprocessing_version`을 확인합니다. `device`는 generation profile과
그 SHA에 provenance로 보존하지만 Text↔Audio 호환 조건에서는 비교하지 않습니다.
동일 차원만으로 다른 모델의 벡터를 비교하지 않습니다. source SHA-256과 원본 길이는
파일별 metadata이며 공통 profile 호환 조건이 아닙니다.
revision이 확인되지 않은 체크포인트는 기존 생성기의 한계가 그대로 적용됩니다.
파일 경로나 원본 음악 파일의 존재 여부는 DB 후보 검색에 필요하지 않습니다.

NSUAI-30은 요청된 `(music_id, audio_revision)` pair를 한 번의 batch query로 확인합니다.
호환 profile이 하나인 후보는 `(music_id, audio_revision, embedding_id, generation_profile_sha256)`로
전달하고, 누락·비호환·복수 profile 및 입력 중복은 내부 진단 상태로 돌려줍니다.
이 검사는 Spring이 보낸 ACTIVE 후보를 새로 판정하거나 최신 revision을 선택하지 않습니다.
NSUAI-30은 전체 요청의 성공/실패를 결정하지 않습니다. [Accepted 017](https://linear.app/nsu-capstone/document/017-spring-canonical-검색-입력-기반-ai-recommend-server-요청응답-계약-f96a57425124)에 따라 내부 서비스 `CandidateSearch`(NSUAI-48 선행 구현)가 모든 진단을 확인하고, 하나라도 COMPATIBLE이 아니면 ranking을 호출하지 않고 전체 요청을 실패시킵니다. 업무 HTTP 연결은 아직 구현 전입니다.
100개 중 3개 invalid인 경우 97개 반환, 500개 중 일부 invalid인 경우 나머지에서 Top100 반환 모두 정상 부분 응답으로 허용하지 않습니다. 성공 응답 수는 min(전달 후보 pair 수, 100)이며 개수 검사로 전체 후보 검증을 대신하지 않습니다.
AI HTTP status/code, retryable 값 및 invalid pair/reason의 외부 schema는 미확정입니다. Spring 사용자용 503과 AI 내부 오류 mapping을 구분합니다.

### 추천 후보 제한 검색

NSUAI-31의 `AudioEmbeddingRepository.rank_candidates(connection, candidates, text_embedding_result)`는
NSUAI-30이 반환한 `CompatibleCandidate` 목록과 기존 MSCLAP Text Embedding 결과를 받습니다.
개발용 전체 Audio 검색 `search()` 및 Text 전체 검색 `search_audio()`와 별도 내부 경로입니다.

SQL은 `embedding_id`, `music_id`, `audio_revision`, `generation_profile_sha256` 네 값을 모두 JOIN하고,
차원이 일치하는 행만 `MATERIALIZED` 후보 집합으로 확정한 뒤 pgvector `<=>`로 계산합니다.
정확한 identity가 사라지거나 일치하지 않으면 대체 revision/profile을 선택하지 않습니다.
전체 profile 호환성 판정은 NSUAI-30 책임이며 여기서 반복하지 않습니다.
`CandidateSearch`는 전체 후보 진단이 성공한 경우에만 이 ranking을 호출하며, 두 조회에 같은 REPEATABLE READ snapshot을 사용합니다. 이 SQL의 snapshot에서 identity 소실이나 차원 변경으로 요청한 행이 하나라도 빠지면 정상 부분 응답 대신 실패시킵니다. 자세한 내용은 [전체 후보 검증과 순위 연결](#전체-후보-검증과-순위-연결)을 참고하세요.

`raw_cosine = 1 - cosine distance`를 변환·클램프 없이 내부 순위 값으로 보존합니다.
`raw_cosine DESC`, `music_id COLLATE "C" ASC`, `audio_revision ASC`, `embedding_id ASC` 순으로 정렬합니다.
동점 기준은 결과 재현성을 위한 내부 정렬이며 음악 선호를 추가하지 않습니다.
최대 100개를 반환하고 `rank`는 1부터 연속 부여합니다. 요청별 `limit`은 받지 않습니다.
결과에는 네 identity와 `rank`, `raw_cosine`만 포함하며 외부 응답 DTO는 만들지 않습니다.

입력 후보가 비면 DB 조회 없이 빈 목록을 반환하고, 중복 identity는 SQL에서 결과를 증식시키지 않습니다.
벡터를 Python으로 가져오지 않으며 거리 계산·정렬·반환 상한은 한 번의 DB query로 처리합니다.
아래 개발용 검색의 동일 파일 제외 및 임시 표시 점수 처리는 이 추천 경로에 적용하지 않습니다.

SQL은 호환 후보를 `MATERIALIZED` CTE로 먼저 확정합니다. 차원이 다른 벡터가
거리 계산에 들어오는 것을 막기 위해서입니다. 후보 수와 순위도 한 SQL 스냅샷에서 계산합니다.

### 전체 후보 검증과 순위 연결

`app/matching/candidate_search.py`의 `CandidateSearch.search(canonical_text, candidates)`는 검증과 순위를 잇는 NSUAI-48의 내부 선행 구현입니다. HTTP 업무 API와 NSUAI-48·49의 전체 완료를 뜻하지 않습니다.

```text
canonicalText 허용 문자 검사 + 후보 형식 검사와 불변 복사
 → MSCLAP Text Embedding 생성 + 결과 구조 검사 (DB 연결 없음)
 → DB 연결, SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY
 → 전체 후보 진단 (이 첫 조회에서 snapshot 생성)
 → 하나라도 COMPATIBLE이 아니면 CandidateValidationFailed, ranking 호출 안 함
 → 같은 connection에서 ranking + 결과 검사
 → 트랜잭션이 정상 종료되면 CandidateRankingResult 목록 반환
```

- canonicalText는 017의 허용 문자(ASCII 영문자, 공백, `&`, `-`, `,`)만 받으며 원문을 바꾸지 않고 전달합니다. 77토큰 초과는 기존 생성기가 자르지 않고 encode 전에 거부합니다. Text Embedding은 DB에 저장하지 않습니다.
- `CandidateValidationFailed`의 메시지는 `candidate_validation_failed`로 고정하고, 전체 진단은 내부 속성 `diagnostics`에만 보존합니다. 같은 pair가 중복되면 Repository의 DUPLICATE 진단 때문에 전체 실패하며, 이것으로 외부 중복 정책을 정하지 않습니다.
- 진단이 요청과 맞지 않으면 `candidate_diagnostics_mismatch`, 순위 결과의 개수·identity·중복·rank·순서가 맞지 않으면 `candidate_ranking_mismatch`로 실패합니다. 모두 HTTP 오류 코드가 아닌 내부 코드입니다.
- 생성 오류와 DB 오류를 빈 결과로 바꾸지 않고, 자동으로 재시도하지 않습니다.

삭제와 변경에 관한 보장은 두 가지로 나뉩니다.

- **A. 한 요청의 일관성:** 진단과 ranking은 첫 후보 검증 SQL 시점의 같은 snapshot을 사용합니다. `SET TRANSACTION`만으로는 snapshot이 생기지 않습니다. snapshot 이후에 commit된 삭제, 벡터 변경, 새 revision·profile 등록은 진행 중인 요청에 영향을 주지 않습니다. 따라서 snapshot 이후 삭제된 곡이 그 요청의 결과에 포함될 수 있으며, 진행 중인 요청을 취소하지 않습니다.
- **B. 삭제 이후 요청:** 삭제 commit 이후 **시작된 snapshot**은 그 곡을 DELETED로 진단해 전체 요청을 거부합니다. 요청이 먼저 들어왔더라도 추론 중 삭제가 commit됐다면 여기에 해당합니다.

두 보장은 AI 응답 이후의 변경을 막지 못합니다. **Spring은 [012](https://linear.app/nsu-capstone/document/012-clap-음악-유사도-기반-곡-추천-흐름-c7c809f92cba) §5.2에 따라 AI 응답을 받은 뒤 삭제 여부와 ACTIVE revision을 확인해, 해당 곡을 제외하고 순위를 다시 매겨야 합니다.** Spring을 포함한 이 전체 흐름은 아직 검증되지 않았습니다.

검색은 행 잠금을 잡지 않아 삭제·등록 writer의 행 잠금과 서로 기다리지 않습니다. 다만 일반 SELECT처럼 조회한 relation에는 트랜잭션이 끝날 때까지 `AccessShareLock`을 잡으므로 `ACCESS EXCLUSIVE` 잠금이 필요한 DDL과는 충돌합니다. 공통 연결의 SQL별 30초(`statement_timeout`)와 lock 대기 5초(`lock_timeout`) 제한은 모델 추론까지 포함한 요청 전체의 timeout이 아닙니다.

#### 수치 안전성과 남은 위험

`raw_cosine`이 NaN, Infinity 또는 [-1, 1] 범위 밖이면 `invalid_database_cosine`으로 전체 요청을 실패시킵니다. 허용 오차를 두거나 값을 보정하지 않으며, 테스트의 `1e-6`은 비교에만 사용합니다. 저장 벡터와 query가 모두 `1e30` 성분을 가지면 pgvector 결과가 NaN이 되고 내림차순에서 1위가 되는 것을 합성 벡터로 확인했습니다.

**유한하지만 틀린 cosine은 찾지 못합니다.** 별도의 합성 벡터 실험에서 `1e30` 크기의 벡터와 일반 벡터를 비교한 값은 올바른 약 0.707 대신 0.0이었고, `1e-30` 크기의 query에서는 1.0이 나왔습니다. 실제 MSCLAP 출력에서 관측된 현상은 아닙니다. norm 정책은 바꾸지 않았으므로 잔여 위험으로 남아 있습니다.

### 후속 연동(NSUAI-33·34·40)

`CandidateSearch`는 `CandidateRankingResult` 목록만 반환합니다. 아래는 후속 작업에 필요한 정보의 현재 위치이며, 이 연동은 아직 구현하지 않았습니다.

| 정보 | 출처 | DB snapshot | 현재 반환 여부 |
| --- | --- | --- | --- |
| 전체 진단 | `check_candidate_compatibility()` | 안 | 성공 시 반환하지 않음. 후보 검증 실패 시에만 `CandidateValidationFailed.diagnostics`에 보존 |
| Text profile | 추론 결과에서 `prepare_text_embedding()`으로 파생 | 밖(무관) | 반환하지 않음. 진단과 ranking에 쓴 같은 query 객체에서 얻어야 함 |
| 선택된 Audio identity | COMPATIBLE 진단의 `compatible_candidate` | 안 | ranking 결과의 identity만 반환. 최대 100개이므로 선택된 전체 후보보다 적을 수 있음 |
| Audio generation profile 원문 | `audio_embeddings.generation_profile` | 안 | 반환하지 않음. 진단 SQL이 읽어 호환성과 SHA를 확인하지만 Repository는 SHA만 반환 |
| Recommendation Result 조립용 provenance | 위 Text profile과 **전체 후보**의 Audio profile 원문으로 구성 | Text는 밖, Audio는 안 | 만들거나 반환하지 않음. Top100의 SHA만으로는 구성할 수 없음 |

`assemble_recommendation_result()`는 Top100이 아니라 검증된 **전체 후보**의 profile SHA 집합이 `audio_generations`와 일치해야 결과를 만듭니다. 요청 pair 전체, 전체 진단과 표시 점수도 필요합니다.

Audio profile 원문을 추가로 읽는 확장 지점은 `CandidateSearch`에서 **검색에 쓴 connection과 트랜잭션이 닫히기 전**입니다. 선택된 모든 후보에 대해 `embedding_id`, `(music_id, audio_revision)` pair, `generation_profile_sha256`이 전부 일치하는 행의 profile 원문을 읽고, 원문의 SHA를 다시 계산해 대조합니다.

- 트랜잭션이 끝난 뒤 새 connection으로 다시 조회하지 않습니다. snapshot이 달라져 삭제되거나 변경된 다른 데이터를 볼 수 있습니다.
- 최신 revision이나 다른 profile로 다시 찾지 않습니다.
- Text Embedding을 다시 생성해 provenance로 쓰지 않습니다. 실제 검색에 쓴 query의 생성 정보가 아니기 때문입니다.
- `resultVersion`, registry, DTO 형식은 여기서 정하지 않습니다.

### 순위와 표시 점수

pgvector의 `<=>` 코사인 거리에서 `1 - 거리`로 원본 유사도를 계산합니다.
가까운 거리부터 정렬하며 동점은 음악 ID의 C collation 순서로 고정합니다.
부동소수점 오차는 이론 범위 -1~1로 제한합니다. 표시 점수는 기존 공통 함수를 사용해
음악 간 임시 하한 0·상한 1을 적용합니다. 표시 점수가 아니라 원본 거리로 순위를 정합니다.
이 점수는 비슷함의 확률이나 행사 적합도가 아닙니다.

현재는 근사 검색 인덱스 없이 호환 후보 전체를 비교하는 정확 검색입니다.
작은 후보 목록의 정확성을 먼저 검증하기 위한 방식이며 대규모 성능은 검증하지 않았습니다.
후보 수가 증가하면 필터·차원별 인덱스를 별도로 설계해야 합니다.

### 동일 파일과 빈 목록

입력과 SHA-256이 같은 후보는 ID·파일명이 달라도 모두 제외합니다.
같은 음악을 자기 자신에게 추천하지 않기 위한 처리입니다.
후보가 5곡 미만이면 실제 후보 수만 반환합니다.
후보가 없으면 오류를 만들거나 가짜 결과를 채우지 않고 아래처럼 반환합니다.

```json
{"status": "no_candidates", "candidate_count": 0, "results": []}
```

DB가 비어 있는 경우와 모든 후보가 비호환·동일 파일인 경우는 이 단계에서 같은 상태입니다.
검색 입력은 DB에 저장하지 않습니다. 트랜잭션도 읽기 전용입니다.

## 실행 방법

먼저 [임베딩 저장 안내](EMBEDDING_STORAGE.md)에 따라 테이블을 생성하고 후보 음악을 저장합니다.

```powershell
docker compose -f compose.yaml -f compose.dev.yaml run --rm --no-deps ai python -m scripts.database.migrate_embeddings
docker compose -f compose.yaml -f compose.dev.yaml run --rm --no-deps ai python -m scripts.embedding.store_audio_embedding --music-id dev-music-002 --audio-revision 1 --audio samples/candidate.mp3
```

검색할 음악을 `samples/reference.mp3`에 넣고 실행합니다.

```powershell
docker compose -f compose.yaml -f compose.dev.yaml run --rm --no-deps ai python -m scripts.matching.search_database_audio --audio samples/reference.mp3
```

CLI 옵션으로 TopK(1~100, 기본 5)와 새로운 결과 파일을 지정할 수 있습니다. 검증 시 `--top-k 5`, `10`, `100` 등으로 CLI 반환 개수를 선택할 수 있습니다. 이는 개발 CLI의 조회 옵션이며 서비스 계약의 결과 상한(최대 100곡)과는 별개입니다. 서비스 정책은 최대 100곡 반환이고 CLI 옵션이 서비스의 입력 후보 상한이나 임의 결과 개수를 정하지 않습니다.

```powershell
docker compose -f compose.yaml -f compose.dev.yaml run --rm --no-deps ai python -m scripts.matching.search_database_audio --audio samples/reference.mp3 --top-k 5 --output /workspace/datasets/audio-search-results/search-database-new.json
```

이 예제의 `compose.dev.yaml`은 host의 `./datasets`를 `/workspace/datasets`에 쓰기 가능하게 mount합니다.
결과는 host의 `datasets/audio-search-results/`에 저장되어 `run --rm` 종료 후에도 남습니다.
CLI가 결과 폴더를 생성하며, 이 로컬 결과 디렉터리는 Git에서 제외됩니다.

출력 파일은 덮어쓰지 않습니다. `candidate_count`는 동일 파일 제외 후 전체 eligible 후보 수입니다. CLI의 `results` 개수는 요청한 `--top-k` 이하(이 CLI의 허용 범위 최대 100)이며, 예를 들어 `--top-k 5`는 최대 5개를 반환합니다. 이는 서비스 계약과 별개로, 서비스 응답은 최대 100곡입니다.
음악 제목·아티스트·재생 URL은 향후 백엔드 음악 정보와 연결해야 합니다.
DB 접속·SQL 오류와 모델 생성 오류는 실패 상태와 종료 코드 1로 출력합니다.

기존 `scripts.matching.search_audio`는 로컬 manifest 후보를 매번 생성하는 별도 검증 도구로 유지합니다.
DB 검색에는 manifest가 필요 없습니다. 기존 개발 DB·pgvector와 같은 환경을 사용하며
새 테이블·마이그레이션이나 패키지를 추가하지 않았습니다.

## 테스트

```powershell
docker compose -f compose.yaml -f compose.dev.yaml run --rm --no-deps -e RUN_EMBEDDING_DB_TESTS=1 ai python -m pytest tests -q -p no:cacheprovider
```

현재 테스트는 DB 거리와 Python 코사인의 일치, Top5·TopK, 동점 정렬,
모델·checkpoint revision·generation profile·package·차원 불일치 제외,
동일 파일 복사본 제외, 빈 목록과 적은 후보 수를 검사합니다.
테스트용 행은 트랜잭션 종료 시 롤백합니다.

## 실제 검증 결과

2026-10-09 ADR-0007 대표 임베딩 6곡을 새로 생성해 전용 PostgreSQL/pgvector에서 검증한 결과는 위 [통합 검증 기록](../experiments/audio-embedding-postgres-validation/README.md)을 따른다. 저장 round-trip은 6/6 exact equality, Python/PostgreSQL cosine 수치 parity는 승인된 기준 안에서 30/30 통과, 전체 순위는 6/6 일치했다. tie-break·generation compatibility·중복/충돌·rollback도 통과했다. 기존 개발 벡터 삭제·재생성, 분포 및 calibration은 이번 검증 범위가 아니다.

2026-10-03, Docker CPU / PostgreSQL 18 / pgvector 0.8.6에서 전체 테스트 98개가
통과했습니다. 기존 Starlette deprecation 경고 1개가 있습니다.
당시 실제 `reference.mp3`와 FMA 6곡을 기존 단일 crop 공통 생성기로 임베딩한 뒤 DB에 후보를 저장했습니다.
아래는 과거 검증 기록이며 현재 살아 있는 DB 행을 다시 조회한 결과가 아닙니다.
이 30초 FMA 원본들은 새 최소 60초 validation에서 실패하므로 새 방식 재생성 원본으로 사용할 수 없습니다.
검색 입력은 1024차원이며 동일 파일 후보는 제외되었습니다.
호환 후보 6곡 pilot에서 DB와 Torch의 Top5 순위가 모두 일치했고 당시 측정된 원본 코사인의 최대 차이는 약 `1.4543e-7`입니다.
이번 검증은 저장·검색 경로의 수치 일치 확인이며 새로운 추천 품질 평가가 아닙니다.
전체 FMA를 검색하거나 큰 DB의 성능을 측정한 것은 아닙니다.
검증용 후보 6개는 DB에 남겼으며 원본 음악은 Git에 포함하지 않습니다.
[Historical DB 경로 검증 요약](../experiments/audio-search-phase2/README.md#당시-공통-생성기db-경로-검증)을 보존하며 상세 JSON은 삭제했습니다. Cleanup에서 기존 DB 행은 변경하지 않습니다.

FMA 상세 track 목록·pairwise raw cosine·파일 hash·개별 rating·과거 Embedding은 Cleanup에서 의도적으로 제거했습니다. 현재 checkout에는 핵심 실험 조건·집계 결과·결론·한계의 Historical Markdown 요약만 남아 있어 개별 데이터 수준의 재계산/audit이나 완전 재현을 지원하지 않습니다. 이는 현재 checkout의 보존 범위이며 과거 Git history 자체를 삭제했다는 의미는 아닙니다.

FMA Historical 집계는 과거 의사결정 설명용이며 향후 calibration input으로 사용하지 않습니다. 향후 calibration은 ADR-0007 generation policy에 따라 새로 생성한 Embedding·새 similarity distribution·새 evaluation evidence를 기반으로 수행하고, 해당 evidence는 별도로 생성·보존합니다.

구현 근거: [pgvector 공식 문서](https://github.com/pgvector/pgvector)의 코사인 거리·정확 검색 규칙.

## NSUAI-43 저장 구조와 검색 경계

현재 저장소는 같은 music_id의 여러 audio_revision과 generation profile을 보존한다. 기존 개발용 Audio/Text 검색은 호환 profile의 저장 행을 조회하므로 같은 music_id가 여러 번 나타날 수 있다. 이를 운영 후보 정책으로 사용하지 않는다. 정확한 쌍·profile 조회는 repository의 get()으로 제공한다. NSUAI-30의 후보/profile 진단과 NSUAI-31의 정확한 embedding identity 제한 순위는 구현됐으며, 전체 후보 검증 성공을 전제로 둘을 잇는 내부 `CandidateSearch`(NSUAI-48 선행 구현)도 구현됐다. 업무 HTTP 연결은 후속 범위다. 최신 revision 자동 선택·ACTIVE filtering·profile fallback은 하지 않는다.


## NSUAI-32 성능 측정 기록

기존 후보 진단·ranking 함수를 호출하는 synthetic 1024차원 격리 DB 측정은 [성능 evidence](../experiments/candidate-ranking-performance/README.md)를 따른다. 후보 10~5,000개, profile 수 및 동시성 1/2/5/10을 측정했다. 5,000 후보 compatibility의 disk sort 관찰로 상한 탐색에서 10,000 후보 검색은 실행하지 않았다. 이는 운영 성능 불합격이나 입력 한도 확정이 아니다. 모델 inference·HTTP·음악 품질 및 NSUAI-48 orchestration 검증은 포함하지 않는다. production 검색 알고리즘·schema·index는 변경하지 않았다.
