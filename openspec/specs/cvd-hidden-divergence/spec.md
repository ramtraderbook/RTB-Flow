# CVD Hidden Divergence Specification

## Purpose

Publish CVD **hidden divergence** (trend-continuation) as flat registry keys, published
alongside — and independent of — the existing REGULAR CVD divergence (reversal). REGULAR
fires on price LL + CVD HL (bullish reversal) or price HH + CVD LH (bearish reversal).
HIDDEN fires on the mirrored pivot pattern: price HL + CVD LL (bullish continuation) or
price LH + CVD HH (bearish continuation). Both engines (`backend/` Legacy, `backend_nautilus/`
canonical) publish identical keys, sim-time only, warmup-safe.

## Requirements

### Requirement: Hidden bullish divergence detection

The system MUST report `cvd_divergence_hidden_{tf}` = `"BULLISH"` when, over the same
lookback window used by regular divergence (last 10 closed bars of `{tf}`), the two most
recent price local minima form a **Higher Low** (`prices[i2] > prices[i1]`) while the CVD
value at those same bar indices forms a **Lower Low** (`cvds[i2] < cvds[i1]`), using local
minima found by the shared `_find_pivots()` helper (mirrors `check_divergence`'s min-pivot
scan: `prices[i] < prices[i-1] and prices[i] < prices[i+1]`).

#### Scenario: Price Higher Low with CVD Lower Low fires bullish hidden divergence

- GIVEN 10 closed bars for timeframe `1h` with two local price minima at indices `i1 < i2`
- AND `prices[i2] > prices[i1]` (price made a Higher Low)
- AND `cvds[i2] < cvds[i1]` (CVD made a Lower Low)
- WHEN `get_all_indicators("1h")` is computed
- THEN `cvd_divergence_hidden_1h == "BULLISH"`

#### Scenario: Price Lower Low (not Higher Low) does not fire hidden bullish

- GIVEN 10 closed bars with two local price minima at `i1 < i2`
- AND `prices[i2] <= prices[i1]` (price did NOT make a Higher Low)
- WHEN the indicator is computed
- THEN `cvd_divergence_hidden_{tf}` from the min-pivot branch is not `"BULLISH"`

### Requirement: Hidden bearish divergence detection

The system MUST report `cvd_divergence_hidden_{tf}` = `"BEARISH"` when the two most recent
price local maxima (found via `_find_pivots()`, mirroring `check_divergence`'s max-pivot
scan) form a **Lower High** (`prices[i2] < prices[i1]`) while CVD at those indices forms a
**Higher High** (`cvds[i2] > cvds[i1]`), and no bullish hidden divergence was already found
(checked in the same precedence order as regular: min-pivot branch first, max-pivot branch
only if `divergence is None`).

#### Scenario: Price Lower High with CVD Higher High fires bearish hidden divergence

- GIVEN 10 closed bars for timeframe `4h` with two local price maxima at indices `i1 < i2`
- AND `prices[i2] < prices[i1]` (price made a Lower High)
- AND `cvds[i2] > cvds[i1]` (CVD made a Higher High)
- AND no hidden bullish divergence was found from the min-pivot branch
- WHEN `get_all_indicators("4h")` is computed
- THEN `cvd_divergence_hidden_4h == "BEARISH"`

### Requirement: Hidden divergence is the mirror of regular, not its negation

Regular divergence detects REVERSAL patterns (price LL + CVD HL → bullish; price HH + CVD
LH → bearish). Hidden divergence MUST detect the distinct CONTINUATION patterns (price HL +
CVD LL → bullish; price LH + CVD HH → bearish) using the same pivot indices as regular would
scan, not an inverted regular condition.

#### Scenario: Same bar window can independently satisfy regular and hidden checks

- GIVEN a 10-bar window where the min-pivot pair satisfies price HL + CVD LL
- WHEN both `check_divergence()` and `check_divergence_hidden()` are evaluated on the same
  window
- THEN `cvd_divergence_{tf}` MAY be `None` (its LL+HL condition is not met)
- AND `cvd_divergence_hidden_{tf}` MAY independently be `"BULLISH"`

### Requirement: Strength and bars_ago mirror regular semantics exactly

`cvd_divergence_hidden_{tf}_strength` MUST be `"STRONG"` when `bars_ago <= 2` and `"WEAK"`
otherwise, evaluated only when a hidden divergence direction was found; `None` when no
hidden divergence was found. `cvd_divergence_hidden_{tf}_bars_ago` MUST equal
`len(last_10) - 1 - i2` (bars since the second pivot) when a hidden divergence was found,
and MUST default to `0` (not `None`) when no hidden divergence was found — identical
sentinel convention to regular's `bars_ago`.

#### Scenario: Recent hidden divergence pivot is STRONG

- GIVEN a hidden divergence direction found with `bars_ago == 1`
- WHEN `_strength` is computed
- THEN `cvd_divergence_hidden_{tf}_strength == "STRONG"`

#### Scenario: Older hidden divergence pivot is WEAK

- GIVEN a hidden divergence direction found with `bars_ago == 5`
- WHEN `_strength` is computed
- THEN `cvd_divergence_hidden_{tf}_strength == "WEAK"`

#### Scenario: No hidden divergence found defaults bars_ago to zero

- GIVEN no hidden divergence direction was found in the current window
- WHEN `get_all_indicators("{tf}")` is computed
- THEN `cvd_divergence_hidden_{tf}_bars_ago == 0`
- AND `cvd_divergence_hidden_{tf}_strength is None`

