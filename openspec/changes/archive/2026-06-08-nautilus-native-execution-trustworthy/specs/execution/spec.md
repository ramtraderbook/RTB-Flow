# Delta for Execution

## MODIFIED Requirements

### Requirement: Native Entry Sizing Uses Rolling Equity

`_native_entry_quantity()` in `YAMLSignalStrategy` MUST compute position size from `self._native_current_equity` (rolling equity, updated on every `on_position_closed` event) instead of `cfg.initial_capital` (frozen at run start). This is required for compat↔native fidelity: compat sizing through `TradeSimulator` also uses rolling account balance, so freezing capital at `initial_capital` breaks parity after trade 1.

`_native_current_equity` MUST be initialized to `cfg.initial_capital` before the first trade and MUST be updated to `initial_capital + cumulative_realized_pnl` on each `on_position_closed` event.

(Previously: `_native_entry_quantity()` used `cfg.initial_capital` throughout the backtest run, producing identical sizing for every trade regardless of prior PnL — breaking fidelity after the first fill.)

#### Scenario: First trade uses initial capital

- GIVEN a `nautilus_trade_fill` backtest starting with `initial_capital = 10000 USDT` and no prior trades
- WHEN the first entry signal fires and `_native_entry_quantity()` is called
- THEN the computed quantity equals `(initial_capital * position_pct * leverage) / entry_price`; `_native_current_equity` equals `initial_capital` at this point

#### Scenario: Sizing grows after a winning trade

- GIVEN a `nautilus_trade_fill` backtest where trade 1 closes with `realized_pnl = +200 USDT`
- WHEN `on_position_closed` is processed and trade 2's entry signal fires
- THEN `_native_current_equity` equals `initial_capital + 200`; the computed quantity for trade 2 is strictly greater than the quantity computed for trade 1 at the same `position_pct` and `entry_price`

#### Scenario: Sizing shrinks after a losing trade

- GIVEN a `nautilus_trade_fill` backtest where trade 1 closes with `realized_pnl = -150 USDT`
- WHEN `on_position_closed` is processed and trade 2's entry signal fires
- THEN `_native_current_equity` equals `initial_capital - 150`; the computed quantity for trade 2 is strictly less than the quantity computed for trade 1 at the same `position_pct` and `entry_price`

#### Scenario: Rolling equity survives multiple trades

- GIVEN a `nautilus_trade_fill` backtest with three sequential trades with PnL of +100, -80, +60 USDT
- WHEN all three `on_position_closed` events are processed
- THEN `_native_current_equity` after trade 3 equals `initial_capital + 80`; trade 4 sizing (if any) uses that accumulated equity

#### Scenario: Frozen-capital path is removed

- GIVEN any active code path in `_native_entry_quantity()`
- WHEN the method computes position size
- THEN `cfg.initial_capital` MUST NOT be the sole sizing input; only `_native_current_equity` is used after initialization
