# Proposal: Wire Order-Flow Signals to Their Consumers (P0)

## Intent

One user story: **signals we already compute but that never reach their consumer.** Three
plumbing gaps, zero new detection algorithms:

1. `detect_breakout()` (value-area breakout logic) is DEAD CODE — no key is ever published.
2. Authored `semantic_description` prose in `semantic_catalog.yaml` never reaches the LLM
   Generator because a generic-filler description always wins precedence.
3. `cvd_divergence_{tf}` is computed + published + catalog-visible but no YAML consumes it.

## Scope

### In Scope
- **Publish `value_area_state_{tf}`** — categorical STATE `ABOVE_VA | BELOW_VA | INSIDE_VA`,
  inlined into the two `get_indicators()` loops of BOTH `volume_profile.py` files, for exactly
  the 6 TFs already emitting VPOC/VAH/VAL (`4h/1D/1W` trade, `1M/6M/1Y` kline). Honest STATE name
  (not `vp_breakout`). Design decides retire-vs-thin-wrapper for `detect_breakout()` (verify no
  external callers first).
- **Fix catalog description precedence** in `indicator_catalog.py` so `desc > semantic_description
  (yaml) > "(sin descripción)"`; remove the generic `f"Indicador {key}…"` filler that pre-empts
  the fallback (lines ~502 and ~571 `_build_general_from_metadata`). Prompt-serialization only.
- **Reference YAML** `backend/signals/strategies/cvd_divergence_reversal_long.yaml`
  (`enabled: false`), consuming `cvd_divergence_{tf}` + `_strength` + `_bars_ago <= 2`; mirrors
  `institutional_divergence_long.yaml`. Passes R01/R02 self-check.
- **Cross-engine parity + determinism**: extend `_CORE_KEYS` in
  `test_volume_profile_cross_engine_parity.py`; keep `test_backtest_determinism.py` green.

### Out of Scope
- New divergence variants (hidden divergence), VWAP event keys, profile shape P/b/D, confluence
  score — all deferred to P1/P2/P3.
- No `delta_accum_24bars_{tf}` key rename (backward-compat literal stays; naming clarity resolved
  for free once its authored description surfaces).

## Capabilities

### New Capabilities
- `orderflow-signal-wiring`: contract for the new `value_area_state_{tf}` public key (enum values,
  6 TFs, per-tick flicker/None-on-warmup semantics), the catalog description-precedence rule, and
  the disabled `cvd_divergence` reference YAML as a consumability regression asset.

### Modified Capabilities
- None (no existing spec-level requirement changes; additive contract only).

## Approach

Inline the `ABOVE_VA/BELOW_VA/INSIDE_VA` comparison reusing the `vp` dict already fetched per loop
— perf-neutral, byte-identical across engines by construction, mirrors the `_position()` precedent.
Catalog fix is a precedence reorder in the description resolver. Reference YAML is a hand-authored
template teaching divergence usage. All edits land in ONE PR with the parity test extension.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend/indicators/general/volume_profile.py` | Modified | Emit `value_area_state_{tf}` in `get_indicators()`; retire/repoint `detect_breakout()` |
| `backend_nautilus/indicators/general/volume_profile.py` | Modified | Byte-identical mirror of the above (hand-maintained duplicate) |
| `backend/generator/llm_designer/indicator_catalog.py` | Modified | Fix description precedence (~502, ~571) so `semantic_description` surfaces |
| `backend/llm/semantic_catalog.yaml` | Modified | New `value_area_state_{tf}` entries (family/horizon/role_hint) |
| `backend/signals/strategies/cvd_divergence_reversal_long.yaml` | New | Disabled reference/template YAML |
| `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` | Modified | Extend `_CORE_KEYS` with `value_area_state_4h/1D` |

**Inviolable constraints:** same code path live+backtest; **sim-time only**, never wall-clock in
indicator logic; **None on warmup, never 0.0**; both engines publish identical flat keys (edit
BOTH `volume_profile.py` + extend parity test in the SAME PR); determinism test stays green;
conventional commits, no Co-Authored-By. Catalog fix does NOT affect backtest fidelity/determinism
(Generator screens via Nautilus Cribado).

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Cross-engine drift (two hand-maintained `volume_profile.py`) | Med | Both files + parity test in one PR; `_CORE_KEYS` locks the key |
| `value_area_state` flickers intrabar (not bar-stable like `cvd_divergence`) | Med | Document caveat for YAML authors; matches `_position` precedent; use with companion filter |
| `detect_breakout()` double-compute if repointed naively | Low | Design verifies idempotency / reuses loop `vp`; prefer inline |
| Catalog precedence fix silently changes prompt text for ALL indicators | Med | Intended (surfaces authored prose); no fidelity impact; review diff of serialized catalog |
| Hand-written YAML bypasses RA01/archetype | Low | `enabled:false` keeps it out of live; self-check R01/R02 before merge |

## Rollback Plan

Fully additive and revertible. `git revert` the PR restores dead `detect_breakout()`, the generic
filler description, and drops the new key/YAML. Nautilus cache key hashes actor order, not
individual `get_indicators()` keys added to an existing published dict — confirm in design whether
a rebuild is triggered; if so it is the only durable side effect. No data migrations, no key
renames, no live/paper behavior change (reference YAML is disabled).

## Success Criteria

- [ ] `value_area_state_{tf}` published for all 6 TFs in BOTH engines; enum-only; `None` on warmup.
- [ ] `test_volume_profile_cross_engine_parity.py` green with `value_area_state` in `_CORE_KEYS`.
- [ ] `test_backtest_determinism.py` stays green (no wall-clock leak).
- [ ] LLM Generator prompt shows authored `semantic_description` for `cvd_divergence`/`delta_accum`
      (precedence: `desc > semantic_description > "(sin descripción)"`).
- [ ] `cvd_divergence_reversal_long.yaml` loads `enabled:false`, passes R01/R02, never fires live.
