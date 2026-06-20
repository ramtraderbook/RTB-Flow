# Tasks — nautilus-cache-hash-wallclock-fidelity

Source: `design.md` (fresh-reviewed, gate PASSED) + specs in `specs/nautilus-cache-contract/`,
`specs/fidelity/`, `specs/cache-key-integrity/`. Each task names exact files, the change, and the
verification command/assertion. Tasks are grouped by Tier; within a Tier, sequential unless marked
**[parallel]**. Tests stay with the code they verify, per `work-unit-commits` skill.

Strict TDD status: not flagged active for this project in `sdd-init`; tasks below default to
Standard Mode (write/extend the code, then the test in the same work unit, run before commit).

---

## Tier 1 — Extend `code_hash` named-file list (cache invalidation timing)

Spec: `specs/nautilus-cache-contract/spec.md`. Goal G1. Risk R4 (intended one-time rebuild, no
action needed at merge).

### T1.1 — Append 5 named files to `_compute_hash_for_backend_nautilus()` [x]

- **File**: `backend_nautilus/backtest/cache.py:170-178` (the fixed-order named-file loop).
- **Change**: append, in this exact order, after the existing 5 entries
  (`bar_snapshot_actor.py`, `engine_runner.py`, `registry/adapter.py`, `data/catalog_helpers.py`,
  `actor_planner.py`):
  1. `backend_nautilus/indicators/base_accumulator_actor.py`
  2. `backend_nautilus/data/klines.py`
  3. `backend_nautilus/data/klines_1d.py`
  4. `backend_nautilus/data/oi_lookup.py`
  5. `backend_nautilus/backtest/cache_build_core.py`
- **Why this order/placement**: `cache.py:163` already sorts the `rglob`'d indicator subdir
  files; the named-file loop at `:170-178` appends in fixed *source* order (not sorted) — preserve
  that pattern so the hash stays stable across machines and runs (no `set` iteration).
- **Update the docstring** above the function (the comment block ending `:150`) to mention the 5
  new files and why each shapes cached/seeded values (base class for 15/19 actors; OHLCV/OI
  warmup seeding; cache chunking/warmup-window math) — mirror the existing docstring style for
  `actor_planner.py`/`catalog_helpers.py`.
- **Verify**: `specs/nautilus-cache-contract/spec.md` scenario "Modifying an out-of-scope
  storage/orchestration file does not invalidate the cache" must still hold for
  `nautilus_cache.py`, `simulator.py`, `metrics.py` (i.e. do NOT add those).

### T1.2 — Unit test: each newly-hashed file bumps `code_hash` [depends on T1.1] [x]

- **File**: add to `backend_nautilus/tests/test_cache_warmup_metadata.py` (existing file already
  touched in this branch per git status) or a new `backend_nautilus/tests/test_cache_hash_coverage.py`
  if a cleaner home is preferred — keep it next to existing `code_hash` tests if one exists.
- **Test cases** (one per new file, can be parametrized):
  - Compute `code_hash` baseline.
  - Mutate (append a no-op comment byte, then restore) each of the 5 new files in turn:
    `base_accumulator_actor.py`, `data/klines.py`, `data/klines_1d.py`, `data/oi_lookup.py`,
    `backtest/cache_build_core.py`.
  - Assert the recomputed `code_hash` differs from baseline for each mutation.
  - Restore original file content in a `finally`/fixture teardown — do not leave the repo dirty.
- **Regression guard case**: mutate a file in `indicators/general/` (already covered by `rglob`)
  and assert `code_hash` still differs — locks scenario "Modifying an already-covered indicator
  subdir still invalidates the cache".
- **Negative case**: mutate `backend_nautilus/backtest/nautilus_cache.py` (out-of-scope
  orchestration file) and assert `code_hash` is UNCHANGED — locks the out-of-scope scenario.
- **Verify**: `pytest backend_nautilus/tests/test_cache_hash_coverage.py -v` (or wherever placed)
  all green.

**Tier 1 work unit**: T1.1 + T1.2 as one commit — `feat(nautilus-cache): extend code_hash to cover base_accumulator_actor, data/klines*, oi_lookup, cache_build_core`.

---

## Tier 2a — Fail-loud on missing sim-time (remove wall-clock fallback)

