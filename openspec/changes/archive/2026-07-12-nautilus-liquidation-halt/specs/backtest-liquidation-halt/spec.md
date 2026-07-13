# Backtest Liquidation Halt Specification

## Purpose

Define the bar-close maintenance-margin breach halt for the Nautilus **native**
backtest lane (`nautilus_trade_fill`). Today the backtester floors equity at 0
post-hoc and never stops a position that breaches Binance USDT-M maintenance
margin, letting a strategy "survive" a price excursion that real capital would
not — fabricating edge. This spec makes the halt real: detected and enforced
during `on_bar`, not relabeled after the run.

**Scope of the v1 guarantee (Owner Decision — Option B, conservative
bar-close).** This is a **5m bar-close** check that runs AFTER the bar's normal
SL/TP/condition exit processing, NOT a full intrabar `SimulatedExchange`
liquidation-order rewrite (that is a deferred fast-follow). It is a **per-position
halt, not a run halt** — the run continues with residual equity after a
liquidation. It applies to the native lane only; the compat lane
(`TradeSimulator`) mirror is out of scope here.

The halt fires when, **after the bar's exit processing, the position remains open
AND the bar's worst-case intrabar price breached the liquidation price.** The
spec does NOT claim liquidation always precedes SL/TP — the three defensible
cases are enumerated below.

## Requirements

### Requirement: Bar-Close Breach Detection After Exit Processing

The system MUST evaluate, on every 5m bar where a position remains open AFTER the
bar's normal SL/TP/condition exit loop has run, whether the bar's worst-case
intrabar price (`bar.low` for LONG, `bar.high` for SHORT) breached the position's
cross-margin liquidation price. The computed liquidation price MUST be greater
than zero for a breach to be considered, and the position MUST have been open at
the start of the bar (a position entered on this same bar MUST NOT be liquidated
on its entry bar in v1).

#### Scenario: Breach detected on a surviving position

- GIVEN an open LONG position that was open at the start of the bar and is still
  open after the bar's exit loop
- WHEN the bar's `low` reaches or crosses the computed liquidation price (which
  is greater than zero)
- THEN the system MUST flag a maintenance-margin breach for that bar

#### Scenario: No breach — bit-exact preserved

- GIVEN an open position
- WHEN a 5m bar's worst-case price does NOT reach the liquidation price
- THEN no breach is flagged, the position remains open, and the run's outputs
  MUST be bit-exact identical to the pre-change behavior

#### Scenario: Position already closed intrabar — no-op

- GIVEN a position whose SL or TP filled intrabar (native bracket order) so it is
  already flat when the bar-close check runs
- WHEN the liquidation check evaluates
- THEN it MUST no-op (no forced close, no halt) because there is no open position

### Requirement: Conservative Interaction With SL/TP (v1)

The v1 behavior with respect to the strategy's own SL/TP MUST be conservative for
the ENUMERATED caught case, and it explicitly accepts a pessimistic outcome when
a wider stop fills first. The conservative guarantee is **best-effort over the
enumerated caught case, NOT an absolute "never fabricates edge" guarantee**: the
caught case is a breach where the position survives the bar via NO exit path (see
"Forced Close at Liquidation Price"). Two intrabar-ordering cases — the TP-escape
(worst price breaches the liquidation price and then the price rallies so a TP
fills before bar-close) and the entry-bar dip-through-and-recover — are
disclosed, un-caught residuals of a bar-close model, resolvable only by the
deferred intrabar `SimulatedExchange` liquidation-order fast-follow. The system
MUST surface how often these residual cases occur via the `breach_but_escaped`
metric (see "Best-Effort Disclosure of Residual Intrabar Cases").

#### Scenario: Wider SL beyond the liquidation price fills first (accepted v1)

- GIVEN a position whose stop-loss sits BEYOND the liquidation price (a larger
  loss than liquidation) and which fills intrabar in default bracket mode
- WHEN the bar is processed
- THEN the exit is booked at the SL price (a LARGER loss than the liquidation
  price), no separate liquidation halt fires, and this pessimistic-but-safe
  outcome is ACCEPTED v1 behavior (documented, not a bug)

#### Scenario: SL closer to entry than the liquidation price

- GIVEN a position whose stop-loss sits CLOSER to entry than the liquidation
  price
