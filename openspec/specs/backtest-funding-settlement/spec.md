# Backtest Funding Settlement Specification

## Purpose

Define real funding-settlement modeling for the Nautilus **native** backtest
lane (`nautilus_trade_fill`). Today the `SimulatedExchange` never charges
funding (`funding_modeled=False` hardcoded), leaving PnL optimistic for any
hold crossing an 8h settlement (00:00/08:00/16:00 UTC). Because the 8h grid
is an exact subset of the 5m bar grid, the settlement instant IS a 5m
bar-close instant: this spec models settlement TIMING exactly and settlement
NOTIONAL via the documented bar-close last-price proxy (same proxy posture
as the liquidation trigger price).

**Out of scope (explicit):** intrabar/mark-price-exact notional; live/paper/
testnet (the real venue charges funding); the compat lane (`TradeSimulator`);
the legacy engine; multi-symbol; and the PRE-EXISTING `_compute_liq_snapshot`
full-qty-during-deferral flaw (separate follow-up — its helper MUST NOT be
imported into this feature).

## Requirements

### Requirement: Native/Backtest-Only Gate, Lane Conditions Only

Funding accrual MUST run only when `funding_settlement_enabled` is on
(checked BEFORE any loader touch — flag off implies zero loader calls, so a
corrupt table cannot crash a disabled run), the lane is native backtest
(`_sim is None`, `execution_mode == "nautilus_trade_fill"`, `not live_mode`),
and the table loaded ok. The gate MUST be LANE conditions ONLY — it MUST NOT
reuse the 5-condition liquidation-snapshot gate, whose open-trade/status
conditions would make the stash-charge and skipped-inflight cases unreachable
(the open/stash/flat split belongs to holder resolution, never the gate).

#### Scenario: Live mode never accrues funding

- GIVEN a run with `live_mode` true (live/paper/testnet)
- WHEN a bar crosses an 8h boundary
- THEN no funding accrual MUST occur (the venue charges real funding)

#### Scenario: Disabled flag performs zero loader calls

- GIVEN `--no-funding-settlement` and a corrupt table on disk
- WHEN the run executes
- THEN the loader MUST never be invoked and the run MUST complete unchanged

#### Scenario: Condition-exit settlement bar is not gated out

- GIVEN a settlement bar on which a full condition exit already nulled the
  open-trade slot (only the OPEN pending-close stash remains)
- WHEN the accrual seam evaluates
- THEN the lane gate MUST pass and holder resolution MUST still reach the
  stash (the gate MUST NOT require an open trade)

### Requirement: Accrual Seam Ordering and Boundary Cursor

The accrual seam MUST run inside `on_bar` AFTER the bar's SL/TP/condition
exit loop and BEFORE the liquidation check, so the liquidation check sees a
post-funding wallet as the venue would. Boundaries MUST be the integer
28 800 000-ms multiples in `(prev_cursor, bar_close]`, tracked by a dedicated
int-ms cursor advanced EVERY 5m bar (even flat); on the first bar the cursor
is seeded and nothing is charged. All cursor/boundary arithmetic MUST be
integer milliseconds (sim-time only, no float modulo, no wall-clock).

#### Scenario: Funding accrues before the liquidation check on the same bar

- GIVEN a settlement bar whose funding debit pushes the wallet below the
  maintenance-margin breach threshold
- WHEN the bar is processed
- THEN funding MUST accrue first and the liquidation check MUST evaluate a
  wallet that includes that bar's funding

#### Scenario: Boundary crossed while flat is consumed, never retro-charged

- GIVEN an 8h boundary crossed while no position is held, followed by an
  entry on a later bar
- WHEN subsequent bars are processed
- THEN that boundary MUST NOT be charged (the cursor advanced past it while
  flat)

### Requirement: Signed Accrual Formula and Quantity Source

Each charged boundary MUST accrue the signed cash flow
`cf = − side_sign × funding_qty × bar.close × rate` (positive = credit; a
LONG pays when the rate is positive, receives when negative; SHORT mirrors)
onto the holder dict's `accrued_funding` — never mutating equity or the NT
cumulative mid-hold. `funding_qty` MUST be the LIVE `remaining_quantity`
field when present and > 0, else `entry_quantity`; the full-qty
`_native_open_trade_quantity()` helper MUST NOT be used (during a deferred
partial it returns the original quantity — a systematic overcharge). When
BOTH quantity fields are absent/None/non-positive, the window MUST be
skipped with `funding_windows_skipped_no_qty` incremented and a rate-limited
WARNING — never None arithmetic, never a fabricated quantity.

