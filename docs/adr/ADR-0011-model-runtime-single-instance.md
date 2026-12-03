# ADR-0011. 프로세스당 MSCLAP 모델 1개와 공유 추론 guard

## 상태

Proposed — W2 model-runtime 구현과 함께 제안한다. Main 리뷰와 사용자 승인 전이다.

## 관련 근거

- 서버 협의(Linear, 읽기 전용): 010(모델 준비 중 업무 API는 503 + retryable 원칙), 017(Accepted, 일부 항목 미결), 019(Proposed), 021 "AI 서버 Health와 Readiness"(Proposed)
- 관련 AI 결정: [ADR-0003](ADR-0003-embedding-and-scoring-policy.md), [ADR-0006](ADR-0006-asynchronous-audio-processing.md), [ADR-0007](ADR-0007-audio-highlight-embedding-strategy.md), [ADR-0010](ADR-0010-audio-revision-and-embedding-generation-identity.md)
- 실험 근거: W1 PR #104(`main` `006bfab`로 merge됨) `docs/experiments/demo-memory-swap-validation/README.md`
- 사용 규칙: [MODEL_RUNTIME 가이드](../guides/MODEL_RUNTIME.md)

## 배경

기존 구조에서는 `TextEmbeddingGenerator()`와 `AudioEmbeddingGenerator()`가 각자 모델을 로드할 수 있었다.
Audio 기본 경로는 내부에서 `TextEmbeddingGenerator()`를 하나 더 만들어 모델을 얻는다. 두 생성기를 따로 쓰면 MSCLAP이 프로세스에 2개 올라간다.

W1 측정(로컬 Docker Desktop, `--cpus=2`, HTTP·AWS 아님)에서 모델 1개의 cold load는 약 30~39초, warm 메모리는 약 1.0GiB,
Audio 생성 중 약 1.4GiB, 로드 중 최대 약 1.6GiB였다. 1GiB·swap 0 조건에서는 로드 중 OOM이 났다.
같은 측정에서 하나의 모델을 공유한 동시 요청 4건은 1건보다 RAM을 약 33~40MiB 더 썼다. 모델이 하나면 요청 수에 비례해 메모리가 늘지 않는다.
시연 서버 메모리가 작으므로 모델은 프로세스당 1개여야 한다.

Text 경로에는 lock이 없고 Audio 경로에는 모듈 lock(`_generation_lock`)이 있었다. 같은 모델을 공유하면 Text와 Audio 추론이 동시에 실행될 수 있다.
CPU 2개에서 torch intra-op thread 4개가 동작하므로(W1 `torch.get_num_threads()=4`) 동시 추론은 서로의 지연을 늘리고 최대 메모리를 키운다.

## 결정

### 1. 모델 소유와 주입

- `ModelRuntime`이 `load_pinned_msclap_model()`로 calibration-pinned `ClapModel` wrapper 1개를 직접 소유한다.
- `TextEmbeddingGenerator(model=wrapper, inference_guard=g)`, `AudioEmbeddingGenerator(model=wrapper.model, inference_guard=g)`로 주입한다. private 속성에 접근하지 않는다.
- 생성기의 기존 checkpoint·MSCLAP 구현·GPT-2 identity 검증은 그대로 실행한다. 로드 절차, 전처리, generation profile은 바꾸지 않는다.
- 로드는 Audio 기본 경로와 같이 `torch.random.fork_rng(devices=[])`와 Python `random` 상태 저장·복원으로 감싼다.

### 2. Text·Audio 공유 추론 guard

- `threading.Lock` 1개를 Text와 Audio가 공유한다.
- Text는 토큰 수 계산과 `encode_text`, Audio는 기존 `_generation_lock` 구간을 guard 안에서 실행한다.
- 대기 상한이 설정되면 `acquire(timeout=...)` 실패 시 `InferenceBusy`. 기본은 무제한 대기다.
- 같은 스레드의 재획득은 기다리지 않고 내부 오류로 끝낸다(Deadlock 방지).
- `inference_guard`를 주지 않은 생성기는 기존 동작(Audio 모듈 lock, Text lock 없음)을 유지한다.

### 3. 등록 slot

