# Exploration: nautilus-testnet-execution-readiness (SDD-4 / WU 4.5)

> Phase: explore · Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-testnet-execution-readiness/explore`
> Date: 2026-06-10 · Builds on: SDD-3 (paper/live same-path)

## Executive Summary

`BinanceLiveExecClientFactory` + `BinanceFuturesExecutionClient` SHIP in the installed nautilus_trader.
Swapping paper (Sandbox) → Binance TESTNET is a **config change** in `TradingNodeConfig.exec_clients`;
the strategy's native order path is unchanged. Recommended safety = **Option D**: Nautilus `RiskEngine`
backstop (rate/notional, can't be bypassed from Python) + a custom `ExecutionGate` (enabled/dry-run/
position/daily-loss/whitelist business logic). REAL CAPITAL STAYS BLOCKED (enabled=False + dry_run=True
defaults + a TESTNET-environment assertion). First slice ~340 lines.

## Problem A — Binance Futures live exec client (CONFIRMED available)

- `nautilus_trader/adapters/binance/factories.py::BinanceLiveExecClientFactory.create()` builds `BinanceFuturesExecutionClient` for non-spot account types.
- `BinanceExecClientConfig.environment = BinanceEnvironment.TESTNET` routes HTTP+WS to testnet.
- Swap: replace `SandboxExecutionClientConfig` + `SandboxLiveExecClientFactory` with `BinanceExecClientConfig(account_type=USDT_FUTURES, environment=TESTNET, futures_leverages={"BTCUSDT": leverage})` + `BinanceLiveExecClientFactory`. Strategy `_submit_native_entry/exit` unchanged.
- Testnet URLs (Nautilus, USDT_FUTURES+TESTNET): HTTP `https://demo-fapi.binance.com`; WS `wss://stream.binancefuture.com`; user-data `wss://testnet.binancefuture.com/ws-fapi/v1`.
- Credentials: Futures testnet uses `BINANCE_FUTURES_TESTNET_API_KEY`/`_SECRET` (DIFFERENT from Spot `BINANCE_TESTNET_API_KEY`). Current `.env` only has Spot. Pass keys explicitly in config from os.getenv to avoid the soft-lookup ValueError.
- Instrument pre-seed conflict: the paper pre-seed of `make_instrument(taker_fee)` would be overwritten by the live instrument provider on connect — remove/condition it for the live path.

## Problem B — Safety layer (core of 4.5)

- Nautilus `RiskEngineConfig` provides `max_order_submit_rate`, `max_notional_per_order`, `bypass` (never True) — framework-enforced backstop, zero code.
- Nautilus does NOT provide: daily-loss kill switch, global enable flag, dry-run, symbol whitelist, drawdown kill, leverage guard.
- **Option D (recommended)**: Nautilus RiskEngine backstop + custom `backend_nautilus/live/execution_gate.py::ExecutionGate`:
  - `enabled: bool = False` (real orders only if `TESTNET_EXEC_ENABLED=true`)
  - `dry_run: bool = True` (even if enabled, must set `TESTNET_EXEC_DRY_RUN=false` to actually submit)
  - `max_position_usdt`, `max_daily_loss_usdt` (kill switch → flips enabled=False for session), `allowed_symbols` whitelist, leverage guard.
- Seam: the gate check sits at the 2 `self.submit_order()` call sites in `yaml_signal_strategy.py` (`_submit_native_entry` ~561, `_submit_native_exit` ~616): `if not self._execution_gate.allow_entry(sig): return False`. Signal/indicator logic stays agnostic.

## Problem C — Testnet smoke / reconciliation

- Smoke: connect (validates creds, fetches balance/positions) → real signal → MarketOrder → on_order_filled → on_position_opened → exit → close_all_positions → on_position_closed → assert native_trade_history has realized_pnl, no orphan fills. Test `test_testnet_smoke.py` skipif no `BINANCE_FUTURES_TESTNET_API_KEY` (not in CI).
- Reconcile on reconnect: Binance exec client connect() emits Position/OrderStatusReport; Nautilus ExecEngine syncs. BUT `_current_position`/`_native_open_trade` are in-memory only → stale after restart. Mid-trade-restart reconciliation = documented non-goal for this slice.

## Problem D — Boundaries / non-goals

- Mainnet/real capital OUT — blocked by enabled=False default + a hard assertion that environment==TESTNET before node build (mainnet keys must not reach the testnet exec path).
- Phase 5 (L2/depth) = TECH DEBT (deferred, engram #1469).
- WU 4.6 (paper→live promotion doc) = small separate slice, after this.
- No signal/indicator logic change. `compat_fixed_slippage` untouched.

## Affected areas (~340 lines, single PR)

| File | Change |
|---|---|
| `backend_nautilus/live/execution_gate.py` | NEW — ExecutionGate |
| `backend_nautilus/signals/yaml_signal_strategy.py` | gate checks at the 2 submit sites + config field |
| `backend_nautilus/live/config.py` | testnet exec + gate fields |
| `scripts/run_live_nautilus.py` | `--testnet-exec` flag, swap exec client, LiveRiskEngineConfig, remove/condition pre-seed |
| `backend_nautilus/tests/test_execution_gate.py` | NEW unit tests |
| `.env` guide / docs | add Futures testnet keys + TESTNET_EXEC_ENABLED/DRY_RUN |

## Risks

1. **Real-capital leak vector (CRITICAL)**: `--testnet-exec` MUST assert environment==TESTNET before build; mainnet keys reaching the testnet path → hard exit at startup. Never log keys.
2. **Testnet endpoint/keys ambiguity (HIGH)**: USDT-futures testnet → `demo-fapi.binance.com`; legacy `testnet.binancefuture.com` differs. Keys for each differ. Must confirm which the operator's futures testnet keys authenticate to.
3. **Missing `BINANCE_FUTURES_TESTNET_API_KEY` (HIGH)**: absent + api_key=None → ValueError at build. Pass keys explicitly from os.getenv.
4. **Instrument pre-seed conflict (MED)**: remove/condition the paper pre-seed for the live path.
5. **`reduce_only` rejection on demo-fapi (MED)**: may need `use_reduce_only=False` for demo.
6. **Leverage default (MED)**: set `futures_leverages={"BTCUSDT": leverage}` explicitly.
7. **Mid-trade restart gap (LOW)**: in-memory position model stale after restart; documented non-goal.

## Open question (pre-proposal)
Which Binance testnet endpoint do the operator's USD-M futures testnet keys authenticate to — `demo-fapi.binance.com` (Nautilus default for USDT_FUTURES+TESTNET) or legacy `testnet.binancefuture.com`? And are Futures testnet keys provisioned (current .env has only Spot testnet)? This sets the credential env-var names + URL to document.

## Next
`sdd-propose`.
