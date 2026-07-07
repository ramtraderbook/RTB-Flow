# Proposal: Volume Profile Enrichment (P1a)

## Intent

Strategies can reference VPOC/VAH/VAL levels but cannot express **distance to**
those levels, nor locate the **nearest high-/low-volume node**. All the raw
material (the `$10`-bucketed price→volume histogram, plus computed vpoc/vah/val)
already exists inside `volume_profile.py` — it is simply never re-exposed as
derived keys. This is P0-shaped plumbing: reuse already-computed data, add pure
derived fields, zero new detection algorithm and near-zero new state.

## Scope

### In Scope
Four NEW derived keys per TF, for the 6 TFs already emitting VPOC/VAH/VAL
(`4h/1D/1W` trade + `1M/6M/1Y` kline), inlined into the `get_indicators()` loops
of BOTH `volume_profile.py` files inside the existing `if vp:` guard:
- `price_vs_vpoc_{tf}_pct` (float): `(price - vpoc)/vpoc*100`, reusing the
  `pct_diff()` idiom (vwap.py:194).
- `price_vs_vah_{tf}_pct` (float): distance to VAH in %.
- `hvn_nearest_{tf}` (float): nearest High-Volume Node — local maximum of the
  bucketed histogram (`sorted_levels`), min-volume gated, nearest-to-price via
  the `min(key=...)` idiom (NakedVPOCTracker.get_nearest).
- `lvn_nearest_{tf}` (float): nearest Low-Volume Node (breakout-gap proxy) —
  local minimum of the same histogram.

Plus: `semantic_catalog.yaml` entries extending the `volume_profile` family;
extend `_CORE_KEYS` in the cross-engine parity test; keep determinism green.

### Out of Scope
- **VWAP events `reclaim`/`stretch`/`slope`** — deferred to `p1b-vwap-events`.
- Profile shape P/b/D (P2); confluence score (P3); any new TFs.

## Capabilities

### New Capabilities
- `volume-profile-enrichment`: contract for the four new public keys (float
  semantics, 6 TFs, None-on-warmup via `if vp:`-absent, HVN/LVN local-extrema
  definition + min-volume gate + nearest-to-price selection).

### Modified Capabilities
- None (additive contract only).

## Approach

Add a small `_find_local_extrema(sorted_levels)` helper (HVN = `vol[i] >
vol[i-1] and vol[i] > vol[i+1]` above a min-volume floor; LVN = mirror), reusing
`sorted_levels`/`total_vol` already in scope in `compute()`/`_compute()`.
`price_vs_*` are trivial arithmetic. Keys added to the `get_indicators()` dict
auto-publish through both engines' throttled registry loop — zero actor wiring.
All edits land in ONE PR with the parity-test extension.

**Inviolable constraints:** same code path live+backtest; **sim-time only**,
never wall-clock; **None on warmup, never 0.0** (reuse `if vp:` absent-key
pattern; do NOT replicate the VWAP-band `0.0`-on-warmup bug); both engines
publish IDENTICAL flat keys — edit BOTH `volume_profile.py` + extend the parity
test in the SAME PR; conventional commits, no Co-Authored-By.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend/indicators/general/volume_profile.py` | Modified | Emit 4 new keys; add `_find_local_extrema()` |
| `backend_nautilus/indicators/general/volume_profile.py` | Modified | Byte-identical mirror |
| `backend/llm/semantic_catalog.yaml` | Modified | Extend `volume_profile` family with 4 keys |
| `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` | Modified | Extend `_CORE_KEYS` |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Cross-engine drift (2 hand-maintained files) | Med | Both files + `_CORE_KEYS` in one PR |
| HVN/LVN noise from flat/empty bins | Med | Min-volume gate; design fixes threshold |
| Cribado cache stale (`code_hash` drift) | High | Rebuild `build_cache_nautilus.py` post-merge |

## Rollback Plan

Fully additive and revertible. `git revert` drops the 4 keys + catalog entries.
No key renames, no migrations, no live/paper behavior change. Only durable
side effect: Nautilus Cribado cache must be rebuilt post-merge.

## Dependencies

- P0 merged (description-precedence fix — already in origin/master).

## Success Criteria

- [ ] All 4 keys published for the 6 TFs in BOTH engines; float; `None` on warmup.
- [ ] `hvn_nearest`/`lvn_nearest` return `None` (not a sentinel/`0.0`) on flat profile.
- [ ] Cross-engine parity test green with new keys in `_CORE_KEYS`.
- [ ] `test_backtest_determinism.py` stays green (no wall-clock leak).
- [ ] New keys surface in the LLM Generator prompt with authored descriptions.
- [ ] Total diff < 400 lines; Cribado cache rebuild documented in verify plan.