- WHEN the bar is processed
- THEN the SL fires first (as it would on the real venue) and NO liquidation halt
  occurs

### Requirement: Best-Effort Disclosure of Residual Intrabar Cases

The system MUST expose a per-run `breach_but_escaped` counter equal to the number
of bars on which the bar's worst-case intrabar price breached the position's
liquidation price BUT no liquidation halt fired because the position exited or was
prevented from being liquidated via a non-liquidation path (an SL/TP/condition
exit filling that bar, an in-flight exit standing the check down, or the
entry-bar restriction declining). This counter MUST NOT affect the ledger,
equity, or trade sequence — it is a transparency signal that makes the bar-close
model's known intrabar blind spots (TP-escape, entry-bar dip-and-recover)
auditable rather than silent.

#### Scenario: Breach that escaped via a non-liquidation path is counted

- GIVEN a bar whose worst-case price breached the liquidation price but on which
  the position instead exited (TP filled) or survived without a forced close
- WHEN the liquidation check evaluates that bar
- THEN no liquidation halt MUST fire, and `breach_but_escaped` MUST be
  incremented for that bar, with no change to the ledger or equity

### Requirement: Degenerate-Position Guard — No Liquidation Profit

The system MUST NOT book a liquidation as a PROFIT. In addition to requiring the
computed liquidation price to be greater than zero, the check MUST skip (log, no
halt) when the wallet balance net of the un-booked entry fee is not positive, or
when the computed liquidation price is on the wrong side of entry (for a LONG,
liquidation price at or above entry; for a SHORT, liquidation price at or below
entry).

#### Scenario: Wrong-side liquidation price is skipped

- GIVEN a degenerate input (depleted wallet, or a tier computation) that yields a
  LONG liquidation price at or above the entry price (or a SHORT at or below
  entry)
- WHEN the liquidation check evaluates
- THEN it MUST log and skip without forcing a close, so no liquidation with a
  positive (profitable) realized PnL is ever booked

### Requirement: Forced Close at Liquidation Price

WHEN a breach is detected for a surviving position, the system MUST force-close
that position at the computed liquidation price, applying the normal taker exit
fee, using the position's REMAINING open quantity (after any partial take-profit)
for the liquidation notional and realized PnL.

#### Scenario: Realized loss and equity accounting

- GIVEN a forced liquidation close at price `P_liq` with taker fee `f` on the
  position's remaining quantity
- WHEN the close is booked
- THEN the trade's realized PnL MUST reflect `P_liq`, the remaining quantity, and
  the taker fee, and `_native_current_equity` MUST be updated to reflect the loss

#### Scenario: Entry fee not double-counted after a partial take-profit

- GIVEN a position that took a partial take-profit (already booking its full
  entry commission into equity) and is then liquidated
- WHEN the liquidation loss is booked
- THEN the entry commission MUST NOT be deducted a second time (the
  snapshot-fired discriminator gates it), and the equity snapshot MUST be driven
  by the exact cumulative realized-PnL payload so no fee is double-counted

### Requirement: Liquidation-Price Haircut Exemption (Fidelity Tradeoff)

The forced liquidation close MUST be exempt from the fill-price slippage/haircut
applied to ordinary market exits (its `exit_source` MUST be excluded from the
haircut, the same way END_OF_DATA synthetic closes are), booking the fill exactly
at the computed liquidation price. This is a documented **fidelity tradeoff**: it
models the liquidation as a reduce-only order executed at the fair liquidation
price with zero additional execution cost, rather than applying the taker haircut
a real market liquidation might incur. It is accepted for v1 to keep the
liquidation PnL bit-exact and deterministic; a more realistic execution-cost model
is deferred to the intrabar fast-follow.

#### Scenario: Liquidation fill is exempt from the market haircut

- GIVEN a forced liquidation close at the computed liquidation price
- WHEN the fill is booked
- THEN the fill price MUST equal the liquidation price exactly (no slippage
  haircut applied), consistent with the END_OF_DATA synthetic-close exemption

### Requirement: Ledger-Neutral Native Flatten

WHEN a forced liquidation close is synthesized in the shadow ledger, the system
MUST also submit a reduce-only Nautilus flatten to keep the `SimulatedExchange`
portfolio flat, and that flatten's fill MUST be ledger-neutral — it MUST NOT
fabricate a phantom entry row nor double-book any fee.

