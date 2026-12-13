# AI 서버 배포 인수인계

AWS EC2 배포 담당자에게 AI 서버(runtime 이미지)의 기술 요구사항과 권장 설정을 전달한다.
실제 배포, 계정, 네트워크, 인증서 구성은 배포 담당자가 결정하고 수행한다.

> - 이 문서의 수치는 **로컬 Docker Desktop(WSL2) 실측**이다. **AWS에서 검증하지 않았다.**
>   근거: [runtime 이미지 로컬 실기동 검증](../experiments/runtime-image-local-validation/README.md)과 W1·W2·W4 실험.
> - "Proposed"로 표시한 항목은 서버 협의에서 확정되지 않았다. 확정되면 바뀔 수 있다.
> - 토큰·비밀번호 값과 개인 경로는 적지 않는다. `<...>`는 배포 환경 값으로 바꾼다.

## 1. 검증한 이미지

| 항목 | 값 |
| --- | --- |
| 이미지 | `ghcr.io/nsucapstoneteam/nsu-capstone-ai:sha-28344fc225710a9d936f5543c603c6f5aa970d7e` |
| digest | `sha256:b66c6ad80d7e902ca87e74e5380cf728a16e052a6225480f567146c8e763f854` |
| commit | `28344fc` (main, 2026-12-09) |
| 검증 | GHCR에서 받은 이 이미지를 로컬에서 실행했다(로컬 빌드 아님) |

검증은 두 단계로 했다. 둘 다 위 이미지를 썼다.

| 단계 | Compose 구성 | 결과 |
| --- | --- | --- |
| 1차: 이미지 검증 | 수정 전 `compose.yaml` + 검증용 override(`AI_*`를 override로 전달) | 등록·저장·검색·경계·재시작 PASS. `compose.yaml`이 `AI_*`를 전달하지 않는 결함 발견 |
| 2차: 수정 후 Compose 재검증 | 수정한 `compose.yaml`(`AI_*`를 `.env`·shell에서 직접 전달) + DB만 더한 override | 전달, 인증, 등록·저장·검색, 413, 기본 설정 회귀 PASS |

`compose.yaml` 수정은 이미지 내용(`app/`, 의존성)을 바꾸지 않는다. 병합 뒤 CI가 새 SHA tag로 다시 게시하므로, 배포에는 그 tag나 digest를 쓴다(§1.2).

