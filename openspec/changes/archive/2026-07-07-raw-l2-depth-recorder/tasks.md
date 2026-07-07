# Tasks: raw-l2-depth-recorder

**Status: ✅ ALL 5 TASKS DONE** — branch `feat/raw-l2-depth-recorder` (off `origin/master`),
5 work-unit commits: `93c9237` (Task 1), `3a42d77` (Task 2), `36abef2` (Task 3),
`fb4948b` (Task 4), `8546e9a` (Task 5). Tests: `pytest backend/tests/test_depth_l2_raw_recorder.py -v`
→ 10/10 passed; `pytest backend/tests -q -k "depth or recorder"` → 74/74 passed (no
regression); full `pytest backend/tests -q` → 755 passed, 1 pre-existing unrelated
failure (`test_publisher_snapshot.py`, scripts/run_live_nautilus.py — outside this
change's diff scope). NOT pushed, NO PR opened yet — pending fresh review.
See Engram `sdd/raw-l2-depth-recorder/apply-progress` for full detail.

Delivery strategy: `auto-chain` / `stacked-to-main` (cached). Per Review Workload
Forecast below, this change fits in **ONE PR** — no chaining needed for this slice.

## Review Workload Forecast

- Estimated changed lines: ~150-300 (new recorder ~180-220 LOC, `main.py` diff ~5-8
  lines, manual-start control surface ~30-50 LOC, tests ~150-200 LOC). Test file is
  new and large but tests are low-review-risk (mechanical, mirrors
  `test_depth_hf_recorder.py` patterns).
- Files touched: 2 new source files (`depth_l2_raw_recorder.py`, control-surface
  hook — may live in the same file or a thin CLI/API addition), 1 modified file
  (`main.py`, single guarded call), 1 new test file.
- Hot-path/fidelity risk: MEDIUM — touches the live depth WS handler, but the change
  is additive and guarded (`if self.depth_l2_raw_recorder:`), does not alter
  `apply_depth_update` sequencing, and mirrors an existing proven pattern
  (`DepthHFRecorder`). Not a payments/auth/security path per the 4R fan-out trigger.
- **400-line budget risk: Low.** Decision needed before apply: **No.**
- **Chained PRs recommended: No.** Single PR covering Tasks 1-5 as sequential
  work-unit commits (see Work-Unit Commit Plan below) is appropriate. If the writer
  class implementation alone exceeds ~250 lines once written, split Task 1 (writer)
  from Task 2+3 (tap + control surface) into two commits within the same PR — still
  no chaining required.

## Work-Unit Commit Plan (work-unit-commits skill)

1. `feat(recorder): add DepthL2RawRecorder for raw L2 diff+checkpoint capture` — Task 1
2. `feat(main): tap DepthL2RawRecorder into depth WS handler (non-blocking)` — Task 2
3. `feat(recorder): add manual start/stop/status control surface for L2 raw recorder` — Task 3
4. `test(recorder): add DepthL2RawRecorder test suite (round-trip, non-blocking, lock, recovery)` — Task 4
5. `docs(scripts): document measure_l2_raw_size.py user-run spike usage` — Task 5

Each commit is independently revertable; commit 1 alone leaves the repo in a valid
state (new file, unused); commit 2 is the smallest risk-bearing change (must ship
with commit 1, reviewed together or immediately after).

---

## Task 1 — `DepthL2RawRecorder` writer class

**Files**: CREATE `backend/recorder/depth_l2_raw_recorder.py`

**Satisfies spec requirements**: 1 (Diff-Stream Capture with Real Sequence Numbers),
2 (Periodic Full-Book Checkpoints), 4 (Coexistence and Single-Writer Safety),
5 (Rolling-Window Retention), 7 (Deterministic, Fidelity-Preserving Capture — partial,
retention/prune side only).

**Sequential**: yes — blocks Tasks 2, 3, 4.

**Scope**:
- `DepthL2RawRecorder` class modeled on `backend/recorder/depth_hf_recorder.py`:
  - Constructor params: `checkpoint_interval_s=1.0`, `retention_days=7`,
    `level_cap=0` (0 = uncapped), `buffer_size=2000`, `fmt="nested"`, own base dir
    `data/btcusdt/depth_l2_raw/` with `diff/` and `checkpoint/` subdirs.
  - Two in-memory buffers: `_diff_buffer` (deque or list, capped at `buffer_size`)
    and `_checkpoint_buffer`.
  - `on_depth(diff_message, book_snapshot=None)`:
    - Append `diff_message` (dict with `timestamp, U, u, pu, bid_prices, bid_qtys,
      ask_prices, ask_qtys` — already-parsed, already-applied diff, real Binance
      sequence numbers, NOT synthesized) to `_diff_buffer`.
    - If `book_snapshot is not None` (checkpoint tick, gated by
      `checkpoint_interval_s` using **sim-time / trade-clock semantics per
      CLAUDE.md fidelity rules — no `time.monotonic()`/`datetime.now()` in this
      decision path**), append snapshot row to `_checkpoint_buffer`.
    - Both branches MUST be O(1) — pure list/deque append, zero I/O, zero disk
      access, zero parquet/pandas work on this call. This is the hot path.
  - Flush: `run_in_executor` background flush (mirror `DepthHFRecorder`'s pattern)
    writing both buffers to `diff/YYYY-MM-DD.parquet` and
    `checkpoint/YYYY-MM-DD.parquet` using the nested list-column format (LOCKED —
    do not re-validate, see Engram #2330):
    - Diff row schema: `{timestamp, U, u, pu, bid_prices[], bid_qtys[], ask_prices[],
      ask_qtys[]}`.
    - Checkpoint row schema: `{timestamp, bid_prices[], bid_qtys[], ask_prices[],
      ask_qtys[]}`.
    - Gotcha 1: on read-back, list columns come back as `numpy.ndarray` — normalize
      to `list` (or leave as ndarray consistently and document it — pick one and
      apply everywhere reads happen, including in tests).
    - Gotcha 2: dedup MUST use `subset=["timestamp"]` only —
      `df.drop_duplicates()` (all columns) raises `TypeError: unhashable type` on
      list columns. Mirror `DepthHFRecorder` line ~287.
    - Write-then-clear: only clear the buffer after a successful flush.
  - `.writer_lock`: atomic `O_CREAT|O_EXCL`, PID-liveness check, stale-lock sweep
    (same algorithm as `DepthHFRecorder`) — own lock file in
    `data/btcusdt/depth_l2_raw/.writer_lock`, independent of `DepthHFRecorder`'s
    and `DepthRecorder`'s locks. Do not touch or read either existing lock file.
  - Corrupt-file sidecar recovery: same pattern as `DepthHFRecorder` (rename
    corrupt parquet to `.corrupt-<timestamp>` sidecar, continue).
  - `delete_before(cutoff_date)` / rolling prune: delete day-files (both diff and
    checkpoint subdirs) older than `retention_days`, driven by wall-clock/date
    comparison at flush/prune-tick time (this is retention housekeeping, NOT a
    decision that affects published indicator values, so wall-clock use here does
    not violate the fidelity rule — confirm this reasoning holds in code comments).
  - Do NOT modify `backend/recorder/depth_hf_recorder.py` or
    `backend/recorder/depth_recorder.py` in this task.

**Done when**:
- File exists, class importable, no changes to existing recorder files.
- `pytest backend/tests/test_depth_l2_raw_recorder.py -v` passes (written in Task 4,
  but this task's code must satisfy those tests once written — see Task 4 for the
  authoritative acceptance surface).

---

## Task 2 — Wire into `backend/main.py` depth WS handler

**Files**: MODIFY `backend/main.py`

**Satisfies spec requirements**: 3 (Non-Blocking Hot-Path Capture), 7 (Deterministic,
Fidelity-Preserving Capture — `apply_depth_update` sequencing untouched).

**Sequential**: yes — depends on Task 1 (needs the class to exist). Blocks Task 4's
integration test only insofar as it documents the tap contract; the integration test
in Task 4 can be written against `DepthL2RawRecorder` directly without importing
`main.py`.

**Scope**:
- Exactly ONE new guarded, non-blocking call after line `:406`
  (`dom_processor.apply_depth_update(depth)` success), beside the existing
  `depth_hf_recorder.on_depth()` call at `:423-425`:
  ```python
  if self.depth_l2_raw_recorder:
      self.depth_l2_raw_recorder.on_depth(depth, book_snapshot_if_checkpoint_tick)
  ```
- Instantiate `self.depth_l2_raw_recorder` as `None` by default (manual-start only,
  per spec requirement 6 — no supervisor auto-start this slice). Wire actual
  instantiation only through the Task 3 control surface (start/stop), never at
  `main.py` module import or app startup by default.
- Do NOT alter the order, branching, or return semantics of
  `apply_depth_update`. Do NOT touch the existing `depth_hf_recorder.on_depth()`
  call or its surrounding lines beyond adding the new guarded call.
- Snapshot construction for the checkpoint tick (`get_book_snapshot()`) must only
  be called when the recorder is active AND the checkpoint-interval gate fires —
  do not call `get_book_snapshot()` unconditionally on every depth tick (that
  would add unwanted overhead to the hot path even when the recorder is
  present but between checkpoint ticks). Decide whether this gating lives in
  `main.py` or inside `DepthL2RawRecorder.on_depth` — design says
  `on_depth(diff_message, book_snapshot_or_none)`, implying `main.py` (or a thin
  helper) computes the gate and only passes a snapshot when due; keep the gate
  check itself O(1) (timestamp comparison).

**Done when**:
- `main.py` diff is minimal (~5-8 lines), reviewable in isolation.
- Existing `backend/tests/test_depth_hf_recorder.py` and `test_depth_recorder.py`
  (or equivalent existing recorder tests) still pass unmodified — no regression
  (spec requirement 10).
- `pytest backend/tests -k "depth" -v` shows no new failures.

---

## Task 3 — Manual start/stop/status control surface

**Files**: MODIFY or CREATE (whichever mirrors `DepthHFRecorder`'s existing
control hook — likely `scripts/depth_recorder_cli.py` additions and/or
`backend/api/routes.py` additions, following the exact same pattern already used
for `DepthHFRecorder`'s CLI/API control).

**Satisfies spec requirements**: 6 (Manual-Start Only).

**Sequential**: yes — depends on Task 1 (class must exist) and ideally follows
Task 2 (so `main.py` has the `self.depth_l2_raw_recorder` attribute slot to
populate). Can run in parallel with Task 4's non-integration unit tests once Task 1
is done, but the integration test in Task 4 depends on this existing.

**Scope**:
- `start()` — instantiate `DepthL2RawRecorder`, acquire `.writer_lock`, begin
  accepting `on_depth()` calls (set `self.depth_l2_raw_recorder` in the running
  app/supervisor context to a live instance).
- `stop()` — flush remaining buffers, release `.writer_lock`, set the reference
  back to `None`.
- `status()` — report buffer sizes, last flush timestamp, lock state, retention
  config — mirror whatever `DepthHFRecorder.status()` (or its CLI/API equivalent)
  already exposes.
- Explicitly NOT wired into `scripts/supervisor.py` auto-start sequence. Do not
  add this recorder to the supervisor's default startup list.

**Done when**:
- `python scripts/depth_recorder_cli.py status` (or equivalent) can report on the
  new recorder without starting it automatically.
- Supervisor `start`/`stop`/`status` behavior is otherwise unchanged (spot-check
  `python scripts/supervisor.py status` still works, no new required component).

---

## Task 4 — Test suite

**Files**: CREATE `backend/tests/test_depth_l2_raw_recorder.py`

**Satisfies spec requirements**: 10 (Scenario-Level Test Coverage), and serves as
the acceptance surface for requirements 1, 2, 3, 4, 5, 7, 8, 9.

**Sequential**: yes — depends on Task 1 (and Task 3 for the one integration test
that exercises start/stop). Can be drafted in parallel with Task 2/3 once Task 1's
class shape is stable, but final pass requires Tasks 1-3 merged.

**Scope** (per design Testing Strategy):
1. **Nested round-trip test**: write synthetic diff rows with variable-width
   bid/ask lists (including an empty side `[]` and a `qty=0` entry) through the
   writer, read back, assert values match — including asserting the read-back
   list-column normalization (numpy.ndarray vs list) matches whatever convention
   Task 1 picked.
2. **Non-blocking hot-path test**: call `on_depth()` N times directly (no flush
   triggered), assert only buffer length changed and no I/O occurred (e.g. mock
   `run_in_executor`/filesystem calls and assert they were NOT invoked during
   `on_depth()`, only during an explicit flush).
3. **Writer-lock test**: assert `O_CREAT|O_EXCL` lock acquisition fails when
   already held; assert stale-PID lock (simulate a dead PID) is swept and
   reacquired; assert two `DepthL2RawRecorder` instances cannot both hold the
   lock concurrently.
4. **Sidecar recovery test**: write a corrupt parquet file, assert the recorder
   recovers (renames to `.corrupt-*` sidecar, continues without crashing).
5. **Retention/prune test**: create day-files older than `retention_days`, call
   `delete_before`/prune, assert old files removed and recent files kept, in both
   `diff/` and `checkpoint/` subdirs.
6. **Integration test — book reconstruction fidelity**: replay a sequence of
   diffs from a starting checkpoint (using the recorder's own written
   diff+checkpoint files, or synthetic equivalents), reconstruct the book by
   applying diffs on top of the checkpoint, and assert the reconstructed book
   state equals what `DOMProcessor` produced for the same diff sequence
   (independent-truth comparison, not snapshot-vs-snapshot of the same code path
   — per CLAUDE.md fidelity-audit rule).
7. **Regression guard**: run existing `test_depth_hf_recorder.py` /
   `test_depth_recorder.py` (whichever exist) in the same pytest session and
   confirm no interference (separate lock files, separate dirs).

**Done when**:
- `pytest backend/tests/test_depth_l2_raw_recorder.py -v` — all tests pass.
- `pytest backend/tests -k depth -v` — no regressions in existing depth recorder
  tests.
- `pytest` (full default `backend/tests` scope per `pytest.ini`) — no regressions
  project-wide.

---

## Task 5 — Document the user-run measurement spike

**Files**: MODIFY `scripts/measure_l2_raw_size.py` (already created by design
phase, docstring/usage only) and/or add a short section to
`docs/NAUTILUS_BACKTESTER_USAGE.md` or a new short doc — pick whichever existing
doc location fits; do not create a new top-level doc file unless none fits.

**Satisfies spec requirements**: supports finalizing spec requirement 5 (Rolling-
Window Retention window length) and the config defaults in requirements 2/5 — this
task does NOT change code behavior, only documents how the user closes the open
config-tuning loop.

**Sequential**: independent — can run any time after Task 1 lands (script already
exists); has no code dependency on Tasks 2-4.

**Scope**:
- Document invocation: `python scripts/measure_l2_raw_size.py --minutes N` (or
  whatever the actual CLI flag is — verify against the existing script rather than
  assuming).
- Document that this is a **USER-RUN, NOT agent-runnable** spike — requires live
  Binance market hours / a live WS connection, cannot be executed by an agent in
  this session.
- Document what the user does with the output: use measured bytes/day and
  level-count/diff-width distributions to set final `retention_days`,
  `checkpoint_interval_s`, `level_cap` config values passed to
  `DepthL2RawRecorder`'s constructor (or its control-surface `start()` call from
  Task 3) — no code change required to apply new values, just config.
- Explicitly note in the doc: this does NOT block shipping the recorder with its
  documented defaults (`checkpoint_interval_s=1.0, retention_days=7,
  level_cap=0`); it only refines those defaults post-deployment.

**Done when**:
- Doc section exists and is discoverable (linked from the doc it lives in, or
  from `scripts/measure_l2_raw_size.py`'s own docstring/`--help` output).
- No agent task is created to "run" the spike — confirmed absent from this task
  list and from any CI/test command.

---

## Test Coverage Summary (maps to spec requirement 10)

| Spec Requirement | Verified by |
|---|---|
| 1. Diff-Stream Capture with Real Sequence Numbers | Task 4.1, 4.6 |
| 2. Periodic Full-Book Checkpoints | Task 4.1, 4.6 |
| 3. Non-Blocking Hot-Path Capture | Task 4.2 |
| 4. Coexistence and Single-Writer Safety | Task 4.3, 4.7 |
| 5. Rolling-Window Retention | Task 4.5 |
| 6. Manual-Start Only | Task 3 (manual verification), absence from supervisor auto-start list (code review) |
| 7. Deterministic, Fidelity-Preserving Capture | Task 4.6, code review of Task 1/2 (no `time.monotonic()`/`datetime.now()` in decision paths) |
| 8. Queue-Position Modeling Out of Scope | Code review of Task 1 (no order-ID fields in schema) |
| 9. Replay/Detector/Nautilus Wiring Out of Scope | Code review — grep for consumers of `data/btcusdt/depth_l2_raw/` outside this change; none expected |
| 10. Scenario-Level Test Coverage | Task 4.7 + full `pytest` run |
