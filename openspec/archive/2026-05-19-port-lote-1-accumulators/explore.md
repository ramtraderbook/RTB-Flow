# Exploration: Lote 1 Accumulators — Port to NautilusTrader

> Backfilled from engram observation #1024 (topic: `sdd/port-lote-1-accumulators/explore`).
> Source of truth remains the engram entry; this file mirrors it for openspec hybrid storage.

## Summary Table

| Indicator | File (lines) | Dependencies | TFs | Resets | Inputs | Warmup | Effort |
|---|---|---|---|---|---|---|---|
| DeltaCalculator | orderflow/delta.py (189) | standalone | 5m/15m/1h/4h/1D | daily (session_delta only) | TradeTick | klines (taker_buy_base_vol) | S |
| AggressiveOrderTracker | orderflow/aggressive.py (524) | standalone | 5m/15m/1h (snapshot TFs only) | none | TradeTick | none (rolling windows only) | M |
| VolumeAnalyzer | general/volume_analyzer.py (458) | standalone | 5m/15m/1h/4h/1D | none | Bar close (total vol) | klines (volume) | M |
| TradeActivityAnalyzer | general/trade_activity.py (404) | soft dep on VolumeAnalyzer (vol_percentile) | 5m/15m/1h/4h/1D | none | Bar close (trade_count) | klines (num_trades) | M |
| NetPositionTracker | general/net_positions.py (296) | BinanceRESTClient (async polling) | none (time-based: 5m/1h) | none | REST API (polling) | REST seed | L / DEFER |

## Per-Indicator Brief

### 1. DeltaCalculator (S)
- Standalone. Imports only `backend.config.TIMEFRAMES, DELTA_ACCUM_BARS_BY_TF, DELTA_ACCUM_LABEL_BY_TF`.
- ~14 keys × 5 TFs = 70 keys: `delta_{tf}`, `delta_current_{tf}`, `delta_buy_volume_{tf}`, `delta_sell_volume_{tf}`, `delta_ratio_{tf}`, `delta_dominance_{tf}`, `delta_strength_{tf}`, `delta_history_{tf}`, `delta_accum_24bars_{tf}`, `delta_accum_24bars_{tf}_n`, `delta_ratio_24bars_{tf}`, `delta_accum_window_{tf}`, `delta_accum_horizon_{tf}`.
- State: `_current{tf}` (resets on close_period), `_history{tf}` deque, `_session_delta` (only field reset daily).
- Inputs: TradeTick + klines warmup (same parquet path as CVD).
- Tricky: `delta_ratio_{tf}` can be None; `delta_history_{tf}` is a large list payload.
- No wall-clock leak.

### 2. AggressiveOrderTracker (M)
- Standalone. ~14 top-level keys + nested rolling/percentile dicts for 5m/15m/1h.
- State: 4 pre-categorized deques, 12 rolling-window deques + counters, snapshot history per snapshot TF (5m/15m/1h), bisect-sorted cache rebuilt on each snapshot, `_rolling_cache` cleared each `add_trade`.
- Inputs: TradeTick only; snapshots driven from `on_bar` for 5m/15m/1h.
- **CRITICAL: wall-clock fallbacks.** 4 methods default to `time.time()` when `now_ts_s=None`. Actor MUST pass sim-time (`tick.ts_event / 1e9`) on every call. This is the dominant fidelity risk for Lote 1.
- No warmup (rolling windows only).
- `aggressive_recent_list` is a 100-dict payload — consider trimming in RegistryAdapter.

### 3. VolumeAnalyzer (M)
- Standalone. ~11 keys × 5 TFs = 55 keys.
- State: `_history{tf}` deque (LOOKBACK up to 1440 bars for 15m), `_current{tf}` in-progress accumulator, `_seeded{tf}`.
- Inputs: bar `volume` from `on_bar` (or accumulated from trades). Warmup via klines parquet (resample 1m → target TF).
- Tricky: stats (zscore, percentile) need MIN_ENTRIES bars before publishing; until then keys are None — by design.
- `sorted(window)` per bar close is O(N log N) — acceptable.
- No wall-clock usage.

### 4. TradeActivityAnalyzer (M)
- Soft dep on VolumeAnalyzer (`update_bar(tf, trade_count, volume_percentile)` — optional percentile). With None → `trades_{tf}_vol_divergence` is None.
- ~9 keys × 5 TFs = 45 keys.
- State: `_buffers{tf}._TradeBuffer(history deque, current_count int)`, `_seeded{tf}`.
- Inputs: Bar close (count of trades within bar) + optional volume_percentile. Actor must count trades per TF.
- Warmup: klines `num_trades` (resampled).
- Clean; no wall-clock.

### 5. NetPositionTracker (L — DEFER)
- Hard dep on `BinanceRESTClient` async polling. ~7 keys, no TF suffix (time-based).
- Wall-clock leak in `poll()`.
- **No backtest equivalent.** Requires either pre-downloaded ratio parquet replay or a separate live-only DataProvider. Out of scope for Lote 1.

## Dependency Graph

```
TradeTick
├── DeltaCalculator        (standalone, klines warmup)
├── AggressiveOrderTracker (standalone, no warmup, WALL-CLOCK discipline)
└── VolumeAnalyzer         (bar-close driven)
    └── TradeActivityAnalyzer (soft dep: volume_percentile)

REST API
└── NetPositionTracker     (DEFER — incompatible with backtest)
```

## Recommended Port Order Within Lote 1

1. DeltaCalculator (S) — CVD-class effort; proves Actor template reuse.
2. VolumeAnalyzer (M) — must land before TradeActivity for full output.
3. TradeActivityAnalyzer (M) — depends on VolumeAnalyzer percentile.
4. AggressiveOrderTracker (M) — wall-clock discipline, do last.

## Red Flags

1. **NetPositionTracker DEFER** — REST polling, no backtest replay path. Lote 2+.
2. **AggressiveOrderTracker wall-clock leak** — Actor must always pass `now_ts_s`.
3. **`delta_history_{tf}` payload size** — large list per TF; evaluate RegistryAdapter handling.
4. **VolumeAnalyzer lookbacks** — up to 1440 bars; profile but not a blocker.
5. **vol_divergence coupling** — co-locating VolumeAnalyzer + TradeActivity in one Actor avoids inter-actor coupling. (Decision in proposal.md: **combined GeneralAccumulatorsActor**.)

## Effort Breakdown

- DeltaCalculator: ~2–3h
- AggressiveOrderTracker: ~4–5h
- VolumeAnalyzer: ~3–4h
- TradeActivityAnalyzer: ~3–4h

**Total: ~12–16h** (excludes deferred NetPositionTracker).
