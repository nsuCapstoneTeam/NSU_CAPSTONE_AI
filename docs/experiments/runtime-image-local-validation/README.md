# 배포 runtime 이미지 로컬 실기동 검증 (W5-B)

GHCR에 게시된 runtime 이미지를 `compose.yaml`로 띄우고 실제 MSCLAP으로 등록·조회·추천을 HTTP로 실행했다.
배포 인수인계 문서([AI 서버 배포 인수인계](../../guides/AI_SERVER_DEPLOYMENT_HANDOFF.md))의 근거다.

> - **로컬 Docker Desktop(WSL2)에서 잰 값이다. AWS 실측이 아니다.** EC2 instance, EBS, t3 CPU credit, 실제 네트워크는 측정하지 않았다.
> - 각 값은 1회 또는 소수 실행의 관측값이다. SLA, timeout 값, instance 크기를 정하지 않는다.
> - 오류 code 다수, 업로드 상한(413), 본문 한도(413)는 **Proposed**다. 인증(023)은 Bearer·401·96~512자·값 비노출·`/health/*` 제외만 Accepted다.
> - W1·W2·W3·W4·W5-A와 같은 측정은 반복하지 않았다. 필요한 값은 인용만 한다(§7).

## 1. 요약

| 항목 | 결과 |
| --- | --- |
| 검증한 이미지 | **GHCR 이미지**(로컬 빌드 아님) `ghcr.io/nsucapstoneteam/nsu-capstone-ai:sha-28344fc225710a9d936f5543c603c6f5aa970d7e` |
| GHCR 접근 | 익명 접근은 401(private로 보임). pull은 이 PC의 Docker Desktop에 이미 저장된 ghcr.io 로그인으로 됐다. 인증 정보는 새로 만들거나 바꾸지 않았다 |
| 모델 캐시 | `HF_HOME` volume 안에 `hub/models--*` 구조로 넣으면 `compose.yaml` 수정 없이 로드 성공. volume 루트에 `models--*`를 넣으면 실패(exit 1) |
| 실제 동작 | MP3 2곡 등록 201 `ready` → GET `ready` → PostgreSQL 저장 확인 → 추천 결과에 2곡 모두 포함. 재전송 200 |
| 경계 | 401 5종, 413 2종(추천 본문 1 MiB, 업로드 10 MiB), 무토큰은 413보다 401이 먼저, `/health/*` 무토큰 200, `X-Request-Id` 유지·생성 |
| 재시작 | `compose down`(volume 유지) → `up` 후 2곡 모두 `ready`, 검색 결과 동일 |
| 콜드 스타트 → 모델 응답 | 16.05~21.00 s (3회, 컨테이너 시작 기준). `/health/live`·`/health/ready`는 1.35~1.37 s에 이미 200 |
| 메모리 | `memory.peak` 1,628.5~1,643.6 MiB(로드 중, page cache 포함). READY 후 약 1.0~1.18 GiB. OOM 0 |
| 발견 결함 | §5. ① `compose.yaml`이 `AI_*` 변수를 컨테이너에 전달하지 않음 ② 모델 READY INFO 로그가 runtime 로그에 나오지 않음. 둘 다 **수정은 별도 승인 대기** |

## 2. 환경

