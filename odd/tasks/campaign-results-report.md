# Campaign results report (Lab /campaigns)

Adapt the RTB-MT5 "Resultados finales" presentation to the RTB-Flow Lab `/campaigns`: a general results table plus a rich per-candidate report (backtest, equity curve, sensitivity, etc.).
Branch: `feat/campaign-results-report` (worktree `.worktrees/campaign-results-report`).

## Specs

- S1 — General table: "presentacion de rsultados asi como lo tenemos en: http://localhost:5183/api/reports/final-results.html? (tabla general) tabla con el nivel de detalle de http://localhost:5183/api/reports/final-results.html?"
- S2 — Integration: "Toggle Tarjetas/Tabla en Resultados" ("Igual que RTB-MT5, dentro de la pestaña Resultados existente.")
- S3 — Individual report: "luego presentacion individual de los resultados de backestesting, analisis de sensibilidad entre otros (al nivel de detalles de :http://localhost:5183/api/reports/final-results.html?source=discovered-3e518583cf92aad9d33501aeabf4c9d1419c2bc47bfc3212c6b8d53b77d78779&candidate=20261126-usdjpy-h1-retest-c001)"
- S4 — Scope: "Completo, con curva de equity" ("Lo anterior más persistir trades/equity del Replay en la evidencia (cambio de backend) y graficar el balance.")
- S5 — Adaptation: "los links de RTB-MT5 solo son ejemplos.. sino tnemos deberiamos tener adaptado de alguna manera para nuestro frontend en rTB-flow lab"

## Contract (decision L4 — binding for T1-T3)

C1 — Driver (`_evaluate_backtest_family`, replay AND oos): after snapshotting `metrics.json`, also snapshot sibling `equity.json` and `trades.json` when present via the same content-addressed `_snapshot_artifact`, and add to the gate `details` a key `companion_artifacts: {"equity": {"path", "sha256"}, "trades": {"path", "sha256"}}` (missing file → key omitted, never a fake). A failed companion snapshot never changes the verdict or fails the gate. Existing verdict re-derivation (`reporting._recompute_verdict`) must keep passing for old rows (no key) and new rows.

C2 — New read-only endpoint `GET /api/campaigns/{campaign_id}/candidates/{candidate_id}/performance` (same identity guards / fail-closed style as `/report`), built in new module `backend_nautilus/campaign/performance.py`. Response:
```
{ campaign_id, candidate_id,
  replay: null | { gate_result_id, verdict, window: {from, to},            # IS dates only
           execution: {execution_mode, exit_model, fill_model, capital, leverage, slippage_pct, fees_pct, maker_fees_pct, funding_modeled},
           metrics: {<whitelisted finite numeric fields of the hash-verified replay metrics snapshot>},
           breakdowns: {by_exit_reason: {...}, by_market_mode: {...}, by_convergence_score: {...}},
           equity: {status: "snapshot_verified"|"source_bound"|"unavailable", points: [{t: <epoch ms>, equity: <float>}] (<= 1500, downsampled keeping first/last + per-bucket min/max), initial_capital},
           trades: {status: same domain, total: int, rows: [{entry_time_ms, exit_time_ms, side, entry_price, exit_price, quantity, pnl_net, pnl_pct, exit_reason, duration_s, market_mode}] (<= 500 most recent, null for absent fields)} },
  oos: null | { gate_result_id, verdict, status: <oos_status literal>, metrics: {whitelisted numeric only — NO dates, NO equity, NO trades} },
  wfo: null | { gate_result_id, verdict, summary: {<numeric/str scalars: wfo_verdict, oos_profitable_count, median_decay_pct, dsr, fitness_metric...>}, folds: [{fold_id, decay_pct, is_metrics: {numeric}, oos_metrics: {numeric}}] } }
```
Whitelisted metrics (when finite numbers): initial_capital, final_capital, total_pnl, total_pnl_pct, total_pnl_haircut, total_pnl_pct_haircut, total_trades, winners, losers, win_rate, win_rate_haircut, gross_profit, gross_loss, profit_factor, profit_factor_haircut, avg_win, avg_loss, avg_trade, expectancy, avg_rr, max_consecutive_wins, max_consecutive_losses, max_drawdown_pct, max_drawdown_abs, max_drawdown_pct_mtm, max_drawdown_abs_mtm, sharpe_ratio, sortino_ratio, sharpe_ratio_haircut, sortino_ratio_haircut, sqn, calmar_ratio, total_fees, total_funding, max_stagnation_days, avg_duration_seconds, avg_winner_duration_seconds, avg_loser_duration_seconds, median_duration_seconds, liquidation_halts, days_requested, days_covered.
Integrity: metrics come only from the replay/oos artifact after `_verify_artifact_hash` + content-bind to the minted YAML. Equity/trades: `snapshot_verified` when read from `companion_artifacts` and the sha256 matches; `source_bound` (legacy rows) when `details.source_results_dir/metrics.json` sha256 equals the replay row `artifact_sha256` and the sibling file exists (read-only, label it); otherwise `unavailable` with empty lists. A hash mismatch on a declared companion → 409 `ReportIntegrityError`. Every OOS/WFO payload goes through `_reject_reserved_window_leak`; no OOS dates, trades or equity ever leave the API.

