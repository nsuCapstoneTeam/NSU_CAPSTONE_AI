# MP3 56·60초 경계 길이 측정 (decoder 전용)

## 목적

업로드 길이 56~60초(경계 포함) 검사는 decoder가 반환한 샘플 수로 정확히 판정한다(`_validate_duration_frames`). 이 측정은 경계 근처 MP3에서 decoder 반환 길이가 원본과 얼마나 다른지, 그 차이 때문에 정상 길이 파일이 거절되는지 확인한다. 측정 결과로 "60초 상한에 허용 오차가 필요한지"만 판단한다. 허용 오차와 무음 padding은 구현하지 않았다.

모델은 로드하지 않았다. 실제 MSCLAP inference 검증이 아니다.

## 실행 환경

| 항목 | 값 |
| --- | --- |
| 저장소 | `JinSol-glitch/audio-registration` (af5d351 기준, 측정 스크립트 추가 commit) |
| 이미지 | `nsu-capstone-ai:dev` |
| decoder | torchaudio 2.1.2+cpu (soundfile/libsndfile backend, 운영 decode 경로와 같음) |
| encoder | 컨테이너 ffmpeg 7.1.5 (libmp3lame) |
| 원본 | 013 `M1-58.0s-wav_f32.wav`, sha256 `6b13892f1d2c99f374d1e530acfb20dd529ec1159ab2c3404737d691deece8aa`, 2,557,800 frames, 44.1 kHz, 2 ch |

## 방법

1. 원본을 44.1 kHz에서 정확한 샘플 수로 만든다. 길이는 55.95·56.00·56.05·59.95·60.00·60.05초다. 원본보다 짧으면 앞에서부터 자른다. 원본(58초)보다 길면 원본 처음부터 이어 붙인다. 이어 붙인 곳에는 이음매가 생기지만 길이 측정에는 영향이 없다.
2. 각 길이를 ffmpeg libmp3lame로 인코딩한다. 조합은 다음과 같고, 모두 72개 파일이다.

   | 축 | 값 |
   | --- | --- |
   | MPEG 버전·샘플레이트 | MPEG-1 44.1 kHz, MPEG-2 24 kHz, MPEG-2.5 12 kHz |
   | 비트레이트 방식 | CBR(128k·64k·32k) 또는 VBR(`-q:a 2`) |
   | 헤더 | Xing/Info 태그 있음 또는 없음(`-write_xing 0`) |

3. 리샘플된 원본 길이는 같은 ffmpeg 리샘플러로 WAV를 따로 만들어 센다. 이 값이 "원본 샘플 수"다.
4. 각 MP3에서 다음을 기록한다.
   - 프레임 기준 샘플 수(`mp3_frame_probe`, 첫 Xing/Info 프레임 포함)
   - LAME 호환 태그의 encoder delay·padding
   - torchaudio decode 샘플 수
   - `_validate_duration_frames` 결과
   - 원본 길이로 판정했을 때의 결과
5. 재현 명령(저장소 루트)은 아래와 같다. fixture는 git-ignored `datasets/w3-duration-boundary/`에 있고 `manifest.json`에 파일별 sha256이 있다.

```sh
docker run --rm -v "$PWD:/workspace:ro" -v "$PWD/datasets/w3-duration-boundary:/out" \
  -v "<013 fixtures>:/source:ro" -w /workspace nsu-capstone-ai:dev sh -c \
  "python scripts/experiments/measure_duration_boundary.py generate --source /source/M1-58.0s-wav_f32.wav --out /out && \
   python scripts/experiments/measure_duration_boundary.py measure --dir /out --output /out/result.json"
```

Machine-readable 결과는 [`result.json`](result.json)이다(72행).

## 결과

| 원인 분류 | 파일 수 | decoder 반환 길이 |
| --- | --- | --- |
| `exact` (Xing/Info 태그 있음, CBR·VBR) | 34 | 원본과 정확히 같다. 태그의 delay(576)·padding만큼 잘라낸다 |
| `trimmed_but_resampler_length_differs` (60.05초 MPEG-2.5, 태그 있음) | 2 | 원본보다 +23샘플. 태그 기준 트리밍은 맞고, encoder 입력 리샘플 길이가 따로 만든 기준 WAV와 다르다. 상한 밖 길이라 판정 결과는 같다 |
| `untrimmed_encoder_delay_and_padding` (태그 없는 CBR) | 18 | 원본보다 **+1,152~+1,704샘플** 길다. 프레임 전체를 반환하며 delay와 padding을 잘라내지 않는다. 시간으로 0.027~0.142초다 |
| `vbr_without_header_decoder_limitation` (태그 없는 VBR) | 18 | 원본의 약 44%(MPEG-1)·71%(MPEG-2)·92%(MPEG-2.5)만 반환한다. 인코딩 오차가 아니라 decoder 한계다 |

### 기존 56~60초 검증 결과가 원본 길이 판정과 달라지는 파일 (18/72)

| 파일 | 원본 기준 | 실제 검증 | 원인 |
| --- | --- | --- | --- |
| 60.00s MPEG-1·2·2.5 CBR, 태그 없음 | 허용 | `audio_duration_above_maximum` | delay+padding 미트리밍 (+1,296·+1,152·+1,152) |
| 59.95s MPEG-2.5 CBR, 태그 없음 | 허용 | `audio_duration_above_maximum` | 미트리밍 (+1,176샘플 = 0.098초) |
| 55.95s MPEG-2·2.5 CBR, 태그 없음 | 범위 밖 | 허용 | 미트리밍으로 56초를 넘음 |
| 56.00~60.00s 태그 없는 VBR 12개 | 허용 | `audio_duration_below_minimum` | decoder 한계. 서비스는 DECODER_LIMITATION으로 분류 |

나머지 파일은 모두 원본 기준과 같게 판정됐다. Xing/Info 태그가 있는 파일은 CBR·VBR과 MPEG 버전에 관계없이 경계 판정이 정확했다(36개).

## 결론: 60초 상한 허용 오차가 필요한가

- **태그가 있는 MP3**에는 필요하지 않다. 측정한 모든 경우에서 decode 길이가 원본과 같았다.
- **태그 없는 CBR MP3**를 정상 입력으로 받으려면 필요하다. 이 파일은 delay와 padding만큼(측정 최대 1,704샘플) 길게 decode된다. 정확히 60.00초인 원본이 상한 초과로 거절됐고, MPEG-2.5에서는 59.95초도 거절됐다. 반대로 같은 원인으로 55.95초 원본이 하한을 통과했다.
- **태그 없는 VBR MP3**는 허용 오차로 해결되지 않는다. 길이 차이가 수십만 샘플에 이르는 decoder 한계이며, 019의 `500 AUDIO_DECODER_UNSUPPORTED` 대상이다.

013의 길이 허용 오차 후보(9,342샘플)는 측정된 최대 미트리밍 길이보다 크다. 허용 오차를 적용할지, 적용한다면 상한에만 둘지 하한에도 둘지는 결정하지 않았다(013·019 측정 대기 항목).

## 한계

- encoder는 ffmpeg libmp3lame 하나뿐이다. 다른 encoder(예: 독립 LAME, 상용 encoder)는 delay와 padding 값이 다를 수 있다.
- 원본 음원은 1곡(M1)이다. 길이 오차는 음원 내용과 무관한 구조적 원인이지만, VBR decoder 한계의 decode 비율은 음원에 따라 다를 수 있다.
- 59.95초 이상 원본은 58초 원본을 이어 붙여 만들었다.
- AAC(M4A)는 측정하지 않았다. 시연 형식은 MP3만이다(019 1-1).
