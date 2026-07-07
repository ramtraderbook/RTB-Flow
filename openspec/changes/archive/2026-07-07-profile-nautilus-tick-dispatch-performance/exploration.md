# Exploration: Profile Nautilus Tick Dispatch Performance

## Executive Summary

A 50k-tick cProfile run of the canonical Nautilus `BacktestEngine.run(streaming=True)` path (strategy `05152026_diagnostic_vwap_tap_fidelity`, 2026-03-10) took **23.87s wall time**. After subtracting startup/warmup (~8.2s), the tick-dispatch replay loop consumes **~15.7s**. The replay loop is dominated by **actor `on_trade_tick` handlers** (~14.5s cumulative Python time). Signal evaluation and registry `set` overhead are negligible in comparison. The largest fidelity-safe opportunity is **memoizing `VolumeProfileCalculator.compute()`**; the next is **micro-optimizing `BarStatsCalculator.to_dict()` frequency/structure**.

---

## Method

- Temporary profiling script: `C:\Users\ramir\AppData\Local\Temp\opencode\profile_nautilus_50k.py`
- Profiler: `cProfile` + `pstats` (SortKey.TIME and SortKey.CUMULATIVE)
- Run: `.venv-nautilus/Scripts/python.exe` with `BacktestEngine`, 19 actors + strategy, 50,000 aggTrades ticks.
- Artifact outputs: `profile_50k.prof`, `profile_50k_tot.txt`, `profile_50k_cum.txt`, caller reports.

---

## 1. Wall-Time Breakdown (50k ticks)

| Phase | Cumulative Time | Notes |
|-------|----------------|-------|
| **Total** | **23.87s** | 42.2M function calls |
| Nautilus kernel startup (`kernel.start`) | ~8.19s | Includes all 19 actor `on_start()` + kline seeding + `_resample_klines` |
| Parquet I/O (`read_parquet` / `read_table`) | ~2.10s | Warmup-only (940 parquet reads) |
| `_resample_klines` (shared helper) | ~3.32s | 15 calls — all warmup |
| **Replay loop (estimated)** | **~15.7s** | Remainder after startup |

**Key insight:** Startup/warmup still eats ~35% of total wall time even after the previous I/O/warmup optimizations. The replay loop itself is the remaining ~65%.

---

## 2. Actor/Function Hotspots (Tick Dispatch)

### Top Cumulative Time in Replay Loop

| Function | ncalls | tottime | cumtime | % of replay loop |
|----------|--------|---------|---------|------------------|
| `bar_stats_actor.on_trade_tick` | 50,000 | 0.856 | **3.789** | ~24% |
| `volume_profile_actor.on_trade_tick` | 50,000 | 0.139 | **3.618** | ~23% |
| `price_levels_actor.on_trade_tick` | 50,000 | 0.410 | **2.065** | ~13% |
| `ohlcv_actor.on_trade_tick` | 50,000 | 0.567 | **1.820** | ~12% |
| `vwap_multiperiod_actor.on_trade_tick` | 50,000 | 0.123 | **1.028** | ~7% |
| `vwap_actor.on_trade_tick` | 50,000 | 0.095 | **0.626** | ~4% |
| `footprint_actor.on_trade_tick` | 50,000 | 0.106 | **0.569** | ~4% |
| `sweep_actor.on_trade_tick` | 50,000 | 0.090 | **0.626** | ~4% |
| `cvd_actor.on_trade_tick` | 50,000 | 0.131 | **0.225** | ~1% |
| `aggressive_actor.on_trade_tick` | 50,000 | 0.120 | **0.160** | ~1% |

### Signal Evaluation

| Function | ncalls | tottime | cumtime |
|----------|--------|---------|---------|
| `yaml_signal_strategy._evaluate` | 6 | 0.000 | 0.000 |
| `trigger_evaluator.evaluate_strategy` | 5 | 0.000 | 0.000 |
| `trigger_evaluator._evaluate_condition` | 5 | 0.000 | 0.000 |

**Signal evaluation is essentially free** — it only fires on 5-min bar close (6 times in 50k ticks).

### Registry Writes / Indicator Snapshots

| Function | ncalls | tottime | Notes |
|----------|--------|---------|-------|
| `registry.adapter.set` | 6,389,332 | 0.866 | Pure dict assignment; ~0.14µs/call. Already near-optimal. |
| `builtins.round` | 3,257,301 | 1.280 | Called from many per-tick publish paths. |
| `dict.get` | 8,027,947 | 0.952 | Dispersed across indicator calculators. |

---

## 3. Detailed Cost Centers

