# 조류계산 엔진 비교 — pandapower / PowSyBl OpenLoadFlow / MATPOWER 8.1, KPG 193 2025

[baseline 조류계산](baseline_pandapower.md)(전압제어 없음, 기준 0.95–1.05 pu)을 세 엔진으로 계산해 비교했다.
입력, 운전 조건, 판정 기준은 모두 같고 조류계산 엔진만 다르다.

| 엔진 | 버전 | 코드 | 설정 |
|---|---|---|---|
| pandapower | 3.5.6 (numba) | `ems/baseline/network.py` | `configs/baseline_2025.toml` |
| [PowSyBl OpenLoadFlow](https://github.com/powsybl/powsybl-open-loadflow) | pypowsybl 1.17.1 | `ems/baseline/olf.py` | `configs/baseline_2025_olf.toml` |
| [MATPOWER](https://matpower.org) | 8.1 (GNU Octave 8.4, oct2py) | `ems/baseline/mpw.py`, `ems/baseline/matpower/kpg_baseline_pf.m` | `configs/baseline_2025_matpower.toml` |

비교 결과(표·그래프): `results_archive/baseline_2025_engines/`, 엔진별 결과: `results_archive/baseline_2025{,_olf,_matpower}/`.

> 보정 없이 각 엔진을 그대로 쓴 비교는 [엔진 그대로 비교](baseline_native_compare.md)에 있다. pandapower와 MATPOWER는
> 위반 2,671 h, 모선 27개, OpenLoadFlow는 1,468 h, 15개다.

## 결론

**세 엔진의 답은 같다.**

- **pandapower와 MATPOWER**는 사실상 동일하다. 모선 전압 차는 평균 8×10⁻⁷ pu, 최대 1.8×10⁻⁴ pu다.
  위반 판정(모선·시간 2,923개)은 하나도 다르지 않다. 무효전력 한계 판정의 일치율은 99.998 %다.
- **OpenLoadFlow**는 두 엔진과 평균 1×10⁻⁵ pu, 최대 1.6×10⁻⁴ pu 다르다. 이 차이는 솔버가 아니라 OLF용 계통 모델에서
  나온다. 서로 다른 kV를 잇는 선로 끝에 넣은 보조 변압기(x = 10⁻⁵ pu)가 원인이다(4절).
  그 결과 판정 경계(1.0501 pu)에 걸린 12시간에서 위반 모선이 1개씩 적거나 많다.
- 위반 모선 15개, 최고 전압 1.0602 pu(신안), 저전압 0 h는 세 엔진 모두 같다. baseline의 결론은 엔진과 무관하다.
- 비교 과정에서 엔진 구현의 오류를 세 개 찾아 고쳤다(5절). 이 중 둘은 이번 MATPOWER 비교에서 찾았다.

## 1. 같은 모델을 만드는 방법

| 항목 | pandapower | OpenLoadFlow | MATPOWER |
|---|---|---|---|
| 계통 | KPG 케이스를 pandapower 요소로 변환 | KPG 케이스로 IIDM 생성 (`ems.openreac.iidm`) | **KPG MATPOWER 케이스 그대로** |
| 서로 다른 kV 선로 346회선 | `impedance` (이상 변압기) | 선로 + 보조 모선 + 1:1 변압기 95대 (x = 10⁻⁵ pu) | 일반 branch (탭비 0 = 1) |
| 고정 조상설비 | `shunt` | shunt compensator | 모선 Bs |
| 분산 슬랙 (화력, Pmax 비례) | pandapower 내장 + P 한계 외부 루프 | OLF 내장 (`PROPORTIONAL_TO_GENERATION_P_MAX`) | 외부 루프 (Octave) |
| 무효전력 한계 PV↔PQ (되돌림 포함, 기준 모선 포함) | 외부 루프 (Python) | OLF 내장 | 외부 루프 (Octave) |
| Newton-Raphson | pandapower | OLF (Java) | MATPOWER `newtonpf` |

경제급전, 기동정지, 수력·양수 출력, 전압 설정값, HVDC 단자 주입은 세 엔진 모두 같은 Python 코드로 계산한다.

**MATPOWER 엔진.** MATPOWER의 `runpf`는 그대로 쓸 수 없었다. 이유는 두 가지다.
① 분산 슬랙이 없다(단일 슬랙만 지원).
② `pf.enforce_q_lims`가 MATPOWER 방식이다. 한계를 넘은 발전기를 PQ로 바꾼 뒤 다시 PV로 되돌리지 않는다. pandapower에서
같은 방식을 썼을 때 위반 시간이 2,683 h로 부풀려졌다([baseline 문서](baseline_pandapower.md) 1절).
그래서 MATPOWER의 Newton-Raphson(`newtonpf`)과 결과 정리(`pfsoln`)는 그대로 쓰고, 그 바깥에 pandapower 엔진과 같은
외부 루프를 Octave로 짰다(`kpg_baseline_pf.m`).

- **분산 슬랙:** 기준 모선의 불일치를 Pmax 비례로 다시 나눈다. Pmin/Pmax를 넘은 발전기는 한계에 고정한다. 불일치가 10⁻⁴ MW 아래가 될 때까지 반복한다.
- **무효전력 한계:** 모선 단위로 PV↔PQ를 전환하고, PV로의 되돌림은 최대 3회까지 허용한다.
- **기준 모선:** 기준 모선이 한계에 걸리면 위상 기준을 다른 PV 발전기로 옮긴다.

Python은 시간마다 케이스를 만들어 oct2py로 넘긴다.

## 2. 결과 비교 (8,737 h)

어느 한 엔진이라도 제외한 시간은 통계에서 뺐다. 제외 시간은 미수렴이거나, 슬랙이 발전기를 Pmin/Pmax 밖으로 밀어낸 시간이다.
제외 시간은 세 엔진 모두 같은 23 h(최소출력 과잉)다.

| 항목 | pandapower | OpenLoadFlow | MATPOWER |
|---|---|---|---|
| 조류계산 수렴 | 8,760 h | 8,737 h | 8,758 h |
| 통계에서 뺀 시간 | 23 h | 23 h | 23 h (같은 시간) |
| 위반 모선이 있는 시간 | 1,469 h | 1,465 h | 1,469 h |
| 위반 모선 | 15 | 15 | 15 (같은 모선) |
| 모선·시간 합 | 2,923 | 2,913 | 2,923 |
| 최고 / 최저 전압 | 1.0602 / 0.9681 pu | 1.0602 / 0.9681 pu | 1.0602 / 0.9681 pu |
| 연간 송전손실 | 6,296.42 GWh | 6,296.89 GWh | 6,296.30 GWh |
| 무효전력 한계 발전기 (대·시간) | 84,459 | 84,313 | 84,455 |
| 1시간 계산 시간 (중앙값 / 99 %) | 105 / 242 ms | **39** / 73 ms | 67 / 112 ms |
| 연간 계산 시간 (4 작업자) | 4분 39초 | 1분 55초 | 2분 55초 |

| 엔진 쌍 | 평균 \|ΔV\| | 99 % | 최대 | 위반 모선·시간 불일치 | 손실 차 (시간별 최대) | Q 한계 판정 일치 |
|---|---|---|---|---|---|---|
| MATPOWER − pandapower | **8×10⁻⁷ pu** | 1×10⁻⁵ | 1.8×10⁻⁴ | **0** | 1.1 MW | 99.998 % |
| OpenLoadFlow − pandapower | 1.0×10⁻⁵ pu | 5×10⁻⁵ | 1.6×10⁻⁴ | 12 (11 / 1) | 1.0 MW | 99.97 % |
| MATPOWER − OpenLoadFlow | 1.0×10⁻⁵ pu | 5×10⁻⁵ | 1.0×10⁻⁴ | 12 (1 / 11) | 0.36 MW | 99.97 % |

결과 파일은 소수 5자리(10⁻⁵ pu)까지 저장하므로, 1×10⁻⁵ pu 아래의 차이는 0으로 나온다.
pandapower와 MATPOWER는 모선·시간의 93 %에서 저장값이 같다.

![전압 차 분포](../results_archive/baseline_2025_engines/fig_dv.png)

![모선별 위반 시간](../results_archive/baseline_2025_engines/fig_violation_hours.png)

**판정이 갈린 시간.** 위반 모선 구성이 엔진마다 다른 시간은 12시간이다. 모두 OLF만 다르다(신안·완도·강진·해남에서 1개 적음,
10월 27일 1시 평택에서 1개 많음). 해당 모선의 전압은 모두 1.0501 pu 부근으로 판정 경계에 있다
(`compare_hours.csv`).

![시간별 최고 전압과 손실 차이](../results_archive/baseline_2025_engines/fig_hourly.png)

**최소출력 과잉 23 h.** 기동 발전기 최소출력 합이 순부하보다 큰 시간에는 엔진마다 결과가 다르다.

- **OpenLoadFlow:** 23 h 모두 수렴하지 않는다. 남는 전력을 Pmin 안에서 나눌 수 없기 때문이다.
- **MATPOWER:** 2 h(5월 4일 12–13시)에서 수렴하지 않는다.
- **pandapower:** 모두 해를 낸다.

수렴한 해도 발전기를 Pmin 아래로 밀어낸 비물리적인 해다. 엔진 사이 전압 차도 최대 0.12 pu로 크다. baseline 보고서는
이 23 h를 통계에서 이미 뺐다.

**계산 시간.** OLF는 PV↔PQ 전환을 솔버 안에서 처리하므로 가장 빠르다. MATPOWER와 pandapower는 외부 루프마다
Newton-Raphson을 다시 시작한다. MATPOWER는 Octave와의 데이터 교환(시간당 1회, 파일 경유)을 포함해도 pandapower보다
1.6배 빠르다.

![계산 시간](../results_archive/baseline_2025_engines/fig_runtime.png)

## 3. pandapower와 MATPOWER가 일치하는 이유

두 엔진은 같은 외부 루프 논리를 쓰고, 계통 모델도 같다. pandapower `impedance`와 MATPOWER branch(탭비 1)는 수식이 같다.
남은 차이는 두 가지다.

- **수렴 허용오차:** pandapower 10⁻⁶ MVA, MATPOWER 10⁻⁸ pu(= 10⁻⁶ MVA). 차이는 10⁻⁷ pu 수준이다.
- **PQ로 바뀐 발전기의 슬랙 분담:** pandapower에서는 PQ로 바뀐 발전기가 고정 출력의 `sgen`으로 대체되어
  슬랙 분담에서 빠진다. MATPOWER(와 OLF)에서는 계속 분담한다. 시간별 손실 차 최대 1.1 MW와
  전압 차 최대 1.8×10⁻⁴ pu는 이 차이에서 나오는 것으로 보인다(개별 시간까지 확인하지는 않았다).

## 4. OpenLoadFlow만 다른 이유 — 보조 변압기

IIDM에서는 선로가 같은 전압 레벨 안에서만 이어질 수 있다. 그래서 서로 다른 kV를 잇는 선로는 끝에 보조 모선과
1:1 변압기(95대, x = 10⁻⁵ pu)를 넣었다. 이 변압기의 작은 리액턴스가 무효전력 조류에 비례하는 전압 강하를 만든다.
4개 시간에 보조 변압기 임피던스를 1/1000로 줄여 계산해 봤다. 그러자 OLF와 MATPOWER의 차이가 평균 1×10⁻⁵에서
2×10⁻⁶ pu로, 최대 6×10⁻⁵에서 7×10⁻⁶ pu로 줄었다. OLF의 수렴 기준을 강화하는 것으로는 차이가 줄지 않았다
(`slackBusPMaxMismatch` 1 → 0.001 MW, `newtonRaphsonConvEpsPerEq` 10⁻⁴ → 10⁻⁸). OLF 결과는
`ems.openreac`(OpenReac 전압 최적화)와 같은 계통 모델을 쓰도록 x = 10⁻⁵ pu를 그대로 두었다.

## 5. 비교로 찾아 고친 오류

| # | 엔진 | 증상 | 원인 | 수정 |
|---|---|---|---|---|
| 1 | pandapower | OLF와 남동부(모선 161–192) 전압 차 최대 0.012 pu, 40 h | 기준 모선 190의 G181이 Qmin(−520 Mvar)을 넘어 최대 −765 Mvar 흡수(56 h). 기준 모선을 PV로 고정했기 때문 | 분산 슬랙에서는 기준 모선에도 Q 한계를 적용하고, 위상 기준을 다른 PV 발전기로 옮김 |
| 2 | OpenLoadFlow | 손실 차 최대 5.4 MW (1,194 h에서 1 MW 초과). 슬랙이 큰 시간에 소형 발전기가 더 많이 분담 | `PROPORTIONAL_TO_GENERATION_P_MAX`의 분담 계수는 **Pmax / droop**다. `activePowerControl`의 droop를 Pmax로 넣어 모든 발전기가 같은 양을 분담했다 | droop를 모든 발전기에 같은 값(4)으로 넣음. OLF 손실 차 최대 1.0 MW로 감소 |
| 3 | MATPOWER (새로 만든 엔진) | 3월 9일 16시 G107이 Pmax(1,022 MW)를 넘어 1,095 MW, 손실 차 5.3 MW | 위상 기준이 발전기 2대가 있는 모선 75(G107, G109)의 G109로 옮겨가자, `pfsoln`이 기준 모선 불일치를 그 모선의 **첫 발전기** G107에 몰아줬다. 불일치를 G109에서만 읽어 분산 슬랙이 멈췄다 | 불일치를 기준 모선의 발전기 합으로 계산 |

오류 1은 [이전 비교](baseline_pandapower.md) 때 고쳐 baseline 결과에 반영했다. 오류 2는 OLF 결과만 바꿨다
(OLF 위반 1,466 → 1,465 h, 모선·시간 2,917 → 2,913).

## 6. 실행

```bash
pip install -e ".[baseline,baseline-olf,baseline-matpower]"   # pandapower, pypowsybl, matpower(소스) + oct2py
sudo apt-get install -y octave                                 # MATPOWER용 GNU Octave (8.x에서 확인)
python -m ems.baseline --config configs/baseline_2025.toml          --out results/baseline_2025          --report
python -m ems.baseline --config configs/baseline_2025_olf.toml      --out results/baseline_2025_olf      --report
python -m ems.baseline --config configs/baseline_2025_matpower.toml --out results/baseline_2025_matpower --report
python -m ems.baseline.compare --config configs/baseline_2025.toml --out results/baseline_2025_engines \
    --runs results/baseline_2025 results/baseline_2025_olf results/baseline_2025_matpower
```

`pip install matpower`는 MATPOWER 8.1 소스를 함께 설치한다. 다른 MATPOWER 설치를 쓰려면 `MATPOWER_PATH`를 지정한다.

| 비교 출력 | 내용 |
|---|---|
| `compare_summary.csv` | 엔진별 주요 수치 |
| `compare_pairs.csv` | 엔진 쌍별 전압 차, 위반·Q 한계 판정 일치, 손실 차 |
| `compare_buses.csv` | 모선별 엔진별 위반 시간·최고 전압, 쌍별 최대 전압 차 |
| `compare_hours.csv` | 위반 모선 구성이 엔진마다 다른 시간 |
| `compare.md`, `fig_*.png` | 표와 그래프 |

OLF 엔진은 `hvdc_q_mode = "case"`와 `"zero"`만 지원한다. MATPOWER 엔진은 `"pv"`도 지원한다.
