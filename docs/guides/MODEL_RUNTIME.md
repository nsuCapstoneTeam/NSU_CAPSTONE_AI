# MSCLAP ModelRuntime

`app/inference/model_runtime.py`의 `ModelRuntime`은 프로세스당 MSCLAP 모델 1개를 소유한다.
Text·Audio Embedding 생성기는 이 모델을 주입받고, 모델 추론 구간은 하나의 공유 guard로 직렬화된다.
설계 이유와 대안은 [ADR-0011](../adr/ADR-0011-model-runtime-single-instance.md)에 있다.

이 문서는 현재 구현과 사용 규칙을 설명한다. 업무 HTTP API 연결(W3~W5), 대기 상한값, HTTP 상태코드·오류 코드,
외부 Readiness 계약(서버 협의 021, Proposed)은 아직 정하지 않았다.

## 구성 요소

| 이름 | 역할 |
| --- | --- |
| `ModelState` | `NOT_STARTED`, `LOADING`, `READY`, `FAILED`, `SHUTTING_DOWN` |
| `ModelRuntime.start()` | `NOT_STARTED`일 때만 `LOADING`으로 바꾸고 daemon 로더 스레드 1개를 시작한다. 동시·순차 중복 호출에도 모델은 1번만 만든다. |
| `ModelRuntime.shutdown()` | 상태를 `SHUTTING_DOWN`으로 바꾸고 생성기 참조를 버린 뒤 바로 반환한다. 진행 중 추론은 끝까지 실행된다. |
| `ModelRuntime.state` | 현재 상태. 내부 판단용이며 Health 응답에는 쓰지 않는다. |
| `text_generator()`, `audio_generator()` | `READY`일 때 주입된 생성기를 돌려준다. 그 밖의 상태에서는 lock을 기다리지 않고 즉시 `ModelNotReady`. |
| `registration_slot()` | 동시 등록 1건을 위한 컨텍스트 매니저. 즉시 판정하며 실패 시 `RegistrationBusy`. |
| `ModelNotReady`, `InferenceBusy`, `RegistrationBusy` | 내부 예외. HTTP 상태코드·오류 코드 매핑은 W3·W4에서 정한다. |
| `InferenceGuardReentry` | 같은 스레드가 guard를 다시 잡으려 할 때의 내부 오류(Deadlock 대신 즉시 실패). |

## 로드 절차

1. `AI_TORCH_NUM_THREADS`가 있으면 로드 전에 `torch.set_num_threads(n)`을 호출한다. 없으면 호출하지 않는다.
   - 적용 범위 한계: `torch.set_num_threads`는 로더 스레드에서 호출된다. dev 이미지에서 확인한 결과, 호출 뒤 새로 만든 스레드는 `torch.get_num_threads()`가 설정값(예: 1)이지만, 그 전에 이미 torch 스레드 상태가 초기화된 스레드(예: main thread)는 기존 값(4)으로 남는다. 따라서 이 설정은 로드 이후 처음 torch를 쓰는 스레드에만 적용된다. 실제 요청 스레드에 적용되는지는 runtime-perf 실험에서 측정한다.
2. `torch.random.fork_rng(devices=[])`와 Python `random` 상태 저장·복원 안에서 다음을 실행한다. Audio 기본 로드 경로와 같은 방식이다.
   - `load_pinned_msclap_model()`로 calibration-pinned `ClapModel` wrapper를 만든다. 이 함수는 기존 `TextEmbeddingGenerator._load_pinned_model`의 본문을 옮긴 것이며 로드 절차는 바꾸지 않았다.
   - `TextEmbeddingGenerator(model=wrapper, inference_guard=guard)`
   - `AudioEmbeddingGenerator(model=wrapper.model, inference_guard=guard)`
   - 각 생성기의 기존 checkpoint·구현·GPT-2 identity 검증이 그대로 실행된다. Audio identity는 기존처럼 첫 사용 때 검증한다.
