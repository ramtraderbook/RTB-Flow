# VWAP Event/State Signals Specification

## Purpose

Three derived VWAP dynamics keys — reclaim (crossing state machine), stretch
(SD-band categorization), and slope (value-history trend) — for the
**session** (`vwap.py` / `VWAPMultiPeriod`) and **weekly**
(`vwap_multiperiod.py` / `MultiPeriodVWAPCalculator`) periods, sim-time
deterministic, identical in both engines (`backend/` Legacy and
`backend_nautilus/` Nautilus). This is a NEW capability — full spec, no
prior behavior to modify.

## Requirements

### Requirement: Directional Reclaim Detection

The system MUST publish `vwap_{period}_reclaim` as `"LONG_RECLAIM"` when
price transitions from BELOW to ABOVE VWAP, `"SHORT_RECLAIM"` when it
transitions from ABOVE to BELOW, or `None` otherwise. It MUST NOT fire on
the first position observation for a period (no prior side is known yet).
After a fire, the same period MUST NOT re-fire until the sim-time cooldown
elapses (session 180s, weekly 300s, reusing existing `_VwapTapTracker`
cooldown bookkeeping).

#### Scenario: Below to above crossing

- GIVEN the session VWAP position was BELOW on the prior observation
- WHEN price crosses to ABOVE VWAP on the current observation
- THEN `vwap_session_reclaim` equals `"LONG_RECLAIM"`

#### Scenario: Above to below crossing

- GIVEN the weekly VWAP position was ABOVE on the prior observation
- WHEN price crosses to BELOW VWAP on the current observation
- THEN `vwap_weekly_reclaim` equals `"SHORT_RECLAIM"`

#### Scenario: No crossing

- GIVEN the VWAP position is unchanged (ABOVE→ABOVE or BELOW→BELOW)
- WHEN indicators are computed
- THEN `vwap_{period}_reclaim` is `None`

#### Scenario: First observation never false-fires

- GIVEN a period has no prior recorded VWAP-position observation
- WHEN the first observation is processed, regardless of its side
- THEN `vwap_{period}_reclaim` is `None`

#### Scenario: Cooldown suppresses re-fire

- GIVEN a `LONG_RECLAIM` fired at sim-time `T`
- WHEN a new crossing occurs at sim-time `T + 60s` for the session period
  (cooldown 180s not yet elapsed)
- THEN `vwap_session_reclaim` is `None`

#### Scenario: Cooldown is sim-time, not wall-clock

- GIVEN a backtest replaying historical data faster than real time
- WHEN cooldown elapsation is evaluated
- THEN it is measured against sim-time (trade/kline timestamp stream), never
  `time.monotonic()` or `datetime.now()`

### Requirement: Stretch Categorization

The system MUST publish `vwap_{period}_stretch` as one of `"NORMAL"`,
`"STRETCHED_ABOVE_1SD"`, `"STRETCHED_ABOVE_2SD"`, `"STRETCHED_BELOW_1SD"`,
`"STRETCHED_BELOW_2SD"`, derived purely from price position relative to the
already-computed 1SD/2SD VWAP bands.

#### Scenario: Within one standard deviation

- GIVEN price is between the lower and upper 1SD bands
- WHEN indicators are computed
- THEN `vwap_{period}_stretch` equals `"NORMAL"`

#### Scenario: Beyond upper 1SD but within 2SD

- GIVEN price is above the upper 1SD band and at or below the upper 2SD band
- WHEN indicators are computed
- THEN `vwap_{period}_stretch` equals `"STRETCHED_ABOVE_1SD"`

#### Scenario: Beyond upper 2SD

- GIVEN price is above the upper 2SD band
- WHEN indicators are computed
- THEN `vwap_{period}_stretch` equals `"STRETCHED_ABOVE_2SD"`

#### Scenario: Beyond lower bands (mirror)

- GIVEN price is below the lower 1SD band (or below the lower 2SD band)
- WHEN indicators are computed
- THEN `vwap_{period}_stretch` equals `"STRETCHED_BELOW_1SD"` (or
  `"STRETCHED_BELOW_2SD"` respectively)

#### Scenario: Bands not ready

- GIVEN the period's SD bands have not been computed yet (`sd` unavailable
  or not `> 0`)
