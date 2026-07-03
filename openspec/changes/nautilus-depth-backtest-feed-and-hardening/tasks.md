# Tasks — nautilus-depth-backtest-feed-and-hardening

Strict TDD is ENABLED for `backend_nautilus/`: write the failing test first, then the code.
Legacy `backend/` fixes: add/extend a regression test in the same work unit.

Test commands (exact):
- Nautilus: `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/<file> -v`
- Legacy: `python -m pytest backend/tests/<file> -v`
- Prefer SINGLE files; broad `-k` runs can hang on this Windows/git-bash env.

Conventional commits only. NEVER Co-Authored-By / AI attribution. NEVER build after changes.
Chain strategy: stacked-to-main. One PR per section below.

---

## PR1 — CRITICAL: feed depth into the backtest + E2E test  (has delta spec)

- [ ] 1.1 (TDD red) Write E2E integration test `backend_nautilus/tests/test_backtest_depth_feed_e2e.py`:
      build a plan from a depth-key strategy, run the REAL production feed path, assert the
      engine received `BucketedDepthSnapshot` AND ≥1 depth registry key is non-None. Confirm
      it FAILS on current master (no feed call site).
      Test: `.../python.exe -m pytest backend_nautilus/tests/test_backtest_depth_feed_e2e.py -v`
- [ ] 1.2 (TDD red) Add a non-depth control assertion (same test file): non-depth plan →
      feeder NOT invoked, add_data sequence unchanged (byte-identical guard).
      Test: same file.
- [ ] 1.3 (green) In `scripts/run_backtest_nautilus.py`, add the per-day depth feed in the
      catalog loop (~before `engine.sort_data()` at line ~1624), gated on
      `plan.actor_trust_tiers` being non-empty. Call `add_depth_data_to_engine(engine,
      DATA_DIR, args.symbol, <day range>)`.
      Test: `.../python.exe -m pytest backend_nautilus/tests/test_backtest_depth_feed_e2e.py -v`
- [ ] 1.4 (green) Same feed in the non-catalog loop (~before `engine.sort_data()` at line
      ~1673), same predicate. Ensure no double-feed and per-day range correctness.
      Test: same file.
- [ ] 1.5 (verify byte-identical) Confirm non-depth control passes and the existing
      `test_engine_runner_depth_wireup.py` still passes.
      Test: `.../python.exe -m pytest backend_nautilus/tests/test_engine_runner_depth_wireup.py -v`
- [ ] 1.6 Open PR1 (stacked-to-main) with Chain Context + dependency diagram (📍 PR1).
      Fresh-context review required (fidelity-critical path).

---

## PR2 — promotion honesty (trust-tier-aware status)

- [x] 2.1 (TDD red) Add test in `backend_nautilus/tests/` (extend actor-planner tests):
      a plan with a depth actor and empty `unsupported` MUST NOT report a promotable
      `VALIDATED`; it MUST surface SCREENING / non-promotable. A non-depth VALIDATED plan
      stays promotable. Assert coverage% unchanged.
      Test: `.../python.exe -m pytest backend_nautilus/tests/test_actor_planner.py -v`
      (use the actual planner test file if named differently)
- [x] 2.2 (green) In `actor_planner.py`, make `validation_status` trust-aware OR add an
      explicit `is_promotable` field: when any planned actor is SCREENING tier
      (`actor_trust_tiers` non-empty), the status is non-promotable. Keep coverage%
      reporting intact.
      Test: same file.
- [x] 2.3 (green) Update CLI/report consumers in `scripts/run_backtest_nautilus.py`
      (the `actor_plan` metadata printout ~752-799 and validation gate ~1238-1255) plus any
      promotion gate/report reading `validation_status`, so screening depth plans display
      and gate as non-promotable.
      Test: re-run 2.1 + any consumer test touched.
- [ ] 2.4 Open PR2 (stacked-to-main) with Chain Context + dependency diagram (📍 PR2).

---