C3 — `/results/page` items of `kind == "candidate_result"` gain `summary: null | {replay_verdict, total_trades, total_pnl, total_pnl_haircut, total_pnl_pct, profit_factor, win_rate, max_drawdown_pct, sharpe_ratio, window_from, window_to, stages: {<gate_id>: <latest verdict>}}` built from the same hash-verified replay snapshot (a row whose artifact fails verification gets `summary: null` + `summary_error: "integrity"`, never fabricated numbers). `gate_attempt` rows unchanged.

C4 — Frontend: Resultados gets a `Tarjetas | Tabla` toggle (aria-pressed buttons, choice kept in `?layout=table`). Table columns: Candidato, Campaña, Estrategia/TF, Veredicto, Trades, PnL neto, PnL c/haircut, PF, WR, DD máx %, Sharpe, Ventana IS, Etapas (compact verdict chips), Informe. Report page (`CampaignReportPage`) is redesigned like RTB-MT5 detail: hero with verdict + headline KPIs, "El recorrido del balance" equity + drawdown chart (SVG or existing chart dep, no new deps), tables Rentabilidad / Riesgo / Operaciones y duración, breakdown tables by exit reason / market mode, "Cómo opera" (execution config), last trades table, Walk-forward folds table + bars, Sensibilidad (OAT points table + MC stress quantiles from existing `/report`), Escenarios, OOS (status + numeric metrics only), Evidencia y trazabilidad (existing stage panels + transitions collapsed). Explicit absence ("No disponible"), never zeros. European number format, TF colors, dark theme.

## Tasks

- T1 — (S4; C1, C2, C3) Backend: companion snapshots in driver, `performance.py` + route, results-page summary, tests. Route: worker (backend). Risk: item 3 (shared gate details / governance report). Commit: 38543cd4 (slice 1, backend, ~462 lines). Evidence: campaign suite 1516 passed/3 skipped; live QA vs DB copy: /performance 200 (source_bound equity 192 pts, 185 trades), /results/page summaries for 7 candidates.
- T2 — (S1, S2; C3, C4) Frontend Cards/Table toggle in Resultados. Route: worker (frontend). Commit: 7445e393 (slice 2, frontend, ~484 lines). Evidence: vitest 26 files/219 tests; live visual QA on 5193 vs DB copy.
- T3 — (S3, S4, S5; C2, C4) Frontend rich report page. Route: worker (frontend, same as T2). Commit: 7445e393 (shared with T2).
- T4 — Docs + verification (vitest, nautilus campaign tests, visual check on live Lab). Route: parent + gentle-ai-verify for T1 risk. Commit: —

## Log

- L1 — User request (verbatim): "EN ALGUN LADO DE  http://127.0.0.1:5173/campaigns tenemos presentacion de rsultados asi como lo tenemos en: http://localhost:5183/api/reports/final-results.html? (tabla general) tabla con el nivel de detalle de http://localhost:5183/api/reports/final-results.html?............ y luego presentacion individual de los resultados de backestesting, analisis de sensibilidad entre otros (al nivel de detalles de :http://localhost:5183/api/reports/final-results.html?source=discovered-3e518583cf92aad9d33501aeabf4c9d1419c2bc47bfc3212c6b8d53b77d78779&candidate=20261126-usdjpy-h1-retest-c001) los links de RTB-MT5 solo son ejemplos.. sino tnemos deberiamos tener adaptado de alguna manera para nuestro frontend en rTB-flow lab"
- L2 — Answers: scope "Completo, con curva de equity"; table "Toggle Tarjetas/Tabla en Resultados".
- L3 — Findings: Resultados tab = cards without metrics; report page renders raw key/value stage details. Replay snapshot (`results/.campaign_snapshots/<sha>.json`) holds rich summary metrics (PnL/haircut, PF, WR, DD, Sharpe/Sortino/SQN, by_exit_reason, by_market_mode) but no trade list or equity series. WFO job JSON holds per-fold IS/OOS metrics.
- L4 — Explorer evidence: replay/oos snapshot only `metrics.json` (driver.py:1055-1059 via `_snapshot_artifact` 1007-1025); Nautilus CLI writes sibling `trades.json` + `equity.json` (run_backtest_nautilus.py:1288-1416) already present at snapshot time; report integrity via `_verify_artifact_hash` (reporting.py:641-660); results page in paged_views.page_index. None of these files is in the Cribado code_hash surface. Decision: contract C1-C4 above.
- L6 — gentle-ai-verify on 38543cd4: C1 met, S4 persistence met, C2/C3 UNMET. Blockers: (1) lexical replay date check leaks reserved date via window.from / summary.window_from; (2) WFO free-form fold_id leaks a date; (3) WFO folds:null → 500 not 409; (4) declared OOS companions not hash-verified; (5) legacy source_results_dir not confined to results root. Fix routed to backend worker with verifier's regression tests verbatim.
- L5 — User (verbatim): "ok, ten en cuenta que cuiiando amerite debes lanzar dia del juicio!! para auditar los trabajas, aparte de agente verify de odd claro". Plan: T4 runs gentle-ai-verify (Risk item 3, driver/governance) AND a Judgment Day blind dual review over the full branch diff (backend integrity/OOS leak + frontend) before closing.
