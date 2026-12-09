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
| 발견 결함 | §5. ① `compose.yaml`이 `AI_*` 변수를 컨테이너에 전달하지 않음 → **수정됨**(`db4b982`, §10) ② 모델 READY INFO 로그가 기본 runtime 로그에 나오지 않음 → 선택 override로 해결 가능, 기본 출력 변경은 `app/` 변경 필요(승인 대기) |
| 수정 후 재검증 | §10. 같은 이미지, 수정한 `compose.yaml` + DB만 더한 override. 전달·인증·등록·검색·413·기본 설정 회귀 PASS |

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

## 5. 발견 결함

| # | 결함 | 상태 |
| --- | --- | --- |
| 5.1 | `compose.yaml`이 `AI_*` 환경변수를 컨테이너에 전달하지 않음 | **수정됨** — commit `db4b982`(`compose.yaml`, `.env.example`, `tests/core/test_compose_config.py`). 재검증 §10 |
| 5.2 | 모델 READY INFO 로그가 runtime 로그에 나오지 않음 | **선택 override로 해결 가능**([`compose.logging.yaml`](compose.logging.yaml), §10.4). 기본 출력까지 바꾸려면 `app/` 변경이 필요하며 승인 대기 |

아래 5.1·5.2 본문은 1차 검증(수정 전) 당시 기록이다. 1차 검증 때는 `compose.yaml`, `Dockerfile`, `app/`을 고치지 않았다.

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
당시 우회: override 파일로 `AI_*`를 넣었다. 검증용 override를 겹치면 모두 정상 동작했다(§4). 이후 `compose.yaml`을 고쳤다(§10).

### 5.2 모델 READY INFO 로그가 runtime 로그에 나오지 않는다

`app/inference/model_runtime.py`는 로드 완료 때 `logger.info("MSCLAP model runtime is ready.")`를 남긴다.
runtime 이미지는 `uvicorn app.main:app`을 기본 logging 설정으로 실행하고, uvicorn은 자기 logger(`uvicorn.*`)만 설정한다.
`app.*` logger의 INFO는 출력되지 않고, WARNING 이상만 Python 기본 처리기로 나온다(형식 없이 메시지만).

재현: §4.2의 2·3회차 `docker logs -t w5b-rtval-ai-1`. uvicorn INFO, 접근 로그, `request failed …`(WARNING)는 있지만
`MSCLAP model runtime is ready.` 줄은 0건이다. 로드 실패(V1)의 ERROR 줄 3개는 나온다.

영향: 기본 설정에서는 운영자가 로그로 모델 준비 완료 시각을 알 수 없다. 업무 API의 503→non-503 전환으로 확인하거나(§4.2), 선택 override로 INFO 로그를 켠다(§10.4).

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

1차 변경은 문서와 검증용 override뿐이었다. 2차(§10)에서는 `compose.yaml`, `.env.example`, `tests/core/test_compose_config.py`를 바꿨고 회귀 결과는 §10.6에 있다. `app/`·`scripts/`는 바꾸지 않았다.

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
| [`compose.validation.yaml`](compose.validation.yaml) | 1차 검증용 override(AI 설정 포함, 비밀값 없음) |
| [`compose.revalidation.yaml`](compose.revalidation.yaml) | 2차 재검증용 override(DB와 리소스 제한만, AI 설정 없음) |
| [`compose.logging.yaml`](compose.logging.yaml) | 선택 override: `app.*` INFO 로그 출력 |
| `.experiment-runs/runtime-image-local-validation/`(Git 제외) | `driver.py`(측정 client), `cold2-recreate.json`, `cold3-down-up.json`, `functional.json`, `load.json`, `after-restart.json`, `db-outage.txt`, `*-stats.csv`, `v1-ai.log`, `v2-ai.log`, `cold3-ai.log`, `db-rows.txt`, `migrate.txt`, `plain-compose-*.txt`, `pytest.txt`, `pytest-git-rerun.txt`, 2차: `reval.py`, `reval-*.json`, `reval-*-ai.log`, `reval-logging-failure.log`, `empty-vs-unset.txt`, `reval-pytest.txt` |

