# 조류계산 엔진 비교 (엔진 그대로) — pandapower / PowSyBl OpenLoadFlow / MATPOWER 8.1, KPG 193 2025

[엔진 비교](baseline_engine_compare.md)에서는 세 엔진이 같은 운전 규칙을 따르도록 맞췄다. pandapower와 MATPOWER에는
외부 루프를 직접 짜 넣었다. 분산 슬랙의 P 한계, PQ→PV 되돌림, 기준 모선의 Q 한계가 그것이다.
여기서는 그런 보정 없이 **각 엔진을 있는 그대로**, 자기 알고리즘만으로 계산해 비교한다.

입력 데이터는 세 엔진 모두 같다. 계통, 시간별 부하·재생에너지·수력/양수, 기동정지와 경제급전, 발전기 전압 설정값,
무효전력 한계, 기준 발전기(케이스 기준 모선 190의 기동 발전기, 없으면 Pmax가 가장 큰 기동 발전기)가 이에 해당한다.

| 항목 | pandapower 3.5.6 | OpenLoadFlow (pypowsybl 1.17.1) | MATPOWER 8.1 |
|---|---|---|---|
| 함수 | `runpp(enforce_q_lims=True)` | `run_ac(use_reactive_limits=True)` | `runpf` (`pf.enforce_q_lims = 1`) |
| 무효전력 한계 | 한계를 넘은 발전기를 PQ로 바꾸고 **되돌리지 않음**. 슬랙 발전기는 제한하지 않음 | PV→PQ와 **PQ→PV 되돌림**. 슬랙 모선도 제한 | 한계를 넘은 발전기를 PQ로 바꾸고 **되돌리지 않음**. 슬랙 모선이 PQ가 되면 첫 PV 모선이 새 슬랙 |
| 슬랙 (주 비교) | 단일 슬랙 (기준 발전기) | 단일 슬랙 (기준 발전기 모선, `slackBusSelectionMode = NAME`) | 단일 슬랙 (기준 발전기) |
| 분산 슬랙 (보조 비교) | `distributed_slack=True` (Pmax 가중치, **P 한계 무시**) | `PROPORTIONAL_TO_GENERATION_P_MAX` (P 한계 지킴) | 기능 없음 |
| 이 패키지의 외부 루프 | 없음 | 없음 | 없음 |

MATPOWER에 분산 슬랙이 없으므로 세 엔진 비교는 단일 슬랙으로 했다. 분산 슬랙은 pandapower와 OLF의 내장 기능끼리 따로 비교했다.

- 설정: `configs/native/native_2025_{pandapower,olf,matpower,pandapower_dslack,olf_dslack}.toml` (`native = true`)
- 결과: `results_archive/native_2025/{pandapower,olf,matpower,pandapower_dslack}/`. OLF 분산 슬랙 결과는
  `results_archive/baseline_2025_olf`와 완전히 같다. OLF 엔진은 원래부터 보정 없이 OLF 기능만 썼기 때문이다.
- 비교 표·그래프: `results_archive/native_2025/compare_single/`, `compare_dslack/`

## 결론

**엔진을 그대로 쓰면 답이 둘로 갈린다.**

| | pandapower (그대로) | MATPOWER (그대로) | OpenLoadFlow (그대로) | 보정한 세 엔진 ([엔진 비교](baseline_engine_compare.md)) |
|---|---|---|---|---|
| 위반 모선이 있는 시간 | **2,671 h** | **2,671 h** | 1,468 h | 1,465–1,469 h |
| 위반 모선 | **27** | **27** | 15 | 15 |
| 모선·시간 합 | 8,410 | 8,412 | 2,913 | 2,913–2,923 |
| 최고 전압 | **1.0683 pu** | **1.0683 pu** | 1.0602 pu | 1.0602 pu |
| Q 한계에 묶인 채 전압이 설정값 반대쪽에 있는 발전기 (대·시간) | **14,994** | **14,995** | 0 | 0 |

1. **pandapower와 MATPOWER는 서로 거의 같다**(평균 전압 차 1×10⁻⁶ pu). pandapower의 `enforce_q_lims`는 MATPOWER
   방식을 그대로 옮긴 것이다(PYPOWER 경유). 남은 차이는 기준 모선의 Q 한계 처리 하나뿐이다(3절).
