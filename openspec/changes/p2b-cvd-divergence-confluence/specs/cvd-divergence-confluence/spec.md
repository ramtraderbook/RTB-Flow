# CVD Divergence Multi-TF Confluence Specification

## Purpose

Publish two pre-aggregated, non-TF-suffixed scalar booleans —
`cvd_divergence_bullish_confluence` and `cvd_divergence_bearish_confluence` — derived
purely from the already-published per-TF `cvd_divergence_{tf}` (regular) and
`cvd_divergence_hidden_{tf}` (hidden) keys across `[15m, 1h, 4h]`. Lets a single YAML
condition express "divergence agrees across timeframes" instead of hand-wiring
multiple per-TF conditions. Aggregation-only: does NOT modify per-TF divergence
detection (that logic is owned by the `cvd-hidden-divergence` capability, shipped).

## Requirements

### Requirement: Boolean confluence, never tri-state

`cvd_divergence_bullish_confluence` and `cvd_divergence_bearish_confluence` MUST be
plain booleans, defaulting to `False`. They MUST NOT return `None`. Rationale: the
per-TF keys already return `None` for two indistinguishable reasons — warmup (fewer
than 10 closed bars) and "no divergence present" — so a per-TF `None` cannot be
reinterpreted at the confluence layer as "unknown". `False` is always the honest
statement "fewer than 2 of the 3 TFs currently agree," and that statement is valid
whether the cause is warmup, absence of divergence, or genuine disagreement.

#### Scenario: All three TFs are None (warmup or no divergence) yields False, not None

- GIVEN `cvd_divergence_15m`, `cvd_divergence_1h`, `cvd_divergence_4h` are all `None`
- AND their `_hidden_{tf}` counterparts are all `None`
- WHEN confluence is computed
- THEN `cvd_divergence_bullish_confluence == False`
- AND `cvd_divergence_bearish_confluence == False`
- AND neither key is ever `None`

### Requirement: Bullish confluence counts TFs, not signals

`cvd_divergence_bullish_confluence` MUST be `True` iff, across `[15m, 1h, 4h]`, at
least 2 distinct timeframes each satisfy `cvd_divergence_{tf} == "BULLISH"` OR
`cvd_divergence_hidden_{tf} == "BULLISH"`. A timeframe where BOTH its regular and
hidden divergence are `"BULLISH"` MUST count as exactly ONE matching timeframe
(OR, not additive/double-counted).

#### Scenario: Two TFs bullish via different sources reaches threshold

- GIVEN `cvd_divergence_15m == "BULLISH"` and `cvd_divergence_hidden_1h == "BULLISH"`
- AND `cvd_divergence_4h` and `cvd_divergence_hidden_4h` are both not `"BULLISH"`
- WHEN confluence is computed
- THEN `cvd_divergence_bullish_confluence == True`

#### Scenario: Only one TF bullish falls short of threshold

- GIVEN only `cvd_divergence_15m == "BULLISH"` and every other regular/hidden key
  across `[15m, 1h, 4h]` is not `"BULLISH"`
- WHEN confluence is computed
- THEN `cvd_divergence_bullish_confluence == False`

#### Scenario: One TF with both regular and hidden bullish still counts as one

- GIVEN `cvd_divergence_15m == "BULLISH"` AND `cvd_divergence_hidden_15m == "BULLISH"`
- AND `cvd_divergence_1h`, `cvd_divergence_hidden_1h`, `cvd_divergence_4h`,
  `cvd_divergence_hidden_4h` are all not `"BULLISH"`
- WHEN confluence is computed
- THEN `cvd_divergence_bullish_confluence == False` (only 1 distinct TF matched)

### Requirement: Bearish confluence mirrors bullish exactly

`cvd_divergence_bearish_confluence` MUST apply the identical counting rule as
bullish confluence, substituting `"BEARISH"` for `"BULLISH"` in every source read.

#### Scenario: Two TFs bearish reaches threshold

- GIVEN `cvd_divergence_hidden_1h == "BEARISH"` and `cvd_divergence_4h == "BEARISH"`
- AND `cvd_divergence_15m` and `cvd_divergence_hidden_15m` are not `"BEARISH"`
- WHEN confluence is computed
- THEN `cvd_divergence_bearish_confluence == True`

### Requirement: Bullish and bearish confluence are NOT mutually exclusive

