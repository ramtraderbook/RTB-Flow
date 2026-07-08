# Flow Confluence Score Specification

## Purpose

Read-only composite primitive that aggregates already-published GENERAL + ORDERFLOW registry keys into a
per-cycle 0-5 count per side plus a directional label, giving the Generator and strategy authors a single
cheap read of "how many independent flow signals currently agree". It is a convenience/context indicator:
it does NOT replace YAML convergence, does NOT consume raw trades, and does NOT submit orders.

## Requirements

### Requirement: Published Keys and Types

The system MUST publish three flat registry keys, identical across the Legacy and Nautilus engines:
`flow_confluence_long` (int, 0-5), `flow_confluence_short` (int, 0-5), and `flow_confluence_signal`
(one of `"LONG"`, `"SHORT"`, `"NEUTRAL"`). The two count keys MUST NEVER be `None`.

#### Scenario: All inputs missing degrades gracefully

- GIVEN `cvd_direction_1h`, `cvd_direction_4h`, `delta_dominance_15m`, `value_area_state_4h`,
  `vwap_session_position`, `absorption_active_15m`, and `volume_15m_unusual` are all `None` (e.g. warmup)
- WHEN the score is computed for the cycle
- THEN `flow_confluence_long` is `0` and `flow_confluence_short` is `0`
- AND `flow_confluence_signal` is `"NEUTRAL"`
- AND no exception is raised

### Requirement: Component 1 — CVD Direction Agreement

The system MUST award +1 long if BOTH `cvd_direction_1h` AND `cvd_direction_4h` equal `"RISING"`, and +1
short if BOTH equal `"FALLING"`. Any other combination (disagreement, missing, or any other value) MUST
contribute 0 to both sides.

#### Scenario: Both timeframes agree RISING

- GIVEN `cvd_direction_1h == "RISING"` AND `cvd_direction_4h == "RISING"`
- WHEN the score is computed
- THEN component 1 contributes +1 to `flow_confluence_long` and 0 to short

#### Scenario: Timeframes disagree

- GIVEN `cvd_direction_1h == "RISING"` AND `cvd_direction_4h == "FALLING"`
- WHEN the score is computed
- THEN component 1 contributes 0 to both `flow_confluence_long` and `flow_confluence_short`

### Requirement: Components 2-4 — Single-Key Directional Reads

The system MUST award +1 long / +1 short per component from a single key: `delta_dominance_15m`
(`"BUYERS"`/`"SELLERS"`), `value_area_state_4h` (`"ABOVE_VA"`/`"BELOW_VA"`), `vwap_session_position`
(`"ABOVE"`/`"BELOW"`, global). A missing or unrecognized value MUST contribute 0.

#### Scenario: Delta dominance favors sellers

- GIVEN `delta_dominance_15m == "SELLERS"`
- WHEN the score is computed
- THEN component 2 contributes +1 to `flow_confluence_short`

### Requirement: Component 5 — Activity Confirms Prevailing Side

`absorption_active_15m` (falling back to `volume_15m_unusual` when absorption is unavailable) has no
intrinsic direction. The system MUST use it as a conviction confirmer: when active/unusual, it MUST add
+1 to whichever side has strictly more points among components 1-4. If components 1-4 are tied (including
0-0), component 5 MUST add 0 to both sides.

#### Scenario: Activity confirms the long-leaning majority

- GIVEN components 1-4 yield long=2, short=1
- AND `absorption_active_15m` is active (or, if unavailable, `volume_15m_unusual` is true)
- WHEN the score is computed
- THEN component 5 adds +1 to `flow_confluence_long` only, giving long=3, short=1

#### Scenario: Activity is a no-op when 1-4 are tied

- GIVEN components 1-4 yield long=1, short=1
- AND `absorption_active_15m` is active
- WHEN the score is computed
- THEN component 5 adds 0 to both sides, giving long=1, short=1

### Requirement: Signal Thresholding

`flow_confluence_signal` MUST be `"LONG"` when `long >= 3 AND long > short`; `"SHORT"` when
`short >= 3 AND short > long`; `"NEUTRAL"` in every other case, including when both sides are `>= 3`
(tie).

#### Scenario: Exactly 3 long wins LONG

- GIVEN a mixed cycle where components 1, 3, and 5 (confirming long) each contribute +1 long and no
  component contributes to short, yielding long=3, short=0
- WHEN the signal is derived
- THEN `flow_confluence_signal` is `"LONG"`

#### Scenario: Both sides reach the threshold

- GIVEN `flow_confluence_long == 3` AND `flow_confluence_short == 3`
- WHEN the signal is derived
- THEN `flow_confluence_signal` is `"NEUTRAL"`

#### Scenario: Below threshold on both sides

- GIVEN `flow_confluence_long == 2` AND `flow_confluence_short == 1`
- WHEN the signal is derived
- THEN `flow_confluence_signal` is `"NEUTRAL"`

### Requirement: Cross-Engine Parity

Given the identical set of GENERAL/ORDERFLOW input values in the registry, the Legacy engine
(`backend/`) and the Nautilus engine (`backend_nautilus/`) MUST publish byte-identical values for all
three keys in the same cycle.

#### Scenario: Same inputs, same outputs across engines

- GIVEN both engines observe the same snapshot of `cvd_direction_1h`, `cvd_direction_4h`,
  `delta_dominance_15m`, `value_area_state_4h`, `vwap_session_position`, and `absorption_active_15m`
- WHEN each engine computes the score independently
- THEN `flow_confluence_long`, `flow_confluence_short`, and `flow_confluence_signal` are identical
  between the two engines

### Requirement: Determinism and Sim-Time Purity

The score MUST be a pure function of the current-cycle registry snapshot. It MUST NOT read wall-clock
time, MUST NOT retain state across cycles, and MUST produce identical output when re-run on identical
input.

#### Scenario: Re-running with identical inputs is bit-exact

- GIVEN a fixed registry snapshot replayed twice through the score computation
- WHEN both runs execute
- THEN both runs produce identical `flow_confluence_long`, `flow_confluence_short`, and
  `flow_confluence_signal` values
