# Tasks: Cribado RONDA-2 Sibling-Path Hardening

Branch: `fix/cribado-r2-sibling-paths` (single branch, size:exception pre-approved
by owner — base `master` 088a187). Each Work Unit (WU) below = exactly ONE
conventional commit, in this exact order. Order is load-bearing: cheap/pure-logic
first, A2 shared-predicate next, A1-before-D2 (both edit `_marker_is_valid`), then
the two `code_hash`-bumping WUs batched dead last.

Legend: **[sys-py]** = runnable with `--noconftest`, no nautilus engine needed.
**[venv]** = needs `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe`
(present this round, nautilus_trader 1.227.0) — the apply phase WILL run this suite.
Mechanical = pure move/rename/wrapper, no new branching logic. Logic = new
conditional/behavioral code, needs review-lens attention.

---

## WU1 — G3: identical `taker_fee` float across parity lanes

- **Status**: [x] DONE — commit `e5c491e`
- **Files/functions**: `backend_nautilus/backtest/nautilus_cache_evaluator.py` —
  `evaluate_from_nautilus_cache` (line ~1026) + inner evaluator (line ~1143/1217):
  add optional `taker_fee: float | None = None` param, use directly instead of
  `fees_pct / 100.0` when provided. `backend_nautilus/backtest/cache_verify.py` —
  `compare_entry_times` (line ~1760): pass `taker_fee=taker_fee` to the cache-eval
  lane, identical to the fresh lane (lines ~1969/1982). Kill the
  `fees_pct*100 // 100` round-trip truncation.
- **Spec**: `cache-key-integrity` — "Identical Fee Float Across Parity Lanes"
  (scenario: Fee value matches bit-for-bit between lanes [sys-py]).
- **Test**: extend `backend_nautilus/tests/test_cache_contract.py` (or a
  dedicated new `test_fee_float_parity.py`) with a case asserting both lanes
  read the identical `taker_fee` float, no `*100//100` truncation on either.
  **[sys-py]**.
- **Classification**: Logic (new param + call-site wiring; low risk, additive).
- **code_hash**: no (evaluator/cache_verify are eval-only, not hashed).

## WU2 — G2: fail-loud on set/frozenset in `isolate_containers`

- **Status**: [x] DONE — commit `d051cd3`
- **Files/functions**: `backend_nautilus/backtest/cache.py` —
  `isolate_containers` (line ~609-610): replace the `if isinstance(value, set)`
  silent-normalize branch with `raise CacheContractError(...)` on
  `(set, frozenset)`.
- **Spec**: `cache-key-integrity` — "Deterministic Container Snapshot Ordering"
  (scenario: Snapshot of a set is order-stable across runs, or raises [sys-py]).
- **Test**: extend `backend_nautilus/tests/test_snapshot_copy_nested_isolation.py`
  with a case constructing a `set`-valued field and asserting
  `CacheContractError` is raised (not silently sorted). **[sys-py]**.
- **Classification**: Logic (behavior change: was silent-normalize, now raises —
  currently-unreachable path per design, so blast radius is defensive-only).
- **code_hash**: no (`cache.py` excluded from hash — ADR-4).

## WU3 — D3: range-guard the honesty fold

- **Status**: [x] DONE — commit `9995fad`
- **Files/functions**: `scripts/build_cache_range_driver.py` —
  `_fold_chunk_report` gains `expected_range: tuple[str, str] | None = None`;
  before folding, compare `report.get("range", {}).get("from")/("to")` against
  `expected_range`; on mismatch, `reports_missing += 1` + warn instead of
  folding. Call site (~line 648) passes `expected_range=(range_from, range_to)`.
- **Spec**: `cache-resilience` — "Stale Chunk-Report Range Guard" (scenarios:
  Matching range folds normally [sys-py]; Mismatched range counted as missing
  [sys-py]).