#### Scenario: Flatten fill is swallowed, not re-booked

- GIVEN a synthesized liquidation close and a reduce-only flatten whose
  client_order_id is registered in the compensating-close ledger set
- WHEN the flatten fill arrives at `on_order_filled`
- THEN only its commission is recorded (already ledger-neutral) and NO new entry
  row is fabricated from the fill

#### Scenario: Position-close echo matched by scoped guard

- GIVEN a stored liquidated position id
- WHEN Nautilus later dispatches `on_position_closed` for that same position id
  (the echo of the flatten)
- THEN the handler MUST recognize it via the position-id-scoped guard and no-op
  (no duplicate close/re-book), then clear the guard; a non-matching position id
  MUST be handled as a normal close

### Requirement: Native/Backtest-Only Gate

The liquidation check MUST fire ONLY under the native backtest lane and MUST
never fire in live, paper, or testnet execution. It MUST also stand down when a
native exit is in-flight for the position on the current tick.

#### Scenario: Live mode blocks the seam

- GIVEN a run with `live_mode` true (live/paper/testnet)
- WHEN `on_bar` reaches the liquidation check
- THEN the check MUST return without evaluating any breach (mirroring the EOD
  synthetic-close 5-condition gate: `_sim is None`, `execution_mode ==
  "nautilus_trade_fill"`, `not live_mode`, open trade present, status OPEN)

#### Scenario: In-flight native exit blocks the seam (event-ordering race)

- GIVEN the closing tick of a bar has already submitted a native SL/TP/condition
  reduce-only exit for the position (so an exit is in-flight — the venue is
  mid-close), and the position-closed/order-filled follow-up has NOT yet drained
  from the message bus when `on_bar` is dispatched synchronously within
  `on_trade_tick`
- WHEN `on_bar` reaches the liquidation check while the open-trade state still
  reads OPEN
- THEN the check MUST stand down (no forced close, no halt) because an in-flight
  exit is pending, preventing a FALSE liquidation being fired on a position the
  venue is already closing (a double-book of an in-flight exit)

### Requirement: Post-Halt Order Suppression

WHEN a position is forced-closed by a liquidation halt on a bar, the system MUST
NOT open any new position from that same bar's signal evaluation.

#### Scenario: No re-entry on the liquidation bar

- GIVEN a bar that triggers a forced liquidation close
- WHEN the strategy would otherwise emit a new entry signal on that same bar
- THEN no new order MUST be submitted for that bar

### Requirement: Trade Record Distinguishes Liquidation Exits

Each forced liquidation close MUST be recorded with `exit_reason="liquidation"`
and an `exit_source` distinct from normal SL/TP/manual/END_OF_DATA exits, so
downstream reporting can identify it.

#### Scenario: Liquidation exit reason recorded

- GIVEN a forced liquidation close
- WHEN the trade row is written
- THEN `exit_reason` MUST equal `liquidation` (not `stop_loss`, `take_profit`,
  `END_OF_DATA`, or any other existing reason)

### Requirement: Event-Based Halt Metric

The system MUST expose an event-based `liquidation_halts` metric equal to the
count of trades with `exit_reason="liquidation"`. This event count — NOT the
depletion `liquidated` flag — is the authoritative "a liquidation halt occurred"
signal, because a cross liquidation force-closes one position while leaving
residual account equity above zero.

#### Scenario: Halt count reflects forced closes

- GIVEN a run in which one position was force-closed by a liquidation halt while
  final account equity remained positive
- WHEN metrics are computed
- THEN `liquidation_halts` MUST be at least 1, and this MUST NOT require the
  depletion flag `liquidated` to be true

#### Scenario: Depletion flag keeps its meaning

- GIVEN a run with a liquidation halt but residual equity above the depletion
  epsilon
- WHEN metrics are computed
- THEN `liquidated` (realized-final ≤ epsilon depletion) MAY be false while
  `liquidation_halts` is positive; the "a halt occurred" banner MUST OR in
  `liquidation_halts > 0` rather than overwrite `liquidated`

### Requirement: Metrics Flag Reconciliation

