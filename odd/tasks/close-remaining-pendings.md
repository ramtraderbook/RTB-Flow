# Close remaining pendings after the first operational Campaign
Branch `fix/campaign-brief-execution` on master `e2809aa7` (includes concurrent PRs from another session). Verified and audited closure of everything the agent can resolve; owner decisions are asked, never assumed.

## Specs

- S1: "vamso tu continua y resuleve todo hasta quedarnosnsin pendientes.  que todo este verificado y auditado"

## Tasks

- [ ] T1 [S1] Campaign spawns honor the brief's economics (capital, leverage, fees, maker, slippage, mode) with fail-closed validation. RED/GREEN, docs, independent review, PR, merge, Lab redeploy. Status: in progress.
- [ ] T2 [S1] Audit `oi_percentile_24h` values outside 0–100 (actor in the cache-hashed surface: diagnosis only; a fix needs explicit owner authorization).
- [ ] T3 [S1] Owner decision on the next candidate source (remaining research budget vs paid Generator), then execute.
- [ ] T4 [S1] Final audit: master, Lab and worktrees state; memory and session summary.

## Log

- L1 (user): "vamso tu continua y resuleve todo hasta quedarnosnsin pendientes.  que todo este verificado y auditado"
- L2 (T1 facts): `driver.py::_spawn_backtest`/`_spawn_wfo` passed only strategy, dir and dates, so every Campaign ran with CLI defaults (500 USDT, leverage 5, 0.055%/0.02%, 0.01%). Lab DB read-only: the `e2e_*` campaigns declared 1,000 USDT and ran at 500; all 8 existing candidates are terminal (`CANDIDATE_REJECTED`), so changing spawns cannot mix economics inside a live candidate. Briefs use two conventions (`reference_capital` and `execution.capital` with `mode`). `run_wfo_nautilus.py` has no maker flag; its folds use the backtest default 0.02.
- L3 (T1 RED, `job-90`): new `test_campaign_driver_brief_execution.py`: 15 failed, 1 passed (defaults preserved) against the unchanged driver.