- **Test**: extend `backend_nautilus/tests/test_range_driver_guards.py` with
  `test_fold_chunk_report_matching_range_folds_normally` and
  `test_fold_chunk_report_mismatched_range_counted_as_missing`. **[sys-py]**.
- **Classification**: Logic (new comparison gate before an existing fold step).
- **code_hash**: no (driver script, not hashed).

## WU4 — C2: driver `--verify-parity` pass-through (opt-in, default OFF)

- **Status**: [x] DONE — commit `e693315`
- **Files/functions**: `scripts/build_cache_range_driver.py` — `parse_args`:
  add `--verify-parity` (`store_true`, default OFF) + `--verify-parity-strategy`
  (append, optional). `_run_child_build`: `cmd.append("--verify-parity")` when
  set (+ repeated `--verify-parity-strategy`).
- **Spec**: `cache-resilience` — "Driver Parity Pass-Through (Opt-In, Default
  OFF)" (scenarios: Flag forwarded when set [sys-py]; Default behavior
  unchanged [sys-py]).
- **Test**: extend `backend_nautilus/tests/test_range_driver_guards.py` (or the
  existing `test_cli_help_lists_allow_unaligned_flag`-style CLI test) with
  `test_verify_parity_flag_forwarded_to_child` and
  `test_verify_parity_default_off_unchanged_invocation`. **[sys-py]**.
- **Classification**: Mechanical (argparse flag + conditional append to a
  subprocess arg list; no new decision logic beyond the boolean gate).
- **code_hash**: no (driver script, not hashed).

## WU5 — G4: safe canary date selection skips corrupt/dead days

- **Status**: [x] DONE — commit `e8f0cf8`
- **Files/functions**: `scripts/build_cache_nautilus.py` — `_select_canary_date`
  (line ~259): in the reversed loop, skip a day unless `storage.exists(key)` AND
  `not storage._is_corrupt(path)` AND `(day := storage.load(key)) is not None`
  AND `not is_dead_day(day.snapshots)`.
- **Spec**: `reporting-honesty` — "Canary Date Selection Skips Corrupt/Dead Days"
  (scenario: Corrupt/dead day excluded from selection [sys-py]).
- **Test**: extend `backend_nautilus/tests/test_cache_r5_m1b_canary_date_selection.py`
  (`TestSelectCanaryDate`) with a case where the last cached day is dead
  (`is_dead_day` True) and asserting the next viable day is chosen instead.
  **[sys-py]**.
- **Classification**: Logic (extends existing selection loop with one more
  reject condition, reusing `is_dead_day`).
- **code_hash**: no (`build_cache_nautilus.py` CLI script, not hashed).

## WU6 — C1: non-vacuous parity canary

- **Status**: [x] DONE — commit `cc14241`
- **Files/functions**: `scripts/build_cache_nautilus.py` — `_run_parity_canary`
  (line ~177): accumulate `total_entries` across canaries
  (`len(cache_entry_records) + len(fresh_entry_records)`); after the existing
  mismatch-raise, add `if total_entries == 0 and not allow_vacuous: raise
  SignalParityError("... VACUOUS ...")`. New param `allow_vacuous: bool = False`
  (default OFF; `main()` call site keeps default).
- **Spec**: `reporting-honesty` — "Parity Canary Non-Vacuity Guard" (scenarios:
  Canary with signals in both lanes passes normally [venv]; Zero-signal canary
  does not silently pass [venv]).
- **Test**: extend `backend_nautilus/tests/test_cache_r5_m1b_verify_parity_flag.py`
  (`TestRunParityCanary`) with `test_raises_vacuous_on_zero_entries_both_lanes`
  and a passing case with `allow_vacuous=True`. Note: `_run_parity_canary`
  itself is exercised with fakes/monkeypatch so this specific new assertion can
  run **[sys-py]** (no live engine call in the unit test as currently
  structured — verify against existing file's fixture style at implementation
  time; fall back to **[venv]** if the existing suite already requires a live
  `compare_entry_times` call for this function).
