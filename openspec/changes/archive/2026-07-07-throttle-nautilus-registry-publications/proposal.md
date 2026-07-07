# Proposal: Throttle Nautilus Registry Publications

## Intent

BarStatsActor and OHLCVActor publish 76+ registry keys on every trade tick. With 50k ticks per run, this produces ~3.8M redundant writes — no downstream consumer reads registry mid-bar. Throttling publication to bar boundaries eliminates this waste while preserving identical registry snapshots at every evaluation boundary.

## Scope

### In Scope
- Add `_throttle_registry_writes: bool = True` parameter to BarStatsActor and OHLCVActor
- `on_trade_tick` updates calculator (internal state) every tick; skips registry publication except first tick
- `on_bar` publishes all values for the just-closed bar (force-flush at every TF boundary)
- Update `engine_runner.py` to pass `True` (production default)
- Update parity tests to pass `False` or assert only at bar boundaries
- New throttle-vs-unthrottled parity test proving identical signals/trades

### Out of Scope
- Signal cadence changes (evaluation still at 5m boundaries only)
- Indicator math changes (calculators remain tick-by-tick)
- Registry API rewrite (RegistryAdapter.set() already near-optimal)
- Dirty-flag throttling (Approach B from exploration — marginal gain, higher complexity)
- Other actor optimizations (VolumeProfileCalculator memoization, etc.)

## Capabilities

### New Capabilities
- `registry-throttle`: Fidelity-safe bar-boundary publication throttling for Nautilus indicator actors

### Modified Capabilities
- `fidelity`: New requirement — throttle mode parity gate (throttled vs unthrottled produce identical signals/trades)

## Approach

**Approach A: Configurable Bar-Boundary Throttling** (from exploration recommendation)

1. Both actors accept `_throttle_registry_writes: bool = True`
2. When `True`: `on_trade_tick` calls calculator (preserves tick-by-tick state) but skips `RegistryAdapter.set()` calls except on first tick. `on_bar` publishes all keys for the just-closed TF.
3. When `False`: current behavior — publish every tick (backward compat for tests)
4. Force-flush guaranteed at: first tick + every bar close (all TFs) + end of replay
5. Nautilus event ordering guarantees actors publish before strategy reads at bar boundaries

**Fidelity proof**: At any 5m evaluation boundary, internal calculator state is identical (tick-by-tick), published values are final, and strategy reads after actors publish. Throttled and unthrottled produce identical registry snapshots at every evaluation boundary.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/indicators/general/bar_stats_actor.py` | Modified | Add throttle parameter; conditional publication in `on_trade_tick` |
| `backend_nautilus/indicators/general/ohlcv_actor.py` | Modified | Add throttle parameter; conditional publication in `on_trade_tick` |
| `backend_nautilus/backtest/engine_runner.py` | Modified | Pass `_throttle_registry_writes=True` to actors |
| `backend_nautilus/tests/test_ohlcv_parity.py` | Modified | Pass `False` or adapt assertions to bar boundaries |
| `backend_nautilus/tests/test_bar_stats_parity.py` | Modified | Pass `False` or adapt assertions to bar boundaries |
| `backend_nautilus/tests/` | New | Throttle-vs-unthrottled parity test |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Parity test breakage | High | Known — pass `_throttle_registry_writes=False` to existing tests |
| Hidden mid-bar consumer | Low | Document throttling contract in actor docstrings; no current mid-bar readers |
| Negligible absolute savings | Low | ~0.8s on 50k, but scales to ~5–8s on full-day runs (300k–500k ticks) |

## Rollback Plan

Set `_throttle_registry_writes=False` as default. No data migration, no schema change — the parameter defaults to `True` but flipping to `False` restores exact prior behavior.

## Dependencies

- None (self-contained change within Nautilus actor layer)

## Success Criteria

- [ ] `test_smoke_determinism_x3` passes with `_throttle_registry_writes=True`
- [ ] New parity test: throttle=True vs throttle=False on identical data → identical signals[] and trade_history
- [ ] Bar-boundary snapshot test: registry values at 5m boundaries match between modes
- [ ] ~3.8M fewer `RegistryAdapter.set()` calls on 50k-tick run
