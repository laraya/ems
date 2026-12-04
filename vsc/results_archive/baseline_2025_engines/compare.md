# 조류계산 엔진 비교: pandapower / OpenLoadFlow / MATPOWER (KPG 193, 2025)

같은 입력(부하·재생에너지·수력/양수·기동정지·경제급전·전압 설정값)과 같은 기준(0.95–1.05 pu)으로 1년 8,760시간을 각 엔진에서 계산한 결과. 어느 한 엔진이라도 제외한 시간(미수렴, 또는 slack이 발전기를 Pmin/Pmax 밖으로 밀어낸 시간)은 모든 통계에서 뺐다 (비교 8,737 h).

## 엔진별 요약

| metric | pandapower | OpenLoadFlow | MATPOWER |
|---|---|---|---|
| converged hours | 8,760 | 8,737 | 8,758 |
| excluded hours | 23 | 23 | 23 |
| hours with a violation | 1,469 | 1,465 | 1,469 |
| violating buses | 15 | 15 | 15 |
| violating bus-hours | 2,923 | 2,913 | 2,923 |
| Vmax (pu) | 1.0602 | 1.0602 | 1.0602 |
| Vmin (pu) | 0.9681 | 0.9681 | 0.9681 |
| losses (GWh) | 6,296.42 | 6,296.89 | 6,296.30 |
| Q-limited unit-hours | 84,459 | 84,313 | 84,455 |
| mean slack (MW) | 17.58 | 17.66 | 17.57 |
| median seconds per hour | 0.1047 | 0.0390 | 0.0667 |
| unit-hours at a Q limit on the wrong side of V set-point | 0 | 0 | 0 |
| hours with such a unit | 0 | 0 | 0 |
| max |V - Vset| at a Q limit (wrong side, pu) | 0 | 0 | 0 |
| unit-hours with Q outside limits (> 1 Mvar) | 0 | 0 | 0 |
| unit-hours with P outside Pmin / Pmax | 1 | 0 | 0 |
| max P above Pmax (MW) | 0 | 0 | 1.0e-03 |
| max P below Pmin (MW) | 2.0735 | 0 | 9.7e-04 |

## 엔진 쌍별 비교

| 항목 | OpenLoadFlow − pandapower | MATPOWER − pandapower | MATPOWER − OpenLoadFlow |
|---|---|---|---|
| mean_abs_dv_pu | 9.9e-06 | 8.3e-07 | 1.0e-05 |
| p99_abs_dv_pu | 5.0e-05 | 1.0e-05 | 5.0e-05 |
| max_abs_dv_pu | 1.6e-04 | 1.8e-04 | 1.0e-04 |
| bus_hours_dv_gt_1e-3 | 0 | 0 | 0 |
| violating_bus_hours_both | 2,912 | 2,923 | 2,912 |
| violating_bus_hours_only_first | 11 | 0 | 1 |
| violating_bus_hours_only_second | 1 | 0 | 11 |
| violation_hours_differing | 6 | 0 | 6 |
| max_abs_losses_gap_mw | 1.0347 | 1.1035 | 0.3617 |
| mean_losses_gap_mw | 0.0534 | -0.0134 | -0.0668 |
| unit_hours_missing | 0 | 0 | 0 |
| q_limit_agreement_pct | 99.97 | 100.00 | 99.97 |
| q_limited_only_first | 200 | 11 | 51 |
| q_limited_only_second | 54 | 7 | 193 |
| mean_abs_dq_mvar | 0.1279 | 8.8e-03 | 0.1272 |

`only_first` / `only_second`는 쌍 이름(두 번째 − 첫 번째)의 첫 번째 / 두 번째 엔진에서만 해당하는 경우다.

![](fig_dv.png)

![](fig_violation_hours.png)

## 모선별 위반 시간