| 항목 | 값 |
| --- | --- |
| Host | Windows 11 Home 10.0.26300, Docker Desktop 29.8.1(WSL2, kernel 6.18.58.1-microsoft-standard-WSL2) |
| Docker VM | MemTotal 7,976,600 kB(7.61 GiB), CPU 8, swap 2 GiB(시작 시 사용 0), `.wslconfig`·VM 설정 변경 없음 |
| Repository | `28344fc225710a9d936f5543c603c6f5aa970d7e`(origin/main). `app/`, `compose.yaml`, `Dockerfile` 변경 없음 |
| AI 이미지 | 위 GHCR tag. image ID·digest `sha256:b66c6ad80d7e902ca87e74e5380cf728a16e052a6225480f567146c8e763f854`, created 2026-12-09T04:36:01Z, 2,869,561,417 bytes, OCI label `org.opencontainers.image.revision=28344fc…` |
| 이미지 게시 | GitHub Actions `Docker Publish` run 48228778938(main push, success) |
| DB | 같은 Compose project의 테스트 서비스 `pgvector/pgvector:0.8.6-pg18`(`sha256:2ba9ca5f2e7d…`), PostgreSQL 18.6, `vector` 0.8.6, 격리 volume `w5b-rtval_db_data` |
| 모델 캐시 | NSUAI-54 recovery `supplement-v2/model-cache`(1.2 GiB, 읽기 전용 원본)를 이 project의 `huggingface_cache` volume에 복사. checkpoint revision `c47d4411…1775`, GPT-2 revision `607a30d7…cfcd7e`. 앱이 SHA를 검증한다 |
| AI 컨테이너 제한 | `cpus: 2`, `mem_limit: 4g`, `memswap_limit: 4g`(swap 0). 실제 cgroup `cpu.max=200000 100000`, `memory.max=4294967296` |
| AI 설정(override) | `AI_TORCH_NUM_THREADS=2`, `AI_SERVICE_AUTH_ENABLED=true`, `AI_REQUEST_BODY_LIMIT_ENABLED=true`, `AI_AUDIO_UPLOAD_TEMP_DIR=/tmp`, `AI_AUDIO_UPLOAD_LIMIT_ENABLED=true`, `AI_AUDIO_UPLOAD_MAX_BYTES=10485760`(검증용 값). 나머지는 기본값 |
| 비밀값 | DB 비밀번호와 서비스 토큰(128자 b64token)은 실행 중에만 만들어 환경변수로 넘겼다. raw 결과 전체에서 두 값과 `Bearer` 문자열 검색 결과 0건 |
| 동시 실행 | 이 project 컨테이너(ai, db)만 실행. 기존 컨테이너·volume은 건드리지 않았다 |
| 실행 시각 | 2026-12-09T05:45Z~05:56Z |

## 3. 방법

검증용 override [`compose.validation.yaml`](compose.validation.yaml)을 `compose.yaml` 위에 겹쳤다. 운영 설정이 아니다.
override는 `db` 서비스, AI 설정, CPU·메모리 제한만 더한다.

```bash
# 저장소 루트. 비밀값은 shell 변수로만 만든다.
export AI_IMAGE=ghcr.io/nsucapstoneteam/nsu-capstone-ai:sha-28344fc225710a9d936f5543c603c6f5aa970d7e
export DB_HOST=db
export DB_PASSWORD=$(python -c "import secrets;print(secrets.token_urlsafe(24))")
export AI_SERVICE_TOKEN=$(python -c "import secrets;print(secrets.token_urlsafe(96))")   # 128자
C="docker compose -p w5b-rtval -f compose.yaml -f docs/experiments/runtime-image-local-validation/compose.validation.yaml"

docker pull "$AI_IMAGE"

# 모델 캐시: project volume을 만들고 hub/ 아래로 복사한다(§4.1).
docker volume create w5b-rtval_huggingface_cache \
  --label com.docker.compose.project=w5b-rtval --label com.docker.compose.volume=huggingface_cache
docker run --rm -v "<model-cache>:/src:ro" -v w5b-rtval_huggingface_cache:/dst alpine \
  sh -c 'mkdir -p /dst/hub && cp -a /src/. /dst/hub/'

# DB와 pgvector extension, AI 테이블 migration
$C up -d --wait db
docker exec w5b-rtval-db-1 sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "CREATE EXTENSION IF NOT EXISTS vector"'
$C run --rm --no-deps ai python -m scripts.database.check_database
$C run --rm --no-deps ai python -m scripts.database.migrate_embeddings

$C up -d ai
```