#### Scenario: Long with positive rate is debited

- GIVEN an open LONG held across a boundary with rate > 0
- WHEN the boundary is charged
- THEN `accrued_funding` MUST decrease by `qty × bar.close × rate` (and a
  negative rate MUST credit; SHORT MUST mirror both)

#### Scenario: Deferred partial charges the remainder quantity

- GIVEN a TP1 partial whose deferred finalize has not yet run, spanning a
  settlement boundary
- WHEN the boundary is charged
- THEN the notional MUST use the live `remaining_quantity`, not
  `entry_quantity`

#### Scenario: No usable quantity skips the window

- GIVEN a holder dict with both quantity fields absent or non-positive
- WHEN a boundary is evaluated
- THEN the window MUST be skipped, `funding_windows_skipped_no_qty`
  incremented, and no exception raised

### Requirement: Charge Whoever Holds at the Bar-Close Instant

The holder for each in-scope boundary MUST be resolved STRUCTURALLY (never
by exit-reason strings, which bracket fills and legacy bar-exit polls share):
(a) open trade → CHARGE the open-trade dict; (a′) open trade with
`_pending_native_exit["source"] == "bracket_fill"` → CHARGE and increment
the `funding_ambiguous_charged` annotation (ADR-0008 conservative
tie-breaker — disclosed as sign-caveated: pessimistic when the charge is a
debit, a bounded counted optimistic credit when the rate is negative);
(b) open-trade slot None with an OPEN pending-close stash → CHARGE the stash
(the funding snapshot precedes the exit fill on the real venue);
(c) both None with the per-bar intrabar-fill stamp showing a bracket exit
for a position held before `b` → SKIP and increment
`funding_windows_skipped_inflight`; genuinely flat or `entry_time_ms > b` →
out of scope, no bucket. Entry-time comparisons MUST be in MILLISECONDS via
one integer floor division (`trade["entry_time"] // 1_000_000 <= b_ms`) —
native `entry_time` is nanoseconds, boundaries are int-ms.

#### Scenario: Condition exit decided at the settlement instant is charged

- GIVEN a full condition/seg_close exit (e.g. max_hold) decided at a
  settlement bar's close, so the open-trade slot is already None and the
  stash is OPEN
- WHEN the accrual seam runs
- THEN the boundary MUST be charged onto the stash's `accrued_funding` and
  later booked by the close path

#### Scenario: Drained intrabar bracket fill is skipped and counted

- GIVEN a native bracket SL/TP that filled intrabar and fully drained before
  `on_bar`, leaving both slots None with the intrabar-fill stamp set
- WHEN the boundary is evaluated
- THEN it MUST NOT be charged and `funding_windows_skipped_inflight` MUST be
  incremented

#### Scenario: Ambiguous undrained bracket fill is charged and annotated

- GIVEN an open-trade slot still bound with
  `_pending_native_exit["source"] == "bracket_fill"` (undrained full close or
  partial slice — indistinguishable at accrual time)
- WHEN the boundary is evaluated
- THEN it MUST be charged and `funding_ambiguous_charged` MUST be
  incremented (annotation on the charged bucket, not a separate bucket)

#### Scenario: Rejected full exit rides on and charges normally

- GIVEN a venue-rejected full condition exit past the retry ceiling, leaving
  the open trade alive
- WHEN later boundaries are crossed
- THEN each MUST be charged via the plain open-trade case (no deferral or
  recovery machinery)

#### Scenario: Units regression at the boundary guard

- GIVEN a native row with a nanosecond `entry_time` and an int-ms boundary
- WHEN the gap-entry guard evaluates
- THEN it MUST charge iff `entry_time // 1_000_000 <= b_ms`; a raw ns-vs-ms
  comparison that flips the verdict MUST fail the test

### Requirement: Terminal-Close Booking of Accrued Funding

