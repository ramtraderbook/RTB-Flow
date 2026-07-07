# Tasks: Wire Order-Flow Signals to Their Consumers (P0)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~170-200 (YAML ~90 + tests ~60 + code ~40, minus ~54 deleted) |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | ask-on-risk (default) |
| Chain strategy | pending |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Full change (wiring + catalog fix + YAML + tests + docs) | PR 1 | Small additive wiring change, well under 400-line budget; single PR, no split needed |

## Phase 1: Core Wiring — value_area_state

- [x] 1.1 In `backend_nautilus/indicators/general/volume_profile.py`, add private helper `_value_area_state(price, vah, val)` mirroring the existing `_position()` helper: returns `"ABOVE_VA"` if `price > vah`, `"BELOW_VA"` if `price < val`, else `"INSIDE_VA"`; returns `None` if `price == 0`.
- [x] 1.2 In the same file's `get_indicators()`, inside the `if vp:` guard, for each of the 6 TFs (`4h`, `1D`, `1W`, `1M`, `6M`, `1Y`), add `value_area_state_{tf}` computed via `_value_area_state(price, vp["vah"], vp["val"])`, placed after the existing `_position` block.
- [x] 1.3 Delete `detect_breakout()` from `backend_nautilus/indicators/general/volume_profile.py` (confirmed zero call sites).
- [x] 1.4 Repeat 1.1-1.3 byte-identically in `backend/indicators/general/volume_profile.py` (same PR, same-commit requirement per design).
- [x] 1.5 Verify `value_area_state_{tf}` is absent (not `0.0`/`None`-as-default-state) when `vp` is falsy (warmup) in both files.

## Phase 2: Catalog Description Precedence Fix

- [x] 2.1 In `backend/generator/llm_designer/indicator_catalog.py:502`, change the generic filler fallback to `meta.get("desc") or meta.get("description") or ""`.
- [x] 2.2 Apply the identical fix at `backend/generator/llm_designer/indicator_catalog.py:571`.
- [x] 2.3 In `serialize_catalog_for_prompt` (around `:626-627`), unify the final fallback so precedence is `metadata desc > semantic_description > "(sin descripción)"` for both the `semantic_lookup` and classic (no-lookup) code paths. (Empirically already satisfied the spec's precedence once the build-time filler was dropped in 2.1/2.2 — see Deviations note in apply-progress; no further code edit needed at :626-627.)
- [x] 2.4 Confirmed `semantic_catalog.yaml` at `backend/llm/semantic_catalog.yaml` (spec's path was correct); added `value_area_state_{tf}` entries (family=volume_profile, role_hint=filter, horizon per-TF) with authored prose for all 6 TFs (4h/1D/1W/1M/6M/1Y).

## Phase 3: Reference YAML

- [x] 3.1 Created `backend/signals/strategies/cvd_divergence_reversal_long.yaml` mirroring `institutional_divergence_long.yaml` structure (v2.0): `direction: LONG`, `primary_timeframe: 1h`, `enabled: false`.
- [x] 3.2 Required conditions (AND): `cvd_divergence`@1h == `BULLISH`; `delta_ratio`@5m > 0.55; `oi_longs_entering`@1h == true. (Deviated from design's literal proposal — see Deviations note: design's proposed required set failed R02/R06/R03 empirically.)
- [x] 3.3 Optional conditions (`min_required: 1`): `value_area_state_1D` == `BELOW_VA`; `cvd_divergence_1h_strength` == `STRONG`; `cvd`@1h > 0; `price_above_vwap_session` == true.
- [x] 3.4 Added `exit_conditions`, `stop_loss`/`take_profit`, `position_size` (convergence-based), and `exit_config` blocks consistent with `institutional_divergence_long.yaml`.
- [x] 3.5 Self-validated the YAML against R01/R02/R03/R06 empirically via `validate_strategy_semantics()` — passes with zero errors/warnings (`is_valid=True`).

## Phase 4: Testing

- [x] 4.1 Extended `_CORE_KEYS` in `backend_nautilus/tests/test_volume_profile_cross_engine_parity.py` to include `value_area_state_4h` and `value_area_state_1D`.
- [x] 4.2 Created `backend/tests/test_catalog_precedence.py`: 5 unit tests asserting `desc > semantic_description > "(sin descripción)"` precedence, covering both the `semantic_lookup` present and absent (classic) paths. All pass.
- [x] 4.3 Added `backend/tests/test_disabled_strategy_excluded_from_evaluation.py`: loader/engine test confirming `cvd_divergence_reversal_long.yaml` parses successfully but is excluded from live/backtest evaluation because `enabled: false` (asserts against `engine.py:246,427` filtering). 3 tests, all pass.
- [x] 4.4 Ran `backend/tests/test_backtest_determinism.py` — 3/3 green with the new `value_area_state_{tf}` key.
- [x] 4.5 Ran existing `test_volume_profile_parity.py` — 15 passed, 2 skipped (no master data), 1 pre-existing unrelated failure (`test_5source_seed_correct`, missing local 1D kline data for the fixture date — confirmed pre-existing via git stash, unrelated to this change). Key list in that file filters by `vpoc_/vah_/val_` prefix excluding `_position`/`_tap` suffixes; `value_area_state_{tf}` doesn't match that prefix filter so no extension was needed there (cross-engine parity coverage is in test_volume_profile_cross_engine_parity.py instead, task 4.1).

## Phase 5: Documentation & Migration

- [x] 5.1 Documented the intrabar-flicker caveat for `value_area_state_{tf}` in `manual/INDICATOR_MODULES_3X.md` §2.4 (per-trade intrabar state like `_position`, NOT bar-stable like `cvd_divergence`).
- [x] 5.2 Noted in the same doc location that editing `backend_nautilus/indicators/general/volume_profile.py` bumps the Cribado cache `code_hash`, requiring a full cache rebuild (`build_cache_nautilus.py`) post-merge.
- [x] 5.3 Updated `docs/BACKTEST_INDICATOR_TIERS.md` Tier 1 indicator availability list to include `value_area_state_{tf}` with a cross-reference to the intrabar-flicker caveat.
