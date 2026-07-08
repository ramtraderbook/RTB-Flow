# Tasks: p2c — Profile Shape Regime

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~260-320 |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | single-pr |
| Chain strategy | pending |

Decision needed before apply: Yes
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Full change (classifier + wiring + catalog + tests + docs) | PR 1 | Single PR per proposal success criteria (<400 lines); no natural split boundary — classifier and its tests/parity gate ship together |

## Phase 1: Classifier Foundation

- [x] 1.1 In `backend_nautilus/indicators/general/volume_profile.py`, add documented module constants `PROFILE_SHAPE_UPPER_THRESHOLD = 0.65`, `PROFILE_SHAPE_LOWER_THRESHOLD = 0.35`, `PROFILE_SHAPE_MIN_PEAK_SEPARATION = 3` near existing `HVN_MIN_VPOC_FRACTION`/`LVN_MAX_VPOC_FRACTION` constants (`:31-32`).
- [x] 1.2 In the same file, add pure function `_classify_shape(profile: dict, vpoc_price: float | None) -> tuple[str | None, str | None]` implementing: guard `n < 3` / `vpoc_price` falsy → `(None, None)`; guard `vpoc_vol <= 0` or `min(vols) == max(vols)` → `(None, None)`; guard `max_price == min_price` → `(None, None)`; DOUBLE_DISTRIBUTION check first (reuse p1a HVN/LVN strict-local-extrema scan, peaks separated by `>= PROFILE_SHAPE_MIN_PEAK_SEPARATION` bins with an LVN valley between) → `("DOUBLE_DISTRIBUTION", "NEUTRAL")`; else compute `vpoc_position = (vpoc_price - min_price) / (max_price - min_price)`; `>= UPPER` → `("P_SHAPE", "LONG")`; `<= LOWER` → `("B_SHAPE", "SHORT")`; else `("D_SHAPE", "NEUTRAL")`.
- [x] 1.3 Copy the identical constants + `_classify_shape` function byte-for-byte into `backend/indicators/general/volume_profile.py` (same relative location near its HVN/LVN constants).

## Phase 2: Wiring

- [x] 2.1 In `backend_nautilus/indicators/general/volume_profile.py`, inside `get_indicators()`'s `for tf in ("4h", "1D", "1W")` loop, inside the existing `if vp:` gate (`:933`), call `shape, bias = _classify_shape(calc._profile, vp["vpoc"])` and set `result[f"profile_shape_{tf}"] = shape` and `result[f"profile_bias_{tf}"] = bias`.
- [x] 2.2 Apply the identical wiring in `backend/indicators/general/volume_profile.py`'s mirror loop.
- [x] 2.3 Verify no wiring needed in `volume_profile_actor.py` — confirm the generic dict-loop (`:184-185`) auto-publishes the two new keys to the registry (read-only check, no edit expected).

## Phase 3: Catalog and Reference

- [x] 3.1 In `backend/llm/semantic_catalog.yaml`, add 6 entries (`profile_shape_4h`, `profile_shape_1D`, `profile_shape_1W`, `profile_bias_4h`, `profile_bias_1D`, `profile_bias_1W`) under family `volume_profile`, `role_hint: context`, `data_type: str`, with `semantic_description` enumerating valid values (`P_SHAPE`/`B_SHAPE`/`D_SHAPE`/`DOUBLE_DISTRIBUTION` for shape; `LONG`/`SHORT`/`NEUTRAL` for bias).
- [x] 3.2 Create `backend/signals/strategies/p2c_profile_shape_p_reference.yaml`, `enabled: false`, referencing `profile_shape_4h == "P_SHAPE"` as an illustrative optional condition; header comment noting "not tuned/backtested, reference only".

## Phase 4: Testing

- [x] 4.1 Create `backend_nautilus/tests/test_volume_profile_shape_classifier.py` with synthetic histogram fixtures: POC-high (upper bins) → `("P_SHAPE", "LONG")`; POC-low (lower bins) → `("B_SHAPE", "SHORT")`; symmetric-middle → `("D_SHAPE", "NEUTRAL")`; two clusters with valley → `("DOUBLE_DISTRIBUTION", "NEUTRAL")`.
- [x] 4.2 In the same test file, add degenerate-input cases: `n < 3` buckets, all-equal volumes, zero price range → each asserts `(None, None)`.
- [x] 4.3 Add a fixture specifically testing price-range-normalized `vpoc_position` with uneven bucket price gaps near the 0.35/0.65 boundary (per design note that boundaries are price-range-based, not index-based) to confirm no off-by-index misclassification.
- [x] 4.4 In `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py`, extend `_CORE_KEYS` to include `profile_shape_4h`, `profile_shape_1D`, `profile_bias_4h`, `profile_bias_1D`; confirm existing parity harness asserts byte-identical values across engines.
- [x] 4.5 Run the full determinism suite (existing repeated-run bit-exact tests) unmodified to confirm no wall-clock leak was introduced; no new determinism test file needed since `_classify_shape` is a pure function with no time reads.

## Phase 5: Documentation

- [x] 5.1 Add a note to the PR description / `docs/NAUTILUS_BACKTESTER_USAGE.md` Cribado section (or existing cache-rebuild note location) that merging this change bumps the Nautilus `volume_profile.py` `code_hash`, requiring a `scripts/build_cache_nautilus.py` rebuild post-merge.