- WHEN indicators are computed
- THEN `vwap_{period}_stretch` is `None`

### Requirement: Slope Trend Detection

The system MUST publish `vwap_{period}_slope` as `"RISING"`, `"FALLING"`, or
`"FLAT"` by comparing the current VWAP value to the VWAP value `N=3`
observations ago, sampled once per publish-throttle cycle into a bounded
sim-time-keyed buffer (`deque(maxlen=N+1)`). A basis-points deadzone around
zero change MUST classify as `"FLAT"` (exact threshold is a design
decision).

#### Scenario: Rising VWAP

- GIVEN the buffer holds `N+1` samples and current VWAP exceeds the VWAP
  from `N` samples ago by more than the deadzone
- WHEN indicators are computed
- THEN `vwap_{period}_slope` equals `"RISING"`

#### Scenario: Falling VWAP

- GIVEN the buffer holds `N+1` samples and current VWAP is below the VWAP
  from `N` samples ago by more than the deadzone
- WHEN indicators are computed
- THEN `vwap_{period}_slope` equals `"FALLING"`

#### Scenario: Within deadzone

- GIVEN the change between current and `N`-samples-ago VWAP falls inside
  the flat deadzone
- WHEN indicators are computed
- THEN `vwap_{period}_slope` equals `"FLAT"`

#### Scenario: Buffer not yet full (warmup)

- GIVEN the sim-time-keyed buffer holds fewer than `N+1` samples
- WHEN indicators are computed
- THEN `vwap_{period}_slope` is `None`, never `0.0` or a default trend label

### Requirement: Independent Co-Firing

Reclaim and stretch MUST be computed and published independently; both MAY
be non-`None` on the same tick (e.g. a reclaim crossing that lands beyond
1SD in the same observation).

#### Scenario: Reclaim and stretch fire together

- GIVEN price crosses from BELOW to ABOVE VWAP and simultaneously lands
  beyond the upper 1SD band
- WHEN indicators are computed
- THEN `vwap_{period}_reclaim` equals `"LONG_RECLAIM"` AND
  `vwap_{period}_stretch` equals `"STRETCHED_ABOVE_1SD"` in the same cycle

### Requirement: Warmup Contract — None, Never 0.0 or Sentinel

For all three keys (`_reclaim`, `_stretch`, `_slope`), across both periods,
the system MUST return `None` (or omit the key) during warmup, missing
prior state, or insufficient buffer depth, and MUST NOT return `0.0`,
`False`, or any other numeric/boolean sentinel. This is a hard prohibition
of the pre-existing VWAP-band `0.0`-on-warmup pattern.

#### Scenario: Fresh start warmup

- GIVEN a fresh process/backtest start with no prior VWAP-position history
  and no filled slope buffer
- WHEN indicators are computed on the first cycle
- THEN `vwap_{period}_reclaim`, `vwap_{period}_stretch`, and
  `vwap_{period}_slope` are all `None` for both periods
- AND none of them are `0.0` or `False`

### Requirement: Sim-Time Only

All new stateful logic (reclaim cooldown tracking, slope buffer sampling)
MUST derive exclusively from sim-time (the same trade/kline timestamp
stream already driving `vwap.py` and `vwap_multiperiod.py`) and MUST fail
loudly (`MissingSimTimeError`) rather than silently fall back to wall-clock
time.

#### Scenario: Backtest determinism preserved

- GIVEN two identical backtest runs (same code, same data, same config)
- WHEN the three new keys are computed across both runs
- THEN their values are bit-exact identical between runs

### Requirement: Cross-Engine Key Parity

Both `backend/indicators/general/vwap.py` + `vwap_multiperiod.py` (Legacy)
and their `backend_nautilus/indicators/general/` mirrors (Nautilus) MUST
publish all three keys with identical flat key names, identical semantics,
and identical warmup/cooldown behavior for session and weekly periods,
verified by a cross-engine parity test.

#### Scenario: Parity test covers new keys

- GIVEN the same input data replayed through both engines
- WHEN the cross-engine parity test runs with the 3 new keys added to the
  parity key set
- THEN both engines produce matching values (or both `None`) for every new
  key across both periods
