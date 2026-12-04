# 조류계산 엔진 비교: pandapower vs OpenLoadFlow (KPG 193, 2025)

같은 입력(부하·재생에너지·수력/양수·기동정지·경제급전·전압 설정값)과 같은 기준(0.95–1.05 pu)으로 1년 8,760시간을 두 엔진에서 계산한 결과. 어느 한쪽이라도 제외한 시간(미수렴, 또는 slack이 발전기를 Pmin/Pmax 밖으로 밀어낸 시간)은 모든 통계에서 뺐다.

## 요약

| metric | pandapower | OpenLoadFlow | difference |
|---|---|---|---|
| converged hours | 8,760 | 8,737 | -23 |
| excluded hours | 23 | 23 | 0 |
| hours with a violation | 1,469 | 1,466 | -3 |
| violating buses | 15 | 15 | 0 |
| violating bus-hours | 2,923 | 2,917 | -6 |
| Vmax (pu) | 1.0602 | 1.0602 | 0 |
| Vmin (pu) | 0.9681 | 0.9681 | -0.0000 |
| losses (GWh) | 6,296.42 | 6,296.34 | -0.0851 |
| Q-limited unit-hours | 84,459 | 84,282 | -177 |
| mean slack (MW) | 17.58 | 17.57 | -0.0059 |
| median seconds per hour | 0.1047 | 0.0427 | -0.0620 |

| 항목 | 값 |
|---|---|
| hours compared | 8,737 |
| mean \|dV\| (pu) | 1.18e-05 |
| p99 \|dV\| (pu) | 7.00e-05 |
| max \|dV\| (pu) | 3.20e-04 |
| bus-hours \|dV\| > 1e-3 pu | 0 |
| violating bus-hours in both | 2,915 |
| violating bus-hours only pandapower | 8 |
| violating bus-hours only OpenLoadFlow | 2 |
| hours with a violation in both | 1,465 |
| hours with a violation only pandapower | 4 |
| hours with a violation only OpenLoadFlow | 1 |
| max \|losses gap\| (MW) | 5.36 |

![](fig_dv.png)

![](fig_violation_hours.png)

## 모선별 위반 시간

| 모선 | kv | hours_pandapower | hours_OpenLoadFlow | hours_both | hours_diff | vmax_pandapower | vmax_OpenLoadFlow | max_abs_dv_pu |
|---|---|---|---|---|---|---|---|---|
| 신안(139) | 154 | 1005 | 1001 | 1001 | -4 | 1.0602 | 1.0602 | 7.0e-05 |
| 평택(51) | 345 | 539 | 541 | 539 | 2 | 1.0589 | 1.0589 | 1.5e-04 |
| 무안(132) | 154 | 239 | 239 | 239 | 0 | 1.0552 | 1.0552 | 7.0e-05 |
| 함평(129) | 154 | 224 | 224 | 224 | 0 | 1.0553 | 1.0553 | 7.0e-05 |
| 해남(143) | 154 | 168 | 167 | 167 | -1 | 1.0547 | 1.0547 | 7.0e-05 |
| 장흥(140) | 154 | 146 | 146 | 146 | 0 | 1.0536 | 1.0536 | 8.0e-05 |
| 강진(141) | 154 | 145 | 144 | 144 | -1 | 1.0539 | 1.0539 | 8.0e-05 |
| 목포(135) | 154 | 123 | 123 | 123 | 0 | 1.0544 | 1.0544 | 8.0e-05 |
| 보성(138) | 154 | 111 | 111 | 111 | 0 | 1.0524 | 1.0524 | 8.0e-05 |
| 완도(145) | 154 | 70 | 68 | 68 | -2 | 1.0553 | 1.0553 | 7.0e-05 |
| 영암(136) | 345 | 51 | 51 | 51 | 0 | 1.0521 | 1.0521 | 9.0e-05 |
| 고흥(142) | 154 | 51 | 51 | 51 | 0 | 1.0513 | 1.0513 | 9.0e-05 |
| 진도(144) | 154 | 49 | 49 | 49 | 0 | 1.0542 | 1.0542 | 8.0e-05 |
| 화순(130) | 345 | 1 | 1 | 1 | 0 | 1.0501 | 1.0501 | 9.0e-05 |
| 순창(120) | 154 | 1 | 1 | 1 | 0 | 1.0504 | 1.0504 | 8.0e-05 |

## 위반 모선 구성이 다른 시간

| timestamp | n_pandapower | n_OpenLoadFlow | buses_differing | max_excess_differing_pu | max_abs_dv_pu |
|---|---|---|---|---|---|
| 04-08 15시 | 1 | 0 | 신안(139) | +0.00011 | 6.0e-05 |
| 04-14 12시 | 5 | 4 | 강진(141) | +0.00011 | 6.0e-05 |
| 05-02 16시 | 7 | 6 | 해남(143) | +0.00011 | 3.0e-05 |
| 05-11 14시 | 3 | 4 | 평택(51) | +0.00011 | 3.0e-05 |
| 05-18 09시 | 10 | 9 | 완도(145) | +0.00011 | 4.0e-05 |
| 05-25 15시 | 4 | 3 | 완도(145) | +0.00011 | 4.0e-05 |
| 06-28 14시 | 1 | 0 | 신안(139) | +0.00011 | 6.0e-05 |
| 10-27 01시 | 0 | 1 | 평택(51) | +0.00012 | 4.0e-05 |
| 11-11 09시 | 1 | 0 | 신안(139) | +0.00011 | 6.0e-05 |
| 12-22 14시 | 1 | 0 | 신안(139) | +0.00011 | 9.0e-05 |

판정이 갈린 모선-시간은 모두 한계(1.05 pu + 1e-4) 바로 근처에 있다 (`max_excess_differing_pu`).

## 무효전력 한계 도달 (발전기-시간)

| metric | value |
|---|---|
| unit-hours in both runs | 937,110 |
| unit-hours only in pandapower | 0 |
| unit-hours only in OpenLoadFlow | 0 |
| Q-limited in both | 84,213 |
| Q-limited only in pandapower | 246 |
| Q-limited only in OpenLoadFlow | 69 |
| agreement (%) | 99.97 |
| mean \|dQ\| (Mvar) | 0.16 |
| p99 \|dQ\| (Mvar) | 1.27 |

![](fig_hourly.png)

![](fig_runtime.png)
