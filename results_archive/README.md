# 연간 계산 결과 보관본 (2025년, 8,760시간)

`results/`는 git에서 제외되므로 최종 결과만 여기에 보관한다. 일별 중간 파일(`parts/`)은 제외했다.

| 폴더 | 내용 | 생성 코드 / 설정 |
|---|---|---|
| `openreac_tap_2025/` | OpenReac(Pyomo/Ipopt) + OLTC 130대(이전 배치 `to_bus`), 운영대역 1.00–1.04 pu, 1차 OPF → DP 이산화 → 2차 OPF | 커밋 `f2a64a9`, `configs/openreac_2025.toml` |
| `openreac_baseline_2025/` | 조작 없음 기준(경제급전, 조상설비 개방, 케이스 전압 설정값). 보조 변압기 이상 변압기(OLTC 없음) — 탭 제어 결과와 계통 모델이 다름 | 커밋 `2868af5`, `mode = "baseline"` |
| `openreac_tap_2025_band095/` | 운영대역 0.95–1.05 pu(모든 전압), 보조 변압기 선로 전압 기준 배치(95대) — 문서 10절 | 커밋 `421febc`, `configs/openreac_2025_band095.toml` |
| `openreac_baseline_2025_band095/` | 같은 계통(95대, 탭 중립)의 조작 없음 기준 | 같은 설정, `--mode baseline` |
| `lossmin_sample_2025/{alpha0,lossmin}/` | 손실 최소화 시험: 계절별 1주(28일)의 α = 0(현재)과 α = 1(손실 최소). 문서 9절 | `configs/openreac_2025.toml`, `configs/openreac_2025_lossmin.toml`, `--days 15-21,105-111,196-202,288-294` |
| `baseline_2025/` | 조작 없음 기준, **pandapower**, 위반 판정 0.95–1.05 pu(모든 전압), 원 케이스 계통(이상 변압기). 위반 표·그래프 `report/` — `docs/baseline_pandapower.md` | `ems.baseline`, `configs/baseline_2025.toml` |
| `baseline_2025_olf/` | 같은 계산, **PowSyBl OpenLoadFlow** 엔진 | `configs/baseline_2025_olf.toml` |
| `baseline_2025_matpower/` | 같은 계산, **MATPOWER 8.1** 엔진 (GNU Octave) | `configs/baseline_2025_matpower.toml` |
| `baseline_2025_engines/` | 세 엔진 비교 표·그래프 — `docs/baseline_engine_compare.md` | `python -m ems.baseline.compare --runs ...` |
| `native_2025/{pandapower,olf,matpower,pandapower_dslack}/` | 보정 없이 **각 엔진 그대로** (단일 슬랙, `native = true`; `_dslack`은 pandapower 내장 분산 슬랙). 발전기 결과 포함 | `configs/native/native_2025_*.toml` |
| `native_2025/matpower_{q0,q2}/` | MATPOWER `runpf` 그대로, `pf.enforce_q_lims` = 0 (한계 무시), 2 (한 대씩 전환). 값 1은 `native_2025/matpower/` | `configs/native/native_2025_matpower_{q0,q2}.toml` |
| `native_2025/compare_qlims/` | `pf.enforce_q_lims` 0 / 1 / 2와 OLF 비교 표·그래프 — `docs/enforce_q_lims_compare.md` | `python -m ems.baseline.compare --runs ...` |
| `native_2025/compare_{single,dslack}/` | 엔진 그대로 비교 표·그래프 — `docs/baseline_native_compare.md`. OLF 분산 슬랙은 `baseline_2025_olf/`와 같음 | `python -m ems.baseline.compare --runs ...` |
| `shunt_relief_2025-12-22_14/` | baseline 위반 최소 시간(2025-12-22 14시)을 조상설비 조작만으로 해소 — 최소 조작 대수 탐색, `docs/shunt_relief.md` | `python -m ems.baseline.shunt_relief --timestamp "2025-12-22 14:00"` |
| `shunt_relief_2025-05-04_08_matpower/` | baseline 위반 최대 시간(2025-05-04 8시)의 조상설비 단계별 조작, 최소 조작 탐색(3대까지), 가상 리액터 민감도 (MATPOWER) — `docs/shunt_relief_max.md` | `python -m ems.baseline.shunt_relief --config configs/baseline_2025_matpower.toml --timestamp "2025-05-04 08:00" --hypothetical 136:-800 --hypothetical 51:-400` |
| `shunt_relief_year_2025_matpower/` | baseline 위반 1,469 h 전체를 조상설비만으로 해소 (최소 조작, 미해소 시간은 baseline 유지, MATPOWER) — `docs/shunt_relief_year.md` | `python -m ems.baseline.shunt_relief_year --config configs/baseline_2025_matpower.toml --workers 4 --validate 12` |
| `q_rounds_2025-06-09_19_matpower/` | MATPOWER 기본 `runpf`의 무효전력 한계 처리를 라운드별로 재현한 가짜 과전압 예 (광양·여수·순천), 보정 엔진과 비교 — `docs/fake_overvoltage_example.md` | `python -m ems.baseline.q_rounds --timestamp "2025-06-09 19:00"` |
| `q_rounds_2025-06-09_19_matpower_q2/` | 같은 시간을 `pf.enforce_q_lims = 2`(한 대씩 전환)로 라운드별 재현 — 순천 수력을 먼저 고정해 광양은 끝까지 PV, 위반 없음. `docs/enforce_q_lims_compare.md` | `python -m ems.baseline.q_rounds --timestamp "2025-06-09 19:00" --native-config configs/native/native_2025_matpower_q2.toml --watch 133,134,137 --q-bus 134` |
| `baseline_2025_hvdc_pv/` | 같은 계산, HVDC 단자가 케이스 전압 설정값을 유지(민감도). 발전기 결과는 생략 | `configs/baseline_2025_hvdc_pv.toml` |

| 파일 | 내용 |
|---|---|
| `summary.json` | 연간 요약 |
| `hourly_summary.csv` | 시간별 요약(OPF 상태, 손실, 대역 위반 모선 수 등) |
| `shunt_schedule.csv` | 개폐형 조상설비 시간별 단계 |
| `tap_schedule.csv.gz` | 변압기 시간별 탭 위치 (탭 제어 결과만) |
| `generator_results.csv.gz` | (`baseline_2025`, `_olf`, `_matpower`) 발전기 시간별 P, Q, 전압 설정값, Q 한계 도달 여부 |
| `report/` | (`baseline_*`) 위반 모선·구간 표(CSV), `report.md`, 그래프 |
| `generator_voltage_schedule.csv.gz` | 발전기 시간별 전압 설정값 |
| `bus_voltage.csv.gz` | OpenLoadFlow 모선 전압 (시간 × 모선) |

강화학습(`claude/rl-voltage-control`)의 모방학습과 `--schedule` 비교는 `openreac_tap_2025/`를 읽는다:
`ln -s ../results_archive/openreac_tap_2025 results/openreac_tap_2025`

다시 만들기: `python -m ems.openreac --config configs/openreac_2025.toml --workers 4 --out results/openreac_tap_2025`
(1·2차 OPF, 4코어로 수 시간, `IPOPT_EXECUTABLE` 필요)