- 실제 실행에서는 §4.1의 비교를 위해 캐시를 먼저 volume 루트에 복사해 실행했고, 그다음 같은 volume 안에서 `hub/`로 옮겼다.
- 콜드 스타트 1회차는 migration 전에 실행했다(§4.2).
- 측정 client는 host의 Python 표준 라이브러리 스크립트다. `127.0.0.1:8000`으로 실제 HTTP를 보낸다. 스크립트는 raw와 함께 `.experiment-runs/`에 있고 commit하지 않았다.
- 콜드 스타트 측정: 시작 명령 직후부터 0.25 s 간격으로 `/health/live`, `/health/ready`, 인증한 추천 검색(후보 1개)을 반복했다. 검색이 503 `MODEL_NOT_READY`가 아닌 응답을 처음 낸 시각을 "모델 응답 시각"으로 봤다. 기준 시각은 `docker inspect`의 `State.StartedAt`이다.
- CPU·RAM: `docker stats --no-stream` 약 2 s 간격 polling, 그리고 컨테이너 안 cgroup v2 `memory.peak`, `memory.current`, `memory.events`.
- 콜드 스타트 1·2회차의 `docker stats`는 sampler 오류(stream 출력 파싱)로 1개만 기록돼 쓰지 않았다. 고친 sampler로 3회차와 부하 구간을 기록했다.

## 4. 결과

### 4.1 모델 캐시와 `HF_HOME`

`compose.yaml`은 `HF_HOME=/var/cache/huggingface`와 읽기 전용 `huggingface_cache` volume을 쓴다.
앱은 `huggingface_hub`의 `HF_HUB_CACHE`(기본 `$HF_HOME/hub`)와 transformers cache(기본 같은 경로)에서
`models--gpt2`와 `models--microsoft--msclap`을 찾는다. `local_files_only=True`라 다운로드하지 않는다.

| 확인 | 결과 |
| --- | --- |
| 기존 `nsu_capstone_ai_huggingface_cache` volume(읽기 전용 mount로 확인) | 비어 있음(4.0K). 이전 기록과 같다 |
| V1: volume 루트에 `models--*`(recovery cache 구조 그대로) | 실패. 컨테이너 시작 4.1 s 뒤 `MSCLAP model load failed: TextEmbeddingError: pinned GPT-2 snapshot is unavailable in the local cache` → graceful shutdown → exit 1. HF 경고 `There was a problem when trying to write in your cache folder (/var/cache/huggingface/hub)`도 함께 나왔다 |
| V2: 같은 파일을 volume 안 `hub/` 아래로 이동 | 성공. `compose.yaml` 수정 없이, `HF_HUB_CACHE`·`TRANSFORMERS_CACHE`·`HF_HUB_OFFLINE` 없이 로드됐다. Audio profile `d4f339d8…4216`(기존 실측과 같음) |

결론: "`HF_HOME`으로 붙이면 실패한다"는 **캐시를 volume 루트에 둘 때만** 맞다. 이전 실험들은 recovery 폴더를 `HF_HUB_CACHE`로 직접 붙였다.
`HF_HOME` volume을 쓰려면 `hub/models--*` 구조로 넣는다. 네트워크 차단은 따로 하지 않았다(코드 경로가 다운로드하지 않는다).

### 4.2 콜드 스타트와 모델 로딩 완료 확인

| 회차 | 시작 방법 | live·ready 첫 200 | 마지막 503 `MODEL_NOT_READY` | 첫 non-503 | 모델 응답까지 |
| --- | --- | --- | --- | --- | --- |
| 1 | 최초 `up -d ai`(migration 전, probe 0.5 s 간격) | 약 +1.9 s | +18.81 s | +20.32 s(500, 테이블 없음) | 18.81~20.32 s |
| 2 | `up -d --force-recreate --no-deps ai` | +1.37 s | +20.70 s | +21.00 s(422 `CANDIDATE_UNUSABLE`) | 20.70~21.00 s |
| 3 | `down`(volume 유지) → `up -d`(db+ai) | +1.35 s | +16.05 s | +16.36 s(200, 결과 2건) | 16.05~16.36 s |

