# campaign-mt5-master-backlog

Master tracker to make /campaigns fully operational and adapt every worthwhile RTB-MT5 capability (RTB-MT5 read at d6b4895) to RTB-Flow conditions (BTC perps, Nautilus Replay, Cribado rules). Each item gets its own feature doc when implemented.

## Specs

- S1 (user, verbatim, 2026-12-10): "Ya vamos. Vamos soluciona todo. Necesito tener la. La campaña operativa y funcional al cien. Por. Adapta todo lo que nos convenga adaptar de RTV mt5 pegas una revisión, exhaustiva y intensa para no gobiernar nada. Claro, tienes tratar a las condiciones de nuestro programa, las condiciones de bitcoin y en todo lo demás. No olvides verificar también después en lo que corresponda y y bueno tu organizar el trabajo."
- S2 (user, 2026-12-10): pipeline order "optimizacion → sensibilidad → forewald → montecarlos"; owner choice "Motor primero, informe al final".

## Tasks

- B1 — Optimizer engine parity (plateau shortlist) — done: 0a4ae23d, JD fixes 0ba459f6.
- B2 — Sensitivity engine parity — done (no engine gap; UI → B10).
- B3 — True walk-forward — in progress: odd/tasks/campaign-true-wfo.md (5af0594e, 66ffaf2b, a9768a04, 75bcc391, …).
- B4 — Monte Carlo engine + gate — design approved: odd/tasks/campaign-monte-carlo.md (4048243c).
- B5 — Dual exit-model verdict integrity — done: 0d2c5ee7, 41a76b15, 2e956cab, c5658d52, c65a0a89 (independent verify S6 met).
- B6 — Per-timeframe WFO policy resolver + creation-time recommendation (MT5 `walkforward/policy.py`, eb73c5e9, a5c581f7) — pending design.
- B7 — Trial-accounting audit across retries, inconclusive dispatches, funnel variants, optimization, true WFO and cross-campaign/cross-DB (MT5 `reporting/search_cost.py`, `storage/attempt_memory.py`, `flow/prior_sources.py`) — audit running.
- B8 — Statistical contract comparison (DSR/PBO, bootstrap blocks, resampling, cost stress, scenarios) — audit running.
- B9 — Preflight/data-coverage comparison (MT5 tick readiness vs aggTrades/klines/OI/cache/fidelity; unavailable data vs zero activity) — audit running.
- B10 — Final dossier/API + frontend (optimization surface, sensitivity matrix + Original/Median + direction groups, WFO fold table/chart, MC bands, provenance) — last, with visual QA.
- B11 — Operations observability (notifications/watchdog for long campaigns) — pending comparison.
- B12 — Full real campaign end to end on a DB copy with all stages, then final verification — closing.
- B13 — Forced e2e post-WFO test (campaign g) — running.

## Not worth porting literally

MT5 terminal/account/MQL/tester-process/broker-clock controls; any order path or "real approval" that arms execution; MT5 thresholds/objectives as BTC defaults; duplicates of approved plateau/true-WFO/MC designs.

## Log

- L1 (2026-12-10, user): see S1.
- L2 (evidence, explorer mxhhyh9z): exhaustive MT5 package map (`results/mt5-src/backend/src/rtb/*`) and capability table; backlog items B6–B11 come from it. Caveat: explorer claimed a Flow `campaign/montecarlo_gate.py` exists — false (MT5 only); treat its "equivalent" calls as hypotheses until audited.