- `BoundedSemaphore(1)`을 `blocking=False`로 잡아 동시 등록을 1건으로 제한한다. 실패하면 즉시 `RegistrationBusy`.
- 획득 순서는 slot → 추론 guard로만 한다. 실제 등록 경로 연결은 W3 범위다.

### 4. 생명주기

- 상태: `NOT_STARTED`, `LOADING`, `READY`, `FAILED`, `SHUTTING_DOWN`. 전이는 짧게 잡는 state lock으로 보호하고 모델 로드는 lock 밖 daemon 스레드에서 한다.
- `start()`는 `NOT_STARTED`일 때만 로더 스레드 1개를 만든다. 동시·순차 중복 호출에도 모델은 1번만 만든다.
- `READY`가 아닌 상태에서는 생성기 요청이 lock을 기다리지 않고 즉시 `ModelNotReady`가 된다.
- 로드 중 `shutdown()`은 상태만 `SHUTTING_DOWN`으로 바꾸고 반환한다. 로드가 끝나면 로더는 `READY`로 바꾸지 않고 참조를 버린다. 진행 중 추론은 끝까지 실행한다.
- FastAPI lifespan이 runtime을 만들어 `app.state.model_runtime`에 두고, preload면 `start()`, 종료 시 `shutdown()`을 호출한다.
- `AI_MODEL_PRELOAD=false`면 `NOT_STARTED`에 머문다(개발용, 지연 로드 없음). 시작 시 WARNING을 남긴다.
- `AI_TORCH_NUM_THREADS`가 있을 때만 로드 전에 `torch.set_num_threads`를 호출한다.

### 5. 로드 실패와 종료 정책

- 자동 재시도는 없다. `FAILED`는 재시작으로만 벗어난다.
- `AI_MODEL_LOAD_FAILURE_EXIT=true`(기본)면 오류를 로그로 남기고 flush한 뒤(경로·비밀값 제외) 프로세스를 non-zero로 끝낸다.
  - 정상 종료 경로를 먼저 쓴다. 자기 프로세스에 `SIGTERM`을 보내 uvicorn graceful shutdown(새 연결 중단, 진행 중 연결 완료 대기, lifespan 종료)을 시작한다.
  - lifespan 종료의 `runtime.shutdown()`에서 로그를 flush하고 `os._exit(1)`로 종료 코드를 보장한다.
  - graceful shutdown이 10초 안에 끝나지 않으면 watchdog이 `os._exit(1)`로 강제 종료한다.
  - 이유: uvicorn 0.54는 graceful shutdown 뒤 받은 signal을 다시 발생시켜 signal 종료 코드를 의도하지만, 컨테이너 PID 1에서는 기본 처리기의 `SIGTERM`이 무시되어 종료 코드 0으로 끝날 수 있다. lifespan 종료 예외도 종료 코드를 바꾸지 않는다. 따라서 정상 경로를 모두 거친 마지막 단계에서 종료 코드를 직접 정한다.
  - 종료 함수는 주입할 수 있어 테스트는 실제 종료 없이 검증한다.
- `false`면 `FAILED`를 유지하고 프로세스는 살아 있다(개발용).

### 6. 이벤트 루프

- runtime API는 동기다. 업무 엔드포인트(W3·W4)는 `def` 엔드포인트나 `anyio.to_thread`로만 호출한다.
- Health는 runtime 상태를 읽지 않고 guard를 잡지 않는다.
- uvicorn worker는 1개로 실행한다. worker가 늘면 모델과 guard가 프로세스마다 따로 생긴다.

## 대안

| 대안 | 내용 | 선택하지 않은 이유 |
| --- | --- | --- |
| 생성기별 모델 | Text·Audio가 각자 모델을 로드한다(기존 기본 경로). | 모델 2개로 메모리가 약 2배. W1 기준 작은 시연 서버에 맞지 않는다. |
| facade lock | 생성기 전체를 감싸는 facade가 호출 단위로 lock을 잡는다. | Audio 디코딩·Chunk 파일 생성, 결과 검증까지 lock 안에 들어가 직렬 구간이 불필요하게 길어진다. 생성기 내부 구간을 아는 guard 주입이 더 좁다. |
| chunk lock | Audio 8개 Chunk 사이마다 lock을 풀어 Text가 끼어들게 한다. | Chunk를 나눠 호출하면 MSCLAP 호출 단위와 기존 `_generation_lock` 범위가 바뀐다. Embedding 결과·generation profile 정합성을 다시 검증해야 하므로 이번 범위를 넘는다. |
| 우선순위 queue | 검색(Text)을 등록(Audio)보다 먼저 처리하는 queue·worker. | ADR-0006의 동기 처리 결정과 큐·worker 불요 원칙에 맞지 않는다. 대기 상한·우선순위 정책은 017·019 미결 사항에 의존한다. |
| 모델 분리 | Text encoder와 Audio encoder를 따로 로드하거나 별도 프로세스로 나눈다. | MSCLAP checkpoint와 pinned 로드 절차가 하나다. 분리하면 identity 검증과 로드 절차를 바꿔야 하고 메모리 이점이 확인되지 않았다. |