3. 로드가 끝났을 때 상태가 여전히 `LOADING`이면 `READY`로 바꾼다. 그 사이 `shutdown()`이 호출됐으면 `READY`로 바꾸지 않고 참조를 버린다.

자동 재시도는 없다. 지연 로드(첫 요청 때 로드)도 없다.

## 추론 guard

- `threading.Lock` 1개이며 Text와 Audio가 공유한다.
- Text: 토큰 수 계산(`tokenizer.encode_plus`)과 `encode_text` 구간만 guard 안에서 실행한다. 결과 검증과 metadata 구성은 guard 밖이다.
- Audio: 기존 `_generation_lock` 구간과 같은 범위다(모델 준비 확인, `get_audio_embeddings`, Chunk 정규화·Mean Pooling). 디코딩·Chunk 파일 생성은 guard 밖이다.
- guard를 얻기 전에 `READY`가 아니면 즉시 `ModelNotReady`. 기다리는 동안 shutdown이 시작되면 guard를 얻은 뒤 다시 확인하고 `ModelNotReady`로 끝낸다.
- `AI_INFERENCE_LOCK_TIMEOUT_SECONDS`가 있으면 `acquire(timeout=...)` 실패 시 `InferenceBusy`. 없으면 무제한 대기한다.
- 대기 상한은 guard를 **얻기 전** 대기에만 적용된다. **이미 시작된 torch 호출은 취소할 수 없다.**
- 같은 스레드가 guard를 잡은 채 다시 잡으면 `InferenceGuardReentry`로 즉시 실패한다.
- guard는 `try/finally`(컨텍스트 매니저)로 해제되므로 예외가 나도 남지 않는다.
- `inference_guard`를 주지 않은 생성기는 기존과 같다. Audio는 모듈 공용 `_generation_lock`, Text는 lock 없음.

## 등록 slot

- `threading.BoundedSemaphore(1)`을 `blocking=False`로 잡는다. 다른 등록이 진행 중이면 기다리지 않고 `RegistrationBusy`.
- `with runtime.registration_slot():` 블록이 끝나면(예외 포함) 반환된다.
- 획득 순서는 **slot → 추론 guard**로만 한다. guard를 잡은 채 slot을 잡지 않는다.
- 실제 등록 경로 연결은 W3 범위이며 이번에는 만들지 않았다.

## 환경변수

`ModelRuntimeSettings.from_environment()`가 서버 시작(lifespan) 때 읽는다. 잘못된 값이면 예외가 나서 서버가 시작되지 않는다.

| 변수 | 기본 | 허용 값 | 의미 |
| --- | --- | --- | --- |
| `AI_MODEL_PRELOAD` | `true` | `true`/`false`(대소문자 무시) | 시작 시 백그라운드 로드 여부 |
| `AI_TORCH_NUM_THREADS` | 미설정 | 1 이상의 정수 | 설정 시에만 로드 전에 `torch.set_num_threads` 호출 |
| `AI_INFERENCE_LOCK_TIMEOUT_SECONDS` | 미설정(무제한) | 0보다 큰 유한한 숫자 | 추론 guard 대기 상한 |
| `AI_MODEL_LOAD_FAILURE_EXIT` | `true` | `true`/`false` | 로드 실패 시 프로세스를 non-zero로 종료 |

빈 문자열도 잘못된 값으로 거부한다. 운영 대기 상한값은 서버 협의 017·019에서 정해지지 않았으므로 기본은 무제한이다.

`compose.dev.yaml`은 `AI_MODEL_PRELOAD=false`를 설정한다. 개발 서버는 모델 cache 없이도 뜨고 `--reload` 때마다 30초 이상 로드하지 않는다.
`compose.yaml`(runtime)은 기본값(preload=true, 실패 시 종료)을 그대로 쓴다. 따라서 runtime 컨테이너는 **준비된 모델 cache가 없으면 시작 후 로드에 실패해 종료한다.**