### Requirement: Warmup and insufficient-pivot contract

`cvd_divergence_hidden_{tf}` and `_strength` MUST be `None` — never `0.0` and never a bogus
`"BULLISH"`/`"BEARISH"` value — whenever fewer than 10 closed bars exist for `{tf}` (same
guard as regular) or when the relevant pivot list (`min_indices` for bullish,
`max_indices` for bearish) has fewer than 2 entries.

#### Scenario: Fewer than 10 closed bars yields None

- GIVEN fewer than 10 closed bars exist for timeframe `5m`
- WHEN `get_all_indicators("5m")` is computed
- THEN `cvd_divergence_hidden_5m is None`
- AND `cvd_divergence_hidden_5m_strength is None`
- AND `cvd_divergence_hidden_5m_bars_ago == 0`

#### Scenario: Fewer than 2 local minima and fewer than 2 local maxima yields None

- GIVEN 10 closed bars exist but the price series has fewer than 2 local minima AND fewer
  than 2 local maxima
- WHEN the indicator is computed
- THEN `cvd_divergence_hidden_{tf} is None`

### Requirement: Regular divergence outputs remain byte-for-byte unchanged

Extracting the shared pivot-scan into `_find_pivots(prices) -> (min_indices, max_indices)`,
reused by both `check_divergence()` (regular) and `check_divergence_hidden()`, MUST NOT
alter any value regular divergence returns or publishes. `check_divergence()`'s public
return shape (`{"divergence", "bars_ago", "strength"}`) and its `cvd_divergence_{tf}` /
`_bars_ago` / `_strength` published keys MUST be identical before and after this change,
for the same input bar history.

#### Scenario: Regular divergence regression — identical output before/after refactor

- GIVEN a fixed bar history fixture with a known regular BULLISH divergence
- WHEN `check_divergence("{tf}")` is called after the `_find_pivots()` refactor
- THEN the returned `divergence`, `bars_ago`, and `strength` values are identical to the
  pre-refactor values for the same fixture

#### Scenario: Regular publish keys unaffected by hidden keys' presence

- GIVEN `get_all_indicators("{tf}")` now also computes hidden divergence
- WHEN the full indicator dict is returned
- THEN `cvd_divergence_{tf}`, `cvd_divergence_{tf}_bars_ago`, and
  `cvd_divergence_{tf}_strength` are present and unchanged in value and type

### Requirement: Publication scope mirrors regular's timeframe coverage

`cvd_divergence_hidden_{tf}`, `_strength`, and `_bars_ago` MUST be published for every
timeframe `cvd_divergence_{tf}` is published for (`5m`, `15m`, `1h`, `4h`, `1D` — the CVD
module's `TIMEFRAMES`). Catalog exposure in the Generator MAY be scoped to a TF subset if
needed to respect the 400-line review budget, but the underlying registry keys MUST cover
the full set.

#### Scenario: All CVD timeframes publish hidden keys

- GIVEN a warmed-up CVD calculator for all timeframes in `TIMEFRAMES`
- WHEN `get_all_indicators(tf)` is called for each `tf`
- THEN each result includes `cvd_divergence_hidden_{tf}`, `cvd_divergence_hidden_{tf}_strength`,
  and `cvd_divergence_hidden_{tf}_bars_ago`

### Requirement: Both engines publish identical hidden divergence keys

Both the Legacy engine (`backend/indicators/orderflow/cvd.py` + `module.py`) and the
canonical Nautilus engine (`backend_nautilus/indicators/orderflow/cvd.py` +
`cvd_actor.py`'s `CVDSnapshot` + `registry/adapter.py`'s `set_snapshot()`) MUST publish the
same flat keys (`cvd_divergence_hidden_{tf}`, `_strength`, `_bars_ago`) with equal values
for equal input trade/bar sequences. On the Nautilus side, `CVDSnapshot` MUST carry the 3
hidden fields end-to-end from `cvd_actor.on_bar` through `registry/adapter.set_snapshot()`
so the keys reach the flat registry — a snapshot field wired in only some of the three
Nautilus files MUST be treated as a defect, not a partial pass.

#### Scenario: Cross-engine parity on identical replay input

- GIVEN the same aggTrades/bar sequence replayed through both the Legacy and Nautilus CVD
  paths
- WHEN each engine's `get_all_indicators`/registry snapshot is inspected
- THEN `cvd_divergence_hidden_{tf}`, `_strength`, and `_bars_ago` are equal across both
  engines for every `{tf}`

#### Scenario: CVDSnapshot omission in one Nautilus file is caught

- GIVEN `CVDSnapshot` gains the 3 hidden fields but `set_snapshot()` in
  `registry/adapter.py` is not updated to forward them
- WHEN the cross-engine parity test runs
- THEN the test fails because the Nautilus flat registry is missing the hidden keys present
  in Legacy's output

### Requirement: Sim-time determinism, no wall-clock

Hidden divergence detection MUST read the same sim-time-driven, bar-close history regular
divergence reads (`_last_ts_s` / bar-close events). It MUST NOT introduce `time.monotonic()`,
`datetime.now()`, or any new timer, and MUST NOT expand the `MissingSimTimeError` surface.

#### Scenario: Identical replay produces identical hidden divergence output

- GIVEN the same aggTrades data replayed twice through the backtest engine
- WHEN hidden divergence keys are compared across both runs
- THEN all `cvd_divergence_hidden_{tf}` (+ `_strength` + `_bars_ago`) values are bit-exact
  identical between runs
