# Exploration: throttle-nautilus-registry-publications

## Current State

The Nautilus replay loop spends ~15.7s of a 23.87s total 50k-tick run in actor `on_trade_tick` handlers. Top 2 actors by cumulative time:

- **BarStatsActor**: ~3.79s (27.9% of actor time)
- **OHLCVActor**: ~1.82s (13.4% of actor time)

Both actors publish a large number of flat keys to `RegistryAdapter` on **every single trade tick**:

**BarStatsActor** (`on_trade_tick`, lines 131-141):
- 9 keys per TF × 5 TFs = **45 keys**
- Plus `bar_stats_4h_history`
- **Total: 46 registry writes per tick**

**OHLCVActor** (`on_trade_tick`, lines 107-127):
- 6 keys per TF × 5 TFs = **30 keys**
- Plus conditional `ohlcv_close` on bar boundary
- **Total: 30+ registry writes per tick**

Combined: **76+ registry writes per tick** × 50k ticks = **~3.8 million redundant writes**.

`RegistryAdapter.set()` was called 6,389,332 times in the 50k run but accounted for only ~0.87s total time (already near-optimal). The bigger cost is the **Python overhead of dict iteration and the actor method call itself**, not the raw dict insertion.

Signal evaluations (`_evaluate`) were called only **6 times total** in that 50k run — they fire exclusively on `on_bar(5min)` boundaries. No downstream consumer reads registry values between bar boundaries.

## Affected Areas

- `backend_nautilus/indicators/general/bar_stats_actor.py` — `on_trade_tick` publishes 46 keys per tick; `on_bar` is a no-op
- `backend_nautilus/indicators/general/ohlcv_actor.py` — `on_trade_tick` publishes 30+ keys per tick; `on_bar` publishes `OHLCVSnapshot` data object (not flat keys)
- `backend_nautilus/registry/adapter.py` — receives 6.4M calls; already minimal, but call volume can be reduced
- `backend_nautilus/backtest/engine_runner.py` — instantiates actors; may pass throttle flag
- `backend_nautilus/tests/test_ohlcv_parity.py` — `test_synthetic_byte_exact` checks all 30 keys after **every tick**; will fail if throttled without test adaptation
- `backend_nautilus/tests/test_bar_stats_parity.py` — same pattern

## Critical Analysis: Is Throttling Safe?

### Downstream Consumers

All production consumers read registry **only at bar boundaries** (5min or 4h):

1. `YAMLSignalStrategy.on_bar(5min)` (line 361):
   - Exit checks read `ohlcv_5m_low`, `ohlcv_5m_high`, `ohlcv_5m_close`
   - `_evaluate()` reads `ohlcv_close` and many other indicators via `TriggerEvaluator`
2. `YAMLSignalStrategy.on_bar(4h)` (line 412):
   - `_update_context()` reads indicators for `ContextState`
3. `engine_runner.py` (line 941):
   - Reads `ohlcv_close` / `ohlcv_4h_close` for reporting
4. Cache evaluators (`legacy_cache_bridge.py`, `nautilus_cache_evaluator.py`):
   - Load snapshots at bar boundaries only

**No consumer reads registry mid-bar.**

### Nautilus Event Ordering

Actors are registered **before** `YAMLSignalStrategy`. At a 5m boundary:
1. All ticks of the period are processed by actors
2. `on_bar(5min)` fires on actors FIRST
3. `on_bar(5min)` fires on strategy AFTER all actors

Therefore, if actors publish in `on_bar`, the strategy will see the updated values. This is **guaranteed by registration order**.

### Internal State Must Remain Tick-by-Tick

Both actors wrap pure calculators (`BarStatsCalculator`, `OHLCVCalculator`) that maintain accumulators. The constraint says: **throttling can only affect redundant registry writes, not internal indicator state update cadence**. The calculators MUST continue receiving every trade tick to preserve fidelity.

### Force-Flush Conditions

To guarantee strategy reads correct values at evaluation boundaries, the following flush events are required:

1. **First tick** — seed registry so any immediate reads (e.g., test assertions) have valid data
2. **Any bar close** — publish final values of the closed bar. Since evaluation happens on 5m boundaries, flushing at 5m is sufficient. Flushing at all TF boundaries is safer and simpler.
3. **End of replay** — not strictly needed for signals (no evaluation after last tick), but good practice for data completeness

### Fidelity Proof Sketch