Spec: `specs/fidelity/spec.md`. Goal G2. Risks R1, R2. Each calculator file is its own work unit —
they are independent of each other and can be committed/reviewed separately.

### T2a.0 — Add `MissingSimTimeError` [no dependents block on this, but land first] [x]

- **File**: choose a shared location already imported by all affected calculators — recommend
  `backend_nautilus/indicators/errors.py` if it exists, otherwise add a small new module
  `backend_nautilus/indicators/exceptions.py` with:
  ```python
  class MissingSimTimeError(ValueError):
      """Raised when a calculator receives no sim-time and has no prior _last_ts_s.

      The actor seam (e.g. vwap_actor.py, sweep_actor.py) always injects
      tick.ts_event in both backtest and live. A calculator reaching this error
      indicates a wiring bug, not a legitimate missing-time path.
      """
  ```
- **Verify**: importable from all 9 affected calculator files without circular import errors.

### T2a.1 — `indicators/general/vwap.py` [parallel after T2a.0] [x]

- **`update_trade` (`:129-136`)**: replace
  ```python
  now = (
      datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
      if ts_ms
      else datetime.now(timezone.utc)
  )
  ```
  with a raise when `ts_ms` is falsy:
  ```python
  if not ts_ms:
      raise MissingSimTimeError("vwap.update_trade: trade['timestamp'] is missing or zero")
  now = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc)
  ```
- **`get_indicators` (`:187-192`)**: keep the `_last_ts_s` preference; replace ONLY the
  `datetime.now(timezone.utc).timestamp()` else-branch with a raise:
  ```python
  if self._last_ts_s <= 0:
      raise MissingSimTimeError("vwap.get_indicators: no prior sim-time seeded (_last_ts_s <= 0)")
  now_s = self._last_ts_s
  ```
- **Test**: add `test_update_trade_raises_on_missing_timestamp` and
  `test_get_indicators_raises_when_never_seeded` to `backend_nautilus/tests/test_vwap_parity.py`
  (or its sibling unit test file if calculator unit tests live separately from parity tests).
- **Verify**: `pytest backend_nautilus/tests/test_vwap_parity.py -v` green; new raise tests pass.

### T2a.2 — `indicators/general/vwap_multiperiod.py` [parallel after T2a.0] [x]

- **Scope is narrow** — touch ONLY `update_with_trade` (`:322-327`) and `get_indicators` (`:471`).
- **DO NOT TOUCH** `initialize()`/`update_daily()` wall-clock calls at `:163,180,210,246,399,420,446`
  — these are live-only REST rollover helpers never reached from the actor
  (`vwap_multiperiod_actor.py:8,20` does not call them). They remain wall-clock by design.
- **`update_with_trade` (`:322-327`)**: same pattern as T2a.1 — keep `_last_ts_s` preference,
  replace only the final wall-clock else with a raise.
- **`get_indicators` (`:471`)**: replace
  `now_s = self._last_ts_s if self._last_ts_s > 0 else datetime.now(timezone.utc).timestamp()`
  with raise-on-`<=0`.
- **Test**: add raise-on-missing-time cases to `backend_nautilus/tests/test_vwap_multiperiod_parity.py`,
  scoped to `update_with_trade`/`get_indicators` only. Add a separate test asserting
  `initialize()`/`update_daily()` STILL use wall-clock unchanged (regression guard that Tier 2a did
  not touch the live REST helpers).
- **Verify**: `pytest backend_nautilus/tests/test_vwap_multiperiod_parity.py -v` green.

### T2a.3 — `indicators/orderflow/sweep.py` [parallel after T2a.0] [x]

- **`snapshot_window` (`:214`)** and **`get_all_indicators` (`:298`)**: replace
  `now_ts = now_ts_s if now_ts_s is not None else time.time()` (and the `:298` `now_ts_ms`
  variant with `time.time() * 1000`) with raise-on-`None`.
- **Test**: add raise-on-`None` cases to `backend_nautilus/tests/test_sweep_parity.py`.
- **Verify**: `pytest backend_nautilus/tests/test_sweep_parity.py -v` green.

### T2a.4 — `indicators/orderflow/aggressive.py` [parallel after T2a.0] [x]

