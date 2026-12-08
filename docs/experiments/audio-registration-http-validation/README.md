# Audio 등록 API 실제 MSCLAP·실제 HTTP 회귀 검증

실제 MSCLAP 모델을 올린 AI 서버(`app.main:app`, uvicorn)에 실제 MP3 파일을 HTTP로 보냈다.
등록(PUT)과 상태 조회(GET)가 서버 협의 019 1-1 형식과 현재 구현 결정대로 응답하는지 확인했다.
같은 입력을 서비스에 직접 넣었던 af5d351 결과와도 비교했다.

- 검증 대상 HEAD: `cdd2948` (branch `JinSol-glitch/audio-registration`)
- 비교 기준: `af5d351`. 같은 11개 파일을 `AudioRegistrationService.register`에 HTTP 없이 직접 넣었다.
- 실행일: 2026-12-07
- 이 문서는 이미 수집한 실행 결과만 정리했다. 문서를 쓰면서 새로 실행하지 않았다.

## 실행 환경

| 항목 | 값 |
| --- | --- |
| 이미지 | `nsu-capstone-ai:w3-dev` (`sha256:3db2ef0119c0…`). `nsu-capstone-ai:dev` 위에 python-multipart만 더한 테스트 이미지 |
| Python·패키지 | Python 3.11.18, torch 2.1.2+cpu, torchaudio 2.1.2+cpu, FastAPI 0.162.2, Starlette 1.10.0, uvicorn 0.54.0, httpx 0.28.1, python-multipart 0.0.34, psycopg 3.3.8 |
| 모델 | MSCLAP. 검증된 pinned 모델 캐시를 read-only로 mount(`HF_HUB_CACHE`, `TRANSFORMERS_CACHE`)하고 offline(`HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`)으로 실행 |
| 실행 설정 | `AI_TORCH_NUM_THREADS=2`, `AI_MODEL_PRELOAD=true`, `AI_SERVICE_AUTH_ENABLED=true`, `AI_AUDIO_UPLOAD_LIMIT_ENABLED=false`, `AI_RETRY_AFTER_SECONDS` 기본값(1) |
| 서비스 토큰 | 실행할 때만 만든 test-only 값을 환경변수로만 넘겼다. 이 문서와 결과에는 없다 |
| DB | throwaway `pgvector/pgvector:0.8.6-pg18` 1개(전용 network, `--rm`). `vector` extension과 migration 0001~0005를 적용 |
| 구성 | 컨테이너 1개 안에서 uvicorn(127.0.0.1:8000)을 subprocess로 띄우고, 같은 컨테이너의 httpx client로 요청 |
| 실행 직전 상태 | 호스트 가용 메모리 3,465MB, 다른 실행 컨테이너 0개(throwaway DB 제외) |
| 실행 뒤 | 호스트 가용 메모리 3,553MB. 이번에 만든 컨테이너·network를 모두 내렸고 새 volume은 남지 않았다 |

## 입력

입력 파일은 git-ignored `datasets/w3-registration-mp3/`에 있으며 commit하지 않았다.
같은 원본 58초 WAV(44.1 kHz, 2,557,800 sample)에서 만든 파일들이다. 50초 파일과 손상 파일만 예외다.
- 50초 파일: 원본을 50초로 자른 뒤 인코딩했다.
- 손상 파일: 58초 CBR 128k MP3의 5,000 byte 뒤를 0으로 채웠다.

decode sample 수와 frame 수는 af5d351 실행이 같은 파일에서 측정한 값이다.