정리: 이번에 만든 `w5b-rtval` project의 컨테이너·network·volume(`w5b-rtval_db_data`, `w5b-rtval_huggingface_cache`), `w5b-plain`, 2차 Compose 동작 확인용 `w5b-ctest`만 지웠다. 기존 Docker 자원은 건드리지 않았다.

## 10. 수정 후 Compose 재검증

`compose.yaml`이 `AI_*` 변수를 전달하도록 고친 뒤(commit `db4b982`), 영향 범위만 실제 MSCLAP으로 다시 확인했다.
이미지는 1차와 같은 `sha-28344fc…`(`sha256:b66c6ad8…`)다. `compose.yaml`은 이미지 내용에 들어가지 않으므로 새로 빌드하지 않았다.
성능은 다시 재지 않았다(§4 값을 쓴다). 실행 시각 2026-12-09T09:00Z~09:10Z, 환경은 §2와 같다(`cpus: 2`, `mem_limit: 4g`, swap 0).

### 10.1 바꾼 내용

- `ai.environment`에 값 없는 key 10개를 더했다: `AI_TORCH_NUM_THREADS`, `AI_INFERENCE_LOCK_TIMEOUT_SECONDS`, `AI_SERVICE_AUTH_ENABLED`, `AI_SERVICE_TOKEN`, `AI_REQUEST_BODY_LIMIT_ENABLED`, `AI_RETRY_AFTER_SECONDS`, `AI_RECOMMENDATION_MAX_CANDIDATES`, `AI_AUDIO_UPLOAD_LIMIT_ENABLED`, `AI_AUDIO_UPLOAD_MAX_BYTES`, 그리고 `AI_AUDIO_UPLOAD_TEMP_DIR: ${AI_AUDIO_UPLOAD_TEMP_DIR:-/tmp}`.
- `env_file`은 쓰지 않았다. 토큰·비밀번호는 하드코딩하지 않았다.
- `AI_MODEL_PRELOAD`, `AI_MODEL_LOAD_FAILURE_EXIT`는 개발·진단용이라 전달하지 않는다(dev Compose는 `AI_MODEL_PRELOAD=false`를 계속 직접 설정한다).
- `.env.example`에는 변수 이름만 주석(`# AI_...=`)으로 더했다. 빈 값 줄을 그대로 두면 아래 10.2 때문에 시작이 거부되기 때문이다.
- `tests/core/test_compose_config.py`: 값을 주지 않으면 미설정(`null`), 값을 주면 그대로 전달, `AI_AUDIO_UPLOAD_TEMP_DIR` 기본 `/tmp`를 확인하는 테스트를 더했다. host에서 `python -m unittest tests.core.test_compose_config` 4건 OK. 이 파일은 Docker CLI가 없으면 skip되므로 CI 컨테이너에서는 실행되지 않는다.

### 10.2 빈 값과 미설정의 차이

Compose 동작(alpine으로 확인):

| compose 표기 | `.env`·shell에 없음 | `.env`에 `X=` | `.env`에 `X=v` |
| --- | --- | --- | --- |
| `X:`(값 없는 key) | 컨테이너에서 미설정 | 빈 문자열 | `v` |
| `X: ${X-}` | 빈 문자열 | 빈 문자열 | `v` |
| `X: ${X:-/tmp}` | `/tmp` | `/tmp` | `v` |

앱 동작(같은 이미지 안에서 각 설정 클래스의 `from_environment()`를 직접 호출):

