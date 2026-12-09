# 시연 서버 메모리·Swap 조건별 내부 검색 경로 측정 (12-10 시연 sizing evidence)

> 이 결과는 **AI 내부 경로**(Python 함수 호출) 측정이다. **HTTP 성능이 아니고 AWS 성능도 아니다.**
> 로컬 Docker Desktop(WSL2) VM에서 측정했다. 운영 SLA나 instance 크기를 **보장하지 않는다**.
> Backend가 제안한 5초/10초는 참고값이며 이 실험에서 SLA로 쓰지 않는다.

## 1. 목적과 범위

Backend 요청(2026-12-03 Slack)에 따라 다음을 측정했다.

- 1GiB RAM + 2GiB swap에서 model load가 성공하는지
- 단일 검색 latency
- 동시 요청 때 최대 메모리. 서버 전체 즉시 추천은 동시 요청 4건으로 묶일 예정이다.

측정 경로는 다음 순서다.
MSCLAP model load → Text Embedding → 실제 pgvector DB(`check_candidate_compatibility` + `rank_candidates`) → `CandidateSearch(generator=<공유 generator>).search()` → 하나의 model을 공유하는 1/2/4 동시 요청.

다음은 측정하지 않았다(§8).

- HTTP·uvicorn 계층
- AWS(t3 CPU credit, EBS swap)
- 16.5분 reload 재현(사용자 결정으로 보류)
- 여러 model을 동시에 띄우는 구성

## 2. 조건

모든 AI container는 `--cpus=2`로 실행했다. 각 조건의 실제 cgroup 값은 container 안에서 기록했다(`results.json` `cgroup_limits`, `condition_validity`).

| 조건 | docker 인자 | memory.max | memory.swap.max | 판정 |
| --- | --- | --- | --- | --- |
| A | `--memory=1g --memory-swap=1g` | 1,073,741,824 | 0 | VALID |
| B | `--memory=1g --memory-swap=3g` | 1,073,741,824 | 2,147,483,648 | VALID (VM swap 2GiB 전체, 측정 시작 시 사용 0) |
| C | `--memory=2g --memory-swap=2g` | 2,147,483,648 | 0 | VALID |
| D | `--memory=4g --memory-swap=4g` | 4,294,967,296 | 0 | VALID |

모든 조건에서 `cpu.max = 200000 100000`(2 CPU)이었다. `memory.swap.peak` 파일은 존재했다.
VM의 `/proc/swaps`에는 2GiB swap partition 하나(`/dev/sdc`)가 있었다. 각 조건 전후의 사용량은 모두 0이었다(raw `host/vm-*.txt`).
B는 container에 VM swap 전체를 허용한다. 다른 container가 swap을 쓰면 B의 실제 여유는 줄어든다. 측정 중 다른 container(Postgres 2개)의 swap 사용은 0이었다.

## 3. 환경

| 항목 | 값 |
| --- | --- |
| Repository | base `bf2690694e913b1cb1d93d94f9fe15b9a941465c`. 1차 13개 run의 harness SHA-256은 `6a30f582ddd3a6e566fcfa9b3450df0db14b97f99bc17144920ca94a41e38f30`이며 commit a296041의 파일과 같다. 동시성 재측정 3개 run은 commit `b882ee6f42ba0adf98d44ee7a94e6d36a328c38f`의 harness(SHA-256 `ed0ef4d6fb95b300c08ed1231ca3c330dee8b26d0b961f2012d29d0813297360`)로 실행했다. |
| AI image | `nsu-capstone-ai:dev` `sha256:b39ae3956a28e7e8c84a013be0c35298e4dd950ae3608e9493b2dac866b15bda` (Python 3.11.18). worktree source를 read-only bind mount했다. |
| Packages | msclap 1.3.3, torch 2.1.2+cpu, torchaudio 2.1.2+cpu, transformers 4.35.2, tokenizers 0.15.2, numpy 1.26.4, psycopg 3.3.8 (container 안에서 확인, 불일치 0) |
| Model cache | NSUAI-54 recovery `supplement-v2/model-cache`를 read-only mount했다. `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`로 다운로드하지 않았다. |
| Checkpoint | `CLAP_weights_2023.pth` `2cef4016…a1e6` (revision `c47d4411…1775`) |
| GPT-2 | `model.safetensors` `248dfc39…a707`, `config.json` `0daed774…b4`, `tokenizer.json` `8414cab9…a6`, `vocab.json` `19613966…83`, `merges.txt` `1ce16647…c5`, `tokenizer_config.json` `5e04eb60…1f` (revision `607a30d7…cfcd7e`). app의 SHA 검증을 통과했고 harness에서 다시 계산했다. |
| Generation | `msclap2023-text-query-v2-gpt2-607a30d783df` / `ClapModel.encode_text/msclap-default-v1`. Audio `msclap2023-audio-first56s-8x7s-nonoverlap-chunk-l2-mean-final-l2-v2`. 변경하지 않았다. |
| DB | 격리 container `pgvector/pgvector:0.8.6-pg18` `sha256:2ba9ca5f…7a` (PostgreSQL 18.6, pgvector 0.8.6). 기존 migration 0001–0005를 `scripts/database/migrate_embeddings.py`로 적용했다. 공유 RDS·dev·demo DB는 사용하지 않았다. |
| Host/VM | Windows 11, Docker Desktop 29.8.1 (WSL2), `.wslconfig` 없음, VM MemTotal 7.61GiB, 8 CPU, cgroup v2, swap 2GiB. host 설정은 바꾸지 않았다. |
| torch threads | `torch.get_num_threads() = 4`. app은 thread 수를 설정하지 않으며 harness도 바꾸지 않았다. 2 CPU quota에서 4 thread가 동작한다. |

