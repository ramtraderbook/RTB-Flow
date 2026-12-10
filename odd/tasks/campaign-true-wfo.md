# campaign-true-wfo

Campaign-integrated walk-forward that re-optimizes inside each training window and tests the selected parameters on the next window, adapted from RTB-MT5 `backend/src/rtb/walkforward/professional.py` (P1 in `odd/tasks/rtb-mt5-pipeline-gap.md`).
Design first, owner approval before code.

## Specs

- S1 (user, verbatim, 2026-12-09): "y en que quedo el tema de analizar que mas podemos implementar de RTB? respecto al pipeline (analisis sensibilidad,optimizacion, walkforward, montecarlo, frontend presentacion de informes de resultados..)? desde la ultima vez que analizamos RTB-MT5, RTBMT5 mejoro en algunos aspectos!!"
- S2 (user, verbatim, 2026-12-10): "Ok. Vamos continúa soluciona todos los problemas que encuentres y alcanzamos los objetivos iniciales propuestos"
- S3 (owner pattern, campaign-plateau-shortlist L4): "Sí, pero primero el diseño" — design for approval before code.
- S4 (binding, CLAUDE.md): Replay Nautilus decides performance; Cribado PnL never approves and may only order pre-mint optimization points (owner exception 2); determinism; fail-closed evidence binding; DSR/search-cost trial accounting must count every re-optimization trial; no edits to the Cribado hashed surface without owner authorization; current fixed-parameter dual WFO stays available.

## Tasks

- T1 — S1-S4 — worker (design doc `odd/tasks/campaign-true-wfo-design.md`, no code) — commit: pending
- T2 — S1-S4 — worker (implementation, after owner approval) — commit: pending

## Log

- L1 (2026-12-09, user): see S1.
- L2 (2026-12-10, user): see S2.
- L3 (evidence, rtb-mt5-pipeline-gap.md P1): MT5 `backend/src/rtb/walkforward/professional.py:148-193,362-444,533-536` confines selection to each train window, tests the selected parameters on the next window, pins the staged shortlist; Flow Campaign runs fixed-parameter dual WFO; Flow has standalone per-fold Optuna optimization in the WFO tool.
- L4 (evidence, 2026-12-09/10 forced campaigns): Rust Replay ~100 s per replayed day; Cribado ~20 s per 30-day point; dual WFO 3 folds x (10 IS + 5 OOS) ~2 h per candidate.
