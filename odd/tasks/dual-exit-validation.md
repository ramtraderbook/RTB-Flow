# Dual exit-model validation in the Campaign promotion ladder

Until testnet proves live parity of native brackets (live-native-brackets T3), a Campaign candidate
promotes only if it passes the fresh Replay AND the WFO with BOTH exit models: native bracket exits
(backtest default) and `--legacy-bar-exits` (what live runs today without `--native-brackets`).

## Specs

- S1 Owner (L8 of live-native-brackets): "hasta que testnet pruebe la paridad, las estrategias tienen que pasar con los dos modelos de salida".
- S2 Owner choice (2026-12-02): "Replay + WFO con los dos modelos (Recomendado)" — "Filtro económico real en ambos. Duplica el costo del Replay y del WFO de cada candidata."
- S3 The Campaign Replay stage runs a second fresh Replay with `--legacy-bar-exits`; both must pass the same ReplayGate (VALIDATED + declared min_trades); either failing fails the stage. Evidence (metrics/equity/trades snapshots, digests, results dirs) of the two runs is recorded separately and can never overwrite or stand in for each other.
- S4 The WFO stage runs the WFO twice (native and `--legacy-bar-exits`); both must pass the existing WFO gate; same evidence separation as S3. `--legacy-bar-exits` must reach every fold backtest (fold_runner) and be exposed by `scripts/run_wfo_nautilus.py`.
- S5 Cribado is unchanged (no exit-model flag). Sensitivity, scenarios, latency and OOS keep their current single configuration (out of scope).
- S6 No file on the Cribado hashed surface changes (`code_hash` stays `731a0019e82e3ea8`); no new `BacktestConfig` field.
- S7 Docs (CAMPAIGN_PIPELINE.md, STRATEGY_PROMOTION_WORKFLOW.md, NAUTILUS_BACKTESTER_USAGE.md WFO section) describe the dual requirement and its cost.

## Tasks

- T1 S3 — Campaign Replay dual run + gate + evidence separation; tests (worker). commit: 09c9c863
- T2 S4 — WFO `--legacy-bar-exits` plumbing (CLI, fold_runner) + Campaign WFO dual run + gate; tests (worker, same unit as T1). commit: ce87dd84
- T3 S5–S7 — docs, hash check, related suites, PR gates, full suite (parent). commit: —

## Log

- L1 Owner: «ok continúa tienes mi aprobación» after the recommendation to keep live on native brackets behind a flag and require dual validation meanwhile; then chose "Replay + WFO con los dos modelos (Recomendado)".
- L2 Live native brackets merged as PR #308 (master f2177850). Explorer map: Campaign Replay via driver.py `_evaluate_backtest_family` / `ReplayGate` (backtest_gates.py:469–487, 576–618), spawn argv driver.py:1722–1798 (no `--legacy-bar-exits`), argv contract test test_campaign_driver_argv_contract.py:140–156; WFO `_spawn_wfo` driver.py:1837+, fold argv analysis/wfo/fold_runner.py:63–85 (hardcodes nautilus_trade_fill, no legacy flag); backtest CLI parses `--legacy-bar-exits` (run_backtest_nautilus.py:481–483, 2955–2977). None of these are in the hashed surface.
- L3 Implementation: dual Replay 09c9c863, dual WFO ce87dd84; campaign+WFO suites 2018 passed, 0 failed; code hash 731a0019e82e3ea8. Contract changes: nonwinner OOS denial reason funnel_not_winner → dual_replay_required; missing Replay evidence companion now ENGINE_ERROR (fail-closed); search cost one trial per candidate.
- L4 Verifier recheck db9c88e6: earlier FAILs closed; pre-commit lock-wait race fixed in this commit; search cost still counts Cribado and Replay as separate trials because Replay-only producer fields (latency_model_ms, maker_fees_pct) enter the trial identity — pre-existing on master 902a3ea7, out of scope, tracked as follow-up.