## PR3 — L2 raw recorder hardening  (`backend/recorder/depth_l2_raw_recorder.py` + `backend/main.py`)

- [x] 3.1 (C1, TDD red) Regression test: two diffs with the SAME `timestamp` but distinct
      `u` are BOTH retained (no silent drop).
      Test: `python -m pytest backend/tests/test_depth_l2_raw_recorder.py -v`
- [x] 3.2 (C1, green) Change dedup from `drop_duplicates(subset=["timestamp"])` (line ~294)
      to `(timestamp, U, u, pu)` or append-only. Test: same file.
- [x] 3.3 (C2, TDD red) Test: `stop()` flush failure still releases the writer marker
      (lock not left held) and preserves the failure signal.
      Test: same file.
- [x] 3.4 (C2, green) Ensure `_release_writer_marker()` runs on the exception path
      (lines ~496-512), without swallowing the failure. Test: same file.
- [x] 3.5 (C3) First VERIFY whether an outer handler guard already wraps the depth handler;
      if not, wrap the L2 tap in `backend/main.py:431-435` in try/except with rate-limited
      logging, continue on error, keep O(1). Add/extend a test that a tap exception does not
      kill the handler. Test: `python -m pytest backend/tests/<depth handler test> -v`
      VERIFIED: `_critical_event_worker` (main.py:325-334) already wraps the entire
      `await self._handle_critical_event(event)` call (which includes the L2 tap at
      431-435) in try/except Exception -> logger.warning + `task_done()` in `finally`.
      A recorder-tap exception cannot kill the WS depth handler loop today. No code
      change made (double-guarding would be redundant); documented here per the
      no-code-change-needed path.
- [x] 3.6 (C4) Bound `_diff_buffer`/`_checkpoint_buffer` (~line 91) with `deque(maxlen=...)`
      + drop/self-disable backpressure when persistence stalls. Test: buffer-cap regression.
      Implemented as `deque(maxlen=buffer_hard_cap)` where
      `buffer_hard_cap = max(buffer_size * 10, 20_000)` — distinct from `buffer_size`
      (the flush-trigger threshold). O(1) drop-oldest on overflow with a rate-limited
      WARNING log (never silent) + counters (`dropped_diff_count`,
      `dropped_checkpoint_count`) surfaced via `get_status()`.
- [x] 3.7 (C5) Reduce `_checkpoint_row` full-book sort cost OR correct the docstring/contract
      that claims O(1). Test/bench note in the same unit.
      Chose the cheaper honest fix: corrected the `on_depth`/class/`_checkpoint_row`
      docstrings (they claimed strict O(1)/"sin I/O" for the whole call, which is
      true for I/O but not for the O(n log n) sort that runs inline on the hot path
      when `checkpoint_due()` is True). No perf work done — with
      checkpoint_interval_s=1.0 default and typical BTCUSDT book depth the sort cost
      is microsecond-scale and not worth the complexity of an incrementally-sorted
      structure.
- [x] 3.8 (C6) Update `_last_periodic_flush_s` (~179-186) ONLY after `create_task` succeeds,
      so a failed schedule does not silently delay the next flush 5 min. Test: schedule-fail
      path does not advance the timestamp.
- [x] 3.8a PR3 review findings fixed: R1 (`start()` now resets `self._stop_failure`
      so an in-process restart after a failed `stop()` no longer leaves
      `get_status()` reporting `running: True` and `stop_failed: True`
      simultaneously; `get_status()` also gates `stop_failed` on
      `not self._running` as belt-and-suspenders) and R2 (`_append_bounded`
      now logs the FIRST hard-cap breach at `LOG.error` — not just the
      rate-limited WARNING — so a stuck executor / full disk is loud;
      subsequent drops keep the rate-limited WARNING + cumulative counters;
      persisted gap-marker row for deterministic hole detection stays
      DEFERRED, tied to P1.3 raw-L2 consumption, not yet built).
