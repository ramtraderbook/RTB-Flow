# Generator AUTO — make minimum-notional rejections visible

AUTO default sizing produces orders below the simulator's 100 USDT minimum notional, so every entry is rejected silently and runs show 0 trades. Warn before launch and surface the rejections in results. No default, sizing or trading-logic change.
Branch `fix/generator-auto-min-notional`, worktree `.worktrees/auto-min-notional` (base `60b963b1`, `frontend/node_modules` is a junction — delete the link before removing the worktree).

## Specs

- **S1** — Owner request: «Si investiga porque las. 20. Estrategias de autodieron. Cero tres, investiga y. Y solución».
- **S2** — Owner decision: «Avisar y mostrar los rechazos (recomendado): Advertir antes de lanzar cuando capital × apalancamiento × % base quede bajo 100 USDT, y mostrar en Resultados cuántas entradas se rechazaron por mínimo. No cambia ningún default ni la lógica de trading.»
- **S3** (root cause evidence) — Run `gen_1797204959082295000` config: capital 1000 USDT, leverage 1×, sizing convergence base 5 % → 50 USDT orders; the real batch worker produced 0 signals / 0 trades for all 10 strategies with 1,521 rejections «50.00 USDT < min_notional 100.00 USDT» (`backend_nautilus/backtest/simulator.py:360-367,414-422`, `backend_nautilus/signals/yaml_signal_strategy.py:1629-1648,1680-1683`); same capital with leverage 5× → 8 signals / 8 trades. The 100 USDT guard stays as is.

## Tasks

| ID | Specs | Route | Commit |
|---|---|---|---|
| T1 | S2, S3 | Backend: count min-notional rejections per strategy and persist them as additive evidence in the AUTO batch worker result (fitness_json / screening evidence), with pytest | 1b01f39d, e5ab9cb3 |
| T2 | S2 | Frontend: pre-launch AUTO warning from capital × leverage × base % (convergence) or fixed USD × leverage (fixed), and results display of rejection counts (run summary + strategy row/detail) | 944b0350, 10600a1c |
| T3 | S1 | Real AUTO rerun check (coordinated with other sessions), full suites, merge | — |

## Log

- **L1** (owner, verbatim): «Si investiga porque las. 20. Estrategias de autodieron. Cero tres, investiga y. Y solución pero antes confirmame la interfaz gráfica del generador l M y ya quedó resuelta …»
- **L2** (owner decision, verbatim option): «Avisar y mostrar los rechazos (recomendado)».
- **L3** (evidence): Engram «Root cause: AUTO strategies get 0 trades because 5% of 1000 USDT is below min notional». Diagnostic ran in an isolated worktree with a temp DB copy; no product code changed.
- **L4** (rules): The Cribado cache hashed surface (CLAUDE.md) must not change; `simulator.py`, `nautilus_batch_worker.py` and `backend_nautilus/signals/` are outside it. Do not lower or bypass min_notional; do not change sizing defaults; no new launch gating (warning only). Lab must not be restarted without notifying session 01a26dca (long Replays running); the batch worker is spawned per run, so a merge does not require a Lab restart.
- **L5** (evidence): Risk: item 3 (TradeSimulator shared by AUTO Cribado, compat Replay and others). First independent verification blocked: parallel Cribado dropped the counter (IPC) and the fixed-mode warning ignored the capital clamp; fixed in e5ab9cb3 and 10600a1c (also caps convergence base % at 100 %). Recheck with two real spawned workers: serial and parallel persist identical 4/4/0/0 evidence; trades, signals, fills, PnL, metrics and pre-existing fitness/screening fields equal to base; cache byte-identical; hashes Python 58fcc43c78e8010e, Rust c8a6bfa8ef1f62c8. Frontend: 80 USDT (capital 40, fixed 60, 2×) and 60 USDT (150 %, capital 60, 1×) warnings, 99.99/100 boundaries, no LLM warning, launch enablement unchanged. Probes committed (`test_min_notional_spawn_evidence.py`, `MinNotionalRecheck.test.tsx`). Suites: frontend 226 files / 1886 tests; Nautilus selection 137 passed / 3 skipped; backend generator 1526.