2. **두 엔진은 위반을 1.8배 많이 보고한다.** 근거는 물리적으로 맞지 않는 해다. 무효전력 한계에 걸려 PQ가 된 발전기가,
   전압이 다시 설정값 반대쪽으로 넘어가도 PV로 돌아가지 않는다(2절). 광양·여수·순천 345 kV 등 12개 모선의 위반은
   전부 여기서 나온다.
3. **OpenLoadFlow는 그대로 써도** 보정한 결과(위반 1,465–1,469 h, 모선 15개)와 같다. 이전 비교에서 pandapower와
   MATPOWER에 짜 넣은 외부 루프는 결국 OLF가 기본으로 하는 처리를 재현한 것이다.
4. 단일 슬랙에서는 엔진과 관계없이 기준 발전기가 송전손실과 급전 오차를 모두 떠안는다. 그래서 약 4,200 h에서
   Pmax를 최대 485 MW 넘는다(4절). 분산 슬랙이 필요한 이유다.

## 1. 결과 비교 (단일 슬랙, 8,737 h)

통계에서 뺀 23 h(최소출력 과잉)는 세 엔진 모두 같다. 이 중 OLF는 1 h(5월 4일 12시), MATPOWER는 2 h(5월 4일 12–13시)에서
수렴하지 않았다.

| 항목 | pandapower | OpenLoadFlow | MATPOWER |
|---|---|---|---|
| 위반 모선이 있는 시간 | 2,671 h | 1,468 h | 2,671 h |
| 위반 모선 | 27 | 15 | 27 |
| 모선·시간 합 | 8,410 | 2,913 | 8,412 |
| 최고 / 최저 전압 | 1.0683 / 0.9637 pu | 1.0602 / 0.9680 pu | 1.0683 / 0.9637 pu |
| 연간 송전손실 | 6,310.73 GWh | 6,308.27 GWh | 6,310.71 GWh |
| 무효전력 한계 발전기 (대·시간) | 98,194 | 84,464 | 98,194 |
| Q 한계에 묶여 전압이 설정값 반대쪽 (대·시간 / 시간) | 14,994 / 4,688 h | 0 | 14,995 / 4,688 h |
| Q가 한계를 1 Mvar 넘게 벗어남 (대·시간) | 58 (슬랙 발전기) | 0 | 0 |
| P가 Pmin/Pmax 밖 (대·시간), 최대 Pmax 초과 | 4,217, 485 MW | 4,211, 485 MW | 4,255, 485 MW |
| 1시간 계산 시간 (중앙값) | 38 ms | 38 ms | 222 ms |

| 엔진 쌍 | 평균 \|ΔV\| | 최대 | 10⁻³ pu 넘는 모선·시간 | 위반 판정이 다른 모선·시간 | Q 한계 판정 일치 |
|---|---|---|---|---|---|
| MATPOWER − pandapower | **1×10⁻⁶ pu** | 0.013 pu | 432 (41 h, 3월) | **2** | 99.9998 % |
| OpenLoadFlow − pandapower | 2.6×10⁻⁴ pu | 0.029 pu | 83,713 | 5,515 | 98.5 % |
| MATPOWER − OpenLoadFlow | 2.6×10⁻⁴ pu | 0.029 pu | 83,289 | 5,513 | 98.5 % |

![모선별 위반 시간 (엔진 그대로, 단일 슬랙)](../results_archive/native_2025/compare_single/fig_violation_hours.png)

![전압 차 분포](../results_archive/native_2025/compare_single/fig_dv.png)

왼쪽 그래프의 OpenLoadFlow − pandapower 선은 MATPOWER − OpenLoadFlow 선과 겹쳐 보이지 않는다.
pandapower와 MATPOWER의 해가 같기 때문이다.

## 2. 위반이 갈리는 이유 — PQ→PV 되돌림

전압을 조정하는 발전기는 무효전력이 한계에 닿으면 전압 설정값을 유지할 수 없어 PQ(Q 고정)가 된다.
그 뒤 계통이 바뀌어 모선 전압이 다음처럼 되면, 발전기는 출력을 줄여 다시 전압을 조정할 수 있으므로 PV로 돌아가야 한다.

