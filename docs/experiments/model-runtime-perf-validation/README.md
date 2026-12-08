# W2 ModelRuntime 실기동 성능 측정 (메모리·thread 조건별)

> 이 결과는 실제 uvicorn으로 띄운 `app.main:app` process 안에서 **AI 내부 경로**를 호출해 잰 값이다.
> 업무 HTTP API가 아직 없어서 측정 요청은 HTTP를 거치지 않는다. **HTTP 성능이 아니고 AWS 성능도 아니다.**
> 로컬 Docker Desktop(WSL2) VM에서 측정했다. threshold·SLA를 정하지 않으며(서버 협의 017·019 미확정) 운영 sizing을 **보장하지 않는다**.

## 0. 요약 (측정 사실과 해석을 구분한다)

| 항목 | 측정 사실 (주 결과 23 run) | 해석·후보 (보장 아님) |
| --- | --- | --- |
| 모델 load 시간 | `_load` 17.07–32.68 s (C 17.07–21.67, B 22.86–32.68) | swap이 있는 1GiB(B)에서 더 길다 |
| start→runtime READY | 19.73–36.90 s (C 19.73–26.80, B 26.85–36.90) | 외부 `/health/ready`는 2.75–5.29 s에 이미 200이다(DB만 확인). 모델 준비와 다르다(§6.2) |
| 최대 메모리 | C `memory.peak` 1,657.6–2,048.0 MiB(11 run 중 4 run이 한도 2,048 MiB 도달, OOM 0). B RAM 한도 1,024 MiB + swap peak 765.1–1,144.3 MiB | C의 한도 도달분에는 page cache가 포함된다(§6.3) |
| thread 후보 | `AI_TORCH_NUM_THREADS=2`가 B·C 모두 Text·Audio·동시성·혼합에서 가장 빨랐다. 미설정은 측정값 4이고 4와 비슷했다 | `--cpus=2`에서는 2가 후보다. 다른 vCPU 수에서는 다시 측정해야 한다(§7, §8) |
| 단일 검색(N=1 마지막 완료 p50) | t2 0.120–0.130 s, t1 0.166–0.196 s, t4·미설정 0.204–0.302 s | |
| 동시 검색 N=4 마지막 완료 p50 | t2 0.469–0.536 s, t1 0.627–0.699 s, t4·미설정 0.869–1.220 s | B에서 N=2 max 7.285 s(B-unset)·3.256 s(B-1) 이상값이 있었다(§6.5) |
| Audio guard 선점 중 Text 대기 | 혼합 N=4 lock 대기 합산 p50 1.359–2.860 s, Text 마지막 완료 run별 p50 1.616–3.930 s | Text는 Audio의 남은 guard 시간만큼 기다린다. Audio를 빠르게 하는 thread 설정이 대기도 줄였다(§6.6) |
| thread 적용(6위치) | 명시 설정 1·2·4는 loader 로드 후·측정 thread·모든 추론 thread에 적용됐다. main thread는 모든 run에서 4였다 | 추론에 쓰이지 않는 main thread만 기본값이다(§7) |
| 권장 RAM·swap 후보 | §9 | threshold·SLA가 아니다 |

## 1. 목적과 범위

W2 `ModelRuntime`([ADR-0011](../../adr/ADR-0011-model-runtime-single-instance.md), [MODEL_RUNTIME 가이드](../../guides/MODEL_RUNTIME.md))을 production 진입점과 같은 lifespan으로 띄워 다음을 측정했다.

- process 시작 → `/health/live` 200, → `/health/ready` 200(DB만 확인), → runtime `READY`(모델 준비), 모델 load 시간
- cgroup `memory.peak`, `memory.swap.peak`, READY 직후 idle 구간 메모리
- Text·Audio 단일 지연, 검색 동시성 N=1·2·4의 마지막 완료 시간, **Audio guard 선점 상황 재현** 중 Text N=1·2·4의 마지막 완료와 lock 대기
- `AI_TORCH_NUM_THREADS` 미설정·1·2·4가 실제 추론 thread에 적용됐는지
- OOM·timeout·실패 수, 모델 생성 횟수

`/health/ready`는 서버 협의 021(Proposed) 현재 구현대로 **DB만 본다.** 모델 준비 여부는 runtime 상태(READY 로그)로 따로 쟀으며 두 값을 다른 열로 둔다.

측정하지 않은 것은 §10에 있다.

## 2. 조건

모든 AI container는 `--cpus=2`로 실행했다. 계획은 조건마다 3 run, 모두 24 run이었다. **주 결과는 23 run이다.** C-4-r3는 NOT_RUN이다(§6.1). run 순서는 round-robin이다(r1: B-unset, B-1, B-2, B-4, C-unset, C-1, C-2, C-4 → r2 → r3). 실험 container는 한 번에 하나만 실행했다.

| 메모리 조건 | docker 인자 | 기대 memory.max | 기대 memory.swap.max |
| --- | --- | --- | --- |
| B | `--memory=1g --memory-swap=3g` | 1,073,741,824 | 2,147,483,648 |
| C | `--memory=2g --memory-swap=2g` | 2,147,483,648 | 0 |

| thread 조건 | 환경변수 |
| --- | --- |
| unset | `AI_TORCH_NUM_THREADS` 없음(torch 기본값) |
| 1 / 2 / 4 | `AI_TORCH_NUM_THREADS=1` / `2` / `4` |

`AI_MODEL_PRELOAD`, `AI_INFERENCE_LOCK_TIMEOUT_SECONDS`, `AI_MODEL_LOAD_FAILURE_EXIT`는 설정하지 않았다(production 기본값: preload, 무제한 대기, 실패 시 종료). 설정돼 있으면 harness가 실행을 거부한다.

run마다 container 안에서 실제 cgroup 값을 읽어 판정했다(`results.json` `runs[].condition_validity`, `cgroup_limits`).

- `memory.max`·`memory.swap.max`가 기대값과 같아야 한다.
- `cpu.max = 200000 100000`이어야 한다.
- B에서는 VM swap 여유가 2GiB 이상이고 시작 시 VM swap 사용량이 0이어야 한다.
- 실험 대상 app/ tree가 기대값과 같아야 한다(§3).

주 결과 23 run 모두 판정을 통과했다. `memory.max`·`memory.swap.max`는 B가 1,073,741,824 / 2,147,483,648, C가 2,147,483,648 / 0이었다. `cpu.max`는 모두 `200000 100000`이었다. 시작 시 VM swap 사용량은 모두 0이었다.

## 3. 환경

