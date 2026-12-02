# Footprint live bar-boundary trades

In live, the Footprint period rolls only on the 5m bar event; a trade of the next period that arrives before
the late bar event is discarded (`fuera del periodo activo ... descartado`). Backtest/Cribado never hit it
because the closing bar sorts before a strictly later tick. Fix the live divergence without changing backtest output.

## Specs

- S1 Owner: «los resultados del back testing sean iguales que paper y operativa en vivo».
- S2 Owner choice (2026-12-02): "Arreglar primero, rebuild después (Recomendado)" — fix the Footprint before the single cache rebuild; touching the hashed indicator files is authorized for this fix.
- S3 Observed in testnet session diag-forced110-902a3ea7-05: `[ERROR] backend_nautilus.indicators.orderflow.footprint: Trade ts 1796206200228 fuera del periodo activo [5m] (1796205900000-1796206200000) — descartado` (3x). Cause: backend_nautilus/indicators/orderflow/footprint.py:401-410 rejects trades outside the active period; footprint_actor.py:332-350 rolls periods only in on_bar; on_trade_tick (:288-310) only forwards.
- S4 A trade whose timestamp belongs to a later period must never be dropped: it must be counted in the period it belongs to, with the same published values the backtest would produce for the same tape (bar-before-tick order).
- S5 Backtest and Cribado output must stay byte-identical: same published registry values and order, signals, native fills, trades/equity, metrics and checkpoint continuation, on the manifest-verified pilot inputs (Aug 1–4) and the Cribado fixture; the native (Rust) Footprint path must behave the same; determinism tests pass.
- S6 code_hash changes (expected, authorized). No other hashed file changes beyond what the fix needs. Record the new hash.

## Tasks

- T1 S3–S5 — RED live-ordering test (tick after boundary before bar), fix in the Footprint calculator/actor (e.g. defer early trades to the next period instead of dropping), native path parity, unit + checkpoint tests (writer). commit: —
- T2 S5–S6 — Replay A/B vs master on pilot inputs, Cribado fixture snapshot identity, gates, full suite, independent verifier (parent). commit: —

## Log

- L1 Owner: «mientras tú estás aquí mejorando o terminando el motor para operar en paper y en vivo, podría yo en otra sesión cachear la data... antes quiero que me digas si ya terminamos por completo las migraciones a RUST»; then chose "Arreglar primero, rebuild después (Recomendado)".
- L2 Cache impact: master 902a3ea7 is at code_hash 731a0019e82e3ea8 with zero cached days built (Lab still on 7e5a984f / ccbd18b643bcba36), so this hash change loses no built days; the planned single rebuild moves to the post-fix hash.
