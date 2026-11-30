# ems
Power System Energy Management System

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

## 강화학습 기반 이산 전압제어

조상설비·변압기 탭·지역 발전기 전압 설정값을 Gymnasium 환경에서 MaskablePPO로 학습한다(`ems.rl`).
목적은 손실 최소화와 설비 조작 횟수 최소화. 자세한 내용은 [docs/rl_voltage_control.md](docs/rl_voltage_control.md).

```bash
pip install -e ".[openreac,rl]"
python -m ems.rl train --config configs/rl_2025.toml
```