- [ ] 3.9 Open PR3 (stacked-to-main) with Chain Context + dependency diagram (📍 PR3).
      Fresh-context review required (WS live-data handler). If diff breaches 400 lines,
      split C1-C3 (data integrity) from C4-C6 (resource/robustness).

---

## PR4 — API + supervisor recovery  (`backend/api/routes.py` + `scripts/supervisor.py`)

- [x] 4.1 (D1, TDD red) Test: stop endpoint returns a RETRIABLE status (not blanket 409) for
      stop_failed/dirty state, distinct from already_stopped.
      Test: `python -m pytest backend/tests/test_depth_l2_raw_routes.py -v`
- [x] 4.2 (D1, green) In `routes.py` (~1548) distinguish already_stopped vs retriable
      failure (409 only for the true idempotent not-running-and-no-failure case; a
      dangling `_stop_failure` now lets the retry reach `l2.stop()`, which returns 500
      on a still-failing flush). Test: same.
- [x] 4.3 (D2, TDD red) Test: start path differentiates "already running" from
      "writer_lock busy" (no false success).
      Test: `test_depth_l2_raw_routes.py` + `test_supervisor_reliability.py::TestEnsureL2RawRecorder`
- [x] 4.4 (D2, green) Fixed `routes.py` (~1531): writer_lock-busy now raises 500 (was 409,
      indistinguishable from "already active"). No `supervisor.py` (~921) code change was
      needed — its existing `elif code == 409: return True` / generic `else` retry-and-fail
      branch was already correct once 409 stopped being reused for the real-failure case;
      `test_ensure_l2_raw_recorder_treats_409_as_success` /
      `test_ensure_l2_raw_recorder_fails_after_retries_exhausted` already covered both paths.
- [x] 4.5 (D3) Gated `supervisor.py` `cmd_stop` L2 success message on `body["status"] in
      ("stopped","already_stopped")`, not bare HTTP 200 (~2219). Test: supervisor test
      `test_cmd_stop_does_not_print_success_when_l2_200_body_status_is_not_stopped`.
- [x] 4.6 (D4) Added `_sweep_stale_l2_raw_marker()` (mirrors `_sweep_stale_depthhf_marker`,
      PID-liveness-gated — never clears a marker held by a live PID) + CLI subcommand
      `clear-l2-marker` (`cmd_clear_l2_marker()`) + `cmd_status` now surfaces
      `writer_lock`-occupied and `stop_failed`/pending-counts while the L2RawRecorder is
      NOT running. Test: `TestSweepStaleL2RawMarker`, `TestCmdClearL2Marker`,
      `TestCmdStatusSurfacesL2WriterLockOccupied`.
- [x] 4.7 (D5) Documented the `L2_RECORDER_RESTART_CONSECUTIVE_FAILS = RECORDER_RESTART_CONSECUTIVE_FAILS`
      alias as an intentional design choice (both recorders share the same backend
      process/event-loop lag profile) rather than making it independently tunable — the
      smaller honest change; comment explicitly notes how to decouple later if needed.
      No behavior change, no new test (doc-only).
- [ ] 4.8 Open PR4 (stacked-to-main) with Chain Context + dependency diagram (📍 PR4).

---

## PR5 — test teeth  (`backend_nautilus/tests/`)

- [x] 5.1 (E1) Add a Z_SIG threshold-mutation test to `test_stacking_parity.py` analogous
      to walls/exhaustion (a mutated Z_SIG must break parity).
      Test: `.../python.exe -m pytest backend_nautilus/tests/test_stacking_parity.py -v`
      `test_mutation_z_sig_threshold_change_fails_the_gate` — monkeypatches
      `stacking_actor_mod.Z_SIG` to 999.0; the `_RefStackingState` reference keeps its own
      module-load-time `Z_SIG` import, so the two diverge. RED-proven: with a no-op
      mutation (Z_SIG left at 2.0) the same comparison reports `first_mismatch=None`,
      confirming the test isn't vacuously true.
