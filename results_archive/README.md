# 연간 계산 결과 보관본 (2025년, 8,760시간)

`results/`는 git에서 제외되므로 최종 결과만 여기에 보관한다. 일별 중간 파일(`parts/`)은 제외했다.

| 폴더 | 내용 | 생성 코드 / 설정 |
|---|---|---|
| `vsc_2025/` | 2단계 AC-OPF + DP (PYPOWER) | 커밋 `bd06cfa`, `configs/vsc_2025.toml` |
| `vsc_2025_band095/` | 같은 계산, 운영대역 0.95–1.05 pu (모든 전압) | 커밋 `544efc8`, `configs/vsc_2025_band095.toml` |

| 파일 | 내용 |
|---|---|
| `summary.json` | 연간 요약(손실, 대역 위반 시간, 완화 단계별 시간 수, 조상설비 조작 횟수) |
| `hourly_summary.csv` | 시간별 요약 |
| `shunt_schedule.csv` | 개폐형 조상설비 시간별 단계 |
| `generator_voltage_schedule.csv.gz` | 발전기 시간별 전압 설정값 |
| `bus_voltage.csv.gz` | 조류계산 모선 전압 (시간 × 모선) |

다시 만들기: `python -m ems.vsc --config configs/vsc_2025.toml --workers 4 --out results/vsc_2025` (4코어 약 2시간),
`--config configs/vsc_2025_band095.toml --out results/vsc_2025_band095` (2코어 약 4시간)