## 4. 입력

- **Text query**: `calm instrumental jazz music for a wedding` (NSUAI-54 J01-0 canonical 형식). 30회 생성 벡터가 첫 생성과 bitwise 동일했다(max abs diff 0.0).
- **후보 32개 (REAL)**: NSUAI-54 `canonical-keyphrase-pool-v2.json`(`b7bd3522…7efd67a`)의 32개 sample이다. `run.py`와 같은 규칙으로 저장 벡터를 복원했다. 원본은 `calibration-v1-audio-embeddings.npz`(`f342f0f3…3d87943`)와 `new-audio-embeddings.npz`(`f670bbf2…dc5ee`)다.
  - `music_id`는 `candidate-001`…`032`, `audio_revision=1`, `source_sha256`은 pool 값을 사용했다.
  - 저장 generation profile은 production `AudioEmbeddingGenerator._profile` 구조와 같게 구성했다(SHA `d4f339d8…a4216`). pool profile과 preprocessing·checkpoint가 같은지 확인했다.
  - DB raw cosine과 float64 기준 cosine의 차이는 최대 5.2e-8이었다.
- **SYNTHETIC 확장**: 100·1,000개 규모는 실제 32개에 seed `20261203`의 L2 정규화 Gaussian 벡터(`synthetic-NNNNN`)를 더했다. **합성 벡터이며 실제 음악이 아니다.**
- **Audio**: `M1-58.0s-mp3_cbr128.mp3` (SHA `d7162ffe…242e`, manifest와 일치). **합성 신호 fixture이며 실제 음악 검증이 아니다.**

## 5. 방법

- **Process 구성**: 한 container 안에 측정 process 하나와 sampler process 하나를 둔다. sampler는 OOM 때 측정 process와 함께 죽지 않도록 별도 process로 분리했다.
  - sampler는 100ms마다 `memory.current`, `memory.swap.current`, process RSS 합, `pgmajfault`, `cpu.stat usage_usec`를 기록한다.
  - 종료 시 `memory.peak`, `memory.swap.peak`, `memory.events`를 기록한다.
- **cold load**: 조건마다 container를 3회 새로 만들었다(core 1회 + load-only 2회).
  - `model_load`는 `TextEmbeddingGenerator()` 생성 시간이다.
  - `ready`는 Python process 시작부터 model 준비 완료까지의 시간이다.
  - host/VM page cache가 따뜻할 가능성이 높다. 따라서 **process cold, page cache warm(추정)** 조건이다.
  - Stage 3 run의 load는 보조 관측으로만 따로 표시했다.
- **model 생성 횟수**: harness에서 `msclap.CLAP.__init__`을 감싸 셌다. app/은 수정하지 않았다. 모든 run에서 `{'PinnedMSCLAP': 1}`이었다. Audio도 같은 instance를 재사용했다.
- **반복 수**:
  - Text: warm-up 3회 후 30회.
  - DB와 full search: 각각 warm-up 3회 후 30회.
  - 동시성: N=1/2/4마다 warm-up 1 round 후 20 round.
  - Audio: warm-up 1회 후 10회.
