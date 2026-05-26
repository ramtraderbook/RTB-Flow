# Spec: port-lote-2-bars-and-oi

## Purpose

Port three indicators from master `backend/indicators/general/` to NautilusTrader Actors in
`backend_nautilus/indicators/general/`:
- `OHLCVActor` (from `ohlcv.py`) — tick-driven OHLCV bars per timeframe
- `BarStatsActor` (from `bar_stats.py`) — per-bar statistics with OI injection
- `OITrackerActor` (from `open_interest.py`) — OI tracking from parquet history

Plus a shared helper:
- `OILookup` — bit-exact replica of replay.py's `oi_lookup` construction and `_get_oi_for_period` lookup

All new specs (no existing spec to delta against).

---

## Actors Summary

| Actor | Source | Keys published | Warmup |
|---|---|---|---|
| OHLCVActor | ohlcv.py (OHLCVCalculator) | 6 × 5 TFs = 30 | none (pure tick) |
| BarStatsActor | bar_stats.py (BarStatsCalculator) | 9 × 5 TFs = 45 | none (pure tick + OILookup) |
| OITrackerActor | open_interest.py (OITracker) | 12 flat keys | oi_history parquet (via OILookup) |

---

## OILookup Helper

### FR-OI-L-1 Map Construction

OILookup MUST build `{int(row.timestamp): float(row.sum_open_interest)}` by reading all
`*.parquet` files under `oi_history/` sorted lexicographically, iterating `itertuples(index=False)`,
identically to `replay.py` lines 731-739.

Required invariant: `OILookup(data_dir).map == oi_lookup` where `oi_lookup` is the dict built
by the same replay.py code path over the same parquet files.

### FR-OI-L-2 5-Minute Snapping Lookup

`OILookup.get(period_start_ms: int) -> float` MUST compute:

```
snap_ms = (period_start_ms // 300_000) * 300_000
return map.get(snap_ms, 0.0)
```

This is byte-exact with `replay.py::_get_oi_for_period` (lines 1391-1392).

### FR-OI-L-3 Empty / Missing Data

If no parquet files exist or `oi_history/` directory is absent, map is `{}` and all lookups
return `0.0`.

---

## Requirements — OHLCVActor

### FR-OH-1 Tick Accumulation

OHLCVActor MUST call `OHLCVCalculator.update(trade)` on every `on_trade_tick`, where:
- `trade["timestamp"]` = `tick.ts_event` (integer ms)
- `trade["price"]` = `float(tick.price)`
- `trade["quantity"]` = `float(tick.size)`

### FR-OH-2 Bar Tracking per Timeframe

For each of the 5 timeframes (`5m`, `15m`, `1h`, `4h`, `1D`), `_period_start_ms(ts_ms, duration_s)` =
`(ts_ms // 1000 // duration_s) * duration_s * 1000`.

When `period_start_ms` advances (new bar detected mid-tick-stream), the closed bar's dict is
appended to `_history[tf]` (deque maxlen=100) and a fresh `_Bar` is opened.

### FR-OH-3 Published Keys

After every `on_trade_tick`, OHLCVActor MUST publish via RegistryAdapter AND `publish_data`
the following keys **for all 5 TFs** (30 total):

| Key pattern | Type | Notes |
|---|---|---|
| `ohlcv_{tf}_open` | float | current bar open price |
| `ohlcv_{tf}_high` | float | current bar high price |
| `ohlcv_{tf}_low` | float | current bar low price |
| `ohlcv_{tf}_close` | float | current bar close price (last trade) |
| `ohlcv_{tf}_volume` | float | `round(volume, 4)` |
| `ohlcv_{tf}_current` | dict | full `_Bar.to_dict()` |

Where `{tf}` ∈ `{"5m", "15m", "1h", "4h", "1D"}`.

### FR-OH-4 Bar History Access

