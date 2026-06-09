# Nautilus Native Metrics Specification

## Purpose

Metrics and trade history derived exclusively from Nautilus event ledger (fills, positions, commission events) in `nautilus_trade_fill` mode. NOT from `TradeSimulator`. Once this spec is implemented, native mode metrics are the authoritative output for backtest results.

## Requirements

### Requirement: Event-Ledger-Derived Trade History

The system MUST construct trade history from Nautilus `on_position_opened` and `on_position_closed` events. Each trade entry SHALL include entry price, exit price, quantity, side, entry timestamp, exit timestamp, fees, and PnL — all sourced from Nautilus event data, not from `TradeSimulator`.

#### Scenario: Single trade from position events

- GIVEN a backtest where `YAMLSignalStrategy` opens and closes one position in `nautilus_trade_fill` mode
- WHEN the backtest completes and metrics are collected
- THEN `native_trade_history` contains exactly one entry with entry/exit prices, timestamps, fees, and PnL from `on_position_opened`/`on_position_closed` events

#### Scenario: Multiple trades produce ordered history

- GIVEN a backtest with 5 sequential trades in `nautilus_trade_fill` mode
- WHEN trade history is built from position close events
- THEN entries are ordered by exit timestamp; each entry's PnL matches `(exit_price - entry_price) * quantity * side_multiplier - fees`

### Requirement: Equity Curve from Cumulative Fill Events

The system MUST produce an equity curve where each point corresponds to a fill event timestamp. Equity at each point equals initial capital plus cumulative realized PnL from all closed positions up to that timestamp. Single-endpoint approximations (e.g., `[{timestamp: end, equity: final_capital}]`) are prohibited in `nautilus_trade_fill` mode.

#### Scenario: Equity curve has per-fill timestamps

- GIVEN a `nautilus_trade_fill` backtest producing 3 closed positions at timestamps T1, T2, T3
- WHEN the equity curve is extracted from metrics
- THEN `all_equity` has at least 3 entries at T1, T2, T3 with monotonically changing equity values reflecting cumulative realized PnL

#### Scenario: Equity curve starts at initial capital

- GIVEN a `nautilus_trade_fill` backtest with initial capital of 10000 USDT
- WHEN the equity curve is produced
- THEN the first entry has equity equal to 10000 USDT (before any fills)

### Requirement: Fee Breakdown from Commission Events

The system MUST compute fee totals from Nautilus commission events (not from position PnL fields alone). The metrics output SHALL include `total_fees`, `fees_per_side` (buy/sell), and per-trade fee attribution.

#### Scenario: Fee breakdown matches commission events

- GIVEN a `nautilus_trade_fill` backtest completing with 4 trades (2 long, 2 short)
- WHEN fee totals are computed from Nautilus commission events
- THEN `total_fees` equals the sum of all commission event amounts; `fees_per_side.buy` covers entry+exit fees for long trades; `fees_per_side.sell` covers entry+exit fees for short trades

#### Scenario: Fee rounding does not cause PnL mismatch

- GIVEN commission events with fractional values
- WHEN fees are summed per trade and globally
- THEN `total_fees` and per-trade fees match within $0.01 (0.01 USDT rounding tolerance); `pnl = gross_pnl - total_fees` holds within same tolerance

### Requirement: Metrics Output Consistency

`nautilus_trade_fill` and `compat_fixed_slippage` metrics output MUST share the same top-level structure and field names. Any field present only in native mode MUST be documented with its source (event ledger vs simulator).

#### Scenario: Shared metric fields are identical in structure

- GIVEN a metrics report from each execution mode
- WHEN the top-level keys are compared
- THEN both contain `total_trades`, `win_rate`, `pnl`, `max_drawdown`, `sharpe_ratio`, `all_equity`, `trade_history` with identical types and nesting

#### Scenario: Native-only fields are labeled

- GIVEN a `nautilus_trade_fill` metrics report
- WHEN fields unique to native mode are present
- THEN each native-only field (e.g., `native_fills_count`, `commission_events_total`) includes a `_source: event_ledger` annotation in the output metadata

### Requirement: pnl_gross Reflects Pre-Fee PnL; pnl_net Stays Realized Net

`native_trades_for_metrics()` in `YAMLSignalStrategy` MUST set `pnl_gross` to the pre-fee gross PnL: `pnl_gross = realized_pnl + entry_fee + exit_fee`. `pnl_net` MUST remain `realized_pnl` (the net PnL after Nautilus has already deducted fees from the position close event). Both fields MUST be present in every native trade record.

These semantics MUST hold regardless of fee sign (fees are always non-negative amounts; adding them back to realized_pnl always produces a number >= pnl_net for a completed trade).

(Previously: the code set `pnl_gross = realized_pnl` — equal to `pnl_net` — making gross and net indistinguishable and rendering fee-impact analysis impossible. The bug was not caught because both fields carried the same value.)

#### Scenario: Long trade with non-zero fees — pnl_gross and pnl_net differ

- GIVEN a `nautilus_trade_fill` backtest where a long position closes with:
  - `realized_pnl = +85.00 USDT` (net, after Nautilus deducts fees)
  - `entry_fee = 5.00 USDT`
  - `exit_fee = 5.10 USDT`
- WHEN `native_trades_for_metrics()` builds the trade record
- THEN `pnl_gross = 85.00 + 5.00 + 5.10 = 95.10 USDT`; `pnl_net = 85.00 USDT`; `pnl_gross != pnl_net`

#### Scenario: Short trade with non-zero fees — same formula applies

- GIVEN a `nautilus_trade_fill` backtest where a short position closes with:
  - `realized_pnl = -30.00 USDT`
  - `entry_fee = 4.80 USDT`
  - `exit_fee = 4.75 USDT`
- WHEN `native_trades_for_metrics()` builds the trade record
- THEN `pnl_gross = -30.00 + 4.80 + 4.75 = -20.45 USDT`; `pnl_net = -30.00 USDT`

#### Scenario: Zero fees — pnl_gross equals pnl_net

- GIVEN a `nautilus_trade_fill` backtest with fee_rate = 0.0 (hypothetical zero-fee scenario)
- WHEN a position closes with `entry_fee = 0.0` and `exit_fee = 0.0`
- THEN `pnl_gross = realized_pnl + 0.0 + 0.0 = pnl_net`; both fields are equal; no assertion error

#### Scenario: Aggregate fee total reconciles with per-trade fee fields

- GIVEN a `nautilus_trade_fill` backtest completing with N trades, each having `entry_fee` and `exit_fee`
- WHEN metrics are aggregated
- THEN `sum(entry_fee + exit_fee for all trades)` MUST equal `total_fees` within 0.01 USDT rounding tolerance; and `sum(pnl_gross) - sum(pnl_net) == total_fees` within the same tolerance

#### Scenario: Old pnl_gross = realized_pnl path is removed

- GIVEN any active code path in `native_trades_for_metrics()`
- WHEN a trade record is constructed
- THEN `pnl_gross` is NEVER assigned the bare value of `realized_pnl` without adding fees; the assignment `pnl_gross = realized_pnl` (without fee addition) MUST NOT exist

### Requirement: Compat Bridge Metrics Remain Unchanged

`compat_fixed_slippage` metrics computation and output format MUST NOT change as a result of adding native metrics. The compat path continues to derive all values from `TradeSimulator`.

#### Scenario: Compat metrics output unchanged after native metrics added

- GIVEN a `compat_fixed_slippage` backtest run before and after native metrics implementation
- WHEN the two outputs are compared
- THEN all metric values are identical; no new fields appear in compat output; no fields are removed
