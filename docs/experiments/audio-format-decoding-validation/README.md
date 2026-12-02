# 음원 형식 decode·Embedding 검증 (서버 협의 013 evidence)

> **합성(synthetic) fixture 전용 결과다. 실제 음악 검증이 아니다.** HTTP 업로드 제한, AWS 배포 가능성, 운영 지원 계약을 검증하거나 확정하지 않는다.
> 결과 표기 원칙: **현재 운영 경로 / 후보 Decoder 경로 / 운영 지원 계약**을 분리한다. 후보 Decoder 경로(P2)의 성공은 운영 M4A 지원이 아니다.

## 1. 목적과 범위

Linear 서버 협의 013(Proposed)은 업로드 형식으로 MP3·M4A(AAC)와 크기 10MB를 제안하며 AI Docker 검증을 조건으로 둔다. 019(Proposed) §5는 처리 시간, 첫 모델 load 시간, 메모리, MP3·AAC-LC·HE-AAC decode, 56/60초 경계 오차, 파일 크기 제한이 decode 메모리를 제한하는지, kill 이후 임시 파일 정리를 묻는다. 이 실험은 그 질문에 대한 **기술 evidence**만 만든다. 허용 오차·형식·크기 정책은 결정하지 않는다.

비교 경로:

| 경로 | 내용 |
| --- | --- |
| P1 현재 운영 경로 | `AudioEmbeddingGenerator.generate(upload)` 그대로 (torchaudio 2.1.2 → `soundfile` backend만 사용 가능) |
| P2 후보 Decoder 경로 | 이미지 `ffmpeg`로 원본 sample rate·channel 그대로, trimming·resampling 없이 전체 길이 PCM float32 WAV 변환 → 같은 `generate()` |
| P3 lossless 기준 | 같은 합성 master의 PCM float32 WAV |

ADR-0007 정책(56–60초 inclusive, decoded frame 정확 비교, 처음 56초, 산술 평균 mono, 44.1 kHz resample, 8 × 7초 non-overlap chunk, chunk L2 → mean → final L2)과 `PREPROCESSING_VERSION`은 변경하지 않았다. `app/`은 수정하지 않았다.

## 2. 환경

| 항목 | 값 |
| --- | --- |
| Host | Windows 11, i7-1165G7 4C/8T, RAM 15.7 GiB |
| Docker | Docker Desktop 29.8.1, WSL2 kernel 6.18.58.1, VM MemTotal 7,976,608 kB, 8 CPU |
| 실행 image | `nsu-capstone-ai:dev` `sha256:b39ae3956a28e7e8c84a013be0c35298e4dd950ae3608e9493b2dac866b15bda` (Debian 13.7, Python 3.11.18) |
| 그래프 image | `nsuai33-validation-runtime:local` `sha256:9507b8d6468d0a1a1726fd286f005381e764f642b6d5c916978e4378205bb0f1` (matplotlib) |
| Packages | torch 2.1.2+cpu, torchaudio 2.1.2+cpu (backends `['soundfile']`), msclap 1.3.3, numpy 1.26.4, soundfile 0.14.0, transformers 4.35.2, libsndfile 1.2.2 |
| Decoder/encoder | image `ffmpeg 7.1.5-0+deb13u1`; HE-AAC 생성만 host `ffmpeg 9.0.2-full_build (gyan.dev)`의 `aac_mf` |
| Checkpoint | MSCLAP 2023 revision `c47d441165daa21986ead0850660917636a81775`, SHA-256 `2cef4016…a1e6` (운영 코드가 검증) |
| Model cache | 고정 cache read-only mount, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1` (다운로드 없음) |
| 모델 출력 차원 | `args.d_proj` = 1024 (모델에서 읽음, 상수로 두지 않음) |
| Repository | base `0a3b18f9d22d07f03dde3a67789c7630799a755c` + 이 브랜치의 실험 도구(실행 시 미commit) |
| Torch threads | 4 (CPU only) |

## 3. 재현 명령

worktree 루트에서 실행한다(`W`=worktree 절대 경로, `C`=고정 model cache). Git Bash에서는 `MSYS_NO_PATHCONV=1`이 필요하다.

```bash
# fixture (대용량 출력은 Git 제외 datasets/audio-format-validation/ 에만 생성)
docker run --rm -v "$W:/workspace" -w /workspace nsu-capstone-ai:dev python -m scripts.datasets.generate_audio_format_fixtures synth
docker run --rm -v "$W:/workspace" -w /workspace nsu-capstone-ai:dev python -m scripts.datasets.generate_audio_format_fixtures encode --tool container
python -m scripts.datasets.generate_audio_format_fixtures encode --tool host --ffmpeg ffmpeg   # host aac_mf (HE-AAC v1), stdlib만 사용
docker run --rm -v "$W:/workspace" -w /workspace nsu-capstone-ai:dev python -m scripts.datasets.generate_audio_format_fixtures manifest