`OHLCVActor` MUST expose `get_history(tf) -> list[dict]` proxying `OHLCVCalculator.get_history(tf)`.
`on_period_close(tf) -> dict | None` MUST return the last closed bar dict (or None if no bars yet).

### FR-OH-5 First Tick Initialization

The first tick initializes the bar for all 5 TFs simultaneously. Before any tick, all bars are None.
After the first tick, all 5 TF bars are initialized (open=high=low=close=price, volume=qty, trade_count=1).

---

## Requirements — BarStatsActor

### FR-BS-1 Tick Accumulation

BarStatsActor MUST call `BarStatsCalculator.update_trade(trade)` on every `on_trade_tick`, where:
- `trade["timestamp"]` = `tick.ts_event` (integer ms)
- `trade["price"]` = `float(tick.price)`
- `trade["quantity"]` = `float(tick.size)`
- `trade["is_buyer_maker"]` = `tick.aggressor_side == AggressorSide.SELLER`

### FR-BS-2 OI Injection Ordering (FIDELITY CRITICAL)

When a bar closes (new `period_start_ms` detected for any TF), BarStatsActor MUST call
`BarStatsCalculator.update_oi(oi)` BEFORE finalizing the closed bar's `oi_change`.

Mechanism: for each tick, OILookup.get(period_start_ms) is called. If the returned OI value
differs from `_last_oi`, `update_oi()` is called first. Then `update_trade()` runs bar-close
detection and uses `_last_oi` for `oi_change`.

Invariant: `oi_change` for a closed bar = `oi_at_new_period_start - oi_at_old_period_start`,
exactly matching the master `BarStatsCalculator` behavior when fed OI at the same cadence.

### FR-BS-3 Published Keys

After every `on_trade_tick`, BarStatsActor MUST publish the following keys **for all 5 TFs**
(9 × 5 = 45 total) via RegistryAdapter AND `publish_data`:

| Key pattern | Type | Notes |
|---|---|---|
| `bar_stats_{tf}_current` | dict | `_BarAccumulator.to_dict()` (no oi_change arg) |
| `bar_stats_{tf}_last` | dict | last closed bar's full dict (empty `{}` if none) |
| `bar_stats_{tf}_avg_volume` | float | `round(avg_vol, 4)` |
| `bar_stats_{tf}_avg_delta` | float | `round(avg_delta, 4)` |
| `bar_stats_{tf}_avg_oi_change` | float\|None | `round(avg_oi_change, 4)` or None |
| `bar_stats_{tf}_volume_stddev` | float\|None | `round(vol_std, 4)` or None if < MIN_STDDEV |
| `bar_stats_{tf}_delta_stddev` | float\|None | `round(delta_std, 4)` or None if < MIN_STDDEV |
| `bar_stats_{tf}_vol_vs_avg_pct` | float\|None | None if < MIN_STDDEV[tf] bars in window |
| `bar_stats_{tf}_delta_vs_avg_pct` | float\|None | None if avg_delta == 0 or < MIN_STDDEV[tf] |

Lookback constants (MUST match source exactly):

| TF | LOOKBACK | MAXLEN | MIN_STDDEV |
|---|---|---|---|
| 5m | 288 | 300 | 144 |
| 15m | 96 | 100 | 48 |
| 1h | 24 | 30 | 12 |
| 4h | 6 | 10 | 3 |
| 1D | 14 | 20 | 7 |

### FR-BS-4 Window Cache Invalidation

Window stats (`avg_volume`, `avg_delta`, `avg_oi_change`, `volume_stddev`, `delta_stddev`,
`last_bar`, `has_min_entries`) MUST only be recomputed at bar close (`_cache_dirty[tf] = True`),
NOT on every tick. The hot path per-tick is O(1).

### FR-BS-5 oi_change None Propagation

