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
- L4 (T1 GREEN + review): `job-92` 368 passed; two existing anti-cache tests now seed their campaign row (spawns read the persisted brief; a missing row is corruption, fail-closed). Independent review `mx2cvsm7-10-4nhn` found 3 blockers (Cribado maker silently ignored, malformed `mode` TypeError outside the controlled path, explicit nulls defaulted); fixed in `7f2e1837` (371 passed). Re-review `mx2eju2f-11-livl`: mode resolved; remaining `execution: null` default and an over-broad "Cribado PnL never decides" claim (pre-mint optimization shortlists by it) fixed in the next commit. Guarded broad suite twice refused admission by the resource guard (foreign heavy processes, then 10 GiB free from another project's `flutter_tester`); retried when 26 GiB free (`job-96`).
- L5 (owner decisions, structured questions): `oi_percentile_24h/week` out of 0–100 — "Diferir y documentar (Recomendado)" (cause: current OI not included in the min/max range in `oi_tracker_actor.py:447-464`, cache-hashed; documented in `BACKTEST_INDICATOR_TIERS.md`). Next candidates — "Generador LLM con tope de gasto (Recomendado)" with cap "Hasta 10 USD".
