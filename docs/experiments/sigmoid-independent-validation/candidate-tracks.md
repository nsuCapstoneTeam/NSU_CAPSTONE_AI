# Sigmoid 독립 검증 후보곡 조사 (메타데이터 전용)

이 문서는 **후보 목록이며, 확정된 30곡 manifest가 아니다.** 최종 목록은 cosine을 하나라도 계산하기 전에 확정한다. 점수를 본 뒤에는 바꾸지 않는다. 공식 메타데이터를 확인했다고 해서 음원 취득이 승인된 것은 아니다. 취득은 2단계에서 별도 승인을 받는다.

- 접속일은 모든 항목이 2026-11-30이다.
- HTML 페이지와 라이선스 안내 페이지만 읽었다. 음원 다운로드, 재생, 스트림·미리듣기 요청은 하지 않았다. Wikimedia Commons의 `File:` 주소는 파일 확장자로 끝나지만 HTML 설명 페이지다.
- 페이지는 원문 HTML을 직접 저장한 것이 아니라, 웹 조회 도구가 정리한 내용으로 확인했다. 최종 목록을 확정하기 전에 사람이 원문을 다시 대조해야 한다.
- 열어 본 페이지에서 확인하지 못한 내용은 `미확인`으로 적었다.

## 장르별 현황

| 장르 | METADATA_CONFIRMED | HOLD | EXCLUDED | 3곡 기준 부족분(확인 곡 기준) |
| --- | ---: | ---: | ---: | ---: |
| POP | 2 | 1 | 0 | 1 |
| BALLAD | 0 | 2 | 1 | 3 |
| ROCK | 3 | 0 | 0 | 0 |
| HIPHOP | 2 | 4 | 0 | 1 |
| RNB_SOUL | 4 | 1 | 0 | 0 |
| JAZZ | 1 | 5 | 1 | 2 |
| ELECTRONIC | 3 | 1 | 0 | 0 |
| ACOUSTIC | 0 | 5 | 0 | 3 |
| CLASSICAL | 2 | 2 | 1 | 1 |
| TROT | 0 | 1 | 0 | 3 |
| **합계** | **17** | **22** | **3** | **14** |

확인한 곡은 17곡이다. RNB_SOUL은 필요한 3곡보다 1곡 많으므로, 장르당 3곡 기준으로 쓸 수 있는 곡은 16곡이고 **14곡이 부족하다.** HOLD를 확인 곡으로 세거나, 다른 장르 또는 AI 생성 음원으로 빈자리를 채우지 않았다. 30곡을 채우지 못하면 실제 검증을 시작할 수 없다.

## 상태 기준

- `METADATA_CONFIRMED`: 제목, 아티스트, 출처, 명시적 라이선스, 장르 근거, 60초 이상의 길이를 공식 페이지에서 모두 확인했고 자동 중복이 없다. 취득 승인이나 AI 미사용의 증명은 아니다.
- `HOLD`: 하나 이상의 근거가 부족하거나, NC·ND 조건이 있거나, 권리 확인이 더 필요하다. 장르를 페이지에서 확인하지 못하고 추정만 했거나, 일반적인 이름뿐이라 아티스트 중복을 확인할 수 없는 경우도 포함한다.
- `EXCLUDED`: 사용할 수 없는 이유를 확인했다.

## 공통 확인 사항

### 라이선스와 연구·청취 평가

아래는 라이선스 안내 페이지를 읽고 정리한 것이며 **법률 자문이 아니다.** 각 곡의 실제 조건과 실연·음반 등 관련 권리는 취득 전에 다시 확인한다.