| # | 파일 | bytes | SHA-256 앞 16자 | 형식 | Xing/Info | decode sample(rate) |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | M1-58.0s-mp3_cbr128.mp3 | 929,166 | d7162ffe8b565ac8 | MPEG-1 CBR 128k | 있음 | 2,557,800 (44,100) |
| 2 | M1-58.0s-mp3_cbr128_noxing.mp3 | 928,749 | f85be7b40a97a0fc | MPEG-1 CBR 128k | 없음 | 2,559,744 (44,100) |
| 3 | M1-58.0s-mp3_vbr_v2.mp3 | 1,014,591 | b9118170b4f6f365 | MPEG-1 VBR | 있음 | 2,557,800 (44,100) |
| 4 | M1-58.0s-mp3_vbr_v2_noxing.mp3 | 1,014,383 | 7f22f9681ab03361 | MPEG-1 VBR | 없음 | 1,119,319 (44,100) |
| 5 | gen-M1-58.0s-mpeg2_24k_vbr_v2.mp3 | 655,868 | 9f47201e9342adfc | MPEG-2 VBR 24 kHz | 있음 | 1,392,000 (24,000) |
| 6 | gen-M1-58.0s-mpeg2_24k_vbr_v2_noxing.mp3 | 655,676 | 0e7e540a937ce8da | MPEG-2 VBR 24 kHz | 없음 | 983,514 (24,000) |
| 7 | gen-M1-58.0s-mpeg25_12k_cbr32.mp3 | 232,748 | fcdfcbaf0157eac7 | MPEG-2.5 CBR 32k 12 kHz | 있음 | 696,000 (12,000) |
| 8 | gen-M1-58.0s-mpeg25_12k_vbr_v2_noxing.mp3 | 428,876 | dc0ecd4ca126062d | MPEG-2.5 VBR 12 kHz | 없음 | 643,314 (12,000) |
| 9 | gen-M1-50.0s-mp3_cbr128.mp3 | 801,270 | 746a10d573713298 | MPEG-1 CBR 128k, 50초 | 있음 | 2,205,000 (44,100) |
| 10 | gen-M1-58.0s-mp3_cbr128_zeroed_after_5000.mp3 | 929,166 | 41000757c5b25ebf | 5,000 byte 뒤를 0으로 채운 MP3 | 있음 | decode 실패 |
| 11 | M1-58.0s-aac_lc_128k.m4a | 1,057,709 | 8b30246b14863485 | AAC-LC in MP4 | - | decode 실패 |

모든 요청은 `musicId=01936f3e-8b2a-7c4d-9e5f-0000000000NN`(NN은 파일 번호), `audioRevision=1`로 보냈다.

## 결과

정상으로 등록된 5개의 `generationProfileSha256`은 모두 `d4f339d816b89637532a45bd0045ad2fdea893374af5734f4b1252c5687a4216`이다.
af5d351과 같다. GET은 이 profile로 조회했다.

| # | af5d351(서비스 직접 호출) | 이번 HTTP PUT | 같은 PUT 재전송 | GET state / failure / retryable |
| --- | --- | --- | --- | --- |
| 1 | CREATED | 201 | 200, 같은 본문 | ready / null / null |
| 2 | CREATED | 201 | 200, 같은 본문 | ready / null / null |
| 3 | CREATED | 201 | 200, 같은 본문 | ready / null / null |
| 4 | DECODER_LIMITATION | 500 `AUDIO_DECODER_UNSUPPORTED`, retryable=false | - | failed / transient·`vbr_mp3_without_header_decoded_short` / false |
| 5 | CREATED | 201 | 200, 같은 본문 | ready / null / null |
| 6 | DECODER_LIMITATION | 500 `AUDIO_DECODER_UNSUPPORTED`, retryable=false | - | failed / transient·`vbr_mp3_without_header_decoded_short` / false |
| 7 | CREATED | 201 | 200, 같은 본문 | ready / null / null |
| 8 | DECODER_LIMITATION | 500 `AUDIO_DECODER_UNSUPPORTED`, retryable=false | - | failed / transient·`vbr_mp3_without_header_decoded_short` / false |
| 9 | INVALID_AUDIO `audio_duration_below_minimum` | 422 `INVALID_AUDIO_INPUT`, reason=`audio_duration_below_minimum`, retryable=false | - | failed / input·`audio_duration_below_minimum` / false |
| 10 | DECODE_UNDETERMINED `audio_decode_or_preprocessing_failed` | 500 `AUDIO_DECODE_UNDETERMINED`, retryable=false | - | failed / transient·`audio_decode_or_preprocessing_failed` / false |
| 11 | INVALID_AUDIO `audio_format_not_recognised`(attempt 있음) | 422 `INVALID_AUDIO_INPUT`, reason=`unsupported_format`, retryable=false | - | 404 `AUDIO_NOT_FOUND` |

처리 시간(PUT 응답까지)은 다음과 같다.
- 201: 1.13~1.35초
- 같은 PUT 재전송(200): 0.03~0.05초
- 거절: 0.01~0.07초

### 그 밖의 확인