## 로드 실패와 프로세스 종료

`AI_MODEL_LOAD_FAILURE_EXIT=true`(기본)일 때 로드 실패는 복구 불가능한 실패로 본다.

1. 상태를 `FAILED`로 바꾸고 오류를 ERROR 로그로 남긴 뒤 flush한다. 예외 종류와 `TextEmbeddingError`의 고정 메시지만 남기고, 경로나 비밀값이 섞일 수 있는 임의 예외 메시지·traceback은 남기지 않는다.
2. 자기 프로세스에 `SIGTERM`을 보내 uvicorn graceful shutdown을 시작한다. 새 연결 수신 중단 → 진행 중 연결 완료 대기 → lifespan 종료 순서다.
3. lifespan 종료에서 `runtime.shutdown()`이 실패 종료 요청을 확인하고, 로그를 flush한 뒤 `os._exit(1)`로 끝낸다.
4. 2~3이 `FAILURE_EXIT_GRACE_SECONDS`(10초) 안에 끝나지 않으면 watchdog이 `os._exit(1)`로 강제 종료한다.

uvicorn 0.54는 graceful shutdown 뒤 받은 signal을 다시 발생시키지만, 컨테이너 PID 1에서는 기본 처리기의 `SIGTERM`이 무시되어 종료 코드 0으로 끝날 수 있다. 그래서 정상 종료 경로를 거친 뒤 마지막 단계에서 non-zero 종료 코드를 직접 보장한다.
현재 `compose.yaml`에는 restart 정책이 없으므로 종료된 컨테이너는 자동으로 다시 시작되지 않는다. 재시작·crash loop 정책은 정하지 않았다.

`false`면 프로세스는 살아 있고 runtime은 `FAILED`에 머문다(개발용). 업무 요청은 `ModelNotReady`가 된다.

## Health와의 관계 (주의)

- `/health/live`, `/health/ready`의 동작과 응답은 바꾸지 않았다. Health는 runtime 상태를 읽지 않고 guard도 잡지 않는다. 그래서 로드 중이나 추론 중에도 바로 응답한다.
- 외부 Readiness 계약(서버 협의 021)은 Proposed이므로 모델 준비 여부는 `/health/ready`에 드러나지 않는다.
- **위험**: 운영에서 `AI_MODEL_PRELOAD=false`를 잘못 쓰면 모델이 영영 로드되지 않지만 `/health/ready`는 DB만 보고 `ok`를 돌려준다. 이 설정 오류는 외부 readiness로 드러나지 않는다. 시작 시 WARNING 로그만 남는다.
- 같은 이유로 `AI_MODEL_LOAD_FAILURE_EXIT=false`에서 로드 실패도 외부 Health로 드러나지 않는다.

## 이벤트 루프와 threadpool 규칙

- runtime API와 생성기는 모두 **동기**이며 guard에서 오래 기다릴 수 있다.
- 업무 엔드포인트(W3·W4)는 `def` 엔드포인트로 만들거나 `anyio.to_thread.run_sync`로 호출해야 한다. `async def` 안에서 직접 부르면 이벤트 루프가 멈추고 Health까지 응답하지 못한다.
- `def` 엔드포인트는 AnyIO 기본 threadpool(기본 40개)을 쓴다. 대기 상한이 없을 때 추론 요청이 몰리면 guard를 기다리는 스레드가 threadpool을 모두 차지해 Health 같은 다른 `def` 엔드포인트까지 늦어질 수 있다. 대기 상한, 동시 요청 제한, 별도 limiter는 W3·W4에서 정한다.

## uvicorn worker 1개 제약

`ModelRuntime`은 **프로세스 단위**다. uvicorn `--workers N`이나 여러 프로세스를 띄우면 프로세스마다 모델이 1개씩 로드되어 메모리가 N배가 되고, guard와 등록 slot도 프로세스끼리 공유되지 않는다. 현재 Dockerfile·compose처럼 worker 1개로 실행한다.