# 본 실행, 별도 process reload
MODEL="-v $C:/model-cache:ro"
docker run --rm -e REPO_COMMIT=<commit> -v "$W:/workspace" $MODEL -w /workspace nsu-capstone-ai:dev python -m scripts.embedding.validate_audio_format_decoding run
docker run --rm -v "$W:/workspace" $MODEL -w /workspace nsu-capstone-ai:dev python -m scripts.embedding.validate_audio_format_decoding reload --output datasets/audio-format-validation/reload-vectors.npz

# 시간·메모리 (case마다 새 container = 새 process·새 cgroup)
for c in p3_wav_58 p1_mp3_cbr128_58 p2_mp3_cbr128_58 p2_aac_lc_128k_58 p2_he_aac_v1_58; do
  docker run --rm -v "$W:/workspace" $MODEL -w /workspace nsu-capstone-ai:dev bash -c \
    "python -m scripts.embedding.validate_audio_format_decoding timing --case $c; echo exit_code=\$?; cat /sys/fs/cgroup/memory.events"
done
# 임시 파일 / SIGKILL
docker run --rm -v "$W:/workspace" $MODEL -w /workspace nsu-capstone-ai:dev python -m scripts.embedding.validate_audio_format_decoding tempfiles
# decode bomb (명시적 제한)
docker run --rm --memory=2g --memory-swap=2g --cpus=2 -v "$W:/workspace" $MODEL -w /workspace nsu-capstone-ai:dev \
  bash -c "timeout 600 python -m scripts.embedding.validate_audio_format_decoding bomb --mode p1; echo exit_code=\$?; cat /sys/fs/cgroup/memory.events"
# 1 GiB 모의 (실험용 container 한정)
docker run --rm --memory=1g --memory-swap=1g -v "$W:/workspace" $MODEL -w /workspace nsu-capstone-ai:dev \
  bash -c "timeout 900 python -m scripts.embedding.validate_audio_format_decoding timing --case p3_wav_58 --label mem1g --warm 2; echo exit_code=\$?; cat /sys/fs/cgroup/memory.events"