### 3.1 BarStatsActor (~3.79s cum)
- **`bar_stats.update_trade`** (0.73s tottime, 2.25s cum): iterates all 5 TFs on every tick, detects bar boundaries, and calls `_recompute_window_stats()` when a bar closes.
- **`bar_stats.to_dict`** (0.51s tottime, 1.07s cum): called **250,008 times** (5 TFs × 50k ticks). Serializes the entire `_BarAccumulator` into a fresh dict with 11 `round()` calls every tick.
- **Registry writes**: 45 keys per tick → 2.25M `set` calls.

### 3.2 VolumeProfileActor (~3.62s cum)
- Actor `on_trade_tick` itself is cheap (0.14s tottime).
- **`volume_profile.get_indicators`** (0.19s tottime, **2.65s cum**): called **4,921 times** (throttled, not per tick). Each call invokes `compute()` for 3 TFs (`4h`, `1D`, `1W`).
- **`volume_profile.compute`** (0.91s tottime, **2.28s cum**): called **14,763 times**. On every call it does `sorted(self._profile.items())`, `sum()`, `max()` with lambda, `prices.index()`, and a value-area expansion loop.
- **Critical finding**: `compute()` recomputes the full sorted profile and VPOC/VAH/VAL from scratch even when no trades have arrived since the last call. A dirty-flag memoization would make repeated calls O(1).

### 3.3 PriceLevelsActor (~2.07s cum)
- **`price_levels.update`** (0.31s tottime, 1.34s cum): does `datetime.fromtimestamp(ts_ms/1000, tz=timezone.utc)` on every tick for 5 periods to detect period boundaries.
- **`price_levels._build_indicators`** (0.46s tottime, 0.64s cum): builds a flat dict with tap/breakout state on every tick.

### 3.4 OHLCVActor (~1.82s cum)
- **`ohlcv.update`** (0.53s tottime, 0.92s cum): updates 5 TFs of OHLCV state.
- Publishes **30 registry keys** on every tick (6 keys × 5 TFs).

### 3.5 Object Conversion / Allocation
- **`builtins.round`**: 3.3M calls, 1.28s. Heavy contributors: `bar_stats.to_dict()`, `volume_profile.get_indicators()`, various publish paths.
- **`datetime.fromtimestamp`**: 255k calls, 0.14s. Primarily from `price_levels.update()` and CVD/Delta day-crossing fallback.
- **`dict.get`**: 8.0M calls, 0.95s. Dispersed; hard to reduce without structural changes.

---

## 4. Fidelity-Safe Optimization Opportunities

### A. VolumeProfileCalculator.compute() memoization ⭐ HIGHEST IMPACT
**What**: Cache `compute()` results; invalidate on `add_trade()` or `on_bar_close()`.
**Expected savings**: ~2.0–2.5s cum (50–70% of current `compute()` cost) because `get_indicators()` throttle means many `compute()` calls happen with no intervening trades.
**Fidelity**: **SAFE** — bit-identical output when the profile hasn't changed.
**Effort**: Low — add `_profile_dirty: bool` and `_cached_compute: dict` to `VolumeProfileCalculator`.
**Risk**: None if dirty flag covers `add_trade` and bar close.

### B. BarStatsCalculator.to_dict() micro-optimization
**What**: `to_dict()` is called 250k times and allocates a new dict + 11 `round()` calls each time. Options:
1. Use `__slots__` on `_BarAccumulator` (minor, already lightweight).
2. Pre-build a dict template and update/copy it (saves key allocation).
3. Defer `round()` to publication time where downstream only needs unrounded for comparisons. **Not safe without parity proof** because strategies may compare rounded values.
**Expected savings**: 0.3–0.6s if template-copy + reduced round calls.
**Fidelity**: **CONDITIONAL** — option 1/2 are safe; option 3 requires parity gate.
**Effort**: Low–Medium.

### C. OHLCVActor batch registry publication
**What**: Replace 30 individual `registry.set(key, value)` calls with one `registry.set_multi({...})` that does a dict update.
**Expected savings**: ~0.15–0.25s (saves 1.5M Python function call overheads).
**Fidelity**: **SAFE** — same final dict state.
**Effort**: Low — requires adding `set_multi` to `RegistryAdapter` and updating actors.

### D. PriceLevelsActor integer boundary detection
**What**: Replace `datetime.fromtimestamp()` per tick with integer `_period_start_ms()` math (like BarStatsActor).
**Expected savings**: 0.10–0.20s.
**Fidelity**: **SAFE** if the integer math matches the datetime boundary exactly (it does — UTC-aligned seconds).
**Effort**: Low.
**Note**: This was prototyped in Phase 7 of the previous optimization change and reverted because overall impact was noise (~0.04s). Doing it in isolation is low-value.