Because regular divergence (min-pivots) and hidden divergence (max-pivots) are
computed independently per TF, a single timeframe MAY show
`cvd_divergence_{tf} == "BULLISH"` AND `cvd_divergence_hidden_{tf} == "BEARISH"`
simultaneously. Consequently `cvd_divergence_bullish_confluence` and
`cvd_divergence_bearish_confluence` MUST NOT be assumed to be an XOR pair — both MAY
be `True` at the same time when at least 2 of the 3 TFs are each in this
regular/hidden-conflicted state. Strategy authors MUST NOT gate logic on the
assumption that only one of the two confluence keys can be `True` per cycle.

#### Scenario: Both confluence keys True when regular and hidden conflict across TFs

- GIVEN `cvd_divergence_15m == "BULLISH"` and `cvd_divergence_1h == "BULLISH"`
- AND `cvd_divergence_hidden_15m == "BEARISH"` and `cvd_divergence_hidden_1h == "BEARISH"`
- WHEN confluence is computed
- THEN `cvd_divergence_bullish_confluence == True`
- AND `cvd_divergence_bearish_confluence == True`

### Requirement: Deterministic, sim-time-only computation over each TF's last-closed value

Both confluence keys MUST be pure functions of the per-TF divergence values already
published in the registry — no new timers, no wall-clock reads. Computation MUST NOT
introduce `time.monotonic()`, `datetime.now()`, or any wall-clock read, and MUST NOT
alter existing `cvd_divergence_{tf}` / `cvd_divergence_hidden_{tf}` values or their
publication timing. Only ONE of the three TFs closes a bar per evaluation cycle (see
`design.md`), so the confluence read reflects each TF's most-recently-CLOSED
divergence value — for the TF that just closed this cycle, that value is fresh; for
the other two TFs, it is whatever they last published, which may be from a PRIOR
cycle. This is a deterministic, sim-time-driven read of already-published state (never
a wall-clock leak, never re-derived outside the registry), but it does NOT guarantee
fresh-per-tick agreement across all 3 TFs simultaneously. Staleness class of the
confluence output = "the last of the 3 TFs to close" (standard per-bar snapshot
semantics), matching the precedent cross-TF/cross-key registry read (`level_rejection`).

#### Scenario: Identical replay produces bit-exact confluence output

- GIVEN the same aggTrades/bar sequence replayed twice through the backtest engine
- WHEN both confluence keys are compared across both runs, per cycle
- THEN both values are bit-exact identical between runs

#### Scenario: Confluence reflects each TF's last-closed value, not a fresh read of all three every tick

- GIVEN a cycle where TF `t` closes and its per-TF divergence value changes
- AND the other two TFs have not closed on this tick
- WHEN confluence is recomputed in the same cycle as `t`'s close
- THEN it combines `t`'s newly-closed value with the OTHER TFs' most recently
  published values (which may predate this cycle)
- AND it never uses a value from BEFORE that value was actually published to the
  registry, and never recomputes a TF's divergence outside the registry read

### Requirement: Cross-engine parity

Both the Legacy engine (`backend/indicators/orderflow/cvd.py` +
`backend/indicators/orderflow/module.py`) and the canonical Nautilus engine
(`backend_nautilus/indicators/orderflow/cvd.py` + `cvd_actor.py`) MUST publish
`cvd_divergence_bullish_confluence` and `cvd_divergence_bearish_confluence` as flat,
non-TF-suffixed scalar registry keys with equal values for equal per-TF inputs. No
new snapshot struct field is required since both keys are plain scalars, not part of
`CVDSnapshot`.

#### Scenario: Cross-engine parity on identical replay input

- GIVEN the same aggTrades/bar sequence replayed through both the Legacy and
  Nautilus CVD paths
- WHEN both engines' registries are inspected after the same cycle
- THEN `cvd_divergence_bullish_confluence` and `cvd_divergence_bearish_confluence`
  are equal across both engines

### Requirement: Per-TF divergence detection is out of scope

This capability MUST NOT modify the detection logic, warmup contract, `_strength`,
or `_bars_ago` semantics of `cvd_divergence_{tf}` or `cvd_divergence_hidden_{tf}`
(owned by the `cvd-hidden-divergence` capability). It only reads their published
values.

#### Scenario: Per-TF keys unchanged after confluence is added

- GIVEN `get_all_indicators("{tf}")` now also triggers confluence computation
- WHEN the full indicator dict is returned
- THEN `cvd_divergence_{tf}`, `cvd_divergence_hidden_{tf}`, and their `_strength`
  / `_bars_ago` fields are present and unchanged in value and type
