# Replay speed and raw-L2 continuity

Fix the raw-L2 replay continuity bug, then cut fresh Replay Nautilus wall time
without changing replay results. Owner accepts losing the Cribado cache for speed.
Branches from `origin/master` in worktree `orca/workspaces/RTB-Flow-v1.0/backtest-audit`. Hashed edits remain subject to the explicit cache-impact authorization gate in `CLAUDE.md`.

## Specs

- S1 (owner): "vas a trbajar en el bug L2." The raw-L2 lanes must follow the Binance USD-M futures local-book procedure: drop diffs already folded into the seeding snapshot (`u <= lastUpdateId`), then require `pu == previous u`; `U == previous u + 1` is the Spot rule and must not be required. Applies to `l2_manifest.iter_continuous_bound_cycles`, `l2_replay.translate_l2_rows`, `l2_replay.index_segments` and `l2_runner._continuity`. Real-data evidence: 2026-11-18 had 841,404 of 843,376 diffs rejected by the Spot rule.
- S2 (owner): "febemos buscar una manera de disminuir los tiempos de backtesting. nones aceptable 40 horas para 300 dias." "mira que podemos implementar para mejorar la velocidad de backtesting sin perder fidelidad entre backesting y operativa real y paper".
- S3 (owner): "solo por mejorar el tiwmpo de backtesting podemos aceptsr perder la data cacheada". Cache invalidation is acceptable only for a meaningful speed gain. Before editing the hashed surface, state the exact files and affected cache-day count and obtain explicit owner authorization per `CLAUDE.md`; record the `code_hash` change for each such commit.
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
| T5 | S2,S3,S4 | evaluate Parquet->tick conversion only if measured; hashed edits require the cache authorization gate | pending |
| T6 | S2,S4,S6 | independent replay launcher; historical parity and throughput verified (L7) | launcher work-unit commit |
| T7 | S5 | Judgment Day on speed changes | pending |

## Log

- L1 (user): "vas a trbajar en el bug L2. y luego vas a interpetar el siguiente informe. febemos buscar una manera de disminuir los tiempos de backtesting. nones aceptable 40 horas para 300 dias. es decir necesiro casi 2 dias para evaluar una estrategia de la cual no estamos seguros tener edge..... se nos ira la vida asi .. mira que podemos implementar para mejorar la velocidad de backtesting sin perder fidelidad entre backesting y operativa real y paper..... solo por mejorar el tiwmpo de backtesting podemos aceptsr perder la data cacheada... cualquier trabajo en rama y o worktree y claro dia de jucio cuando aplique....."
- L2 (user): "interpreta el contenido completo https://chatgpt.com/s/t_6b01eae24f7c81919e86ba278bc19b61"
- L3 Evidence (2026-11-20 measurements): fresh Replay ~3,170-3,400 ticks/s non-depth (vpoc_4h_breakout_long), ~2,070 ticks/s depth (momentum_long); 460,018,930 aggTrades over 299 local days -> ~40 h / ~62 h per strategy. cProfile: depth run StackingActor._publish 72%; non-depth run indicators/general (volume_profile 26%, bar_stats, vwap, ohlcv). Synthetic quotes ~0 cost. Bucketed depth path (load_depth), not raw-L2 reconstruct_book_at, was used by momentum_long.
- L4 T1 done (merged PR #274, `7cac1f42`): shared `FuturesL2Continuity` state machine (l2_replay.py) used by translate_l2_rows, index_segments, l2_runner._continuity, l2_manifest.iter_continuous_bound_cycles and the tape auditor. Judgment Day: 2 blind judges, 7 severe rows (cross-lane disagreement, range/backward checks, first-event bridge, stale reseed, checkpoint-extended segments) -> round 1 fixed all, re-judge verified -> APPROVED. Real 2026-11-18: before 33,836 CLEARs / longest segment 0 s; after 11 CLEARs (6 seeds + 5 real gaps), 6 segments, longest 13.5 h. code_hash 0e6566fcee0db35d unchanged.
- L5 T6 implementation and usage documented on `perf/replay-speed`. Focused tests: 13 passed. Independent verification reproduced inherited Fresh request variables binding subprocesses to another run; removing that exact context kept the foreign manifest byte-identical, independently rechecked. Fixture serial/parallel trades, equity and stable metrics matched. The 30-strategy pilot used an earlier launcher revision; its elapsed time alone is not a controlled speed comparison or evidence of faster single-strategy replay. No cache rebuild. Pre-review gates: PR fidelity 189 passed, 1 skipped; determinism 3 passed; Cribado hash unchanged.
- L6 T6 Judgment Day: two blind judges; JD-A-001/002 and JD-B-001/002 verified after two scoped rounds. The launcher preserves caller-relative inputs, isolates Fresh request context, reports partial/blocked outputs as unsuccessful, and stops submitting new work after Ctrl+C (including the Windows Python 3.11 regression). Final verification: 21 focused tests, PR fidelity 189 passed / 1 skipped, determinism 3 passed, saved fixture baseline IDENTICAL, and Cribado hash `0e6566fcee0db35d`. Judgment: APPROVED.
- L7 T6 historical BTCUSDT, March 9–11, 2026: two strategies, 3/3 days each, same native execution config. `trades.json` and `equity.json` byte-identical, stable metrics identical, including 27 simulated trades in the diagnostic strategy. One worker: 2,829.0 s; two: 1,694.3 s (1.670× batch speedup, 40.1% less elapsed time). Each individual run took longer with two workers. One paired trial, no peak RAM measurement or extrapolation to longer runs or higher concurrency.