## W1 실험 참고값

PR #104(`main` `006bfab`로 merge됨)의 `docs/experiments/demo-memory-swap-validation/` 측정(로컬 Docker Desktop, `--cpus=2`, HTTP·AWS 아님) 기준이다.
cold load 약 30~39초, 모델 1개 warm 약 1.0GiB, Audio 생성 중 약 1.4GiB, 로드 중 최대 약 1.6GiB, `torch.get_num_threads()=4`였다.
이 값은 참고값이며 운영 SLA나 instance 크기를 보장하지 않는다.

## 테스트

fake 모델·종료 함수를 주입해 실제 모델 없이 검증한다.

```powershell
docker run --rm -v "${PWD}:/workspace:ro" -w /workspace -e PYTHONDONTWRITEBYTECODE=1 --entrypoint python nsu-capstone-ai:dev -m pytest -q -p no:cacheprovider tests/inference tests/api tests/core/test_config.py
```

실제 모델 경로 회귀(기존 기본 경로와 runtime 경로의 벡터 일치 등)는 모델 cache가 필요하며 자동 테스트에 포함하지 않는다.

### 실제 모델 회귀 결과 (2026-12-03, 1회 수동 실행)

저장소 밖 harness로 기존 기본 경로(`TextEmbeddingGenerator()`, `AudioEmbeddingGenerator()`)와 runtime 경로를 각각 별도 컨테이너에서 실행해 비교했다. 자동 테스트가 아니다.

- 환경: commit `e8de125`, 이미지 `nsu-capstone-ai:dev` `sha256:b39ae395…5bda`, `--cpus=2`, Python 3.11.18, msclap 1.3.3, torch/torchaudio 2.1.2+cpu, transformers 4.35.2, tokenizers 0.15.2, numpy 1.26.4. `torch.get_num_threads()=4`.
- 모델: NSUAI-54 recovery model cache를 읽기 전용으로 mount했고 `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`로 다운로드하지 않았다. checkpoint SHA-256 `2cef4016…a1e6`.
- 입력: canonical 영어 Text 쿼리 5개와 `datasets/audio-format-validation/fixtures`의 Audio 4개(`M1-58.0s-wav_f32.wav`, `M1-58.0s-mp3_cbr128.mp3`, `M2-60.0s-wav_f32.wav`, `M3-58.0s-mp3_cbr128.mp3`). 4개 모두 SHA-256이 integrity manifest와 일치했다. 합성 신호 fixture이며 실제 음악 검증이 아니다.

| 항목 | 결과 |
| --- | --- |
| Text 5개·Audio 4개 벡터(1×1024 float32) bitwise 일치 | PASS (max abs diff 0.0) |
| generation profile SHA 동일 | PASS (Text `cedd4a6d…3dea`, Audio `d4f339d8…4216`) |
| metadata 전체 동일 | PASS |
| PinnedMSCLAP 생성 횟수 | PASS: runtime 1회. 기본 경로는 Text·Audio가 각자 로드해 2회 |
| `load_state_dict` missing keys | PASS: 두 경로 모두 0개 |
| `load_state_dict` unexpected keys | 두 경로 동일. GPT-2 `h.0~11.attn.bias`·`attn.masked_bias` 24개(checkpoint에만 있는 attention buffer, 무작위 초기화와 무관) |
| runtime 로드 전후 전역 RNG(Python·torch·numpy) 동일 | PASS. 기본 Text 경로는 로드 중 RNG 상태를 바꾼다(참고) |

`M3-58.0s-aac_lc_128k.m4a`(AAC)는 두 경로 모두 같은 `audio_decode_or_preprocessing_failed`로 실패해 비교 입력에서 제외했다. 현재 디코딩 범위의 문제이며 runtime과 무관하다.
