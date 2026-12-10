# campaign-plateau-shortlist

Neighbourhood/plateau-aware shortlist for the /campaigns pre-mint optimization, adapted from RTB-MT5 `backend/src/rtb/optimization/promotion.py`.
Branch `feat/campaign-post-wfo-e2e`, worktree `.worktrees/campaign-post-wfo`. Design first, owner approval before code.

## Specs

- S1 (user, verbatim): "vamos por partes, desde el inicio del pipeline: optimizacion, lo que viene luego de backtesting!! del motor de optimzacion de RTB-MT5 que podemos implementar en nuestro proyecto, adaptando a nuestras condiciones? nosotro que tenemos? que podemos implementar para no construir un campaing eterno en cuestion de tiempo? cribado o replay? cribado para que utilizamos, en que punto o puntos de campaing?"
- S2 (user selection): "Selección por vecindario / meseta"
- S3 (user selection): "Sí, pero primero el diseño" — show the design (radius, K, tie-break rules, artefact) for approval before writing code.
- S4 (binding constraints, CLAUDE.md): Cribado PnL may only ORDER which pre-mint grid points get a fresh Replay (owner exception 2, 2026-11-24); it is never stored as performance evidence, never approves or rejects; the winner is decided only by fresh Replay; no edits to the Cribado hashed surface without explicit owner authorization; DSR trial counting unchanged.

## Tasks

- T1 — S1-S4 — worker (design doc `odd/tasks/campaign-plateau-shortlist-design.md`, no code) — commit: pending
- T2 — S2, S4 — worker (implementation + tests + docs, after owner approves T1) — commit: pending

## Log

- L1 (2026-12-09, user): "y en que quedo el tema de analizar que mas podemos implementar de RTB? respecto al pipeline (analisis sensibilidad,optimizacion, walkforward, montecarlo, frontend presentacion de informes de resultados..)? desde la ultima vez que analizamos RTB-MT5, RTBMT5 mejoro en algunos aspectos!!"
- L2 (user, answer): "vamos por partes, desde el inicio del pipeline: optimizacion, lo que viene luego de backtesting!! ..." (see S1); selected "Selección por vecindario / meseta".
- L3 (evidence, explorer mxgtdnug): MT5 grid is a cross-product capped at 2,000 points (default 100), one terminal backtest per point (`results/mt5-src/backend/src/rtb/optimization/grid.py:1-20,79-85`, `config.py:41-68,242-245`); objective net_profit/max_drawdown, unselectable without min trades, positive PnL and positive DD (`objective.py:1-18,46-60`); plateau: normalize by frozen bounds, Euclidean radius neighbours incl. self, prefer support/median before objective, then diversify (`promotion.py:44-78,86-123`). Flow today: Cribado over every grid point, keep active & PnL>0, shortlist = p0000 + top (K-1) by Cribado PnL ('cribado-rank-v2'), fresh Replay of shortlist, winner by total_pnl_haircut/max_drawdown_abs (`backend_nautilus/campaign/optimization_policy.py:21-89`, `scripts/run_campaign_optimization.py:30-130`); defaults max_points=100, shortlist_k=3, min 2.
- L4 (user, 2026-12-09): "Sí, pero primero el diseño".
- L5 (T1 done, 207f23ab): design in odd/tasks/campaign-plateau-shortlist-design.md. Measured Cribado for a 30-day IS: ~20 s per point (campaign e2e_post_wfo_d, 2026-12-09).
- L6 (owner decisions, 2026-12-09): "Opt-in por campaña (Recomendado)" · "K=3 (Recomendado)" · "Solo ratio Replay (Recomendado)". Remaining defaults accepted as designed: Chebyshev one-step neighbourhood, support >= 0.5 with at least one other neighbour, min normalized distance 0.25 including baseline, fallback to cribado-rank-v2 recorded when no plateau, max_points 100, diagnostics hash-auditable and never performance evidence. T2 authorized.
