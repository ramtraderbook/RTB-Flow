# Pre-rebuild indicator fixes (FlowEma live, empty-period trades)

Two indicator defects found during the live/backtest parity work. Both touch the Cribado hashed surface, so
they must land BEFORE the single cache rebuild (master a7125fdd has code_hash 2eea193efb6342c2 and 0 days built).

## Specs

- S1 Owner: «resuelve: ... FlowEma en live no recibe los snapshots de delta (DeltaSnapshot). El backtest descarta el trade que sigue a un período vacío.»
- S2 FlowEma live: testnet session logs showed `[ERROR] DataClient-BINANCE: Cannot subscribe to <class 'backend_nautilus.indicators.orderflow.delta_actor.DeltaSnapshot'> (not implemented)` (5x). FlowEmaActor.on_start subscribes `subscribe_data(DataType(DeltaSnapshot, metadata={"tf": tf}), instrument_id=...)` (backend_nautilus/indicators/orderflow/flow_ema_actor.py:54-59), which Nautilus routes to the venue data client; DeltaActor publishes via `publish_data` on the message bus (delta_actor.py:191-201). In live, `flow_ema_{tf}` must receive every DeltaSnapshot exactly as in backtest, and no venue subscription error may be logged. Backtest/Cribado output must stay byte-identical to master.
- S3 Backtest bar sources (catalog bars_from_df, Cribado cache build, Compat PeriodBoundaryTracker; the experimental L2 BoundBarAccumulator emits empty-period bars only between observed trades inside a segment — trailing bars to the segment end are deferred to a separate unit because they require anchor-driven advancement in l2_manifest) reproduce live's deterministic bar cadence: after initialization (first trade, or carried last close), every timeframe emits a bar for every period whose end is <= the producer's explicit window end (day end, range end, chunk/segment end); a period with no trades yields OHLC = previous close, volume 0. Trade-to-bucket assignment by exchange timestamp [start, end) is unchanged (live's boundary assignment depends on arrival latency; documented residual). Processing consecutive windows with carried state equals one continuous run over their union in content and dispatch order, including warmup/chunk starts and checkpoint resume. Identity: when the producer emits no empty-period bar (no gaps between trades and no trailing empty period before the window end), every output is byte-identical to master; every other difference is attributed to an emitted empty-period bar. Footprint keeps master's code and its trade-conservation oracle passes on gap tapes.
- S4 After both: report the new code_hash; only the files needed change on the hashed surface; determinism (two identical runs bit-exact) holds.

## Tasks

- T1 S2 — FlowEma live subscription (writer A). commit: —
- T2 S3 — empty-period trade handling in Footprint (+ audit of other actors) (writer B). commit: —
- T3 S4 — A/B vs master on pilot days (byte-identical where no empty period), gates, full suite, independent verifier, Judgment Day, PR (parent). commit: —

## Log

- L1 Owner: «resuelve: Documentación y memorias ... FlowEma en live no recibe los snapshots de delta (DeltaSnapshot). El backtest descarta el trade que sigue a un período vacío. Cribado y Replay se cuentan como dos trials en el costo de búsqueda. Un fill que llega sin campos de comisión queda registrado con comisión 0.»
- L2 Owner: «Debemos solucionar este tema. Soluciona este tema. Y es obvio que vamos a tener que cachar de nuevo la data. Toda la data vamos a tener que cachear porque ya hemos modificado muchos indicadores, muchas lógicas del motor.»
- L3 Parent decision: "Root cause is a live/backtest bar-semantics gap (live: bar per period incl. empty, left-open (start,end]; backtest: sparse, [start,end)). S3 amended: outputs must match the live bar semantics established from the installed Nautilus TimeBarAggregator; on tapes with no empty period and no trade exactly on a bar boundary, output stays byte-identical to master; every other difference must be attributed to an empty-period bar or a boundary trade, proven against Nautilus-aggregated bars."
- L4 Parent decision: Live assigns ticks to bars by arrival relative to the wall-clock timer, so boundary assignment depends on network latency and cannot be reproduced bit-exact by a backtest. Keep deterministic exchange-timestamp bucketing [start, end); the boundary residual is a by-design latency effect. After initialization live emits a bar each period, with empty OHLC equal to the previous close and volume 0. S3 now requires bars for every period between each timeframe's first and last observed bucket, using occupied-bar timestamps; gap-free tapes remain byte-identical to master and every difference must be attributed to an empty-period bar.
- L5 Parent decision: Live's timer fires at every period end without waiting for later trades; emit initialized bars through each explicit window end, carry continuity across windows and checkpoints, and preserve canonical coincident-bar dispatch ordering.
- L6 Parent decision: Experimental L2 BoundBarAccumulator emits empty-period bars only between observed trades inside a segment; trailing bars to the segment end are deferred to a separate unit because they require anchor-driven advancement in l2_manifest.
- L7 Parent decision: Old sparse-bar catalog markers fail closed with the affected range and exact --force reconversion command; no catalog data is rewritten without an operator running that command.
