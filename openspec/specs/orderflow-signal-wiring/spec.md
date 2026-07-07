# Orderflow Signal Wiring Specification

## Purpose

Wiring/plumbing contract for already-computed order-flow signals that never
reach a consumer. No new detection algorithms: (1) publish a categorical
`value_area_state_{tf}` key from existing VPOC/VAH/VAL, (2) fix catalog
description precedence so authored prose reaches the LLM Generator, (3) ship a
disabled reference YAML consuming `cvd_divergence_{tf}`.

---

## Requirements

### Requirement: value_area_state Key Publication

The system MUST publish `value_area_state_{tf}` in `get_indicators()` for
exactly the 6 timeframes already emitting VPOC/VAH/VAL (`4h`, `1D`, `1W`
trade-based; `1M`, `6M`, `1Y` kline-based). Value MUST be one of
`"ABOVE_VA"`, `"BELOW_VA"`, `"INSIDE_VA"` — never `vp_breakout` or any other
name.

#### Scenario: Price above the value area

- GIVEN VAH and VAL are available for timeframe `4h`
- WHEN current price > VAH
- THEN `value_area_state_4h` publishes `"ABOVE_VA"`

#### Scenario: Price inside the value area

- GIVEN VAH and VAL are available for timeframe `4h`
- WHEN VAL <= current price <= VAH
- THEN `value_area_state_4h` publishes `"INSIDE_VA"`

#### Scenario: Price below the value area

- GIVEN VAH and VAL are available for timeframe `4h`
- WHEN current price < VAL
- THEN `value_area_state_4h` publishes `"BELOW_VA"`

### Requirement: None on Warmup, Never a Default State

`value_area_state_{tf}` MUST publish `None` when VAH/VAL are not yet
available for that timeframe (insufficient warmup). It MUST NOT default to
`"INSIDE_VA"` or `0.0`.

#### Scenario: Volume profile not yet seeded

- GIVEN timeframe `1W` has no VAH/VAL computed yet (warmup insufficient)
- WHEN `get_indicators()` is called
- THEN `value_area_state_1W` is `None`

### Requirement: Cross-Engine Key Parity

Both `backend/indicators/general/volume_profile.py` (Legacy) and
`backend_nautilus/indicators/general/volume_profile.py` (Nautilus) MUST
publish `value_area_state_{tf}` under identical flat keys with identical
values for the same inputs. A parity test MUST assert this for at least
`value_area_state_4h` and `value_area_state_1D`.

#### Scenario: Same input, same key, same value across engines

- GIVEN identical price and VP state fed to both engines
- WHEN each engine's `get_indicators()` is called
- THEN both return the same key name and the same enum value
- AND `test_volume_profile_cross_engine_parity.py` passes with
  `value_area_state` in `_CORE_KEYS`

### Requirement: Sim-Time Publish Cycle Only

`value_area_state_{tf}` computation and publication MUST use sim-time
(`trade["timestamp"]` in backtest, wall-clock-as-sim-time in live) exclusively.
It MUST NOT use `time.monotonic()` or `datetime.now()` to gate or throttle
publication.

#### Scenario: Determinism preserved

- GIVEN a backtest run twice with identical code, data, and config
- WHEN `value_area_state_{tf}` is published on each tick
- THEN both runs produce bit-exact identical values
- AND `test_backtest_determinism.py` stays green

### Requirement: Catalog Description Precedence

The LLM Generator indicator catalog MUST resolve a key's description with
precedence: module metadata `desc` > authored `semantic_description` (from
`backend/llm/semantic_catalog.yaml`) > `"(sin descripción)"`. The generic
filler `f"Indicador {key}..."` MUST NOT pre-empt an authored
`semantic_description`.

#### Scenario: Authored description surfaces without module desc

- GIVEN a key has no module metadata `desc` but has a `semantic_description`
  entry in `semantic_catalog.yaml`
- WHEN the catalog builds the LLM prompt text for that key
- THEN the prompt shows the authored `semantic_description`
- AND it does NOT show the generic "Indicador X del módulo Y" filler

#### Scenario: Module metadata desc still wins

- GIVEN a key has both a module metadata `desc` and a `semantic_description`
- WHEN the catalog builds the LLM prompt text for that key
- THEN the prompt shows the module metadata `desc`

### Requirement: Disabled Reference YAML for cvd_divergence

`backend/signals/strategies/cvd_divergence_reversal_long.yaml` MUST exist
with `enabled: false`, consuming `cvd_divergence_{tf}` (plus `_strength` and
`_bars_ago <= 2`), and MUST pass R01/R02 validation self-checks.

#### Scenario: Strategy loads but never fires live

- GIVEN `cvd_divergence_reversal_long.yaml` has `enabled: false`
- WHEN the strategy loader parses all strategy YAMLs
- THEN the file parses successfully and passes R01/R02 checks
- AND the signal engine excludes it from live/backtest evaluation because
  `enabled: false`