## 기존 ADR·SSOT와의 정합성

- ADR-0006: 동기 처리와 프로세스 내부 생성 잠금 유지와 일치한다. 공유 guard는 모델 추론 구간만 직렬화하며 DB·디코딩 등은 병렬로 남는다. 큐·worker를 도입하지 않는다. 충돌 없음.
- ADR-0003·ADR-0007: 모델, checkpoint, 전처리, Chunk·정규화·Mean Pooling, preprocessing_version을 바꾸지 않는다. 충돌 없음.
- ADR-0010: generation identity와 profile 구성을 바꾸지 않는다. 충돌 없음.
- ADR-0008·ADR-0009: 점수·검색 입력 정책과 무관하다. 충돌 없음.
- Health(서버 협의 021, Proposed): `/health/*` 동작·응답과 `docs/api/openapi.yaml`을 바꾸지 않았다.
- `docs/guides/DEVELOPMENT_ENVIRONMENT.md`의 "startup preload·model readiness는 범위 밖" 서술은 이 결정에 맞춰 갱신했다. runtime 컨테이너는 이제 모델 cache가 없으면 로드 실패로 종료한다.

## 결과

- 프로세스 메모리는 모델 1개 기준으로 예측할 수 있다.
- Text와 Audio 추론은 한 번에 하나만 실행된다. Audio 생성(약 4.3초, W1) 중 들어온 Text 요청은 그만큼 기다린다.
- 로드 실패는 프로세스 종료로 드러난다(기본). 로드 중·실패 상태는 외부 Health에 드러나지 않는다.

## 한계와 위험

- 대기 상한은 guard를 얻기 전에만 적용된다. 이미 시작된 torch 호출은 취소할 수 없다.
- 대기 상한이 없으면 guard를 기다리는 요청이 AnyIO threadpool을 모두 차지해 다른 `def` 엔드포인트가 늦어질 수 있다.
- 운영에서 `AI_MODEL_PRELOAD=false`나 `AI_MODEL_LOAD_FAILURE_EXIT=false`를 잘못 쓰면 모델이 준비되지 않았어도 외부 readiness로 드러나지 않는다.
- 실패 종료는 `os._exit`를 쓰므로 atexit 처리기는 실행되지 않는다. 그 전에 로그를 flush한다.
- W1 근거는 로컬 Docker Desktop 측정이며 HTTP·AWS 성능이 아니다. 측정 근거는 `docs/experiments/demo-memory-swap-validation/`에 있다.
- `torch.set_num_threads`는 로더 스레드에서 호출된다. dev 이미지에서 확인한 결과, 호출 뒤 새로 만든 스레드는 `torch.get_num_threads()`가 설정값(예: 1)이지만, 그 전에 이미 torch 스레드 상태가 초기화된 스레드(예: main thread)는 기존 값(4)으로 남는다. 따라서 이 설정은 로드 이후 처음 torch를 쓰는 스레드에만 적용된다. 실제 요청 스레드에 적용되는지는 runtime-perf 실험에서 측정한다.

## 미확정

- 외부 Readiness 계약: 서버 협의 021(Proposed). 모델 상태를 `/health/ready`에 반영할지 정해지지 않았다.
- 대기 상한값, HTTP 상태코드, 오류 코드: 서버 협의 017·019. 내부 예외만 두고 매핑하지 않았다.
- 재시작·crash loop 정책: `compose.yaml`에 restart 정책이 없고 배포 환경의 재시작 횟수·간격 정책도 정해지지 않았다.
- 업무 API 연결(W3~W5)과 등록 slot의 실제 사용.
