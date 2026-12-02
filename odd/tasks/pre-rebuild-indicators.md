# Pre-rebuild indicator fixes (FlowEma live, empty-period trades)

Two indicator defects found during the live/backtest parity work. Both touch the Cribado hashed surface, so
they must land BEFORE the single cache rebuild (master a7125fdd has code_hash 2eea193efb6342c2 and 0 days built).

## Specs

- S1 Owner: «resuelve: ... FlowEma en live no recibe los snapshots de delta (DeltaSnapshot). El backtest descarta el trade que sigue a un período vacío.»
- S2 FlowEma live: testnet session logs showed `[ERROR] DataClient-BINANCE: Cannot subscribe to <class 'backend_nautilus.indicators.orderflow.delta_actor.DeltaSnapshot'> (not implemented)` (5x). FlowEmaActor.on_start subscribes `subscribe_data(DataType(DeltaSnapshot, metadata={"tf": tf}), instrument_id=...)` (backend_nautilus/indicators/orderflow/flow_ema_actor.py:54-59), which Nautilus routes to the venue data client; DeltaActor publishes via `publish_data` on the message bus (delta_actor.py:191-201). In live, `flow_ema_{tf}` must receive every DeltaSnapshot exactly as in backtest, and no venue subscription error may be logged. Backtest/Cribado output must stay byte-identical to master.
- S3 Empty period: backtest builds no bar for a period without trades (catalog_helpers.bars_from_df, :282-304). Footprint (footprint.py inclusive-period check; footprint_actor.on_bar closes the active period and opens the next one) then treats the first trade of the following period as outside the active period and discards it (`fuera del periodo activo ... — descartado`). A trade must be counted in the period it belongs to even if one or more preceding periods had no trades. Expected: output changes ONLY on tapes with empty periods; tapes without empty periods stay byte-identical to master; live and backtest give the same result for the same tape; checkpoints round-trip. Other actors with the same pattern must be checked and listed.
- S4 After both: report the new code_hash; only the files needed change on the hashed surface; determinism (two identical runs bit-exact) holds.

## Tasks

- T1 S2 — FlowEma live subscription (writer A). commit: —
- T2 S3 — empty-period trade handling in Footprint (+ audit of other actors) (writer B). commit: —
- T3 S4 — A/B vs master on pilot days (byte-identical where no empty period), gates, full suite, independent verifier, Judgment Day, PR (parent). commit: —

## Log

- L1 Owner: «resuelve: Documentación y memorias ... FlowEma en live no recibe los snapshots de delta (DeltaSnapshot). El backtest descarta el trade que sigue a un período vacío. Cribado y Replay se cuentan como dos trials en el costo de búsqueda. Un fill que llega sin campos de comisión queda registrado con comisión 0.»
