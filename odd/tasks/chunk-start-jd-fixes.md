# Chunk-start Judgment Day fixes (target 3bbf12f)

Fixes for the four Judgment Day findings on chunk-start state before the 300-day Cribado cache (2x150, 60 warmup days).
Ledger: `results/judgment_day_chunkstart_3bbf12f/ledger_round0.json`; judge evidence in `judge_a.txt` / `judge_b.txt`.

## Specs
- S1 (JD-001, confirmed): seeds from klines must never use data at/after the replay start. A bar counts only if `open_time + period <= replay_start_ms`; aggregate only closed 1m rows. CVD/Delta (and every actor using `BaseAccumulatorActor._seed_all_from_parquet`) must receive the real replay start. Published values must not change when klines after the start change.
- S2 (JD-002, confirmed): VPIN bucket phase must not depend on where a chunk started. Owner-approved design: VPIN volume buckets restart at each UTC day start (sim-time), identically in live and replay (both engines), so a chunk seam converges after one day.
- S3 (JD-003, suspect): verify whether the trade-count seed (kline `trades`) and the stream count (aggTrades) are different populations; if confirmed, make seed and stream count the same population (seed from aggTrades, or no seed and publish None until own data), same in both engines.
- S4 (JD-004, suspect): verify whether the active footprint seed admits the forming 1m candle on a non-minute-aligned start; if confirmed, use only closed minutes (`open_time + 60000 <= start`).
- Owner L1: "si. soluciona todo" (fix all four; verify suspects first).

## Tasks
- T1 S1+S4 — worker A — commit: 13e8467
- T2 S2 — worker B — commit: 41c4bd4 (Nautilus-only: legacy has no VPIN)
- T3 S3 — worker C — commit: 4d5fd39 (confirmed: kline trades/aggTrades = 2.32-2.41)
- T4 docs §3.3, re-judgment, native review, hash, ops root — parent — pending

## Log
- L1: "si. soluciona todo"
- L2: S3 confirmed with real data (ratio 2.41/2.32/2.33). S2 legacy has no VPIN, owner-authorized fix all => Nautilus-only. code_hash 01962064e427a126.
