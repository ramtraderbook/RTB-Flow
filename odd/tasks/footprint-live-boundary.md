# Footprint live bar-boundary trades

In live, the Footprint period rolls only on the 5m bar event; a trade of the next period that arrives before
the late bar event is discarded (`fuera del periodo activo ... descartado`). Backtest/Cribado never hit it
because the closing bar sorts before a strictly later tick. Fix the live divergence without changing backtest output.

## Specs

- S1 Owner: «los resultados del back testing sean iguales que paper y operativa en vivo».
- S2 Owner choice (2026-12-02): "Arreglar primero, rebuild después (Recomendado)" — fix the Footprint before the single cache rebuild; touching the hashed indicator files is authorized for this fix.
- S3 Observed in testnet session diag-forced110-902a3ea7-05: `[ERROR] backend_nautilus.indicators.orderflow.footprint: Trade ts 1796206200228 fuera del periodo activo [5m] (1796205900000-1796206200000) — descartado` (3x). Cause: backend_nautilus/indicators/orderflow/footprint.py:401-410 rejects trades outside the active period; footprint_actor.py:332-350 rolls periods only in on_bar; on_trade_tick (:288-310) only forwards.
- S4 For late bars, defer only the affected timeframe's trade copy; ingest it when that timeframe opens its matching period, retain later copies, and discard older copies with the master log line. Other timeframes ingest immediately. An empty-period trade's discard log is emitted when the next bar of that timeframe arrives, not at arrival; logs are not publications. Shared checks and live publication happen once at trade arrival; their live order need not match bars-first replay. Exact-boundary ties remain unchanged. Pending copies are checkpointed and capped at 50,000 total, fail closed.
- S5 Backtest and Cribado output must stay byte-identical: same published registry values and order, signals, native fills, trades/equity, metrics and checkpoint continuation, on the manifest-verified pilot inputs (Aug 1–4) and the Cribado fixture; the native (Rust) Footprint path must behave the same; determinism tests pass.
- S6 code_hash changes (expected, authorized). No other hashed file changes beyond what the fix needs. Record the new hash.

## Tasks

- T1 S3–S5 — RED live-ordering test (tick after boundary before bar), fix in the Footprint calculator/actor (e.g. defer early trades to the next period instead of dropping), native path parity, unit + checkpoint tests (writer). commit: —
- T2 S5–S6 — Replay A/B vs master on pilot inputs, Cribado fixture snapshot identity, gates, full suite, independent verifier (parent). commit: —

## Log

- L1 Owner: «mientras tú estás aquí mejorando o terminando el motor para operar en paper y en vivo, podría yo en otra sesión cachear la data... antes quiero que me digas si ya terminamos por completo las migraciones a RUST»; then chose "Arreglar primero, rebuild después (Recomendado)".
- L2 Cache impact: master 902a3ea7 is at code_hash 731a0019e82e3ea8 with zero cached days built (Lab still on 7e5a984f / ccbd18b643bcba36), so this hash change loses no built days; the planned single rebuild moves to the post-fix hash.
- L3 Implementation: hold queue in arrival order (cap 50_000, fail closed on overflow), flush held trades with ts <= E before applying a bar ending at E, release held trades contained in every active period after applying it; queue in checkpoint state. Footprint boundary 17, native 21, parity 21, checkpoint 31 tests pass; new code_hash 14b161ea5b79bba9. Separate finding: backtest builds no bar for an empty period (catalog_helpers.py:282-304), so a trade after an empty period is discarded in backtest; out of scope, tracked.
- L4 Independent verification rejected L3: after a sparse replay gap the global queue delayed the 1h publication and shared counter (1/1 rather than master's 2/2). Redesign to defer per timeframe, with shared processing at arrival; publication-by-publication replay identity remains required. Empty-period discard logs occur when the timeframe's next bar arrives, rather than at trade arrival; registry and snapshot publications remain identical.