- **4 sites**: `:254,319,346,401`, all the same pattern
  `now_ts = now_ts_s if now_ts_s is not None else time.time()`. Replace each with raise-on-`None`.
- **Test**: add raise-on-`None` cases (one per affected method) to
  `backend_nautilus/tests/test_aggressive_parity.py`.
- **Verify**: `pytest backend_nautilus/tests/test_aggressive_parity.py -v` green.

### T2a.5 — `indicators/orderflow/trapped.py` [parallel after T2a.0] [x]

- **1 site**: `:196`, `now_ts = now_ts_s if now_ts_s is not None else time.time()`. Replace with
  raise-on-`None`.
- **Test**: add raise-on-`None` case to `backend_nautilus/tests/test_trapped_parity.py`.
- **Verify**: `pytest backend_nautilus/tests/test_trapped_parity.py -v` green.

### T2a.6 — `indicators/general/volume_profile.py` [parallel after T2a.0] [x]

- **2 sites**: `:512` and `:931`, both `now_dt = datetime.now(timezone.utc)` reached only when the
  sim-time argument is absent (per design D2 evidence). Replace each with raise-on-missing-input
  per the local guard already in place at each site (mirror whatever `if`/`else` currently guards
  the wall-clock branch).
- **Test**: add raise-on-missing-sim-time cases to
  `backend_nautilus/tests/test_volume_profile_parity.py`, one per site (age-calc path at `:931`
  and the other at `:512`).
- **Verify**: `pytest backend_nautilus/tests/test_volume_profile_parity.py -v` green.

### T2a.7 — `indicators/orderflow/footprint.py` [parallel after T2a.0] [x]

- **1 site**: `:111`, `now_dt = datetime.now(timezone.utc)`. Replace with raise-on-missing-input.
  (Line `:525` is a comment only — do not touch.)
- **Test**: add raise-on-missing-sim-time case to `backend_nautilus/tests/test_footprint_parity.py`.
- **Verify**: `pytest backend_nautilus/tests/test_footprint_parity.py -v` green.

### T2a.8 — `indicators/general/price_levels.py` [parallel after T2a.0] [x]

- **`initialize_from_klines` (`:154-171`, the seed-path method)**: replace the
  `ref_now = datetime.fromtimestamp(...) if last_ts else datetime.now(timezone.utc)` branch
  (`:166-170`) with a raise-on-missing-`last_ts`.
  - **Document inline (docstring/comment) that this raise's safety is grounded in a DIFFERENT
    invariant than the actor-injection guarantee used everywhere else in Tier 2a**: this method is
    reached via the kline-aggregation seed path, where `last_ts = klines[-1].get("timestamp", 0)`
    is itself derived from `backend_nautilus/data/klines_1d.py:85`
    (`timestamp = day_key * 86_400_000`), which is **always > 0** for any real trading day. Do NOT
    conflate this with the `tick.ts_event` actor-injection argument that the other 8 calculators in
    Tier 2a rely on — there is no live actor tick involved in this seed path at all.
- **`update` (`:173-184`)**: replace the `now = ... if ts_ms else datetime.now(timezone.utc)`
  branch (`:179-183`) with raise-on-missing-`ts_ms` — this one IS reached via the actor-injected
  `tick.ts_event`, same invariant as the other calculators.
- **Test**: add to `backend_nautilus/tests/test_price_levels_parity.py`:
  - raise case for `initialize_from_klines` when given a kline with `timestamp` falsy (synthetic,
    since real klines never hit this — document that in the test docstring).
  - raise case for `update` when `ts_ms` is `None`/`0` and no prior state.
- **Verify**: `pytest backend_nautilus/tests/test_price_levels_parity.py -v` green.

### T2a.9 — `signals/market_mode.py` [parallel after T2a.0] [x]

- **1 site**: `:82`,
  `self.mode_since = now_ms if now_ms is not None else datetime.now(timezone.utc).timestamp() * 1000`.
  Replace with raise-on-`None`.
- **Test**: add raise-on-`None` case to `backend_nautilus/tests/test_signal_parity.py` (or the
  market-mode-specific test file if one exists separately).