The `liquidation_modeled` flag MUST be true when the halt path is enabled (it was
previously hardcoded false), and the existing `liquidated`,
`equity_floor_masked`, and `mtm_liquidation_breach` disclosures MUST reconcile
with (confirm) real halt events via `liquidation_halts` rather than being derived
purely from a floored-equity or MTM heuristic.

#### Scenario: liquidation_modeled reflects the enabled path

- GIVEN a native run with the liquidation halt enabled
- WHEN metrics are computed
- THEN `liquidation_modeled` MUST be true

#### Scenario: Banners confirm a real halt

- GIVEN a run in which a liquidation halt fired on at least one bar
- WHEN the halt banner/reporting is produced
- THEN it MUST reflect the real forced-close event via `liquidation_halts`, not
  merely a floored-equity value with no matching halt

### Requirement: Fee and Equity Reconciliation

The forced liquidation close MUST reconcile 3-way with the run's trade ledger,
equity curve, and `total_fees` accounting (per existing fidelity gate F9) — the
liquidation exit is an ordinary fee-bearing trade for reconciliation purposes,
not an out-of-band adjustment. The liquidation row's net PnL MUST be the
cumulative snapshot delta (identical in shape to a normal close: the position's
cumulative realized PnL minus the last-recorded cumulative), so the entry fee is
contained in the cumulative exactly once and the F9 reconciliation
(`final == initial + Σscored`) closes with NO per-liquidation warning. The
fee-booked stamp recording which path booked the entry fee MUST be AUDIT-ONLY —
it is for forensic tracing and MUST NOT be consumed by the reconciliation to add
or subtract any amount (the cumulative delta already reconciles).

#### Scenario: Liquidation trade reconciles like any other trade

- GIVEN a run containing one forced liquidation close among other normal exits
- WHEN the F9 3-way reconciliation check runs (trades vs equity vs total_fees)
- THEN the liquidation trade's fee and PnL MUST reconcile exactly, with no
  discrepancy attributable to the liquidation path, and no per-liquidation
  entry-fee warning MUST be raised

#### Scenario: Fee-booked stamp is audit-only

- GIVEN a liquidation close whose entry fee was already booked by a prior partial
  take-profit snapshot
- WHEN reconciliation runs
- THEN the fee-booked stamp MUST NOT cause the entry fee to be added or subtracted
  a second time; reconciliation relies solely on the cumulative snapshot delta

### Requirement: Per-Position Halt, Not Run Halt

A liquidation halt MUST close only the breaching position and MUST NOT terminate
the backtest run. The run continues with the residual equity remaining after the
liquidation.

#### Scenario: Run continues after a liquidation

- GIVEN a liquidation halt that force-closes one position leaving small residual
  equity
- WHEN subsequent bars are processed
- THEN the run continues; new entries are still sized from residual equity and
  are skipped only when they fall below the venue minimum notional (existing
  behavior), and additional per-position liquidations MAY occur and each
  increments `liquidation_halts`

### Requirement: Native-Lane Scope Only

This liquidation halt MUST apply only to the native execution lane
(`nautilus_trade_fill`). The compat lane (`TradeSimulator`,
`compat_fixed_slippage`) MUST NOT be affected by this change and remains without
a halt until a separate fast-follow change.

#### Scenario: Compat lane unaffected

- GIVEN a backtest run using `--execution-mode compat_fixed_slippage`
- WHEN a bar would have breached maintenance margin under the native formula
- THEN no liquidation halt occurs in the compat lane (unchanged behavior)

#### Scenario: Wide-excursion parity fixtures excluded pending fast-follow

- GIVEN a wide-excursion / liquidating parity fixture where the native lane now
  halts but the compat lane does not
- WHEN the native↔compat parity gate runs
- THEN the fixture MUST be skipped/excluded with a documented note (expected
  divergence) so the gate does not flag it as a regression until the compat
  mirror lands

### Requirement: Determinism

Given identical code, data, and config, a run that includes a liquidation halt
MUST produce bit-exact identical results across repeated executions. The
iterative tier search MUST be bounded and deterministic, and the flatten
client_order_id MUST come from the existing deterministic order-factory path.

#### Scenario: Repeated liquidating run is bit-exact

- GIVEN a scenario that triggers a liquidation halt
- WHEN the same backtest is run twice with identical inputs
- THEN both runs MUST produce identical trade sequences, exit prices, and metrics
