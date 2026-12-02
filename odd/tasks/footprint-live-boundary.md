# Footprint live bar-boundary trades

In live, the Footprint period rolls only on the 5m bar event; a trade of the next period that arrives before
the late bar event is discarded (`fuera del periodo activo ... descartado`). Backtest/Cribado never hit it
because the closing bar sorts before a strictly later tick. Fix the live divergence without changing backtest output.

## Specs

- S1 Owner: «los resultados del back testing sean iguales que paper y operativa en vivo».
- S2 Owner choice (2026-12-02): "Arreglar primero, rebuild después (Recomendado)" — fix the Footprint before the single cache rebuild; touching the hashed indicator files is authorized for this fix.
- S3 Observed in testnet session diag-forced110-902a3ea7-05: `[ERROR] backend_nautilus.indicators.orderflow.footprint: Trade ts 1796206200228 fuera del periodo activo [5m] (1796205900000-1796206200000) — descartado` (3x). Cause: backend_nautilus/indicators/orderflow/footprint.py:401-410 rejects trades outside the active period; footprint_actor.py:332-350 rolls periods only in on_bar; on_trade_tick (:288-310) only forwards.
- S4 For late bars, defer only the affected timeframe's trade copy; ingest it when that timeframe opens its matching period, retain later copies, and discard older copies with the master log line. Other timeframes ingest immediately. After a 5m bar ending at E is applied and drained, remaining pending copies with timestamps at or before E are discarded with the master log line: later bars exceed the L3 broken-feed limit. Discard logs are delayed, not publications. Shared checks and live publication happen once at trade arrival; their live order need not match bars-first replay. Exact-boundary ties remain unchanged. Pending copies use normalized values and a checkpointed global arrival sequence. A pending timestamp equal to the newly opened period start is discarded. The total cap is 50,000; overflow discards all copies of the oldest arrival with the master log line and emits one warning per actor.
- S5 Backtest and Cribado output must stay byte-identical: same published registry values and order, signals, native fills, trades/equity, metrics and checkpoint continuation, on the manifest-verified pilot inputs (Aug 1–4) and the Cribado fixture; the native (Rust) Footprint path must behave the same; determinism tests pass.
- S6 code_hash changes (expected, authorized). No other hashed file changes beyond what the fix needs. Record the new hash.

## Tasks

- T1 S3–S5 — RED live-ordering test (tick after boundary before bar), fix in the Footprint calculator/actor (e.g. defer early trades to the next period instead of dropping), native path parity, unit + checkpoint tests (writer). commit: —
- T2 S5–S6 — Replay A/B vs master on pilot inputs, Cribado fixture snapshot identity, gates, full suite, independent verifier (parent). commit: —

## Log

- L1 Owner: «mientras tú estás aquí mejorando o terminando el motor para operar en paper y en vivo, podría yo en otra sesión cachear la data... antes quiero que me digas si ya terminamos por completo las migraciones a RUST»; then chose "Arreglar primero, rebuild después (Recomendado)".
- L2 Cache impact: master 902a3ea7 is at code_hash 731a0019e82e3ea8 with zero cached days built (Lab still on 7e5a984f / ccbd18b643bcba36), so this hash change loses no built days; the planned single rebuild moves to the post-fix hash.
- L3 Implementation: hold queue in arrival order (cap 50_000, fail closed on overflow), flush held trades with ts <= E before applying a bar ending at E, release held trades contained in every active period after applying it; queue in checkpoint state. Footprint boundary 17, native 21, parity 21, checkpoint 31 tests pass; new code_hash 14b161ea5b79bba9. Separate finding: backtest builds no bar for an empty period (catalog_helpers.py:282-304), so a trade after an empty period is discarded in backtest; out of scope, tracked.
- L4 Independent verification rejected L3: after a sparse replay gap the global queue delayed the 1h publication and shared counter (1/1 rather than master's 2/2). Redesign to defer per timeframe, with shared processing at arrival; publication-by-publication replay identity remains required. Empty-period discard logs are delayed rather than emitted at trade arrival; registry and snapshot publications remain identical.
- L5 Independent multi-day verification found pending copies for long timeframes could overflow after gaps. A 5m bar now expires remaining copies through its end after draining, bounding deferral to the L3 broken-feed limit. Resulting code_hash: `929fd4fc3c2b1e65`.
- L6 Dense ordered post-gap tapes can reach the cap before the next 5m bar; overflow now evicts the oldest copy instead of aborting and warns once per actor. Resulting code_hash: `4f411739b5dc3977`.
- L7 Judgment Day identified exact-boundary pending ingestion, global FIFO, input normalization and fast-path overhead defects; the fix uses strict pending start bounds, normalized copies and grouped arrival-sequence eviction. Resulting code_hash: `2eea193efb6342c2`.
- L8 Judgment Day round 2 (scoped, final): all round-1 items closed (A-001 strict start, A-002 global FIFO, A-003/B-001 normalized copies, A-004/B-002 hot path); 0 mismatches vs master on 3,600 fuzz tapes across catalog, run_replay_loop and L2 producers (negative control on 2f98c281: 266 mismatches). Verdict: APPROVED. Suggestions: real L2 producer test added (this commit); ~9% add_trade microbenchmark overhead with nothing pending attributed to the pre-existing per-timeframe helper call, ~0.1% of a full Replay, accepted.