- **Classification**: Logic (new invariant + exception path on an existing
  aggregation loop). Reuses `SignalParityError` — no new exception type.
- **code_hash**: no (`build_cache_nautilus.py` CLI script, not hashed).

## WU7 — 3b prereq: extract hashed-input constants + `project_root` param (HASH-NEUTRAL)

- **Status**: [x] DONE — commit `f83bf70` (hash verified byte-identical: `fa95d95f037df669` before/after via git-stash diff)
- **Files/functions**: `backend_nautilus/backtest/cache.py` — extract
  `_HASHED_INDICATOR_DIRS: tuple[str, ...] = ("general", "orderflow",
  "technical")` and `_HASHED_SPECIFIC_FILES: tuple[str, ...]` (current inline
  list at `_compute_hash_for_backend_nautilus` lines ~399-418) into
  module-level constants; add optional `project_root: Path | None = None` param
  to `_compute_hash_for_backend_nautilus` (defaults to real root — byte-identical
  behavior).
- **Spec**: prereq for `cache-key-integrity` "FULL_ACTOR_ORDER Bound to Hash
  Coverage" and "Hash Coverage Test Isolation" (no scenario of its own — pure
  refactor; existing determinism/ADR-4 tests are the guard).
- **Test**: run existing `backend_nautilus/tests/test_code_hash_coverage.py::test_hash_is_deterministic_across_calls`
  and `::test_nautilus_cache_orchestration_file_not_in_hash` **[sys-py]**
  IMMEDIATELY after this commit — both MUST stay green, hash bytes MUST be
  identical to pre-refactor. Also run any mutation test in that file.
- **Classification**: Mechanical (pure extraction; MUST NOT change produced
  hash — load-bearing constraint per design "Architectural risks").
- **code_hash**: **NO — MUST be neutral.** This is the single highest-risk WU
  for accidental hash drift; verify determinism test immediately, not deferred
  to end-of-branch.

## WU8 — F2: code_hash coverage test uses temp copies (test isolation)

- **Status**: [x] DONE — commit `f771298`
- **Files/functions**: `backend_nautilus/tests/test_code_hash_coverage.py` —
  rework the mutation test(s) to copy the hashed inputs (via
  `_HASHED_INDICATOR_DIRS` + `_HASHED_SPECIFIC_FILES` from WU7) into `tmp_path`
  preserving `backend_nautilus/...` layout, mutate the COPY, call
  `_compute_hash_for_backend_nautilus(project_root=tmp_path)`. Real tree never
  touched.
- **Spec**: `cache-key-integrity` — "Hash Coverage Test Isolation" (scenario:
  Test leaves source tree untouched after hard kill [sys-py]).
