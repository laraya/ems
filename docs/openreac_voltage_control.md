# OpenReac 기반 전압제어 — KPG 193 2025

[PowSyBl OpenReac](https://github.com/powsybl/powsybl-optimizer)(무효전력 OPF)의 수식으로 KPG 193
2025년 8,760시간의 **발전기 전압 설정값**과 **개폐형 조상설비 투입 단계**를 계산한다.

OpenReac 원본은 상용 AMPL(+Knitro)이 필요하므로, 그 ACOPF(`acopf.mod`)를 **Pyomo + Ipopt**로 이식한
`ems.openreac.pyomo_reac`를 기본 백엔드로 쓴다(`backend = "pyomo"`). AMPL이 있으면 원본
OpenReac(`backend = "ampl"`)도 같은 파이프라인에서 돌릴 수 있다.
`ems.vsc`(PYPOWER 2단계 OPF)와 같은 데이터·가정을 쓰므로 두 결과를 직접 비교할 수 있다.

## 1. 구성

```
KPG 193 (.m, CSV) ──► ems.vsc.dataset ──► ems.openreac.iidm  (IIDM 계통, 실제 공칭전압)
                                              │
     시간별: 부하·UC·경제급전·수력/양수 갱신 (variant)
                                              ▼
  Pass 1  Reactive OPF — 개폐형 조상설비 13개소 + 변압기 탭 130대를 가변으로 최적화
  Phase B DP           — 조상설비: 일일 개폐 ≤ 4회, 탭: 일일 탭 동작 ≤ 10회로 확정, 전일 상태 승계
  Pass 2  Reactive OPF — 조상설비·탭 고정, 발전기 전압 설정값 산출
  검증     OpenLoadFlow — 무효전력 한계 적용 AC 조류계산
```

`mode = "baseline"`은 OpenReac 없이 케이스 전압 설정값·조상설비 개방 상태로 조류계산만 수행한다
(AMPL 불필요, 비교 기준).

## 2. IIDM 계통 변환

PowSyBl 기본 MATPOWER 임포터는 ① KPG의 `.mat`(MATLAB v7.3)을 읽지 못하고, ② 모든 전압 레벨의
공칭전압을 1 kV로 만든다. 그래서 `.m`을 파싱해 계통을 직접 만든다.

| KPG 요소 | IIDM |
|---|---|
| 모선 193개 | 변전소 `S<bus>` + 전압 레벨 `VL<bus>`(154/345/765 kV) + 모선 `B<bus>` |
| 같은 전압 계급 선로 | `LN<k>` (임피던스 = pu × kV²/100) |
| 다른 전압 계급 선로(346회선) | 송전단 전압의 보조 모선 `B<t>x<kV>`(수전단 변전소 내)까지 선로 + 보조 변압기 `TX<t>x<kV>` 130대(탭 제어 없음: 탭비 1.0, x = 1e-5 pu / 탭 제어: OLTC + 누설 리액턴스, 3절) |
| 일반 발전기 190기 | `G<gen_id>` (Qmin/Qmax = 케이스) |
| 수력·양수 | `H<bus>`, `P<bus>` (Q = ±0.5 × 설비용량, 출력 있는 시간만 접속) |
| 부하 | `L<bus>` = demandP − 태양광 − 풍력, demandQ |
| HVDC 2회선 | 양 단 고정 부하 `DC<k>F/T` (P = 케이스, Q = \|P\|/2 주입) |
| 조상설비 21개소 | `SH<bus>` 비선형 모델(누적 단계). 고정형은 상시 1단계 |

PowSyBl은 공칭전압이 다른 레벨을 잇는 선로를 풀지 못하고, 변압기는 한 변전소 안에만 둘 수 있어
보조 모선 방식을 썼다. 2025-01-01 1시 케이스 운전점으로 OpenLoadFlow를 돌리면 MATPOWER 해와의
모선 전압 차가 최대 6×10⁻⁵ pu다(테스트 `test_network_reproduces_case_operating_point`).

## 3. 변압기 탭(OLTC) 제어

KPG 193에는 변압기 데이터가 없다. 154/345/765 kV 사이를 잇는 346회선을 수전단 변전소의 보조 모선과
보조 변압기로 나눈 130대(345/154 kV 100대, 765/345 kV 21대, 765/154 kV 9대)가 변전소 주변압기 뱅크에
해당하므로, 여기에 부하시 탭 절환기를 붙였다(`tap_control = true`). **탭 데이터는 모두 가정값이다.**

| 항목 | 기본값 | 비고 |
|---|---|---|
| 탭 범위 / 위치 수 | ρ = 0.90–1.10, 17위치(1.25%/탭) | 송전단(원격 전압 계급) 쪽 비율에 곱함 |
| 누설 리액턴스 | 자기용량 기준 15%, 자기용량 = 변압기에 물린 선로 rateA 합 | 아래 참고 |
| 일일 탭 동작 한도 | 10회(1탭 이동 = 1회) | DP, 전일 위치 승계 |
| 탭 편차 비용 `penalty_transfo_ratio` | 10 | OpenReac 기본값은 0 |

- **리액턴스가 필요한 이유**: 탭 없이(케이스 재현)는 보조 변압기가 사실상 0 임피던스다. 그 상태로 루프의
  변압기 탭이 1단계만 달라도 순환전류가 발산해 조류계산이 수렴하지 않는다. 그래서 탭 제어 시에는
  변압기 리액턴스를 넣는다. 이는 KPG 원 계통에 없는 임피던스를 추가하는 것이므로 손실·조류가 달라진다.
- **탭 편차 비용이 필요한 이유**: 비용이 0이면 같은 효과를 내는 탭 조합이 무수히 많아 130대 중 약 120대가
  움직이고, 단계로 반올림하면 운영대역을 지키지 못한다. 10이면 실제로 필요한 약 20대만 움직인다.
- **무효전력 슬랙 판정**: 반올림·동작 한도 적용 후 2차 최적화가 무효전력 슬랙(가상 보상)으로만 대역을
  지키는 경우가 있어, 슬랙 합이 `max_reactive_slack_mvar`(1 Mvar)를 넘으면 그 한계에서는 실패로 보고
  케이스 한계로 재시도한다.

시험 결과(1월 1–2일 48시간, 같은 계통):

| | 탭 중립 고정 | 탭 제어 |
|---|---|---|
| 운영대역 안에서 해결된 시간 | 15 | 43 |
| 최저 / 최고 전압 (pu) | 0.949 / 1.058 | 0.993 / 1.052 |
| 손실 (GWh) | 36.31 | 37.65 |
| 탭 동작(회) | 0 | 354 (변압기당 평균 2.7) |

탭 고정 시에는 대역을 못 지켜 케이스 한계(최대 1.05–1.10 pu)로 운전하므로 전압이 높고 손실이 작다.

출력 `tap_schedule.csv.gz`: 시간·변압기별 탭 위치, ρ, 1차 최적화 탭, 해당일 탭 동작 수.

## 4. OpenReac ACOPF의 Pyomo 이식 (`pyomo_reac.py`)

OpenReac `acopf.mod`의 수식을 그대로 옮겼다(기호는 OpenReac 문서와 같음).

$$
\begin{aligned}
\min\ & \sum_{i\in S} 100\,(w_\sigma^+\sigma_i^+ + w_\sigma^-\sigma_i^-)
 + w_P\sum_g\Big[\alpha P_g + (1-\alpha)\Big(\tfrac{P_g-P_g^t}{\max(1,|P_g^t|)}\Big)^2\Big]
 + w_Q\sum_g\Big(\tfrac{Q_g}{\max(1,|Q_g^{min}|,|Q_g^{max}|)}\Big)^2 \\
 & + w_V^\rho\sum_i\big(V_i-((1-\rho)V_i^{min}+\rho V_i^{max})\big)^2 + w_V^0\sum_i(V_i-V_i^0)^2
\end{aligned}
$$

- 제약: 모선별 AC 유효·무효전력 수지(π 모델, 송전단 이상변압기), $V^{min}\le V\le V^{max}$,
  $Q^{min}\le Q_g\le Q^{max}$, 가변 조상설비 서셉턴스 ∈ [최소 단계, 최대 단계], 기준모선 위상 0
- 유효전력: OpenReac과 같이 $P_g=\alpha(P^t+a(P^{max}-P^t))+(1-\alpha)P^b_g$, $P^t\le P_{null}$이거나
  $P^t\ge P^{max}-P_{null}$이면 고정
- 무효전력 슬랙 $\sigma^\pm$: 전압조정 발전기가 없는 모선(`NO_GENERATION`)
- 임피던스가 `znull`(1e-4 pu) 미만이고 탭비 1인 지로(보조 변압기)는 모선 병합
- 초기값: OpenLoadFlow 해(원본은 DC 조류계산)
- 결과 적용: 발전기 `target_v`·`target_q`·`target_p`, 조상설비는 연속해에 가장 가까운 단계
  (원본은 `target_p`를 바꾸지 않지만, 검증 조류계산이 최적해를 재현하도록 넣는다)
- 변압기 탭 변수: OpenReac처럼 연속 비율을 최소·최대 단계 사이에서 최적화하고 가장 가까운 탭으로 반올림.
  임피던스가 `znull` 미만인 가변 변압기는 이상변압기 제약($V_2=\rho V_1$, 위상 동일, 무손실 P/Q 변수)으로 둔다
- 이식하지 않은 요소(KPG 193에 없음): 위상조정 변압기, SVC, VSC/LCC 변환소, 배터리, 한쪽 개방 지로

검증: 조상설비를 고정해 푼 최적 전압을 그대로 설정값으로 넣고 OpenLoadFlow를 돌리면 모선 전압 차가
최대 5×10⁻⁵ pu다(`test_pyomo_reac_matches_load_flow`).

### 설정

| 항목 | 값 | 이유 |
|---|---|---|
| 전압 한계 | 운영대역 1.00–1.04 pu(설정) → 실패 시 케이스 한계로 재시도 | `ems.vsc`와 동일 |
| `active_power_variation_rate` (α) | **0** | OpenReac 기본값 1은 발전 합 최소화로 비용과 무관하게 유효전력을 재배분함. 0이면 경제급전 출력 유지 |
| `penalty_units_reactive` | 0.1 (기본) | 발전기 무효전력 사용 최소화 → 무효전력 예비력 확보 |
| `reactive_slack_buses_mode` | `NO_GENERATION` | 발전기 없는 모선에만 무효전력 슬랙 |
| `penalty_transfo_ratio` | 10 | 3절 참고 |
| `ipopt_options` | tol 1e-6, MUMPS, 120초 제한 | `[ipopt_options]`로 변경 |

유효전력 목표값은 기동 발전기의 2차 비용함수로 계산한 경제급전(등증분비용, 계통 미고려)이며, 손실 여유
1.2%를 더한다.

## 5. 설치

```bash
pip install -e ".[openreac,test]"          # pypowsybl, pyomo
tools/install_ipopt.sh                     # conda-forge Ipopt 3.14 (EPL-2.0) → IPOPT_EXECUTABLE 출력
export IPOPT_EXECUTABLE=~/.local/ems-solvers/ipopt-env/bin/ipopt
```

모두 오픈소스다(Pyomo BSD, Ipopt EPL-2.0, MUMPS CeCILL-C, PowSyBl MPL-2.0). conda가 있으면
`conda install -c conda-forge ipopt`로도 된다.

원본 OpenReac(AMPL)을 쓰려면 `backend = "ampl"`로 두고 `tools/setup_openreac.sh <ampl_home> [knitro|ipopt]`로
`~/.itools/config.yml`을 설정한다(AMPL 라이선스 필요).

## 6. 실행

```bash
python -m ems.openreac --config configs/openreac_2025.toml --out results/openreac_2025
python -m ems.openreac --mode baseline --out results/openreac_baseline_2025
```

일 단위 시간: 4코어에서 하루(24시간 × 2패스)당 약 1분. 출력 형식은 `ems.vsc`와 같다(`generator_voltage_schedule.csv.gz`, `shunt_schedule.csv`,
`bus_voltage.csv.gz`, `hourly_summary.csv`, `summary.json`). `hourly_summary.csv`의 `pass1`/`pass2`
열에 각 시간의 결과(`band`, `case_limits`, `failed`)가, `or_slack_pos_mvar`/`or_slack_neg_mvar`에
무효전력 부족분이 기록된다.

## 7. 한계

- OpenReac 수식에는 선로 열용량 제약이 없고, 유효전력은 계통을 무시한 경제급전에서 온다. 선로 과부하를
  막지 못한다.
- Pyomo 이식본은 원본 OpenReac의 전처리(발전기 한계 보정, 연결성 분석 등) 일부를 생략했다. KPG 193은
  데이터가 정합해 영향이 없지만, 다른 계통에 쓸 때는 확인이 필요하다.
- 조상설비는 연속값으로 최적화한 뒤 가장 가까운 단계로 반올림하고, 다시 DP로
  일일 개폐 횟수를 맞춘다. 혼합정수 최적해는 아니다.
- 변압기 탭 범위·리액턴스·동작 한도는 가정값이다. 실제 주변압기 사양으로 바꾸면 결과가 달라진다.
- 데이터 측 한계(합성 무효부하, 고정 HVDC)는 `docs/voltage_schedule_control.md`와 같다.

## 8. 2025년 연간 결과 (8,760시간)

| 항목 | 기준(조작 없음, `baseline`) | OpenReac+Pyomo, 탭 제어 |
|---|---|---|
| OPF 결과 (2차) | – | 대역 8,137 · 케이스 한계 600 · 실패 23시간 |
| 조류계산 수렴 | 8,760시간 | 8,751시간 (82일·96일·124일 낮 9시간 미수렴) |
| 연간 송전손실 | 6,309.9 GWh | 6,405.4 GWh (+1.5 %) |
| 운영대역(1.00–1.04 pu) 밖 모선이 있는 시간 | 8,751시간 | **616시간** |
| 대역 밖 모선 수 (시간 평균) | 41.1 | **3.2** |
| 전압한계 밖 모선이 있는 시간 | 564시간 | **0시간** |
| 무효전력 한계 발전기 (대·시간) | 84,531 | **542** |
| 조상설비 연간 조작 | – | 개소당 40–1,322회 |
| 탭 연간 조작 | – | 합계 64,321회 (변압기당 평균 495, 최대 2,602) |
| 계산 시간 | 306초 | 6,135초 (중단·재시작 포함 실제 경과는 더 김) |

- 탭 제어 OPF는 대역 위반과 무효전력 한계를 거의 없애지만, 손실은 기준보다 1.5 % 크다. 기준은 대역을 지키지
  않은 채 전압을 높게 유지해 손실이 작고, OPF는 1.04 pu 상한과 무효전력 한계를 지키느라 전압을 낮춘다.
- 첫 번째 브랜치(`ems.vsc`, PYPOWER)의 5,568.6 GWh와는 급전(OPF 비용 최소 vs 경제급전)과 계통 모델(보조
  변압기·HVDC 처리)이 달라 직접 비교할 수 없다.
