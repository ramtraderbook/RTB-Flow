# Replay speed and raw-L2 continuity

Fix the raw-L2 replay continuity bug, then cut fresh Replay Nautilus wall time
without changing replay results. Owner accepts losing the Cribado cache for speed.
Branches from `origin/master` in worktree `orca/workspaces/RTB-Flow-v1.0/backtest-audit`.

## Specs

- S1 (owner): "vas a trbajar en el bug L2." The raw-L2 lanes must follow the Binance USD-M futures local-book procedure: drop diffs already folded into the seeding snapshot (`u <= lastUpdateId`), then require `pu == previous u`; `U == previous u + 1` is the Spot rule and must not be required. Applies to `l2_manifest.iter_continuous_bound_cycles`, `l2_replay.translate_l2_rows`, `l2_replay.index_segments` and `l2_runner._continuity`. Real-data evidence: 2026-11-18 had 841,404 of 843,376 diffs rejected by the Spot rule.
- S2 (owner): "febemos buscar una manera de disminuir los tiempos de backtesting. nones aceptable 40 horas para 300 dias." "mira que podemos implementar para mejorar la velocidad de backtesting sin perder fidelidad entre backesting y operativa real y paper".
- S3 (owner): "solo por mejorar el tiwmpo de backtesting podemos aceptsr perder la data cacheada". Edits to the Cribado hashed surface are authorized for speed work; each such commit must state the `code_hash` change.
- S4 Fidelity contract: every speed change keeps fresh Replay outputs identical: `trades.json`, `equity.json` and stable `metrics.json` (`scripts/backtest_audit_baseline.py --compare`), plus a real-data multi-day parity run with a strategy that trades, compared trade by trade. Determinism tests must pass. No change to indicator semantics, signal logic, event order or live/paper code paths.
- S5 (owner): "cualquier trabajo en rama y o worktree y claro dia de jucio cuando aplique".
- S6 (owner): "interpeta el contenido completo" of the shared report (ChatGPT share t_6b01eae2...): measure per phase before optimizing; incremental full-book L2 reconstruction behind parity; batching only if event order is preserved; parallelize independent replays, never split one replay in time; no approximate fast mode as validation.

## Tasks

| ID | Specs | Route | Commit |
|---|---|---|---|
| T1 | S1,S5 | inline + Judgment Day (APPROVED) | see L4 |
| T2 | S2,S4,S6 | inline: phase benchmark + parity harness (real data, trading strategy) | pending |
| T3 | S2,S3,S4 | optimize StackingActor (depth, not hashed) | pending |
| T4 | S2,S3,S4 | optimize general indicators hotspots (hashed) | pending |
| T5 | S2,S3,S4 | vectorize Parquet->TradeTick/QuoteTick conversion (hashed) | pending |
| T6 | S2,S4,S6 | parallel orchestration of independent replays | pending |
| T7 | S5 | Judgment Day on speed changes | pending |

## Log

- L1 (user): "vas a trbajar en el bug L2. y luego vas a interpetar el siguiente informe. febemos buscar una manera de disminuir los tiempos de backtesting. nones aceptable 40 horas para 300 dias. es decir necesiro casi 2 dias para evaluar una estrategia de la cual no estamos seguros tener edge..... se nos ira la vida asi .. mira que podemos implementar para mejorar la velocidad de backtesting sin perder fidelidad entre backesting y operativa real y paper..... solo por mejorar el tiwmpo de backtesting podemos aceptsr perder la data cacheada... cualquier trabajo en rama y o worktree y claro dia de jucio cuando aplique....."
- L2 (user): "interpreta el contenido completo https://chatgpt.com/s/t_6b01eae24f7c81919e86ba278bc19b61"
- L3 Evidence (2026-11-20 measurements): fresh Replay ~3,170-3,400 ticks/s non-depth (vpoc_4h_breakout_long), ~2,070 ticks/s depth (momentum_long); 460,018,930 aggTrades over 299 local days -> ~40 h / ~62 h per strategy. cProfile: depth run StackingActor._publish 72%; non-depth run indicators/general (volume_profile 26%, bar_stats, vwap, ohlcv). Synthetic quotes ~0 cost. Bucketed depth path (load_depth), not raw-L2 reconstruct_book_at, was used by momentum_long.
- L4 T1 done: shared `FuturesL2Continuity` state machine (l2_replay.py) used by translate_l2_rows, index_segments, l2_runner._continuity, l2_manifest.iter_continuous_bound_cycles and the tape auditor. Judgment Day: 2 blind judges, 7 severe rows (cross-lane disagreement, range/backward checks, first-event bridge, stale reseed, checkpoint-extended segments) -> round 1 fixed all, re-judge verified -> APPROVED. Real 2026-11-18: before 33,836 CLEARs / longest segment 0 s; after 11 CLEARs (6 seeds + 5 real gaps), 6 segments, longest 13.5 h. code_hash 0e6566fcee0db35d unchanged.

