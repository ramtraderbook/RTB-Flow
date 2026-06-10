# Proposal: Paper Trading Native Fills (PaperExecutionClient) — PR1 / WU 4.4

## Intent

Paper trading still fills orders via `TradeSimulator` (`execution_mode="compat_fixed_slippage"`) inside `YAMLSignalStrategy`, while backtest already uses the native Nautilus event chain (`submit_order` → `OrderFilled` → `PositionOpened`/`PositionClosed`). This breaks the project's INVIOLABLE fidelity rule: paper is not the same execution path as backtest, so a paper "validation" before risking capital proves nothing. The native wiring in `YAMLSignalStrategy` is ~90% done but has never run live because the live `TradingNode` registers no exec client to route `submit_order` to. This change closes that seam.

## Scope

### In Scope
- New `backend_nautilus/live/paper_exec_client.py`: `PaperExecutionClient(LiveExecutionClient)` — on `submit_order()` self-generates `OrderFilled` from last-trade price + configured slippage; registers initial account state (balance = initial_capital USDT) on connect; produces the SAME event chain as backtest's `SimulatedExchange`.
- Wire into `scripts/run_live_nautilus.py`: register exec client in `TradingNodeConfig.exec_clients`; swap `execution_mode` to `nautilus_trade_fill`; read shutdown/state from `strategy._native_ledger` / `native_trade_history`.
- Migrate `_PublisherThread._build_snapshot()` (~10 `_sim` read sites: capital, trade_history, position) to the native ledger so the live monitoring UI keeps working.
- Add slippage/fees params to `backend_nautilus/live/config.py`.
- Unit tests (nautilus venv) for the exec client lifecycle.

### Out of Scope
- WU 4.1/4.2/4.3 record → replay → parity gate (PR2, follows PR1).
- WU 4.5 `nautilus_exec_client` (testnet/real orders); WU 4.6 promotion doc.
- Real capital (stays blocked by safety/config).
- Signal/indicator logic changes; no `if backtest_mode` branches.
- Removing `TradeSimulator` (stays available; paper just stops using it).

## Capabilities

### New Capabilities
- `paper-execution`: PaperExecutionClient + live wiring producing native Nautilus fills/PnL for paper trading, same event chain as backtest.

### Modified Capabilities
- None (PR1). The `fidelity` paper↔replay parity gate is PR2.

## Approach

Option A (user-confirmed): the installed Nautilus has NO Python-accessible sandbox/paper exec client (`SimulatedExchange` is Rust-core, `BacktestEngine`-only). So extend `LiveExecutionClient`: implement the async lifecycle (`connect`/`disconnect`/`generate_account_state`), and on each `submit_order()` emit an immediate `OrderFilled` at last-trade price ± slippage. Because the strategy already routes `nautilus_trade_fill` through `_submit_native_entry/exit` → `NativeEventLedger`, the same OrderFilled → PositionOpened/Closed chain fires as in backtest. Account state registered on connect gives `_native_entry_quantity` a correct capital basis; equity rolls forward from fill events. The publisher mirrors native ledger fields one-for-one so the live UI is unchanged.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/live/paper_exec_client.py` | New | PaperExecutionClient (~120 lines) |
| `scripts/run_live_nautilus.py` | Modified | exec_clients reg, execution_mode swap, shutdown/state reads (~60) |
| `scripts/run_live_nautilus.py` (`_PublisherThread`) | Modified | `_sim` → native ledger snapshot (~30) |
| `backend_nautilus/live/config.py` | Modified | slippage/fees params (~15) |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modified (light) | `on_start` execution-mode routing only |
| `backend_nautilus/tests/test_paper_exec_client.py` | New | lifecycle unit tests (~80) |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| LiveExecutionClient async lifecycle wrong → silent order drops / phantom fills | High | Design phase must nail Nautilus live exec-client protocol; unit tests assert submit→fill + account state |
| `_PublisherThread` `_sim` coupling → live-UI regression | Med | Field-by-field mirroring of native ledger; smoke run validates UI snapshot |
| Initial capital account registration wrong → bad sizing basis | Med | Assert balance=initial_capital on connect; test entry-quantity basis |
| FreshnessTracker + open position while stale → undefined exit state | Med | Decision gap (see below): default to "degrade to HOLD while position open, do not auto-close" — confirm or defer |

## Rollback Plan

Revert the PR. `execution_mode` returns to `compat_fixed_slippage` and `TradeSimulator` resumes paper fills (kept in tree). No data migration; the exec client is additive plumbing only.

## Dependencies

- `.venv-nautilus` (nautilus_trader installed) for tests/run.
- SDD-1 native fill path (`nautilus_trade_fill`) already landed.

## Proposal question round (decision gap needing user review)

1. FreshnessTracker + open position while stale: PR1 default proposed = degrade to HOLD while a position is open (no new entries, no auto-flatten on stale). Confirm, or require explicit stale-exit handling in PR1?
2. Paper smoke run acceptance: brief mocked TradeTick feed enough, or require short live-data run?

## Success Criteria

- [ ] Paper run via `run_live_nautilus.py` routes orders to `PaperExecutionClient`; fills/PnL come from Nautilus events, NOT TradeSimulator.
- [ ] Exec client registers account balance = initial_capital on connect; sizing uses correct basis + rolling equity.
- [ ] `_PublisherThread` snapshot reads native ledger; no `_sim` reads remain in the paper path; UI shows fills/position/equity.
- [ ] Entry AND exit orders fill via the exec client (same chain as backtest native).
- [ ] Unit tests pass (nautilus venv): submit→OrderFilled, account state on connect, slippage application, entry+exit lifecycle.
- [ ] No change to signal/indicator outputs; no wall-clock leak in the decision path.
- [ ] Short paper smoke run completes the end-to-end native fill path without crashing.
</content>
</invoke>
