# 현행 canonical 입력 기반 독립 청취 평가 Pilot 제안

## 상태와 목적

**미실행 제안**이다. 신규 음원 취득·모델 inference·사람 답변 생성은 이번 NSUAI-39 작업에서 수행하지 않는다. 12 Query·30곡·3명은 비용을 제한한 pilot 제안이며 통계적으로 충분한 표본이라고 보장하지 않는다. 분포 비교와 의미적 품질 검증을 구분하고, Production 변환 채택은 별도 승인한다.

## 사전 고정

1. 서버간 Accepted 계약과 Spring의 실제 canonical mappingVersion, 영어 템플릿·어휘·조합을 확보한다. 합의되지 않은 필드나 새로운 자연어 해석을 AI에서 만들지 않는다. 실제 mapping이 확보되지 않으면 Query 확정과 평가를 보류한다.
2. 현행 지원 조합에서 12 Query를 선정한다. 장르·분위기·행사 유형과 희소 조합을 고르게 포함하고, 선정 이유와 정확한 canonical 문자열·token 검증·mappingVersion을 보존한다. 기존 16 synthetic 문장을 그대로 현행 canonical 평가라고 부르지 않는다.
3. `comparison.json`의 입력 hashes, 고정 transform parameters, code commit을 사전 등록한다. 독립 평가 음악이나 사람 답변으로 다시 fit하지 않는다. 파라미터를 변경한다면 이 평가셋은 개발 데이터로 전환하고 별도 holdout을 확보한다.

## 독립 음악과 권리

- Calibration manifest의 곡·아티스트와 중복되지 않는 30곡을 별도 승인 후 확보한다. 제목·ISRC·공급자 ID·파일 hash로 곡 중복을 검사하고 아티스트 별칭·공동 참여자·리믹스 원곡도 수동 검토한다.
- 장르·분위기·행사 사용 맥락을 다양하게 구성한다. 대표성 확보가 어려운 영역과 빠진 영역을 명시한다.
- 공식 원본 URL, 다운로드 허용 여부, license URL/version, attribution, 파생물·공유·평가자 청취 허용 범위, 취득일, 파일 SHA-256을 기록한다. 권리가 불명확한 곡은 제외한다. 공개 산출물에는 재배포 허용 파일만 포함한다.
- Audio 입력은 현행 승인된 56~60초 정책과 56초/7초×8 chunk 생성 profile을 사용한다. MSCLAP checkpoint·전처리를 고정하고 exact profile·source hash를 보존한다. 과거 Calibration 음원 전처리 차이는 distribution shift로 보고한다.

## Pair 선정과 비용

12 Query 각각 독립 30곡을 raw cosine으로 평가할 수 있는 조건을 갖춘 뒤, 각 Query에서 10개의 서로 다른 곡을 선정한다.

- Top 구간 2개, 중간 구간 2개, 하위 구간 2개, 나머지 24개에서 고정 seed 무작위 4개.
- 구간 순위와 seed는 사람 답변을 보기 전에 고정한다. Query별 10 pair, 총 120 pair. 목적 표집이므로 전체 음악 분포의 불편 추정치라고 주장하지 않는다. 구간별 결과와 무작위 부분 결과를 분리한다.
- 평가자 3명이 120 pair를 모두 평가해 기본 360건. 각 평가자에게 12개의 hidden repeat를 추가해 132건씩, 총 **396건**이다. repeat는 기본 pair에서 seed로 선택하고 연속 노출을 피한다. 반복건은 주된 품질 지표에서 제외하고 평가자내 재현성에 사용한다.
- 56초 전체 청취 기준으로 기본 노출만 약 112분/평가자이며 휴식과 재청취를 포함하면 더 필요하다. 여러 세션으로 나누고 세션 시간·피로도·청취 장비를 기록한다. 표본 부족 또는 과부하가 확인되면 본 평가 전에 규모 변경을 사전 등록한다.

## Blind 배정과 척도