# 집계, 그래프
docker run --rm -v "$W:/workspace" -w /workspace nsu-capstone-ai:dev python -m scripts.embedding.validate_audio_format_decoding aggregate
docker run --rm --entrypoint python -v "$W:/workspace" -w /workspace nsuai33-validation-runtime:local -m scripts.embedding.validate_audio_format_decoding plot
```

Container 안에서는 worktree의 `.git` 경로가 보이지 않으므로 repository commit은 `REPO_COMMIT`로 전달했다.

## 4. Fixture (계획 102 / 생성 100)

- 합성 master: seed `20261202`, 120 BPM C–G–Am–F 화성 진행(배음) + bass + kick/snare/hi-hat, 61초. M1 = 44.1 kHz stereo, M2 = 48 kHz stereo(같은 악보·seed), M3 = M1의 산술 평균 mono.
- 길이: 55.9 / 56.0 / 56.1 / 58.0 / 59.9 / 60.0 / 60.1초. lossless 기준에는 56초 −1 sample, 60초 +1 sample을 추가했다. 모든 길이는 같은 master에서 잘랐다.
- 길이 matrix(M1·M2 × 7 길이): MP3 CBR 128k, MP3 VBR V2, M4A AAC-LC 128k, M4A HE-AAC v1(host `aac_mf` 64k).
- codec 폭(58초): MP3 CBR 320k, MP3 CBR 128k·VBR V2의 `-write_xing 0`, mono MP3, AAC-LC 256k, mono AAC-LC. 48 kHz는 M2 matrix에 포함된다.
- 제외·음성 set: ALAC M4A, fragmented MP4, AAC 2 track M4A, ADTS raw `.aac`, WAV PCM16, 0 byte(.mp3/.m4a), 50% 절단 MP3/M4A, random bytes, 확장자 위장(WAV→.mp3, M4A→.mp3).
- 크기 경계 decoder 입력: 10,485,760 B와 10,485,761 B MP3(ID3v2 padding 앞붙임)와 M4A(파일 끝 top-level `free` box). **decoder 입력 검증 전용이며 HTTP/multipart 제한 검증이 아니다.**
- decode bomb: 30분, 48 kHz stereo, MP3 CBR 32k, 7,200,332 B.

생성하지 못한 항목:

| 항목 | 상태 | 이유 |
| --- | --- | --- |
| HE-AAC v2 (PS) | **BLOCKED** | 이미지 `aac` encoder는 HE profile 미지원("Profile not supported"). host `aac_mf`는 profile 옵션과 관계없이 bitrate로 결정하며, 16k~64k stereo는 AOT 5(SBR)만, 96k 이상과 24k mono는 LC만 출력했다(AOT 29/PS 없음). `libfdk_aac`는 없고 설치는 범위 밖이다. 다른 codec으로 대체하지 않았다. |
| AAC-LD | **미검증** | LD를 만드는 encoder가 없다. |

HE-AAC v1 판정 근거(옵션·확장자를 신뢰하지 않음): `esds` AudioSpecificConfig `2b920800` → AOT 5(SBR explicit hierarchical), core 22,050 Hz(M2는 24,000 Hz), extension 44,100 Hz(48,000 Hz), base AOT 2. ffprobe profile `HE-AAC`, decoder 출력 sample rate가 core rate의 2배였다. 파일별 근거는 `manifest.json`의 `sbr_ps_evidence`에 있다.

## 5. 결과 범주

| 범주 | 대상 |
| --- | --- |
| **현재 운영 경로 지원 확인** | MP3 (CBR 128k/320k, VBR V2, 44.1/48 kHz, mono, Xing 없는 CBR), WAV. MP3 형식 전체로는 **일부 성공 23/24**이며 Xing 없는 VBR MP3 1건이 실패한다(아래) |
| **후보 Decoder 경로 지원 확인** | M4A AAC-LC(128k/256k, 44.1/48 kHz, mono), M4A HE-AAC v1, Xing 없는 VBR MP3 — 길이가 decode 후 범위 안일 때 |
| **실패** | 범위 밖 길이(정상 거절), P2에서 60.0초 AAC-LC·HE-AAC(decoder 출력이 60초 초과), P1의 모든 M4A |
| **미검증** | HE-AAC v2, AAC-LD, 실제 음악, HTTP 업로드 제한, AWS 환경 |
| **지원 제외 제안 형식 식별 확인** | ALAC, fragmented MP4, 2 track M4A, ADTS raw AAC, WAV, 0 byte, 절단 파일, random bytes, 확장자 위장 — 모두 ffprobe JSON·MP4 box walk·magic byte로 식별됨 |

형식 요약(입력 PCM이 56–60초인 길이 matrix·codec 폭 fixture 기준, `validation-result.json` `format_summary`):

표기 규칙(`format_summary` 자동 생성):
- **처리 확인 n/n**: 전부 성공
- **일부 성공 s/n**: 성공 수와 함께 실패 사유별 건수를 적는다. `audio_duration_*` 사유는 "decode 성공·길이 검사 거절", 그 밖의 사유는 "decode 단계 실패"로 구분한다.
- **미지원**: decode 단계 실패로 한 건도 처리하지 못한 경우
- 운영 지원 계약은 결과와 관계없이 항상 "미확정"이다. 후보 Decoder 경로 결과는 운영 지원이 아니다.

| 형식 | fixture | 보고 (`format_summary.report`) |
| --- | --- | --- |
| MP3 | 24 | 현재 운영 경로: 일부 성공 23/24(실패: decode 성공·길이 검사 거절 `audio_duration_below_minimum` 1건) / 후보 Decoder 경로: 처리 확인 24/24(합성 fixture 한정) / 운영 지원 계약: 미확정 |
| M4A AAC-LC | 12 | 현재 운영 경로: 미지원(decode 단계 실패 12/12) / 후보 Decoder 경로: 일부 성공 10/12(실패: decode 성공·길이 검사 거절 `audio_duration_above_maximum` 2건) / 운영 지원 계약: 미확정 |
| M4A HE-AAC v1 | 10 | 현재 운영 경로: 미지원(decode 단계 실패 10/10) / 후보 Decoder 경로: 일부 성공 8/10(실패: decode 성공·길이 검사 거절 `audio_duration_above_maximum` 2건) / 운영 지원 계약: 미확정 |
| M4A HE-AAC v2 | 0 | 미검증(BLOCKED) |
| WAV(P3) | 11 | P3 기준(WAV) — 현재 운영 경로: 처리 확인 11/11(합성 fixture 한정) / 후보 Decoder 경로: 해당 없음(P3 기준) / 운영 지원 계약: 미확정 |

- MP3 P1의 실패 1건은 Xing 없는 VBR MP3다. 사유 코드로는 "decode 성공·길이 검사 거절"로 분류되지만, 실제로는 libsndfile이 58초 중 25.4초(1,119,319 sample)만 반환해 길이 검사에서 거절된 것이다. 즉 decoder가 불완전하게 읽은 결과다(§6).
- M4A P2의 실패는 모두 정확히 60.0초로 인코딩한 파일이다. decode 후 길이가 60초를 넘어 길이 검사에서 거절됐다(§6).

P1의 M4A 실패 사유는 모두 `audio_decode_or_preprocessing_failed`(원인 `LibsndfileError: Format not recognised`)다. ALAC·fMP4·2 track·ADTS도 P1에서 같은 사유로 실패하고, P2에서는 모두 decode된다. 따라서 후보 Decoder 경로를 쓰면 이 형식들의 **거절 책임이 decoder 이전 단계(Spring 또는 AI 식별 단계)로 옮겨간다**. P2는 2 track 파일에서 첫 audio stream(`-map 0:a:0`)만 사용했다.

## 6. 경계 표 (decoded samples − source PCM samples)

MP3 container duration은 encoder delay가 포함된 값이다. MP3는 LAME/Info tag의 encoder delay 576 + decoder delay 529 = 1,105 sample(`start_time` 0.025057 s @44.1k)과 padding을 decoder가 제거한다.

| 형식 (M1 44.1 kHz) | 길이 | source PCM | container dur | P1 samples (Δ) | P2 samples (Δ) | 비고 |
| --- | --- | --- | --- | --- | --- | --- |
| MP3 CBR 128k | 56.0 | 2,469,600 | 56.032653 | 2,469,600 (0) | 2,469,600 (0) | LAME delay 576 / padding 864 |
| MP3 CBR 128k | 60.0 | 2,646,000 | — | 2,646,000 (0) | 2,646,000 (0) | |
| MP3 VBR V2 | 모든 길이 | — | — | Δ 0 | Δ 0 | |
| MP3 CBR 128k, Xing 없음 | 58.0 | 2,557,800 | 58.044063 | 2,559,744 (+1,944, 44.08 ms) | 2,559,744 (+1,944) | delay·padding 정보 없음 → 미제거 |
| MP3 VBR V2, Xing 없음 | 58.0 | 2,557,800 | **55.624795** | **1,119,319 (−1,438,481)** → below | 2,559,744 (+1,944) → accept | libsndfile가 25.4초만 decode, container 추정 길이도 틀림 |
| AAC-LC 128k | 55.9 / 56.0 / 56.1 / 58.0 / 59.9 / 60.0 / 60.1 | — | 58.0 등 | P1 decode 불가 | +602 / +288 / +998 / +152 / +330 / **+16** / +726 | edit list `media_time 1024`로 priming 제거, 마지막 frame padding은 남음 |
| HE-AAC v1 (aac_mf) | 같은 순서 | — | 56.052971 등 | P1 decode 불가 | +2,650 / +2,336 / +4,070 / +2,200 / +2,378 / **+2,064** / +3,798 | edit list `media_time 0` → priming·padding 미제거 |

M2(48 kHz)에서도 MP3는 Δ 0, AAC-LC는 0~+832, HE-AAC v1은 +2,240~+3,776 sample이었다. **60.0초 정확히 인코딩한 AAC-LC(+16 sample = 0.36 ms)와 HE-AAC v1(+2,064 sample = 46.8 ms)은 P2에서 `audio_duration_above_maximum`으로 거절됐다.** 55.9초는 모든 경로에서 below로 남았고, 60.1초는 모두 above였다. 성공한 모든 경우의 실제 분석 sample 수는 2,469,600(8 chunk × 308,700)이었다.

fixture별 전체 값(container duration, stream duration, nb_frames, LAME tag, edit list, mdhd)은 `manifest.json`과 `validation-result.json` `rows`에 있다.

![decoded length delta](decoded-length-delta.png)

## 7. Embedding 결과

- 성공한 P1 39건과 P2 52건 모두 shape `[1, 1024]`, `d_proj` 1024와 일치, finite, zero vector 아님, chunk 수 8, chunk frame 308,700, chunk sample rate 44,100, `resample=False`였다.
- `|‖v‖ − 1|` 최댓값 약 3.1e-9. 기존 unit test 기준(abs 1e-6) 이내다.
- 반복성: 표본 5건(WAV P1, MP3 P1/P2, AAC-LC P2, HE-AAC v1 P2)은 같은 process 2회와 별도 container process reload 모두 **bitwise 동일**했다(대표 벡터와 8 chunk raw 벡터, max abs diff 0.0). P2 반복의 변환 WAV SHA-256도 동일했다. 벡터 원소 차이에 대한 기존 프로젝트 허용 오차는 없으므로 tolerance 판정은 하지 않았다.

### Codec vs lossless cosine (참고값, threshold 없음)

| 형식 | M1 대표 cosine (P1 / P2) | chunk 범위 | M2 대표 cosine |
| --- | --- | --- | --- |
| MP3 CBR 320k | 0.9999 / 0.9999 | 0.9998–0.9999 | — |
| MP3 CBR 128k | 0.8063 / 0.8063 | 0.785–0.824 | 0.797 |
| MP3 VBR V2 | 0.8814 / 0.8814 | 0.850–0.893 | 0.858 |
| MP3 CBR 128k mono(M3) | 0.9995 / 0.9995 | 0.9993–0.9996 | — |
| AAC-LC 128k | — / 0.9386 | 0.926–0.948 | 0.941 |
| AAC-LC 256k | — / 0.9955 | 0.992–0.996 | — |
| AAC-LC 128k mono(M3) | — / 0.9937 | 0.988–0.997 | — |
| HE-AAC v1 64k | — / 0.9576 | 0.907–0.970 | 0.955 |
| ALAC | — / 1.0000 | 1.0 | — |
| WAV PCM16 | 0.9826 / 0.9826 | 0.980–0.983 | — |

**cosine 해석 caveat:** WAV PCM16(`M1-58.0s-neg_wav_pcm16`)은 float32 원본 대비 SNR 76.8 dB, 최대 절대 오차 1.53e-5(16-bit LSB 수준), 원본 peak 0.5, clipping 0이다. 그런데도 대표 cosine은 0.9826으로 MP3 320k(0.9999)보다 낮다. 이 합성 신호에서 cosine은 codec 손실 크기와 단조 관계가 아니며, 모델이 작은 PCM 섭동에도 민감하게 반응할 수 있다. 따라서 **이 표의 cosine 값을 codec 품질 순위나 실제 음악에서의 차이로 해석하지 않는다.** 원인은 분석하지 않았다. 합성 신호의 특성(넓은 대역 noise 성분, 정확히 반복되는 패턴)이나 모델의 입력 민감도가 원인일 수 있으나 이는 **추정**이다. SNR 계산값은 `validation-result.json` `pcm_snr_reference_only`에 참고값으로 기록했다(모델 재실행 없이 numpy로 계산).

같은 파일의 P1과 P2 cosine은 소수 4자리까지 같다(MP3). stereo 128k MP3의 cosine이 mono 128k MP3나 320k보다 크게 낮은 원인은 분석하지 않았다. 합성 신호(좌우 비상관 noise hi-hat)와 joint stereo 부호화의 영향일 수 있으나 **추정**이며, 실제 음악에 일반화하지 않는다. 58초 M1 codec 간 cosine 행렬은 `validation-result.json` `codec_vs_codec_cosine_reference_only`에 있다.

## 8. 시간·메모리

case마다 새 container(새 process, 새 cgroup), CPU 4 threads, 58초 M1 입력 기준.

| case | ffmpeg decode | decode+preprocess | 첫 model load (`_ensure_model`) | 첫 generate | warm generate 평균 (5회, min–max) | ru_maxrss | cgroup memory.peak |
| --- | --- | --- | --- | --- | --- | --- | --- |
| P3 WAV | — | 1.36 s | 16.76 s | 1.10 s | 1.07 s (1.05–1.08) | 1,774.8 MiB | 1,611.8 MiB |
| P1 MP3 CBR128 | — | 1.93 s | 17.59 s | 1.38 s | 1.48 s (1.38–1.60) | 1,774.1 MiB | 1,610.5 MiB |
| P2 MP3 CBR128 | 0.30 s | 1.41 s | 16.97 s | 1.07 s | 1.14 s (1.04–1.26) | 1,774.1 MiB | 1,610.8 MiB |
| P2 AAC-LC 128k | 0.27 s | 1.35 s | 17.36 s | 1.04 s | 1.19 s (1.03–1.25) | 1,774.7 MiB | 1,610.6 MiB |
| P2 HE-AAC v1 | 0.28 s | 1.23 s | 16.80 s | 1.06 s | 1.13 s (1.04–1.28) | 1,774.4 MiB | 1,610.8 MiB |

`generate()` 시간에는 내부 decode·chunk WAV 작성도 포함된다. decode·preprocess 직후 RSS는 약 258 MiB이고, model load 후 약 1,774 MiB가 된다. 메모리는 대부분 model 크기에서 결정되며 형식별 차이는 작다.

![timing](timing.png)
![memory](memory.png)

참고: 첫 smoke 실행에서는 본 실행 process가 model을 가진 채 대기하는 동안 자식 process로 reload를 실행했더니 16.5분이 걸렸다(단독 process에서는 약 28초). 원인은 분석하지 않았고, 최종 evidence에서는 reload를 별도 container로 실행했다. 동시에 두 개의 model을 load하는 운영 구성에서 발생할 수 있는 문제인지는 **미검증**이다.

## 9. Decode bomb (30분 MP3, 7.2 MB, `--memory=2g --cpus=2`, timeout 600 s)

| 경로 | 결과 | 소요 | 최대 메모리 | OOM |
| --- | --- | --- | --- | --- |
| P1 | 30분 전체를 decode한 뒤 `audio_duration_above_maximum` | 17.7 s | ru_maxrss 885.5 MiB, cgroup peak 814.8 MiB | 없음 (exit 0) |
| P2 | ffmpeg가 691,200,092 B WAV(86,400,000 frames)를 4.8 s에 디스크에 작성 → `generate()`가 전체 load 후 `audio_duration_above_maximum` | 14.4 s | ru_maxrss 884.0 MiB, cgroup peak 814.2 MiB | 없음 (exit 0) |

**10 MiB 미만 파일도 decode 메모리를 제한하지 않는다.** 현재 경로는 길이 검사 전에 전체 PCM(이 파일은 float32 약 659 MiB)을 메모리에 올린다. P2는 같은 크기의 임시 WAV를 디스크에 쓴다. 이 결과는 길이 검사를 decode 이전이나 decode 중에 해야 할 필요성을 보여 주는 finding이다(구현 결정 아님). 임시 변환 WAV는 실험 경로에서 삭제했다.

## 10. 1 GiB 모의 (`--memory=1g --memory-swap=1g`, 실험용 container 한정)

| case | decode+preprocess | model load | embedding | exit | memory.events | memory.peak / max |
| --- | --- | --- | --- | --- | --- | --- |
| P3 WAV 58 s | 완료 (RSS 258 MiB) | **OOM kill** (load 시작 후 약 16 s) | 실패 | 137 | `oom 1, oom_kill 1, max 3128` | 1,073,741,824 / 1,073,741,824 |
| P2 AAC-LC 58 s | 완료 (RSS 258 MiB) | **OOM kill** | 실패 | 137 | `oom 1, oom_kill 1, max 3127` | 1,073,741,824 / 1,073,741,824 |

현재 model load(MSCLAP audio+text encoder, 정상 실행 peak 약 1.6–1.8 GiB)는 swap 없는 1 GiB cgroup 안에서 완료되지 않았다. **AWS 배포 가능성을 판정한 결과가 아니다**(swap, instance memory, OS overhead, model 분리 load 여부가 다르다). OOM으로 종료된 P2 case에서는 변환 WAV(20,463,708 B)가 정리되지 못하고 남았고, 기록 후 실험 경로에서 삭제했다.

## 11. 임시 파일 / 강제 종료

전용 `TMPDIR`(`datasets/audio-format-validation/tmp-tempfiles/<scenario>`)에서 `msclap-audio-chunks-*`를 셌다.

| 시나리오 | 결과 | 전 | 후 |
| --- | --- | --- | --- |
| 성공 | success | 0 | 0 |
| decode 실패(P1 M4A) | `audio_decode_or_preprocessing_failed` | 0 | 0 (decode 실패는 chunk 디렉터리 생성 전) |
| model 실패 주입 | `audio_embedding_failed` | 0 | 0 (`finally`에서 정리) |
| 추론 중 SIGKILL(이 실험이 시작한 자식 process만) | returncode −9 | 0 | **1개 남음**: `chunk-00.wav`~`chunk-07.wav`, 9,879,040 B |

process가 강제 종료되면 `TemporaryDirectory` cleanup이 실행되지 않아 요청당 약 9.4 MiB의 chunk WAV가 남는다. P2 경로라면 변환 WAV도 남는다(§10). 남은 파일은 기록한 뒤 실험 경로에서만 삭제했다. 시작 시 정리나 전용 tmp 정리 같은 운영 대책은 결정하지 않았다.

## 12. torchaudio FFmpeg extension 비활성 원인 — **확인됨**

`torchaudio 2.1.2`에는 `libtorchaudio_ffmpeg{4,5,6}.so`만 포함되어 있고, 각각 `libavutil.so.56/57/58`(FFmpeg 4/5/6)에 link된다. image의 FFmpeg 7.1.5는 `libavutil.so.59`만 제공한다. container 안에서 `_find_versionsed_ffmpeg_extension('6'|'5'|'4')`를 호출하면 `RuntimeError: Error in dlopen: libavutil.so.58 (57/56): cannot open shared object file`이 발생하고, `ctypes.CDLL('libavutil.so.59')`만 성공한다. 그래서 `torchaudio.list_audio_backends()`가 `['soundfile']`만 반환한다. 관측값은 `validation-result.json` `environment.torchaudio_ffmpeg_extension`에 있다.

## 13. 지원 제외·미검증 형식과 식별 결과

| 입력 | 식별(classification) | P1 | P2 |
| --- | --- | --- | --- |
| ALAC M4A | `m4a_alac` | decode 실패 | 성공(cos 1.0) |
| fragmented MP4 | `fragmented_mp4` (`moof`, `moov/mvex`) | decode 실패 | 성공(+1,176 sample, edit list 없음) |
| AAC 2 track | `mp4_multi_audio_track` | decode 실패 | 첫 track으로 성공 |
| ADTS raw AAC | `adts_aac_raw` (container duration 63.8 s 오추정) | decode 실패 | 성공(+1,176) |
| WAV PCM16 | `wav` | 성공 | 성공 |
| 0 byte | `empty_file` | `audio_file_empty` | ffmpeg 실패 |
| 50% 절단 MP3 | `mp3` (ffprobe는 Xing 기반 58.04 s로 표시) | 1,277,615 sample → below | 1,278,767 sample → below |
| 50% 절단 M4A (moov 끝) | `unidentified_or_corrupt` | decode 실패 | ffmpeg 실패 |
| random bytes | `unidentified_or_corrupt` (ffprobe가 sr 0으로 mp3 추정) | decode 실패 | ffmpeg 실패 |
| WAV → `.mp3` | `extension_mismatch:mp3->wav` | **성공**(확장자 무시) | 성공 |
| M4A → `.mp3` | `extension_mismatch:mp3->m4a_aac_lc` | decode 실패 | 성공 |
| 10,485,760 / 10,485,761 B MP3 | `mp3` | 둘 다 성공 | 둘 다 성공 |
| 10,485,760 / 10,485,761 B M4A | `m4a_aac_lc` | decode 실패 | 둘 다 above(60.0 s AAC +16 sample) |
| HE-AAC v2, AAC-LD | — | 미검증 | 미검증 |

## 14. 한계

- 합성 신호만 사용했다. 실제 음악, 실제 사용자 기기·앱의 encoder(Apple AAC, Android MediaCodec, fdk-aac 등)는 검증하지 않았다. 실제 encoder의 priming/padding과 edit list 기록 방식은 다를 수 있다.
- HE-AAC v1은 Windows MediaFoundation `aac_mf` 하나로만 만들었고, HE-AAC v2는 만들지 못했다.
- HTTP·multipart 크기 제한, Spring 검증, 422 응답 계약은 검증하지 않았다. 크기 경계 파일은 decoder 입력 확인용이다.
- Docker Desktop(WSL2) 위의 한 번 실행으로 측정했다. AWS free tier 성능·메모리를 대표하지 않는다. 시간 측정 반복 수는 5회다.
- `timing` 하위 명령의 단계별 진행 출력(`stage_done`)은 정상 timing 측정 뒤에 추가했다. 출력만 달라지고 측정 방법은 같다.
- 측정 이후(PR #103 리뷰 반영) harness에서 바뀐 것은 두 가지다. 측정·decode·embedding 알고리즘은 바뀌지 않았다.
  1. `aggregate`의 `format_summary` 표기 로직: 전부 성공, 일부 성공, decode 단계 실패를 구분하고 길이 거절을 분리한다.
  2. `run --only`에서 실행 목록에 없는 반복 표본을 건너뛰고 기록하는 처리(`same_process_repeat_skipped`). aggregate의 별도 process 비교도 없는 벡터를 건너뛴다.
- 그래서 `validation-result.json`의 `tool_sha256`(`3bcf97d4…`, 측정 시점 harness)은 최종 commit의 harness와 일치하지 않는다. 측정 시점 기록(`repository_commit`, `tool_sha256`, `generator_sha256`, `manifest_sha256`)은 그대로 두었다. 재집계에 쓴 harness hash는 별도 필드 `aggregate_tool_sha256`에 기록했다.
- 재집계는 기존 run·reload 결과로 `aggregate`만 다시 실행했다(모델 추론·측정 재실행 없음). 재집계 전후 `validation-result.json` 차이는 `format_summary` 변경과 `aggregate_tool_sha256` 추가뿐이다. `aggregate`는 기존 `pcm_snr_reference_only` 섹션을 보존한다.

## 15. 운영 decoder 변경 필요성 (finding, 결정 아님)

1. 현재 운영 경로는 M4A(AAC-LC·HE-AAC)를 decode하지 못한다. 013 제안대로 M4A를 받으려면 운영 decode 경로 변경(FFmpeg CLI 변환, torchaudio/FFmpeg 버전 정합, 다른 decoder 등)이 필요하다. 방식 선택과 ADR 필요 여부는 Main/사용자가 결정한다.
2. FFmpeg 계열 decoder는 AAC 마지막 frame의 padding을 남기므로, **정확히 60.0초로 인코딩된 M4A가 decoded frame 기준으로 60초를 넘을 수 있다**(관측 +16 ~ +2,064 sample). ADR-0007의 정확한 frame 비교와 상호작용한다.
3. libsndfile MP3 decode는 Xing 없는 VBR MP3를 끝까지 읽지 못했다(58초 → 25.4초). FFmpeg는 전체를 decode했다.
4. 현재 경로는 길이 검사 전에 전체 PCM을 load한다. 파일 크기 제한은 decode 메모리를 제한하지 않는다(§9).
5. 강제 종료 시 chunk 임시 디렉터리가 남는다(§11).

## 16. 013 제안 사항 (선택지만, tolerance 확정 안 함)

경계 허용 오차 선택지(결정은 서버 협의):

- A. 현행 유지: decoded frame을 정확히 비교한다. MP3는 영향이 없다. M4A는 정확히 60.0초 파일이 거절될 수 있으므로 Backend 안내 길이를 60초보다 짧게 두는 방법을 검토한다.
- B. decoder 출력 길이에 codec별 frame 단위 여유(AAC 1 frame = 1,024 sample, HE-AAC 2,048 output sample 등)를 허용한다. 수치는 실제 encoder 표본으로 다시 정해야 한다.
- C. container의 edit list·LAME tag 등 gapless 정보로 priming·padding을 제거한 길이로 판정한다. 정보가 없는 파일(Xing 없는 MP3, `aac_mf` HE-AAC)은 다르게 처리해야 한다.
- D. Spring의 container duration 사전 검사와 AI의 decoded frame 검사가 서로 다른 값을 낼 수 있음을 계약에 명시한다(관측: MP3 container duration은 delay 포함 +32~44 ms, Xing 없는 VBR은 −2.4 s 오추정, ADTS는 +5.8 s 오추정).

크기: 10MB(10,000,000 B)와 10MiB(10,485,760 B), multipart 11MiB는 미정으로 남긴다. 이 실험은 10MiB 경계 양쪽 파일이 decoder 입력으로는 다르게 동작하지 않으며, 7.2 MB 파일이 659 MiB PCM으로 늘어날 수 있음을 보였다.

## 17. Backend 공유용 Slack 초안 (전송하지 않음)

```text
[AI] 서버 협의 013 음원 형식 검증 결과 공유 (합성 음원 기준, 실제 음악 검증 아님)