### E. BarStatsActor result-dict reuse
**What**: The `result` dict built in `update_trade()` has the same 9 keys for every TF. Pre-allocate the dict structure and update values in-place.
**Expected savings**: 0.2–0.4s.
**Fidelity**: **SAFE**.
**Effort**: Low.

---

## 5. Opportunities NOT Acceptable (Fidelity Violation)

| Idea | Why Rejected |
|------|--------------|
| Skip actors or use minimal actor plan without parity gate | Changes indicator set available to signal engine; parity not proven for most strategies. |
| Lower `volume_profile` throttle below 250ms or batch tick-driven updates | Would change tap-detection timing and indicator freshness cadence. |
| Approximate `VolumeProfile.compute()` with histogram binning instead of exact price-level dict | Changes VPOC/VAH/VAL math; not output-identical. |
| Remove `round()` from indicator publication paths without parity test | Strategies compare exact values; removing rounding could flip threshold crossings. |
| Batch tick processing (e.g. process every N ticks) | Would skip trades in OHLCV/BarStats/VolumeProfile accumulators, altering all derived indicators. |
| Change `BacktestEngine` to custom `run_replay_loop` for "production" | The Nautilus-native path is the canonical fidelity target; the custom loop is compatibility-only. |

---

## 6. Hotspot Table

| Rank | Hotspot | tottime | cumtime | Fidelity-Safe? | Est. Savings |
|------|---------|---------|---------|----------------|--------------|
| 1 | `bar_stats_actor.on_trade_tick` | 0.86s | 3.79s | Partial (to_dict micro-opt) | 0.3–0.6s |
| 2 | `volume_profile_actor.on_trade_tick` → `compute()` | 0.91s | 2.28s | **Yes** (memoization) | **1.5–2.0s** |
| 3 | `price_levels_actor.on_trade_tick` → `update()` | 0.31s | 1.34s | Yes (int boundary) | 0.1–0.2s |
| 4 | `ohlcv_actor.on_trade_tick` | 0.57s | 1.82s | Yes (batch set) | 0.15–0.25s |
| 5 | `builtins.round` (global) | 1.28s | 1.28s | Conditional | 0.2–0.4s* |
| 6 | `registry.adapter.set` | 0.87s | 0.87s | Yes (set_multi) | 0.15–0.25s |

*Only if rounding can be deferred or reduced in safe paths (requires parity gate).

---

## 7. Recommendation

1. **Implement `VolumeProfileCalculator.compute()` memoization** first. It is the single largest fidelity-safe win (~1.5–2.0s on a 50k tick run, potentially ~10–15% of replay loop time).
2. **Add `RegistryAdapter.set_multi()`** and adopt it in OHLCVActor, BarStatsActor, and PriceLevelsActor. Low effort, composable, and reduces function-call overhead.
3. **Micro-optimize `BarStatsCalculator.to_dict()`** with dict-template reuse. Verify with a parity test before merging.
4. **Re-run the 50k smoke** after each slice to measure isolated impact and confirm determinism.
5. **Defer** PriceLevelsActor integer-boundary and global `round()` reduction unless the above slices don't reach the performance target — their individual impact is below the measurement noise floor for 50k ticks.

---

## 8. Risks

- **Measurement noise**: 50k tick runs can vary ±0.2s. A full-day determinism run (755s baseline) is needed to confirm any optimization that claims >1% improvement.
- **Cython opacity**: Nautilus `BacktestEngine._run` is Cython; we can't profile its internal dispatch overhead with cProfile. If Cython dispatch is the true bottleneck (not the Python actors), Python-level optimizations will have diminishing returns.
- **Diminishing returns**: The remaining fidelity-safe optimizations are micro-opts (memoization, batch dict updates). Reaching the aspirational 60% reduction from 13.7s baseline may require structural changes (e.g. native indicator cache, vectorized replay) that are out of scope for fidelity-safe tick-dispatch tuning.

---

## Artifacts Generated

- `C:\Users\ramir\AppData\Local\Temp\opencode\profile_50k.prof`
- `C:\Users\ramir\AppData\Local\Temp\opencode\profile_50k_tot.txt`
- `C:\Users\ramir\AppData\Local\Temp\opencode\profile_50k_cum.txt`
- `C:\Users\ramir\AppData\Local\Temp\opencode\profile_50k_callers_*.txt`
- `openspec/changes/profile-nautilus-tick-dispatch-performance/exploration.md`
- Engram: `sdd/profile-nautilus-tick-dispatch-performance/explore`