- 같은 VM에서 연달아 실행해 page cache가 따뜻했을 가능성이 높다(process cold, page cache warm 추정). AWS 첫 기동은 더 길 수 있다.
- W5-A 실모델 READY 24.3·27.2 s, W2 C-2 21.46~23.15 s와 비슷한 범위다. 측정 방법은 다르다.

**로드 전·중·후 응답** (2·3회차 probe 기준)

| 시점 | `/health/live` | `/health/ready` | 업무 API(인증) |
| --- | --- | --- | --- |
| 프로세스 기동 전(약 1.3 s) | 연결 실패 | 연결 실패 | 연결 실패 |
| 모델 로드 중 | 200 | 200 `{"status":"ok","database":"ok","pgvector":"0.8.6"}` | 503 `MODEL_NOT_READY`, `Retry-After: 1` |
| 로드 후 | 200 | 200(같은 본문) | 정상 응답(200, 또는 입력에 따른 4xx) |
| 로드 후, AI 테이블 없음(1회차) | 200 | 200 | 500 `INTERNAL_ERROR`(로그 `UndefinedTable ai_embeddings.audio_sources`) |
| 로드 실패(V1) | 종료 전까지 200 | 200 | 컨테이너 exit 1 |

- `/health/ready`는 DB 연결과 `vector` extension만 본다. 모델 준비와 AI 테이블 존재를 보지 않는다(021 Proposed). Docker healthcheck(`/health/live`)는 로드 중에도 `healthy`다.
- **runtime 로그에는 모델 READY를 알리는 줄이 없다**(§5.2). 로드 중 업무 요청이 있으면 `request failed status=503 code=MODEL_NOT_READY request_id=…`(WARNING)가 남는다. 로드 실패는 ERROR 줄로 남는다.
- 따라서 지금 쓸 수 있는 확인 방법은 **업무 API가 503 `MODEL_NOT_READY`에서 503이 아닌 응답으로 바뀌는 시점**이다. 새 endpoint는 만들지 않았다.

### 4.3 등록·저장·검색 (실제 MSCLAP)

입력: `datasets/w3-audio-registration/w3-registration-mp3/`(git-ignored, 읽기 전용). 같은 원본 M1(합성 신호 fixture)에서 만든 파일이며 실제 음악 품질 검증이 아니다.

| musicId(끝) | 파일 | 형식 | bytes | SHA-256 |
| --- | --- | --- | --- | --- |
| `…b501` | `M1-58.0s-mp3_cbr128.mp3` | MPEG-1 CBR 128k, Xing/Info 있음 | 929,166 | `d7162ffe8b565ac87796b192d39f9302492bf1e707063ead3f35372e08e8242e` |
| `…b502` | `M1-58.0s-mp3_vbr_v2.mp3` | MPEG-1 VBR, Xing 있음 | 1,014,591 | `b9118170b4f6f36561376ed765492ac45dcfcf0d213c39fcb866956cae124823` |

| 요청 | 결과 | 응답 시간(client 왕복) |
| --- | --- | --- |
| PUT `…b501` rev 1 | 201 `ready`, `generationProfileSha256=d4f339d8…4216` | 2.198 s |
| PUT `…b502` rev 1 | 201 `ready`, 같은 profile | 1.936 s |
| PUT `…b501` 재전송 | 200, 같은 본문 | 0.045 s |
| PUT `…b503`(b501 파일, 부하 구간) | 201 `ready` | 1.402 s |
| GET 상태 2건 | 200 `ready` | 0.016~0.021 s |
| POST 추천 `calm piano`, 후보 2곡 ×11 | 200, `[(1, b502, 58.526), (2, b501, 57.656)]`, resultVersion `rec1.msclap2023.rawcos.lin0-0.4.provisional`, 11회 동일 | p50 0.184 s, max 0.278 s |
| POST 추천 같은 요청 ×30(부하 구간) | 모두 200 | p50 0.157 s, max 0.206 s |