| 모선 | kv | hours_pandapower | hours_OpenLoadFlow | hours_MATPOWER | hours_all | vmax_pandapower | vmax_OpenLoadFlow | vmax_MATPOWER | max_abs_dv OpenLoadFlow − pandapower | max_abs_dv MATPOWER − pandapower | max_abs_dv MATPOWER − OpenLoadFlow |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 신안(139) | 154 | 1005 | 1000 | 1005 | 1000 | 1.0602 | 1.0602 | 1.0602 | 4.0e-05 | 2.0e-05 | 4.0e-05 |
| 평택(51) | 345 | 539 | 540 | 539 | 539 | 1.0589 | 1.0589 | 1.0589 | 3.0e-05 | 4.0e-05 | 3.0e-05 |
| 무안(132) | 154 | 239 | 239 | 239 | 239 | 1.0552 | 1.0552 | 1.0552 | 4.0e-05 | 2.0e-05 | 4.0e-05 |
| 함평(129) | 154 | 224 | 224 | 224 | 224 | 1.0553 | 1.0553 | 1.0553 | 4.0e-05 | 3.0e-05 | 4.0e-05 |
| 해남(143) | 154 | 168 | 167 | 168 | 167 | 1.0547 | 1.0547 | 1.0547 | 4.0e-05 | 2.0e-05 | 4.0e-05 |
| 장흥(140) | 154 | 146 | 146 | 146 | 146 | 1.0536 | 1.0536 | 1.0536 | 4.0e-05 | 3.0e-05 | 3.0e-05 |
| 강진(141) | 154 | 145 | 143 | 145 | 143 | 1.0539 | 1.0539 | 1.0539 | 4.0e-05 | 3.0e-05 | 4.0e-05 |
| 목포(135) | 154 | 123 | 123 | 123 | 123 | 1.0544 | 1.0544 | 1.0544 | 4.0e-05 | 3.0e-05 | 4.0e-05 |
| 보성(138) | 154 | 111 | 111 | 111 | 111 | 1.0524 | 1.0524 | 1.0524 | 3.0e-05 | 4.0e-05 | 3.0e-05 |
| 완도(145) | 154 | 70 | 67 | 70 | 67 | 1.0553 | 1.0553 | 1.0553 | 4.0e-05 | 3.0e-05 | 4.0e-05 |
| 영암(136) | 345 | 51 | 51 | 51 | 51 | 1.0521 | 1.0521 | 1.0521 | 2.0e-05 | 2.0e-05 | 2.0e-05 |
| 고흥(142) | 154 | 51 | 51 | 51 | 51 | 1.0513 | 1.0513 | 1.0513 | 3.0e-05 | 4.0e-05 | 3.0e-05 |
| 진도(144) | 154 | 49 | 49 | 49 | 49 | 1.0542 | 1.0542 | 1.0542 | 4.0e-05 | 3.0e-05 | 3.0e-05 |
| 화순(130) | 345 | 1 | 1 | 1 | 1 | 1.0501 | 1.0501 | 1.0501 | 2.0e-05 | 1.0e-05 | 2.0e-05 |
| 순창(120) | 154 | 1 | 1 | 1 | 1 | 1.0504 | 1.0504 | 1.0504 | 3.0e-05 | 3.0e-05 | 2.0e-05 |

## 위반 모선 구성이 엔진마다 다른 시간

| timestamp | n_pandapower | n_OpenLoadFlow | n_MATPOWER | buses_differing | max_v_differing_pu | max_abs_dv_pu |
|---|---|---|---|---|---|---|
| 04-06 16시 | 6 | 5 | 6 | 완도(145) | 1.05011 | 4.0e-05 |
| 04-08 15시 | 1 | 0 | 1 | 신안(139) | 1.05011 | 4.0e-05 |
| 04-14 12시 | 5 | 4 | 5 | 강진(141) | 1.05011 | 5.0e-05 |
| 05-02 16시 | 7 | 6 | 7 | 해남(143) | 1.05011 | 3.0e-05 |
| 05-18 09시 | 10 | 9 | 10 | 완도(145) | 1.05011 | 3.0e-05 |
| 05-25 15시 | 4 | 3 | 4 | 완도(145) | 1.05011 | 4.0e-05 |
| 05-26 15시 | 1 | 0 | 1 | 신안(139) | 1.05012 | 3.0e-05 |
| 06-28 14시 | 1 | 0 | 1 | 신안(139) | 1.05011 | 5.0e-05 |
| 10-27 01시 | 0 | 1 | 0 | 평택(51) | 1.05012 | 3.0e-05 |
| 11-09 11시 | 6 | 5 | 6 | 강진(141) | 1.05011 | 8.0e-05 |
| 11-11 09시 | 1 | 0 | 1 | 신안(139) | 1.05011 | 5.0e-05 |
| 12-22 14시 | 1 | 0 | 1 | 신안(139) | 1.05011 | 7.0e-05 |

![](fig_hourly.png)

![](fig_runtime.png)
