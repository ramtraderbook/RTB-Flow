# Delta for Fidelity

This change is TIER-2A-ONLY for this capability: it converts a silent dead-code wall-clock
fallback into an enforced fail-loud guarantee in backtest/cache context, without changing live
behavior. The exact context-detection mechanism is a design-phase decision (see Open Questions in
the proposal); this spec constrains the OBSERVABLE behavior, not the implementation seam.

## ADDED Requirements

### Requirement: Backtest/Cache Calculators Fail Loud on Missing Sim-Time

In backtest/cache context, any calculator that currently carries a silent
`if sim-time present: use it else: wall-clock` fallback MUST raise instead of silently falling
back to wall-clock when sim-time (`now_ts_ms` or the calculator's equivalent sim-time input) is
absent. This applies at minimum to: `indicators/general/vwap.py`, `vwap_multiperiod.py`,
`orderflow/sweep.py`, `aggressive.py`, `trapped.py`, `general/volume_profile.py`,
`orderflow/footprint.py`, `general/price_levels.py`, and `signals/market_mode.py`.

(Previously: these calculators silently used wall-clock when sim-time was absent. Today this
branch is dead in the actor/cache path — already guarded and hard-gate tested — but the silent
fallback leaves a latent trap: a future actor or code path that forgets to inject sim-time would
leak wall-clock into cache snapshots silently, with no test or runtime signal.)

#### Scenario: Backtest calculator with missing sim-time raises instead of silently using wall-clock

- GIVEN a calculator from the affected list running in backtest/cache context
- WHEN it is invoked without a sim-time value available (the condition that previously triggered
  the silent wall-clock fallback)
- THEN it raises an error instead of computing a value derived from wall-clock
- AND no published indicator value derived from wall-clock reaches the cache or a backtest
  snapshot

#### Scenario: Backtest calculator with sim-time present behaves unchanged

- GIVEN a calculator from the affected list running in backtest/cache context with sim-time
  correctly available (the normal, already-tested path)
- WHEN it is invoked
- THEN it computes and publishes its value using sim-time exactly as before this change
- AND no exception is raised

### Requirement: Live Mode Wall-Clock Behavior Is Preserved

The fail-loud guard MUST NOT change live (or live-paper) behavior. Live mode legitimately uses
wall-clock as its time source, per the project's "Fidelity Backtester ↔ Live/Paper/Real" rule
(live wall-clock IS sim-time in live mode, by definition).

#### Scenario: Live calculator continues to use wall-clock without raising

- GIVEN one of the affected calculators running in live (or live-paper) context, where wall-clock
  is the correct and intended time source
- WHEN it is invoked under normal live operation
- THEN it computes its value using wall-clock exactly as before this change
- AND the fail-loud guard does not raise and does not alter live output

### Requirement: Determinism and Fidelity Gates Stay Green

The fail-loud guard MUST NOT break `backend/tests/test_backtest_determinism.py` or the Nautilus
actor/cache hard-gate tests. Since the affected branch is dead code in the current
actor/cache path (already guarded), converting it to fail-loud MUST NOT change any currently
produced backtest or cache output.

#### Scenario: Determinism suite is unaffected

- GIVEN the existing `backend/tests/test_backtest_determinism.py` suite
- WHEN it is run after the fail-loud guard is added
- THEN all tests pass with output identical to before this change (same code path, same inputs,
  same deterministic outputs — only the unreachable-in-practice failure mode changed)

#### Scenario: Nautilus actor/cache hard-gate tests are unaffected

- GIVEN the existing Nautilus actor/cache hard-gate test suite
- WHEN it is run after the fail-loud guard is added
- THEN all tests pass; no previously-passing backtest or cache build now raises, because sim-time
  is always present on the actor/cache path today