- b501의 `musicSimilarity` 57.656은 W5-A 실모델 결과(57.656)와 같다.
- PostgreSQL: `ai_embeddings` 테이블 6개(migration 0001~0005 + `schema_migrations`). `audio_embeddings`에 2행(dimension 1024, 위 SHA·profile), `audio_processing_attempts` 2행 `ready`, `audio_sources` 2행. 10 MiB 초과로 거절된 요청은 attempt를 남기지 않았다.
- migration 재실행은 `{"applied": []}`이었다.

### 4.4 경계

| 확인 | 결과 |
| --- | --- |
| 추천: 토큰 없음 / 틀린 토큰(128자) / Basic | 401 `UNAUTHORIZED`, retryable=false, `www-authenticate: Bearer` |
| 등록 PUT·상태 GET: 토큰 없음 | 401 `UNAUTHORIZED` |
| 추천 본문 1 MiB 초과(토큰 있음) | 413 `REQUEST_TOO_LARGE` |
| 추천 본문 1 MiB 초과(토큰 없음) | 401(인증이 먼저) |
| 등록 업로드 11,149,992 bytes(> 10 MiB, 토큰 있음) | 413 `AUDIO_UPLOAD_TOO_LARGE`. **W3에서 실제 HTTP로 미검증이던 항목** |
| `/health/live`, `/health/ready` 토큰 없음 | 200 |
| `X-Request-Id` 정상 UUID | header 그대로 유지(200, 401 모두. 401은 body `requestId`도 같음) |
| `X-Request-Id: not-a-uuid` | 새 UUID 생성 |
| DB 정지(`docker stop db`) | `/health/ready` 503 `database_unavailable`, 추천·GET 503 `DATABASE_UNAVAILABLE` + `Retry-After: 1`(약 3.8~4.0 s, `DB_CONNECT_TIMEOUT=3`), live 200 |
| DB 재시작 | 1 s 안에 ready 200, 추천·GET 정상. AI 재시작 불필요 |
| 응답·로그·raw의 토큰·DB 비밀번호 | 0건 |

### 4.5 CPU·RAM (`--cpus=2`, 메모리 한도 4 GiB, swap 0)

| 구간 | `docker stats` CPU | `docker stats` MEM | cgroup |
| --- | --- | --- | --- |
| 모델 로드 중(3회차, 2 s 간격) | 99~125% | 45 MiB → 최대 1.529 GiB | `memory.peak` 1,643.6 MiB |
| 로드 직후 idle | 0.2% | 1.005 GiB | `memory.current` 1,029 MiB(2회차) |
| 등록 1건 + 추천 30건 | 최대 188%(약 1.9 CPU) | 1.108~1.177 GiB | `memory.peak` 1,628.5 MiB(로드 때 값 유지), `memory.current` 1,141 MiB |
| OOM | — | — | `oom 0`, `oom_kill 0`(모든 회차) |

- `memory.peak`는 page cache를 포함한다. W1 4 GiB 조건(D) 1,611 MiB, W2 C 조건 1,657~2,048 MiB와 비슷한 범위다.
- `/tmp` tmpfs는 크기 제한 없이 3.9 GiB로 보였다. tmpfs 사용량은 컨테이너 메모리에 잡힌다.

### 4.6 재시작 후 데이터

`down`은 컨테이너와 network만 지우고 `w5b-rtval_db_data`, `w5b-rtval_huggingface_cache`는 남겼다. `up -d` 뒤:
GET `…b501`·`…b502` 모두 200 `ready`, 추천 200 `[(1, b502, 58.526), (2, b501, 57.656)]`(0.150 s).