평가자에게 canonical Query 의미와 익명화된 음원만 제시한다. 곡명·아티스트·raw cosine·ranking·후보 함수·표시 점수는 숨긴다. 평가자별 독립 seed로 무작위 순서를 생성하고, 원래 ID↔blind ID↔순서·반복 매핑을 접근 제한된 원자료로 보관한다. 구간 선택과 순서를 사람이 임의로 유리하게 조정하지 않는다.

질문: “이 음악은 제시된 행사·장르·분위기 요구에 어느 정도 어울리는가?” 5단계 ordinal anchor 초안은 1=매우 어울리지 않음, 2=대체로 어울리지 않음, 3=혼합/보통, 4=대체로 어울림, 5=매우 어울림이다. 평가 전 예시와 anchor 이해를 확인하되 본 평가곡을 훈련 예시로 쓰지 않는다. 판단 불가·청취 오류·요구 이해 불가는 별도 값과 사유로 기록하고 중간점으로 대체하지 않는다. 제외 기준과 missing 처리 방침은 사전 등록한다.

5점 ordinal을 임의로 0~100점 정답으로 변환하지 않는다. MAE·RMSE는 사람 척도가 실제 수치 비교 가능한 cardinal 척도로 정의되고 anchor가 검증된 별도 설계에서만 사용한다. 현재 pilot의 기본 지표는 아니다.

## 분석

- 전체 및 Query별 raw cosine/각 표시 점수와 사람 ordinal의 Spearman 및 Kendall tau-b를 계산한다. tie·판단 불가 수와 유효 표본을 함께 기록한다. 엄격 단조 변환 간 순위 상관이 동일할 수 있음을 명시한다.
- 평가자별 결과와 평가자간 ordinal Krippendorff's alpha를 검토한다. 3명 pairwise weighted Cohen kappa도 보조적으로 산출할 수 있다. weight 정의·missing 처리·표본 한계를 기록한다. 평가자 의견 불일치를 합의값으로 덮어쓰지 않는다.
- 숨긴 반복의 ordinal 일치율·weighted kappa로 평가자내 일관성을 확인한다. repeat를 독립 표본처럼 합산하지 않는다.
- Query·아티스트·장르·분위기·행사 유형별 편차를 확인한다. 데이터가 적은 subgroup에서 우열을 단정하지 않는다. Query와 아티스트의 의존성을 고려한 cluster bootstrap 또는 다층 분석을 검토하고 신뢰구간·불확실성을 보고한다. pair 120개를 서로 완전히 독립이라고 가정하지 않는다.
- 정확값과 표시 반올림 이후 결과를 분리한다. 포화·동점·점수 간격과 실제 적합성 평가는 별도 표로 작성한다. 상관만으로 점수의 절대적 의미나 확률 해석을 정당화하지 않는다.

## 원자료와 누수 방지

manifest·license 증빙·query 문자열·mappingVersion·source hash·profile·embedding artifacts·raw cosine·고정 파라미터·배정 seed·blind mapping·원응답 CSV·판단 불가 사유·분석 script·환경·commit·hash를 보존한다. 개인 식별정보는 수집을 최소화하고 evaluator ID만 분석에 사용한다. 평가 원자료를 덮어쓰지 않고 정제본과 변환 이력을 별도로 관리한다.

Calibration과 Validation 디렉터리를 분리한다. 사람 답변을 보고 Query·음악·pair·파라미터를 바꾼 경우 변경 이유와 시점을 기록하고 독립 검증 주장을 철회한다. 실패 결과·결측·제외 내역도 보존한다. 결과에는 pilot 표본 제한, 의도적 표집, 라이선스 범위, 현행 canonical mapping 및 음악 분포에 대한 일반화 한계를 명시한다.

## 예상 산출물과 승인

별도 실행 승인 후 dataset manifest, 권리 목록, canonical Query 목록, 고정 분석 계획, 배정표, 익명 평가 CSV, repeat map, raw/score evidence, 일치도·상관·불확실성 보고서, 재현 명령을 작성한다. 음원 취득·실제 청취 평가·production 적용은 각각 승인 범위를 확인하고 시작한다. 이번 문서 작성은 서버 계약·UI·점수 척도를 Accepted로 확정하지 않는다.
