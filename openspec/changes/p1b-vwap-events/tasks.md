# Tasks: VWAP Event/State Signals (p1b-vwap-events)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~390 (design estimate, at budget) |
| 400-line budget risk | Medium |
| Chained PRs recommended | No |
| Suggested split | Single PR (size:exception) unless catalog+tests push over 400 |
| Delivery strategy | ask-on-risk |
| Chain strategy | size-exception |

Decision needed before apply: Yes
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: Medium

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Full feature (stretch + reclaim + slope, both engines, tests, catalog) | PR 1 (single) | Default path under size:exception |
| 2 (fallback, only if >400 lines) | PR1 = stretch (both engines) + catalog + parity test | PR 1 | Base = feature branch |
| 3 (fallback, only if >400 lines) | PR2 = reclaim + slope (both engines) + their unit tests | PR 2 | Base = PR 1 branch |

## Phase 1: Foundation — Constants, Pure Function, Tracker Class

- [x] 1.1 In `backend/indicators/general/vwap.py`, add module constants: `_SLOPE_N=3`, `_SLOPE_INTERVAL_S=300`, `_SLOPE_FLAT_DEADZONE_BPS=2.0`, `_RECLAIM_COOLDOWN_S=180`.
- [x] 1.2 In `backend_nautilus/indicators/general/vwap.py`, add identical constants (byte-identical values).
- [x] 1.3 In `backend/indicators/general/vwap_multiperiod.py`, add constants: `_SLOPE_N=3`, `_SLOPE_INTERVAL_S=3600`, `_SLOPE_FLAT_DEADZONE_BPS=2.0`, `_RECLAIM_COOLDOWN_S=300`.
- [x] 1.4 In `backend_nautilus/indicators/general/vwap_multiperiod.py`, add identical constants.
- [x] 1.5 Add `_ReclaimTracker` class to `backend/indicators/general/vwap.py`: fields `last_side`, `fire_side`, `fire_s`; method `update(price, vwap, now_s, cooldown_s)` — first-obs sets `last_side`, emits nothing; BELOW→ABOVE latches `LONG_RECLAIM`; ABOVE→BELOW latches `SHORT_RECLAIM`; always updates `last_side`; method `get(now_s, cooldown_s)` returns `fire_side` while `now_s - fire_s < cooldown_s`, else `None`; method `reset()` clears `last_side` (keep `fire_side`/`fire_s` semantics per design). CLARIFICATION vs literal design wording: a suppressed re-crossing during cooldown (opposite side observed while `now_s - fire_s < cooldown_s`) sets `fire_side = None` (invalidates the stale signal) rather than freezing the old value — this is required to satisfy spec.md's "Cooldown suppresses re-fire → None" scenario; see apply-progress for rationale.
- [x] 1.6 Mirror `_ReclaimTracker` verbatim in `backend_nautilus/indicators/general/vwap.py`.
- [x] 1.7 Add module-level pure function `_stretch(price, vwap, sd)` to `backend/indicators/general/vwap.py`: returns `None` if `vwap` is `None`/0 or `sd<=0`; else one of `NORMAL/STRETCHED_ABOVE_1SD/STRETCHED_ABOVE_2SD/STRETCHED_BELOW_1SD/STRETCHED_BELOW_2SD` from `price` vs `vwap±sd`/`vwap±2sd`.
- [x] 1.8 Mirror `_stretch()` verbatim in `backend_nautilus/indicators/general/vwap.py`.
- [x] 1.9 Reuse `_ReclaimTracker` and `_stretch` in `vwap_multiperiod.py` (both engines) — DUPLICATED (not imported) per the existing `_VwapTapTracker` module-boundary convention in this file; also added `_slope_trend()` duplicated the same way.

## Phase 2: Core Implementation — Wire Session (vwap.py, both engines)