At any 5m evaluation boundary `T_eval`:
- Actor `on_trade_tick` has processed all ticks in `[T_prev, T_eval]`
- Actor `on_bar(5min)` fires, actor publishes final values of the closed bar
- Strategy `on_bar(5min)` fires, reads registry
- The registry contains the exact same values as the unthrottled case because:
  - Internal calculator state is identical (updated tick-by-tick)
  - The published values are the final values at `T_eval`
  - Strategy reads after actors publish

Therefore: **throttled and unthrottled produce identical registry snapshots at every evaluation boundary**.

## Approaches

### Approach A: Configurable Bar-Boundary Throttling (RECOMMENDED)

Add `_throttle_registry_writes: bool = True` parameter to both actors.

- `True` (production default): `on_trade_tick` updates calculator but skips registry publication except on first tick. `on_bar` publishes all values for the just-closed bar.
- `False` (test opt-in): current behavior — publish every tick.

**Pros:**
- Eliminates ~3.8M redundant registry writes on a 50k run
- Internal state unchanged → zero fidelity risk
- Backward compatible: all existing tests pass with `_throttle_registry_writes=False`
- Clean toggle for debugging
- Estimated savings: ~0.8–1.0s on 50k run (~5–6% of total replay)

**Cons:**
- Requires updating `engine_runner.py` to pass `True`
- Requires updating parity tests to either pass `False` or sample at bar boundaries
- Modest absolute savings compared to other optimizations (e.g., VolumeProfileCalculator memoization)

**Effort:** Low

### Approach B: Dirty-Flag Throttling

Track per-key dirty flags. Only publish if value changed since last publish.

**Pros:**
- More granular than bar-boundary
- Could skip window-stat writes (e.g., `bar_stats_5m_avg_volume` only changes at bar boundaries)

**Cons:**
- `ohlcv_5m_close` changes on every tick → still published every tick
- `bar_stats_5m_current` changes on every tick → still published every tick
- Adds complexity for marginal additional gain
- Less clear fidelity proof

**Effort:** Medium

### Approach C: No Throttling (Status Quo)

Keep current behavior. Accept the overhead.

**Pros:**
- Zero code change, zero risk
- All tests pass as-is

**Cons:**
- Wastes ~3.8M writes per 50k run
- RegistryAdapter.set() call volume grows linearly with ticks
- Profiling shows this is a real cost in actor overhead

**Effort:** None

## Recommendation

**Implement Approach A: Configurable bar-boundary throttling.**

Rationale:
1. Fidelity is provably preserved — identical values at evaluation boundaries
2. The implementation is simple and clean (one boolean parameter + conditional publication)
3. Backward compatibility is trivial (tests opt out)
4. The profiling data strongly supports that per-tick publication is pure waste
5. Combined with other optimizations (e.g., VolumeProfileCalculator memoization from the prior profiling session), this compounds the replay speedup

## Risks

1. **Test breakage**: `test_ohlcv_parity.py::test_synthetic_byte_exact` and `test_real_day_parity` assert registry values after every tick. These must be updated to pass `_throttle_registry_writes=False` or assert only at bar boundaries. This is known and manageable.
2. **Hidden mid-bar consumer**: If any future code reads registry mid-bar (e.g., a new actor or a live-mode freshness check), throttled values would be stale. Mitigation: document the throttling contract in actor docstrings; live mode currently has no such consumer.
3. **Cache evaluator divergence**: Cache snapshot format captures all keys at evaluation time. Throttling does not change what values exist at evaluation time, so cache format is unaffected. Verified by examining `nautilus_cache_evaluator.py` — it reads snapshots at bar boundaries.
4. **Negligible absolute savings**: If the 50k run only improves by ~0.8s, the optimization may not justify the code churn. However, on full-day runs (~300k–500k ticks), savings scale proportionally (~4.8–8.0s per day).

## Tests Required for Fidelity Proof

1. **Determinism gate** (`test_smoke_determinism_x3`): Run with `_throttle_registry_writes=True`. Must produce bit-exact same metrics as unthrottled.
2. **New parity test**: Run the same strategy with throttle=True vs throttle=False on identical data. Assert identical `signals[]` list and identical `trade_history`.
3. **Bar-boundary snapshot test**: At each 5m boundary, capture registry snapshot for both modes. Assert all keys consumed by `TriggerEvaluator` are byte-exact.

## Ready for Proposal

**Yes.** The exploration answers all five critical questions:
1. BarStatsActor publishes 46 keys, OHLCVActor publishes 30+ keys, every tick
2. Only `YAMLSignalStrategy` reads them, and only at 5min/4h bar boundaries
3. Safe to throttle registry writes while keeping internal state tick-by-tick
4. Force-flush on first tick + any bar close + end of replay (last one optional)
5. Determinism tests + new throttle-vs-unthrottled parity test prove fidelity
