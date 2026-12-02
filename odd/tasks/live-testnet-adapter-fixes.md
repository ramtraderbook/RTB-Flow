# Live testnet adapter fixes

The first authorized testnet diagnostic session (diag-brackets-f2177850-02, 2026-12-02) ran 30 min with
`--testnet-exec --native-brackets` but received no market data, so no signal, order or fill happened.
Fix the live-lane defects it exposed so the next authorized session can validate native brackets trade by trade.

## Specs

- S1 Market data must connect on testnet. Observed: `DataClient-BINANCE: Error running '_connect' ValidationError(Invalid enum value 'TRADING_HALT' - at $.symbols[743].status)`; DataEngine never connected (120 s timeout). Cause (parent introspection): nautilus_trader 1.227.0 `BinanceFuturesContractStatus` has only PENDING_TRADING, TRADING, PRE_DELIVERING, DELIVERING, DELIVERED, PRE_SETTLE, SETTLING, CLOSE, and `BinanceFuturesSymbolInfo.status` is decoded for the whole exchangeInfo `symbols` array (futures/schemas/market.py, futures/http/market.py), so `load_ids` cannot avoid it. Do not edit site-packages and do not change dependencies. An unknown status on another symbol must not stop the session; an unknown or non-TRADING status on the traded symbol (BTCUSDT) must fail closed.
- S2 `Could not read REAL venue account status: 'currency' argument was None` must not repeat every 500 ms (observed ~3560 times in 30 min); the cockpit must read the real USDT balance of a multi-currency futures account (scripts/run_live_nautilus.py `_read_real_account_status`, ~:2009-2028).
- S3 `Post-connect venue-position check: venue read failed: 'Portfolio' object has no attribute 'positions_open'` (scripts/run_live_nautilus.py `_read_real_portfolio_position`, ~:1960-1977) must use the correct 1.227.0 API so the post-connect venue position read works.
- S4 `live.publisher: Could not sign session snapshot ... [WinError 5] Access is denied` on rename to `snapshot.json.sig` (~:2843-2883): a published snapshot must get its detached signature (campaign ingestion needs both, docs/CAMPAIGN_OPERATOR_RUNBOOK.md:47), or report a precise, non-silent failure.
- S5 The market-data credential log is misleading: `No Binance API key/secret found ... Set BINANCE_TESTNET_API_KEY / BINANCE_TESTNET_API_SECRET` while execution uses BINANCE_FUTURES_TESTNET_*. Public market data needs no key; the message must not suggest a missing configuration.
- S6 No change to mainnet gate code, ExecutionGate rules or order routing; no file on the Cribado hashed surface changes (code hash stays 731a0019e82e3ea8); backtest unchanged. Consequence accepted (L3): restoring a working venue position read (S3) re-enables the existing post-connect check, which now trips on an untracked open venue position as designed (it was silently disabled at baseline because Portfolio.positions_open does not exist in nautilus_trader 1.227.0).

## Tasks

- T1 S1, S5 — data client exchangeInfo tolerance + credential log (writer). commit: —
- T2 S2, S3, S4 — account status, venue position read, snapshot signature (writer, same file → same writer after T1). commit: —
- T3 S6 — related suites, PR gates, full suite, independent verifier (parent). commit: —

## Log

- L1 Owner: «vamos resolvamos todo y contnuemos hasta alcanzar los planes propeustos»; testnet session authorized (one diagnostic session) and credentials provided («listo ya tienes las credenciales de testnet en .env»).
- L2 Session 02 evidence: runner exit 0, flatten confirmed (no position), no fills/ticks captured; log `.worktrees/testnet-diag/results/testnet_diag/session-02.log` (gitignored).
- L3 Independent verifier on 19550335: S1, S2, S4, S5 PASS; S3 FAIL (BUY read as SHORT, fixed in 19a14a7d); S6 post-connect check now trips on untracked positions — accepted by the parent as the intended fail-closed behaviour.
