# Design: Volume Profile Enrichment (P1a)

## Technical Approach

Add 4 derived keys per TF (6 TFs) inside the existing `if vp:` guard of
`get_indicators()` in BOTH mirror `volume_profile.py`. Two module-level pure
helpers (`_pct_diff`, `_find_nearest_nodes`) read already-computed state
(`vp["vpoc"]`/`vp["vah"]`, `calc._profile` histogram). Zero actor wiring — the
throttled registry loop auto-publishes any new `get_indicators()` key. No new
per-instance state, no new time source (sim-time only, inherited from the loop).

## Architecture Decisions

### Decision: HVN/LVN via index-adjacent local extrema on `sorted_levels`
**Choice**: `sorted_levels = sorted(_profile.items())`; a bin `i` (1..n-2) is an
HVN if `vol[i] > vol[i-1] and vol[i] > vol[i+1]`, an LVN if strictly less than
both neighbors. Neighbor window = 1 index (gap-collapsed sequence, not price-gap
aware). Edge bins (i=0, i=n-1) never qualify.
**Alternatives**: price-gap-aware windowing; scipy `argrelextrema`; VA-boundary
proxy. **Rationale**: window=1 on the deterministic sorted sequence is the
simplest byte-identical rule; excludes edges → **monotonic profile yields no
interior extremum → None** (required); scipy is banned in this layer (see memory
`paso6`). No hand-tuned smoothing.

### Decision: Noise gate as fraction of VPOC volume
**Choice**: module constants `HVN_MIN_VPOC_FRACTION = 0.30`,
`LVN_MAX_VPOC_FRACTION = 0.20` (documented, not magic). HVN must have
`vol >= 0.30 * vpoc_vol`; LVN must have `vol <= 0.20 * vpoc_vol`.
**Alternatives**: fraction of total volume; absolute BTC floor; no gate.
**Rationale**: VPOC-relative is price/scale invariant (works at $60k and $120k)
and self-normalising per profile. 0.30: a peak below ~1/3 of the dominant node
is minor structure, not an acceptance zone. 0.20: a genuine low-volume gap is a
thin zone far under the control. Total-volume gating drifts with bin count;
absolute floors break across price regimes.

### Decision: `_pct_diff` returns None (never 0.0) on missing level
**Choice**: `_pct_diff(price, level) -> float | None`; `return None` if
`not level or not price`. **Rationale**: reuses the `vwap.py:205` arithmetic but
NOT its `0.0`-on-warmup landmine. Inside `if vp:` vpoc/vah are always real
positive buckets, so None is purely defensive against div-by-zero — never a
warmup sentinel.

### Decision: nearest-to-price selection + tie rule
**Choice**: `min(candidates, key=lambda p: abs(price - p))`, reusing the
`NakedVPOCTracker.get_nearest` (line 511) idiom. Ties → `min()` keeps the first,
i.e. the lower price (sorted ascending). Deterministic; documented.

## Data Flow

    trade ─► update_trade ─► calc._profile (histogram)
                                  │
    get_indicators() ── if vp: ──► _find_nearest_nodes(calc._profile, price) ─► hvn/lvn
                              └──► _pct_diff(price, vp[vpoc|vah])            ─► pct keys
                                  │
                       registry loop (250ms sim-time throttle) ─► both engines

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/indicators/general/volume_profile.py` | Modify | Add 2 helpers + constants; 4 keys inside both `if vp:` loops |
| `backend/indicators/general/volume_profile.py` | Modify | Byte-identical helpers + wiring |
| `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` | Modify | Extend `_CORE_KEYS` |
| `backend_nautilus/tests/test_volume_profile_nodes.py` | Create | HVN/LVN + pct unit tests |
| `backend/llm/semantic_catalog.yaml` | Modify | 24 terse entries (4 keys × 6 TFs), `volume_profile` family |

## Interfaces / Contracts

```python
HVN_MIN_VPOC_FRACTION = 0.30
LVN_MAX_VPOC_FRACTION = 0.20

def _pct_diff(price: float, level: float) -> float | None: ...
def _find_nearest_nodes(profile: dict, price: float) -> tuple[float | None, float | None]: ...
```

Wiring (identical text in both files, inside each `if vp:`):
```python
result[f"price_vs_vpoc_{tf}_pct"] = _pct_diff(price, vp["vpoc"])
result[f"price_vs_vah_{tf}_pct"] = _pct_diff(price, vp["vah"])
hvn, lvn = _find_nearest_nodes(calc._profile, price)
result[f"hvn_nearest_{tf}"] = hvn
result[f"lvn_nearest_{tf}"] = lvn
```
`_find_nearest_nodes`: `len(sorted_levels) < 3` or `vpoc_vol <= 0` → `(None, None)`;
flat (all equal) → no strict extremum → None; edges excluded.

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit | `_find_nearest_nodes` | Synthetic profiles: clear peak, clear trough, flat→(None,None), monotonic→(None,None), <3 bins→None, sub-gate peak ignored, tie→lower price |
| Unit | `_pct_diff` | Known price/level → exact %; level=0/None → None |
| Parity | Both engines | Extend `_CORE_KEYS` with the 4 keys for 4h/1D (None==None still byte-identical) |
| Determinism | `test_backtest_determinism.py` | Stays green — no wall-clock added |

## Migration / Rollout

Additive, `git revert`-safe. **Post-merge**: rebuild Cribado cache
(`build_cache_nautilus.py`) — `code_hash` drift invalidates it. No live/paper
behavior change.

## Open Questions

- [ ] Budget: 24 catalog entries dominate the diff. Keep entries terse (no
  `interpretation` block) → ~144 lines; total est. ~280–320 lines. **Under 400**
  but catalog-heavy — flag if entries expand.
