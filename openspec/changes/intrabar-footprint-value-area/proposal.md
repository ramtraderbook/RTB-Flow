# Proposal: Intrabar Footprint Value Area Publication

## Intent

Extend intrabar footprint publication to the **value area** (VAH/VAL) and
**volume nodes** (single prints, high/low volume nodes) so scalping YAMLs can
read the evolving footprint value area before the 5m/15m bar closes.

This continues `intrabar-footprint-publication` (merged), which delivered live
VPOC and POC-delta scalars for all TFs plus the rich profile bundle for
`1h/4h/1D`. The remaining gap is that VAH/VAL, single prints, and high/low
volume nodes are still published **only at bar close** (`get_all_indicators`).
For 5m/15m there is no way to read the value area intrabar.

## Scope

### In Scope

- Publish live footprint value-area / node keys from
  `FootprintActor.on_trade_tick()` using sim-time only, for all 5 TFs:
  - `footprint_vah_live_{tf}`
  - `footprint_val_live_{tf}`
  - `footprint_single_prints_live_{tf}`
  - `footprint_high_vol_nodes_live_{tf}`
  - `footprint_low_vol_nodes_live_{tf}`
- Reuse the existing sim-time throttle (`FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS`).
- Compute values by reusing `FootprintCalculator._build_profile()` on the active
  bar — byte-identical to what `close_period()` would produce at that instant.
- Add tests for intrabar publication, deterministic cadence, warmup guard,
  intrabar-equals-close fidelity, no wall-clock leaks, and no regression to
  closed-bar keys.

### Out of Scope

- Redesigning footprint formulas or value-area semantics (70% VA, node
  thresholds stay exactly as `_build_profile` computes them today).
- Changing `close_period()` / `get_all_indicators()` behavior.
- DOM/Depth semantics, imbalance keys (already covered by `ImbalanceActor`).
- Strategy promotion or PnL/WR evaluation.
- LLM semantic catalog updates.

## Approach

Test-first, mirroring the merged intrabar-footprint slice:

1. RED tests: value-area live keys absent before publication, present after
   ticks; `<5 bins` warmup guard; intrabar value equals close value on identical
   input; closed keys untouched by the intrabar path.
2. Add `FootprintCalculator.get_current_value_area(tf)` reusing `_build_profile`,
   with the same `<5 bins` guard as `get_current_vpoc()`.
3. Publish it for all 5 TFs from `_publish_live_indicators()`.
4. Preserve closed-bar publication exactly as today.

## Success Criteria

- Intrabar value-area keys update from `on_trade_tick()` before bar close.
- Intrabar VAH/VAL equal the close value for identical footprint state.
- No wall-clock calls introduced.
- Closed-bar footprint parity tests still pass.
- Warmup: `<5 bins` publishes `0.0` VAH/VAL and empty node lists, matching the
  `get_current_vpoc()` contract.

## Risks

| Risk | Mitigation |
|---|---|
| Registry spam / per-tick cost | Reuse existing sim-time throttle; `_build_profile` already runs for `get_live_indicators` on selected TFs. |
| Silent signal behavior change | Add tests; keep closed keys untouched; new keys are additive `*_live_*`. |
| Value drift vs close | Reuse `_build_profile`; add intrabar-equals-close fidelity test. |
| Wall-clock leak | Existing no-wall-clock gate. |