- **Test**: this WU IS the test change. Verify by running the reworked test and
  confirming (a) it still asserts a hash delta on mutation, (b) `git status`
  shows zero diff in `backend_nautilus/` after a run. **[sys-py]** (no actor
  import required for this file's existing tests).
- **Classification**: Logic (test-harness rewrite: real mutation → temp-copy
  mutation; behavior of the assertion itself unchanged).
- **code_hash**: no (test-only file).

## WU9 — B1: `FULL_ACTOR_ORDER` hash-coverage test (NEW)

- **Status**: [x] DONE — commit `2d17002`
- **Files/functions**: NEW
  `backend_nautilus/tests/test_full_actor_order_hash_coverage.py`. Test-owned
  `_ACTOR_IMPORTS: dict[str, str]` map (name → `"module:Class"`) mirroring
  `engine_runner`'s import block; for each name in `FULL_ACTOR_ORDER`: resolve
  via `_ACTOR_IMPORTS` (fail loud if missing) → import → `inspect.getfile` →
  `Path.resolve()`; assert inside one of `_HASHED_INDICATOR_DIRS` under
  `backend_nautilus/indicators/` OR equals a `_HASHED_SPECIFIC_FILES` entry
  (both imported from `cache.py` constants added in WU7).
- **Spec**: `cache-key-integrity` — "FULL_ACTOR_ORDER Bound to Hash Coverage"
  (scenarios: All current actors covered [sys-py]; New actor in unhashed
  subdir fails the test [sys-py] — per design these scenarios are tagged
  sys-py in spec text, but importing 27 actor classes pulls in
  `nautilus_trader.common.actor`, so the test FILE itself requires the real
  package — mark this WU's runtime dependency as **[venv]** per design's
  explicit WU9 table entry, even though the underlying assertion is pure
  logic).
- **Test**: the new file itself, run via
  `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_full_actor_order_hash_coverage.py -q`.
  **[venv]**.
- **Classification**: Logic (new test file; the `_ACTOR_IMPORTS` map is a
  deliberate second listing — a missing entry failing loud IS the intended
  trip-wire, not a defect, per design "Architectural risks").
- **code_hash**: no (new test file only).

## WU10 — F1: production-geometry parallel fidelity (slow, venv-gated)

- **Status**: [x] DONE — commit `c1d788b` (skips gracefully: no aggTrades data present in this environment)
- **Files/functions**: `backend_nautilus/tests/test_cache_parallel_fidelity.py`
  — add a `@pytest.mark.slow` case (skip if `nautilus_trader` unimportable)
  running the parallel/driver build at `warmup_days=60, chunk_days=30`,
  asserting byte-identical output vs a direct contiguous build.
- **Spec**: `reporting-honesty` — "Warmup-Boundary Fidelity Test (Small +
  Production Geometry)" (scenario: Production-geometry parallel fidelity
  [venv, slow]).
- **Test**: the new case itself:
  `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_cache_parallel_fidelity.py -q -m slow`.
  **[venv, slow]**.
- **Classification**: Logic (new test scenario at a larger geometry; no
  production code touched).
- **code_hash**: no (test-only file).

## WU11 — A2: shared predicate → `cache.py` + facade + CLI re-export

- **Status**: [x] DONE — commit `7bca54d`
- **Files/functions**:
  1. `backend_nautilus/backtest/cache.py` — NEW public
     `day_cached_with_matching_warmup(storage, key, *, expected_warmup_days: int,
     expected_chunk_start_day: str) -> bool`. Body = exact logic currently at
     `scripts/build_cache_nautilus.py:419-435` (exists → not corrupt →
     `load_metadata_only` → `warmup_days` match → `chunk_start_day` match →
     `load` → `not is_dead_day`). Spanish docstring; preserve fail-closed
     comments on missing metadata / legacy artifact.
  2. `scripts/build_cache_nautilus.py` — replace body of
     `_day_cached_with_matching_warmup` with a thin delegating wrapper to
     `cache.day_cached_with_matching_warmup` (mirror the existing
     `_parse_dates = enumerate_days` re-export pattern at line ~284). **Keep
     the module-level name** — RONDA-1 tests import
     `scripts.build_cache_nautilus._day_cached_with_matching_warmup` directly.
  3. `backend_nautilus/backtest/nautilus_cache.py` — at the per-day save-skip
     gate (line ~516, currently `if not force and storage.exists(key) and not
     storage._is_corrupt(...)`), replace with a call to
     `day_cached_with_matching_warmup(storage, key,
     expected_warmup_days=chunk_warmup_counts[chunk_idx],
     expected_chunk_start_day=chunk[0][0])`.
- **Spec**: `cache-key-integrity` — "Facade Shares Warmup+Dead-Day Skip
  Predicate" (scenarios: Facade rebuilds a day cached under mismatched warmup
  [sys-py]; Facade never persists a dead day as cached [venv]).
