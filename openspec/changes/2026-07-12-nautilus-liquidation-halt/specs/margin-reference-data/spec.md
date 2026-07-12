# Margin Reference Data Specification

## Purpose

Define the versioned BTCUSDT USDT-M maintenance-margin tier table used by the
liquidation-price formula (`backtest-liquidation-halt`), and the cross-margin
liquidation-price computation itself. The table MUST live as auditable
config/data, not as literals scattered across the codebase.

## Requirements

### Requirement: Versioned Tier Table

The system MUST provide a static BTCUSDT USDT-M maintenance-margin tier table
mapping notional brackets to `(maintenance_margin_rate, maintenance_amount)`,
stored as a single versioned config/data artifact with a recorded source and
effective date, not duplicated as inline literals in strategy or engine code.

#### Scenario: Table is a single source of truth

- GIVEN any code path that needs a maintenance margin rate or amount
- WHEN it resolves a tier for a given notional
- THEN it MUST read from the single versioned table module/accessor, not from
  an inline literal

#### Scenario: Table records provenance

- GIVEN the tier table artifact
- WHEN inspected
- THEN it MUST include a version identifier and the source/date of the
  Binance-published schedule it reflects

### Requirement: Tier Resolution by Notional

Given a position's notional value, the system MUST resolve the correct
maintenance-margin tier (rate + maintenance amount) by locating the bracket
whose notional range contains that value.

#### Scenario: Notional within a single bracket

- GIVEN a position notional that falls within one tier's bracket
- WHEN the tier is resolved
- THEN the returned `maintenance_margin_rate` and `maintenance_amount` MUST
  match that bracket exactly

#### Scenario: Notional at a bracket boundary

- GIVEN a position notional exactly equal to a bracket boundary
- WHEN the tier is resolved
- THEN the resolution MUST be deterministic and consistent with Binance's
  documented boundary convention (no ambiguous double-match)

### Requirement: Cross-Margin Liquidation Price Formula

The system MUST compute the liquidation price for an open position using
cross margin — i.e., against the account's rolling equity pool, not an
isolated per-position margin balance — combined with the resolved MMR tier
for that position's notional. The wallet-balance term (`WB`) used in the
formula MUST be the rolling equity pool MINUS the open trade's un-booked entry
fee (unless a prior partial close already booked that entry fee into equity, in
which case it MUST NOT be subtracted again), so the liquidation price is not
made optimistic by an entry commission that has not yet been realized.

#### Scenario: Liquidation price matches reference example

- GIVEN a documented Binance cross-margin liquidation example (entry price,
  size, leverage, account equity)
- WHEN the formula computes the liquidation price for that scenario
- THEN the computed price MUST match the reference example within a
  documented, tested tolerance

#### Scenario: Wallet balance excludes the un-booked entry fee

- GIVEN an open position whose entry commission has not yet been rolled into
  the rolling equity pool
- WHEN the liquidation price is computed
- THEN `WB` MUST equal the rolling equity minus that un-booked entry fee (and
  MUST NOT subtract it a second time if a partial close already booked it)

#### Scenario: Higher leverage moves liquidation price closer to entry

- GIVEN two otherwise identical positions differing only in leverage
- WHEN liquidation prices are computed for both
- THEN the higher-leverage position's liquidation price MUST be closer to
  its entry price than the lower-leverage position's

### Requirement: Tier Consistency With the Solved Liquidation Price

Because the closed-form liquidation price is only valid when the maintenance
tier `(mmr, ma)` matches the tier for the notional AT the solved liquidation
price (not merely at entry), the system MUST resolve the tier via a bounded
iterative search: solve the liquidation price with an assumed tier, verify the
liquidation notional (`qty × liq`) falls within that tier's bracket, and
re-solve with the corrected tier if it does not, up to a fixed maximum number of
deterministic iterations. The iteration's convergence relies on the tier table's
maintenance-margin rate being non-decreasing in notional (an assumed
precondition, documented on the accessor; Binance's published schedule satisfies
it). On exhausting the maximum iterations without a fixed point (only possible on
a non-monotonic/edited table), the search MUST terminate deterministically by
returning the most conservative candidate seen — the higher-`mmr` tier, whose
liquidation price sits closer to entry — and log the exhaustion, rather than
looping or returning an optimistic price.

#### Scenario: Entry and liquidation notionals in the same bracket

- GIVEN a position whose entry notional and liquidation notional fall in the
  same tier bracket
- WHEN the iterative search runs
- THEN it MUST converge on the first check and return that tier's liquidation
  price

#### Scenario: Liquidation notional crosses into a different bracket

- GIVEN a position whose entry notional is in one bracket but whose solved
  liquidation notional falls in a different bracket
- WHEN the iterative search runs
- THEN the final liquidation price MUST be computed with the tier of the
  liquidation-notional bracket (self-consistent), within the bounded iteration
  limit, deterministically

#### Scenario: Non-convergent table exhausts iterations conservatively

- GIVEN a (pathological or edited) tier table for which the iterative search does
  not reach a fixed point within the maximum iterations
- WHEN the search exhausts its iteration budget
- THEN it MUST return the most conservative candidate seen (the higher-`mmr`
  tier, liquidation price closest to entry) and log the exhaustion, terminating
  deterministically without returning an optimistic price

### Requirement: Last-Price Proxy Documented as Default

Because no mark-price series exists in the backtester, the liquidation
trigger MUST use last price (`bar.low` for LONG, `bar.high` for SHORT) as an
explicitly documented proxy for mark price. This is a revisable default, not
a permanent architectural constraint.

#### Scenario: Formula and trigger documented as a proxy

- GIVEN the liquidation-price formula and its bar.low/bar.high trigger
- WHEN reviewed against the fidelity requirement
- THEN documentation MUST state this is a last-price proxy for the absent
  mark-price series, and MUST NOT be presented as identical to venue
  mark-price liquidation
