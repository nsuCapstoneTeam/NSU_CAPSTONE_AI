# Audio Embedding 등록·상태 조회 HTTP API

현재 구현의 동작과 설정을 정리한다. 계약의 authority는 Linear 서버 협의 019(1-1 Accepted)와
NSU_CAPSTONE `AiAudioWire`(PR #335)다. 아래에서 **Proposed**로 표시한 값은 아직 합의되지 않았다.
계약이 확정되면 바뀔 수 있다.

구현 위치: `app/api/routes/audio_embeddings.py`, `app/api/audio_registration_mapping.py`,
`app/embedding/registration_service.py`. 오류 본문·`requestId`·서비스 토큰·`Retry-After`는 공통 HTTP 기반
(`app/api/errors.py`, `auth.py`, `request_id.py`)이 처리한다.

## 등록: `PUT /internal/v1/audio-embeddings/{musicId}`

`multipart/form-data`이며 part는 정확히 하나씩이다.

| part | 내용 |
| --- | --- |
| `audioRevision` | 10진 문자열, 1 이상 int64 |
| `sourceSha256` | 소문자 hex 64자, 업로드 bytes의 SHA-256 |
| `file` | MP3 파일 bytes |

`docs/api/AUDIO_SYNC_BACKEND_HANDOFF.md`의 예전 제안은 파일 part를 `audio`라고 적었다.
현재 구현은 PR #335와 같은 `file`이다.

처리 순서는 다음과 같다.

1. 인증
2. musicId 형식 검사
3. multipart 검사
4. 임시 파일 복사와 SHA 검사
5. 허용 형식 사전 검사(MPEG-1·2·2.5 Layer III, ID3v2·ID3v1 허용. 첫 프레임은 ID3v2 바로 뒤, tag가 없으면 파일 처음에 있어야 한다)
6. 등록 slot → decode·생성 → 저장

임시 파일은 성공·실패와 관계없이 지운다.
5단계에서 거절된 입력은 처리 attempt를 남기지 않으므로 GET은 404다.

성공하면 신규는 201, 재사용은 200이다. 본문은 다음과 같다.

```json
{"musicId": "...", "audioRevision": 7, "sourceSha256": "...", "generationProfileSha256": "...", "state": "ready"}
```

`generationProfileSha256`을 필수로 넣는 것은 **Proposed**다.

### 오류

| status | code | retryable | 비고 |
| --- | --- | --- | --- |
| 400 | `INVALID_AUDIO_REQUEST` | false | multipart가 아니거나 part 누락·중복·형식 오류. **Proposed** |
| 401 | `UNAUTHORIZED` | false | 토큰 인증을 켰을 때. 본문을 읽기 전에 거절 |
| 409 | `AUDIO_PROCESSING` | false | 같은 revision을 다른 소유자가 처리 중이거나 소유권이 넘어감 |
| 409 | `REVISION_SOURCE_CONFLICT` | false | 같은 revision에 다른 source |
| 409 | `AUDIO_DELETED` | false | 논리 삭제된 revision |
| 413 | `AUDIO_UPLOAD_TOO_LARGE` | false | 상한을 켰을 때만. 본문을 다 받기 전, 수신 중에 거절. **Proposed** |
| 422 | `INVALID_MUSIC_ID` | false | 015 형식 위반. code는 024 **Proposed** |
| 422 | `SOURCE_SHA_MISMATCH` | false | |
| 422 | `INVALID_AUDIO_INPUT` | false | `reason`은 아래 다섯 값 중 하나 |
| 429 | `REGISTRATION_BUSY` / `INFERENCE_BUSY` | true | `Retry-After`. code는 024 **Proposed** |
| 500 | `AUDIO_DECODER_UNSUPPORTED` | false | Xing·Info 없는 VBR MP3 등 decoder 한계 |
| 500 | `AUDIO_DECODE_UNDETERMINED` | false | 손상 원인을 입력 탓으로 입증하지 못한 decode 실패. **Proposed** |
| 500 | `AUDIO_SERVER_ERROR` | true | 그 밖의 서버 오류. **Proposed** |
| 503 | `MODEL_NOT_READY` / `DATABASE_UNAVAILABLE` | true | `Retry-After`. code는 024 **Proposed** |

`INVALID_AUDIO_INPUT`의 `reason` 값은 다음 다섯 가지다.

- `unsupported_format`
- `audio_decode_failed`
- `audio_duration_below_minimum`
- `audio_duration_above_maximum`
- `audio_file_empty`

내부 reason에서 이 값으로의 변환은 `audio_registration_mapping.external_input_reason`에 고정되어 있다.

## 상태 조회: `GET /internal/v1/audio-embeddings/{musicId}`

`audioRevision`과 `generationProfileSha256`가 모두 필수이고 각각 한 번만 올 수 있다. 어기면 400이다.
없는 조합은 404 `AUDIO_NOT_FOUND`(**Proposed**)다. 재등록 가능 여부는 응답하지 않는다.

`state`는 `ready`, `processing`, `failed`, `deleted` 중 하나다.
`failed`일 때만 `failure{kind, reason}`과 `retryable`이 값을 가진다.

- `kind=input`이면 `reason`은 위 외부 다섯 값이다. 그 밖에는 저장된 reason을 그대로 보낸다(**Proposed**).
- `retryable`은 저장된 reason으로 판정한다(`status_retryable`). 모르는 reason은 false다.
  - false: 모든 입력 reason, `vbr_mp3_without_header_decoded_short`, `decoded_length_below_frame_length`,
    `audio_decode_or_preprocessing_failed`, `unclassified_failure`
  - true: `audio_generation_failed`, `audio_storage_failed`, `audio_embedding_failed`, `decoder_system_error`,
    `server_memory_exhausted`, `server_os_error`, `stale_takeover`, `audio_source_changed`

## 설정

계약값이 아닌 AI 서버 설정이다.

| 환경변수 | 기본값 | 의미 |
| --- | --- | --- |
| `AI_AUDIO_UPLOAD_TEMP_DIR` | 없음(필수) | 등록 임시 파일 전용 디렉터리. 없으면 첫 등록 요청이 500 |
| `AI_AUDIO_UPLOAD_LIMIT_ENABLED` | `false` | 업로드 크기 상한과 413 사용 여부 |
| `AI_AUDIO_UPLOAD_MAX_BYTES` | 없음 | 위 값이 `true`일 때 필수 상한(byte) |

`Retry-After` 값은 공통 설정 `AI_RETRY_AFTER_SECONDS`(기본 1)를 쓴다.
등록 서비스는 첫 등록 요청 때 한 번 만들고, 이때 이전 프로세스가 남긴 임시 파일을 정리한다.

### 상한을 끈 상태의 위험

기본값(`AI_AUDIO_UPLOAD_LIMIT_ENABLED=false`)에서는 AI가 크기로 거절하지 않는다. 413이나 400으로 바꾸지도 않는다.
이때 업로드 크기는 Spring의 10MiB 사전 검사에만 의존한다. 그 검사가 빠지거나 우회되면 다음 문제가 생긴다.

- 큰 요청이 multipart 파싱과 임시 파일 복사 단계에서 AI 서버의 디스크와 시간을 쓴다.
- 처리할 수 있는 길이(56~60초)보다 훨씬 큰 파일도 decode 단계까지 간다.

서비스 토큰 인증을 켜면 인증되지 않은 요청은 본문을 읽기 전에 거절된다.
그래도 인증된 호출자의 크기는 제한하지 않는다. 운영에서 상한을 켤지와 그 값은 019 조건부 항목이 확정된 뒤 정한다.

## 길이 경계

허용 길이는 decoder가 실제로 낸 sample 수 기준 56초 이상 60초 이하다. tolerance는 적용하지 않는다.

Info·Xing 태그가 있는 MP3는 경계에서 정확하다. 태그 없는 CBR은 encoder delay·padding만큼 길게 decode된다.
태그 없는 VBR은 decoder 한계로 500 `AUDIO_DECODER_UNSUPPORTED`가 된다.

측정 근거는 [MP3 56·60초 경계 실험](../experiments/audio-duration-boundary/README.md)이다.