| 항목 | 값 |
| --- | --- |
| 실험 대상 production 코드 | commit `323c949`의 app/ tree `b95b1b34ab789751eb74eb03619636b271062ece`(PR #105 Head `f6b9ff5`의 app/ tree와 같음, Main 확인). run마다 host(`git rev-parse HEAD:app`)와 container(파일 내용으로 git tree id 계산) 양쪽에서 확인했고, 다르면 실행을 거부하게 했다. 23 run 모두 일치했다. |
| 실행 commit | harness commit `5bce658`(`REPO_COMMIT`). harness SHA-256 `8fbd2320…f8e0`, W1 harness SHA-256은 결과의 `w1_harness_sha256` |
| AI image | `nsu-capstone-ai:dev` `sha256:b39ae3956a28e7e8c84a013be0c35298e4dd950ae3608e9493b2dac866b15bda`(W1과 같음). worktree source를 read-only bind mount했다. |
| Packages | msclap 1.3.3, torch 2.1.2+cpu, torchaudio 2.1.2+cpu, transformers 4.35.2, tokenizers 0.15.2, numpy 1.26.4, psycopg 3.3.8, soundfile 0.14.0. uvicorn 0.54.0, fastapi 0.162.2 |
| Model cache | NSUAI-54 recovery `supplement-v2/model-cache`를 read-only mount했다(run마다 쓰기 시도가 `OSError`로 실패함을 확인). `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1` |
| Checkpoint·GPT-2 | `CLAP_weights_2023.pth` `2cef4016…a1e6`, `model.safetensors` `248dfc39…a707`, tokenizer 파일 SHA는 W1과 같다(`external.environment.model_file_sha256`). app의 SHA 검증과 harness 재계산이 모두 일치했다. |
| DB | 격리 container `perf-pg`(`pgvector/pgvector:0.8.6-pg18` `sha256:2ba9ca5f…7a`, PostgreSQL 18.6, pgvector 0.8.6), network `perf-net`. migration 0001–0005 적용. 기존·운영 DB(`nsuai47-9701-db` 등)는 쓰지 않았다. |
| DB alias | `perf-pg`에 `--network-alias w1-demo-mem-pg`를 `perf-net` 안에서만 붙였다. W1 `prepare-db`가 그 host 이름만 허용하므로 W1 harness를 고치지 않고 재사용하기 위해서다. |
| Host/VM | Windows 11(RAM 15.7GiB), Docker Desktop WSL2 VM MemTotal 7.61GiB, 8 CPU, cgroup v2, swap 2GiB. Docker·WSL 설정은 바꾸지 않았다. |
| run 사이 다른 container | `perf-pg`, `nsuai47-9701-db`만 실행 중이었다(run마다 사전·사후 `docker ps`). 실험 container는 한 번에 하나였다. |

## 4. 입력

- **Text query**: `calm instrumental jazz music for a wedding`(W1과 같음)
- **검색 후보**: NSUAI-54 `canonical-keyphrase-pool-v2.json`(`b7bd3522…7efd67a`)의 실제 저장 벡터 32개(REAL). W1 `prepare-db`로 적재했다(`--synthetic-count 0`). SYNTHETIC 행은 없다. 저장 generation profile SHA는 `d4f339d8…4216`이다.
- **Audio**: `M1-58.0s-mp3_cbr128.mp3`(SHA `d7162ffe…242e`, manifest와 일치). **합성 신호 fixture이며 실제 음악 검증이 아니다.**

## 5. 방법

### 5.1 process 구성

container 하나에 process 3개를 둔다.

1. **sampler**: W1 `measure_demo_memory sample`을 그대로 쓴다. 100ms마다 `memory.current`, `memory.swap.current` 등을 기록하고 종료 때 `memory.peak`, `memory.swap.peak`, `memory.events`를 남긴다.
2. **probe**: `measure_runtime_perf probe`. server보다 1초 먼저 시작한다.
   - 첫 200을 볼 때까지 `/health/live`는 50ms, `/health/ready`는 100ms 간격으로 polling한다. 연결 거부도 시도로 기록한다.
   - 둘 다 200을 본 뒤에는 1초 간격으로 낮춘다. 측정 중 Health 요청이 CPU를 덜 쓰게 하기 위해서다.
3. **server**: `measure_runtime_perf serve`.
   - 기록용 wrapper를 설치한 뒤 `uvicorn.Server(uvicorn.Config(app.main.app, host='127.0.0.1', port=8000, workers=1, lifespan='on', access_log=False))`를 main thread에서 실행한다.
   - production Dockerfile CMD(`uvicorn app.main:app` CLI)와는 진입점과 access log 설정만 다르다. 같은 `uvicorn.Server`와 lifespan(`ModelRuntimeSettings.from_environment()` → `ModelRuntime` → `start()`)을 쓴다.

### 5.2 시각 기준

- **process 시작**: 커널이 기록한 server process 시작 시각(`/proc/self/stat` starttime + `/proc/stat` btime, 10ms 해상도). 모든 시각은 같은 container의 wall clock이다.
- **start → live 200, start → ready 200**: probe가 처음 200을 받은 요청의 시작 시각에서 process 시작 시각을 뺐다. polling 간격(50ms/100ms)만큼 늦게 잡힐 수 있다.
- **start → runtime READY**: `app.inference.model_runtime` logger에 붙인 handler가 받은 `MSCLAP model runtime is ready.` record의 시각이다. production이 상태를 `READY`로 바꾼 직후 남기는 로그다.
  - 교차 검증으로 측정 thread가 `app.state.model_runtime.state`를 20ms 간격으로 polling했다. 두 시각의 차이가 0.1초를 넘으면 run에 오류를 표시한다.
- **model load**: `ModelRuntime._load`를 감싼 wrapper의 시작~종료 시간이다. `torch.set_num_threads`, `load_pinned_msclap_model()`, Text·Audio 생성기 생성이 포함된다.

### 5.3 측정 요청 주입 (HTTP 업무 API 없음)

READY 후 같은 process의 측정 thread가 `app.state.model_runtime`의 `text_generator()`·`audio_generator()`를 받는다. 이 생성기에는 production이 주입한 공유 guard가 들어 있다.

1. READY 직후 10초 idle(READY 후 idle 메모리 구간)
2. **Text 단일**: warm-up 3 + 30회 `generate`
3. **Audio 단일**: warm-up 1 + 10회 `generate`(디코딩·Chunk 생성은 guard 밖, 모델 추론은 guard 안)
4. **검색 동시성 N=1·2·4**: 요청 = `CandidateSearch(generator=runtime.text_generator()).search(query, 후보 32)`, 실제 격리 DB 사용. 각 N마다 warm-up 1 + 20 round.
   - W1 `run_concurrent_round`를 그대로 썼다. barrier 해제 직전 main thread가 찍은 **공통 시작 시각**부터 가장 늦은 완료까지가 `마지막 완료`다.
5. **Audio guard 선점 상황 재현 N=1·2·4**: 각 N마다 warm-up 1 + 10 round.
   - Audio thread가 `with runtime.registration_slot():` 안에서 Audio `generate`를 시작한다. DB 저장은 하지 않는다.
   - guard 계측 wrapper가 **Audio가 공유 guard를 실제로 획득한 순간** Event를 set한다. 그 직후 공통 시작 시각을 찍고 Text 검색 N개를 출발시킨다(W1 `run_concurrent_round`).
   - Text는 Audio가 guard를 놓을 때까지 기다린다. 이 결과는 등록 HTTP API의 응답시간이 아니며 **절대 최악 응답시간도 아니다.** Audio 추론이 guard를 잡고 있는 시점에 검색이 몰린 상황 하나를 재현한 것이다.
6. 마지막 10초 idle 후 `server.should_exit = True`로 uvicorn graceful shutdown(lifespan `runtime.shutdown()`)

중단 cap(W1과 같음): 모델 load 20분, 요청·round 60초. 실험을 끊기 위한 값이며 운영 timeout이 아니다.

### 5.4 guard 계측 (production 무변경)

`InferenceGuard.__enter__`·`__exit__`를 class 수준 wrapper로 교체했다. wrapper는 원래 함수를 그대로 호출하고 예외도 그대로 전파한다.

- 기록 항목: 요청 시각, 획득 시각, 해제 시각, 획득 순서, 추론 thread의 `torch.get_num_threads()`(획득 직후·해제 직전)
- `lock 대기` = 획득 − 요청, `guard 안` = 해제 − 획득
- 요청 단위 필드는 W1 이름을 따랐다(`lock_wait`, `text_in_lock`, `after_text`, `lock_order`).
- **W1과의 차이**: W1의 harness lock은 `generator.generate()` 전체를 감쌌다. production guard는 Text의 토큰 수 계산과 `encode_text`만 감싼다. 그래서 `text_in_lock`은 W1보다 짧고 `after_text`(결과 검증·DB·ranking)는 길 수 있다.
- 혼합 round의 `lock_order`는 Audio가 1이고 Text가 2부터다.
- 계측 overhead(사전 검증, 경쟁 없는 guard 20,000회): 원래 진입·해제 약 0.32µs, wrapper 포함 약 2.69µs, 호출당 추가 약 **2.4µs**(thread 값 조회 포함). 요청 하나에 guard 진입은 1회다.

다른 계측도 기록만 한다.

- `ModelRuntime._load` wrapper(시간, loader thread의 thread 값)
- runtime logger handler(READY 시각). root logger에는 handler가 없어 기존 로그 출력은 바뀌지 않는다.
- msclap `CLAP.__init__` counter(W1과 같음, 모델 생성 횟수)

### 5.5 torch thread 기록

`torch.get_num_threads()`는 해당 thread에서 본 **intra-op 병렬 설정값**이다. OS thread 수나 CPU 사용량이 아니다.

- 기록 위치: main thread(uvicorn 시작 전, 종료 후), loader thread(`_load` 전후), 측정 thread, 모든 추론 thread(Text 단일, Audio 단일, 동시 검색, 혼합 Audio·Text; guard 획득 직후와 해제 직전)
- 설정값(환경변수)과 측정값을 따로 기록했다(`runs[].env_torch_threads`, `runs[].threads`).
- 명시적 설정(1·2·4)이 있는데 추론 thread나 loader의 값이 다르면 그 run은 `THREAD_MISMATCH`로 정상 집계에서 제외한다.

### 5.6 통계

- percentile은 W1 `summarize`를 그대로 쓴다: `(n-1)q` 선형 보간, **표본 80개 이하의 p95는 탐색값(\*)**.
- 표의 `run별` 열은 포함된 run 각각의 값 범위(최소–최대)다. 조건별 판단은 이 값을 기준으로 한다.
- `합산` 열은 포함된 run의 표본을 합친 값이며 **참고값**이다. run 사이의 차이를 숨길 수 있다.
- 실패·timeout·OOM 표본은 빼지 않고 `failed`로 센다. 제외된 run은 사유와 raw를 보존했다(§6.1).

## 6. 결과

### 6.1 run 유효성

<!-- BEGIN generated:validity -->
| 조건 | 포함 run | 제외 run | NOT_RUN | OOM run | timeout run | INVALID run | 추론 thread 측정값 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| B-unset | 3/3 | 0 | 0 | 0 | 0 | 0 | 4 |
| B-1 | 3/3 | 0 | 0 | 0 | 0 | 0 | 1 |
| B-2 | 3/3 | 0 | 0 | 0 | 0 | 0 | 2 |
| B-4 | 3/3 | 0 | 0 | 0 | 0 | 0 | 4 |
| C-unset | 3/3 | 0 | 0 | 0 | 0 | 0 | 4 |
| C-1 | 3/3 | 0 | 0 | 0 | 0 | 0 | 1 |
| C-2 | 3/3 | 0 | 0 | 0 | 0 | 0 | 2 |
| C-4 | 2/2 | 0 | 1 | 0 | 0 | 0 | 4 |
<!-- END generated:validity -->

run 구분:

| 구분 | run | 처리 |
| --- | --- | --- |
| 정상(주 결과) | 23 run: r1 8개, B-unset-r2, B-1-r2, 재측정 13개 | 집계에 포함 |
| NOT_RUN | C-4-r3 | 재측정 시작 전 대기에서 Windows FreePhysicalMemory 2,078MB(기준 3,072MB 미만)였고, 직후 Claude Code가 호스트 메모리 부족으로 대기를 중단했다. 사용자 승인으로 C-4는 n=2로 집계했다. |
| 제외(harness 결함) | 첫 B-unset-r1 | harness `fc3f0cb`가 READY를 본 직후 load 종료·READY 로그 기록 전에 값을 복사해 startup 값이 비었다(`COMPLETED_WITH_ERRORS`). `5bce658`에서 고친 뒤 B-unset-r1을 다시 쟀다. raw는 `excluded/`에 보존했다. |
| 비교용(호스트 메모리 압박) | 원래 B-2-r2, B-4-r2, C-{unset,1,2,4}-r2, r3 8개(14 run) | §6.7. 주 결과와 섞지 않는다. raw는 `low-host-memory-original/`에 보존했다. |

호스트 메모리 압박 run의 경위:

- 2026-12-03 23:41 무렵 Claude Code가 호스트 메모리 부족을 이유로 matrix background driver를 killed로 표시했다. 실제로는 하위 `run_matrix.sh`가 계속 실행되어 12-04 00:39에 24 run을 모두 마쳤다.
- worker는 처음에 B-2-r2를 "driver 중단 후 고아 실행, host 사후 snapshot 없음"으로 잘못 보고했고, Main은 그 보고에 따라 B-2-r2를 INVALID로 처리했다. raw는 보존했다.
- worker가 driver가 멈추지 않았고 B-2-r2의 사전·사후 snapshot도 있다는 사실로 보고를 정정했다. Main은 그 무렵의 14 run이 호스트 가용 메모리가 낮은 상태(종료 후 Windows 가용 약 1.1–1.3GB)에서 실행됐다는 이유로 14 run 모두 재측정을 지시했다.
- 원래 14 run은 container 안 기준으로는 모두 exit 0, COMPLETED, cgroup VALID, thread 일치였다. 다만 load가 round마다 늘었다(§6.7).

재측정 규칙: background driver 없이 run 하나씩 foreground로 실행했다. 시작 직전 Windows FreePhysicalMemory가 3,072MB 이상이어야 했고, 미만이면 60초 간격으로 최대 10분 기다렸다. 재측정 13 run의 시작 전 snapshot 값은 3,069–3,975MB였다. 판정은 snapshot보다 몇 초 앞서 했으므로 C-4-r2는 판정 때 3,167MB였고 snapshot 때 3,069MB였다. C-unset-r2는 대기 10회째에 3,166MB가 되어 시작했다. 대기 이력은 `external.remeasure_wait_history`에 있다.

처음 10 run(r1 8개, B-unset-r2, B-1-r2)의 Windows 가용 메모리는 **기록하지 않았다.** 당시 snapshot은 VM 값만 남겼다: VM MemAvailable 6,644–6,838MB, VM swap 사용 0. 그 10 run은 driver가 killed로 표시되기 전(22:59–23:41)에 실행됐다.

### 6.2 startup

<!-- BEGIN generated:startup -->
| 조건 | start→live 200 (s) | start→/health/ready 200, DB만 (s) | start→runtime READY (s) | model load (s) |
| --- | --- | --- | --- | --- |
| B-unset | 3.476–4.663 | 3.498–4.721 | 31.73–35.64 | 27.27–31.98 |
| B-1 | 3.468–4.513 | 3.409–4.566 | 30.97–36.06 | 26.56–32.68 |
| B-2 | 4.614–4.897 | 4.644–4.924 | 30.21–36.90 | 25.70–32.14 |
| B-4 | 3.950–4.281 | 4.047–4.312 | 26.85–29.30 | 22.86–25.47 |
| C-unset | 3.420–5.232 | 3.441–5.261 | 21.71–25.64 | 18.11–20.61 |
| C-1 | 4.003–5.266 | 4.056–5.294 | 25.22–26.80 | 20.68–21.67 |
| C-2 | 3.716–4.410 | 3.737–4.437 | 21.46–23.15 | 17.07–19.48 |
| C-4 | 2.677–3.562 | 2.751–3.637 | 19.73–23.58 | 17.08–20.18 |
<!-- END generated:startup -->

- `/health/live`와 `/health/ready`(DB만)는 process 시작 후 2.68–5.29 s에 200이 됐다. 이때 모델은 아직 `LOADING`이다.
- runtime `READY`는 19.73–36.90 s였다. 그 사이 약 15–33 s 동안 외부 `/health/ready`는 200이지만 모델은 준비되지 않았다. 서버 협의 021(Proposed)이 정해지기 전까지 외부 readiness로 모델 준비를 판단할 수 없다는 뜻이다. 이 실험은 readiness 계약을 바꾸거나 정하지 않는다.
- READY 로그 시각과 state polling(20ms) 시각의 차이는 모든 run에서 0.027 s 이하였다.
- model load는 C 17.07–21.67 s, B 22.86–32.68 s였다. B는 load 중 RAM 한도에 닿아 swap을 쓴다(§6.3).
- process 시작 → `_load` 시작(Python·FastAPI·app import, lifespan 시작)은 약 3–5 s다(live 200 시각과 비슷하다).

### 6.3 메모리

<!-- BEGIN generated:memory -->
| 조건 | memory.peak (MiB) | swap peak (MiB) | READY 후 idle RAM 중앙값 (MiB) | READY 후 idle swap 중앙값 (MiB) |
| --- | --- | --- | --- | --- |
| B-unset | 1024.0–1024.3 | 1007.6–1132.8 | 393.0–524.4 | 526.4–625.2 |
| B-1 | 1024.0 | 765.1–1052.5 | 531.2–657.0 | 362.8–519.8 |
| B-2 | 1024.0 | 869.5–1069.7 | 430.0–576.3 | 521.6–590.5 |
| B-4 | 1024.0–1024.1 | 1059.1–1144.3 | 507.8–591.8 | 445.4–531.5 |
| C-unset | 1927.5–2048.0 | 0.0 | 1155.8–1410.0 | 0.0 |
| C-1 | 1657.6–2048.0 | 0.0 | 1014.4–1409.6 | 0.0 |
| C-2 | 1661.7–1922.8 | 0.0 | 1012.4–1157.3 | 0.0 |
| C-4 | 1741.1–1767.9 | 0.0 | 1013.7–1014.7 | 0.0 |
<!-- END generated:memory -->

- **memory.peak와 swap peak는 같은 시점 값이 아니다.** 더하지 않는다.
- C의 `memory.peak`는 r1 run에서 1,657.6–1,927.5 MiB였고, 재측정 run 4개(C-unset-r2·r3, C-1-r2·r3)에서 한도 2,048.0 MiB에 닿았다. C-2-r3는 1,922.8 MiB였다.
  - 한도에 닿은 run은 `memory.events max`가 1,625–2,748회였다(reclaim). `oom`·`oom_kill`은 0이었다.
  - phase 경계에서 읽은 `memory.stat`의 `file`(page cache)이 그 run들에서 약 495–508 MiB였다. r1 run에서는 1–155 MiB였다. 같은 phase 경계의 `anon` 최대는 C 전체에서 1,269–1,484 MiB였다.
  - 즉 한도 도달분의 상당 부분은 page cache로 보인다. 다만 `anon`은 phase 경계 값이라 load 중 순간 최대는 아니다. 원인(왜 재측정 run에서 page cache가 이 cgroup에 더 많이 잡혔는지)은 분석하지 않았다.
- B는 모든 run에서 RAM이 한도 1,024 MiB에 닿았고 swap peak는 765.1–1,144.3 MiB였다. READY 후 idle 구간에도 swap 362.8–625.2 MiB가 남아 있었다. `memory.events max`는 11,295–39,417회였고 OOM은 0이었다.
- READY 후 idle 구간 RAM 중앙값은 C 1,012.4–1,410.0 MiB, B 393.0–657.0 MiB(+ swap)였다.

### 6.4 Text·Audio 단일 지연 (warm)

<!-- BEGIN generated:latency -->
| 조건 | Text run별 p50 (s) | Text 합산 n / p50 / p95* / max (s) | Audio run별 p50 (s) | Audio 합산 n / p50 / p95* / max (s) |
| --- | --- | --- | --- | --- |
| B-unset | 0.214–0.292 | 90 / 0.247 / 0.346 / 0.388 | 2.756–2.986 | 30 / 2.905 / 3.257 / 3.329 |
| B-1 | 0.146–0.169 | 90 / 0.158 / 0.188 / 0.225 | 2.374–2.482 | 30 / 2.435 / 2.867 / 3.832 |
| B-2 | 0.102–0.105 | 90 / 0.103 / 0.124 / 0.151 | 1.625–1.667 | 30 / 1.653 / 1.778 / 1.834 |
| B-4 | 0.208–0.295 | 90 / 0.267 / 0.381 / 0.536 | 2.452–2.948 | 30 / 2.790 / 3.290 / 3.321 |
| C-unset | 0.207–0.297 | 90 / 0.231 / 0.356 / 0.381 | 2.552–3.082 | 30 / 2.996 / 3.148 / 3.319 |
| C-1 | 0.147–0.151 | 90 / 0.149 / 0.155 / 0.165 | 2.325–2.446 | 30 / 2.360 / 2.539 / 2.646 |
| C-2 | 0.099–0.115 | 90 / 0.104 / 0.128 / 0.133 | 1.741–1.832 | 30 / 1.783 / 1.971 / 2.140 |
| C-4 | 0.226–0.257 | 60 / 0.239 / 0.359 / 0.384 | 2.688–2.836 | 20 / 2.740 / 3.179 / 3.210 |
<!-- END generated:latency -->

\* p95는 탐색값이다(표본 80개 이하).

- `run별 p50`은 run마다의 p50 범위다. `합산`은 참고값이다(C-4는 2 run이라 Text n=60, Audio n=20).
- Text p50: t2 0.099–0.115 s < t1 0.146–0.169 s < t4·미설정 0.207–0.297 s. Audio p50: t2 1.625–1.832 s < t1 2.325–2.482 s < t4·미설정 2.452–3.082 s. B와 C 사이의 차이는 thread 조건 사이의 차이보다 작았다.
- Audio 시간에는 guard 밖 디코딩·Chunk 파일 생성이 포함된다(`results.json` `audio.before_guard`).

### 6.5 검색 동시성 (공통 시작 시각 → 마지막 완료, 요청 = full search, 후보 32 REAL)

<!-- BEGIN generated:concurrency -->
| 조건 | N | 마지막 완료 run별 p50 (s) | 마지막 완료 run별 max (s) | 마지막 완료 합산 n / p50 / max (s) | lock 대기 합산 p50 / max (s) |
| --- | --- | --- | --- | --- | --- |
| B-unset | 1 | 0.229–0.302 | 0.387–0.445 | 60 / 0.273 / 0.445 | 0.000 / 0.000 |
| B-unset | 2 | 0.505–0.604 | 0.788–7.285 | 60 / 0.571 / 7.285 | 0.054 / 0.894 |
| B-unset | 4 | 1.149–1.220 | 1.315–1.478 | 60 / 1.198 / 1.478 | 0.300 / 1.070 |
| B-1 | 1 | 0.175–0.196 | 0.220–0.247 | 60 / 0.189 / 0.247 | 0.000 / 0.000 |
| B-1 | 2 | 0.332–0.435 | 0.379–3.256 | 60 / 0.339 / 3.256 | 0.071 / 0.514 |
| B-1 | 4 | 0.680–0.699 | 0.757–1.039 | 60 / 0.693 / 1.039 | 0.279 / 0.718 |
| B-2 | 1 | 0.121–0.130 | 0.136–0.153 | 60 / 0.122 / 0.153 | 0.000 / 0.000 |
| B-2 | 2 | 0.229–0.263 | 0.243–0.329 | 60 / 0.239 / 0.329 | 0.043 / 0.133 |
| B-2 | 4 | 0.469–0.536 | 0.499–0.595 | 60 / 0.487 / 0.595 | 0.165 / 0.431 |
| B-4 | 1 | 0.204–0.296 | 0.256–0.395 | 60 / 0.212 / 0.395 | 0.000 / 0.000 |
| B-4 | 2 | 0.407–0.602 | 0.486–0.792 | 60 / 0.500 / 0.792 | 0.048 / 0.348 |
| B-4 | 4 | 0.869–1.205 | 1.011–1.395 | 60 / 1.081 / 1.395 | 0.352 / 0.981 |
| C-unset | 1 | 0.240–0.299 | 0.396–0.397 | 60 / 0.295 / 0.397 | 0.000 / 0.000 |
| C-unset | 2 | 0.489–0.599 | 0.698–0.759 | 60 / 0.590 / 0.759 | 0.034 / 0.350 |
| C-unset | 4 | 1.082–1.199 | 1.340–1.400 | 60 / 1.188 / 1.400 | 0.309 / 0.989 |
| C-1 | 1 | 0.166–0.171 | 0.176–0.191 | 60 / 0.168 / 0.191 | 0.000 / 0.000 |
| C-1 | 2 | 0.310–0.346 | 0.317–0.397 | 60 / 0.327 / 0.397 | 0.068 / 0.176 |
| C-1 | 4 | 0.627–0.674 | 0.658–0.730 | 60 / 0.641 / 0.730 | 0.235 / 0.528 |
| C-2 | 1 | 0.120–0.129 | 0.145–0.165 | 60 / 0.126 / 0.165 | 0.000 / 0.000 |
| C-2 | 2 | 0.237–0.284 | 0.260–0.331 | 60 / 0.251 / 0.331 | 0.044 / 0.147 |
| C-2 | 4 | 0.473–0.522 | 0.515–0.618 | 60 / 0.485 / 0.618 | 0.160 / 0.441 |
| C-4 | 1 | 0.212–0.240 | 0.367–0.396 | 40 / 0.214 / 0.396 | 0.000 / 0.000 |
| C-4 | 2 | 0.492–0.495 | 0.593–0.803 | 40 / 0.492 / 0.803 | 0.049 / 0.347 |
| C-4 | 4 | 0.980–1.048 | 1.287–1.435 | 40 / 1.001 / 1.435 | 0.328 / 1.058 |
<!-- END generated:concurrency -->

- 모든 round에서 실패·timeout은 0이었다.
- 마지막 완료는 대략 N × 단일 검색 시간에 비례했다(guard 직렬화). N=4 run별 p50: t2 0.469–0.536 s, t1 0.627–0.699 s, t4·미설정 0.869–1.220 s.
- B에서 N=2의 max가 B-unset 7.285 s, B-1 3.256 s인 round가 각각 하나씩 있었다. 같은 조건 다른 run의 max는 0.38–0.79 s였다. B는 idle 중에도 swap을 쓰고 있으므로 swap-in 지연일 수 있으나 원인은 분석하지 않았다. C에는 이런 값이 없었다.
- lock 대기는 production guard에서 잰 값이다(§5.4).

### 6.6 Audio guard 선점 상황 재현 중 Text 검색 (Audio guard 획득 직후 공통 시작 → Text 마지막 완료)

<!-- BEGIN generated:mixed -->
| 조건 | N | 마지막 완료 run별 p50 (s) | 마지막 완료 run별 max (s) | 마지막 완료 합산 n / p50 / max (s) | lock 대기 합산 p50 / max (s) | 실패 경합 round (Audio 실패, 합계) |
| --- | --- | --- | --- | --- | --- | --- |
| B-unset | 1 | 2.696–2.801 | 3.291–3.433 | 30 / 2.720 / 3.433 | 2.377 / 2.929 | 0 |
| B-unset | 2 | 2.842–3.216 | 3.235–3.693 | 30 / 3.119 / 3.693 | 2.477 / 3.268 | 0 |
| B-unset | 4 | 3.320–3.865 | 3.945–4.353 | 30 / 3.717 / 4.353 | 2.860 / 3.895 | 0 |
| B-1 | 1 | 2.005–2.260 | 2.200–2.685 | 30 / 2.067 / 2.685 | 1.879 / 2.437 | 0 |
| B-1 | 2 | 2.115–2.218 | 2.344–2.680 | 30 / 2.192 / 2.680 | 1.933 / 2.468 | 0 |
| B-1 | 4 | 2.530–2.706 | 2.749–3.484 | 30 / 2.654 / 3.484 | 2.205 / 3.190 | 0 |
| B-2 | 1 | 1.274–1.337 | 1.386–1.482 | 30 / 1.284 / 1.482 | 1.130 / 1.324 | 0 |
| B-2 | 2 | 1.338–1.434 | 1.443–1.533 | 30 / 1.370 / 1.533 | 1.172 / 1.354 | 0 |
| B-2 | 4 | 1.616–1.873 | 1.999–3.221 | 30 / 1.679 / 3.221 | 1.359 / 3.074 | 0 |
| B-4 | 1 | 2.054–2.819 | 2.968–4.136 | 30 / 2.564 / 4.136 | 2.122 / 3.736 | 0 |
| B-4 | 2 | 2.354–2.965 | 2.772–3.343 | 30 / 2.758 / 3.343 | 2.186 / 3.031 | 0 |
| B-4 | 4 | 2.784–3.784 | 3.961–4.230 | 30 / 3.555 / 4.230 | 2.678 / 3.890 | 0 |
| C-unset | 1 | 2.694–3.063 | 3.072–3.640 | 30 / 2.889 / 3.640 | 2.498 / 3.023 | 0 |
| C-unset | 2 | 2.768–3.338 | 3.399–3.596 | 30 / 3.098 / 3.596 | 2.554 / 3.198 | 0 |
| C-unset | 4 | 3.459–3.930 | 3.699–4.088 | 30 / 3.638 / 4.088 | 2.839 / 3.672 | 0 |
| C-1 | 1 | 2.003–2.119 | 2.213–2.353 | 30 / 2.026 / 2.353 | 1.857 / 2.173 | 0 |
| C-1 | 2 | 2.106–2.269 | 2.271–2.459 | 30 / 2.202 / 2.459 | 1.944 / 2.285 | 0 |
| C-1 | 4 | 2.478–2.595 | 2.671–2.913 | 30 / 2.503 / 2.913 | 2.122 / 2.727 | 0 |
| C-2 | 1 | 1.291–1.396 | 1.332–1.678 | 30 / 1.316 / 1.678 | 1.164 / 1.493 | 0 |
| C-2 | 2 | 1.389–1.498 | 1.482–1.696 | 30 / 1.425 / 1.696 | 1.222 / 1.522 | 0 |
| C-2 | 4 | 1.646–1.898 | 1.805–2.100 | 30 / 1.755 / 2.100 | 1.399 / 1.926 | 0 |
| C-4 | 1 | 2.513–2.569 | 2.715–2.847 | 20 / 2.513 / 2.847 | 2.185 / 2.394 | 0 |
| C-4 | 2 | 2.836–2.894 | 3.166–3.240 | 20 / 2.850 / 3.240 | 2.359 / 2.900 | 0 |
| C-4 | 4 | 3.309–3.431 | 3.763–3.821 | 20 / 3.353 / 3.821 | 2.635 / 3.515 | 0 |
<!-- END generated:mixed -->

- 이 표는 **Audio guard 선점 상황 재현**이다. 등록 HTTP API의 응답시간이나 절대 최악 응답시간이 아니다.
- Audio guard 획득 → 공통 시작까지는 최대 수 ms였다(`audio_acquired_to_common_start`). 모든 round에서 Audio가 guard를 먼저 잡았고(`audio_guard_not_acquired` 0), Text·Audio 실패와 timeout은 0이었다.
- Audio가 guard를 잡지 못했거나 guard 획득 뒤 실패한 round는 실패한 경합 측정(`failed_contention_rounds`)으로 세고, 그 round의 Text 시간은 성공 통계·합산에서 빼며 실패로 센다(raw와 실패 사유는 보존). 이 규칙은 집계 때 round raw에서 다시 계산한다. 주 결과 23 run의 측정 round 690개(warm-up 69개 별도)는 모두 Audio가 guard를 잡고 성공했으므로 실패 경합 round는 0이고, 이 규칙 적용 전후 수치는 같다.
- Text의 lock 대기는 대부분 Audio의 남은 guard 시간이다. N=1 lock 대기 합산 p50은 t2 1.130–1.164 s, t1 1.857–1.879 s, t4·미설정 2.122–2.498 s였다. Audio를 빠르게 하는 thread 설정이 Text 대기도 줄였다.
- N=4 Text 마지막 완료 run별 p50: t2 1.616–1.898 s, t1 2.478–2.706 s, t4·미설정 2.784–3.930 s. 합산 max는 4.353 s(B-unset)였다.
- B-2 N=4에서 max 3.221 s round가 있었다(같은 조건 다른 run max 2.0 s 이하). 원인은 분석하지 않았다.

### 6.7 호스트 메모리 압박 중 측정된 원래 run과 재측정 비교 (비교용)

<!-- BEGIN generated:low-memory-comparison -->
| run | 측정 | start→READY (s) | load (s) | memory.peak (MiB) | Text p50 (s) | Audio p50 (s) | 동시성 N=4 마지막 완료 p50 (s) | 혼합 N=4 마지막 완료 p50 (s) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B-1-r3 | 메모리 압박 원래 | 37.83 | 34.13 | 1024.0 | 0.159 | 2.729 | 0.744 | 2.705 |
| B-1-r3 | 재측정 | 30.97 | 26.56 | 1024.0 | 0.169 | 2.482 | 0.680 | 2.706 |
| B-2-r2 | 메모리 압박 원래 | 42.59 | 39.03 | 1024.0 | 0.108 | 2.090 | 0.560 | 1.868 |
| B-2-r2 | 재측정 | 33.64 | 28.87 | 1024.0 | 0.102 | 1.667 | 0.469 | 1.616 |
| B-2-r3 | 메모리 압박 원래 | 36.96 | 33.76 | 1024.0 | 0.103 | 2.115 | 0.585 | 1.918 |
| B-2-r3 | 재측정 | 30.21 | 25.70 | 1024.0 | 0.104 | 1.663 | 0.481 | 1.873 |
| B-4-r2 | 메모리 압박 원래 | 35.25 | 31.91 | 1024.0 | 0.213 | 2.792 | 1.052 | 3.663 |
| B-4-r2 | 재측정 | 26.85 | 22.86 | 1024.0 | 0.208 | 2.452 | 0.869 | 2.784 |
| B-4-r3 | 메모리 압박 원래 | 37.49 | 33.70 | 1024.0 | 0.234 | 3.099 | 1.198 | 3.989 |
| B-4-r3 | 재측정 | 27.77 | 23.55 | 1024.0 | 0.295 | 2.948 | 1.205 | 3.784 |
| B-unset-r3 | 메모리 압박 원래 | 37.48 | 34.30 | 1024.0 | 0.270 | 2.792 | 1.051 | 3.621 |
| B-unset-r3 | 재측정 | 31.91 | 27.27 | 1024.3 | 0.292 | 2.850 | 1.151 | 3.865 |
| C-1-r2 | 메모리 압박 원래 | 29.73 | 26.33 | 1653.7 | 0.152 | 2.418 | 0.688 | 2.689 |
| C-1-r2 | 재측정 | 25.22 | 20.68 | 2048.0 | 0.147 | 2.325 | 0.627 | 2.504 |
| C-1-r3 | 메모리 압박 원래 | 29.99 | 26.59 | 1703.2 | 0.157 | 2.650 | 0.700 | 2.654 |
| C-1-r3 | 재측정 | 26.80 | 21.62 | 2048.0 | 0.149 | 2.360 | 0.640 | 2.478 |
| C-2-r2 | 메모리 압박 원래 | 27.37 | 23.98 | 1766.6 | 0.105 | 1.844 | 0.532 | 2.216 |
| C-2-r2 | 재측정 | 21.58 | 17.60 | 1785.8 | 0.115 | 1.783 | 0.493 | 1.741 |
| C-2-r3 | 메모리 압박 원래 | 30.00 | 26.86 | 1778.7 | 0.105 | 2.048 | 0.597 | 2.104 |
| C-2-r3 | 재측정 | 21.46 | 17.07 | 1922.8 | 0.099 | 1.741 | 0.473 | 1.646 |
| C-4-r2 | 메모리 압박 원래 | 33.55 | 29.57 | 1767.5 | 0.218 | 2.704 | 1.049 | 3.606 |
| C-4-r2 | 재측정 | 19.73 | 17.08 | 1767.9 | 0.226 | 2.836 | 1.048 | 3.431 |
| C-4-r3 | 메모리 압박 원래 | 30.50 | 27.18 | 1795.6 | 0.208 | 2.754 | 1.086 | 3.602 |
| C-4-r3 | 재측정 | NOT_RUN | | | | | | |
| C-unset-r2 | 메모리 압박 원래 | 29.17 | 25.67 | 1849.9 | 0.205 | 2.581 | 1.140 | 3.356 |
| C-unset-r2 | 재측정 | 25.64 | 20.61 | 2048.0 | 0.297 | 3.082 | 1.151 | 3.930 |
| C-unset-r3 | 메모리 압박 원래 | 31.54 | 28.05 | 1789.5 | 0.208 | 2.872 | 1.001 | 3.535 |
| C-unset-r3 | 재측정 | 23.32 | 18.11 | 2048.0 | 0.207 | 2.996 | 1.199 | 3.637 |
<!-- END generated:low-memory-comparison -->

- 원래 run은 재측정보다 load가 길었다(B 약 7–10 s, C 약 5–12 s). start→READY도 같은 방향이었다.
- warm Text p50과 동시성 N=4는 run 사이 차이 수준이었다. Audio p50과 혼합 N=4는 B-2·B-4·C-2 일부에서 원래 run이 0.3–0.9 s 길었고, C-unset-r2처럼 재측정이 더 긴 경우도 있었다.
- C의 `memory.peak`는 재측정 run이 더 컸다(page cache 차이, §6.3).
- 이 비교로 호스트 메모리 상태가 load 시간에 영향을 줄 수 있음을 보였다. 원래 run은 주 결과에 넣지 않았다.

## 7. torch thread 적용 검증

<!-- BEGIN generated:threads -->
| 조건 | 환경변수 | main 시작 전 / 종료 후 | loader 로드 전 → 후 | 측정 thread | Text 단일 | Audio 단일 | 동시 검색 | 혼합 Audio | 혼합 Text | 판정 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| B-unset | 없음 | 4 / 4 | 4 → 4 | 4 | 4 | 4 | 4 | 4 | 4 | 검사 대상 아님(미설정) |
| B-1 | 1 | 4 / 4 | 4 → 1 | 1 | 1 | 1 | 1 | 1 | 1 | run 전부 일치 |
| B-2 | 2 | 4 / 4 | 4 → 2 | 2 | 2 | 2 | 2 | 2 | 2 | run 전부 일치 |
| B-4 | 4 | 4 / 4 | 4 → 4 | 4 | 4 | 4 | 4 | 4 | 4 | run 전부 일치 |
| C-unset | 없음 | 4 / 4 | 4 → 4 | 4 | 4 | 4 | 4 | 4 | 4 | 검사 대상 아님(미설정) |
| C-1 | 1 | 4 / 4 | 4 → 1 | 1 | 1 | 1 | 1 | 1 | 1 | run 전부 일치 |
| C-2 | 2 | 4 / 4 | 4 → 2 | 2 | 2 | 2 | 2 | 2 | 2 | run 전부 일치 |
| C-4 | 4 | 4 / 4 | 4 → 4 | 4 | 4 | 4 | 4 | 4 | 4 | run 전부 일치 |
<!-- END generated:threads -->

- `torch.get_num_threads()`는 그 thread에서 본 intra-op 설정값이다. OS thread 수나 CPU 사용량이 아니다.
- 명시 설정(1·2·4)은 loader thread의 로드 후 값, 측정 thread, 모든 추론 thread(Text 단일, Audio 단일, 동시 검색, 혼합 Audio·Text)에 그대로 적용됐다. `THREAD_MISMATCH` run은 없었다.
  - production은 `torch.set_num_threads`를 daemon loader thread에서 호출한다. 그 뒤에 처음 torch를 쓴 thread는 설정값을 썼다.
- main thread는 모든 run에서 시작 전·종료 후 모두 4였다. harness가 uvicorn 시작 전에 main thread에서 값을 읽어 torch thread 설정을 먼저 초기화했기 때문으로 보인다. main thread는 추론하지 않으므로 이번 측정에는 영향이 없다. 다만 load 전에 torch를 이미 쓴 thread가 추론을 맡으면 설정이 적용되지 않을 수 있다는 관측이며, production 구조에서 그런 경로가 있는지는 확인하지 않았다.
- 미설정의 측정값은 4였다(`--cpus=2`, VM 8 CPU). 미설정과 t4의 지연은 비슷했지만 같다고 가정하지 않고 따로 집계했다.

### 7.1 C-4-r3 미실행의 영향

| 비교 | Text p50 (s) | Audio p50 (s) | 동시성 N=4 마지막 완료 p50 (s) | 혼합 N=4 마지막 완료 p50 (s) |
| --- | --- | --- | --- | --- |
| C-4 주 결과 2 run 범위 | 0.226–0.257 | 2.688–2.836 | 0.980–1.048 | 3.309–3.431 |
| C-4-r3 원래(호스트 메모리 압박, 비교용) | 0.208 | 2.754 | 1.086 | 3.602 |
| C-unset 3 run 범위(측정 thread 4) | 0.207–0.297 | 2.552–3.082 | 1.082–1.199 | 3.459–3.930 |
| C-2 3 run 범위 | 0.099–0.115 | 1.741–1.832 | 0.473–0.522 | 1.646–1.898 |

C-4-r3 원래 값은 C-4 2 run이나 C-unset 범위와 가깝다. C-2와의 차이(약 2배)보다 훨씬 작다. 따라서 C-4-r3가 없어도 "t2가 가장 빠르고 t4·미설정은 비슷하다"는 결론은 바뀌지 않는다고 판단한다. C-4의 범위와 합산 값은 n=2라서 다른 조건(n=3)보다 불확실하다.

## 8. W1과 비교, AWS 고려사항

### 8.1 W1(`demo-memory-swap-validation`)과 비교

같은 image·model·`--cpus=2`·후보 32 REAL·Audio fixture다. 측정 경로는 다르다.

| 항목 | W1 (2GiB swap 0 = 조건 C, 1GiB+2GiB swap = 조건 B) | W2 이번 실험(미설정 = 측정 thread 4) | 경로 차이 |
| --- | --- | --- | --- |
| cold load | C p50 30.40 s(n=3), B p50 36.06 s | C-unset `_load` 18.11–20.61 s, B-unset 27.27–31.98 s | W1은 `TextEmbeddingGenerator()` 생성 시간, W2는 `_load`(같은 로드 함수 + Text·Audio 생성기). 같은 날 같은 host가 아니며 page cache 상태가 다를 수 있다. 원인은 분석하지 않았다. |
| process 시작→모델 준비 | C 33.27 s p50, B 38.65 s p50 | C-unset 21.71–25.64 s, B-unset 31.73–35.64 s | W2는 uvicorn·FastAPI process |
| memory.peak (C) | 1,611–1,612 MiB(1 run 1,724 MiB) | C-unset 1,927.5–2,048.0 MiB | W2에는 uvicorn·FastAPI·probe 요청 처리가 더해지고 page cache가 더 잡혔다(§6.3) |
| swap peak (B) | 600.2–674.9 MiB | B-unset 1,007.6–1,132.8 MiB | 같은 이유로 추정. 원인은 분석하지 않았다. |
| Text p50 (C) | 0.394 s | C-unset 0.207–0.297 s | W1 Text는 harness lock 없이 직접 호출. 차이 원인은 분석하지 않았다. |
| Audio p50 (C) | 4.278 s | C-unset 2.552–3.082 s | 같은 fixture. 원인은 분석하지 않았다. |
| 동시성 N=4 마지막 완료 (C) | 재측정 p50 1.094 s / max 1.283 s | C-unset run별 p50 1.082–1.199 s / max 1.340–1.400 s | W1 harness lock은 `generate()` 전체, W2 production guard는 토큰화+`encode_text`만 |

W1의 "모델 1개 공유 시 동시 요청이 메모리를 크게 늘리지 않는다"는 관찰과 같게, 이번에도 모델 생성 횟수는 모든 run에서 `PinnedMSCLAP` 1회였다.

### 8.2 AWS 배포 시 고려사항 (측정하지 않음)

- **vCPU와 thread**: 이번 결과는 `--cpus=2` quota에서 측정한 것이다. 미설정은 VM의 CPU 수로 정해져 4가 됐다. AWS instance의 vCPU 수가 다르면 미설정 값과 최적값이 달라질 수 있으므로, 그 instance에서 `AI_TORCH_NUM_THREADS` 후보를 다시 확인해야 한다.
- **t3 CPU credit**: burst credit이 떨어지면 CPU 시간이 줄어 load와 추론이 모두 느려질 수 있다. 이번 측정에는 이 제한이 없다.
- **swap 장치**: B 조건은 로컬 VM disk swap에서 측정했다. EBS 기반 swap은 느릴 수 있고, B에서 본 이상값(N=2 max 7.3 s)이 더 커질 수 있다.
- **메모리 한도와 page cache**: cgroup 한도에는 page cache도 잡힌다. 같은 2GiB에서도 cache 상태에 따라 `memory.peak`가 1.66–2.05 GiB로 달랐다. OS·Docker·다른 process 몫은 이 측정에 없다.
- **cold start**: AWS 첫 시작은 page cache가 차가울 수 있어 load가 더 길 수 있다. 그동안 외부 `/health/ready`는 200일 수 있다(§6.2, 021 Proposed).
- **Health와 threadpool**: 이번 측정에서 요청은 AnyIO threadpool을 거치지 않았다. 실제 업무 API(W3·W4)에서 guard 대기 요청이 threadpool을 차지하는 영향은 측정하지 않았다.

## 9. 권장 후보 (threshold·SLA 아님)

- **`AI_TORCH_NUM_THREADS`**: `--cpus=2` 환경에서는 **2**가 후보다. B·C 모두 Text p50 약 0.10 s, Audio p50 약 1.6–1.8 s, 동시성 N=4 마지막 완료 p50 약 0.47–0.54 s, 혼합 N=4 약 1.6–1.9 s로 다른 조건보다 짧았다. 1은 그다음이었고, 4·미설정(측정 4)이 가장 길었다. 근거는 이 VM의 2 CPU quota이며 다른 vCPU 수에는 그대로 적용하지 않는다.
- **RAM·swap 구성 후보**:
  1. 2GiB RAM(swap 0, 조건 C): 모든 측정이 OOM 없이 끝났고 load가 B보다 짧았다. 다만 11 run 중 4 run에서 page cache를 포함한 사용량이 한도 2GiB에 닿아 reclaim이 일어났고, 여유를 관측하지 못했다. 이 실험의 한도 안 여유는 page cache 상태에 따라 0–약 390 MiB였다.
  2. 1GiB RAM + 2GiB swap(조건 B): 모든 측정이 OOM 없이 끝났지만 load가 같은 thread 조건의 C보다 약 3–14 s 길었고, idle에도 swap 0.36–0.63 GiB를 계속 썼으며 N=2 max 7.3 s 같은 이상값이 있었다. swap 장치 속도에 크게 의존한다.
  3. 2GiB보다 큰 RAM(또는 2GiB + 작은 swap 여유): 이번 matrix에서는 측정하지 않았다. W1에서 4GiB(조건 D)의 최대 메모리는 2GiB(C)와 같았다.
  - 위 셋 중 무엇을 고를지는 서버 협의 017·019와 배포 instance 결정에 따른다. 이 문서는 고르지 않는다.

## 10. 미실행 항목

- 업무 HTTP API 경로(W3~W5). 요청은 process 안에서 직접 호출했다.
- AWS(t3 CPU credit, EBS swap)
- 실제 음원(Audio는 합성 fixture), soak, 동시성 N>4
- 1GiB swap 0(W1 A) 조건과 4GiB 조건. 이번 matrix에 없다.
- `AI_INFERENCE_LOCK_TIMEOUT_SECONDS` 설정 조건(대기 상한), 로드 실패 종료 경로
- Readiness 변경(021 Proposed)

## 11. 한계

- **process 안 직접 호출 ≠ HTTP.** 업무 API·직렬화·네트워크·AnyIO threadpool은 포함되지 않는다.
- **로컬 ≠ AWS.** Docker Desktop VM, 로컬 disk swap, CPU credit 없음, page cache가 따뜻했을 가능성(process cold, page cache warm 추정).
- **호스트 메모리 상태가 결과에 영향을 줄 수 있다.** 처음 10 run은 Windows 가용 메모리를 기록하지 않았고, 재측정 13 run은 시작 전 약 3.1–4.0GB였다. WSL VM은 run 뒤 메모리를 Windows에 바로 돌려주지 않아 run이 이어질수록 호스트 가용 메모리가 줄었다.
- **통계**: 조건별 run 수는 3(C-4만 2)이다. run별 p95는 모두 표본 80 이하라 탐색값이다. 합산 값은 run 차이를 숨기는 참고값이다. 실패·timeout·OOM은 모두 0이었다.
- **합성 Audio.** `M1-58.0s-mp3_cbr128.mp3`는 합성 신호이며 실제 음악 검증이 아니다.
- **메모리 해석**: `memory.current`·`memory.peak`는 page cache를 포함한다. `anon`은 phase 경계 값이며 load 중 순간 최대가 아니다. 100ms sampling 사이 순간값은 놓칠 수 있다(`memory.peak`는 kernel 값).
- **startup 시각 정밀도**: live·ready는 polling 간격(50ms·100ms)만큼 늦게 잡힐 수 있다. process 시작 시각은 10ms 해상도다.
- **진입점 차이**: production CMD는 `uvicorn app.main:app` CLI이고 이번에는 같은 `uvicorn.Server`를 프로그램으로 실행했다(access log off).
- **계측 overhead**: guard 진입당 약 2.4µs(사전 검증). 요청 시간(0.1 s 이상)에 비해 작다.
- **원인 미분석**: W1과의 수치 차이, B의 N=2 이상값, 재측정 run의 page cache 증가는 원인을 분석하지 않았다.

## 12. 파일과 재현

| 파일 | 내용 |
| --- | --- |
| `results.json` | 주 결과 23 run 요약(`runs`), 조건별 집계(`conditions`: run별 값 `per_run`, 합산 참고값 `pooled_reference`, 제외·OOM·timeout·INVALID 수), 비교용 원래 14 run(`comparison`), NOT_RUN·제외 경위·host snapshot·대기 이력·환경(`external`) |
| `summary.csv` | run·지표별 n / failed / p50 / p95 / max / mean / p95_exploratory(W1 형식, 조건 이름은 `B-2`처럼 메모리-thread) |
| `scripts/experiments/measure_runtime_perf.py` | harness(`probe`, `serve`, `overhead`, `app-tree`, `aggregate`, `render`, `verify`) |
| `tests/experiments/test_measure_runtime_perf.py` | 모델 없는 unit test |

이 README의 `<!-- BEGIN generated:… -->` 표는 `render`로 `results.json`에서 만들었다. `verify`가 README 표와 `summary.csv`가 `results.json`과 같은지 확인한다.

raw는 Git에 넣지 않았다. 현재 로컬 원본 경로는 `.experiment-runs/runtime-perf/`이다. 실행 당시에는 Worktree의 `.codex-runs/runtime-perf/`를 사용했으며 원본 및 결과의 SHA-256과 당시 경로 기록을 보존한다.

- `runs/<B|C>/<thread>-r<k>/`: 주 결과 23 run(`result.json`, `samples.csv`, `sampler-final.json`, `probe.csv`, `probe.json`, `stdout.log`, `exit_code`)
- `host/`: run별 사전·사후 snapshot(재측정은 `-remeasure` 접미사), 재측정 대기 이력 `wait-*-remeasure.txt`
- `low-host-memory-original/`: 비교용 원래 14 run과 그 snapshot, 경위 `README.txt`
- `excluded/B/unset-r1-harness-race/`: harness 결함 run
- `dryrun/`: fake 모델 사전 실행(evidence 아님)
- `prepare-db.json`, `extra.json`

재현(bash, 값은 예시):

```bash
# 격리 DB
docker network create perf-net
docker run -d --name perf-pg --network perf-net --network-alias w1-demo-mem-pg \
  -e POSTGRES_USER=perf -e POSTGRES_PASSWORD=<local-only> -e POSTGRES_DB=perf_db pgvector/pgvector:0.8.6-pg18
for i in $(seq 1 30); do docker exec perf-pg pg_isready -U perf -d perf_db >/dev/null 2>&1 && break; sleep 1; done
docker exec perf-pg psql -U perf -d perf_db -c "CREATE EXTENSION vector"
docker run --rm --network perf-net -e DB_HOST=w1-demo-mem-pg -e DB_NAME=perf_db -e DB_USER=perf -e DB_PASSWORD=<local-only> \
  -e PYTHONDONTWRITEBYTECODE=1 -v "$WT:/workspace:ro" -v "$EV:/nsuai54:ro" -v "$OUT:/out" -w /workspace --entrypoint bash nsu-capstone-ai:dev -c \
  "python -m scripts.database.migrate_embeddings && python -m scripts.experiments.measure_demo_memory prepare-db \
   --pool /nsuai54/canonical-keyphrase-pool-v2.json \
   --calibration-npz docs/experiments/audio-similarity-calibration/artifacts/calibration-v1-audio-embeddings.npz \
   --new-npz /nsuai54/new-audio-embeddings.npz --synthetic-count 0 --output /out/prepare-db.json"

# run 1회. COND=B|C, THREADS=unset|1|2|4, RUN=r1|r2|r3 (값은 예시)
COND=B; THREADS=2; RUN=r1
case $COND in B) MEMORY_ARGS="--memory=1g --memory-swap=3g" ;; C) MEMORY_ARGS="--memory=2g --memory-swap=2g" ;; esac
THREAD_ENV=""; [ "$THREADS" != unset ] && THREAD_ENV="-e AI_TORCH_NUM_THREADS=$THREADS"
NAME="perf-ai-$(echo "$COND-$THREADS-$RUN" | tr 'A-Z' 'a-z')"
# 이미 있는 run 결과는 덮어쓰지 않는다.
[ -e "$OUT/runs/$COND/$THREADS-$RUN" ] && { echo "exists: $COND $THREADS-$RUN"; exit 1; }
# 아래 bash -c 스크립트는 작은따옴표라 host에서 확장되지 않는다. COND·THREADS·RUN은 -e로 container에 넘긴다.
docker run --rm --name "$NAME" --network perf-net --cpus=2 $MEMORY_ARGS $THREAD_ENV \
  -e DB_HOST=w1-demo-mem-pg -e DB_NAME=perf_db -e DB_USER=perf -e DB_PASSWORD=<local-only> \
  -e PYTHONDONTWRITEBYTECODE=1 -e APP_TREE="$(git rev-parse HEAD:app)" -e REPO_COMMIT="$(git rev-parse HEAD)" \
  -e IMAGE_ID="$(docker image inspect nsu-capstone-ai:dev -f '{{.Id}}')" -e CONTAINER_NAME="$NAME" \
  -e COND="$COND" -e THREADS="$THREADS" -e RUN="$RUN" \
  -v "$WT:/workspace:ro" -v "$MODEL_CACHE:/model-cache:ro" -v "$AUDIO_FIXTURES:/audio:ro" -v "$OUT:/out" \
  -w /workspace --entrypoint bash nsu-capstone-ai:dev -c '
  D=/out/runs/$COND/$THREADS-$RUN; mkdir -p $D
  python -m scripts.experiments.measure_demo_memory sample --output $D/samples.csv --stop-file $D/stop --final-output $D/sampler-final.json &
  python -m scripts.experiments.measure_runtime_perf probe --output $D/probe.csv --summary-output $D/probe.json --stop-file $D/stop &
  sleep 1
  timeout -s KILL 3600 python -m scripts.experiments.measure_runtime_perf serve --condition $COND --threads $THREADS \
    --label $THREADS-$RUN --output $D > $D/stdout.log 2>&1
  echo $? > $D/exit_code; touch $D/stop; wait'

# 집계·README 표·검증
python -m scripts.experiments.measure_runtime_perf aggregate --runs $OUT/runs --output docs/experiments/model-runtime-perf-validation \
  --extra $OUT/extra.json --comparison-runs $OUT/low-host-memory-original/runs
python -m scripts.experiments.measure_runtime_perf render --results docs/experiments/model-runtime-perf-validation/results.json \
  --readme docs/experiments/model-runtime-perf-validation/README.md
python -m scripts.experiments.measure_runtime_perf verify --results docs/experiments/model-runtime-perf-validation/results.json \
  --readme docs/experiments/model-runtime-perf-validation/README.md --summary-csv docs/experiments/model-runtime-perf-validation/summary.csv
```

실제 실행은 저장소 밖 shell script로 했고, docker 인자·환경 변수·mount·container 안 명령은 위와 같다. 차이는 두 가지다. 그 script는 COND·THREADS·RUN을 `-e`로 넘기지 않고 큰따옴표 `bash -c` 안에서 host가 미리 치환했다. 또 시작 전에 app/ tree가 `b95b1b34…`가 아니거나 app/에 변경이 있으면 실행하지 않았다. 같은 script가 host 쪽 run 순서와 사전·사후 snapshot(VM `/proc/swaps`·meminfo, `docker ps`, 재측정 때 Windows 메모리), 재측정 전 Windows FreePhysicalMemory 3,072MB 확인(§6.1)도 맡았다. run 순서는 round-robin(r1 → r2 → r3, 각 round B-unset, B-1, B-2, B-4, C-unset, C-1, C-2, C-4)이며, 재측정 14 run도 같은 순서였다.
