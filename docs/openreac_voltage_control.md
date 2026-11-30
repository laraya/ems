# OpenReac 기반 전압제어 — KPG 193 2025

[PowSyBl OpenReac](https://github.com/powsybl/powsybl-optimizer)(무효전력 OPF)으로 KPG 193 2025년
8,760시간의 **발전기 전압 설정값**과 **개폐형 조상설비 투입 단계**를 계산한다.
`ems.vsc`(PYPOWER 2단계 OPF)와 같은 데이터·가정을 쓰므로 두 결과를 직접 비교할 수 있다.

## 1. 구성

```
KPG 193 (.m, CSV) ──► ems.vsc.dataset ──► ems.openreac.iidm  (IIDM 계통, 실제 공칭전압)
                                              │
     시간별: 부하·UC·경제급전·수력/양수 갱신 (variant)
                                              ▼
  Pass 1  OpenReac  — 개폐형 조상설비 13개소를 variable shunt로 최적화
  Phase B DP        — 일일 개폐 횟수 제한(기본 4회)으로 단계 확정, 전일 상태 승계
  Pass 2  OpenReac  — 조상설비 고정, 발전기 전압 설정값 산출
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
| 다른 전압 계급 선로(346회선) | 송전단 전압의 보조 모선 `B<t>x<kV>`(수전단 변전소 내)까지 선로 + 보조 변압기 `TX<t>x<kV>`(탭비 1.0, x = 1e-5 pu) |
| 일반 발전기 190기 | `G<gen_id>` (Qmin/Qmax = 케이스) |
| 수력·양수 | `H<bus>`, `P<bus>` (Q = ±0.5 × 설비용량, 출력 있는 시간만 접속) |
| 부하 | `L<bus>` = demandP − 태양광 − 풍력, demandQ |
| HVDC 2회선 | 양 단 고정 부하 `DC<k>F/T` (P = 케이스, Q = \|P\|/2 주입) |
| 조상설비 21개소 | `SH<bus>` 비선형 모델(누적 단계). 고정형은 상시 1단계 |

PowSyBl은 공칭전압이 다른 레벨을 잇는 선로를 풀지 못하고, 변압기는 한 변전소 안에만 둘 수 있어
보조 모선 방식을 썼다. 2025-01-01 1시 케이스 운전점으로 OpenLoadFlow를 돌리면 MATPOWER 해와의
모선 전압 차가 최대 6×10⁻⁵ pu다(테스트 `test_network_reproduces_case_operating_point`).

## 3. OpenReac 설정

| 항목 | 값 | 이유 |
|---|---|---|
| 전압 한계 | 운영대역 1.00–1.04 pu(설정) → 실패 시 케이스 한계로 재시도 | `ems.vsc`와 동일 |
| `active_power_variation_rate` (α) | **0** | 기본값 1은 발전 합 최소화로 비용과 무관하게 유효전력을 재배분함. 0이면 경제급전 출력 유지 |
| `penalty_units_reactive` | 0.1 (기본) | 발전기 무효전력 사용 최소화 → 무효전력 예비력 확보 |
| `reactive_slack_buses_mode` | `NO_GENERATION` | 발전기 없는 모선에만 무효전력 슬랙 |
| `low_impedance_threshold` | 1e-6 pu | 보조 변압기(1e-5 pu)를 일반 지로로 유지 |

유효전력 목표값은 기동 발전기의 2차 비용함수로 계산한 경제급전(등증분비용, 계통 미고려)이며, 손실 여유
1.2%를 더한다. 조류계산에서 남는 불평형은 분산 슬랙(Pmax 비례)이 흡수한다.

## 4. AMPL / 솔버 준비

OpenReac은 **AMPL**(상용, 학술 무료·Community Edition 제공)과 비선형 솔버가 필요하다. 스크립트는
`option solver knitroampl;`로 **Knitro**(상용)에 고정되어 있다.

```bash
pip install -e ".[openreac,test]"
tools/setup_openreac.sh /opt/ampl knitro   # Knitro 라이선스가 있는 경우
tools/setup_openreac.sh /opt/ampl ipopt    # Ipopt(오픈소스)를 knitroampl 이름으로 래핑
```

`ipopt` 모드는 `knitroampl`이라는 이름의 래퍼를 AMPL 폴더에 두어 Ipopt를 호출한다. OpenReac의 결과
판정은 AMPL 공통 값(`solve_result_num`)을 쓰므로 동작하지만, Knitro 전용 옵션(`knitro_options`)은
무시되고 수렴 특성이 다를 수 있다. Ipopt 옵션은 환경변수 `ipopt_options`로 줄 수 있다.

## 5. 실행

```bash
python -m ems.openreac --config configs/openreac_2025.toml --out results/openreac_2025
python -m ems.openreac --mode baseline --out results/openreac_baseline_2025
```

출력 형식은 `ems.vsc`와 같다(`generator_voltage_schedule.csv.gz`, `shunt_schedule.csv`,
`bus_voltage.csv.gz`, `hourly_summary.csv`, `summary.json`). `hourly_summary.csv`의 `pass1`/`pass2`
열에 각 시간의 OpenReac 결과(`band`, `case_limits`, `failed`)가 기록된다.

## 6. 한계

- OpenReac은 계통 제약을 고려한 경제급전을 하지 않는다. 유효전력은 계통을 무시한 경제급전에서 오므로,
  선로 과부하를 막지 못한다(OpenReac은 선로 열용량 제약을 다루지 않음).
- 조상설비는 OpenReac이 연속값으로 최적화한 뒤 PowSyBl이 가장 가까운 단계로 반올림하고, 다시 DP로
  일일 개폐 횟수를 맞춘다. 혼합정수 최적해는 아니다.
- 데이터 측 한계(합성 무효부하, 변압기 탭 없음, 고정 HVDC)는 `docs/voltage_schedule_control.md`와 같다.