- **DB 구간**: `CandidateSearch.search()`의 DB 블록을 그대로 재현했다. 순서는 접속 → `REPEATABLE READ, READ ONLY` → 진단 → `_select_all` → ranking → `_validate_ranking` → close이다.
- **동시성**: `TextEmbeddingGenerator` 하나를 N개 thread가 공유한다.
  - 생성 호출은 harness 수준 `threading.Lock` 하나로 직렬화했다. 제안 단계의 ModelRuntime 직렬화를 흉내 낸 것이다. **이 구조는 harness에만 있고 production 코드가 아니다.** 현재 production Text 경로에는 lock이 없다.
  - 각 요청은 `CandidateSearch.search()` 전체이며 요청마다 자기 DB 접속을 연다.
  - barrier로 동시에 출발시킨다. lock 대기(`lock_wait`), lock 안 Text 생성(`text_in_lock`), 이후 DB·검증(`after_text`), 요청 총시간, 마지막 요청 완료까지의 시간(`round_total`)을 기록했다.
  - **`round_total` 기준은 두 가지다(§6.6).**
    - 1차 측정(commit a296041 harness)은 각 요청이 스스로 찍은 시작 시각을 기준으로 한 요청 총시간의 최대값이었다. 늦게 깨어난 thread의 대기가 빠지므로 과소 추정될 수 있다(PR #104 지적).
    - 재측정(commit b882ee6 harness)은 main thread가 `barrier.wait()`를 호출하기 직전에 찍은 공통 시작 시각(`common_start`)부터 가장 늦은 완료 시각까지다.
  - 공통 시작 시각은 worker thread들이 barrier에 도착하기 전에 찍힐 수 있다. 따라서 새 `round_total`에는 그 도착 시간이 포함될 수 있고, 실제보다 **약간 크게(보수적으로)** 나올 수 있다.
  - 요청별 `schedule_delay`(자기 시작 − 공통 시작)와 절대 `start`/`end`는 raw에 남겨 다시 계산할 수 있게 했다.
- **통계**: percentile은 NSUAI-32와 같은 `(n-1)q` 선형 보간이다. 표본 80개 이하의 p95는 **탐색값**이다. 이 실험에서는 동시성 N=4의 요청 표본(80개)을 포함해 모든 p95가 탐색값이다. 실패 요청은 `failed`로 따로 센다. 실제 실패는 0건이었다.
- **중단 cap**: model load 20분, 요청 60초. 실험을 끊기 위한 값이며 운영 timeout이 아니다. 실제로 걸린 적은 없다.
- **Postgres 메모리**: AI container와 분리해 run 전후 snapshot을 기록했다.

> **후속 메모(측정 이후 변경)**: 이후 W2(#105)가 production에 ModelRuntime 공유 추론 guard를 도입했다. 위의 "현재 production Text 경로에는 lock이 없다"는 측정 당시 기준이다. 현재 구조는 [ADR-0011](../../adr/ADR-0011-model-runtime-single-instance.md)과 [MODEL_RUNTIME.md](../../guides/MODEL_RUNTIME.md), 성능은 [model-runtime-perf-validation](../model-runtime-perf-validation/README.md)을 참조한다.

## 6. 결과

### 6.1 Model load와 메모리

| 조건 | load 성공 | cold `model_load` (n=3) p50 / max | process 시작→ready p50 / max | memory.peak | swap peak (`memory.swap.peak`) | OOM |
| --- | --- | --- | --- | --- | --- | --- |
| A 1G / swap 0 | **실패** (1/1) | — (load 시작 약 23 s 뒤 kill) | — | 1,024.0 MiB (= 한도) | 0 | `oom 2, oom_kill 1`, exit 137 |
| B 1G / swap 2G | **성공** (3/3) | 36.06 s / 38.73 s | 38.65 s / 41.47 s | 1,024.0 MiB (= 한도) | 600.2–674.9 MiB | 0 |
| C 2G / swap 0 | 성공 (3/3) | 30.40 s / 31.04 s | 33.27 s / 33.96 s | 1,611.6–1,612.0 MiB | 0 | 0 |
| D 4G / swap 0 | 성공 (3/3) | 30.66 s / 32.23 s | 33.18 s / 35.14 s | 1,611.2–1,611.5 MiB | 0 | 0 |

- cold load 표본은 B: 38.73 / 36.06 / 33.78 s, C: 31.04 / 30.37 / 30.40 s, D: 32.23 / 30.66 / 26.52 s이다.
- Stage 3 보조 load는 B 33.53 s, C 25.44 s, D 25.45 s였다.
- 동시성 재측정 보조 load는 B 30.08 s, C 23.68 s, D 22.39 s였다. 이 run의 memory.peak는 B 1,024.0 MiB(swap peak 618.1 MiB), C 1,724.1 MiB, D 1,612.0 MiB였다(§6.6.3).
- 표의 memory.peak 범위는 n=3 cold load run만 사용한 것이다. 보조 run은 포함하지 않았다.
- A는 이전 evidence(`audio-format-decoding-validation` §10, 1GiB OOM)를 1회 재확인했다.
  - process가 OOM으로 죽어 중간 저장 status가 `running`으로 남았다.
  - 수정한 aggregate는 `oom_kill 1`과 exit 137을 근거로 `status: OOM_KILLED`로 판정하고, 원래 값은 `checkpoint_status: running`에 보존한다. raw는 수정하지 않았다.
- memory.peak와 swap peak는 **같은 시점 값이 아니다.** 두 값을 더해 동시 최대 사용량이라고 하지 않는다.
- B에서는 load 중 `memory.events max`가 7,834–8,056회 발생했다. 이는 한도에 닿아 reclaim이 일어났다는 뜻이며 OOM은 아니다.
- B의 `pgmajfault` 증가는 약 10만–13만 회였고, C/D는 약 240회였다. B에서 swap-in이 실제로 일어났다는 근거다.

### 6.2 Warm 단계의 메모리 (core run, sampler 100ms 최대값; RAM과 swap은 따로 표시)

| 조건 | Text 30회 RAM / swap | full search RAM / swap | 동시성 4 RAM / swap |
| --- | --- | --- | --- |
| B | 737.0 / 459.1 MiB | 739.2 / 452.9 MiB | 807.7 / 452.9 MiB |
| C | 991.9 / 0 MiB | 993.7 / 0 MiB | 1,067.3 / 0 MiB |
| D | 991.6 / 0 MiB | 993.8 / 0 MiB | 1,065.2 / 0 MiB |

- Audio 생성 중 최대값은 B RAM 968.4 / swap 581.2 MiB, C 1,399.0 MiB, D 1,410.7 MiB였다.
- 동시성 4는 동시성 1보다 RAM을 약 33–40 MiB 더 썼다. model은 하나이므로 요청 수에 비례해 늘지 않았다.
- 격리 Postgres는 측정 내내 `memory.current` 약 86–93 MiB, lifetime `memory.peak` 155 MiB(데이터 적재 포함), swap 0이었다.
- 다른 container인 `nsuai47-9701-db`는 약 69 MiB였다.

### 6.3 Text / Audio Embedding (warm)

| 조건 | Text n | Text p50 / p95* / max | Audio n | Audio p50 / p95* / max |
| --- | --- | --- | --- | --- |
| B | 30 (실패 0) | 0.327 / 0.524 / 0.577 s | 10 (실패 0) | 4.375 / 4.822 / 4.980 s |
| C | 30 (0) | 0.394 / 0.544 / 0.567 s | 10 (0) | 4.278 / 4.465 / 4.483 s |
| D | 30 (0) | 0.460 / 0.551 / 0.588 s | 10 (0) | 4.313 / 4.607 / 4.703 s |

\* p95는 탐색값이다(표본 80개 이하).

### 6.4 실제 pgvector DB 시간 (접속 포함, `CandidateSearch` DB 블록)

| 조건 | 후보 수 | 종류 | n | total p50 / p95* / max | 진단 p50 | ranking p50 |
| --- | --- | --- | --- | --- | --- | --- |
| B | 32 | REAL | 30 | 0.021 / 0.025 / 0.027 s | 0.006 | 0.005 |
| C | 32 | REAL | 30 | 0.023 / 0.029 / 0.030 s | 0.008 | 0.006 |
| D | 32 | REAL | 30 | 0.019 / 0.026 / 0.029 s | 0.006 | 0.005 |
| B | 100 | 32 REAL + 68 SYNTHETIC | 30 | 0.026 / 0.030 / 0.030 s | 0.010 | 0.008 |
| C | 100 | 32 REAL + 68 SYNTHETIC | 30 | 0.025 / 0.027 / 0.030 s | 0.010 | 0.008 |
| D | 100 | 32 REAL + 68 SYNTHETIC | 30 | 0.027 / 0.034 / 0.036 s | 0.010 | 0.008 |
| B | 1,000 | 32 REAL + 968 SYNTHETIC | 30 | 0.117 / 0.274 / 0.286 s | 0.062 | 0.043 |
| C | 1,000 | 32 REAL + 968 SYNTHETIC | 30 | 0.108 / 0.254 / 0.264 s | 0.059 | 0.038 |
| D | 1,000 | 32 REAL + 968 SYNTHETIC | 30 | 0.105 / 0.253 / 0.265 s | 0.058 | 0.038 |

- 32개 행은 core run 값이다. Stage 3 run의 32개 결과(p50 0.018–0.019 s)는 `summary.csv`에 있다.
- 접속 시간 p50은 약 7–9 ms다.
- 1,000개에서 p95와 p50의 차이가 큰 원인은 분석하지 않았다.

### 6.5 단일 full internal search (`CandidateSearch.search()`, 후보 32 REAL, n=30, 실패 0)

| 조건 | total p50 / p95* / max | Text(lock 안) p50 | Text 이후(DB·검증) p50 |
| --- | --- | --- | --- |
| B | 0.346 / 0.482 / 0.523 s | 0.286 | 0.044 |
| C | 0.380 / 0.469 / 0.488 s | 0.297 | 0.080 |
| D | 0.380 / 0.548 / 0.568 s | 0.316 | 0.053 |

### 6.6 공유 model 동시 요청 (harness lock, 요청 = full search 32 REAL, 20 round, 실패 0, timeout 0)

두 차례 측정했다. 두 측정의 요청 구성, 반복 수, CPU·메모리 한도는 같다.

- **기존 측정**(`core-1`, commit a296041 harness): 공통 시작 시각을 적용하지 않았다. 같은 container에서 Text·DB·단일 검색 단계를 먼저 실행한 뒤 동시성을 측정했다.
- **재측정**(`concurrency-2`, commit b882ee6 harness): 공통 시작 시각을 적용했다. 새 container에서 model load 직후 동시성만 측정했다(`--concurrency-only`).

#### 6.6.1 기존 측정 (공통 시작 시각 미적용, `core-1`)

`마지막 완료까지` 열은 요청별 자기 시작 기준 total의 round 내 최대값이다.

| 조건 | N | 요청 n | 요청 total p50 / p95* / max | lock 대기 p50 / max | Text(lock 안) p50 | 마지막 완료까지 p50 / max (n=20) |
| --- | --- | --- | --- | --- | --- | --- |
| B | 1 | 20 | 0.353 / 0.494 / 0.506 s | 0 / 0 | 0.318 | 0.353 / 0.506 s |
| B | 2 | 40 | 0.595 / 0.901 / 0.996 s | 0.098 / 0.462 | 0.373 | 0.805 / 0.996 s |
| B | 4 | 80 | 1.043 / 1.871 / 2.181 s | 0.478 / 1.542 | 0.397 | **1.718 / 2.181 s** |
| C | 1 | 20 | 0.400 / 0.515 / 0.519 s | 0 / 0 | 0.360 | 0.400 / 0.519 s |
| C | 2 | 40 | 0.584 / 1.014 / 1.067 s | 0.095 / 0.445 | 0.389 | 0.879 / 1.067 s |
| C | 4 | 80 | 1.104 / 1.996 / 2.132 s | 0.526 / 1.572 | 0.487 | **1.870 / 2.132 s** |
| D | 1 | 20 | 0.426 / 0.564 / 0.571 s | 0 / 0 | 0.385 | 0.426 / 0.571 s |
| D | 2 | 40 | 0.599 / 1.085 / 1.131 s | 0.103 / 0.490 | 0.381 | 0.871 / 1.131 s |
| D | 4 | 80 | 1.097 / 2.083 / 2.202 s | 0.536 / 1.585 | 0.495 | **1.995 / 2.202 s** |

#### 6.6.2 재측정 (공통 시작 시각 적용, `concurrency-2`)

`마지막 완료까지` 열은 공통 시작 시각부터 가장 늦은 완료까지의 시간이다(§5, 보수적 기준).

| 조건 | N | 요청 n | 요청 total p50 / p95* / max | lock 대기 p50 / max | Text(lock 안) p50 | schedule_delay max | 마지막 완료까지 p50 / max (n=20) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| B | 1 | 20 | 0.247 / 0.312 / 0.373 s | 0 / 0 | 0.196 | <0.001 s | 0.247 / 0.373 s |
| B | 2 | 40 | 0.439 / 0.606 / 0.607 s | 0.091 / 0.293 | 0.286 | 0.001 s | 0.588 / 0.608 s |
| B | 4 | 80 | 0.748 / 1.305 / 1.379 s | 0.339 / 1.071 | 0.302 | 0.002 s | **1.250 / 1.380 s** |
| C | 1 | 20 | 0.285 / 0.394 / 0.398 s | 0 / 0 | 0.206 | <0.001 s | 0.285 / 0.398 s |
| C | 2 | 40 | 0.381 / 0.656 / 0.704 s | 0.041 / 0.292 | 0.253 | 0.001 s | 0.511 / 0.705 s |
| C | 4 | 80 | 0.673 / 1.199 / 1.283 s | 0.331 / 0.897 | 0.278 | 0.001 s | **1.094 / 1.283 s** |
| D | 1 | 20 | 0.239 / 0.352 / 0.379 s | 0 / 0 | 0.203 | <0.001 s | 0.239 / 0.379 s |
| D | 2 | 40 | 0.441 / 0.687 / 0.775 s | 0.088 / 0.377 | 0.275 | 0.001 s | 0.530 / 0.775 s |
| D | 4 | 80 | 0.784 / 1.296 / 1.319 s | 0.413 / 1.048 | 0.300 | 0.002 s | **1.273 / 1.319 s** |

#### 6.6.3 비교 (N=4 마지막 완료까지, n=20 round)

| 조건 | 기존 p50 / max | 재측정 p50 / max | 재측정 Text(lock 안) p50 (기존) |
| --- | --- | --- | --- |
| B | 1.718 / 2.181 s | 1.250 / 1.380 s | 0.302 s (0.397 s) |
| C | 1.870 / 2.132 s | 1.094 / 1.283 s | 0.278 s (0.487 s) |
| D | 1.995 / 2.202 s | 1.273 / 1.319 s | 0.300 s (0.495 s) |

N=4에서 lock 획득 순서별 요청 총시간 p50:

| 조건 | 측정 | 1번째 | 2번째 | 3번째 | 4번째 |
| --- | --- | --- | --- | --- | --- |
| B | 기존 | 0.42 s | 0.86 s | 1.24 s | 1.72 s |
| B | 재측정 | 0.31 s | 0.64 s | 0.98 s | 1.25 s |
| C | 기존 | 0.38 s | 0.92 s | 1.39 s | 1.87 s |
| C | 재측정 | 0.29 s | 0.56 s | 0.83 s | 1.09 s |
| D | 기존 | 0.47 s | 0.94 s | 1.50 s | 2.00 s |
| D | 재측정 | 0.30 s | 0.64 s | 0.97 s | 1.27 s |

해석:

- **공통 시작 시각 보정의 영향은 작았다.** 재측정의 요청별 `schedule_delay`는 최대 2 ms였다. 따라서 기존 방식이 이 환경에서 과소 추정한 정도도 ms 수준이었을 것으로 **추정**한다. 기존 raw에는 요청별 절대 시작 시각이 없어 직접 다시 계산할 수는 없다.
- **재측정 값은 기존보다 27–42% 작았다.** 보정은 값을 키우는 방향이므로 이 차이는 보정 때문이 아니다. 차이의 대부분은 lock 안 Text 시간(재측정 p50 0.28–0.30 s, 기존 0.40–0.50 s)에서 나왔다.
- run 구성(기존은 앞선 Text·DB·단일 검색 단계 뒤, 재측정은 load 직후)이나 host 상태처럼 run마다 달라지는 요인이 원인일 수 있다. 원인은 분석하지 않았다.
- sizing 판단에는 두 측정 중 **큰 값(기존: N=4 마지막 완료 max 2.2 s)**을 보수적으로 사용한다.
- Text 생성은 lock으로 직렬화된다. 따라서 N번째 요청은 앞 요청들의 Text 시간만큼 기다리고, 마지막 요청 완료 시간은 대략 N × 단일 Text 시간에 비례했다. 이 경향은 두 측정 모두 같았다.

재측정 run의 메모리(sampler 최대값, RAM / swap):

| 조건 | model load 중 | 동시성 4 중 | memory.peak | swap peak |
| --- | --- | --- | --- | --- |
| B | 1,024.0 / 611.4 MiB | 744.7 / 579.8 MiB | 1,024.0 MiB | 618.1 MiB |
| C | 1,724.1 / 0 MiB | 1,183.9 / 0 MiB | 1,724.1 MiB | 0 |
| D | 1,605.0 / 0 MiB | 1,074.4 / 0 MiB | 1,612.0 MiB | 0 |

- C의 재측정 run에서는 load 중 최대값이 1,724.1 MiB로, 다른 C/D run(1,611–1,612 MiB)보다 약 112 MiB 컸다. `memory.current`에는 page cache가 포함된다. 원인은 분석하지 않았다.
- 재측정 run의 cold load는 B 30.08 s, C 23.68 s, D 22.39 s였다. 보조 관측이며 §6.1의 n=3에는 포함하지 않았다.
- 측정 전후 VM swap 사용량은 0이었다. 다른 container는 `nsuai47-9701-db`(약 70 MiB) 하나뿐이었고, W2 container는 실행되지 않았다(Main 확인).

## 7. Sizing 해석 (근거이며 보장이 아니다)

1. **swap 없는 1GiB(A)에서는 model load가 불가능했다.** 재확인 결과도 이전 evidence와 같았다.
2. **1GiB + 2GiB swap(B)에서는 이 로컬 환경에서 load와 Text·Audio·DB·검색·4 동시 요청이 모두 OOM 없이 완료됐다.**
   - load 중 RAM이 한도(1GiB)까지 찼고 swap을 최대 600–675 MiB 사용했다.
   - warm 상태에서도 swap 약 450–580 MiB가 계속 점유됐다.
   - warm latency는 C/D와 비슷하거나 낮았다. 측정 구간에서 Text 경로가 자주 쓰는 page가 RAM에 남은 것으로 **추정**한다. 원인은 분석하지 않았다.
   - load는 C/D보다 약 3–6 s 길었다(p50 36.1 s, C 30.4 s, D 30.7 s).
   - B가 성공한 이유는 **VM swap 2GiB 전체를 이 container가 쓸 수 있었고, 로컬 VM disk 기반 swap이 빨랐기 때문**일 수 있다. 다른 process가 swap을 쓰거나 swap 장치가 느리면(EBS 등) 결과가 달라질 수 있다.
3. **2GiB(C)와 4GiB(D) 사이에 차이는 관측되지 않았다.**
   - 이 경로의 최대 메모리는 load 중 대부분의 run에서 약 1,612 MiB(≈1.57GiB)였다. C 재측정 run 1회는 1,724 MiB였다(§6.6.3).
   - warm Text·검색과 4 동시 요청은 약 1,067 MiB(C 재측정 run에서는 1,184 MiB), Audio 생성은 약 1,411 MiB였다.
   - 2GiB 한도에서 load 최대값까지 남은 여유는 약 436 MiB였다. C 재측정 run에서는 약 324 MiB였다. 이 값에는 HTTP server, 추가 Python 객체, 여러 worker는 포함되지 않았다.
4. **Backend 참고값(검색 read timeout 5 s, 전체 10 s)과 비교**:
   - warm 상태의 단일 내부 검색은 p50 0.35–0.38 s, max 0.57 s였다.
   - 4 동시 요청의 마지막 완료는 세 조건 모두 5 s 아래였다.
     - 기존 측정: p50 1.7–2.0 s, max 2.2 s
     - 공통 시작 시각을 적용한 재측정: p50 1.1–1.3 s, max 1.4 s
     - 보수적으로는 큰 값(max 2.2 s)을 기준으로 본다.
   - **cold start**는 process 시작에서 ready까지 33–41 s로 10 s를 크게 넘는다. 시작 직후나 재시작 중 요청이 들어올 때의 처리는 측정하지 않았고 서버 간 결정이 필요하다.
   - HTTP 직렬화, 네트워크, Spring 측 시간은 포함되지 않았다.

## 8. 미실행·INVALID 항목

- **INVALID 조건 없음.** A는 의도된 OOM 결과다.
- **미실행**:
  - 16.5분 reload 재현(사용자 결정으로 보류)
  - HTTP 경로 측정
  - AWS 측정
  - 여러 model process를 동시에 띄우는 구성
  - 동시성 N>4
  - 장시간 soak
  - Postgres container 메모리 제한 조건
- A는 cold load 1회만 실행했다. 계획상 "필요하면 최대 1회 재확인"이었다.

## 9. 한계

- **unit test 통과 ≠ 실제 측정.** 실제 측정은 위 13개 container run과 동시성 재측정 3개 run이다.
- 동시성 기존 측정과 재측정 사이의 Text 시간 차이(약 0.1–0.2 s) 원인은 분석하지 않았다. 같은 조건 안에서도 run마다 이 정도 차이가 날 수 있다.
- **SYNTHETIC ≠ REAL.** 100·1,000개 규모의 968개 행과 Audio fixture는 합성 데이터다.
- **내부 경로 ≠ HTTP.**
- **로컬 ≠ AWS.**
  - swap이 로컬 VM disk(NVMe로 추정)에 있다. EBS와 성능이 다를 수 있다.
  - t3 CPU credit 소진이 없다.
  - Docker Desktop VM 위에서 실행했다.
  - page cache가 따뜻했을 가능성이 크다.
  - 따라서 **로컬 결과가 AWS보다 반드시 빠르다고 주장하지 않는다.**
- `memory.current`는 page cache(file)를 포함한다. process RSS 합은 shared file page 때문에 cgroup 값보다 클 수 있다(C/D 약 1.79GiB). 판정에는 cgroup 값을 사용했다.
- 공유 model lock은 harness에만 있다. production 코드에는 아직 없다. 실제 운영 직렬화 방식에 따라 결과가 달라질 수 있다.
- 100ms sampling 사이의 짧은 순간 최대값은 놓칠 수 있다. 다만 `memory.peak`는 kernel이 기록한 값이다.
- Postgres `memory.peak`는 container lifetime 값이며 조건별로 초기화하지 않았다.

## 10. 파일과 재현

| 파일 | 내용 |
| --- | --- |
| `results.json` | run 16개(1차 13개와 동시성 재측정 3개)의 요약: 상태(`status`, `checkpoint_status`), cgroup 한도, memory/swap peak, phase별 최대값, 통계, model 생성 횟수. 수정한 aggregate(commit b882ee6)로 같은 raw를 다시 집계했다. 1차 13개 run의 수치는 이전 집계와 같고, 바뀐 것은 A의 상태 판정과 추가 필드뿐이다. |
| `summary.csv` | 조건·run·지표별 n / failed / p50 / p95 / max / mean / p95_exploratory |
| `db-setup.json` | 격리 DB 적재 결과: 실제 32행, SYNTHETIC 968행, 입력 SHA, 저장 profile |
| `scripts/experiments/measure_demo_memory.py` | harness (`sample`, `prepare-db`, `run`, `aggregate`) |
| `tests/experiments/test_measure_demo_memory.py` | model 없는 unit test |

raw 데이터(100ms 샘플, 요청별 기록, stdout, VM/PG snapshot)는 Git에 포함하지 않았다. 위치는 `.experiment-runs/demo-memory-swap/runs/<조건>/<run>/`이다.

- 1차 집계는 `aggregate/`에 보존했다. 재집계는 `aggregate-v2/`에 있다.
- 재측정 때 격리 DB를 같은 절차로 다시 만들었다. 적재 결과(`prepare-db-2.json`)는 1차와 같다.

```bash
# 격리 DB (이미 로컬에 있는 image만 사용)
docker network create w1-demo-mem-net
docker run -d --name w1-demo-mem-pg --network w1-demo-mem-net -e POSTGRES_USER=w1 \
  -e POSTGRES_PASSWORD=<local-only> -e POSTGRES_DB=w1_demo_mem pgvector/pgvector:0.8.6-pg18
docker exec w1-demo-mem-pg psql -U w1 -d w1_demo_mem -c "CREATE EXTENSION vector"
docker run --rm --network w1-demo-mem-net -e DB_HOST=w1-demo-mem-pg -e DB_NAME=w1_demo_mem -e DB_USER=w1 \
  -e DB_PASSWORD=<local-only> -v "$WT:/workspace:ro" -v "$EV:/nsuai54:ro" -v "$OUT:/out" -w /workspace \
  --entrypoint bash nsu-capstone-ai:dev -c "python -m scripts.database.migrate_embeddings && \
  python -m scripts.experiments.measure_demo_memory prepare-db --pool /nsuai54/canonical-keyphrase-pool-v2.json \
  --calibration-npz docs/experiments/audio-similarity-calibration/artifacts/calibration-v1-audio-embeddings.npz \
  --new-npz /nsuai54/new-audio-embeddings.npz --output /out/prepare-db.json"

# 조건 하나의 run 1회 (COND=A|B|C|D, MODE=load-only|core|extended)
docker run --rm --network w1-demo-mem-net --cpus=2 --memory=1g --memory-swap=3g <DB env> \
  -v "$WT:/workspace:ro" -v "$MODEL_CACHE:/model-cache:ro" -v "$AUDIO_FIXTURES:/audio:ro" -v "$OUT:/out" \
  -w /workspace --entrypoint bash nsu-capstone-ai:dev -c '
  D=/out/runs/$COND/$LABEL; mkdir -p $D
  python -m scripts.experiments.measure_demo_memory sample --output $D/samples.csv --stop-file $D/stop --final-output $D/sampler-final.json &
  timeout -s KILL 3600 python -m scripts.experiments.measure_demo_memory run --condition $COND --mode $MODE --label $LABEL --output $D
  echo $? > $D/exit_code; touch $D/stop; wait'

# 동시성 재측정: 위 run 명령에서 MODE=core, LABEL=concurrency-2로 두고 run 인자에 --concurrency-only를 추가

# 집계
python -m scripts.experiments.measure_demo_memory aggregate --runs /out/runs --output /out/aggregate-v2
```

실행 순서는 B(core, load ×2) → A(load 1회) → C(core, load ×2) → D(core, load ×2) → B/C/D extended였다. 동시성 재측정은 B → C → D(`concurrency-2`) 순서로 실행했다. model process는 한 번에 하나만 실행했고, 각 조건 전에 VM 메모리와 swap을 확인했다.