- [x] 2.1 In `VWAPMultiPeriod.__init__` (`backend/indicators/general/vwap.py`), add `self._session_reclaim = _ReclaimTracker()` and `self._session_slope_buf = deque(maxlen=_SLOPE_N + 1)` and `self._session_slope_last_bucket = None`.
- [x] 2.2 In `update_trade()`, after computing session `vwap`/`sd`/`price`, call `self._session_reclaim.update(price, vwap, self._last_ts_s, _RECLAIM_COOLDOWN_S)`. (Uses local `now_s` gated by `now_s > 0`, which is what feeds `_last_ts_s`.)
- [x] 2.3 In `update_trade()`, compute `bucket = int(self._last_ts_s // _SLOPE_INTERVAL_S)`; if `bucket != self._session_slope_last_bucket` and `vwap` is not None, append `(bucket, vwap)` to `self._session_slope_buf` and set `self._session_slope_last_bucket = bucket`. Do this ONLY in `update_trade`, never in `get_indicators`.
- [x] 2.4 In `get_indicators()`, add `vwap_session_reclaim = self._session_reclaim.get(self._last_ts_s, _RECLAIM_COOLDOWN_S)`.
- [x] 2.5 In `get_indicators()`, add `vwap_session_stretch = _stretch(price, vwap, sd)` using the already-computed session values.
- [x] 2.6 In `get_indicators()`, compute `vwap_session_slope`: `None` if `len(self._session_slope_buf) < _SLOPE_N + 1`; else compare newest vs oldest sample, bps change vs `_SLOPE_FLAT_DEADZONE_BPS` → `RISING`/`FALLING`/`FLAT`. Implemented as `_slope_trend()` helper (testable, duplicated per file).
- [x] 2.7 Locate the session daily-reset method; clear `self._session_reclaim.reset()`, `self._session_slope_buf.clear()`, `self._session_slope_last_bucket = None`.
- [x] 2.8 Repeat 2.1–2.7 identically in `backend_nautilus/indicators/general/vwap.py`. (Nautilus's existing `MissingSimTimeError` fail-loud pattern is untouched by the new code — new logic reuses the same `_last_ts_s`/`now_s` values already validated by the pre-existing code path.)

## Phase 3: Core Implementation — Wire Weekly (vwap_multiperiod.py, both engines)

- [x] 3.1 In `MultiPeriodVWAPCalculator.__init__` (`backend/indicators/general/vwap_multiperiod.py`), add `self._weekly_reclaim = _ReclaimTracker()`, `self._weekly_slope_buf = deque(maxlen=_SLOPE_N + 1)`, `self._weekly_slope_last_bucket = None`.
- [x] 3.2 In `update_with_trade()`, call `self._weekly_reclaim.update(price, vwap, now_s, _RECLAIM_COOLDOWN_S)` using the existing sim-time source.
- [x] 3.3 In `update_with_trade()`, bucket-sample weekly VWAP into `self._weekly_slope_buf` on `int(now_s // _SLOPE_INTERVAL_S)` boundary change, same pattern as 2.3.
- [x] 3.4 In `get_indicators()`, add `vwap_weekly_reclaim`, `vwap_weekly_stretch` (via `_stretch`, using the already-correct None-on-warmup `_sd_bands`), and `vwap_weekly_slope` following the session pattern.
- [x] 3.5 Locate the weekly reset method; clear `self._weekly_reclaim.reset()`, `self._weekly_slope_buf.clear()`, `self._weekly_slope_last_bucket = None`.
- [x] 3.6 Repeat 3.1–3.5 identically in `backend_nautilus/indicators/general/vwap_multiperiod.py`.

## Phase 4: Testing

- [x] 4.1 Create unit tests for `_ReclaimTracker` (location: `backend_nautilus/tests/test_vwap_events_unit.py`): first observation → `None`; BELOW→ABOVE → `LONG_RECLAIM`; ABOVE→BELOW → `SHORT_RECLAIM`; re-crossing inside cooldown window (advance `now_s` by simulated deltas, never `time.sleep`) → suppressed (`None`); crossing after cooldown elapsed → fires again; `reset()` clears `last_side` so post-reset first obs doesn't false-fire. 7 tests, all passing.
- [x] 4.2 Add unit tests for slope: rising (`bps > deadzone`) → `RISING`; falling → `FALLING`; change within `±2.0bps` → `FLAT`; buffer with `< N+1` samples → `None`; reset clears buffer → next reads return `None` until refilled. 5 tests, all passing.
- [x] 4.3 Add unit tests for `_stretch`: each of the 5 zones from spec scenarios (incl. exact-boundary cases); `sd<=0`/`sd is None` → `None`; `vwap is None`/`0.0` → `None`. 6 tests, all passing.
- [x] 4.4 Extended the pre-existing `backend_nautilus/tests/test_vwap_cross_engine_parity.py` (this file already existed, covering session VWAP full-key-set Legacy↔Nautilus parity — the new session keys are automatically covered by its existing `assert set(leg.keys()) == set(nau.keys())` + per-key loop). Added 2 dedicated tests: session p1b keys with a crossing/slope-exercising scenario, and a NEW weekly Legacy↔Nautilus parity test for `MultiPeriodVWAPCalculator` (no such cross-engine test existed before for weekly — `test_vwap_multiperiod_parity.py` only compares Nautilus Actor vs Nautilus Calculator, not Legacy vs Nautilus). Both assert byte-identical `vwap_{period}_reclaim/_stretch/_slope`.
- [x] 4.5 Added a determinism-preserving scenario in `test_vwap_events_unit.py`: `_ReclaimTracker` and `_slope_trend` each run through an identical synthetic sequence twice (fresh instances), asserting bit-exact identical results.
- [ ] 4.6 Ran `pytest backend_nautilus/tests/test_backtest_determinism.py` — **BLOCKED by environment gap, not a code regression**: this test spawns `scripts/run_backtest_nautilus.py` as a subprocess reading real aggTrades from `<worktree>/data/`, but the isolated worktree (`C:/Users/ramir/p1bwt`) has no `data/` directory (gitignored, never copied into the worktree). All 8 sub-tests fail with `RuntimeError: Backtest failed with exit code 1` before reaching any VWAP logic. Verified via `git diff` that no `time.monotonic()`/`datetime.now()`/`backtest_mode` branches were introduced in the touched files (see 6.2) — the determinism *risk* from this change is None by inspection, but the actual gate could not be executed in this workspace.
- [x] 4.7 Ran the full existing VWAP-related suites for both engines: `test_vwap_parity.py` (13 passed, 4 skipped — skips are pre-existing, real-data-gated) and `test_vwap_multiperiod_parity.py` (13 passed, 4 skipped). One pre-existing test (`test_synthetic_byte_exact`) hard-coded `len(master_ind) == 48`; updated to `51` (48 pre-existing + 3 new weekly p1b keys) with a comment — this is an expected, additive count bump, not a hidden regression. Confirmed the untouched `0.0`-on-warmup session-band bug (`vwap.py:218-221`, pre-existing) does not propagate into any new key (verified via the fresh-run manual check in 6.1).

## Phase 5: Catalog and Docs

- [x] 5.1 Extended `backend/llm/semantic_catalog.yaml` `vwap_position` family with 6 new entries: `vwap_session_reclaim`, `vwap_session_stretch`, `vwap_session_slope`, `vwap_weekly_reclaim`, `vwap_weekly_stretch`, `vwap_weekly_slope` — each with enum values in `semantic_description`, an `interpretation` note, and explicit `null`-during-warmup semantics. YAML validated with `yaml.safe_load`.
- [x] 5.2 Created `backend/signals/strategies/p1b_vwap_session_reclaim_reference.yaml` with `enabled: false`, demonstrating a required condition on `vwap_session_reclaim == "LONG_RECLAIM"` (plus an optional `vwap_session_stretch == "NORMAL"` condition) for catalog/documentation purposes only — not activated, not backtested for edge.
- [x] 5.3 Added a note to `docs/NAUTILUS_BACKTESTER_USAGE.md` (Cribado cache rebuild rules list) stating the Cribado cache must be rebuilt post-merge via `build_cache_nautilus.py` because `code_hash` drifts in `backend_nautilus/indicators/general/vwap.py` and `vwap_multiperiod.py`.

## Phase 6: Verification

- [x] 6.1 Manually verified via a live `python -c` snapshot (`VWAPMultiPeriod` + one trade) that `vwap_session_reclaim`/`stretch`/`slope` are all `None` on a fresh run (correct warmup contract, never `0.0`/`False`). Weekly equivalents are covered by the same warmup-`None` code path (mirrored logic) and are asserted by the unit + parity tests above.
- [x] 6.2 Confirmed via `git diff | grep` that no `backtest_mode`/`time.monotonic`/`datetime.now` strings were introduced in any of the 4 touched indicator files — only reuse of the pre-existing `now_s`/`_last_ts_s` sim-time values.
- [x] 6.3 Re-checked final diff size: **~860 changed lines** (596 in tracked-file diffs + ~264 in 2 new files: unit test file + reference strategy YAML) — well past the 400-line budget estimated at design time (~390). Per the orchestrator's explicit delivery instruction (`single PR, size:exception, orchestrator-decided`), this was NOT split into the fallback Unit 2/3 chain; delivered as one PR under the accepted exception. Flagging the actual size here for the record since it materially exceeds the design-time estimate (catalog + 2 test files were larger than forecast).
