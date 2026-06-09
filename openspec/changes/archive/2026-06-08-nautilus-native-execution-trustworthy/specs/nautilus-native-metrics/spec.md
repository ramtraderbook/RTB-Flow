# Delta for Nautilus Native Metrics

## MODIFIED Requirements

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
