# Delta Spec: Fidelity — Wall-Clock Fail-Loud Guards (Tier 2a)

## Summary

Eliminate silent wall-clock fallbacks in nine indicator calculators. Replace with explicit raises in backtest/cache mode, preserving live behavior where wall-clock remains an intentional fallback.

## ADDED Requirements

### Requirement: Explicit Sim-Time Validation in Calculators

**Specification**: Each of the 9 indicator calculators (vwap, vwap_multiperiod, sweep, aggressive, trapped, volume_profile, footprint, price_levels, market_mode) MUST:

1. **Validate sim-time presence**: When a calculation requires a timestamp (update, aggregation, or statistical window edge detection), the code MUST check that sim-time is present and positive.
2. **Fail-loud in backtest/cache**: If sim-time is None or ≤0, raise `MissingSimTimeError(ValueError)`.
3. **Context-dependent behavior**:
   - Backtest/cache mode: Always raise (fail-loud)
   - Live mode: Optionally use wall-clock as fallback (existing behavior preserved)
4. **Exception placement**: Raise BEFORE any `except` block that catches `ValueError`. This prevents `MissingSimTimeError` from being silently swallowed.

**Evidence for safety**: 
- All 9 calculators are invoked via actor `on_trade_tick()` and `on_bar()` methods in both live and backtest modes.
- These actor methods unconditionally inject `tick.ts_event` (sim-time in backtest, exchange timestamp in live).
- The hard gate test `test_wall_clock_monkeypatch_bounded_replay()` proves the wall-clock fallback is unreached during normal operation — the test monkeypatches `time.time`, `time.monotonic`, and `datetime.now` to raise, and a 50k-tick replay passes without triggering the fallback.
- Therefore, removing the fallback in backtest/cache DOES NOT break live operation.

### Requirement: Special Handling for Seed Paths

**Specification**: For calculators that support `initialize_from_klines()` or similar seed paths:

- Seed-path timestamps come from data (e.g., `klines_1d.py` emits `day_key * 86_400_000`), NOT from actor injection.
- Document the **seed-path invariant** separately from the **actor-injection invariant**.
- Example (price_levels.py):
  - **Seed-path invariant**: `klines_1d.py` always produces positive timestamps; `_seed_from_klines()` guards `if not klines_1d: return` before calling initialize_from_klines().
  - **Actor-injection invariant**: `PriceLevelsActor` always supplies `ts_ms > 0` during on_trade_tick.

### Requirement: Special Handling for Live-Only REST Helpers

**Specification**: For calculators with live-only REST rollover or initialization helpers (e.g., vwap_multiperiod.py's `initialize()` and `update_daily()`):

- These methods are OUTSIDE the actor path and are never invoked in backtest/cache.
- They may retain `datetime.now()` as a fallback (live default).
- Do NOT apply fail-loud guards to these paths.
- Document which paths are in scope (actor-driven) vs. out-of-scope (live REST helpers).

### Requirement: Canonical Error Class

**Specification**: Create `MissingSimTimeError(ValueError)` in `backend_nautilus/indicators/errors.py`:

```python
class MissingSimTimeError(ValueError):
    """Raised when a backtest/cache context lacks required simulation timestamp."""
```

- Use consistently across all 9 calculators.
- Inherit from `ValueError` to maintain compatibility with existing `except (ValueError, TypeError)` blocks (but place the raise BEFORE the except block to avoid swallowing).

### Requirement: AST Scanner Allowlist Shrinkage

**Specification**: The AST scanner test `test_no_wall_clock_backtest_paths.py` maintains an ALLOWLIST of files permitted to use `datetime.now()`, `time.time()`, etc. in backtest code paths.

After this change:
1. Remove from ALLOWLIST: vwap.py, vwap_multiperiod.py (actor paths only), sweep.py, aggressive.py, trapped.py, volume_profile.py, footprint.py, price_levels.py, market_mode.py
2. Keep in ALLOWLIST: vwap_multiperiod.py (REST helpers), nautilus_cache.py (data path), report.py
3. Update test assertion `test_ast_scan_covers_signal_paths()` to confirm market_mode.py is NOT in ALLOWLIST.

## MODIFIED Requirements

### Requirement: Signal Evaluation Timestamp (Existing — Clarified)

**Update**: Document that `market_mode.py.classify(now_ms)` accepts three types of values:

1. **Real timestamp (positive int/float)**: Use for normal signal evaluation (called from yaml_signal_strategy.py with bar.ts_event).
2. **Explicit zero (falsy but not None)**: Use for bootstrap/initialization (called from nautilus_cache_evaluator.py at t=0; represents "no prior state").
3. **None**: Invalid; raise `MissingSimTimeError`.

The distinction ensures cache initialization at t=0 does not fail while normal live operation always has a real timestamp.

## Non-Goals

- Tier 3: _marker_is_valid partial validation, snapshot copy depth, synthetic context init
- Wall-clock behavior in live mode (preserved as-is for safety)
