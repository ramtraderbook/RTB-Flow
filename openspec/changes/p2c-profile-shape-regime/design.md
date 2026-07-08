# Design: p2c — Profile Shape Regime

## Technical Approach

Add a pure classifier `_classify_shape(profile, vpoc_price) -> (shape, bias)` to
`volume_profile.py` (both engines, byte-identical), mirroring the p1a
`_find_nearest_nodes` style (`volume_profile.py:100-149`). Wire two new keys per
trade TF (`profile_shape_{tf}`, `profile_bias_{tf}`) into the existing
`get_indicators()` loop `for tf in ("4h","1D","1W")` (Nautilus
`volume_profile.py:930`, legacy mirror), INSIDE the current `if vp:` gate
(`:933`), reusing the already-built `calc._profile` and `vp["vpoc"]`. The Nautilus
`VolumeProfileActor` auto-publishes via its generic dict-loop
(`volume_profile_actor.py:184-185`) → ZERO actor wiring. SCREENING-tier,
heuristic, tunable. See spec `specs/profile-shape-regime/spec.md`.

## Architecture Decisions

### Decision: position→shape→bias polarity — CANONICAL (locked, user-confirmed)

**Choice**: Canonical market-profile / Dalton letter convention. The "P" letter's
bulge is at the TOP (POC high → short-covering rally → LONG); the "b" letter's
bulge is at the BOTTOM (POC low → long-liquidation → SHORT). Using
`vpoc_position = (vpoc_price - min_price) / (max_price - min_price)` in `[0,1]`:
`vpoc_position >= 0.65` (UPPER) → `P_SHAPE`/`LONG`;
`vpoc_position <= 0.35` (LOWER) → `B_SHAPE`/`SHORT`;
`0.35 < vpoc_position < 0.65` (MIDDLE) → `D_SHAPE`/`NEUTRAL`.

**Alternatives considered**: The prior blocked design inverted this
(`vpoc<=0.35`→P/LONG), reading POC-low as an accumulation base. Rejected — it
contradicted the authoritative upstream proposal, the textbook P/b letter shapes,
and would emit OPPOSITE trade signals for the same profile.

**Rationale**: User explicitly confirmed the canonical convention. P/b letters are
named for where the volume bulge sits: bulge-at-top = P = strength = LONG;
bulge-at-bottom = b = weakness = SHORT. Position is now price-range-normalized
(not index-normalized) so gaps in the histogram do not distort the region test.

### Decision: classification is position-only + bimodality override

**Choice**: Core verdict from price-normalized `vpoc_position` only; no explicit
"thinning" scan. DOUBLE_DISTRIBUTION checked FIRST and overrides P/B/D.

**Alternatives**: Measure volume-mass skew above/below VPOC. Rejected — position
already encodes thinning (POC at an extreme ⇒ thin opposite tail), and
position-only matches p1a's deterministic, scale-invariant precedent with fewer
thresholds.

### Decision: `profile_bias` is a STRUCTURE/context key, not a directional trigger

**Choice**: Catalog both keys in family `volume_profile` (confirmed valid,
`semantic_validator.py:58`) with `role_hint: context`, `data_type: str`, enum
values in `semantic_description` (precedent `delta_dominance_5m`).

**Rationale**: Position-alone bias is weak (p2a over-wiring lesson); `context`
role_hint avoids over-eager archetype wiring. NEUTRAL for D and DOUBLE (locked).

## Classifier Algorithm

    sorted_levels = sorted(profile.items()); n = len(sorted_levels)
    if not vpoc_price or n < 3: return (None, None)            # too few buckets
    vols = [v["vol"] for _,v in sorted_levels]; vpoc_vol = max(vols)
    if vpoc_vol <= 0 or min(vols) == max(vols): return (None, None)  # flat/degenerate
    prices = [p for p,_ in sorted_levels]
    min_price, max_price = prices[0], prices[-1]
    if max_price == min_price: return (None, None)             # zero price range
    # 1. DOUBLE_DISTRIBUTION (override): >=2 HVN peaks (strict local max,
    #    vol >= HVN_MIN_VPOC_FRACTION*vpoc_vol) whose indices differ by
    #    >= PROFILE_SHAPE_MIN_PEAK_SEPARATION, with an LVN valley
    #    (vol <= LVN_MAX_VPOC_FRACTION*vpoc_vol) at some index between them
    #    → return ("DOUBLE_DISTRIBUTION", "NEUTRAL")
    # 2. vpoc_position = (vpoc_price - min_price) / (max_price - min_price)
    #    vpoc_position >= PROFILE_SHAPE_UPPER_THRESHOLD → ("P_SHAPE","LONG")
    #    vpoc_position <= PROFILE_SHAPE_LOWER_THRESHOLD → ("B_SHAPE","SHORT")
    #    else → ("D_SHAPE","NEUTRAL")