Accrued funding MUST reach equity ONLY at terminal close, via the
cumulative-snapshot-delta shape: on a normal full close, the equity-snapshot
payload AND the row's `realized_pnl`/`pnl_net` MUST both include
`accrued_funding` in sync, reading `trade_to_close["accrued_funding"]` (the
stash-resolved dict — never the possibly-re-entered open-trade slot); the
liquidation-halt delta MUST add `+ accrued_funding`; the END_OF_DATA
synthetic-snapshot gate MUST be widened to
`if _fee_booked or accrued_funding != 0.0` with an independent
`eod_funding_booked_to_equity` stamp (either or both stamps may fire). All
folds and the WB term MUST be gated on `accrued_funding != 0.0` so runs with
no crossing stay byte-identical.

#### Scenario: Multi-day hold books funding once at close

- GIVEN a hold crossing three boundaries then closing normally
- WHEN the close is booked
- THEN `pnl_net` and the equity delta MUST both include the summed funding
  exactly once, and mid-hold equity MUST never have been mutated

#### Scenario: Partial-then-EOD-open position still books funding

- GIVEN a partial TP (entry fee already booked) whose remainder rides a
  settlement and is still open at END_OF_DATA
- WHEN the EOD synthetic close runs
- THEN the snapshot MUST fire despite `_fee_booked` being false, stamping
  `eod_funding_booked_to_equity`, and the funding MUST reach equity

#### Scenario: Same-bar re-entry reads the stash, not the new position

- GIVEN a close resolving against the pending-close stash while a NEW
  position already occupies the open-trade slot
- WHEN the fold runs
- THEN it MUST read the stash's `accrued_funding` and the new position MUST
  start at zero funding

### Requirement: Partial-Close Carry and Field Initialization

At BOTH partial-split sites (partial-close record and deferred finalize),
`accrued_funding` MUST be popped off the dict that becomes the CLOSED leg
(closed-partial rows carry zero funding) and explicitly copied onto the
remainder leg (the remainder is built from a field whitelist — an unlisted
field silently vanishes). `accrued_funding` MUST be initialized to `0.0` at
all THREE trade-dict construction sites (primary entry + both remainder-leg
builds).

#### Scenario: Funding survives a partial and books once

- GIVEN a partial TP followed by another settlement crossing, then a terminal
  close
- WHEN rows are written
- THEN the closed-partial row MUST carry zero funding and the terminal row
  MUST carry ALL accrued funding, booked exactly once

### Requirement: Reconciliation and pnl_gross Purity

`reconcile_three_way` MUST stay EXACT via a signed `unscored_open_funding`
term symmetric to `unscored_open_fees` (summed from rows stamping
`eod_funding_booked_to_equity`):
`expected_final = initial + Σpnl − unscored_open_fees + unscored_open_funding`.
`pnl_gross` MUST remain price-only by netting funding back out
(`realized_pnl + entry_fee + exit_fee − accrued_funding`); rows MUST export
`accrued_funding`; metrics MUST expose `total_funding` = Σ row funding,
cross-checked against the strategy's `funding_total` counter.

#### Scenario: Funded run reconciles exactly

- GIVEN a run with charged boundaries, a partial, and an EOD-open funded
  position
- WHEN the three-way reconciliation runs
- THEN it MUST close exactly with no funding-attributable discrepancy

#### Scenario: pnl_gross excludes funding

- GIVEN a funded closed trade
- WHEN metrics are computed
- THEN its `pnl_gross` MUST equal the identical un-funded run's price PnL

### Requirement: Liquidation Wallet-Balance Interaction

The liquidation snapshot's wallet-balance term MUST include the signed
`accrued_funding` (gated on `!= 0.0`): a debit pulls the liquidation price
closer, a credit pushes it away. When the existing `wb <= 0` degenerate
guard skips the halt while `accrued_funding != 0.0`, the system MUST
increment `liq_guard_skips_funding_depleted` and log a rate-limited WARNING
(metric-only disclosure of the funding-bled blind spot — never a ledger
touch, never a fabricated liquidation profit).

#### Scenario: Funding debit triggers a halt the pre-funding WB would miss

- GIVEN a settlement-bar funding debit that pushes WB across the breach
  threshold
- WHEN the liquidation check runs on that bar
- THEN the halt MUST fire (and, inversely, a credit MAY save the position)