- [x] 5.2 (E1) Reimplement `_bucket`/`_build_population`/`BucketDeltaTracker` AD-HOC in the
      test (drop the imports at lines 35-49) OR add a dedicated primitive-level mutation
      test; correct the overstated-independence docstring (lines 8-12). Test: same file.
      Chose the dedicated-primitive-test path (kept the shared imports — `BucketDeltaTracker`
      is production-critical shared state, ad-hoc reimplementation would itself be a fidelity
      risk). Added `test_bucket_and_build_population_primitives_are_independently_correct`
      (hardcoded expected bucket/population values, independent of any actor/reference
      comparison). Docstring corrected to state honestly that `_bucket`/`_build_population`/
      `BucketDeltaTracker` ARE shared with production — only the significance/window/
      aggregation logic in `_RefStackingState` is independently reimplemented.
- [x] 5.3 (E2) Tighten the legacy stacking cross-check tolerance from 2× (~line 351) to a
      defensible bound, OR document why loose is required. Test: same file.
      Tightened `* 2` (200% slack) to `* 0.05` (5%). Empirically verified the delta-derived
      bid volume is EXACT (ratio 1.0) on the 100-row fixture (both actor and legacy consume
      the same `BucketDeltaTracker` delta stream); the only documented divergence source is
      legacy's `_events` `deque(maxlen=2000)` count-cap vs the actor's unbounded time-evicted
      window, which this fixture size never triggers. 5% keeps headroom for that theoretical
      case without masking a real threshold-model regression.
- [x] 5.4 (E3) Add a runtime monkeypatch wall-clock gate for the 4 depth actors
      (`DepthSnapshotActor`, `WallActor`, `StackingActor`, `ExhaustionActor`), analogous to
      the orderflow runtime gate (beyond the static AST scan in
      `test_no_wall_clock_backtest_paths.py`).
      Test: `.../python.exe -m pytest backend_nautilus/tests/test_depth_actors_no_wall_clock_runtime.py -v`
      New file, parametrized over the 4 actors; monkeypatches `time.time`/`time.monotonic`/
      `datetime.datetime.now` to raise, drives `on_data()` with real fixture snapshots. All 4
      pass (none of the 4 actor modules import `time`/`datetime` at all — confirmed by grep).
      RED-proven: temporarily injected a `time.time()` call into `StackingActor.on_data`
      (reverted, `git diff` clean afterward) and confirmed the gate fails with `TimeLeakError`.
- [x] 5.5 (E4) Add a skipif/precondition guard to
      `test_window_is_time_evicted_not_count_capped_on_busy_real_data` asserting fixture
      density, so it cannot pass/fail for the wrong reason.
      Test: `.../python.exe -m pytest backend_nautilus/tests/test_window_is_time_evicted_not_count_capped_on_busy_real_data -v`
      Added a density precondition using a FRESH `BucketDeltaTracker` fed in parallel to
      count total deltas produced — deliberately NOT measured off `actor._events` itself,
      since that is exactly the state a count-cap bug truncates (gating on it would SKIP,
      not FAIL, the moment the bug reappears — caught this during verification). Skips with
      an explicit reason if the fixture produces <= 2000 deltas. RED-proven: temporarily
      reintroduced `deque(maxlen=2000)` in `StackingActor.__init__` (reverted, `git diff`
      clean afterward) and confirmed the test correctly FAILS (span 145.0s <= 150.0s), not
      skips.
- [ ] 5.6 Open PR5 (stacked-to-main) with Chain Context + dependency diagram (📍 PR5).

---

## Review Workload Forecast (carried from proposal)
- Estimated changed lines (all 5 PRs): ~700-1000. 400-line budget risk: **High**.
- Chained PRs recommended: **Yes** (stacked-to-main).
- Decision needed before apply: **Yes** — confirm per-PR size discipline; PR3 is the
  split-risk slice (may itself split C1-C3 / C4-C6).
- Fresh-context review required for PR1 (fidelity path) and PR3 (WS handler).