If `_oi_updated[tf]` is False at bar close (no OI injected during that bar's lifetime),
`oi_change` for the closed bar MUST be `None`. This flows into `avg_oi_change` as missing
(excluded from average, per `oi_vals_valid` filter in `_recompute_window_stats`).

### FR-BS-6 `_stddev` Implementation

Sample stddev: `sqrt(sum((v - mean)^2 for v in values) / (n - 1))`. Returns `0.0` if `n < 2`.
MUST match `bar_stats.py::_stddev` exactly.

---

## Requirements — OITrackerActor

### FR-OI-1 OI Seeding from Parquet

`OITrackerActor.on_start()` MUST load OI history from `oi_history/` parquet files via `OILookup`
and pre-fill the three deques to match what the old backtester produces for the same data.

Pre-fill rules (derived from `OITracker.seed_from_history` shape, but using parquet directly):
- `_history_week` (deque maxlen=336): all OI float values from parquet, sorted ascending by timestamp
- `_history_long` (deque maxlen=48): last 48 entries from parquet, as `{"oi_current": round(oi, 4), "timestamp": ts_ms}`
- `_history_short` (deque maxlen=30): last 6 entries (5-min granularity entries) from parquet, as `{"oi_current": round(oi, 4), "timestamp": ts_ms}`
- `_last_long_sample_ts_ms` = timestamp of last entry in `_history_long`
- `_last_week_feed_ts_ms` = same as `_last_long_sample_ts_ms`

### FR-OI-2 OI Update on 5-Minute Boundary

On each `on_trade_tick`, OITrackerActor MUST:
1. Compute `period_start_ms = (ts_ms // 300_000) * 300_000`
2. Look up `oi = OILookup.get(period_start_ms)`
3. If `period_start_ms != _last_period_start_ms` (new 5m period), push new snapshot to
   `_history_short` and conditionally to `_history_long` (every 30min) and `_history_week`

### FR-OI-3 Published Keys (12 flat)

OITrackerActor MUST publish all 12 keys from `OITracker.poll()` return dict via RegistryAdapter
AND `publish_data` on each OI update:

| Key | Type | Notes |
|---|---|---|
| `oi_current` | float | `round(new_oi, 4)` |
| `oi_trend_1h` | str | `"rising"` / `"falling"` / `"flat"` |
| `oi_trend_4h` | str | `"rising"` / `"falling"` / `"flat"` |
| `oi_change_1h_pct` | float\|None | vs entry ~1h ago in `_history_long`; None if not found |
| `oi_change_4h_pct` | float\|None | vs entry ~4h ago; None if not found |
| `oi_change_day_pct` | float\|None | vs entry ~24h ago; None if not found |
| `oi_high_24h` | float | `round(max(_history_long OI values), 4)` |
| `oi_low_24h` | float | `round(min(_history_long OI values), 4)` |
| `oi_percentile_24h` | float | 0-100, 50.0 if range==0 |
| `oi_percentile_week` | float\|None | None if `len(_history_week) < 10` |
| `oi_divergence` | dict | `{type, signal, oi_change_pct, price_change_pct}` |
| `oi_flush` | dict | `{detected, magnitude_pct, direction, window_minutes}` |

Tolerance constants for timestamp lookup (MUST match source):
- 1h tolerance: 45 × 60 × 1000 ms
- 4h tolerance: 90 × 60 × 1000 ms
- day tolerance: 2 × 1800 × 1000 ms

### FR-OI-4 Divergence and Flush Sub-structures

`oi_divergence` sub-dict MUST use exact thresholds from source:
- OI threshold: ±0.3% (`_DIVERGENCE_OI_THRESHOLD_PCT`)
- Price threshold: ±0.15% (`_DIVERGENCE_PRICE_THRESHOLD_PCT`)

`oi_flush` sub-dict MUST use:
- Drop threshold: > 1.5% (`_FLUSH_DROP_THRESHOLD_PCT`)
- Window: ≤ 5 minutes (`_FLUSH_WINDOW_MINUTES`)

### FR-OI-5 Trend Computation

`_calc_trend` MUST use linear regression slope normalized as `slope / y_mean * 100`:
- `> 0.05%` → `"rising"`
- `< -0.05%` → `"falling"`
- else → `"flat"`
- Returns `"flat"` if `n < 3` (short) or `n < 4` (long).

---

## Non-Functional Requirements

| ID | Requirement |
|---|---|
| NFR-1 | OHLCVActor: byte-exact on synthetic `_gen_trades(5000, seed=1337)` vs master OHLCVCalculator (all 30 keys, every tick) |
| NFR-2 | OHLCVActor: real-day parity max abs diff < 1e-9 on any date with aggTrades data |
| NFR-3 | BarStatsActor: byte-exact on synthetic `_gen_trades(5000, seed=1337)` vs master BarStatsCalculator with same OI injection sequence (all 45 keys, every tick post-warmup) |
| NFR-4 | BarStatsActor: real-day parity max abs diff < 1e-9; for `avg_oi_change` only on dates >= 2026-02-13 |
| NFR-5 | OITrackerActor: `_history_long`, `_history_short`, `_history_week` contents equal master at same ts on any date in [2026-02-13, 2026-03-10] |
| NFR-6 | OILookup map equality: `OILookup(data_dir).map == replay_oi_lookup` (exact dict equality, no float tolerance) |
| NFR-7 | Zero changes to `backend/` in master worktree |
| NFR-8 | Single-Actor 1-day backtest < 5s wall-time per Actor |
| NFR-9 | BarStatsActor MUST NOT call `time.time()`, `datetime.now()`, or any wall-clock function |

---

## Test Scenarios

### OHLCV Scenarios

**SCEN-OH-1: Synthetic byte-exact**
```
Given: _gen_trades(5000, seed=1337) fed tick-by-tick
When: each tick processed by OHLCVActor and master OHLCVCalculator
Then: for every tick and every TF, all 6 keys match exactly (float equality, no tolerance)
```

**SCEN-OH-2: Real-day parity**
```
Given: any date with aggTrades parquet (e.g., 2026-03-10)
When: full day replayed through both Actor and master
Then: max(|actor_value - master_value|) < 1e-9 for all numeric keys across all TFs
```

**SCEN-OH-3: Bar boundary**
```
Given: trade at ts=T, then trade at ts=T + 300_001ms (5m boundary crossed)
When: both trades processed
Then:
  - First trade: ohlcv_5m_open == ohlcv_5m_high == ohlcv_5m_low == ohlcv_5m_close == price_T
  - After second trade: get_history("5m") has exactly 1 closed bar; on_period_close("5m") returns that bar
  - New bar: ohlcv_5m_open == price_T2
```

**SCEN-OH-4: Zero-quantity trade**
```
Given: trade with quantity=0.0
When: processed
Then: ohlcv_{tf}_volume increases by 0.0 (trade_count still increments by 1 per source code)
```

**SCEN-OH-5: Single tick initialization**
```
Given: OHLCVActor with no prior trades
When: first tick with price=P, qty=Q
Then: all 5 TFs have open=high=low=close=P, volume=round(Q,4), trade_count=1
```

---

### BarStats Scenarios

**SCEN-BS-1: Synthetic byte-exact**
```
Given: _gen_trades(5000, seed=1337) with deterministic OI sequence fed tick-by-tick
When: each tick processed by BarStatsActor (OILookup injected) and master BarStatsCalculator (same OI calls)
Then: all 45 keys match exactly for every tick and TF (post-warmup window)
```

**SCEN-BS-2: Real-day parity (tick metrics only, any date)**
```
Given: full day aggTrades, no OI data (pre-2026-02-13 date)
When: replayed
Then: all keys EXCEPT avg_oi_change match; avg_oi_change == None in both systems
```

**SCEN-BS-3: Real-day parity with OI (date >= 2026-02-13)**
```
Given: date in [2026-02-13, 2026-03-10], aggTrades + oi_history parquet available
When: full day replayed
Then: max abs diff < 1e-9 for ALL 45 keys including avg_oi_change (non-None)
```

**SCEN-BS-4: OI injection ordering invariant**
```
Given: bar currently accumulating for TF "5m", _last_oi = X
When: tick arrives that crosses 5m boundary; new period_start_ms has OI = Y in OILookup
Then:
  - update_oi(Y) called BEFORE update_trade() processes the bar close
  - closed bar's oi_change == Y - X (not Y - old_period_oi_start from before Y was injected)
```

**SCEN-BS-5: Rolling lookback with fewer bars than LOOKBACK**
```
Given: BarStatsActor has processed only 3 bars for TF "5m" (LOOKBACK=288, MIN_STDDEV=144)
When: 4th bar closes
Then:
  - bar_stats_5m_volume_stddev == None (< MIN_STDDEV)
  - bar_stats_5m_delta_stddev == None
  - bar_stats_5m_vol_vs_avg_pct == None
  - bar_stats_5m_avg_volume == round(sum(vols[:3]) / 3, 4)  (window = all 3 bars)
```

**SCEN-BS-6: MIN_STDDEV threshold exact**
```
Given: BarStatsActor "5m" has exactly MIN_STDDEV["5m"] = 144 bars in history
When: next tick arrives (144 bars in window)
Then: bar_stats_5m_volume_stddev is not None; bar_stats_5m_vol_vs_avg_pct is not None (or None only if avg_vol==0)
```

**SCEN-BS-7: Zero trades in bar**
```
Given: a 5m period that starts immediately after a bar close with zero new trades before next bar close
When: the zero-trade period closes
Then: bar closes with buy_volume=0, sell_volume=0, delta=0, trade_count=0; no crash; oi_change set correctly
```

**SCEN-BS-8: avg_oi_change None before OI data**
```
Given: date before 2026-02-13 (no oi_history parquet), running BarStatsActor
When: bars close
Then: every closed bar has oi_change == None; avg_oi_change == None in both Actor and master
```

---

### OITracker Scenarios

**SCEN-OI-1: Deque state at known timestamp (real-day)**
```
Given: date 2026-02-13 (first day of OI data), oi_history parquet loaded
When: OITrackerActor.on_start() completes seed
Then:
  - len(_history_week) == number of parquet rows (≤ 336)
  - len(_history_long) == min(parquet rows, 48)
  - len(_history_short) == min(parquet rows, 6)  [5m-granularity entries]
  - All deques in ascending timestamp order
```

**SCEN-OI-2: Real-day OI parity**
```
Given: date in [2026-02-13, 2026-03-10], aggTrades + oi_history available
When: full day replayed through OITrackerActor
Then:
  - oi_current values match master OITracker.poll() output at matching timestamps
  - oi_trend_1h, oi_trend_4h match
  - oi_change_1h_pct, oi_change_4h_pct, oi_change_day_pct match (None where master has None)
```

**SCEN-OI-3: OI miss returns 0.0 default**
```
Given: OILookup with map = {1_000_000: 42.0}
When: OILookup.get(period_start_ms=2_000_000) called (no entry at snap_ms=2_000_000)
Then: returns 0.0 (not KeyError, not None)
```

**SCEN-OI-4: 5m snapping correctness**
```
Given: OILookup map has entry at ts=1_746_000_000_000 (which is on a 5m boundary)
When: OILookup.get(period_start_ms=1_746_000_123_456) called
Then: snap_ms = (1_746_000_123_456 // 300_000) * 300_000; returns map[snap_ms] if present else 0.0
```

**SCEN-OI-5: First bar before any OI sample**
```
Given: OITrackerActor seeded (has parquet), but first tick ts_ms < earliest OI parquet timestamp
When: first 5m period OI lookup performed
Then: OILookup returns 0.0; oi_current published as 0.0; no crash
```

**SCEN-OI-6: OILookup map exact equality vs replay.py**
```
Given: same oi_history parquet directory
When: OILookup(data_dir).map constructed AND replay.py oi_lookup constructed by same loop
Then: OILookup.map == oi_lookup  (dict equality, byte-exact, same int keys, same float values)
```

**SCEN-OI-7: oi_percentile_week None before 10 samples**
```
Given: OITrackerActor seeded with 9 rows in _history_week
When: indicators published
Then: oi_percentile_week == None
```

**SCEN-OI-8: Long-history threshold for trends**
```
Given: only 3 entries in _history_short
When: oi_trend_1h computed
Then: oi_trend_1h == "flat"  (n < 10 guard; _calc_trend also requires n >= 3 for non-flat)
```

---

## Edge Cases

| Component | Edge Case | Expected Behavior |
|---|---|---|
| OHLCVActor | First tick (all bars None) | All 5 TFs initialized simultaneously; no crash |
| OHLCVActor | bar crosses multiple TF boundaries in one tick | Each TF closes/opens independently; history updated per TF |
| BarStatsActor | `avg_delta == 0` | `delta_vs_avg_pct == None` (not division by zero) |
| BarStatsActor | `avg_vol == 0` | `vol_vs_avg_pct == None` (not division by zero) |
| BarStatsActor | sell_volume == 0 | `buy_sell_ratio == 0.0` (from source: `bsr = 0.0 if sell_vol == 0`) |
| BarStatsActor | `_oi_updated[tf] == False` at bar close | `oi_change == None` for that bar |
| BarStatsActor | OI data absent (pre-2026-02-13) | All bars `oi_change == None`; `avg_oi_change == None`; matches master |
| OITrackerActor | No parquet files | Empty deques; all lookups return 0.0; `oi_current == 0.0` |
| OITrackerActor | `_history_long` empty | `oi_high_24h == oi_low_24h == oi_current`; `oi_percentile_24h == 50.0` |
| OITrackerActor | `ts_ms - period_start_ms` not on 5m boundary | Snap floors to 5m boundary; uses closest parquet entry |
| OILookup | Timestamp not on 5m boundary | Snapping always applied; never raises KeyError |
| OILookup | Empty parquet (0 rows) | map[fname] contributes nothing; no crash |

---

## Parity Date Constraints

| Indicator | Usable Date Range | Constraint Notes |
|---|---|---|
| OHLCVActor | Any date with aggTrades parquet | Pure tick, no OI dependency |
| BarStatsActor (tick metrics) | Any date with aggTrades parquet | avg_oi_change == None before 2026-02-13 (matches master) |
| BarStatsActor (avg_oi_change) | >= 2026-02-13 | First OI parquet available 2026-02-13 |
| OITrackerActor | [2026-02-13, 2026-03-10] | OI parquet range; verify within 26-day window |
| OILookup exact equality | Any date | Map construction is deterministic from parquet files |

OI absence before 2026-02-13 produces `avg_oi_change == None` in BOTH master and Actor (by
construction: `oi_vals_valid` filter returns empty list → `avg_oi_change = None`). This is NOT
a parity failure — it is correct behavior documented here.

---

## Non-Functional Notes

- `OHLCVActor` and `BarStatsActor` independently recompute OHLC from raw ticks. There is NO
  intra-bar cross-calc coupling (BarStats does not read OHLCV output). Both use `is_buyer_maker`
  split; OHLCV does not.
- `OITrackerActor` is a standalone Actor (not BaseAccumulatorActor). Its update cadence is
  5m-period-driven, not bar-close-driven.
- Live/backtest OI transport asymmetry (REST polling in live, parquet lookup in backtest) is
  a pre-existing asymmetry in master. It is preserved in this port — NOT fixed.
- `_stddev` uses sample variance (`/ (n-1)`), returns `0.0` for `n < 2`. Any deviation from
  this (e.g., population variance) would break parity.