- Qmax에 묶였는데 모선 전압이 설정값보다 **높다**
- Qmin에 묶였는데 모선 전압이 설정값보다 **낮다**

MATPOWER의 `pf.enforce_q_lims`와 pandapower의 `enforce_q_lims`는 이 되돌림이 없다. 한계를 넘은 발전기를 한꺼번에
PQ로 바꾸고 다시 계산을 반복할 뿐이다. 그래서 발전기가 Qmax의 무효전력을 계속 공급하며 전압을 설정값 위로 밀어 올리는
해가 남는다.

| 예: 2025-01-02 09시, pandapower 그대로 | 값 |
|---|---|
| 광양(134) G146 무효전력 | **+247.3 Mvar (Qmax)** |
| G146 전압 설정값 | 1.0451 pu |
| 광양(134) 모선 전압 | **1.0478 pu (설정값보다 높음)** |

실제 발전기(AVR)라면 이 상태에서 무효전력을 줄인다. 이렇게 묶인 발전기는 연간 14,994대·시간, 4,688 h이고,
전압이 설정값에서 최대 0.029 pu 벗어났다. 가장 잦은 발전기는 다음과 같다.

- 양양 양수 P68: 2,311 h
- 여수 G147: 1,675 h, G148: 1,475 h
- 광양 G146: 1,591 h

그 결과 광양(1,154 h), 여수(1,139 h), 순천(934 h), 곡성, 구례, 하동, 남해 등에 OLF에는 없는 과전압 위반이 생긴다.
OLF는 되돌림을 하므로 이런 해가 0이다. OLF의 위반 모선 15개는 보정한 결과와 같다.

한 시간(2025-06-09 19시, 광양·여수·순천)을 골라 `runpf`의 계산을 라운드별로 따라간 예는
[가짜 과전압 한 시간 따라가 보기](fake_overvoltage_example.md)에 있다.
MATPOWER 옵션(`pf.enforce_q_lims`, `cpf.enforce_q_lims`)의 동작은 [MATPOWER의 무효전력 한계 옵션](matpower_enforce_q_lims.md)에 정리했다.
`pf.enforce_q_lims`를 2(한 대씩 전환)로 하면 위반이 1,466 h로 OLF와 거의 같아진다: [enforce_q_lims 0, 1, 2 비교](enforce_q_lims_compare.md).

pandapower에서 이 문제를 처음 발견해 외부 루프로 되돌림을 넣었다([baseline 문서](baseline_pandapower.md) 1절,
당시 위반 2,683 h). MATPOWER도 같은 방식이라 같은 결과가 나온다는 것을 이번에 확인했다.

## 3. pandapower와 MATPOWER의 남은 차이 — 기준 모선의 Q 한계

두 엔진의 차이는 3월(8–9, 16, 23일 등) 41 h에만 있다(10⁻³ pu를 넘는 모선·시간 432개).

- **pandapower:** 슬랙 발전기에는 Q 한계를 적용하지 않는다. 기준 모선 190의 G177, G179, G181이 한계를 넘는다.
  예를 들어 G181은 Qmin −520 Mvar에서 최대 −771 Mvar까지 흡수한다. Q가 1 Mvar 넘게 한계 밖인 경우는 모두 58대·시간이다.
- **MATPOWER:** 슬랙 모선도 PQ로 바꾼다. 그 경우 첫 번째 PV 모선(모선 순서상)을 새 슬랙으로 삼고, 그 모선의 발전기가
  P 불일치를 떠안는다. 전압 차는 최대 0.013 pu다.

이 차이 때문에 갈린 위반 판정은 2개 모선·시간뿐이다. 이 동작도 엔진마다 다르다는 점을 보여 준다.

## 4. 단일 슬랙의 한계 (세 엔진 공통)