- **같은 revision에 다른 source:** music 1, revision 1에 파일 2의 내용과 SHA를 보내면 409 `REVISION_SOURCE_CONFLICT`, retryable=false였다.
- **인증:** 토큰 없이 10MiB multipart를 보내면 401 `UNAUTHORIZED`, retryable=false였다. 업로드 임시 디렉터리 파일은 0개였다.
- **모델 준비:** 서버가 시작된 뒤 첫 정상 PUT은 503 `MODEL_NOT_READY`(Retry-After 1)를 20번 받았다. 21.7초 뒤에 201이 됐다.
- **메모리:** 서버 프로세스 peak RSS(VmHWM)는 1,842,108 KiB였다. af5d351 직접 호출 실행은 1,819,168 KiB였다.
- **경로·토큰 노출:**
  - 모든 응답 본문에서 `/tmp`, `/workspace`, 모델 캐시 경로, 토큰 문자열을 찾은 결과는 0건이었다.
  - 결과 파일과 서버 로그에서 토큰과 `Bearer`를 찾은 결과도 0건이었다.
  - 저장된 embedding metadata에는 `source_path`, `checkpoint_path`, 임시 경로가 없었다.
- **임시 파일:** 매 요청 뒤와 실행 끝에 업로드 임시 디렉터리 파일이 0개였다.
- **DB 기록:**
  - processing attempt는 #1~#10에 하나씩, 위 GET과 같은 상태로 남았다. #11은 없다.
  - 저장된 embedding은 #1, #2, #3, #5, #7의 5개다.

### af5d351과 다른 점: #11

#11(AAC m4a)만 다르다. 이번 구현은 019 1-1에 따라 decode 전에 파일 내용으로 허용 형식을 검사한다.
허용 형식은 MPEG-1·2·2.5 Layer III이고, ID3v2·ID3v1을 허용한다.

m4a는 이 검사에서 `audio_format_not_allowed`로 거절되어 decoder와 등록 slot에 도달하지 않는다.
그래서 다음 결과가 나온다.
- 외부 reason은 `unsupported_format`이다.
- processing attempt를 남기지 않으므로 GET은 404다.

af5d351에서는 decoder(libsndfile)가 형식을 인식하지 못해 `audio_format_not_recognised` attempt를 남겼다.
나머지 10개는 응답 분류와 저장 상태가 af5d351과 같다.

## 판정

PASS. 아래 기대가 모두 실제 모델과 실제 HTTP에서 확인됐다.
- 정상 5개는 201 후 200(같은 본문)이다.
- Xing 없는 VBR 3개는 500 `AUDIO_DECODER_UNSUPPORTED`이고, retryable=false이며, GET kind가 input이 아니다.
- 50초 파일은 422 `audio_duration_below_minimum`이다.
- m4a는 422 `unsupported_format`이다.
- 손상 파일은 판정 결과대로 500 `AUDIO_DECODE_UNDETERMINED`다.
- revision 충돌은 409, 토큰 없는 요청은 401이다.
- 경로와 토큰은 노출되지 않았다.

## 한계와 미실행 검증

- **413 미검증:** 업로드 크기 상한(`AI_AUDIO_UPLOAD_LIMIT_ENABLED=true`)을 켠 상태는 실제 HTTP로 실행하지 않았다. 413 `AUDIO_UPLOAD_TOO_LARGE`는 단위·route 테스트로만 검증했다.
- **다중 프로세스 미검증:** uvicorn worker 여러 개나 서버 프로세스 여러 개가 동시에 등록하는 경우는 실행하지 않았다. 다음 두 가지는 PostgreSQL 통합 테스트(synthetic 생성기)에서만 확인했다.
  - 단일 프로세스의 동시 등록(429 `REGISTRATION_BUSY`)
  - DB attempt 소유권 변경(409 `AUDIO_PROCESSING`)
- **입력 범위:** 원본 음원은 하나(M1)다. 음원 종류에 따른 차이는 이 검증 범위가 아니다.
- **성능 측정 아님:** 처리 시간과 메모리는 단일 실행의 관측값이다.
- **Proposed 값:** 다음은 019에서 아직 합의되지 않은 값이며, 계약이 확정되면 바뀔 수 있다.
  - 오류 code(`AUDIO_DECODE_UNDETERMINED`, `AUDIO_NOT_FOUND` 등)
  - GET failure 표현
  - 응답의 `generationProfileSha256`

  목록은 [Audio 등록 API 가이드](../../guides/AUDIO_REGISTRATION_API.md)에 있다.
- **길이 경계:** 56·60초 경계의 decoder 동작은 [MP3 56·60초 경계 실험](../audio-duration-boundary/README.md)에 별도로 기록했다.