- **Risk R2 check**: confirm via `test_signal_parity.py` (and a manual trace of the signal engine
  call sites into `market_mode.py`) that the signal evaluation path ALWAYS passes `now_ms`
  end-to-end before this raise can ever fire in practice. If any internal call is found that
  legitimately omits `now_ms`, STOP and re-scope this task to only the published-value call path,
  flagging the gap back to design before merging.
- **Verify**: `pytest backend_nautilus/tests/test_signal_parity.py -v` green; signal-path trace
  documented in the commit message or PR description.

### T2a.10 — Shrink the AST scanner allowlist [depends on T2a.1–T2a.9 all landed] [x]

- **File**: `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py:48-60`.
- **Remove these entries** (their only banned call was the now-removed fallback — confirmed by
  source inspection during tasks authoring, zero banned calls remain after T2a.1–T2a.9):
  - `"backend_nautilus/signals/market_mode.py"`
  - `"backend_nautilus/indicators/general/volume_profile.py"`
  - `"backend_nautilus/indicators/orderflow/aggressive.py"`
  - `"backend_nautilus/indicators/orderflow/trapped.py"`
  - `"backend_nautilus/indicators/orderflow/sweep.py"`
  - `"backend_nautilus/indicators/orderflow/footprint.py"`
  - `"backend_nautilus/indicators/general/vwap.py"`
  - `"backend_nautilus/indicators/general/price_levels.py"`
- **KEEP these entries unchanged**:
  - `"backend_nautilus/indicators/general/vwap_multiperiod.py"` — REST init helpers at
    `:163,180,210,246,399,420,446` remain (out of scope, untouched by T2a.2).
  - `"backend_nautilus/backtest/nautilus_cache.py"` — perf telemetry, not a decision path.
  - `"backend_nautilus/backtest/report.py"` — filesystem/report naming timestamp only.
- **Verify**: `pytest backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -v` —
  `test_no_wall_clock_calls_in_backtest_decision_paths_with_allowlist` passes with the shrunk
  allowlist (i.e. the AST scanner finds ZERO banned calls in the 8 cleaned files, proving the
  fallback removal was complete) AND `test_wall_clock_monkeypatch_bounded_replay` still passes
  (50k-tick bounded replay with monkeypatched `time.time`/`time.monotonic`/`datetime.now` raising,
  completes without hitting any of them).

### T2a.11 — Determinism regression check [depends on T2a.1–T2a.10] [x]

- **Run**: `pytest backend/tests/test_backtest_determinism.py -v` — must stay green, byte-identical
  output, since Tier 2a only changes failure behavior on an already-dead branch.
- **No code change** — this is a verification-only task. If it fails, STOP — it means a calculator
  path is live that the design evidence claimed was dead; escalate before continuing.

**Tier 2a work units**: T2a.0 lands first (small, shared). T2a.1–T2a.9 are independent per-file
work units (commit per calculator: `fix(nautilus-fidelity): vwap.py raises on missing sim-time
instead of wall-clock fallback`, etc.) — each can be its own PR slice if chained delivery is
chosen. T2a.10 (allowlist shrink) and T2a.11 (determinism check) MUST land after all 9 calculator
fixes are in, as the closing work unit for the tier.

---

## Tier 2b — Cache-context-scoped canonical-plan guard in shared builder

Spec: `specs/cache-key-integrity/spec.md`. Goal G3. Risk R3.

### T2b.1 — Add `cache_build` kwarg to `build_raw_actors_and_strategy()` [x]

- **File**: `backend_nautilus/backtest/engine_runner.py:793-813` (signature + docstring).
- **Change**: add `cache_build: bool = False` as the last keyword parameter. Inside the function
  body, before actor construction begins, add:
  ```python
  if cache_build:
      from backend_nautilus.backtest.cache_build_core import assert_full_canonical_plan
      assert_full_canonical_plan(actor_plan)
  ```
- **Update the docstring** to state: "If `cache_build=True`, the actor plan is asserted to be the
  full canonical 19-actor `FULL_ACTOR_ORDER` before any actor is constructed; cache builders set
  this, backtest and live do not."
- **Verify**: `assert_full_canonical_plan` import resolves without circularity (it already lives in
  `cache_build_core.py`, which is now also a Tier 1 hashed file — no new import cycle expected
  since `cache_build_core.py` does not import `engine_runner.py`; confirm with a quick
  `python -c "import backend_nautilus.backtest.engine_runner"` smoke check).