| 변수 | 미설정 | 빈 문자열 |
| --- | --- | --- |
| `AI_MODEL_PRELOAD`, `AI_MODEL_LOAD_FAILURE_EXIT`, `AI_SERVICE_AUTH_ENABLED`, `AI_REQUEST_BODY_LIMIT_ENABLED` | 기본값 | `ValueError`(시작 거부) |
| `AI_TORCH_NUM_THREADS`, `AI_INFERENCE_LOCK_TIMEOUT_SECONDS`, `AI_RETRY_AFTER_SECONDS`, `AI_RECOMMENDATION_MAX_CANDIDATES` | 기본값 | `ValueError`(시작 거부) |
| `AI_SERVICE_TOKEN` | 없음 | 미설정과 같음(`or None`) |
| `AI_AUDIO_UPLOAD_LIMIT_ENABLED` | `false` | `ValueError`(첫 등록 500) |
| `AI_AUDIO_UPLOAD_MAX_BYTES` | 없음 | 상한을 끄면 무시(미설정과 같음) |
| `AI_AUDIO_UPLOAD_TEMP_DIR` | `ValueError`(첫 등록 500) | `ValueError`(첫 등록 500) |

판단: 요청된 `${VAR-}` 형식은 미설정일 때도 빈 문자열을 넣어, 아무 값도 주지 않은 기본 Compose가 시작하지 못한다. 그래서 값 없는 key로 전달해 미설정을 그대로 두고 `config.py` 기본값이 적용되게 했다.
`AI_AUDIO_UPLOAD_TEMP_DIR`만 기본 `/tmp`를 두었다. 근거: 값이 없으면 등록이 항상 500이고, `/tmp`는 `compose.yaml`이 이미 마련한 tmpfs이며, 등록 서비스는 자기 접두사(`TEMP_FILE_PREFIX`) 파일만 만들고 지운다. 업로드 상한 등 운영 정책은 바꾸지 않았다.
남은 주의: `.env`에 빈 값 줄(`X=`)을 적으면 빈 문자열이 전달되어 시작이 거부된다. 문서와 `.env.example`에 적었다.

### 10.3 결과

| 실행 | 설정(shell에서만 줌) | 결과 |
| --- | --- | --- |
| A. 설정 전달 | `AI_SERVICE_AUTH_ENABLED=true`, `AI_SERVICE_TOKEN`(128자, 실행 중 생성), `AI_REQUEST_BODY_LIMIT_ENABLED=true`, `AI_AUDIO_UPLOAD_LIMIT_ENABLED=true`, `AI_AUDIO_UPLOAD_MAX_BYTES=10485760`, `AI_TORCH_NUM_THREADS=2` | 컨테이너 env 이름: 위 6개 + `AI_AUDIO_UPLOAD_TEMP_DIR`(=`/tmp`) + `DB_*`·`HF_HOME`. 주지 않은 `AI_INFERENCE_LOCK_TIMEOUT_SECONDS`·`AI_RETRY_AFTER_SECONDS`·`AI_RECOMMENDATION_MAX_CANDIDATES`는 없음 |
| | 인증 | 토큰 없음 401, 틀린 토큰 401, 토큰 없는 PUT 401, 정상 토큰 200·201 |
| | 등록·저장·검색 | PUT `…b501`·`…b502` 201 `ready` → GET 200 `ready` → 추천 200 `[(1, b502), (2, b501)]` → PostgreSQL `audio_embeddings` 2행(profile `d4f339d8…4216`) |
| | 413 | 추천 본문 1 MiB 초과 413 `REQUEST_TOO_LARGE`, 업로드 11,149,992 bytes 413 `AUDIO_UPLOAD_TOO_LARGE` |
| | health | live·ready 무토큰 200 |
| B. 기본 설정 회귀 | `AI_*` 하나도 주지 않음 | 컨테이너 env의 `AI_*`는 `AI_AUDIO_UPLOAD_TEMP_DIR`(=`/tmp`)뿐. 정상 시작, 모델 응답. 인증 꺼짐 유지(무토큰 추천 200). 무토큰 등록 PUT `…b503` 201 `ready`(수정 전에는 500), 3곡 검색 200 |
| 비밀값 노출 | — | 2차 raw 파일 전체에서 토큰·DB 비밀번호 검색 0건. env는 이름만 기록(스위치 값만 표시) |