- 운영에서는 `latest`·`phase1` 대신 SHA tag나 digest로 고정한다([개발 환경](DEVELOPMENT_ENVIRONMENT.md#runtime과-ci)).
- 이미지에는 모델 가중치가 없다. 모델 캐시를 따로 준비한다(§6).

### 1.1 GHCR 접근

패키지가 private로 보인다. 익명 요청은 401이었다. 로컬 pull은 이미 저장된 팀 계정 로그인으로 됐다.
Spring 초안(PR #342, Open)은 public GHCR에서 받는 것으로 적었다. **public 전환과 인증 pull 중 어느 방식으로 할지는 팀과 배포 담당자가 결정한다.**

인증 pull을 쓸 때는 패키지 읽기 권한이 있는 GitHub 계정의 personal access token(classic, `read:packages` 권한)을 쓴다. 토큰 값은 문서·shell 기록에 남기지 않는다.

```bash
# 토큰은 파일이나 비밀 저장소에서 읽어 stdin으로 넘긴다
docker login ghcr.io -u <github-username> --password-stdin < <token-file>
docker pull ghcr.io/nsucapstoneteam/nsu-capstone-ai:sha-<commit SHA>
```

로그인 정보는 Docker 설정(`~/.docker/config.json` 또는 credential helper)에 저장된다. 필요 없어지면 `docker logout ghcr.io`로 지운다.

### 1.2 병합 뒤 배포할 이미지 확인

main에 병합되면 `Docker Publish` workflow가 `latest`, `phase1`, `sha-<병합 commit 전체 SHA>` tag를 게시한다.

```bash
git fetch origin && git rev-parse origin/main                 # 병합 commit 전체 SHA
gh run list --workflow "Docker Publish" --branch main --limit 3  # 그 commit의 run이 success인지
docker buildx imagetools inspect ghcr.io/nsucapstoneteam/nsu-capstone-ai:sha-<병합 SHA>
#   출력의 Digest: sha256:... 를 기록하고, 운영 AI_IMAGE는 tag 또는 ...@sha256:<digest>로 고정한다
docker image inspect <pull한 이미지> --format '{{index .Config.Labels "org.opencontainers.image.revision"}}'
#   label이 병합 SHA와 같은지 확인한다
```

## 2. 구성

```text
Spring(EC2) ──HTTPS + Bearer──▶ [TLS 종단] ──▶ AI 컨테이너 :8000 ──▶ PostgreSQL 18 + pgvector 0.8.6
                                                  └─ 모델 캐시 volume(읽기 전용)
```

- AI는 uvicorn worker 1개, 프로세스당 MSCLAP 모델 1개다. worker를 늘리면 메모리가 그만큼 늘어난다([ModelRuntime](MODEL_RUNTIME.md#uvicorn-worker-1개-제약)).
- `compose.yaml`은 포트를 `127.0.0.1`에만 연다. HTTPS 종단(reverse proxy, load balancer 등)을 앞에 두는 구성을 권장한다. 방식은 배포 담당자가 정한다.
- AI 테이블은 `ai_embeddings` schema에 만든다. Spring과 같은 DB를 쓸지 별도 DB를 쓸지는 정하지 않았다(§12).

## 3. 실행 방법

### 3.1 `.env`로 설정 전달

`compose.yaml`은 운영에 필요한 `AI_*` 변수를 컨테이너에 전달한다(§4). 값은 `.env` 또는 shell에서만 받는다.

- **값을 주지 않은 변수는 컨테이너에서도 미설정**이다. 그래서 `app/core/config.py`의 기본값이 적용된다. 인증·본문 한도·업로드 상한은 기본 꺼짐이다.
- **`.env`에 빈 값(`AI_TORCH_NUM_THREADS=`)을 적지 않는다.** 빈 문자열이 그대로 전달되고, 대부분의 변수는 빈 문자열이면 서버가 시작을 거부한다. 쓰지 않을 변수는 줄을 지우거나 주석으로 둔다(`.env.example`처럼).
- `AI_AUDIO_UPLOAD_TEMP_DIR`는 기본 `/tmp`(`compose.yaml`의 tmpfs)다. 값이 없으면 Audio 등록이 500이었기 때문에 기본값을 두었다.
- `AI_MODEL_PRELOAD`, `AI_MODEL_LOAD_FAILURE_EXIT`는 개발·진단용이라 `compose.yaml`이 전달하지 않는다. 운영은 기본값(`true`)을 쓴다.

```bash
# .env 예시(서버에만 둔다. 파일 권한을 제한하고 commit하지 않는다. 값은 배포 환경에 맞춘다)
AI_IMAGE=ghcr.io/nsucapstoneteam/nsu-capstone-ai:sha-<병합 SHA>
DB_HOST=<DB endpoint>
DB_PASSWORD=<비밀값>
AI_TORCH_NUM_THREADS=2
# 처음 배포는 인증 줄을 두지 않는다(기본 false). Spring이 토큰을 보낸 뒤 켠다(§7).
# AI_SERVICE_AUTH_ENABLED=true
# AI_SERVICE_TOKEN=<비밀값>
```

- `/tmp`는 크기 제한 없는 tmpfs다(로컬에서 3.9 GiB로 보임). 사용량이 컨테이너 메모리로 잡히므로, 업로드 상한을 끄면 큰 업로드가 메모리를 쓸 수 있다.
- `AI_AUDIO_UPLOAD_LIMIT_ENABLED=true`이면 `AI_AUDIO_UPLOAD_MAX_BYTES`가 필요하다. 값은 서버 협의 019 조건부 항목이라 정하지 않았다. 로컬 검증은 10 MiB(`10485760`)로 했다.

### 3.2 override 파일 (선택)

배포 환경별로 Compose 구성을 바꿔야 할 때만 쓴다. 예: 임시 폴더를 디스크 volume으로 바꾸기, 모델 준비 INFO 로그 켜기(§8), 리소스 제한.

```yaml
# compose.deploy.yaml 예시(배포 서버에서 작성. 비밀값을 적지 않는다)
services:
  ai:
    environment:
      AI_AUDIO_UPLOAD_TEMP_DIR: /var/tmp/ai-upload   # 아래 volume 경로. 이미 있고 쓸 수 있어야 한다
    volumes:
      - ai_upload_tmp:/var/tmp/ai-upload
volumes:
  ai_upload_tmp:
```

- 검증에 쓴 override: [compose.validation.yaml](../experiments/runtime-image-local-validation/compose.validation.yaml)(1차), [compose.revalidation.yaml](../experiments/runtime-image-local-validation/compose.revalidation.yaml)(2차, DB만), [compose.logging.yaml](../experiments/runtime-image-local-validation/compose.logging.yaml)(INFO 로그). 테스트 DB를 포함하므로 앞의 두 파일은 운영용이 아니다.

### 3.3 명령

```bash
C="docker compose -f compose.yaml"   # override를 쓰면 -f compose.deploy.yaml을 더한다
$C config --quiet          # 보간 오류 확인(DB_HOST, DB_PASSWORD는 필수). 출력에 비밀값이 나오므로 --quiet
docker login ghcr.io ...   # private이면 필요(§1.1)
$C pull ai
$C up -d ai
$C ps
$C logs -f -t ai
```

- 기동 순서: DB와 extension 준비(§5) → migration(§5) → 모델 캐시 준비(§6) → AI 기동 → 모델 준비 확인(§8) → Spring 연결.
- `compose.yaml`에는 restart 정책이 없다. 종료된 컨테이너는 자동으로 다시 시작되지 않는다. 정책은 정하지 않았다(§12).

## 4. 환경 변수

`app/core/config.py`(DB·ModelRuntime·HTTP·추천)와 `app/api/routes/audio_embeddings.py`(업로드) 기준이다.
"시작 시 거부"는 잘못된 값이면 서버가 시작하지 않는다는 뜻이다. 빈 문자열도 잘못된 값이다(예외는 비고에 적었다).
"전달"은 `compose.yaml`이 `.env`·shell 값을 컨테이너에 넘기는지다. 값 없는 key 방식이라, 주지 않으면 미설정으로 남는다.

### 필수

| 변수 | 기본값 | 검증 규칙 | 비고 |
| --- | --- | --- | --- |
| `DB_HOST` | 없음 | 비어 있으면 안 됨 | `compose.yaml` 보간 필수값 |
| `DB_PASSWORD` | 없음 | 비어 있으면 안 됨 | `compose.yaml` 보간 필수값. 비밀값 |
| `AI_AUDIO_UPLOAD_TEMP_DIR` | 코드: 없음. `compose.yaml`: `/tmp` | 이미 있는 폴더 | 첫 등록 요청 때 읽는다. `compose.yaml`은 빈 값도 `/tmp`로 바꾼다. Compose 밖에서 값 없이 실행하면 등록 500(시작은 됨) |
| `AI_SERVICE_TOKEN` | 없음 | 인증을 켜면 96~512자 b64token `[A-Za-z0-9._~+/-]+=*`. 아니면 시작 시 거부 | 비밀값. 인증을 켤 때 필수. 빈 값은 미설정과 같다 |

### 선택

| 변수 | 기본값 | 검증 규칙 | 권장·비고 |
| --- | --- | --- | --- |
| `AI_IMAGE` | `…:phase1` | — | SHA tag 또는 digest로 고정 |
| `AI_PORT` | `8000` | — | host 쪽 port(`127.0.0.1`에 bind) |
| `DB_PORT` | `5432` | 1~65535 | |
| `DB_NAME` | `capstone_db` | — | |
| `DB_USER` | `capstone` | — | |
| `DB_CONNECT_TIMEOUT` | `3` | 1 이상 정수(초) | DB가 응답하지 않으면 업무 요청이 약 이 시간 뒤 503 |
| `AI_TORCH_NUM_THREADS` | 미설정(torch 기본) | 1 이상 정수, 시작 시 거부 | **2 vCPU면 `2`**(§9) |
| `AI_MODEL_PRELOAD` | `true` | `true`/`false`, 시작 시 거부 | `compose.yaml`이 전달하지 않음(dev Compose만 `false`). `false`면 모델이 영영 로드되지 않는데 `/health/ready`는 200이다 |
| `AI_MODEL_LOAD_FAILURE_EXIT` | `true` | `true`/`false`, 시작 시 거부 | `compose.yaml`이 전달하지 않음. 운영은 `true`(로드 실패 시 exit 1) |
| `AI_INFERENCE_LOCK_TIMEOUT_SECONDS` | 미설정(무제한) | 0보다 큰 유한한 수, 시작 시 거부 | 상한값 미정. 설정하면 초과 시 429 `INFERENCE_BUSY` |
| `AI_SERVICE_AUTH_ENABLED` | `false` | `true`/`false`, 시작 시 거부 | §7 순서로 켠다 |
| `AI_REQUEST_BODY_LIMIT_ENABLED` | `false` | `true`/`false`, 시작 시 거부 | 추천 본문 1 MiB 초과 413. 017 후속 Proposed |
| `AI_RETRY_AFTER_SECONDS` | `1` | 1 이상 정수, 시작 시 거부 | 429·503의 `Retry-After`. 시연용 임시값 |
| `AI_RECOMMENDATION_MAX_CANDIDATES` | `5000` | 1 이상 정수, 시작 시 거부 | 시연 설정값. 검증된 운영 한계 아님 |
| `AI_AUDIO_UPLOAD_LIMIT_ENABLED` | `false` | `true`/`false`, 첫 등록 때 검사(빈 값이면 등록 500) | 업로드 상한과 413. 019 조건부(Proposed) |
| `AI_AUDIO_UPLOAD_MAX_BYTES` | 없음 | 상한을 켜면 1 이상 정수 | 값 미정. 상한을 끄면 빈 값도 무시된다 |
| `HF_HOME` | `/var/cache/huggingface` | — | `compose.yaml`이 고정. 바꾸지 않는다(§6) |

- `DB_*` 값은 연결할 때마다 읽는다. 잘못돼도 서버는 시작되고 `/health/ready`가 503이 된다.
- 위 `AI_*` 변수 중 `AI_MODEL_PRELOAD`, `AI_MODEL_LOAD_FAILURE_EXIT`를 뺀 10개를 `compose.yaml`이 전달한다. 빈 값과 미설정의 차이는 [검증 문서 §10](../experiments/runtime-image-local-validation/README.md#10-수정-후-compose-재검증)에 실측했다.
- API별 설정 설명: [추천 검색 API](RECOMMENDATION_SEARCH_API.md#설정), [Audio 등록 API](AUDIO_REGISTRATION_API.md#설정), [ModelRuntime](MODEL_RUNTIME.md#환경변수).

## 5. PostgreSQL

- 버전: PostgreSQL 18 + pgvector 0.8.6(검증 이미지 `pgvector/pgvector:0.8.6-pg18`, PostgreSQL 18.6).
- 대상 DB에 `vector` extension이 활성화돼 있어야 한다. AI migration은 extension을 만들지 않고, 없으면 `vector_extension_missing`으로 실패한다.
  공유 DB라면 Backend(Flyway) 설정을 먼저 확인한다. 직접 만들려면 권한 있는 사용자로 `CREATE EXTENSION IF NOT EXISTS vector;`를 실행한다.
- AI 테이블 migration은 저장소의 CLI로만 적용한다. 서버 시작 때 자동으로 적용하지 않는다.
  대상 DB와 권한을 확인하고 승인받은 뒤 실행한다([개발 환경](DEVELOPMENT_ENVIRONMENT.md#최초-환경-준비)).

```bash
$C run --rm --no-deps ai python -m scripts.database.check_database      # {"status":"ok",...,"pgvector":"0.8.6"}
$C run --rm --no-deps ai python -m scripts.database.migrate_embeddings  # 처음: 0001~0005 적용, 다시: {"applied": []}
```

- migration은 advisory lock과 checksum 이력(`ai_embeddings.schema_migrations`)을 쓴다. 이미 적용한 파일이 바뀌면 거부한다.
- **migration 전에도 `/health/ready`는 200이다.** 이때 추천은 500 `INTERNAL_ERROR`가 된다(로컬 재현). 트래픽 전에 migration을 끝낸다.
- DB를 컨테이너로 운영한다면 data 디렉터리를 영구 volume에 둔다(PostgreSQL 18 이미지는 `/var/lib/postgresql`). 로컬에서 `compose down`(volume 유지) → `up` 뒤 등록 데이터와 검색 결과가 그대로였다.
- 백업, RDS 사용 여부, 접속 계정 분리는 정하지 않았다.

## 6. 모델 캐시

- `compose.yaml`은 named volume `huggingface_cache`를 `/var/cache/huggingface`(`HF_HOME`)에 **읽기 전용**으로 붙인다.
  Compose project 이름이 붙어 실제 이름은 `<project>_huggingface_cache`다.
- 앱은 `$HF_HOME/hub`에서 `models--gpt2`와 `models--microsoft--msclap`을 찾는다. 다운로드하지 않는다(`local_files_only`).
- **volume 안에 `hub/models--*` 구조로 넣어야 한다.** 로컬 검증 결과:
  - `hub/` 아래: `compose.yaml` 수정 없이 로드 성공
  - volume 루트에 `models--*`: 시작 약 4 s 뒤 `pinned GPT-2 snapshot is unavailable in the local cache`로 exit 1
- 필요한 파일(약 1.2 GiB): MSCLAP checkpoint `CLAP_weights_2023.pth`(revision `c47d441165daa21986ead0850660917636a81775`), GPT-2 revision `607a30d783dfa663caf39e06633721c8d4cfcd7e`의 `model.safetensors`, `config.json`, tokenizer 파일. 앱이 로드 때 SHA-256을 검증한다.
- HF 캐시 구조: `hub/models--<repo>/snapshots/<revision>/<파일>`. `huggingface_hub`로 받은 캐시에서는 이 snapshot 파일이 `../../blobs/<hash>`를 가리키는 symlink다.
  - snapshot 파일은 symlink, hard link, 일반 파일 중 어느 형태여도 된다. 앱은 checkpoint revision을 `snapshots/<revision>` 경로로 판정하고, symlink를 따라간 `blobs/` 경로로 판정하지 않는다.
  - SHA-256 검증은 파일 내용 기준이다. 링크 형태와 관계없이 내용이 고정 checkpoint와 다르면 로드가 실패한다.

검증된 캐시 폴더(`models--gpt2/`, `models--microsoft--msclap/`가 바로 아래에 있는 폴더)를 서버로 옮긴 뒤:

```bash
# <project>는 compose project 이름(기본: compose 파일이 있는 폴더 이름)
docker volume create <project>_huggingface_cache \
  --label com.docker.compose.project=<project> --label com.docker.compose.volume=huggingface_cache
docker run --rm -v <verified-model-cache-dir>:/src:ro -v <project>_huggingface_cache:/dst alpine \
  sh -c 'mkdir -p /dst/hub && cp -a /src/. /dst/hub/ && find /dst -maxdepth 2'
# 기대 출력: /dst/hub/models--gpt2, /dst/hub/models--microsoft--msclap
```

- 캐시를 서버로 옮기는 방법(복사, 객체 저장소 등)은 배포 담당자가 정한다.
- 저장소에는 네트워크에서 고정 revision을 받는 기존 준비 도구(dev 이미지의 `--prepare-resources`)도 있다([개발 환경](DEVELOPMENT_ENVIRONMENT.md#최초-환경-준비) 3단계). 이번 검증은 이 경로를 쓰지 않았다.

## 7. 서비스 토큰(Bearer)

- 023 Accepted 범위: `Authorization: Bearer <token>`, 실패 시 401 `UNAUTHORIZED`(`WWW-Authenticate: Bearer`), 96~512자 b64token, 값 비노출, `/health/*` 제외.
- Spring 쪽 변수: `RECOMMENDATION_AI_SERVICE_TOKEN`(b64token), `RECOMMENDATION_AI_BASE_URL`(HTTPS).
- 토큰 생성 예: `python -c "import secrets; print(secrets.token_urlsafe(96))"`(128자). 값은 문서, 저장소, 로그에 남기지 않는다.

**켜는 순서 (Proposed. 023의 남은 확인 사항)**

1. AI를 `AI_SERVICE_AUTH_ENABLED=false`로 배포한다.
2. 같은 토큰을 AI 서버 `.env`(또는 비밀 저장소)의 `AI_SERVICE_TOKEN`과 Spring `RECOMMENDATION_AI_SERVICE_TOKEN`에 넣는다. `compose.yaml`이 `AI_SERVICE_TOKEN`을 컨테이너에 전달한다.
3. Spring이 토큰을 보내도록 먼저 배포한다. 인증이 꺼져 있어도 AI는 요청을 받는다.
4. AI 서버 `.env`에 `AI_SERVICE_AUTH_ENABLED=true`를 넣고 `$C up -d ai`로 다시 만든다. 모델을 다시 로드하므로 약 16~27 s 동안 업무 API가 503이다(§8).
5. 확인: 토큰 없는 요청 401, Spring 경유 요청 정상.

- 인증을 켰는데 토큰이 없거나 형식이 틀리면 서버가 시작하지 않는다(오류 메시지에 값은 나오지 않는다).
- 토큰 교체 절차(무중단 교체)는 정하지 않았다.

## 8. Health와 모델 로딩 완료 확인

| 시점 | `/health/live` | `/health/ready` | 업무 API |
| --- | --- | --- | --- |
| 모델 로드 중 | 200 | 200(DB만 확인) | 503 `MODEL_NOT_READY` + `Retry-After` |
| 로드 완료 | 200 | 200 | 정상 응답 |
| DB 장애 | 200 | 503 `{"status":"not_ready","reason":"database_unavailable"}` | 503 `DATABASE_UNAVAILABLE` |
| 로드 실패 | — | — | 컨테이너 exit 1 |

- **Health 200은 모델 준비 완료가 아니다.** `/health/ready`는 **DB 연결과 `vector` extension만** 본다. 모델 준비와 AI 테이블은 보지 않는다. 모델 준비를 Readiness에 넣는 것은 서버 협의 021(Proposed)이며 이 문서는 바꾸지 않는다.
- Docker healthcheck는 `/health/live` 기준이라 로드 중에도 `healthy`다.

**지금 정확하게 확인하는 방법** (둘 중 하나, 새 endpoint 없음)

1. **업무 API 전환 시점**(기본 설정에서 항상 가능): 인증한 업무 요청이 503 `MODEL_NOT_READY`에서 503이 아닌 응답으로 바뀌는 시점. 예: 없는 후보 1개로 추천 검색을 보내 503 → 422 `CANDIDATE_UNUSABLE`로 바뀌면 모델이 준비된 것이다(migration 완료 상태에서).
2. **INFO 로그**(선택 override 필요): 기본 설정에서는 runtime 로그에 모델 준비 완료 줄이 나오지 않는다(§12). [compose.logging.yaml](../experiments/runtime-image-local-validation/compose.logging.yaml)을 겹치면 `INFO: app.inference.model_runtime: MSCLAP model runtime is ready.`가 나온다. `app.*` logger에만 INFO를 켜고 uvicorn 로그는 그대로 둔다. Docker Compose 2.23.1 이상이 필요하다(`configs.content`).

```bash
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8000/internal/v1/recommendations/search \
  -H "Authorization: Bearer $AI_SERVICE_TOKEN" -H 'Content-Type: application/json' \
  -d '{"canonicalText":"calm piano","candidates":[{"musicId":"00000000-0000-7000-8000-000000000000","audioRevision":1}]}'
# 503 → 로드 중, 422 → 준비 완료
```

- 로컬 측정(`--cpus=2`, page cache warm 추정): 컨테이너 시작 → live·ready 200 약 1.4 s, → 모델 응답 **16.05~21.00 s**(1차 3회). 2차 재검증에서 READY 로그는 컨테이너 시작 11.61 s 뒤였다. [W5-A](../experiments/ai-api-boundary-integration/README.md) 실모델 24.3·27.2 s, W2 19.7~36.9 s(메모리·thread 조건별). AWS 첫 기동은 더 길 수 있다.

## 9. 권장 EC2 사양 (AWS 미검증)

| 항목 | 근거(로컬 실측) | 권장 후보 |
| --- | --- | --- |
| RAM | 1 GiB·swap 없음: load OOM(W1). 1 GiB + 2 GiB swap: 동작하지만 load가 느리고 idle에도 swap 0.4~0.6 GiB 사용(W1·W2). 2 GiB: 동작, page cache 포함 한도 도달 run 있음(W2). 4 GiB 한도: `memory.peak` 1.63~1.64 GiB, READY 후 약 1.0~1.2 GiB(이번) | **최소 동작 후보: t3.small(2 GiB) + swap. 안정 운영 후보: 4 GiB급** |
| CPU | W1·W2·이번 모두 `--cpus=2`. 로드 중 약 1~1.25 CPU, 추론 중 최대 약 1.9 CPU | 2 vCPU. t3 계열의 CPU credit 소진은 측정하지 않았다 |
| 스레드 | `--cpus=2`에서 `AI_TORCH_NUM_THREADS=2`가 Text·Audio·동시성 모두 가장 빨랐다(W2 §9). 미설정은 VM CPU 수(4)를 따랐고 더 느렸다 | **`AI_TORCH_NUM_THREADS=2`**. vCPU 수가 다르면 다시 측정 |
| swap | 로컬 VM disk swap에서만 측정. EBS swap 속도는 모른다 | 2 GiB RAM이면 swap을 둔다. 4 GiB급이면 측정상 필요 없었다 |
| 디스크 | 이미지 2.87 GB, 모델 캐시 1.2 GiB, DB data | 이 합계와 OS·로그·swap 여유 |

- 같은 host에 DB를 둔다면 그 메모리도 더한다(W1 격리 DB는 수십 곡 규모에서 약 90~155 MiB. 운영 규모는 측정하지 않았다).
- OS·Docker 자체의 메모리는 측정하지 않았다.
- 근거 문서: [W1](../experiments/demo-memory-swap-validation/README.md), [W2](../experiments/model-runtime-perf-validation/README.md), [이번 검증](../experiments/runtime-image-local-validation/README.md) §4.5.

## 10. 네트워크와 timeout

### 네트워크 (권장)

- Spring → AI는 HTTPS로 한다(Spring `RECOMMENDATION_AI_BASE_URL`이 HTTPS).
- AI API 포트는 Spring의 고정 송신 IP에서만 받는다. 그 밖의 외부 접근은 막는다.
- DB 포트는 외부에 열지 않는다. AI와 필요한 서버만 접근하게 한다.
- `compose.yaml`은 AI를 `127.0.0.1`에만 열므로, 같은 host의 TLS 종단이 앞에서 받는 구성이 자연스럽다.

### timeout

Spring 임시값: 연결 2 s, 읽기 10 s, 전체 25 s(재시도 1회). AI가 504를 주면 Spring은 503으로 응답한다.

| AI 상황 | 로컬 측정값 | Spring 임시값과 비교 |
| --- | --- | --- |
| 추천(후보 2곡) | 0.15~0.28 s(이번) | 여유 큼 |
| 추천(후보 5,000, 동시 2) | p50 1.23 s, 최악 4.79 s(W4) | 읽기 10 s 안. 재시도 포함 약 9.6 s로 전체 25 s 안 |
| Audio 등록 1건(58 s MP3) | 1.40~2.20 s(이번), 1.13~1.35 s(W3) | 여유 큼. 동시 등록은 기다리지 않고 429 `REGISTRATION_BUSY` |
| 모델 로드 중 | 즉시 503 `MODEL_NOT_READY`, `Retry-After: 1` | 로드 시간 16~27 s 동안 계속 503 |
| DB 무응답 | 약 3.8~4.0 s 뒤 503(`DB_CONNECT_TIMEOUT=3`) | 읽기 10 s 안 |

- **504 `AI_TIMEOUT`은 현재 나가지 않는다.** AI 내부 시간 한도가 정해지지 않아 매핑만 있다.
- 추론 guard 대기 상한(`AI_INFERENCE_LOCK_TIMEOUT_SECONDS`)이 기본 무제한이다. 요청이 몰리면 대기가 길어져 Spring 읽기 timeout이 먼저 날 수 있다. 끊긴 요청도 AI 안에서는 끝까지 처리된다(W4).
- AWS 네트워크 지연과 t3 CPU credit은 측정하지 않았다.

## 11. 로그와 장애 대응

### 로그

```bash
$C logs -f -t ai     # -t: Docker가 붙이는 시각
```

| 줄 | 뜻 |
| --- | --- |
| `INFO: ... "POST /internal/v1/recommendations/search HTTP/1.1" 200 OK` | uvicorn 접근 로그. 기본 설정에서 401·413은 여기에만 남는다(request ID 없음) |
| `request failed status=503 code=MODEL_NOT_READY request_id=<uuid>` | 업무 오류(WARNING). `request_id`는 응답 `X-Request-Id`, 오류 본문 `requestId`와 같다 |
| `unexpected error request_id=<uuid>` + traceback | 처리되지 않은 서버 오류(500). uvicorn traceback도 이어서 한 번 더 나온다 |
| `MSCLAP model load failed: <예외 종류>: <고정 메시지>` | 모델 로드 실패. 이어서 종료 줄이 나온다 |
| `INFO: app.inference.model_runtime: MSCLAP model runtime is ready.` | 모델 준비 완료. `compose.logging.yaml`을 겹쳤을 때만 나온다 |
| `INFO: app.api.auth: service authentication failed request_id=<uuid>` | 인증 실패(401). `compose.logging.yaml`을 겹쳤을 때만 나온다 |

- Spring이 보낸 `X-Request-Id`(UUID 형식)는 그대로 쓰인다. 장애 추적은 이 값으로 Spring 로그와 맞춘다.
- 토큰, DB 비밀번호, 모델 경로는 응답과 로그에 나오지 않았다(로컬 검색 0건).

### 장애 대응

| 증상 | 확인 | 대응 |
| --- | --- | --- |
| 모델 로드 실패(컨테이너 exit 1) | `$C ps -a`, `docker inspect <ai 컨테이너> --format '{{.State.ExitCode}} {{.State.OOMKilled}}'`, 로그의 `MSCLAP model load failed` 메시지 | `snapshot is unavailable` → 캐시가 `hub/models--*` 구조인지(§6). `differs from the validated calibration checkpoint`·`missing or mismatched` → 잘못된 캐시 파일. 고친 뒤 `$C up -d ai` |
| DB 연결 실패 | `/health/ready` 503 `database_unavailable`, 업무 API 503 `DATABASE_UNAVAILABLE` | `DB_HOST`·포트·비밀번호, 보안 그룹, DB 상태 확인. DB가 돌아오면 AI는 재시작 없이 회복했다(로컬) |
| `vector_extension_missing` | `/health/ready` reason | 대상 DB에 `vector` extension 활성화(§5) |
| 추천 500, 로그에 `UndefinedTable` | migration 누락 | §5 migration 실행 |
| OOM(exit 137, `OOMKilled=true`) | `docker inspect`, host `dmesg` | RAM 증설 또는 swap(§9). 1 GiB swap 없음은 load가 OOM이었다(W1) |
| 401 급증 | 접근 로그의 401(INFO 로그를 켰으면 `service authentication failed request_id=…`) | Spring 토큰과 AI 토큰이 같은지, Spring이 `Bearer`로 보내는지, §7 순서를 지켰는지, `.env` 값이 컨테이너에 들어갔는지(`docker compose exec ai env`로 이름만 확인) |
| 413 급증 | 접근 로그의 413 | 추천 본문 1 MiB 초과(후보 수) 또는 업로드 상한 초과. Spring 쪽 10 MiB 사전 검사 확인 |
| 업무 API 503 `MODEL_NOT_READY`가 계속됨 | 기동 후 경과 시간 | 측정 범위(16~37 s)를 크게 넘어 계속되면 `AI_MODEL_PRELOAD` 값과 로그 확인 |

## 12. 발견 결함과 미확정 항목

### 발견 결함

재현 방법과 상태는 [검증 문서 §5](../experiments/runtime-image-local-validation/README.md#5-발견-결함)에 있다.

1. `compose.yaml`이 `AI_*` 환경 변수를 컨테이너에 전달하지 않았다. **수정됨**: `compose.yaml`이 `.env`·shell 값을 전달한다(§3.1, 2차 재검증 PASS).
2. 모델 READY INFO 로그가 기본 runtime 로그에 나오지 않는다. **선택 override로 해결 가능**(§8, `compose.logging.yaml`). 기본 출력까지 바꾸려면 `app/` 로깅 설정 변경이 필요하며 별도 승인 대기다.

### 미확정 항목

| 항목 | 상태 |
| --- | --- |
| 021 Readiness(모델 준비를 `/health/ready`에 반영) | Proposed |
| 024 오류 code(`MODEL_NOT_READY`, `DATABASE_UNAVAILABLE`, `INFERENCE_BUSY` 등) | Proposed |
| 025 | Proposed |
| 023 남은 확인 항목(인증 켜는 순서, 토큰 교체) | 미확정 |
| 504 `AI_TIMEOUT`, AI 내부 시간 한도, 추론 guard 대기 상한 | 값 미정. 504는 현재 나가지 않음 |
| 업로드 상한 사용 여부와 값, 추천 본문 1 MiB 한도 | 019 조건부·017 후속, Proposed |
| GHCR 공개 여부·pull 자격 증명 | 팀·배포 담당자 결정 |
| restart 정책, DB 위치(Spring DB 공유 여부·RDS), 백업 | 정하지 않음 |
| EC2 instance 종류, swap 크기 | AWS 미검증. §9는 후보 |
