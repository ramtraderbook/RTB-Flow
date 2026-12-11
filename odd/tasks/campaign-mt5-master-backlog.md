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
- B6 — Per-timeframe WFO policy resolver + creation-time recommendation (MT5 `walkforward/policy.py`, eb73c5e9, a5c581f7) — owner decisions L6–L7; design: `odd/tasks/campaign-wfo-tf-policy-design.md`.
- B7 — Trial-accounting audit across retries, inconclusive dispatches, funnel variants, optimization, true WFO and cross-campaign/cross-DB (MT5 `reporting/search_cost.py`, `storage/attempt_memory.py`, `flow/prior_sources.py`) — audit running.
- B8 — Statistical contract comparison (DSR/PBO, bootstrap blocks, resampling, cost stress, scenarios) — audit running.
- B9 — Preflight/data-coverage comparison (MT5 tick readiness vs aggTrades/klines/OI/cache/fidelity; unavailable data vs zero activity) — audit running.
- B10 — Final dossier/API + frontend (optimization surface, sensitivity matrix + Original/Median + direction groups, WFO fold table/chart, MC bands, provenance) — last, with visual QA.
- B11 — Operations observability (notifications/watchdog for long campaigns) — owner decisions L8–L9; design: `odd/tasks/campaign-watchdog-design.md`.
- B12 — Full real campaign end to end on a DB copy with all stages, then final verification — closing.
- B13 — Forced e2e post-WFO test — four hindsight fixtures (d, e, e2, g) all stopped at WFO (d FAIL; e semantic FAIL from a hypothesis example; e2 WFO native WARNING + legacy FAIL, which exposed the dual-verdict bug fixed in B5; g WFO FAIL, 1/3 profitable folds, median decay -144% both models). Post-WFO stages still unexercised inside a campaign with real data.
- B14 — Export accrued funding per trade from Replay so Monte Carlo can stress funding on verified exposure (today MC records funding_stress not_applied).

## Not worth porting literally

MT5 terminal/account/MQL/tester-process/broker-clock controls; any order path or "real approval" that arms execution; MT5 thresholds/objectives as BTC defaults; duplicates of approved plateau/true-WFO/MC designs.

## Log

- L1 (2026-12-10, user): see S1.
- L2 (evidence, explorer mxhhyh9z): exhaustive MT5 package map (`results/mt5-src/backend/src/rtb/*`) and capability table; backlog items B6–B11 come from it. Caveat (L2): explorer claimed a Flow `campaign/montecarlo_gate.py` exists — false (MT5 only); treat its "equivalent" calls as hypotheses until audited.
- L3 (audit B9-B11, explorer mxhi1jmy): preflight OI advisory hardcodes 2026-02-13 though local oi_history starts 2026-07-25 (`preflight.py:181-187`); funding check is file presence only (`:84-85,188-193`); short smoke windows give no hint (fix running). Report already has WFO folds, equity and trades (`performance.py:524-535`; `docs/CAMPAIGN_REPORT.md` stale); missing dossier panels: optimization surface, sensitivity matrix/reference, MC bands, provenance, search-cost/DSR. Jobs are in memory (`campaign_actions.py:140-218`); no campaign stage notifications or stale-lease watchdog.
- L4 (audit B7-B8, explorer mxhi1iu7): ledger counts Cribado/Replay gate results and optimization dispatches only (`search_cost.py:67-123`); ENGINE_ERROR work never counted (`:83-89`, `driver.py:882-948`); WFO, true-WFO train/forward, OAT, scenarios, latency and OOS are not in the ledger; cross-DB not covered. PBO is a single-config diagnostic (correctly non-gating). Bootstrap is IID without blocks (`bootstrap.py:1-43`), anti-conservative for regime-clustered BTC trades.
- L5 (owner decisions, 2026-12-10, verbatim): "Solo las que eligen (Recomendado)" — DSR trials = Cribado, Replay, optimization points and true-WFO per-fold selection; fixed WFO, OAT, scenarios, latency and OOS reported separately as validation. "Sí, si la ejecución arrancó (Recomendado)" — append-only dispatch ledger; a run that started executing counts even if it ends ENGINE_ERROR; pre-dispatch failures do not. "Sí, junto con Monte Carlo (Recomendado)" — block bootstrap with declared block-length policy in B4, IID kept as labelled comparison (supersedes campaign-monte-carlo L4 deferral). "Declarar el límite en el informe (Recomendado)" — report states the search-cost scope is this database only; cross-DB import is a future improvement.
- L6 (owner, 2026-12-10, verbatim): "Adaptar MT5 provisorio (Recomendado)" — take the MT5 policy adapted to BTC 24/7 as a provisional, versioned default; the operator may override; recalibrate later with evidence.
- L7 (owner, 2026-12-10, verbatim): "5m/15m/1h + recomendación (Recomendado)" — separate policy for 5m, 15m and 1h (scalping/intraday); at campaign creation, recommend the geometry from the strategy's timeframe and whether there is enough history.
- L8 (owner, 2026-12-10, verbatim): "Solo registro, sin canal" — events in log/DB and in the UI; no external messages for now.
- L9 (owner, 2026-12-10, verbatim): "Solo alerta (Recomendado)" — detect expired lease/heartbeat or exceeded time and alert; never touch states or relaunch; recovery stays manual under the current rules.
- L10 (owner, 2026-12-10, verbatim): "Escalar a la historia disponible (Recomendado)" — preserve MT5 target fold counts M5=6, M15=6, H1=5, rolling and purge/embargo; scale geometry to validated history with provisional per-TF minimums and labelled Flow 3×10/5 fallback. Recalibrate when more OI history exists.