### 10.4 모델 준비 완료 INFO 로그

원인(이미지 안에서 확인): uvicorn 0.56의 기본 `LOGGING_CONFIG`는 `uvicorn`, `uvicorn.error`, `uvicorn.access` logger만 설정하고 root logger는 건드리지 않는다.
`app.inference.model_runtime` logger는 level이 없어(0) root를 따라 유효 level이 WARNING(30)이고, root에는 처리기가 없다.
그래서 INFO는 버려지고 WARNING 이상만 Python `logging.lastResort`로 형식 없이 나온다.

`app/` 변경 없이 쓸 수 있는 방법: uvicorn은 `--log-config`를 `UVICORN_LOG_CONFIG` 환경변수로도 받는다(click `auto_envvar_prefix`).
[`compose.logging.yaml`](compose.logging.yaml)은 uvicorn 기본 설정과 같은 uvicorn logger에 `app` logger(INFO, 자체 처리기)를 더한 JSON을 Compose `configs.content`로 넣는다. 이미지·`compose.yaml` 기본 command는 바꾸지 않는다.

| 확인(A 설정 + `compose.logging.yaml`) | 결과 |
| --- | --- |
| READY 로그 | `INFO: app.inference.model_runtime: MSCLAP model runtime is ready.` 컨테이너 시작 09:04:03.068Z → 09:04:14.682Z(11.61 s) |
| 그 밖의 INFO | 인증 실패 때 `INFO: app.api.auth: service authentication failed request_id=…` |
| WARNING 형식 | `WARNING: app.api.errors: request failed status=503 code=MODEL_NOT_READY …`(logger 이름 포함) |
| 로드 실패 경로(`HF_HOME=/nonexistent`) | ERROR 3줄 후 exit 1. 기존 실패 종료 동작 유지 |
| 인증·검색 | 무토큰 401, 정상 토큰 200 |

이 방법을 `compose.yaml` 기본값으로 넣지 않은 이유: 기본 로그 형식이 바뀌고, `configs.content`는 Docker Compose 2.23.1 이상이 필요하다. 배포 환경에서 선택해 쓰도록 인수인계 문서에 적었다.

기본 출력까지 바꾸는 `app/` 변경안(적용하지 않음, 승인 필요):
- 파일: `app/main.py`의 `lifespan` 시작부(현재 29행 `app.state.http_settings = ...` 앞).
- 내용: `app` logger에 처리기가 없을 때만 `logging.getLogger("app")`에 `StreamHandler`(형식 `%(levelname)s: %(name)s: %(message)s`)를 붙이고 level을 INFO로 둔다. `propagate=False`로 중복 출력을 막는다.
- 이유: 실행 방식(uvicorn CLI, 테스트, 다른 ASGI 서버)과 상관없이 모델 준비·인증 실패 INFO가 남는다. `/health/*` 계약과 동작은 바뀌지 않는다.

### 10.5 문서

[배포 인수인계](../../guides/AI_SERVER_DEPLOYMENT_HANDOFF.md)를 수정한 `compose.yaml`에 맞췄다. override는 선택 사항으로 두었고, GHCR 인증 pull과 병합 뒤 이미지 SHA·digest 확인 방법을 더했다.

### 10.6 회귀 테스트

| 실행 | 결과 |
| --- | --- |
| `pytest -q`(CI 기본), 이미지 `nsu-capstone-ai:w3-dev`, worktree `:ro` mount, commit `db4b982` 내용 | 1978 passed, 177 skipped, **1 failed**. 실패는 §6과 같은 `test_programming_errors_are_not_hidden`(worktree `.git` pointer로 `git rev-parse` 실패, 환경 원인). skip 1건 증가는 새 compose 테스트(컨테이너에 Docker CLI 없음) |
| host `python -m unittest tests.core.test_compose_config` | 4 tests OK(새 테스트 포함) |
| `git diff --check` | 통과 |