### T2b.2 — Wire `cache_build=True` at the two existing cache builder call sites [depends on T2b.1] [x]

- **File 1**: `scripts/build_cache_nautilus.py:284-289` — add `cache_build=True` to the
  `build_raw_actors_and_strategy(...)` call. This builder already calls
  `assert_full_canonical_plan(plan)` at `:213` before this call — the new kwarg makes the shared
  seam itself authoritative too (belt-and-suspenders), per design D3.
- **File 2**: `backend_nautilus/backtest/nautilus_cache.py:365` (per design's reference to the
  cache-build facade builder, which already asserts at `:331`) — add `cache_build=True` to its
  `build_raw_actors_and_strategy(...)` call.
- **Do NOT touch**:
  - `scripts/run_backtest_nautilus.py:1356` — backtest caller, passes a legitimately reduced
    dependency plan; must NOT receive `cache_build=True`.
  - `scripts/run_live_nautilus.py:1442` — live caller, full plan but `cache_build=False` is
    correct (no cache artifact produced here).
  - `backend_nautilus/backtest/cache_verify.py:248` — the 5th caller of
    `build_raw_actors_and_strategy`, read-only verification path. It does NOT write a cache
    artifact, consistent with the existing comment at `build_cache_nautilus.py:214-215` explaining
    why `cache_verify.py` is exempt from the builder-level guard. Leave its call with no
    `cache_build` kwarg (defaults to `False`).
- **Verify**: grep confirms exactly 2 call sites now pass `cache_build=True` and the other 3
  callers (`run_backtest_nautilus.py`, `run_live_nautilus.py`, `cache_verify.py`) are unchanged.

### T2b.3 — Tests for the shared-seam guard [depends on T2b.1, T2b.2] [x]

- **File**: extend the existing actor-order/CI-gate test
  (`backend_nautilus/tests/test_actor_order_live_gate.py` or equivalent — check for the file
  referenced by recent commit `b2aa411` "S2 CI gate for live actors_list vs FULL_ACTOR_ORDER"; if a
  dedicated `cache_build_core` guard test file exists, add there instead) with:
  - **Canonical plan + `cache_build=True`**: `build_raw_actors_and_strategy(..., actor_plan=full_actor_plan(), cache_build=True)`
    does NOT raise.
  - **Reduced plan + `cache_build=True`**: passing fewer than 19 actors raises
    `CacheBuildPlanError` before any actor is constructed.
  - **Reordered plan + `cache_build=True`**: same 19 actors, different order, raises
    `CacheBuildPlanError`.
  - **Reduced plan + `cache_build=False` (default)**: does NOT raise — locks that backtest's
    legitimate reduced-plan path is unaffected.
  - **`None` plan + `cache_build=True`**: raises (covers the `getattr(plan, "actors", [])` → `[]`
    → mismatch path noted in design D3).
- **Verify**: new tests pass; existing actor-order CI gate test from commit `b2aa411` still passes
  unmodified (no double-guard regression for `run_live_nautilus.py`).

### T2b.4 — Regression check on the two existing cache builders [depends on T2b.2, T2b.3] [x]

- **Run**: whatever integration/smoke test currently exercises
  `scripts/build_cache_nautilus.py` and `backend_nautilus/backtest/nautilus_cache.py` end-to-end
  (e.g. a short single-day cache build in CI, if one exists — check
  `backend_nautilus/tests/test_cache_warmup_metadata.py` and neighboring cache test files for the
  closest existing coverage).
- **Verify**: build proceeds exactly as before — calling `assert_full_canonical_plan` twice
  (once at the existing pre-call site, once inside the builder via the new kwarg) on an
  already-canonical plan is a no-op, no new failure introduced.

**Tier 2b work unit**: T2b.1 + T2b.2 + T2b.3 as one commit (`feat(nautilus-cache): enforce
full-canonical-plan guard in shared actor builder for cache-build callers`); T2b.4 is a
verification-only follow-up, can be folded into the same commit if the existing test suite already
covers it.

---

## Final integration check (all tiers)