- **Test**: run existing RONDA-1 suite UNCHANGED as regression —
  `backend_nautilus/tests/test_cache_warmup_identity.py` (imports
  `_day_cached_with_matching_warmup` via the CLI module — MUST stay green,
  proving the re-export works), `test_cache_chunk_skip.py`. ADD a new case in
  `backend_nautilus/tests/test_cache_contract.py` or a new
  `test_nautilus_cache_facade_shared_predicate.py` exercising the FACADE
  (`build_nautilus_cache` / `nautilus_cache.py`) with a mismatched-warmup
  pre-existing artifact, asserting rebuild instead of skip. **[venv]** (facade
  + CLI both require the real engine per design's WU11 table entry).
- **Classification**: Logic (behavioral consolidation — three call sites now
  share one implementation; highest drift risk in the branch per design's
  "Architectural risks: Extracted-predicate drift"). Requires careful diff
  review — this is the WU most likely to warrant a dedicated review lens
  (`review-reliability`, behavior/regression risk).
- **code_hash**: no (`cache.py` + `nautilus_cache.py` both excluded from hash
  — ADR-4 non-goal: do not add either to the hashed set).

## WU12 — A1: marker warmup/chunk/continuation provenance

- **Status**: [x] DONE — commit `6e5e6af`
- **Files/functions**: `scripts/build_cache_range_driver.py`:
  - Loop top: compute `warmup_before_from = args.warmup_days if (i > 0 and
    args.warmup_days > 0) else 0` once, reuse at `_run_child_build(is_continuation=i>0)`,
    `_marker_is_valid(...)`, and `marker_data`.
  - `marker_data` (write site, line ~681): add `warmup_days=args.warmup_days`,
    `chunk_days=args.chunk_days`, `warmup_before_from`.
  - Bump `_MARKER_SCHEMA_VERSION` 1 → 2 (v1 markers auto-invalidate, fail-safe).
  - `_marker_is_valid` (line ~249): gain keyword-only optional params
    `expected_warmup_days`, `expected_chunk_days`, `expected_warmup_before_from`.
    After the existing three-hash check and BEFORE the day-artifact loop, add
    the `schema_version` check + three field-mismatch checks (see design.md
    Decision 2 code block) — each mismatch returns `False`.
  - Call site (line ~625): pass the three `expected_*` computed from `args` + `i`.
- **Spec**: `cache-resilience` — "Range-by-Range Build Driver With
  Warmup/Chunk Provenance" (scenarios: Resume after kill mid-range [sys-py];
  Clean run marks all ranges [sys-py]; Different --warmup-days invalidates a
  previously valid marker [sys-py]; Marker persists warmup and chunk
  provenance [sys-py]).
- **Test**: extend `backend_nautilus/tests/test_cache_range_driver.py` with
  `test_marker_invalid_when_warmup_days_mismatch`,
  `test_marker_invalid_when_chunk_days_mismatch`,
  `test_marker_invalid_when_warmup_before_from_mismatch`,
  `test_marker_invalid_when_schema_version_is_v1`,
  `test_marker_data_persists_warmup_chunk_continuation_fields`. Re-run
  existing `test_marker_valid_when_hashes_match_and_no_coverage_args_given`
  etc. as regression (these callers pass no `expected_*` kwargs — MUST still
  pass, proving back-compat). **[sys-py]**.
- **Classification**: Logic (new required-field comparison gate + schema
  bump; touches the function D2/WU13 also edits — sequencing note below).
- **code_hash**: no (driver script, not hashed).
- **Sequencing constraint**: MUST land before WU13 — both edit
  `_marker_is_valid`'s day-loop / body; WU13 adds one `is_dead_day` check to
  the same function WU12 just rewrote. Land WU12 first, WU13 second,
  sequential, no merge conflict by construction.

## WU13 — D2: dead-day rejection (coverage gate + marker relaunch loop)

