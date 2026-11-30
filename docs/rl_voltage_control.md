# 강화학습 기반 이산 전압제어 — KPG 193 2025

조상설비 단계, 변압기 탭, 지역별 발전기 전압 설정값을 **Gymnasium** 환경에서 **MaskablePPO**
(Stable-Baselines3 / sb3-contrib)로 학습한다. 목적은 **송전손실 최소화**와 **설비 조작 횟수 최소화**이며,
운영전압대역(1.00–1.04 pu)과 발전기 무효전력 한계를 페널티로 지킨다.
계통 모델은 `ems.openreac`(PowSyBl IIDM, OLTC 포함)를, 보상 계산은 OpenLoadFlow 조류계산을 쓴다.

## 1. 환경 (`ems.rl.env.KPGVoltageEnv`)

| 요소 | 정의 |
|---|---|
| 에피소드 | 하루 24스텝(1시간 = 1스텝). 일일 조작 한도가 하루 단위이므로 |
| 외생 입력 | KPG 2025 시간대별 부하, 태양광·풍력·수력·양수 출력, 기동정지, 경제급전(`ems.openreac`) |
| 관측 (647차원) | 모선별 순부하 P·Q(/1000), 직전 시간 모선 전압((V−1)×10), 장치 위치([−1, 1]), 남은 일일 조작 횟수([0, 1]), 시각(sin, cos) |
| 행동 | `MultiDiscrete([3] × 47)`: 장치마다 {−1, 유지, +1} 단계 |
| 장치 47개 | 개폐형 조상설비 13 + OLTC 20 + 지역 발전기 전압 설정값 14 |
| 행동 마스크 | 끝 위치를 넘는 이동, 일일 한도를 다 쓴 장치의 이동 금지 (`action_masks()`) |
| 일일 한도 | 조상설비 4회/개소, 탭 10회/대, 지역 설정값 24회/지역 |
| 보상 | 아래 식 |
| 종료 | 24시간 경과, 조류계산 미수렴 시 −50으로 종료 |

$$
r_t = -\frac{P_{loss} + 5\,n^{sh}_{ops} + 2\,n^{tap}_{ops} + 0.5\,n^{gv}_{ops} + 20\sum_i viol_i[\%] + 5\,n_{Qlim}}{100}
$$

모든 항은 MW 환산 비용이다(설정으로 변경). 조상설비 1회 조작 = 5 MW 손실, 탭 1회 = 2 MW, 대역을 1% 벗어난
모선 1개 = 20 MW, 무효전력 한계에 걸린 발전기 1대 = 5 MW로 본다.

### 설계 결정

- **조작 = 한 단계 이동**: 조작 횟수가 0이 아닌 행동 수와 같아 "조작 횟수 최소화"가 보상에 직접 들어간다.
  한 시간에 한 단계만 움직일 수 있다.
- **탭 20대만 제어**: OpenReac+Pyomo OPF(탭 제어)의 1월 결과에서 탭 편차가 큰 20대(`DEFAULT_TAPS`). 나머지
  110대는 중립. 행동 공간을 줄여 학습을 쉽게 하기 위함이다.
- **발전기 전압 설정값도 행동에 포함**: 고정값(0.98–1.03 pu, 케이스 값)을 모두 시험했으나 매시간 대역 위반이
  생기고 발전기 9–11대가 무효전력 한계에 걸렸다. 전압 분포의 주된 수단이 발전기이므로 지역(KPG area 14개)
  단위 설정값을 0.005 pu씩 조정하게 했다. 설비 조작이 아니므로 비용을 낮게(0.5) 뒀다.
- **스텝마다 OPF를 풀지 않음**: OPF는 1회 2–3초로 학습이 불가능하다. 조류계산만으로 보상을 계산하며 1스텝
  약 40–50 ms다.

## 2. 비교 정책 (`ems.rl.policies`)

| 정책 | 내용 |
|---|---|
| `no_op` | 조작 없음: 조상설비 개방, 탭 중립, 설정값 1.03 pu |
| `rule` | 지역 불감대 제어: 자기 모선 전압이 1.005 pu 미만이면 무효전력 공급 방향, 1.035 pu 초과면 반대 방향으로 한 단계 |
| `opf_dp` | `ems.openreac` OPF+DP 스케줄 재현(시간당 한 단계씩 목표로 이동, 설정값은 지역 평균) |
| `ppo` | 학습된 MaskablePPO 정책(결정적 행동) |

## 3. 학습

- 데이터 분할: 7일마다 하루(1, 8, 15, …일, 53일)를 평가용으로 제외하고 312일로 학습
- MaskablePPO, MLP [256, 256], `n_steps` 240 × 환경 3개, 배치 240, 10 epoch, γ = 0.97, 엔트로피 0.01
- 체크포인트 5만 스텝마다 `results/rl_2025/checkpoints/`

```bash
pip install -e ".[openreac,rl,test]"
python -m ems.rl train    --config configs/rl_2025.toml --out results/rl_2025
python -m ems.rl evaluate --config configs/rl_2025.toml --out results/rl_2025 \
    --model results/rl_2025/ppo_final.zip [--schedule results/openreac_tap_2025]
python -m ems.rl train    --config configs/rl_2025.toml --out results/rl_2025 \
    --resume results/rl_2025/checkpoints/ppo_150000_steps.zip --timesteps 150000   # 이어서 학습
```

평가 결과: `evaluation_test.csv.gz`(시간별), `evaluation_test_summary.csv`(정책별 평균 손실, 일일 조작 횟수,
위반 시간 비율, 무효전력 한계, 비용, 에피소드 보상).

## 4. 학습 환경 구성

- PyTorch는 `download.pytorch.org`가 이 클라우드 환경의 네트워크 정책에 막혀 PyPI 휠(CUDA 포함, 약 5 GB)을
  설치했다. GPU는 없고 CPU로 학습한다. 로컬에서는 CPU 전용 휠
  (`pip install torch --index-url https://download.pytorch.org/whl/cpu`)이 훨씬 작다.
- 의존성: `gymnasium`, `stable-baselines3`, `sb3-contrib`, `torch`, `pypowsybl` (모두 오픈소스)

## 5. 한계

- 1년(2025) 데이터만으로 학습·평가한다. 같은 해의 다른 날로 평가하므로 계절 패턴은 학습 데이터에 포함된다.
  2022–2024년 데이터로 학습하고 2025년으로 평가하려면 연도별 계통(발전기·선로) 차이를 맞춰야 한다.
- 확정 부하를 아는 하루 전 계획 문제에서는 OPF+DP가 상한에 가깝다. RL의 의미는 예측 없이 매시간 빠르게
  판단하는 실시간 제어(정책 추론 수 ms)에 있다.
- 탭 범위·리액턴스, 대역, 보상 가중치는 가정값이다. 가중치에 따라 손실과 조작 횟수의 절충이 달라진다.
