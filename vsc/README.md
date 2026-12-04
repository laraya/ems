# ems
Power System Energy Management System

## 조작 없음 기준(baseline) 조류계산 — pandapower

전압제어 없이(케이스 발전기 전압, 개폐형 조상설비 개방) 2025년 8,760시간 조류계산을 pandapower로 돌리고,
0.95–1.05 pu를 벗어나는 모선과 구간을 표·그래프로 정리한다. 결과와 해석은
[docs/baseline_pandapower.md](docs/baseline_pandapower.md) 참고.

```bash
pip install -e ".[baseline,test]"
python -m ems.baseline --config configs/baseline_2025.toml --out results/baseline_2025 --report
```

같은 계산을 [PowSyBl OpenLoadFlow](https://github.com/powsybl/powsybl-open-loadflow)와
[MATPOWER 8.1](https://matpower.org)(GNU Octave)로도 돌려 비교했다. 세 엔진 모두 위반 모선 15개가 같고,
MATPOWER와 pandapower는 위반 판정까지 완전히 일치한다:
[docs/baseline_engine_compare.md](docs/baseline_engine_compare.md).
이때 pandapower와 MATPOWER에는 무효전력 한계 되돌림 등의 외부 루프를 넣었다. 보정 없이 각 엔진을 그대로 쓰면
pandapower와 MATPOWER는 위반 2,671 h, 모선 27개로 과대 평가하고, OpenLoadFlow만 1,468 h, 15개를 낸다:
[docs/baseline_native_compare.md](docs/baseline_native_compare.md).
과대 평가가 생기는 과정을 한 시간(2025-06-09 19시)에 대해 라운드별로 따라간 예:
[docs/fake_overvoltage_example.md](docs/fake_overvoltage_example.md).
MATPOWER의 `pf.enforce_q_lims`, `cpf.enforce_q_lims` 옵션 설명: [docs/matpower_enforce_q_lims.md](docs/matpower_enforce_q_lims.md).
`runpf`만으로 `pf.enforce_q_lims` = 0 / 1 / 2를 비교하면 위반 1,220 h(한계 초과 해) / 2,671 h / 1,466 h(OLF와 거의 같음)다:
[docs/enforce_q_lims_compare.md](docs/enforce_q_lims_compare.md).

baseline에서 위반이 가장 작은 시간(2025-12-22 14시, 신안 1.05011 pu)은 OPF 없이 조상설비만 조작해도 해소된다.
모든 조합을 조류계산으로 확인한 결과, 영암 리액터 1대 투입이 최소 조작이다:
[docs/shunt_relief.md](docs/shunt_relief.md).
위반이 가장 큰 시간(2025-05-04 8시, 13개 모선, MATPOWER)은 조상설비 조합 7,630가지 어느 것으로도 다 해소되지 않는다.
영암 리액터가 최선이지만 신안·평택 2개 모선이 남는다: [docs/shunt_relief_max.md](docs/shunt_relief_max.md).
위반이 있는 1,469 h 전체에 적용하면(MATPOWER) 935 h(64 %)가 영암 리액터 1대로 해소되고, 534 h는 해소되지 않는다.
미해소 534 h 중 530 h는 근처에 조작할 설비가 없는 평택 때문이다: [docs/shunt_relief_year.md](docs/shunt_relief_year.md).

## Voltage Schedule Control (VSC)

[KPG 193](https://github.com/agm-center/kpg-193) 합성 한국 전력계통(2025년 데이터)을 대상으로,
연간 8,760시간에 대해 **발전기 전압 설정값**과 **개폐형 조상설비 투입 단계** 스케줄을 계산한다.
방법론·가정·출력 형식은 [docs/voltage_schedule_control.md](docs/voltage_schedule_control.md) 참고.

### 설치

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[test]"
```

### 데이터 준비

KPG 193 저장소(약 1.6 GB)를 `data/kpg-193`에 내려받는다. 데이터는 ODbL 1.0 라이선스이며,
사용 시 원 논문(Song & Kim, IEEE PESGM 2025)을 인용해야 한다.

```bash
git clone --depth 1 https://github.com/agm-center/kpg-193.git data/kpg-193
```

### 실행

```bash
python -m ems.vsc --config configs/vsc_2025.toml --out results/vsc_2025
```

일부 기간만 계산하려면 `--days 1-31`처럼 지정한다. 4코어 기준 연간 계산에 약 2~3시간이 걸리며,
중단해도 `parts/` 체크포인트에서 이어서 계산한다.

### 테스트

```bash
pytest
```

데이터가 없으면 통합 테스트는 건너뛴다(`KPG193_ROOT` 환경변수로 경로 지정 가능).

## OpenReac 기반 전압제어

[PowSyBl OpenReac](https://github.com/powsybl/powsybl-optimizer)의 무효전력 OPF로 같은 문제를 푸는 구현
(`ems.openreac`). OpenReac의 AMPL 모델을 **Pyomo + Ipopt**로 이식해 상용 소프트웨어 없이 동작한다.
설치·수식·모델 변환은 [docs/openreac_voltage_control.md](docs/openreac_voltage_control.md) 참고.

```bash
pip install -e ".[openreac]"
tools/install_ipopt.sh && export IPOPT_EXECUTABLE=~/.local/ems-solvers/ipopt-env/bin/ipopt
python -m ems.openreac --config configs/openreac_2025.toml
```