| 구분 | 확인 내용 | 연구·청취 평가에 대한 판단 | 출처표기 |
| --- | --- | --- | --- |
| [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | 공유·변경 허용(상업적 이용 포함) | 조건을 지키면 가능한 것으로 보임 | 출처, 라이선스 링크, 변경 사항(60초 구간 추출) 표시 필요 |
| [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/) | 공유·변경 허용(상업적 이용 포함) | 조건을 지키면 가능한 것으로 보임 | 출처, 라이선스 링크, 변경 사항 표시 필요 |
| [CC BY-SA 3.0](https://creativecommons.org/licenses/by-sa/3.0/) | 공유·변경 허용 | 가능한 것으로 보임. **변경본을 배포하면 같은 라이선스를 적용해야 한다.** | CC BY와 같음 |
| [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) | 복제·변경·배포·실연 허용 | 가능한 것으로 보임. 다른 사람의 권리는 별도로 남을 수 있음 | 안내 페이지에서 필수 조건으로 확인되지 않음. 기록용으로 출처를 남김 |
| NC 또는 ND 포함 | 곡 페이지에서 조건 이름과 링크만 확인. 라이선스 안내 페이지는 열지 않음(세부 조건 미확인) | 평가 목적이 비영리에 해당하는지, 60초로 자른 음원을 들려주는 것이 ND와 맞는지 판단이 필요하므로 HOLD | 필요. 세부 방식 미확인 |
| 공유마당 `기증저작물 자유이용` | 안내 페이지를 열지 않아 조건 미확인 | 미확인 | 미확인 |
| 퍼블릭 도메인 표시 | Commons 설명만 확인 | 국가별로 적용 여부가 달라 HOLD | 미확인. 아래 표의 요청 사항 참고 |

### 다운로드, 출처표기, AI 근거

- **Free Music Archive(FMA):** 모든 FMA 후보 페이지에 `Download` 버튼이 표시돼 있었다. 실제로 받을 수 있는지는 시험하지 않았다. 따로 적지 않으면 페이지의 출처 문구는 `<제목> by <아티스트> is licensed under a <라이선스명> License.` 형식이다.
- **FMA의 `AI generated? No` 표시:** 근거이지 증명이 아니다. 등록자가 제공한 정보인지, 오래된 곡에 자동으로 붙은 기본값인지 확인하지 못했다. 최근 공개곡은 특히 사람이 확인해야 한다. 따라서 `No`인 곡도 AI 미사용 여부는 **미확인**이다.
- **공유마당:** 이용범위에 동의한 뒤 `공유저작물 다운로드`를 누르는 방식이다. 동의나 다운로드는 하지 않았다. CC BY 곡에는 `<저작자> 의 "<제목>" 은 CC BY 라이선스로 제공됩니다.`라는 문구가 표시된다. 단, ACOUSTIC-03과 ELECTRONIC-04, JAZZ-03에서는 이 문구를 확인하지 못했다. 저작자가 실연자인지 알 수 없어 공유마당 곡은 모두 HOLD로 두었다.
- **ccMixter와 Wikimedia Commons:** 다운로드 안내 문구와 정해진 출처 문구는 따로 적은 경우를 빼고 미확인이다. 최종 목록에는 제목, 아티스트, 출처 URL, 라이선스, 변경 사항을 기록한다.
- **식별자:** ISRC는 모든 후보에서 미확인이다. 공급자 ID는 표의 출처 URL에 있는 경로 또는 번호다. 공유마당은 `wrtSn`, ccMixter는 업로드 번호를 쓴다.

### 중복 확인

- **자동으로 비교한 항목:** 42개 항목의 공급자+ID, 정규화한 제목+아티스트, 아티스트를 Calibration 50곡과 NSUAI-54의 Cipher·Funkorama와 비교했다. 아티스트에는 확인한 참여자와 샘플 원작자도 포함했고 합동 표기는 나눠서 비교했다. 검증 도구의 중복 검사 함수를 사용했으며, 이때 쓴 공급자 ID는 URL의 경로를 줄인 값이다. Calibration과 겹친 것은 BALLAD-X1(Admiral Bob)뿐이다.
- **후보끼리 비교한 결과:** RNB_SOUL-04와 RNB_SOUL-05에 모두 Coruscate가 있어 둘을 함께 쓸 수 없다. 다른 후보끼리는 자동 중복이 없었다.
- **아직 비교하지 못한 항목:** 음원 파일이 없어 파일 SHA-256은 비교하지 않았고, ISRC도 확인하지 못했다.
- **모든 후보에 필요한 수동 확인:** 예명·본명, 표기되지 않은 공동 참여자, 리믹스·샘플 원작자, 같은 녹음의 다른 배포본, AI 생성 근거를 확인한다.

## POP

| ID / 상태 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 장르 근거 | AI 근거 | 비고와 수동 확인 |
| --- | --- | --- | --- | --- | --- | --- |
| POP-01 / METADATA_CONFIRMED | [50 Over The Speed Limit — HoliznaCC0](https://freemusicarchive.org/music/holiznacc0/power-pop/50-over-the-speed-limit/) | CC0 1.0 | 2:10 | Pop, Power-Pop, Synth Pop(그 외 Electronic 등) | FMA `No`, 2022-05-26 공개 | 연주곡. 여러 장르 표기 확인 |
| POP-02 / METADATA_CONFIRMED | [Coming Home — Atch](https://freemusicarchive.org/music/atch/single/coming-home-1/) | CC BY 4.0 | 3:07 | Pop(그 외 Electronic, Lounge, Chill-out) | FMA `No`, 2022-11-28 공개 | 연주곡. 별도의 유료 상업 라이선스 안내도 있음 |
| POP-03 / HOLD | [Uplifting Pop Rock — Music for Creators](https://freemusicarchive.org/music/fretbound/sports-rock-background-music/uplifting-pop-rock/) | CC BY 4.0 | 2:40 | Pop, Rock, Soundtrack | FMA `No`, 2025-08-27 공개 | 일반적인 이름과 URL의 `fretbound`만 있어 실제 창작자를 알 수 없음. 신원과 아티스트 중복을 확인할 수 없어 HOLD |

## BALLAD

| ID / 상태 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 장르 근거 | AI 근거 | 비고와 수동 확인 |
| --- | --- | --- | --- | --- | --- | --- |
| BALLAD-01 / HOLD | [Many Days(매니 데이즈) — 저작자 김재영](https://gongu.copyright.or.kr/gongu/wrt/wrt/view.do?wrtSn=13048760&menuNo=200020) | CC BY 4.0 | 1:19 | `발라드` 키워드 | AI 언급 없음, 2016-05-04 창작. 미확인 | 실연자 미확인 |
| BALLAD-02 / HOLD | [저녁의 발라드 — 저작자 박주언](https://gongu.copyright.or.kr/gongu/wrt/wrt/view.do?wrtSn=13373086&menuNo=200020) | 기증저작물 자유이용(버전 표시 없음) | 2:18 | 제목에만 있음. 분류는 `기타 음악` | AI 언급과 창작일 없음. 미확인 | 이용조건, 실연자, 장르 확인 필요. 키워드에 `박터틀`이 있어 별칭 확인 필요 |
| BALLAD-X1 / EXCLUDED | [Love is my Road (Back to You) — Siobhan Dakay feat. Admiral Bob](https://ccmixter.org/files/SiobhanD/61885) | CC BY 3.0 | 5:53 | `ballad`, `lovesong` 태그 | AI 표시 없음, 2020-06-29 등록. 미확인 | Admiral Bob이 Calibration 곡에 참여했고 이 곡의 샘플 원작자다 |

조사한 범위: FMA의 ballad·power ballad·piano ballad 검색, ccMixter `ballad` 태그 첫 페이지, 공유마당 발라드 검색과 인기 목록 일부. ccMixter 첫 페이지에서 라이선스가 표시된 10곡은 모두 CC BY-NC였고 2곡은 표시가 없었다.

## ROCK

| ID / 상태 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 장르 근거 | AI 근거 | 비고와 수동 확인 |
| --- | --- | --- | --- | --- | --- | --- |
| ROCK-01 / METADATA_CONFIRMED | [Wish This Didn't Exist — done with fish](https://freemusicarchive.org/music/done-with-fish/sad-skating-tunes/wish-this-didnt-exist) | CC BY 4.0 | 5:05 | Rock, Post-Rock | FMA `No`, 2021-06-26 공개 | 연주곡 |
| ROCK-02 / METADATA_CONFIRMED | [Song of Bojan — Kris Keypovsky](https://freemusicarchive.org/music/kris-keypovsky/single/song-of-bojan/) | CC BY 4.0 | 2:20 | Rock, Post-Rock(그 외 Pop, Soundtrack, Chill-out) | FMA `No`, 2023-02-09 공개 | 연주곡. 여러 장르 표기 확인 |
| ROCK-03 / METADATA_CONFIRMED | [Land Legs — Andy G. Cohen](https://freemusicarchive.org/music/Andy_G_Cohen/MUL__DIV_1198/Andy_G_Cohen_-_MULDIV_-_02_-_Land_Legs/) | CC BY 4.0 | 3:07 | Post-Rock, Indie-Rock(그 외 Soundtrack, Minimalism) | FMA `No`, 2016-08-07 공개 | 연주곡. 출처 문구: `Music: Land Legs by Andy G. Cohen`, `Released under a Creative Commons Attribution International License`. `New Amp Version`과 혼동하지 않도록 확인 |

## HIPHOP

| ID / 상태 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 장르 근거 | AI 근거 | 비고와 수동 확인 |
| --- | --- | --- | --- | --- | --- | --- |
| HIPHOP-01 / METADATA_CONFIRMED | [06. Mike Perry.mp3 — The Top One Percent](https://freemusicarchive.org/music/the-top-one-percent/shootouts-slow-dances/06-mike-perrymp3) | CC BY 4.0 | 2:03 | Hip-Hop, Rap, Hip-Hop Beats | FMA `No`, 2025-04-06 공개 | 제목은 페이지 표기 그대로. 구성원과 샘플 확인 |
| HIPHOP-02 / METADATA_CONFIRMED | [Negative Space — KaizanBlu](https://freemusicarchive.org/music/kaizanblu/single/negative-space/) | CC BY 4.0 | 2:37 | Hip-Hop Beats | FMA `No`, **2026-11-24 공개** | 최근 곡이라 AI 생성 여부와 샘플을 반드시 확인. 연주곡 |
| HIPHOP-03 / HOLD | [Big Smoke — Yung Kartz](https://freemusicarchive.org/music/Yung_Kartz/October_2018/Big_Smoke_1186) | CC BY-NC-ND 4.0 | 2:43 | Hip-Hop, Rap, Hip-Hop Beats | FMA `No`, 2018-10-23 공개 | NC·ND |
| HIPHOP-04 / HOLD | [Tom 2.0 — BenJamin Banger](https://freemusicarchive.org/music/BenJamin_Banger/single/tom-20mp3) | CC BY-ND 4.0 | 3:11 | Hip-Hop, Rap(그 외 Electronic, Drum & Bass 등) | FMA `No`, 2020-10-07 공개 | ND |
| HIPHOP-05 / HOLD | [I Used to Love Hip-Hop — Audiobinger](https://freemusicarchive.org/music/Audiobinger/quarantine-beats-vol-1/i-used-to-love-hip-hop) | CC BY-NC 4.0 | 4:02 | Hip-Hop, Alternative Hip-Hop, Hip-Hop Beats(그 외 Soul-RnB) | FMA `No`, 2020-12-23 공개 | NC |
| HIPHOP-06 / HOLD | [Crying Into The Phone — Pumpupthemind](https://freemusicarchive.org/music/pumpupthemind/single/crying-into-the-phone/) | CC BY-NC-ND 4.0 | 1:24 | Hip-Hop, Hip-Hop Beats | FMA `No`, 2026-11-24 공개 | NC·ND. 출처 문구 전체는 미확인 |

조사한 범위: FMA의 힙합 검색과 Hip-Hop Beats 첫 페이지, 공유마당 힙합 검색. 공유마당 검색 요약에 나온 힙합 설명 곡은 주로 NC 또는 NC-ND였지만 상세 페이지는 열지 않았다.

## RNB_SOUL

| ID / 상태 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 장르 근거 | AI 근거 | 비고와 수동 확인 |
| --- | --- | --- | --- | --- | --- | --- |
| RNB_SOUL-01 / METADATA_CONFIRMED | [This Land — Pierce Murphy](https://freemusicarchive.org/music/Pierce_Murphy/the-joke-isnt-funny-but-it-goes-like-this/this-land) | CC BY 4.0 | 2:22 | Soul-RnB(그 외 Blues, Jazz, Singer-Songwriter) | FMA `No`, 2022-02-12 공개 | 여러 장르 표기와 원곡 여부 확인 |
| RNB_SOUL-02 / METADATA_CONFIRMED | [Soul Syrup — Ketsa](https://freemusicarchive.org/music/Ketsa/cc-by-free-to-use-for-anything/soul-syrup/) | CC BY 4.0 | 2:58 | Soul-RnB, Hip-Hop Beats | FMA `No`, 2025-03-23 공개 | 출처 문구: `Free to use in all projects WITH attribution.` 연주곡 |
| RNB_SOUL-03 / METADATA_CONFIRMED | [Neo Soul — Mr Smith](https://freemusicarchive.org/music/mr-smith/a-new-roar/neo-soul/) | CC BY 4.0 | 2:36 | Soul-RnB, Soundtrack | FMA `No`, 2024-02-25 공개 | 연주곡 |
| RNB_SOUL-04 / METADATA_CONFIRMED | [You can't deny — E_SoX feat. Coruscate](https://ccmixter.org/files/E_SoX/35762) | CC BY 3.0 | 3:23 | `soul`, `funk` 태그 | AI 표시 없음, 2012-02-18 등록. 미확인 | 리믹스이며 원본은 두 단계로 확인했다. ① 곡 페이지(35762)의 원본 목록에는 [Coruscate 35352](https://ccmixter.org/files/Coruscate/35352)만 있다. 설명의 `The Duckett-Version will follow.`에는 링크가 없다. ② 35352 페이지의 원본 목록에 [duckett 12824](https://ccmixter.org/files/duckett/12824)가 있다. 12824 페이지에는 원본 목록이 없고, 35352가 이 곡을 사용했다고 나온다. 35352와 12824 페이지의 라이선스는 모두 CC BY 3.0. 표시되지 않은 샘플 확인. RNB_SOUL-05와 함께 쓸 수 없음 |
| RNB_SOUL-05 / HOLD | [Slow Cooked Love — ScOmBer feat. coruscate](https://ccmixter.org/files/scomber/70631) | CC BY 4.0 | 2:58 | `r_n_b` 태그 | AI 표시 없음, 2026-02-22 등록. 미확인 | 원본 [50114](https://ccmixter.org/files/Coruscate/50114)는 CC BY 3.0, [70052](https://ccmixter.org/files/Coruscate/70052)는 CC BY 4.0. 70052에 쓰인 Clara Efrona와 MWIC 샘플, 퍼블릭 도메인 효과음의 출처와 권리는 미확인 |

- E_SoX의 다른 버전 [You can't deny (Duckett's vox)](https://ccmixter.org/files/E_SoX/35772)는 CC BY-NC 3.0이고 `soul`이나 `r_n_b` 태그가 없어 후보로 세지 않았다.
- Stefan Kartenberg의 `Monumental Respect`는 검색 2회와 [아티스트 페이지](https://ccmixter.org/people/JeffSpeed68) 첫 화면(1,333건 중 12건)에서 찾지 못했다. 곡 페이지를 열지 못했으므로 제목, 라이선스, 장르, 샘플 모두 **미확인**이며 후보로 세지 않았다. 같은 화면의 다른 곡에는 `ai_generated` 태그가 있어, 이 곡을 찾더라도 AI 생성 여부를 확인해야 한다.
- NSUAI-54에서 R&B/Soul 후보 3곡의 공식 다운로드가 HTTP 403으로 실패했다. 이번에는 다운로드를 시험하지 않았으므로 취득할 수 있는지는 미확인이다.

## JAZZ

| ID / 상태 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 장르 근거 | AI 근거 | 비고와 수동 확인 |
| --- | --- | --- | --- | --- | --- | --- |
| JAZZ-01 / METADATA_CONFIRMED | [Orbiting A Distant Planet — Quantum Jazz](https://freemusicarchive.org/music/Quantum_Jazz/End_of_Line/07_-_Quantum_Jazz_-_Orbiting_A_Distant_Planet/) | CC BY-SA 3.0 | 4:28 | Jazz | FMA `No`, 2012-05-09 공개 | **변경본을 배포하면 동일조건변경허락 적용.** 구성원 확인 |
| JAZZ-02 / HOLD | [Convergence — United States Air Force Band, Airmen of Note](https://commons.wikimedia.org/wiki/File:Convergence_-_Airmen_of_Note_-_United_States_Air_Force_Band.mp3) | 미국 연방정부 저작물 퍼블릭 도메인 표시 | 6:07 | 재즈·빅밴드 분류 | AI 언급 미확인, 2012년 | 작곡 Jeff Martin. 미국 밖의 권리, 작곡 권리, 원 출처(music.af.mil)를 확인하지 못함 |
| JAZZ-03 / HOLD | [13. Sarabande_ 사라방드_medium swing — 저작(권)자 한국저작권위원회](https://gongu.copyright.or.kr/gongu/wrt/wrt/view.do?wrtSn=13159042&menuNo=200020) | CC BY 4.0 | 2:03 | `Jazz`, `medium swing` 키워드 | AI 언급 없음, 2018-10-10 창작. 미확인 | 연주자 미확인. 공동저작자 주식회사 유앤피플, 기여자 김민기·김중희. 헨델 곡의 편곡 |
| JAZZ-04 / HOLD | [The Unfurrowed Field — Fergus McCreadie](https://commons.wikimedia.org/wiki/File:Fergus_McCreadie_–_The_Unfurrowed_Field.opus) | CC BY 3.0 표시 | 8:36 | Commons 재즈 분류 | AI 언급 미확인, 2022-09-22 | Commons에서 라이선스를 아직 검토하지 않음. YouTube 원 출처는 열지 않음. 저작자 표시는 Edition Records / E2 Music이며 연주자 목록 미확인 |
| JAZZ-05 / HOLD | [Up in the Clouds — Musical Meanderings](https://freemusicarchive.org/music/musical-meanderings/acoustic-tinkering/up-in-the-clouds/) | CC BY-NC 4.0 | 2:36 | Jazz, Experimental | FMA `No`, 2026-11-22 공개 | NC. 연주자는 Tracy Coles와 Julian Overall |
| JAZZ-06 / HOLD | [Stay Here a litte Longer — Hamidreza Ghorbani](https://freemusicarchive.org/music/hamidreza-ghorbani/single/hamidreza-ghorbani-stay-here-a-litte-longer/) | CC BY-NC-SA 4.0 | 5:03 | Jazz, Modern Jazz(그 외 Pop) | FMA `No`, 2026-11-22 공개 | NC·SA. 제목의 `litte`는 페이지 표기 그대로. 출처 문구 전체는 미확인 |
| JAZZ-X1 / EXCLUDED | [Garden Blossoms — Ignacio Tapia Carmagnani](https://freemusicarchive.org/music/ignacio-tapia-carmagnani/summer-is-on-its-way/garden-blossoms/) | CC BY 4.0 | 2:59 | Jazz, Ambient, Modern Jazz | **FMA `Yes`: 곡의 전부 또는 일부를 AI로 생성**, 2026-11-19 공개 | AI 생성 표시로 제외 |

조사한 범위: FMA Jazz 첫 페이지와 검색 3회, 공유마당 재즈 검색과 인기 목록 일부, Commons 재즈 음원 분류의 첫 200개 파일명. Ketsa의 CC BY 재즈곡은 검색 결과에 있었지만, Ketsa가 RNB_SOUL 후보이므로 같은 아티스트를 피하려고 후보에 넣지 않았다.

## ELECTRONIC

| ID / 상태 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 장르 근거 | AI 근거 | 비고와 수동 확인 |
| --- | --- | --- | --- | --- | --- | --- |
| ELECTRONIC-01 / METADATA_CONFIRMED | [Night Owl — Broke For Free](https://freemusicarchive.org/music/Broke_For_Free/Directionless_EP/Broke_For_Free_-_Directionless_EP_-_01_Night_Owl/) | CC BY 3.0(버전은 링크로 확인) | 3:14 | Electronic, Minimal Electronic | FMA `No`, 2011-01-18 공개 | 샘플 확인 |
| ELECTRONIC-02 / METADATA_CONFIRMED | [Atrusion Fusion — Synapsis](https://freemusicarchive.org/music/Synapsis/Armageddon/Atrusion_Fusion/) | CC BY 4.0(버전은 링크로 확인) | 4:32 | Electronic, Techno, Bigbeat | FMA `No`, 2015-12-04 공개 | 샘플과 같은 이름의 아티스트 확인 |
| ELECTRONIC-03 / METADATA_CONFIRMED | [tech — voide](https://freemusicarchive.org/music/voide/betonholle/tech-2) | CC BY 4.0 | 2:50 | Electronic, House(그 외 hiphop) | FMA `No`, 2024-04-04 공개 | 연주곡. 샘플 확인 |
| ELECTRONIC-04 / HOLD | [BLACK BOX - Legendary — 저작자 이지빈](https://gongu.copyright.or.kr/gongu/wrt/wrt/view.do?wrtSn=13288300&menuNo=200020) | CC BY 4.0 | 2:58 | `일렉트로닉`, `퓨처베이스` 등 키워드 | AI 언급 없음, 2021-09-01 창작. 미확인 | 실연자 미확인. 출처표기가 필요하다는 안내 있음 |

## ACOUSTIC

| ID / 상태 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 장르 근거 | AI 근거 | 비고와 수동 확인 |
| --- | --- | --- | --- | --- | --- | --- |
| ACOUSTIC-01 / HOLD | [Tick Tock (Instrumental Version) — Josh Woodward](https://freemusicarchive.org/music/Josh_Woodward/The_Beautiful_Machine/JoshWoodward-TickTock-NoVox/) | CC BY 4.0(버전은 링크로 확인) | 3:09 | Folk, Singer-Songwriter(그 외 Pop). `Acoustic` 표기는 없음 | FMA `No`, 2014-07-25 공개 | 어쿠스틱 근거가 없고, 제목의 `Instrumental Version`과 페이지의 `Instrumental No`가 서로 다르므로 HOLD |
| ACOUSTIC-02 / HOLD | [봄여름가을겨울 — 저작자 김욱](https://gongu.copyright.or.kr/gongu/wrt/wrt/view.do?wrtSn=13048742&menuNo=200020) | CC BY 4.0 | 2:06 | `어쿠스틱`, `키보드` 키워드. 포크 근거 없음 | AI 언급 없음, 2016-06 창작. 미확인 | 실연자와 acoustic folk 여부 미확인 |
| ACOUSTIC-03 / HOLD | [Joker — 저작자 오정석](https://gongu.copyright.or.kr/gongu/wrt/wrt/view.do?wrtSn=13243516&menuNo=200020) | CC BY 4.0 | 2:17 | 설명에 어쿠스틱 기타 솔로. 분류는 `기타 음악`, 포크 근거 없음 | AI 언급 없음, 2019-10-21 창작. 미확인 | 실연자와 acoustic folk 여부 미확인 |
| ACOUSTIC-04 / HOLD | [Country Stomp — Serjilio](https://freemusicarchive.org/music/serjilio/single/country-stomp/) | CC BY-NC-ND 4.0 | 3:00 | Country, Folk, Acoustic | FMA `No`, 2026-11-17 공개 | NC·ND |
| ACOUSTIC-05 / HOLD | [Calming Guitar Corporate — BoDleasons](https://freemusicarchive.org/music/bodleasons/corporate-uplifting-music/calming-guitar-corporate/) | CC BY-NC-ND 4.0 | 2:39 | Pop, Acoustic | FMA `No`, 2026-11-25 공개 | NC·ND. 출처 문구 전체는 미확인 |

조사한 범위: FMA 포크 검색 3회와 Acoustic 첫 페이지, 공유마당 어쿠스틱 검색. FMA Acoustic 첫 페이지 20곡 중 15곡은 Calibration 아티스트인 Matthew C. Wright의 곡이라 쓸 수 없다.

## CLASSICAL

| ID / 상태 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 장르 근거 | AI 근거 | 비고와 수동 확인 |
| --- | --- | --- | --- | --- | --- | --- |
| CLASSICAL-01 / METADATA_CONFIRMED | [THE PRESSURE OF REVELATION (solo piano, dark, moody) — Soularflair](https://freemusicarchive.org/music/Soularflair/cc-by-free-to-use-for-anything-1/the-pressure-of-revelation-solo-piano-dark-moody) | CC BY 4.0 | 3:05 | Classical, Piano | FMA `No`, 2025-05-10 공개 | 출처 문구: `Music by Soularflair (The Pressure Of Revelation).` 사용하면 알려 달라는 요청이 있음(연락하지 않음) |
| CLASSICAL-02 / METADATA_CONFIRMED | [Aria(앨범 The Open Goldberg Variations) — Kimiko Ishizaka](https://freemusicarchive.org/music/Kimiko_Ishizaka/The_Open_Goldberg_Variations/KIMIKO_ISHIZAKA_-_Goldberg_Variations_BWV_988_-_01_-_Aria__44k-24b) | CC0 1.0 | 4:59 | FMA의 장르 항목 `Classical` | FMA `No`, 2012-05-29 공개 | 장르와 CC0의 근거는 모두 이 FMA 곡 페이지다. [공식 프로젝트 페이지](https://opengoldbergvariations.org/)에는 연주자가 피아니스트 Kimiko Ishizaka이고 `free of copyright (all uses allowed)`라고 나오지만 장르와 CC0 표기는 없다. [Commons 사본](https://commons.wikimedia.org/wiki/File:Kimiko_Ishizaka_-_J.S._Bach-_-Open-_Goldberg_Variations,_BWV_988_(Piano)_-_01_Aria.mp3)은 다른 사람이 올린 것이며 CC0 표기는 있지만 장르는 없다. FMA의 `Instrumental No`는 피아노 연주라는 설명과 맞지 않아 확인 필요. Kimiko Douglass-Ishizaka라는 표기도 확인 |
| CLASSICAL-03 / HOLD | [Piano Sonata No. 14 in C Minor, K. 457 — La Pianista](https://commons.wikimedia.org/wiki/File:Mozart_-_Piano_Sonata_No._14.ogg) | Commons `Performance` 항목의 연주 CC0 1.0, 작곡은 퍼블릭 도메인 표시 | 4:14 | 작품 시기 항목의 `Classical period (First Viennese School)`. 음원 장르 항목은 없음 | AI 언급 미확인, 2010-06-09 녹음 | 출처는 업로더의 `Own work`. 일반적인 가명뿐이라 신원과 아티스트 중복을 확인할 수 없고, 어떤 악장인지도 나와 있지 않아 HOLD |
| CLASSICAL-04 / HOLD | [Klavierstücke, op. 118, II. Intermezzo — 연주자 미확인(Musopen)](https://commons.wikimedia.org/wiki/File:Johannes_Brahms_-_klavierstucke,_op._118_-_ii._intermezzo.ogg) | 작곡·녹음 퍼블릭 도메인 표시 | 5:28 | Commons 피아노 클래식 분류 | AI 언급 미확인, 2008-01-23 등록 | 연주자 미확인. Musopen 원본 페이지를 열지 않음. 문서에 쓸 때 Musopen을 표기해 달라는 요청이 있음 |
| CLASSICAL-X1 / EXCLUDED | [Piano Songs — Alex Morgan](https://freemusicarchive.org/music/alex-morgan/sad-emotional-solos/piano-songs/) | CC BY 4.0 | 2:37 | Classical, Composed Music, Piano | **FMA `Yes`: 곡의 전부 또는 일부를 AI로 생성**, 2026-10-01 공개 | AI 생성 표시로 제외. 같은 아티스트의 다른 곡도 후보에 넣지 않음(각 곡의 AI 표시는 미확인) |

## TROT

| ID / 상태 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 장르 근거 | AI 근거 | 비고와 수동 확인 |
| --- | --- | --- | --- | --- | --- | --- |
| TROT-01 / HOLD | [오빠는 풍각쟁이 — 박향림](https://commons.wikimedia.org/wiki/File:Park_Hyang-rim_-_Oppaneun_punggakjaeng-i.ogg) | 한국·일본 퍼블릭 도메인 표시, 미국 PD-1996 표시 | 2:52 | 설명의 트로트 표기와 `Trot (music)` 분류 | AI 언급 미확인, 1938년 Columbia Records 녹음 | 미국 표시에는 **녹음물에 쓰면 안 된다는 주의**가 있다. 녹음, 작곡(김송규), 작사(박영호)의 권리와 원본 출처를 확인해야 한다. 1938년 녹음의 음질 때문에 분포가 달라질 수 있다 |

조사한 범위: 한국어·영어 웹 검색, 공유마당 트로트 검색, 인기 음악 목록의 장르 필터, [이용 안내 페이지](https://gongu.copyright.or.kr/gongu/main/contents.do?menuNo=200023). 열어 본 공유마당 장르 필터에는 트로트가 없었다. 웹 검색 결과에는 Suno 생성 음악 목록도 있었지만 AI 생성 음원이므로 쓰지 않았다. 재사용 권리를 확인한 트로트 녹음은 찾지 못했다.

## 조회하지 못했거나 쓸 수 없던 페이지

| 대상 | 결과와 처리 |
| --- | --- |
| [FMA 회원 믹스](https://freemusicarchive.org/member/Alpha_Hydrae/Awesome_CC-By_CC0_and_PD_music) | 로그인 화면만 표시됨. 로그인하지 않음 |
| [FMA Classical 목록 2쪽](https://freemusicarchive.org/genre/Classical?sort=interest&d=0&pageSize=200&page=2) | 조회 결과에 곡 목록이 없어 쓰지 않음 |
| [ccMixter Stefan Kartenberg](https://ccmixter.org/people/JeffSpeed68) | 열렸지만 `Monumental Respect`를 찾지 못함 |
| [공유마당 이용방법](https://gongu.copyright.or.kr/gongu/wrt/wrt/view.do?wrtSn=11217546&menuNo=200020) | 열렸지만 `기증저작물 자유이용` 조건이 없음 |
| `music.kimiko-piano.com`의 Open Goldberg 앨범 페이지 | 주소를 추정해 한 번 요청했으나 연결이 거부됨(`ECONNREFUSED`). 다시 요청하지 않았고 근거로 쓰지 않음 |

이번 조사에서 연 페이지 중 HTTP 403, robots, CAPTCHA 차단으로 보고된 것은 없었다. 검색 결과의 Wikiwand 페이지 1개와 공유마당 페이지 2개(13048808, 13048742)에는 AI 도구에 지시하는 듯한 문구가 있다고 조회 도구가 알렸다. 페이지 내용은 자료로만 다루고 그 지시는 따르지 않았다.

## 다음 단계

1. 부족한 14곡을 찾고, HOLD 곡의 부족한 근거를 확인한다. 30곡을 채우지 못하면 사용자와 다음 방안을 정한다. 조건을 임의로 바꾸지 않는다.
2. 사람이 각 원문, 아티스트 별칭, 참여자, 리믹스·샘플, AI 생성 근거를 검토하고 기록한다.
3. 별도 승인을 받은 뒤 음원을 취득하고, 60초 이상인지와 파일 SHA-256 중복을 확인한다.
4. cosine을 계산하기 전에 30곡 manifest를 확정한다.
5. **3단계 검토 항목(미결정):** 블라인드 청취 중에는 곡과 아티스트를 알 수 없게 하면서도 CC 출처표기를 지킬 방법을 정해야 한다. 평가가 끝난 뒤 표기하는 방식도 검토할 수 있지만 아직 정한 것은 없다.

---

## v2 후보 조사

이 절은 [사전 등록 v2](PREREGISTRATION_V2.md)를 위해 추가했다. **위의 수치와 상태는 이전 1단계 조사 기록이다.** 기록은 고치지 않았으며, 달라진 내용은 이 절에 적었다.

- **기본 27곡은 메타데이터를 기준으로 센 수다.** 1단계의 `METADATA_CONFIRMED` 기준을 썼으며 취득하거나 확정한 곡 수가 아니다.
- 확인하지 못한 항목이 하나라도 있으면 HOLD로 보는 엄격한 기준에서는 **최종 확정된 곡이 0곡이다.** 취득한 음원도 0곡이다.
- 접속일은 2026-11-30이다. 웹 조회 도구가 요약한 HTML 페이지를 읽었으며 원문 HTML은 직접 확인하지 않았다. 음원 다운로드·재생·스트리밍, 로그인, 결제, 연락은 하지 않았다.
- **목록 주소에 대한 주의:** 첫 번째 추가 조사에서는 링크를 따라가지 않고 일부 ccMixter·FMA 목록 주소를 직접 만들어 조회했다. 이렇게 찾은 곡은 **사람이 공식 페이지에서 다시 확인해야 한다.** 두 번째 추가 조사에서는 검색 결과, 이미 조회한 주소, 페이지에 표시된 링크만 사용했다.

### 1단계 후보에서 달라진 점

- 1단계의 `METADATA_CONFIRMED` 17곡을 모두 다시 조회했다. 라이선스와 길이는 1단계 기록과 같았다.
- **POP-02 정정: `Coming Home`(Atch)은 EXCLUDED다.** [Hotham의 공식 FMA 프로필](https://freemusicarchive.org/music/hotham/)에 `You can find more music under my main artist account - Atch.`라고 나온다. Hotham은 Calibration 곡 `Get Free`의 아티스트다. 이름만 비교해서는 이 중복을 찾을 수 없다.
- Ketsa의 곡은 한 곡만 쓸 수 있다. JAZZ에서 쓰므로 RNB_SOUL-02 `Soul Syrup`은 쓰지 않는다.
- RNB_SOUL-04를 쓰므로 Coruscate가 참여한 RNB_SOUL-05는 쓸 수 없다.
- 1단계의 HOLD 곡은 기본 27곡에 넣지 않았다.
- BALLAD-02의 이용 조건은 [공유마당 기증저작물 안내](https://gongu.copyright.or.kr/gongu/main/contents.do?menuNo=200092)에서 확인했다. 저작물명, 저작자, 출처, 이용 조건을 표시하면 자유롭게 이용할 수 있다고 한다. 실연자와 장르 근거가 없어 **HOLD를 유지한다.**
- 다시 확인한 공유마당 페이지 5개에는 실연자 항목이 없었다.

### 기본 27곡

새 곡은 12곡, 1단계에서 유지한 곡은 15곡이다. ccMixter 곡은 새 곡 9곡과 RNB_SOUL-04를 합해 **10곡**이다.

| 장르 | 1단계에서 유지한 곡 | 새 곡 |
| --- | --- | --- |
| POP | POP-01 | Made It Through, Sunshine |
| BALLAD | 없음 | Neighborhood Girl, Hard Wired, No Need To Worry |
| ROCK | ROCK-01, ROCK-02, ROCK-03 | 없음 |
| HIPHOP | HIPHOP-01, HIPHOP-02 | M.U.S.T.A.N.G Beats |
| RNB_SOUL | RNB_SOUL-01, RNB_SOUL-03, RNB_SOUL-04(ccMixter) | 없음 |
| JAZZ | JAZZ-01 | Jazz For The Soul, Roman Song |
| ELECTRONIC | ELECTRONIC-01, ELECTRONIC-02, ELECTRONIC-03 | 없음 |
| ACOUSTIC | 없음 | Cherubs, Riding at the Calgary Stampede, Now We're Talkin' |
| CLASSICAL | CLASSICAL-01, CLASSICAL-02 | Ave Maria for symphonic orchestra |
| TROT | 없음(v2 범위에서 제외) | 없음 |

유지한 15곡의 근거는 위의 1단계 표에 있다. HIPHOP-02는 2026-11-24에 공개됐으므로 AI 생성 여부와 샘플을 반드시 확인해야 한다.

#### 새 곡의 근거

ccMixter에는 AI 사용 여부를 표시하는 항목이 없다. **AI 태그가 없어도 AI를 쓰지 않았다는 증거는 아니다.** 표시되지 않은 샘플과 가사의 권리도 확인하지 못했다. FMA의 AI `No`도 근거일 뿐 증명은 아니다. 표의 `최상위 원본`은 해당 페이지에 다른 원본이 나오지 않는다는 뜻이며, 권리를 모두 확인했다는 뜻은 아니다.

| 장르 | 제목 — 아티스트 / 공식 출처 | 라이선스 | 길이 | 날짜 | 원본과 확인할 내용 |
| --- | --- | --- | --- | --- | --- |
| POP | [Made It Through — Pamela Yuen](https://freemusicarchive.org/music/pamela-yuen/multigenre-pop-vibes/made-it-through/) | CC BY 4.0 | 2:58 | 2026-11-30 공개 | FMA AI `No` |
| POP | [Sunshine (feat Andres Franco) — Funnywico](https://ccmixter.org/files/Funnywico/45681) | CC BY 3.0 | 4:44 | 2014-04-12 등록 | 최상위 원본 [42385](https://ccmixter.org/files/andrewfranco/42385): CC BY 3.0 |
| BALLAD | [Neighborhood Girl — Stefan Kartenberg feat. Steven M Bryant](https://ccmixter.org/files/JeffSpeed68/55439) | CC BY 3.0 | 4:09 | 2017-01-22 | 최상위 원본 [55417](https://ccmixter.org/files/stevieb357/55417): CC BY 3.0. 작사자 표시가 없음. 등록자의 다른 곡에 `ai_generated` 태그가 있음 |
| BALLAD | [Hard Wired — Kara Square feat. Mr_Yesterday](https://ccmixter.org/files/mindmapthat/55889) | CC BY 3.0 | 3:08 | 2017-04-22 | 최상위 원본 [55157](https://ccmixter.org/files/Mr_Yesterday/55157): CC BY 3.0. 멜로디는 원본의 MIDI 파일에서 가져옴. march와 orchestral 태그도 있음 |
| BALLAD | [No Need To Worry (ft jaspertine) — Ivan Chew](https://ccmixter.org/files/ramblinglibrarian/54517) | CC BY 3.0 | 3:29 | 2016-08-22 | 최상위 원본 [53086](https://ccmixter.org/files/jaspertine/53086), [53676](https://ccmixter.org/files/jaspertine/53676): 모두 CC BY 3.0 |
| HIPHOP | [M.U.S.T.A.N.G Beats — Gabriel Shellington feat. Ms. Vybe](https://ccmixter.org/files/gabriel_shelligton/71068) | `Attribution` 표시, CC BY 2.5 링크 | 2:20 | 2026-08-04 | `Made on BandLab` 표시. 최상위 원본 [3301](https://ccmixter.org/files/kendra/3301)도 `Attribution`으로 표시되고 CC BY 2.5로 연결됨 |
| JAZZ | [Jazz For The Soul — Ketsa](https://freemusicarchive.org/music/Ketsa/cc-by-free-to-use-for-anything/jazz-for-the-soul) | CC BY 4.0 | 3:44 | 2025-04-01 | Jazz, Jazz: Vocal, Hip-Hop Beats. FMA AI `No` |
| JAZZ | [Roman Song — Martijn de Boer (NiGiD) feat. mwic](https://ccmixter.org/files/NiGiD/70943) | CC BY 3.0 | 6:38 | 2026-06-13 | 최상위 원본 [61255](https://ccmixter.org/files/mwic/61255): CC BY 3.0 |
| ACOUSTIC | [Cherubs — Josh Woodward](https://www.joshwoodward.com/song/Cherubs) | CC BY 4.0 | 4:16 | 2010-11-14 공개 | Acoustic과 Folk 외에 Rock, Electric, Pop, Drums 태그도 있음. AI 관련 문구와 참여자 정보가 표시되지 않음 |
| ACOUSTIC | [Riding at the Calgary Stampede — Whitewolf](https://ccmixter.org/files/Whitewolf225/60188) | CC BY 3.0 | 3:52 | 2019-08-14 | folk, acoustic, country 태그와 함께 sample, loops 태그도 있지만 원본 목록이 없음 |
| ACOUSTIC | [Now We're Talkin' — Jeris (VJ_Memes) feat. lrockhq](https://ccmixter.org/files/VJ_Memes/50337) | CC BY 3.0 | 4:25 | 2015-05-30 | 최상위 원본 [50284](https://ccmixter.org/files/lrockhq/50284): CC BY 3.0. 연주자 이름이 없음 |
| CLASSICAL | [Ave Maria for symphonic orchestra — digicoustical feat. Emiliyan Stankov](https://ccmixter.org/files/digicoustical/55273) | CC BY 3.0 | 4:50 | 2016-12-21 | 최상위 원본 [22593](https://ccmixter.org/files/iestankov/22593): CC BY 3.0. 실제 악기인지 가상 악기인지, 편곡과 가사의 권리가 어떤지 미확인 |

### 대체 후보 5곡(모두 HOLD)

5곡 모두 ccMixter가 아닌 곳에 있으며 **다운로드는 시험하지 않았다.** [정해진 대체 규칙](PREREGISTRATION_V2.md#대체-규칙)에 따라서만 쓸 수 있다.

| 장르 / 기존 곡 | 대체 후보 / 공식 출처 | 라이선스·길이·날짜 | 장르와 AI 표시 | HOLD 해제 전에 확인할 내용 |
| --- | --- | --- | --- | --- |
| POP / Sunshine | [My Vintage Christmas — legacyAlli](https://freemusicarchive.org/music/legacyalli/holiday-royalty-free-by-legacyalli/my-vintage-christmas/) | CC BY 4.0, 2:30, 2026-11-28 | Pop, Holiday, Instrumental. AI `No` | 별칭, AI, 편곡, 샘플 |
| HIPHOP / M.U.S.T.A.N.G Beats | [Chernobyl Instrumental — Kontext(KNTXT, John Dope)](https://mckontext.bandcamp.com/track/chernobyl-instrumental) | CC BY 4.0, 5:09(앨범 페이지 기준), 2024-07-29(앨범) | `hip-hop/rap` 태그 | 샘플과 AI. `name your price`이므로 0원으로 받을 수 있는지도 확인. **결제가 필요하면 제외** |
| RNB_SOUL / You can't deny | [3:51 — A. Cooper](https://freemusicarchive.org/music/a-cooper/1111/351-1/) | CC BY 4.0, 3:50. 날짜는 곡 페이지 2026-11-14, 앨범 2023-09-01로 서로 다름 | Soul-RnB, Electronic. AI `No` | 앨범 제목에 나오는 `Anthony Cooper`와의 관계, 샘플, AI |
| JAZZ / Roman Song | [Everyone — Loyalty Freak Music](https://freemusicarchive.org/music/Loyalty_Freak_Music/TO_CHILL_AND_STAY_AWAKE/Loyalty_Freak_Music_-_TO_CHILL_AND_STAY_AWAKE_-_02_Everyone/) | CC0 1.0, 4:49, 2017-09-23 | Jazz, Electronic, Alternative Hip-Hop, Hip-Hop Beats. AI `No` | 장르, 별칭, 샘플, AI. 소개에 본명이나 별칭이 없음 |
| CLASSICAL / Ave Maria | [Chopin, Fantaisie-Impromptu Op. 66 — Dario Fernandez Torre](https://commons.wikimedia.org/wiki/File:Chopin_-_Fantasie_Impromptu_Op._66_played_by_Dario_Fernandez_Torre.oga) | CC BY-SA 3.0(GFDL, Free Art License도 제공), 4:34, 2008 | 업로더 DFT가 `own work`로 표시. AI 표시 없음 | 연주자와 업로더가 같은 사람인지, 표시되지 않은 작곡 권리, AI |

BALLAD 3곡과 ACOUSTIC의 ccMixter 2곡에는 **대체 후보가 없다.**

### 쓰지 않은 주요 후보

| 후보 | 상태 | 이유 |
| --- | --- | --- |
| Old Souls, Do You Remember, Circus Act — JMHBM / Beat Mekanik | EXCLUDED | Calibration 아티스트 |
| November Lullaby, Once More — Matthew C. Wright | EXCLUDED | Calibration 아티스트 |
| The Parting Glass(ccMixter 57922) | EXCLUDED | 원본 중 하나가 Calibration 아티스트 Aussens@iter의 곡 |
| Death Of A Music Box(ccMixter 58522) — Aussens@iter | EXCLUDED | Calibration 아티스트 |
| peaceful piano ballad — snoozy beats | HOLD | CC BY 4.0. 제목과 출처 문구에만 `ballad`가 있고 창작자의 신원을 알 수 없음 |
| Andante — Philadelphia String Quartet | HOLD | CC BY-SA 4.0. 작곡가 Gustavo Becerra-Schmidt는 2010년에 사망했고 작곡 권리는 미확인 |
| Valse jazz (exemple) — Commons | HOLD | CC BY-SA 4.0. 연주자 이름이 없음 |
| Soundimage | HOLD | CC BY 4.0에 제한을 추가한 자체 라이선스 |
| Preludes — Chris Zabriskie | HOLD | CC BY 4.0. 읽은 페이지에 장르가 없음 |

정해진 대체 후보 5곡에 들지 않은 예비 정보도 있다. 이 곡들로 **자동 대체할 수 없다.**

- `Sunglasses`(Loyalty Freak Music, CC0, Hip-Hop): `Everyone`과 아티스트가 같아 둘을 함께 쓸 수 없다.
- Ivan Ilic의 하이든 녹음(Commons, CC BY 3.0): 다른 사람이 IMSLP에서 가져와 올렸다. **중복 검사는 하지 않았다.**

### v2 중복 확인

Main이 검증 도구의 함수로 **제목과 아티스트 이름**을 비교했다. 아티스트에는 이 절에 적은 별칭과 참여자도 포함했다. 아래 결과만으로 중복이 없다고 확정할 수는 없다.

| 비교한 대상 | 중복 |
| --- | ---: |
| 기본 27곡과 Calibration·NSUAI-54 | 0건 |
| 기본 27곡 사이의 아티스트 | 0건 |
| 대체 후보 5곡과 Calibration·NSUAI-54 | 0건 |
| 대체 후보 5곡과 기본 27곡의 아티스트 | 0건 |
| 대체 후보 5곡 사이 | 0건 |

**추가 조사에서 비교하지 않은 항목:** 공급자 ID, ISRC, 파일 해시, 알려지지 않은 별칭. POP-02처럼 이름만으로는 찾을 수 없는 중복이 있으므로 사람이 확인해야 한다.

### ccMixter 다운로드와 이용 권리

- NSUAI-54에서 ccMixter의 `You can't deny`, `Slow Cooked Love`, `Monumental Respect`를 자동으로 받으려 했지만 **3건 모두 HTTP 403**으로 실패했다. incompetech 요청 2건은 성공했다.
- 이번에는 다운로드를 시험하지 않았다. **ccMixter에서 실제로 받을 수 있는지와 모든 권리는 아직 확인하지 않았다.**
- ccMixter 곡을 하나도 쓸 수 없으면, 대체 후보 5곡이 모두 검토를 통과해도 최대 22곡(17 + 5)이다. 이때 BALLAD는 0곡, ACOUSTIC은 1곡이다.
- CC BY, CC BY-SA, CC0는 폭넓은 이용을 허용한다. 하지만 연구, AI 분석, 청취 평가에 대한 **곡별 안내는 확인하지 못했다.** 다른 사람의 권리와 사이트 약관도 따로 확인해야 한다. 이 내용은 법률 자문이 아니다.

### 트로트 조사

`트로트`, `뽕짝`, `신민요`, `Korean trot`, `ppongjjak`, `Creative Commons` 등을 한국어와 영어로 검색했다. **사용할 수 있는 트로트 녹음은 0곡이었다.** 모든 사이트를 조사한 것은 아니므로 쓸 수 있는 곡이 없다는 증거는 아니다.

| 대상 | 확인한 결과 |
| --- | --- |
| 공유마당 | `트로트`와 `뽕짝` 검색 결과는 각각 0건 |
| 공공누리 음원 목록 | 일부만 읽음. 트로트 곡과 트로트 장르 필터를 찾지 못함. 지방자치단체 노래 4곡은 장르 표시가 없어 트로트로 세지 않음: 보은 대추송(1유형, 악보 PDF만 있음), 인천찬가(2유형), 산청아리랑(3유형), 김포시노래(4유형) |
| data.go.kr의 ARKO 유성기음반 데이터 | 메타데이터만 있음. 읽은 페이지에 트로트 표시가 없음 |
| 국립국악원, 국악방송 | 읽은 페이지에서 트로트를 찾지 못함. 신민요와 국악은 트로트로 세지 않음 |
| Jamendo | 도움말 페이지가 HTTP 403을 반환해 약관을 확인하지 못함. 다시 요청하지 않음 |
| Pixabay | 한국 음악을 두 번 검색해 각각 첫 페이지만 확인했고 트로트를 찾지 못함. CC가 아닌 자체 라이선스를 사용함 |
| Internet Archive, Bandcamp, SoundCloud, Freesound, OpenGameArt, 독립 아티스트 | 웹 검색에서 쓸 수 있는 곡을 찾지 못함. 각 사이트의 자체 검색은 사용하지 않음 |
| 연구용 데이터셋 | 웹 검색에서 트로트 연구용 데이터셋을 찾지 못함 |
| [YouTube `[아판뮤직] 구로역 콜라텍`](https://www.youtube.com/watch?v=ez7ZI9mw30I) | **HOLD, 후보 수에서 제외.** 제목에 `트로트 무료배경음악`이 있지만 설명을 읽지 못함. 라이선스, 권리자, 길이, AI 사용 여부, 공식 다운로드는 미확인 |

Wikimedia Commons의 `Trot (music)` 분류에는 음원이 3개 있다. **권리 문제가 해결되지 않아 모두 HOLD다.**

| 곡 | 권리 문제 |
| --- | --- |
| 오빠는 풍각쟁이(1938, 박향림) | 녹음물에 쓰면 안 되는 미국 권리 태그가 붙어 있음 |
| 전화일기(1938, 박향림) | 미국에서는 퍼블릭 도메인이 아닐 수 있다는 안내가 있음 |
| 사의 찬미(1926) | 미국 녹음물의 100년 보호기간과 CC BY-SA가 함께 표시됨. 한국어 장르 표기는 `유행창가` |

앞의 두 곡은 가수가 같아 한 곡만 쓸 수 있다. 권리 문제가 모두 해결돼도 **최대 2곡**이다.