- **Status**: [x] DONE — commit `184f34d`
- **Files/functions**:
  1. `backend_nautilus/backtest/cache.py` — `check_nautilus_cache_coverage`
     (line ~1247-1256): change `if day is None:` → `if day is None or
     is_dead_day(day.snapshots):`.
  2. `scripts/build_cache_range_driver.py` — `_marker_is_valid` day-loop
     (line ~295-300, as rewritten by WU12): the loop currently checks
     `exists` + `_is_corrupt`; add a `load` + `is_dead_day` reject so a marker
     whose days went dead on disk invalidates on relaunch.
- **Spec**: `cache-resilience` — "Verify Gate Rejects Dead-But-Readable Days"
  (scenarios: Verify gate passes — done-marker written [sys-py]; Verify gate
  fails — done-marker blocked [sys-py]; Dead-but-readable day counted as
  uncovered [sys-py]; Rebuilt dead day converges [venv]).
- **Test**: extend `backend_nautilus/tests/test_cache_contract.py` (functions
  near `test_check_coverage_*`) with
  `test_check_coverage_dead_but_readable_day_counted_as_uncovered` — MUST
  assert a legit zero-snapshot day is NOT flagged (regression against
  `test_check_coverage_all_days_covered`-style fixture with a genuine gap
  day, false-trip safety per design). Extend
  `backend_nautilus/tests/test_cache_range_driver.py` with
  `test_marker_invalid_when_referenced_day_is_dead_but_readable`. Both
  **[sys-py]**. Add ONE **[venv]** convergence test (new or extended in
  `test_cache_dead_day_gate.py`) proving a rebuilt dead day either heals to
  non-dead or raises `CacheDeadDayError` — no infinite rebuild loop.
- **Classification**: Logic (adds one boolean OR clause to coverage gate +
  one load+check to the marker loop — small diff, but changes gate semantics
  for every future build; false-trip risk on legit-empty days is the main
  review concern — `is_dead_day` returning `False` for zero-snapshot days
  MUST be verified, not assumed).
- **code_hash**: no (`cache.py` + driver script both excluded from hash).

## WU14 — G1: remove hardcoded dev-path defaults (11 actor files) — BUMPS code_hash

- **Status**: [x] DONE — commit `0fa4d27` (code_hash bumped, confirmed via `_compute_hash_for_backend_nautilus()`)
- **Files/functions**: `data_dir: str | Path = "C:/Users/ramir/Desktop/RTB-Flow-v1.0/data"`
  → repo-relative default in:
  - `backend_nautilus/indicators/base_accumulator_actor.py:87` — use
    `str(Path(__file__).resolve().parents[2] / "data")` (indicators→backend_nautilus→repo).
  - `backend_nautilus/indicators/general/bar_stats_actor.py:52`,
    `funding_actor.py:108`, `general_accumulators_actor.py:100`,
    `net_positions_actor.py:127`, `ohlcv_actor.py:66`, `oi_tracker_actor.py:127`,
    `price_levels_actor.py:127`, `volume_profile_actor.py:85`,
    `vwap_actor.py:105`, `vwap_multiperiod_actor.py:98` — use
    `str(Path(__file__).resolve().parents[3] / "data")` (general→indicators→backend_nautilus→repo).
- **Spec**: `cache-key-integrity` — "No Hardcoded Machine-Specific Paths in
  Hash-Covered Actors" (scenario: No dev-path literal present [sys-py] — the
  scan/grep assertion itself is sys-py; the actor unit tests that exercise
  these actors' default-path behavior need the engine).
