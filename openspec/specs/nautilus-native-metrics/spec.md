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

### Requirement: Native Result Classification No Longer Uses Experimental Metadata

When `nautilus_trade_fill` is the default execution mode and all fidelity gates pass, the metrics output MUST NOT include `native_experimental: true`, `native_warning`, `native_parity_status` with value `"experimental_not_parity_approved"`, or any other field that marks the result as experimental. Instead, the metrics MUST include `execution_mode`, `gate_status`, and `result_class` as the authoritative classification fields. When gates fail or are untested, `result_class` MUST be `"EXPERIMENTAL"` or `"BLOCKED"` per the fidelity spec — the `native_experimental` boolean MUST NOT be used as a classification mechanism.

#### Scenario: Native mode with passed gates — no experimental metadata

- GIVEN a `nautilus_trade_fill` run where all four fidelity gates pass
- WHEN metrics are written
- THEN `metrics` does NOT contain `native_experimental`; `metrics` does NOT contain `native_warning`; `metrics` contains `execution_mode: "nautilus_trade_fill"`, `gate_status: "passed"`, `result_class: "VALIDATED"`

#### Scenario: Native mode with untested gates — EXPERIMENTAL classification via result_class only

- GIVEN a `nautilus_trade_fill` run where `fidelity_gates_summary.json` does not exist
- WHEN metrics are written
- THEN `result_class` is `"EXPERIMENTAL"`; `native_experimental` field is absent; `native_warning` field is absent; classification is conveyed via `result_class` alone

#### Scenario: Native mode with failed gates — BLOCKED classification via result_class only

- GIVEN a `nautilus_trade_fill` run where at least one gate has `gate_status: "failed"`
- WHEN metrics are written (if produced at all)
- THEN `result_class` is `"BLOCKED"`; `native_experimental` field is absent; `native_warning` field is absent

#### Scenario: Compat mode — no native-specific experimental fields

- GIVEN a `compat_fixed_slippage` run
- WHEN metrics are written
- THEN `native_experimental`, `native_warning`, `native_parity_status` are absent; only `execution_mode: "compat_fixed_slippage"`, `result_class: "VALIDATED"`, and existing compat metrics fields are present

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

### Requirement: Native Ledger Metrics Expose Execution Mode, Gate Status, and Cache Source Consistently

The native metrics output MUST include `execution_mode`, `gate_status`, `result_class`, and `cache_source` consistently for both execution modes. These fields are the authoritative classification for how a result may be used. The native-specific diagnostic fields (`native_fill_model`, `native_fee_model`, `native_avg_entry_fill_delta`, `native_avg_exit_fill_delta`, `native_total_trades_exported`) MUST be retained as diagnostics but MUST NOT carry classification semantics.

#### Scenario: Native diagnostics present but not classification-bearing

- GIVEN a `nautilus_trade_fill` run that completes
- WHEN metrics are written
- THEN `native_fill_model`, `native_fee_model`, `native_avg_entry_fill_delta`, `native_avg_exit_fill_delta`, `native_total_trades_exported` are present as diagnostic fields; `result_class` is determined by gate status and cache mode, NOT by the presence or absence of these diagnostic fields

#### Scenario: Execution mode present in all results

- GIVEN any backtest run (compat or native)
- WHEN metrics are written
- THEN `execution_mode` is present with value `"nautilus_trade_fill"` or `"compat_fixed_slippage"`

#### Scenario: Cache source present when cache is used

- GIVEN a `nautilus_trade_fill` run with `cache_mode = "nautilus_native"`
- WHEN metrics are written
- THEN `cache_source` is `"nautilus_native"`; `result_class` is `"SCREENING"`

#### Scenario: Cache source null when no cache is used

- GIVEN a `nautilus_trade_fill` run with `cache_mode = "none"`
- WHEN metrics are written
- THEN `cache_source` is `null`; `result_class` is determined by gate status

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