급전은 송전손실을 1.2 %로 가정한다. 실제 손실과의 차이(평균 +19 MW, 최대 수백 MW)는 단일 슬랙에서 기준 발전기 한 대가
모두 떠안는다. 그래서 기준 발전기가 약 4,200 h에서 Pmax를 넘고, 넘는 폭은 최대 485 MW다. 엔진의 차이가 아니라 단일 슬랙의
성질이다. P 한계를 다루지 않는 MATPOWER `runpf`로는 피할 수 없다.

## 5. 분산 슬랙 비교 (pandapower vs OpenLoadFlow, 각 엔진 내장 기능)

| 항목 | pandapower (`distributed_slack=True`) | OpenLoadFlow (기본) |
|---|---|---|
| 위반 모선이 있는 시간 / 위반 모선 | 2,664 h / 27 | 1,465 h / 15 |
| 최고 전압 | 1.0683 pu | 1.0602 pu |
| Q 한계에 묶여 전압이 설정값 반대쪽 (대·시간) | 15,010 | 0 |
| P가 Pmax 위 또는 Pmin 아래 (대·시간) | **292,234** (최대 Pmax +13.8 MW) | 0 |
| 연간 송전손실 | 6,310.04 GWh | 6,296.89 GWh |

pandapower의 분산 슬랙은 가중치로 나누기만 하고 P 한계를 보지 않는다. 그래서 경제급전에서 이미 Pmax에 있던 발전기도
슬랙을 더 떠안아 Pmax를 넘는다. 무효전력 한계 처리는 단일 슬랙 때와 같아, 위반 결과도 단일 슬랙과 거의 같다.

![모선별 위반 시간 (분산 슬랙)](../results_archive/native_2025/compare_dslack/fig_violation_hours.png)

## 6. 정리

| 엔진 | 그대로 쓸 때 | 보정 |
|---|---|---|
| OpenLoadFlow | 무효전력 한계(되돌림 포함), 분산 슬랙(P 한계 포함) 모두 내장. 결과가 물리적으로 일관됨 | 필요 없음 (`activePowerControl`의 droop는 모두 같은 값으로 넣어야 Pmax 비례 분담이 됨) |
| pandapower | PQ→PV 되돌림 없음, 슬랙 Q 한계 없음, 분산 슬랙 P 한계 없음 → 위반 과대 | 외부 루프 3개 (`ems.baseline.network`) |
| MATPOWER 8.1 | PQ→PV 되돌림 없음, 분산 슬랙 없음 → 위반 과대, 단일 슬랙 발전기 P 한계 초과 | 외부 루프 (`kpg_baseline_pf.m`) |

baseline 결과(위반 1,469 h, 모선 15개)는 보정한 pandapower의 결과다. 보정 없이 그대로 쓴 OLF도 같은 결과를 낸다.
pandapower와 MATPOWER를 그대로 쓴 결과(2,671 h, 27개)는 무효전력 한계 처리의 한계 때문에 과대 평가된 값이다.

조상설비만으로 위반을 해소하는 계산([연간 적용](shunt_relief_year.md))도 보정한 MATPOWER 엔진(1,469 h)을 썼다.
여기의 MATPOWER 그대로 결과(2,671 h)는 쓰지 않았다.

## 7. 실행

```bash
for n in pandapower olf matpower pandapower_dslack olf_dslack; do
  python -m ems.baseline --config configs/native/native_2025_$n.toml --out results/native_2025_$n --report
done
python -m ems.baseline.compare --config configs/baseline_2025.toml --out results/native_compare_single \
    --runs results/native_2025_pandapower results/native_2025_olf results/native_2025_matpower
python -m ems.baseline.compare --config configs/baseline_2025.toml --out results/native_compare_dslack \
    --runs results/native_2025_pandapower_dslack results/native_2025_olf_dslack
```

연간 계산 시간(4 작업자)은 pandapower 2분, OLF 2분, MATPOWER 8분이다. MATPOWER 8의 `runpf`는 호출마다 MP-Core 모델 객체를
새로 만들기 때문에 1시간당 222 ms가 걸린다. `newtonpf`를 직접 부르는 보정 엔진은 67 ms다. 비교 표 `compare_summary.csv`에는
물리적 일관성 점검 항목이 들어 있다. Q 한계에서 전압이 설정값 반대쪽, Q·P 한계 이탈이 그것이다.
