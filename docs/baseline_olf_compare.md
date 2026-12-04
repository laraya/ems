# 조류계산 엔진 비교 — pandapower vs PowSyBl OpenLoadFlow, KPG 193 2025

[baseline 조류계산](baseline_pandapower.md)(전압제어 없음, 기준 0.95–1.05 pu)을
[PowSyBl OpenLoadFlow](https://github.com/powsybl/powsybl-open-loadflow)(pypowsybl 1.17.1에 포함)로 다시 계산해
pandapower 3.5.6 결과와 비교했다. 입력, 모델, 판정 기준은 같고 조류계산 엔진만 다르다.

- 코드: `ems/baseline/olf.py` (OpenLoadFlow 엔진), `ems/baseline/compare.py` (비교)
- 설정: `configs/baseline_2025_olf.toml` (`engine = "openloadflow"`)
- 결과: `results_archive/baseline_2025_olf/` (비교 표·그래프는 `compare/`)

## 결론

**두 엔진은 사실상 같은 답을 낸다.** 위반 모선 15개가 같고, 모선별 위반 시간은 최대 4 h 차이 난다.
모선 전압 차는 평균 1.2×10⁻⁵ pu, 최대 3.2×10⁻⁴ pu다. 판정이 갈린 10시간은 모두 한계(1.05 + 10⁻⁴ pu)에서
2×10⁻⁵ pu 안쪽에 있는 경계 사례다. baseline의 결론(전남 서남부 154 kV 주간 과전압, 평택 345 kV 야간 과전압)은
엔진과 무관하다.

비교하는 과정에서 **pandapower 엔진의 모델링 오류를 하나 찾아 고쳤다**(아래 3절). 처음 비교에서는 전압 차가
최대 0.012 pu였다. 원인은 기준(위상각) 모선 190의 발전기가 무효전력 하한을 넘겨 흡수하던 것이었다.

## 1. 같은 모델을 만드는 방법

pypowsybl의 `convert_from_pandapower`는 쓸 수 없었다. 이 변환기는 pandapower `impedance` 요소를 변환하지 않는다.
그래서 서로 다른 전압 모선을 잇는 KPG 선로 346회선이 사라진다. 또 무효전력 한계가 없는 `sgen`을 거부한다.
대신 KPG 데이터에서 IIDM 네트워크를 직접 만들고(`ems.openreac.iidm.build_network`, 탭 제어 없음), 시간별 입력은
pandapower 엔진과 같은 함수로 넣었다.

| 항목 | pandapower 엔진 | OpenLoadFlow 엔진 |
|---|---|---|
| 서로 다른 kV 모선 사이 선로 346회선 | `impedance` (이상 변압기, 탭비 1) | 선로 + 보조 모선 + 1:1 변압기 (x = 10⁻⁵ pu) |
| 같은 kV 선로 400회선, 부하, HVDC 단자, 조상설비 | 같음 | 같음 |
| 경제급전, 기동정지, 수력·양수 출력, 전압 설정값 | `ems.openreac.dispatch` | 같은 함수 |
| 분산 슬랙 | 화력에 Pmax 비례, P 한계는 외부 루프 | `PROPORTIONAL_TO_GENERATION_P_MAX` (수력·양수 제외), P 한계는 OLF 내장 |
| 무효전력 한계 | 직접 구현한 PV↔PQ 외부 루프 (모선 단위, 되돌림 포함) | OLF 내장 (`use_reactive_limits=True`) |
| Newton-Raphson | pandapower (numba) | OLF (Java, JNI) |

## 2. 결과 비교 (8,737 h)

어느 한쪽이라도 제외한 시간은 통계에서 뺐다. 제외 시간은 미수렴이거나, 슬랙이 발전기를 Pmin/Pmax 밖으로 밀어낸 시간이다.

| 항목 | pandapower | OpenLoadFlow | 차이 |
|---|---|---|---|
| 조류계산 수렴 | 8,760 h | 8,737 h | −23 h |
| 통계에서 뺀 시간 | 23 h | 23 h | 같은 23 h |
| 위반 모선이 있는 시간 | 1,469 h | 1,466 h | −3 h |
| 위반 모선 | 15 | 15 | 같은 15개 |
| 모선·시간 합 | 2,923 | 2,917 | −6 |
| 최고 / 최저 전압 | 1.0602 / 0.9681 pu | 1.0602 / 0.9681 pu | < 10⁻⁴ |
| 연간 송전손실 | 6,296.42 GWh | 6,296.34 GWh | −0.001 % (시간별 최대 5.4 MW) |
| 무효전력 한계 발전기 (대·시간) | 84,459 | 84,282 | 일치율 99.97 % |
| 1시간 계산 시간 (중앙값) | 105 ms | **43 ms** | OLF 2.5배 빠름 |

| 전압 차 \|V(OLF) − V(pandapower)\| | 값 |
|---|---|
| 평균 | 1.2×10⁻⁵ pu |
| 99 % | 7×10⁻⁵ pu |
| 최대 | 3.2×10⁻⁴ pu (서천 106, 군산 108 등 충청·전북) |
| 10⁻³ pu를 넘는 모선·시간 | 0 |

결과 파일은 소수 5자리(10⁻⁵ pu)까지 저장하므로, 모선·시간의 절반 이상은 차이가 0으로 나온다.

![전압 차 분포](../results_archive/baseline_2025_olf/compare/fig_dv.png)

![모선별 위반 시간](../results_archive/baseline_2025_olf/compare/fig_violation_hours.png)

**판정이 갈린 시간.** 위반 모선 구성이 다른 시간은 10시간이다. pandapower만 위반인 시간이 4 h(신안), OLF만 위반인 시간이 1 h(평택),
위반 모선 수만 1개 다른 시간이 5 h다. 해당 모선의 전압은 모두 1.0501–1.0502 pu로 판정 경계에 있다
(`compare/compare_hours.csv`). 무효전력 한계 판정이 다른 발전기·시간(0.03 %)에서도 Q 차이는 평균 0.35 Mvar다.
한쪽은 한계값에 정확히 붙이고 다른 쪽은 0.3 Mvar 안쪽에 둔 경우다.

![시간별 최고 전압과 손실 차이](../results_archive/baseline_2025_olf/compare/fig_hourly.png)

**최소출력 과잉 23 h.** 기동 발전기 최소출력 합이 순부하보다 큰 시간(3월 23일, 4월 6일, 5월 4일 등)에 OLF는
수렴하지 않는다. 남는 전력을 Pmin 안에서 나눌 발전기가 없기 때문이다(`FAILED`). pandapower는 해를 내지만
발전기를 Pmin 아래로 최대 11.4 GW 밀어낸 비물리적인 해다. baseline 보고서는 이 23 h를 이미 통계에서 뺐다.
두 엔진이 같은 시간을 문제로 판정한 셈이다.

**계산 시간.** 4개 작업자로 연간 OLF 2분 7초, pandapower 4분 39초가 걸렸다. pandapower는 PV↔PQ 전환을
Python 외부 루프에서 처리하므로 Newton-Raphson을 여러 번 다시 시작한다. OLF는 이 전환을 솔버 안에서 처리한다.

![계산 시간](../results_archive/baseline_2025_olf/compare/fig_runtime.png)

## 3. 비교로 찾은 pandapower 엔진의 오류

처음 비교에서는 40시간(3월 8–9일, 16일, 23일 새벽·낮), 남동부 모선 161–192에서 전압 차가 10⁻³ pu를 넘었다(최대 0.0123 pu).
원인은 기준 모선 190이었다. 이 모선의 G181(Pmax 1,040 MW, Q ±520 Mvar)이 경부하 시간에 무효전력 하한에 걸렸다.

- pandapower 엔진: 기준 모선은 PV로 고정했다. 그래서 G181은 Qmin을 넘어 최대 **−765 Mvar**를 흡수했고(56 h),
  모선 전압은 설정값 1.000 pu를 유지했다.
- OpenLoadFlow: 기준 모선도 PQ로 바꿨다. G181은 −520 Mvar에 고정되고 모선 전압은 1.012 pu로 올라갔다.

분산 슬랙에서는 기준 모선이 위상각만 정하고 P를 정하지 않는다. 그러므로 기준 모선에도 무효전력 한계를 적용하는 것이 맞다.
pandapower 엔진을 이렇게 고쳤다(`BaselineModel._q_limit_step`, `_move_reference`). 기준 모선이 PQ가 되면, 위상 기준을
남은 PV 화력 발전기 중 Pmax가 가장 큰 발전기로 옮긴다.

| 고치기 전 → 후 (pandapower, 8,737 h) | 전 | 후 |
|---|---|---|
| OLF와의 최대 전압 차 | 0.0123 pu | 3.2×10⁻⁴ pu |
| 전압 차 > 10⁻³ pu 모선·시간 | 424 | 0 |
| 위반 모선이 있는 시간 | 1,469 h | 1,469 h |
| 모선·시간 합 | 2,921 | 2,923 (무안 +1, 목포 +1, 3월 9일 8–9시) |

해당 지역에는 위반 모선이 없어서 baseline의 결론은 바뀌지 않았다. 고친 결과로 `results_archive/baseline_2025`와
[baseline 문서](baseline_pandapower.md)를 갱신했다.

## 4. 실행

```bash
pip install -e ".[baseline,baseline-olf]"     # pandapower + pypowsybl (OpenLoadFlow 포함, Java 불필요)
python -m ems.baseline --config configs/baseline_2025.toml     --out results/baseline_2025     --report
python -m ems.baseline --config configs/baseline_2025_olf.toml --out results/baseline_2025_olf --report
python -m ems.baseline.compare --a results/baseline_2025 --b results/baseline_2025_olf \
    --config configs/baseline_2025.toml --out results/baseline_2025_olf/compare
```

| 비교 출력 (`compare/`) | 내용 |
|---|---|
| `compare_summary.csv` | 주요 수치 비교 |
| `compare_gap.json` | 전압 차 통계, 위반 판정 일치 |
| `compare_buses.csv` | 모선별 위반 시간, 최고 전압, 최대 전압 차 |
| `compare_hours.csv` | 위반 모선 구성이 다른 시간 |
| `compare_units.csv` | 무효전력 한계 판정 일치 (발전기·시간) |
| `compare.md`, `fig_*.png` | 표와 그래프 |

OLF 엔진은 `hvdc_q_mode = "case"`와 `"zero"`만 지원한다. `"pv"`(HVDC 단자 전압 조정) 민감도는 pandapower 엔진으로 계산한다.