## 5. 발견 결함 (수정은 별도 승인 대기)

`compose.yaml`, `Dockerfile`, `app/`은 고치지 않았다.

### 5.1 `compose.yaml`이 `AI_*` 환경변수를 컨테이너에 전달하지 않는다

`compose.yaml`의 `environment`에는 `DB_*`와 `HF_HOME`만 있다. `.env`와 shell 값은 Compose 보간에만 쓰이므로,
`.env`에 `AI_SERVICE_TOKEN` 등을 적어도 컨테이너에 들어가지 않는다.

재현(override 없이 `compose.yaml`만, 같은 project의 DB 사용):

```bash
docker compose -p w5b-rtval -f compose.yaml run -d --rm --no-deps --name w5b-plain \
  --publish 127.0.0.1:8001:8000 ai
docker inspect w5b-plain --format '{{range .Config.Env}}{{println .}}{{end}}'
```

| 확인 | 결과 |
| --- | --- |
| 컨테이너 환경변수 | `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_CONNECT_TIMEOUT`, `HF_HOME`만 있음. shell에 `AI_SERVICE_TOKEN`이 있었지만 전달되지 않음 |
| 무토큰 추천 검색 | 200(인증 꺼짐) |
| 무토큰 등록 PUT | 500 `INTERNAL_ERROR`. 로그 `ValueError: AI_AUDIO_UPLOAD_TEMP_DIR must name an existing directory` |
| `AI_TORCH_NUM_THREADS` | 전달 안 됨(torch 기본값) |

영향: `compose.yaml`만으로는 Audio 등록이 동작하지 않고, 인증과 본문 한도를 켤 수 없다.
현재 우회: 배포용 override 파일로 `AI_*`를 넣는다([인수인계 문서](../../guides/AI_SERVER_DEPLOYMENT_HANDOFF.md)의 예시). 검증용 override를 겹치면 모두 정상 동작했다(§4).

### 5.2 모델 READY INFO 로그가 runtime 로그에 나오지 않는다

`app/inference/model_runtime.py`는 로드 완료 때 `logger.info("MSCLAP model runtime is ready.")`를 남긴다.
runtime 이미지는 `uvicorn app.main:app`을 기본 logging 설정으로 실행하고, uvicorn은 자기 logger(`uvicorn.*`)만 설정한다.
`app.*` logger의 INFO는 출력되지 않고, WARNING 이상만 Python 기본 처리기로 나온다(형식 없이 메시지만).

재현: §4.2의 2·3회차 `docker logs -t w5b-rtval-ai-1`. uvicorn INFO, 접근 로그, `request failed …`(WARNING)는 있지만
`MSCLAP model runtime is ready.` 줄은 0건이다. 로드 실패(V1)의 ERROR 줄 3개는 나온다.

영향: 운영자가 로그로 모델 준비 완료 시각을 알 수 없다. 현재는 업무 API의 503→non-503 전환으로 확인한다(§4.2).

### 5.3 참고(결함 아님)

- `/health/ready`가 AI 테이블 없이도 200이고, 그때 추천은 500이다. migration은 시작 시 자동 적용하지 않는 기존 설계이며, 배포 순서로 막는다.
- 처리되지 않은 예외(예: 테이블 없음)는 앱 로그(`unexpected error`)와 uvicorn(`Exception in ASGI application`)에 traceback이 두 번 남는다. 경로·비밀값은 보이지 않았다.
- `compose.yaml`에 restart 정책이 없다. 정책은 정하지 않았다([ModelRuntime](../../guides/MODEL_RUNTIME.md)).

## 6. 회귀 테스트