#### Scenario: Funding-depleted guard skip is counted

- GIVEN a wb ≤ 0 guard skip on a position with non-zero accrued funding
- WHEN the guard fires
- THEN `liq_guard_skips_funding_depleted` MUST be incremented and no
  liquidation MUST be booked

### Requirement: Exclusive Counters and Run-State Reset

Every in-scope boundary MUST land in EXACTLY ONE bucket of
{`funding_windows_charged`, `funding_windows_missing`,
`funding_windows_skipped_inflight`, `funding_windows_skipped_no_qty`},
resolved in fixed order (holder → rate → qty → charge);
`funding_ambiguous_charged` is an annotation SUBSET of charged, never a
bucket; genuinely-flat boundaries land in NO bucket. All funding run-state
MUST be reset by a dedicated `_reset_funding_run_state()` called from
`on_start` ONLY — NEVER cleared in `on_stop`, which runs before the runner's
metrics annotation reads the counters (JA2-001 lesson).

#### Scenario: Counter sum equals in-scope boundaries

- GIVEN a synthetic run mixing charged, missing-rate, inflight-skipped and
  no-qty boundaries
- WHEN counters are summed
- THEN charged + missing + skipped_inflight + skipped_no_qty MUST equal the
  in-scope boundary count with no double-counting

#### Scenario: Reused instance resets; on_stop preserves

- GIVEN a strategy instance completing one run then starting a second
- WHEN the second `on_start` fires
- THEN all funding counters MUST read fresh, while the first run's counters
  MUST have remained readable after its `on_stop`

### Requirement: Configuration, Disclosure, and Missing-Window Policy

The system MUST expose `funding_settlement_enabled` (default True; graceful
no-op when data is absent → `funding_modeled=False`) and a
`--no-funding-settlement` CLI flag. A boundary with no table rate MUST be
skipped (never rate 0.0 fabricated), counted in `funding_windows_missing`,
with `funding_modeled` staying True. Metrics MUST include `funding_modeled`,
`funding_table_version`/`funding_table_retrieved_at`, coverage range, the
window counters, `funding_ambiguous_charged`, `funding_total`, and a
`funding_coverage` tri-state (`full | partial | none`); when the
missing-window ratio exceeds 5%, the report MUST emit a loud PARTIAL
COVERAGE banner.

#### Scenario: Missing windows disclosed, not fabricated

- GIVEN a table gap covering one crossed boundary
- WHEN the run completes
- THEN that window MUST be uncharged, `funding_windows_missing` incremented,
  and `funding_modeled` MUST remain True

#### Scenario: Partial-coverage banner above 5%

- GIVEN missing/(charged+missing) > 0.05
- WHEN the report is produced
- THEN `funding_coverage` MUST be `partial` and the loud banner MUST appear

### Requirement: Determinism and Cache-Hash Stability

Given identical code, data, and config, funding-active runs MUST be
byte-identical across executions (sim-time only, fixed synchronous seam,
pure arithmetic over bar data plus a frozen table). Runs with the flag off,
no table, or no boundary crossed MUST be byte-identical to pre-change
behavior. `funding_settlement_enabled` MUST be added to
`_CACHE_EXECUTION_ONLY_CONFIG_FIELDS` so the Cribado cache `code_hash` is
unchanged and NO cache rebuild is forced.

#### Scenario: Disabled/no-crossing runs are byte-identical to pre-change

- GIVEN a run with funding disabled, or no table, or no boundary crossed
- WHEN outputs are compared against the pre-change build
- THEN all metrics and trades MUST be byte-identical

#### Scenario: Cache hash unchanged

- GIVEN the new config field blacklisted as execution-only
- WHEN the Cribado cache hash is computed
- THEN `code_hash` MUST equal the pre-change value (no rebuild)

### Requirement: Native-Lane Scope Only

Funding settlement MUST apply only to the native lane
(`nautilus_trade_fill`). The compat lane (`TradeSimulator`,
`compat_fixed_slippage`) and the legacy engine MUST be unaffected.

#### Scenario: Compat lane unaffected

- GIVEN a run with `--execution-mode compat_fixed_slippage` crossing
  settlement boundaries
- WHEN the run completes
- THEN no funding MUST be charged (unchanged behavior)