### TF.1 — Full Nautilus hard-gate suite + determinism gate

- **Run, in order**:
  1. `pytest backend_nautilus/tests/test_no_wall_clock_backtest_paths.py -v`
  2. `pytest backend_nautilus/tests/test_vwap_parity.py backend_nautilus/tests/test_vwap_multiperiod_parity.py backend_nautilus/tests/test_sweep_parity.py backend_nautilus/tests/test_trapped_parity.py backend_nautilus/tests/test_aggressive_parity.py backend_nautilus/tests/test_volume_profile_parity.py backend_nautilus/tests/test_footprint_parity.py backend_nautilus/tests/test_price_levels_parity.py -v`
  3. `pytest backend_nautilus/tests/test_signal_parity.py -v`
  4. Cache hash coverage test from T1.2
  5. Shared-seam guard tests from T2b.3
  6. `pytest backend/tests/test_backtest_determinism.py -v`
  7. If `test_run_fidelity_gates.py` exists in `backend_nautilus/tests/`, run it too (per design
     Migration/Rollout step 2).
- **All must be green** before this change is considered apply-complete. Do NOT trigger a cache
  rebuild as part of this change — the operator rebuilds on his own schedule per CLAUDE.md cache
  lifecycle (design Migration/Rollout step 3).

---

## Review Workload Forecast

**Estimated changed lines** (production code, rough order-of-magnitude per task, additions +
deletions combined):

| Tier | Files touched | Est. prod lines | Est. test lines |
|---|---|---|---|
| Tier 1 (T1.1) | `cache.py` (1 file) | ~15 | — |
| Tier 1 (T1.2) | new/extended test file | — | ~60-90 |
| Tier 2a (T2a.0) | new exceptions module | ~10 | — |
| Tier 2a (T2a.1–T2a.9) | 9 calculator files, 1-4 sites each | ~90-130 (≈10-15/site × ~13 sites) | ~150-200 (1-2 raise tests × 9 files) |
| Tier 2a (T2a.10) | allowlist test file | ~10 (deletions) | — |
| Tier 2b (T2b.1–T2b.2) | `engine_runner.py` + 2 call sites | ~20 | — |
| Tier 2b (T2b.3) | actor-order/guard test file | — | ~60-80 |

**Total estimate**: prod ≈ 145-185 lines, test ≈ 270-370 lines, combined ≈ 415-555 changed lines
across **13 distinct files** (cache.py, exceptions module, 9 calculator files, engine_runner.py,
2 call-site files, 2 test files for allowlist/guard, plus per-calculator test file edits — 16+
files total counting tests).

**400-line budget risk: High.** The combined estimate sits at or above the 400-line single-PR
threshold, and the work naturally decomposes into 3 independent tiers (Tier 1, Tier 2a, Tier 2b)
with Tier 2a further decomposing into 9 independent per-calculator work units.

**Chained PRs recommended: Yes.** Suggested slicing, each independently mergeable and revertable:
1. PR 1 — Tier 1 (T1.1 + T1.2): cache hash extension. Smallest, lowest risk, self-contained.
2. PR 2 — Tier 2b (T2b.1–T2b.4): shared-seam guard. Independent of Tier 2a, ~80-100 lines.
3. PR 3..N — Tier 2a, either as one PR (~440-530 lines, still over budget) or split further into
   2-3 PRs grouping calculators (e.g. "VWAP family" = vwap.py + vwap_multiperiod.py; "OrderFlow
   family" = sweep.py + aggressive.py + trapped.py + footprint.py; "remaining" = volume_profile.py
   + price_levels.py + market_mode.py + allowlist shrink T2a.10 + determinism check T2a.11). The
   allowlist shrink (T2a.10) MUST be the last commit in whichever PR contains it, since it depends
   on all 9 calculator fixes landing first — if Tier 2a is split across multiple PRs, T2a.10 moves
   to the final Tier 2a PR in the stack.

**Decision needed before apply: Yes.** The orchestrator must resolve `delivery_strategy` (and
`chain_strategy` if chained/stacked) before `sdd-apply` starts Tier 2a, because the per-calculator
work units only make sense as independently reviewable PRs if a chain strategy is chosen up front
— retrofitting a stack after monolithic implementation would require re-splitting commits.