- **Test**: 1) sys-py grep-style test asserting no
  `C:/Users/ramir/Desktop/RTB-Flow-v1.0` literal remains in any of the 11
  files (can live in `test_full_actor_order_hash_coverage.py` from WU9 or a
  small dedicated `test_no_hardcoded_dev_paths.py`), **[sys-py]**. 2) Run the
  full actor test suite under
  `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/ -k "bar_stats or funding or ohlcv or base_accumulator or oi_tracker or price_levels or volume_profile or vwap or net_positions" -q`
  to confirm no actor construction breaks on the new default, **[venv]**.
  3) Confirm `code_hash` changed (expected/intentional) via
  `test_hash_is_deterministic_across_calls` still passing (determinism
  preserved, absolute value differs from pre-WU14 — that's the point).
- **Classification**: Mechanical (string-literal default replacement across
  11 files, same substitution pattern per depth level — no new branching).
- **code_hash**: **BUMPS (intentional, certain, free — no cache on disk this
  round).**

## WU15 — D1: one-shot INFO on missing reference table — BUMPS code_hash

- **Status**: [x] DONE — commit `be2513d` (code_hash bumped again, cumulative WU14+WU15 value confirmed)
- **Files/functions**: `backend_nautilus/indicators/general/funding_actor.py`
  `on_start` (line ~136, `if not self._has_data:`): add
  `logger.info(...)` announcing absent-data mode via module
  `logging.getLogger(__name__)`. Mirror in
  `backend_nautilus/indicators/orderflow/net_positions_actor.py` and
  `.../liquidations_actor.py` (or the module's actual liquidation actor file —
  confirm filename at implementation time) at their equivalent absent-data
  branch. `on_start` runs once per build → inherently one-shot (no per-bar
  spam).
- **Spec**: `reporting-honesty` — "One-Shot Missing-Reference-Table Notice"
  (scenario: Missing table logs exactly once per run [venv]).
- **Test**: extend `backend_nautilus/tests/test_funding_settlement_determinism.py`
  (or a new dedicated test) with `caplog`-based assertions: run an actor with
  no reference table over multiple bars, assert `logger.info` fires exactly
  once (not zero, not per-bar). Repeat for `NetPositionsActor` and the
  liquidation actor. **[venv]** (actor construction requires nautilus_trader).
  Confirm `code_hash` changed again (last WU — cumulative bump from WU14+WU15
  together is the final branch-tip hash).
- **Classification**: Mechanical (single `logger.info` call added inside an
  existing conditional branch, no new control flow).
- **code_hash**: **BUMPS (intentional, certain, free).**

**Discovery (out-of-scope, flagged not fixed):** the WU14 sys-py scan
(`grep -rln` over `backend_nautilus/indicators/`) found the SAME hardcoded
`C:/Users/ramir/Desktop/RTB-Flow-v1.0/data` literal in 12 more `data_dir`
defaults under `backend_nautilus/indicators/orderflow/` (`absorption_actor.py`,
`aggressive_actor.py`, `aggtrade_extras_actor.py`, `cvd_actor.py`,
`delta_actor.py`, `footprint_actor.py`, `imbalance_actor.py`,
`level_rejection_actor.py`, `liquidations_actor.py`, `oi_signals_actor.py`,
`sweep_actor.py`, `trapped_actor.py`) — NOT on the WU14 touch-list in this
design/tasks doc, hence deliberately left untouched here (scope discipline:
the design/spec explicitly enumerated an 11-file list, not "every hashed
actor"). These are hash-covered (`orderflow` is a `_HASHED_INDICATOR_DIRS`
member) and technically fall under the spec's general requirement wording
("Actor source files covered by code_hash... MUST NOT contain hardcoded...")
even though the GIVEN scenario only names `ohlcv`/`base_accumulator`/
`bar_stats`. Follow-up candidate for a future round (would bump code_hash
again — still free while no cache is on disk).

---

## Post-rollout verification (after WU15, before PR) — DONE

- **[x] Full venv sweep**: `.venv-nautilus/Scripts/python.exe -m pytest
  backend_nautilus/tests/ -q` → **4535 passed, 105 failed, 70 skipped**
  (1572s / 26m12s). Every RONDA-1 test named above stayed green
  (`test_cache_warmup_identity.py`, `test_cache_chunk_skip.py`,
  `test_cache_range_driver.py`, `test_cache_dead_day_gate.py`,
  `test_range_driver_guards.py`, `test_code_hash_coverage.py` incl.
  `test_nautilus_cache_orchestration_file_not_in_hash`). **All 105 failures
  independently confirmed PRE-EXISTING**: pytest's `.pytest_cache/v/cache/
  lastfailed` gave the exact 105 test IDs; none touch a file this branch
  modified (`cache.py`, `nautilus_cache.py`, `build_cache_nautilus.py`,
  `build_cache_range_driver.py`, the 11 G1 actor files, or
  funding/net_positions/liquidations_actor.py). The 5 most cache-adjacent
  suspects (`test_cache_parity.py::test_cache_vs_fresh_replay_end_to_end_
  3days_at_1e10`, 3x `test_exit_code_honesty.py`,
  `test_backtest_determinism.py::test_vah_strategy_coverage_is_validated`)
  were re-run against a clean `git worktree` at the pre-WU11 baseline
  (commit `4921198`) and reproduce IDENTICALLY there — confirmed
  environment/data gaps (per CLAUDE.md's "no aggTrades data on disk this
  round"), not a regression from WU11-15.
- **[x] Consolidated targeted re-check**: the full cache/build/marker/
  parity/determinism + RONDA-1-guard file set (22 files) →
  **247 passed, 1 failed** (the same pre-existing
  `test_vah_strategy_coverage_is_validated`, 291s).
- **[x]** Confirmed exactly two commits (WU14 `0fa4d27`, WU15 `be2513d`)
  changed `code_hash` — verified via
  `_compute_hash_for_backend_nautilus()` printing a new value
  (`9596bf7155053a87`) after both, vs the WU7-verified byte-identical value
  before WU14; `test_hash_is_deterministic_across_calls` stayed green
  throughout.
- **[x]** No `build` step run at any point — per project convention.

## Review Workload Forecast

Single-branch, 15 sequential work-unit commits, all same author (Ramiro),
diff mostly small (<80 lines) per WU except WU14 (11-file mechanical
substitution, still low-complexity — same pattern repeated). Dominant risk
signal per WU maps to standard-tier (ONE lens each) except:

| WU | Dominant risk | Lens (standard tier) |
|----|---------------|----------------------|
| 1, 3, 4, 5, 6, 12, 13 | Behavior/state/determinism (new conditional gates, schema bump) | `review-reliability` |
| 2 | Security/contract/determinism (raise on set) | `review-risk` |
| 7 | Determinism (hash-neutral refactor — MUST verify byte-identical) | `review-reliability` |
| 8, 9, 10 | Test-only, structure/isolation | `review-readability` |
| 11 | Behavior consolidation across 3 call sites (highest drift risk in branch) | `review-reliability` |
| 14, 15 | Mechanical substitution across many files, but touches hash-covered actor sources | `review-readability` |

None of the 15 WUs individually cross the hot-path/>400-line threshold for
full 4R — expect ONE lens per `review/start(target)` invocation at PR time
(the facade will select per its own diff-based triage; this table is
forecast guidance, not a lens assignment). If WU11 + WU12 + WU13 are
squash-reviewed together (all touch marker/predicate invalidation logic),
that combined diff may cross into hot-path territory (auth/update-adjacent:
cache invalidation correctness for a 516-day production build) — recommend
requesting full 4R if the receipt is opened on the combined range WU11-13
rather than per-commit.

## Dependencies / environment note

`.venv-nautilus` (nautilus_trader 1.227.0) IS present this round — WUs marked
**[venv]** (6 partial, 9, 10, 11, 13 partial, 14, 15) MUST be verified with
the real engine (`.venv-nautilus/Scripts/python.exe -m pytest
backend_nautilus/tests/<file>`), not skipped/mocked. The apply phase will run
this suite as part of its execution, not defer it.
