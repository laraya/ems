# 강화학습 결과 보관본

`results/`는 git에서 제외되므로 학습된 모델과 평가 결과만 여기에 보관한다.
중간 체크포인트와 모방학습 데이터(`bc_data.npz`, 73초면 다시 만듦)는 제외했다.

| 폴더 | 내용 |
|---|---|
| `rl_2025/` | 1차: 처음부터 MaskablePPO (`configs/rl_2025.toml`), `models/ppo_199992_steps.zip`(약 20만 스텝), `baselines/`·`eval_ckpt/` 평가 |
| `rl_2025_v2/` | 2차: OPF 모방학습 + PPO 미세조정 (`configs/rl_2025_v2.toml`), `models/bc.zip`(모방학습), `models/ppo_final.zip`(30만 스텝 미세조정) |
| `rl_2025_v2/eval_final_a`, `eval_final_b` | 최종 비교(주 모선, 0.0001 pu 기준, `opf_original` 포함) — `docs/rl_voltage_control.md` 8절 |
| `rl_2025_v2/eval_bc`, `eval_ft_a`, `eval_ft_b` | 7절 표(모방학습, 미세조정 체크포인트) |
| `rl_2025_v3/` | 3차: 운영대역 0.95–1.05 pu, 보조 변압기 95대 (`configs/rl_2025_v3.toml`), `models/bc.zip`, `models/ppo_final.zip`, `eval_bc/`(기준 정책 포함), `eval_final/` — `docs/rl_voltage_control.md` 9절 |

평가 다시 하기 (OPF 결과는 `claude/openreac-voltage-control` 브랜치의 `results_archive/openreac_tap_2025`):

```bash
python -m ems.rl evaluate --config configs/rl_2025_v2.toml --out results/eval \
    --model results_archive/rl_2025_v2/models/ppo_final.zip --schedule results/openreac_tap_2025
```

v3 평가 (OPF 결과는 `claude/openreac-voltage-control` 브랜치의 `results_archive/openreac_tap_2025_band095`):

```bash
python -m ems.rl evaluate --config configs/rl_2025_v3.toml --out results/eval \
    --model results_archive/rl_2025_v3/models/ppo_final.zip --schedule results/openreac_tap_2025_band095
```
