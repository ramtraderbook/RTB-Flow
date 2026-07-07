# Tasks: Volume Profile Enrichment (P1a)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~280-320 |
| 400-line budget risk | Medium (catalog-heavy: 24 entries dominate) |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | single-pr |
| Chain strategy | size-exception |

Decision needed before apply: Yes
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: Medium

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Full enrichment (both engines + tests + catalog) | PR 1 | Additive-only, git-revert-safe; stays as one PR under `size:exception` if it tips past 400 lines |

## Phase 1: Nautilus Engine — Helpers + Wiring

- [x] 1.1 In `backend_nautilus/indicators/general/volume_profile.py`, add module constants `HVN_MIN_VPOC_FRACTION = 0.30` and `LVN_MAX_VPOC_FRACTION = 0.20` near existing module-level constants.
- [x] 1.2 Add pure helper `_pct_diff(price: float, level: float) -> float | None` — returns `None` if `not level or not price`, else `(price - level) / level * 100`.
- [x] 1.3 Add pure helper `_find_nearest_nodes(profile: dict, price: float) -> tuple[float | None, float | None]` — `sorted_levels = sorted(profile.items())`; `(None, None)` if `len(sorted_levels) < 3` or `vpoc_vol <= 0`; interior-only (`i` in `1..n-2`) local-max/min scan with strict `>`/`<` on both neighbors (window=1, no price-gap awareness); edges never qualify; HVN candidate requires `vol[i] >= HVN_MIN_VPOC_FRACTION * vpoc_vol`; LVN candidate requires `vol[i] <= LVN_MAX_VPOC_FRACTION * vpoc_vol`; select nearest-to-`price` via `min(candidates, key=lambda p: abs(price - p))` (ties resolve to lower price via `min()`'s first-occurrence-on-tie behavior over the ascending-sorted sequence); return `(None, None)` per side when no qualifying candidate exists.
- [x] 1.4 Inside the trade-based `if vp:` block (`4h`/`1D`/`1W` loop) and the kline-based `if vp:` block (`1M`/`6M`/`1Y` loop), add the 4 keys per the design wiring snippet: `price_vs_vpoc_{tf}_pct`, `price_vs_vah_{tf}_pct` via `_pct_diff`; `hvn_nearest_{tf}`, `lvn_nearest_{tf}` via `_find_nearest_nodes(calc._profile, price)`.
- [x] 1.5 Confirm no wall-clock read (`time.time()`, `datetime.now()`, `time.monotonic()`) was introduced anywhere in 1.1-1.4; all timing derives from existing sim-time (`self._current_ts_ms`/loop throttle) already driving the file.

## Phase 2: Legacy Engine — Byte-Identical Mirror

- [x] 2.1 In `backend/indicators/general/volume_profile.py`, add the same 2 constants (`HVN_MIN_VPOC_FRACTION`, `LVN_MAX_VPOC_FRACTION`) with identical values.
- [x] 2.2 Add byte-identical `_pct_diff` helper (same body as 1.2).
- [x] 2.3 Add byte-identical `_find_nearest_nodes` helper (same body as 1.3).
- [x] 2.4 Wire the same 4 keys inside both `if vp:` blocks (trade-based + kline-based loops) in this file, identical to 1.4.
- [x] 2.5 Diff `backend/indicators/general/volume_profile.py` against `backend_nautilus/indicators/general/volume_profile.py` for the added lines only — confirm the added helper bodies and wiring lines are textually identical (module-level differences elsewhere in the file are expected).

## Phase 3: Tests

- [x] 3.1 Extend `_CORE_KEYS` in `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` with `price_vs_vpoc_{tf}_pct`, `price_vs_vah_{tf}_pct`, `hvn_nearest_{tf}`, `lvn_nearest_{tf}` for `tf` in `4h` and `1D`.
- [x] 3.2 Create `backend_nautilus/tests/test_volume_profile_nodes.py` with unit tests for `_find_nearest_nodes` on synthetic profile dicts: clear peak → returns HVN price; clear trough → returns LVN price; flat profile (uniform volume) → `(None, None)`; monotonic profile → `(None, None)`; `<3` bins → `(None, None)`; a local max/min below/above its respective gate fraction → excluded (ignored, not returned); tie between two equidistant candidates → resolves to the lower price.
- [x] 3.3 In the same file, add unit tests for `_pct_diff`: known `(price, level)` pair → exact expected percentage; `level=0` → `None`; `level=None` → `None`; `price=None`/falsy → `None`.
- [x] 3.4 Run `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` and `backend_nautilus/tests/test_volume_profile_nodes.py`, confirm all green.
- [x] 3.5 Run `backend/tests/test_backtest_determinism.py`, confirm it stays green (no wall-clock leak introduced by 1.1-2.4).

## Phase 4: Catalog + Docs

- [x] 4.1 In `backend/llm/semantic_catalog.yaml`, add 24 terse entries (`price_vs_vpoc_{tf}_pct`, `price_vs_vah_{tf}_pct`, `hvn_nearest_{tf}`, `lvn_nearest_{tf}` × 6 TFs: `4h`, `1D`, `1W`, `1M`, `6M`, `1Y`) under `family: volume_profile`, no `interpretation` block (keep terse per design budget).
- [x] 4.2 Add a short docs note (in the PR description or `docs/NAUTILUS_STATUS.md` changelog line, per repo convention) stating: Cribado cache rebuild is required post-merge (`build_cache_nautilus.py`) because `code_hash` drift invalidates the existing cache — these files live under `backend_nautilus/indicators/general/`. (Added to `docs/BACKTEST_INDICATOR_TIERS.md` Volume Profile bullet, since that doc already documents this indicator family's coverage and has no separate changelog section.)
