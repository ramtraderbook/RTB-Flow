# Proposal: Intrabar Footprint Publication

## Intent

Publish selected live footprint indicators intrabar in the canonical Nautilus path so scalping YAMLs can read evolving footprint context before the 5m/15m/1h bar closes.

This is deliberately narrower than a footprint semantic redesign. `FootprintCalculator` already maintains live active-bar state and exposes `get_current_vpoc()` / `get_live_indicators()`. The gap is publication cadence: `FootprintActor` currently publishes closed footprint keys on `on_bar()`, while intrabar live keys are not published during `on_trade_tick()` in the Nautilus registry.

## Scope

### In Scope

- Publish lightweight live footprint keys from `FootprintActor.on_trade_tick()` using sim-time only.
- Prioritize low-cost scalar keys for all 5 TFs:
  - `footprint_vpoc_live_{tf}`
  - `footprint_poc_delta_live_{tf}`
- Optionally publish the existing richer `footprint_live_*_{tf}` profile keys only for `1h`, `4h`, `1D`, matching existing manual/UI convention.
- Add strict tests for intrabar publication, deterministic cadence, no wall-clock leaks, and no regression to closed-bar footprint keys.

### Out of Scope

- Redesigning footprint formulas, VPOC/VAH/VAL semantics, or profile construction.
- Changing `FootprintCalculator.close_period()` behavior.
- Adding DOM/Depth semantics.
- Promoting a strategy or evaluating PnL/WR.
- Updating the LLM semantic catalog until the generation path is resolved.

## Approach

Use SDD because this affects live/backtest publication timing and can silently change YAML behavior. Implementation should be small and test-first:

1. Add RED tests proving live footprint keys are absent/stale before tick publication and updated after ticks.
2. Add a sim-time publication throttle in `FootprintActor` using `tick.ts_event // 1_000_000`, never wall-clock.
3. Publish `get_current_vpoc(tf)` for all TFs on throttled tick events.
4. Publish `get_live_indicators(tf)` only for `1h`, `4h`, `1D` if needed by docs/UI, avoiding heavy profile copies for 5m/15m on every tick.
5. Preserve closed-bar publication exactly as today.

## Success Criteria

- Intrabar registry keys update from `on_trade_tick()` before bar close.
- No wall-clock calls are introduced.
- Closed-bar footprint parity tests still pass.
- Publication is throttled by sim-time to avoid per-tick profile copy overhead.
- Warmup/young-bar behavior remains explicit: live VPOC can publish `0.0` when fewer than 5 bins exist, matching existing `get_current_vpoc()` contract.

## Risks

| Risk | Mitigation |
|---|---|
| Registry spam/performance regression | Publish scalar live VPOC all TFs; rich profile only selected TFs; sim-time throttle. |
| Silent signal behavior change | Add tests and docs; keep closed keys untouched. |
| Wall-clock leak | Use existing no-wall-clock gate. |
| Confusing live vs closed keys | Keep naming: `*_live_*` for intrabar, existing closed keys unchanged. |
