# Search-cost trial identity and missing live commissions

## Specs

- S1 Owner: «resuelve: ... Cribado y Replay se cuentan como dos trials en el costo de búsqueda. Un fill que llega sin campos de comisión queda registrado con comisión 0.»
- S2 Search cost: the independent verifier showed that Replay-only producer fields (`latency_model_ms`, `maker_fees_pct`) enter the search-cost trial identity, so a candidate's Cribado and its fresh Replay count as two trials (also on master 902a3ea7). One candidate configuration evaluated by Cribado and then confirmed by Replay is ONE trial for multiple-testing corrections (DSR/PBO, planned/recovered counts). Fix the identity so stage-specific producer/execution metadata never creates extra trials, while genuinely different candidate configurations (YAML hash, parameters, window) still count separately. Existing persisted attempts must be recomputed consistently (projection), not deleted. Document the DSR/PBO impact.
- S3 Live commission: Nautilus 1.227.0's Binance adapter can emit a fill with zero commission when the trade update has no commission fields; the strategy (backend_nautilus/signals/yaml_signal_strategy.py ~:3164, 4993-5003) records explicit zero, skips absent commission, and books realized PnL without imputing fees, so live under-reports cost versus the backtest (which always charges fees). When a live fill arrives with zero/absent commission, the ledger must charge the venue fee computed from the instrument's fee rate for that liquidity side (taker/maker) and mark the fill/trade as `commission_imputed`, logging once per session; real non-zero commissions are kept as-is. Backtest output must stay byte-identical to master (SimulatedExchange always provides commission). No change to mainnet gates, ExecutionGate or routing.
- S4 code_hash must stay unchanged by this branch (campaign and signals are not on the hashed surface).

## Tasks

- T1 S2 — search-cost trial identity + projection + docs (writer A). commit: —
- T2 S3 — live commission imputation + tests (writer B). commit: —
- T3 S4 — gates, full suite, independent verifier, PR (parent). commit: —

## Log

- L1 Owner: «resuelve: Documentación y memorias ... FlowEma en live no recibe los snapshots de delta (DeltaSnapshot). El backtest descarta el trade que sigue a un período vacío. Cribado y Replay se cuentan como dos trials en el costo de búsqueda. Un fill que llega sin campos de comisión queda registrado con comisión 0.»