1) MP3: 현재 AI 운영 경로에서 decode·Embedding 생성 확인(CBR/VBR, 44.1/48kHz, mono). 단, Xing 헤더 없는 VBR MP3는 현재 경로에서 길이가 짧게 읽혀 거절됨.
2) M4A(AAC-LC, HE-AAC v1): 현재 AI 운영 경로는 미지원(decode 불가). FFmpeg 후보 경로로는 처리 가능 확인. 운영 지원 계약은 미확정이며, 지원하려면 AI decoder 변경이 필요함.
3) HE-AAC v2, AAC-LD: 생성 도구가 없어 미검증.
4) 길이 경계: 정확히 60.0초로 인코딩한 M4A는 decode 후 60초를 약간 넘어(0.4~47ms) AI에서 거절될 수 있음. MP3는 오차 0. 허용 오차는 아직 정하지 않았고 선택지를 정리해 협의 요청드림.
5) 크기: 7.2MB짜리 30분 MP3가 decode 시 약 660MiB 메모리를 사용함. 파일 크기 제한만으로는 AI decode 메모리가 제한되지 않음. 10MB/10MiB/11MiB는 미결정.
6) ALAC, fragmented MP4, 다중 audio track, ADTS(.aac), 확장자 위장 파일은 AI 쪽에서도 식별 가능함. 현재 AI 경로는 이 형식들을 decode하지 못해 실패 처리하지만, FFmpeg 경로로 바꾸면 decode되므로 Spring 거절이 계속 필요함.
7) 메모리 1GiB(swap 없음) 모의 환경에서는 모델 로드 중 OOM이 발생함(AWS 판정 아님).
상세: NSU_CAPSTONE_AI docs/experiments/audio-format-decoding-validation/README.md
```

## 18. 파일

- `manifest.json`: fixture별 식별·길이·delay/padding·SHA-256·생성 명령(계획 대비 생성 수 포함)
- `validation-result.json`: P1/P2 결과, 반복성, cosine, 시간·메모리, decode bomb, 임시 파일, 환경
- `decoded-length-delta.png`, `timing.png`, `memory.png`
- 음원, 변환 WAV, 벡터 NPZ, 로그는 Git 제외 경로 `datasets/audio-format-validation/`에만 있다.
