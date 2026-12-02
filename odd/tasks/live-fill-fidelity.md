# Live fill fidelity (testnet session 05 findings)

The first real native-bracket trade on testnet (session diag-forced110-902a3ea7-05) showed that live records
fills incompletely and without fees. Backtest charges fees, so live under-reports cost: a live/backtest gap.

## Specs

- S1 Owner: «los resultados del back testing sean iguales que paper y operativa en vivo».
- S2 Observed: the exec client logged `Instrument BTCUSDT-PERP.BINANCE not in cache, sending order status report for reconciliation`, then `Generated inferred OrderFilled` for every fill. All fills had `commission=0.00000000 USDT` although Binance charges taker fees (~0.043 USDT per leg here); the ledger booked only the price loss (capital 200.00 → 199.94). Live fills must carry the real venue commission and trade ids, so the internal ledger and PnL include fees as the backtest does.
- S3 Observed: the SL (STOP_MARKET algo order) filled in two partials (0.0010 and 0.0008, trade_ids c79563cb… and 6087c959…) with the same ts_event 1796206080420000000; `fills/fills.jsonl` recorded only the first. LiveFillRecorder must record every distinct venue fill (dedup by trade_id, not by timestamp).
- S4 The fix must not change mainnet gate code, ExecutionGate rules or order routing; no file on the Cribado hashed surface changes (code_hash 731a0019e82e3ea8 on master 902a3ea7).

## Tasks

- T1 S2–S4 — exec client instrument provider loads the traded instrument so real fills (with commission) arrive; regression tests; recorder dedup by trade_id; tests with two partials sharing ts_event (writer). commit: —
- T2 S4 — related suites, gates, full suite, independent verifier; next authorized testnet session confirms real commissions (parent). commit: —

## Log

- L1 Owner: «bien ya que estemos mejorando El motor para operar en paper y en vivo ... los resultados del back testing sean iguales que paper y operativa en vivo».
- L2 Session 05 evidence (parent): fills.jsonl has 2 rows (entry 0.0018 @ 59703.0, SL 0.001 @ 59669.9), both commission 0.0; log shows three OrderFilled events, the two SL partials with identical ts_event.
- L3 Independent verifier on b027ae76: S2 PASS offline (both Binance exec configs load BTCUSDT-PERP.BINANCE; Nautilus 1.227.0 handler emits a real fill with trade_id and commission when the instrument is cached, a status report otherwise), S3 PASS (partials kept; compare_fills aggregates qty/VWAP/commission; mainnet evidence unaffected), S4 PASS (gates/routing unchanged, hash 731a0019e82e3ea8), S1 unverified until an authorized testnet session. Residual: the adapter still emits zero commission for a fill update without commission fields and a status report for untracked orders; the strategy ledger skips absent commission — deferred.