Reuses p1a HVN/LVN scan (strict local extrema gated by `HVN_MIN_VPOC_FRACTION=0.30`
/ `LVN_MAX_VPOC_FRACTION=0.20`, `volume_profile.py:31-32`). New documented module
constants: `PROFILE_SHAPE_UPPER_THRESHOLD=0.65`, `PROFILE_SHAPE_LOWER_THRESHOLD=0.35`
(symmetric ±0.15 around mid — lower/middle/upper thirds; heuristic, tunable),
`PROFILE_SHAPE_MIN_PEAK_SEPARATION=3` (~$30 at $10 tick — peaks genuinely apart,
not adjacent noise). Degenerate (single bucket, all-equal, zero price range, tie
VPOC handled by `compute()`'s lowest-price tie-break `:245`) → `(None, None)`.

## Data Flow

    update_trade (sim-time) ─→ calc._profile ─→ compute() → vp{vpoc,vah,val}
                                    │                 │
                                    └──→ _classify_shape(profile, vp["vpoc"])
                                                      │
                          get_indicators(): if vp: result[profile_shape_{tf}]
                                                    result[profile_bias_{tf}]
                                                      │
              Nautilus actor generic dict-loop → registry.set (zero wiring)

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend/indicators/general/volume_profile.py` | Modify | `_classify_shape` + 3 constants + 2 keys in trade-TF loop |
| `backend_nautilus/indicators/general/volume_profile.py` | Modify | Byte-identical mirror |
| `backend/llm/semantic_catalog.yaml` | Modify | 6 entries: `profile_shape_{tf}`/`profile_bias_{tf}` for 4h/1D/1W, family `volume_profile`, `role_hint: context`, `data_type: str` |
| `backend/signals/strategies/p2c_profile_shape_p_reference.yaml` | Create | Disabled (`enabled: false`) reference, "not tuned/backtested" |
| `backend_nautilus/tests/test_volume_profile_shape_classifier.py` | Create | Unit tests on synthetic histograms |
| `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` | Modify | Extend `_CORE_KEYS` with new keys (4h/1D) |

## Interfaces / Contracts

`_classify_shape(profile: dict, vpoc_price: float | None) -> tuple[str | None, str | None]`
— returns `(shape, bias)` where shape ∈ {P_SHAPE,B_SHAPE,D_SHAPE,DOUBLE_DISTRIBUTION}
and bias ∈ {LONG,SHORT,NEUTRAL}, or `(None, None)` on warmup/degenerate. Never a
default shape/bias. Sim-time only (reads per-trade `_profile`; no wall-clock).

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit | Classifier verdicts | Synthetic histograms: POC-high (upper bins)→P_SHAPE/LONG; POC-low (lower bins)→B_SHAPE/SHORT; symmetric-middle→D_SHAPE/NEUTRAL; two clusters+valley→DOUBLE_DISTRIBUTION/NEUTRAL; <3 bins & all-equal & zero-range→(None,None) |
| Parity | Both engines identical | Extend `_CORE_KEYS` with `profile_shape_{tf}`/`profile_bias_{tf}` for 4h/1D; byte-identity assert |
| Determinism | No wall-clock leak | Existing suite stays green |

## Migration / Rollout

Additive keys, no consumer until reference YAML enabled. Rollback = revert PR.
**Post-merge**: rebuild Cribado cache (`scripts/build_cache_nautilus.py`) — touching
Nautilus `volume_profile.py` bumps `code_hash`. Conventional commits, no Co-Authored-By.

## Open Questions

- [ ] Threshold defaults 0.65/0.35/3-bins accepted as starting heuristics (tunable)?
