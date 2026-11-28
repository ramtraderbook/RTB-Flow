# BTCUSDT VWAP reclaim long 5m — offline validation
Research branch `research/vwap-reclaim-long-5m` from `7aa97719`. One immutable research candidate, no provider use, no publication or trading. No promotion or Campaign approval implied by standalone research evidence.

## Specs

- S1: "ok continua resuelve todo"
- S2: "Recuperación de VWAP, long 5m (recomendada)"

## Tasks

- [x] T1 [S1,S2] Freeze one candidate and protocol, preflight current cache/feeds without scoring holdout; route: isolated local research; receipt: L5, this freeze slice.
- [ ] T2 [S1,S2] Run Cribado activity-only on the predeclared research interval; route: isolated public cache evaluator; commit: pending; status: in progress.
- [ ] T3 [S1,S2] Run fresh Nautilus Replay only on a qualifying candidate, audit trades and compare against frozen thresholds; route: isolated background job; commit: pending.
- [ ] T4 [S1,S2] Run prespecified, fixed-parameter walk-forward if Replay qualifies; report observed outcome and leave untouched holdout reserved for subsequent promotion; route: isolated background job; commit: pending.

## Log

- L1 (user): "ok continua resuelve todo".
- L2 (user choice): "Recuperación de VWAP, long 5m (recomendada)".
- L3 (scope): Offline, no provider billing/publishing/paper/testnet; no Campaign owner checkpoint is implicitly approved. The public standalone research lane can validate Cribado, fresh Replay and WFO without impersonating a Campaign or claiming `APPROVED_FOR_PAPER` / `PRODUCT_REJECTED` receipts; any later formal promotion requires its own governance. One hypothesis, no post-result tuning or replacement. Installed cache and market data read-only; no edits to hashed producers.
- L4 (pre-registration, before accessing outcomes): Development 2026-08-03 through 2026-09-01 UTC inclusive. Independent holdout 2026-09-27 through 2026-10-26 UTC inclusive, reserved and not scored in this first ladder. Activity gate: at least 10 distinct booked entry timestamps, no Cribado PnL/WR decision. Native research gate: at least 10 distinct trades, positive verified `total_pnl_haircut`, no liquidation, and trade-level fill audit before WFO. WFO uses three rolling fixed-parameter folds (10 IS, 5 fold-OOS, one day each purge/embargo) with the existing verdict; holdout is distinct from internal fold OOS. Virtual capital 5,000 USDT and leverage 1; taker 0.055%, maker 0.020%, slippage 0.01%; no real orders. Use exact candidate hash throughout. Any failing gate ends this candidate honestly; an infrastructure error is not a product rejection and allows only same-binding recovery.
- L5 (binding/preflight): Local YAML `odd/research/vwap-reclaim-long-5m/strategies/btcusdt_vwap_daily_reclaim_delta_long_5m.yaml`, SHA-256 `0d6daf601125fcc86942132c6d73efc61800c3a5bd375dba368a2bef4e33c314`. Long 5m, session reclaim event `LONG_RECLAIM` and positive 5m delta, range/bull context, SL 0.3%, TP 1.5R, 30-min max hold, USD 333.33 fixed notional; outside the operative strategy registry. `job-24` exited before any data checks on required `description` metadata; descriptions added before freeze, no change to rules. `job-25` exited 0 and `results/vwap_reclaim_long_5m/t1-preflight.json` confirms 30/30 content-loaded installed Cribado dates under `ccbd18b643bcba36`, expected actual VWAP/Delta actors and indicator types on three sampled development days. Raw aggTrade/kline/OI files exist for both intervals (30/30 each); holdout inventory was filename presence only, no scoring.