| 실행 | 결과 |
| --- | --- |
| `pytest -q`(CI 기본, opt-in 없음). 이미지 `nsu-capstone-ai:w3-dev`(`sha256:3db2ef0119c0…`, `nsu-capstone-ai:dev`에는 `python-multipart`가 없다), worktree를 `/workspace`에 `:ro` mount | 1978 passed, 176 skipped, **1 failed** |
| 실패 1건 `tests/embedding/test_audio_highlight_msclap_validation.py::test_programming_errors_are_not_hidden` | 원인은 환경이다. 이 worktree의 `.git`은 host Windows 경로를 가리키는 pointer 파일이라 컨테이너 안 `git rev-parse HEAD`가 exit 128이었다 |
| 같은 commit(`28344fc`)을 임시 clone(실제 `.git` 포함)해 그 파일만 다시 실행(`safe.directory=/workspace`) | 23 passed |

이번 변경은 문서와 검증용 override뿐이며 `app/`·`tests/`·`scripts/`는 바꾸지 않았다.

## 7. 인용한 기존 실측 (다시 재지 않음)

| 항목 | 값 | 출처 |
| --- | --- | --- |
| 메모리 조건별 load | 1 GiB swap 0 OOM, 1 GiB + 2 GiB swap 성공(swap 600~675 MiB), 2 GiB·4 GiB 성공(peak 약 1.61 GiB) | [W1](../demo-memory-swap-validation/README.md) |
| thread | `--cpus=2`에서 `AI_TORCH_NUM_THREADS=2`가 Text·Audio·동시성 모두 가장 빠름(Text p50 약 0.10 s, Audio 1.6~1.8 s) | [W2](../model-runtime-perf-validation/README.md) §9 |
| 추천 HTTP 부하 | 후보 5,000·동시 2 최악 왕복 4.792 s, 1,170 요청 429 0건 | [W4](../recommendation-http-api-validation/README.md) |
| 등록 HTTP | 정상 201 1.13~1.35 s, 재전송 0.03~0.05 s, 무토큰 401, 413 미검증(이번에 확인) | [W3](../audio-registration-http-validation/README.md) |
| HTTP 경계 통합 | fake 모델 23건 + 실모델 대표 경로, 모델 READY 24.3·27.2 s | W5-A `ai-api-boundary-integration`(브랜치 `JinSol-glitch/w5a-http-boundary` `1b2129d`, 이 문서 작성 시점 main 미반영) |

## 8. 미검증 항목

- AWS 전부: EC2 instance 크기·vCPU, t3 CPU credit, EBS swap, RDS, 보안 그룹, HTTPS, Spring 실제 연동
- swap 사용 조건(1 GiB + swap, t3.small 상당)에서 runtime 이미지 실행. W1·W2 결과만 있다
- page cache가 차가운 첫 기동
- 업로드 상한을 끈 상태의 큰 업로드, 동시 등록(429), 장시간 부하, 로드 실패 뒤 재시작 정책
- 모델 캐시를 `--prepare-resources`로 새로 준비하는 경로(이번에는 검증된 recovery cache를 복사)
- 네트워크를 막은 상태의 로드(코드가 `local_files_only`라 다운로드하지 않음을 코드로만 확인)

## 9. 파일

| 위치 | 내용 |
| --- | --- |
| [`compose.validation.yaml`](compose.validation.yaml) | 검증용 override(비밀값 없음) |
| `.experiment-runs/runtime-image-local-validation/`(Git 제외) | `driver.py`(측정 client), `cold2-recreate.json`, `cold3-down-up.json`, `functional.json`, `load.json`, `after-restart.json`, `db-outage.txt`, `*-stats.csv`, `v1-ai.log`, `v2-ai.log`, `cold3-ai.log`, `db-rows.txt`, `migrate.txt`, `plain-compose-*.txt`, `pytest.txt`, `pytest-git-rerun.txt` |

정리: 이번에 만든 `w5b-rtval` project의 컨테이너·network·volume(`w5b-rtval_db_data`, `w5b-rtval_huggingface_cache`)과 `w5b-plain`만 지웠다. 기존 Docker 자원은 건드리지 않았다.
