# Operational Campaign for the CVD divergence short
Real Lab Campaign (Lab checkout `C:/Users/Administrator/Desktop/RTB-Flow-v1.0`, Lab DB `rtbflow.db`) for the exact YAML `regime_cvd_divergence_short`, SHA-256 `4eae3ec008351076b6e91048e9b0783abbe8c9ba397b66ba15b8277283f85d42`.
The owner chose this route knowing the research verdict (A +0.86 / B −3.19 USDT); WFO is the economic judge. No paper/testnet/real, no fabricated approval, OOS consumed only by its one-look gate.

## Specs

- S1: "resuelve!!! y continua"
- S2 (owner choice): "Campaign real con el short CVD (Recomendado)" — "Te presento el YAML exacto y sus parámetros para tu aprobación; la Campaign corre Cribado, Replay y WFO. Lo esperable es un rechazo en WFO."

## Tasks

- [x] T1 [S2] Refresh the PR fidelity-gate summary in the Lab checkout. `job-88`: GATE_PASS (L5).
- [x] T2 [S2] Present the exact packet and obtain the owner's explicit approval. Approved (L4).
- [x] T3 [S2] Done: terminal `CANDIDATE_REJECTED` by WFO FAIL (L7).
- [ ] T3-old [S2] import-yaml → create → approve-parameters → preflight, then `run` resumed until a terminal verdict or a documented stop. Route: background jobs in the Lab checkout. Status: in progress (`job-89`).
- [ ] T4 [S2] Report the verdict with evidence; record in the candidate search log.

## Log

- L1 (user): "resuelve!!! y continua"; then selected S2.
- L2 (facts): Campaign Replay gate passes on VALIDATED evidence bound to the minted YAML and IS window plus owner `min_trades`; it has no positive-PnL threshold. Profit is judged by WFO (≥2 profitable OOS folds). Run order: static, smoke, semantic, mint → Cribado → Replay → WFO → sensitivity → scenarios → latency → OOS → APPROVED_FOR_PAPER (runbook). Scenarios/latency need existing evidence, never fabricated. Lab checkout at `53cc0038` (code identical to master `b43cadd7`); its `fidelity_gates_summary.json` dated 2026-11-16 is stale. Coverage: IS 2026-07-25..08-19 aggTrades/OI 26/26, OOS 2026-08-20..09-01 13/13; liquidations absent in IS (not used by this YAML). YAML has no top-level `parameters` mapping, so parameter derivation cannot be proven from YAML (documented gap).
- L3 (discovered gap, explorer `mx1wo2xb-z-k3yx`): `driver.py::_spawn_backtest` (`:1636-1654`) and the WFO spawn (`:1707-1712`) pass only strategy, staged dir and dates. The brief's `reference_capital`, `execution` and `sizing` are persisted but not forwarded, so CLI defaults run: capital 500 USDT, leverage 5, taker 0.055%, maker 0.02%, slippage 0.01%, Replay `nautilus_trade_fill`, Cribado `compat_fixed_slippage`; WFO 3 folds × 10 IS / 5 OOS days, purge/embargo 1. The brief therefore declares those effective values. With fixed notional 333.33 USDT, absolute PnL is comparable to the research (5,000 USDT, leverage 1); percentages are not. Pending product decision: forward the brief execution to spawns or reject briefs that differ.
- L4 (owner approval, exact choice): "Apruebo este paquete exacto" for YAML SHA `4eae3ec008351076b6e91048e9b0783abbe8c9ba397b66ba15b8277283f85d42`, params `{}` (no overrides, no optimization), brief BTCUSDT 5m short, capital 500, leverage 5, taker 0.055%, maker 0.02%, slippage 0.01%, IS 2026-07-25..08-19, OOS 2026-08-20..09-01, `min_trades` 10, smoke 2026-07-25, semantic example ≥1 SHORT in [2026-08-01, 2026-08-08), DSR min 0.95, Lab `rtbflow.db`, run from the Lab checkout.
- L5 (inputs and prerequisites): `job-88` in the Lab checkout: PR fidelity gates 190 passed, 18 deselected, `gate_status: passed`, no failed/untested; previous summary backed up to `logs/fidelity_gates_summary.bak-20261116.json`. Inputs in `results/campaigns/cvd_short_ops_20261129/`: exact YAML bytes (SHA verified), `brief.json` (validated by `StrategyBrief.validate`), `params.json` `{}`, `examples.json` (validated by `load_acceptance_examples`; the validator required ISO datetimes `YYYY-MM-DDTHH:MM:SSZ` and lowercase `short`, corrected before any DB write). `job-89` runs import-yaml → create → approve-parameters → preflight cribado → run (max 20 steps, run timeout 21,600 s, cleanup 600 s, DSR 0.95, WFO 450 s/day + 2,400 s overhead) → status, IDs `cvd_short_ops_20261129` / `cvd-short-4eae3ec0`.
- L6 (read-only checkpoint): live CLI status showed `REPLAY_PASSED`, `YAML_HASH_MATCH` on the approved SHA, PASS for static, smoke, semantic, Cribado and Replay. At 2026-11-29 17:45 UTC `job-89` remained live (~3h26m total), WFO in fold 2/3 (IS process, Jul 30–Aug 7). First fold outputs on disk: IS 13 trades, −14.33896396 after haircut; internal WFO OOS Aug 5–9, four trades and +8.39880131 after haircut. Not a gate verdict; the final reserved OOS Aug 20–Sep 1 gate was not run. First fold took ~46 minutes; estimate ~1h–1h30 remaining for WFO only if later folds are similar.
- L7 (`job-89` exit 0, 4h23m): run `STOPPED`, state `CANDIDATE_REJECTED` after 8 steps. PASS static, smoke, semantic, Cribado, Replay; WFO FAIL. Fold OOS after haircut: +8.3988 (4 trades), +3.5525 (7), −23.7230 (4) — total −11.77. Sensitivity, scenarios, latency and reserved OOS were not run; no paper/testnet/real.
