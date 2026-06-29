# Delta for paper-execution

> Change: repair-nautilus-paper-runtime-fidelity-round2
>
> Source: Round 2 fidelity repair — unrealized_pnl correctness, exit_wedged visibility, ExitManager freshness wiring.

## ADDED Requirements

### Requirement: Open-position snapshot reports real unrealized PnL

The live snapshot MUST compute `unrealized_pnl` from the native open trade's entry quantity (available in the native ledger). The computation MUST NOT depend on an absent `size_usdt` attribute on `OpenPosition`. If the entry quantity source is unavailable (no open trade), `unrealized_pnl` MUST be reported as `0.0` or `null` — never a fabricated non-zero value.

#### Scenario: Open position with favorable price movement

- GIVEN a paper session with an open long position (entry price 100,000, qty 0.05 BTC)
- WHEN the current mark price is 101,000
- THEN `unrealized_pnl` in the snapshot is positive and approximately `50.0 USDT` (±0.01)

#### Scenario: Open position with adverse price movement

- GIVEN a paper session with an open long position (entry 100,000, qty 0.05 BTC)
- WHEN the current mark price is 99,000
- THEN `unrealized_pnl` is negative and approximately `-50.0 USDT` (±0.01)

#### Scenario: No open position

- GIVEN a paper session with no open position
- WHEN the snapshot is built
- THEN `unrealized_pnl` is `0.0` or absent

### Requirement: Exit retry exhaustion exposes exit_wedged state

When native exit rejection retries exceed `_MAX_EXIT_REJECTION_RETRIES`, the snapshot MUST report an `exit_wedged` status field. This state MUST be distinguishable from normal `running` by any consumer (frontend, supervisor). The position remains open on the exchange; operator intervention is required.

#### Scenario: Exit retries exhausted — wedged

- GIVEN a native exit order has been rejected `_MAX_EXIT_REJECTION_RETRIES` consecutive times
- WHEN the snapshot is built
- THEN the snapshot includes a status field indicating `exit_wedged`
- AND the position remains open on the exchange

#### Scenario: Normal operation — not wedged

- GIVEN no exit retry exhaustion has occurred
- WHEN the snapshot is built
- THEN the status is `running` with no `exit_wedged` indication

### Requirement: ExitManager receives FreshnessTracker in live path

The strategy MUST pass its active `FreshnessTracker` instance (not `None`) to `ExitManager` when running in the live execution path. This enables stale-depth protection for trailing-stop evaluation and tape-exhaustion exit gating.

#### Scenario: Stale depth defers trailing-stop exit

- GIVEN a paper session with an open position and trailing stop active
- WHEN `FreshnessTracker` reports depth data as stale
- THEN `ExitManager` MUST defer trailing-stop exit evaluation until depth freshness is restored

#### Scenario: Fresh depth — normal exit evaluation

- GIVEN `FreshnessTracker` reports depth data as fresh
- WHEN exit conditions are evaluated by `ExitManager`
- THEN trailing stops and tape-exhaustion exits are evaluated normally without deferral
