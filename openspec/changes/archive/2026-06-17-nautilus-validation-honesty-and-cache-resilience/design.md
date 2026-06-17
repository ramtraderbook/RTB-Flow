# Design: nautilus-validation-honesty-and-cache-resilience

Architecture-level HOW for the trust-contract + operational-resilience change. Tasks (WHAT-to-do
steps) are produced by sdd-tasks. Every behavioral change names the reproduction test that MUST fail
on current code first (REPRODUCE-WITH-TEST-FIRST).

FIDELITY is the gate (CLAUDE.md rule #1): backtest == live, deterministic, single sim-time source.
Decisions that touch that contract are flagged explicitly.

---

## 1. Architecture approach

No new layers. The change hardens three existing seams in `backend_nautilus/` + `scripts/`:

- **Cache build pipeline** (`scripts/build_cache_nautilus.py` → `backend_nautilus/backtest/cache.py`):
  add idempotency, observability, and honest exit codes around the existing chunk/day loop. The
  canonical key resolver (`resolve_nautilus_cache_context`) stays the single source of truth — no
  hand-rolled keys.
- **Result classification** (`scripts/run_backtest_nautilus.py:_classify_result`): tighten the pure
  function that maps (execution_mode, cache, gate, coverage) → `result_class`. This is the trust
  contract boundary. All mutation flows through `_annotate_result_class` already.
- **Native exit lifecycle** (`backend_nautilus/signals/yaml_signal_strategy.py`): decouple position
  state clearing from synchronous inline processing, gated by event confirmation — without changing
  the compat path or any bit-exact output.

The work is split into three chained PR slices ordered low → high risk, exactly as the proposal
defines. The design fixes the enum shape, the consumer-audit list, the marker schemas, and the
synchronization point so each slice is mechanically executable.

---

## 2. Slice 1 — Cache Resilience

### WS-A.1 — Chunk-level skip guard

**Where**: top of `_build_chunk` (`scripts/build_cache_nautilus.py:110`), BEFORE
`build_raw_actors_and_strategy` (line 188) and before `BacktestEngine` construction (line 195).

**Design**: the save-day set and the cache key context are already computable from args alone — the
engine is not needed to know what files a completed chunk would have produced. Reorder so the guard
runs first:

1. Compute `save_dates` (the existing logic at lines 167-174) and `cache_context =
   resolve_nautilus_cache_context(symbol=args.symbol, execution_mode="compat_fixed_slippage",
   actor_plan={... full_actor_plan ...})` — IDENTICAL call to the current one at lines 178-187. Move
   these above engine construction.
2. Build the per-day `CacheKey` for every `day_str in save_dates` using `cache_context` fields (same
   construction as lines 249-256).
3. Guard:
   ```python
   if not args.force:
       storage = CacheStorage(Path(args.cache_dir))
       if save_dates and all(storage.exists(key_for(d)) for d in sorted(save_dates)):
           return (0, 0, 0.0)   # all save-days already cached under current key
   ```
4. If the guard does not fire, proceed to engine construction exactly as today.

**Contract**: early-return `(0, 0, 0.0)` matches the existing return tuple `(days_cached,
total_ticks, elapsed)`. A skipped chunk reports 0 cached / 0 ticks — correct, it did no work.
**`--force` composition**: the guard is wrapped in `if not args.force`, so `--force` bypasses both
the chunk-skip AND the existing per-day skip (line 275). Consistent semantics.

**FIDELITY**: zero correctness risk — pure performance/resilience. The MUST-USE constraint is that
the key comes from `resolve_nautilus_cache_context` (same `code_hash`, `actor_plan_hash`,
`engine_order_hash` the evaluator relies on). A hand-rolled key would skip days the evaluator cannot
actually load → silent miss. This is the OPERATIONAL RISK from the proposal; mitigated by reuse.

**Reproduce-first test** — `backend_nautilus/tests/test_cache_chunk_skip.py` (new):
`test_build_chunk_skips_engine_when_all_save_days_cached` — pre-seed `CacheStorage` with valid
DayCache files for all save-days under the current resolved key, monkeypatch
`build_raw_actors_and_strategy` to raise, call `_build_chunk`, assert it returns `(0,0,0.0)` and the
patched builder was never invoked. MUST fail today (builder is called before any skip check).

### WS-A.2 — Range-by-range driver (NEW script)

**Decision**: a NEW standalone script, NOT a mode flag (proposal open-question resolved). Keeps
`build_cache_nautilus.py` single-responsibility; the driver is a thin orchestration layer that calls
it via subprocess. Cross-platform (no PowerShell), replaces `tmp/nautilus_cache_rebuild/`.

**Path**: `scripts/build_cache_range_driver.py`.

**Range definition**: monthly by default (calendar months clipped to `--from`/`--to`), with
`--range-days N` to override to fixed-width windows. Monthly is the natural unit for the documented
6-month builds and gives ~6 markers for a half-year.

**Behavior**: for each range in order:
1. If a valid done-marker exists (see schema) AND `--force` not set → skip, log "range already done".
2. Else invoke `build_cache_nautilus.py --from <r0> --to <r1> --workers <w> [--force]` via
   `subprocess.run([sys.executable, ...])`. **Use the same interpreter** (`sys.executable`) so the
   driver inherits `.venv-nautilus`.
3. On child `returncode == 0` AND verify gate passes (WS-A.3) → write the done-marker atomically.
4. On non-zero child exit OR verify-gate failure → do NOT write marker; record failure; continue or
   abort per `--stop-on-error` (default: stop, so the operator sees the first failure).

**Marker schema** — one JSON file per range in `<cache-dir>/_range_markers/<from>__<to>.done.json`:
```json
{
  "schema_version": 1,
  "range_from": "2026-01-01",
  "range_to": "2026-01-31",
  "completed_utc": "2026-06-16T12:00:00Z",
  "code_hash": "<resolve_nautilus_cache_context().code_hash>",
  "actor_plan_hash": "<...>",
  "engine_order_hash": "<...>",
  "days_expected": 31,
  "days_present": 31,
  "verify": {"coverage_ok": true, "spot_check_ok": true, "spot_check_day": "2026-01-15"}
}
```

**Atomic write**: write to `<name>.tmp` then `os.replace()` to final name (atomic on Windows + POSIX).
A killed driver mid-write leaves a `.tmp` (ignored on relaunch), never a half-written marker.

**Skip-on-relaunch validity**: a marker is honored only if its `code_hash`/`actor_plan_hash`/
`engine_order_hash` match the CURRENT resolved context. If code changed (WS-B.5 expansion), the
marker is stale → range is rebuilt. This composes the marker layer with the cache-key layer so the
two never disagree.

**Detached/background execution**: the driver is a normal long-running process; it writes
`cache_status.json` (WS-A.4) on every chunk so external monitoring works whether launched foreground,
`--daemon`-style detached, or under the supervisor. The driver itself does NOT fork; backgrounding is
the operator's shell concern (documented). Keep it simple and observable.

**Reproduce-first test** — `backend_nautilus/tests/test_cache_range_driver.py` (new):
- `test_driver_skips_range_with_valid_marker`: pre-write a matching marker, monkeypatch subprocess
  runner, assert it is NOT called for that range.
- `test_driver_writes_marker_only_after_verify_passes`: stub child success + passing verify → marker
  written; stub verify failure → no marker.
- `test_driver_marker_atomic_and_stale_on_code_hash_change`: marker with mismatched code_hash is
  ignored.

### WS-A.3 — Verify gate between ranges

**Where**: inside the driver, after a successful child build, before writing the marker.

**Design** — two-stage gate, reusing existing primitives:
1. **Coverage preflight**: call
   `backend_nautilus.backtest.cache.check_nautilus_cache_coverage(cache_dir, date_from, date_to,
   context)` (already exists, returns a `CacheCoverageReport` with stale + missing). Require
   `missing == []` and no stale entries for the range. This is the gate the proposal points at.
2. **Cache-vs-fresh spot-check**: pick one save-day in the range (default: middle day) and confirm the
   cached indicator stream matches a fresh native replay. **Reuse the existing parity helper** rather
   than inventing one: the parity logic lives in `backend_nautilus/tests/test_cache_parity.py` /
   `test_cache_parallel_fidelity.py`. Extract that comparison into a reusable function
   `backend_nautilus/backtest/cache.py::spot_check_day_against_fresh(cache_dir, day, context)` (or a
   `cache_verify.py` module) that the tests ALSO consume, so test and driver share one implementation.
   The function loads the cached DayCache and runs a one-day fresh replay, asserting snapshot values
   are bit-equal at each 5m boundary.

If both pass → marker written. Either fails → marker withheld, failure logged.

**FIDELITY**: the spot-check IS a fidelity assertion (cache == fresh replay). It must use the same
comparison the fidelity tests use — extracting one shared function prevents drift between "what the
test checks" and "what the driver checks".

**Reproduce-first test**: covered by `test_driver_writes_marker_only_after_verify_passes` above plus a
direct unit test `test_spot_check_detects_value_divergence` for the extracted helper (feed a tampered
cache file, assert it reports mismatch).

### WS-A.4 — `cache_status.json` heartbeat

**Where**: written by BOTH `build_cache_nautilus.py` (per-chunk) and the driver (per-range), into the
cache dir: `<cache-dir>/cache_status.json`.

**Schema**:
```json
{
  "schema_version": 1,
  "pid": 12345,
  "started_utc": "2026-06-16T10:00:00Z",
  "last_progress_utc": "2026-06-16T10:42:13Z",
  "phase": "building",                 // building | verifying | done | failed
  "chunks_done": 3,
  "chunks_total": 7,
  "days_cached": 90,
  "current_range": "2026-03-01 -> 2026-03-31",
  "last_error": null
}
```

**Heartbeat update points** in `build_cache_nautilus.py`:
- once at startup (after `parse_args`, before the loop) → `started_utc`, `chunks_total`, `phase=building`;
- at each chunk completion in BOTH sequential (after line 374) and parallel (after each
  `imap_unordered` result, line 406) paths → bump `chunks_done`, `days_cached`, `last_progress_utc`;
- at end → `phase=done` (or `failed` if exiting non-zero).

**Atomic write**: same tmp + `os.replace()` pattern. A monitor reading mid-update never sees partial
JSON.

**Concurrency note (parallel path)**: only the PARENT process writes `cache_status.json` (from the
`imap_unordered` consumer loop), never the workers — avoids multi-writer races. Workers communicate
progress through their return tuple, which the parent already receives.

**Reproduce-first test** — `test_cache_status_heartbeat.py` (new):
`test_status_json_updated_per_chunk` — run a tiny 2-chunk sequential build, assert `cache_status.json`
exists, is valid JSON, `chunks_done == chunks_total` and `phase == "done"` at end. Fails today (file
not written at all).

### WS-B.4 — Exit-code honesty + per-day failure tracking

**Problem (confirmed in code)**:
- Sequential path (line 370-379) catches a chunk exception, prints `ERROR`, but never `sys.exit(1)` →
  exits 0.
- Per-day exceptions inside `_build_chunk` (line 233-237 `except Exception: continue`) and missing
  parquet (line 216-217 `if not agg_path.exists(): continue`) are silently swallowed in BOTH paths;
  no failure count surfaces.

**Design**:
1. **Change `_build_chunk` return contract** from `(days_cached, total_ticks, elapsed)` to
   `(days_cached, total_ticks, elapsed, failures)` where `failures: list[dict]` records
   `{"day": str, "reason": "missing_parquet" | "replay_exception", "detail": str}`. Update the two
   `continue` sites to append a record before continuing. Update `_build_chunk_worker` to propagate
   the failure list in its return tuple.
2. **Sequential path**: accumulate `total_failures`. After the loop, if any chunk raised OR
   `total_failures` is non-empty → print a summary count and `sys.exit(1)`.
3. **Parallel path**: already exits 1 on chunk-level failure (line 408-410). Extend the summary to
   also account for per-day `failures` aggregated across workers, and exit 1 if any day-level failure
   occurred even when no whole chunk raised.
4. **Summary line** (both paths): `Failed days: N` with the first few `{day: reason}` entries.

**Distinction — missing parquet vs exception**: missing parquet for a day that has no data is
arguably expected (not a hard error), whereas a replay exception is a real failure. **Decision**: BOTH
count as failures that force a non-zero exit, because a "build that thinks it covered 2026-03-11 but
silently skipped it" is exactly the dishonest-success failure mode this slice targets. If an operator
intentionally builds a range with known-empty days, they use `--allow-missing-days` (new flag,
default off) to downgrade `missing_parquet` to a warning that does NOT fail the exit code. Replay
exceptions ALWAYS fail.

**FIDELITY**: no output meaning change for successfully-built days; this only adds honest failure
reporting. Safe.

**Reproduce-first test** — `backend_nautilus/tests/test_build_cache_exit_code.py` (new, subprocess):
- `test_sequential_exits_nonzero_on_chunk_exception`: invoke
  `build_cache_nautilus.py --workers 1` on a setup where `_build_chunk` raises (monkeypatch via a
  date with corrupt/forced-fail parquet, or a thin `--from/--to` pointing at a fixture dir), assert
  `returncode == 1`. Fails today (returns 0).
- `test_missing_day_counts_as_failure_unless_allowed`: build a range with one missing parquet, assert
  exit 1; rerun with `--allow-missing-days`, assert exit 0 + warning.

### WS-B.5 — Expand `code_hash` scope

**Where**: `backend_nautilus/backtest/cache.py:_compute_hash_for_backend_nautilus` (line 116-123).

**Current inputs**: `indicators/general`, `indicators/orderflow`, `indicators/technical`.

**Add** (exact list):
- `backend_nautilus/backtest/bar_snapshot_actor.py` — snapshot capture logic (what gets cached).
- `backend_nautilus/backtest/engine_runner.py` — actor wiring / `build_raw_actors_and_strategy`.
- `backend_nautilus/registry/adapter.py` — value storage layer the snapshot reads.

**Decision — files, not the whole `backtest/` dir.** `_code_hash` does `rglob("*.py")` over each
directory. Hashing all of `backend_nautilus/backtest/` would pull in volatile / unrelated files
(report.py text formatting, config dataclasses, the cache module itself → self-reference churn) and
trigger needless rebuilds. Instead, extend `_code_hash` to accept individual file Paths in addition
to directories (it already iterates a list), and pass the three specific files plus the three
indicator dirs. This is surgical and matches the explorer's "reasonable compromise".

**MUST NOT hash volatile files**: `_code_hash` only reads what is passed; with the file-level list we
never touch `__pycache__`, `*.pyc`, caches, or generated artifacts. (Even with dir globs, `rglob`
matches `__pycache__/*.pyc`? No — pattern is `*.py`, so `.pyc` is excluded; but `__pycache__`
contains only `.pyc`, so it is naturally skipped. Confirmed safe.) Keep the file-level approach to
avoid pulling in `cache.py` itself.

**REBUILD-FREQUENCY (accepted risk)**: changing any of the three added files now invalidates cache —
the DESIRED behavior. Zero migration cost because the cache was deleted. Document in
`docs/INDICATOR_CACHE.md` that edits to snapshot/runner/adapter now trigger rebuilds.

**Reproduce-first test** — `backend_nautilus/tests/test_cache_contract.py` (extend):
`test_code_hash_changes_when_snapshot_actor_changes` — compute hash, monkeypatch the read of
`bar_snapshot_actor.py` bytes (or use a tmp copy + patched project root), assert the hash differs.
Fails today (file not in hash inputs).

---

## 3. Slice 2 — Reporting / Validation Honesty

### WS-B.1 — Coverage shortfall demotes `result_class`

**Where**: `_classify_result` (`scripts/run_backtest_nautilus.py:335-356`) and its three call sites
via `_annotate_result_class` (lines 1270, 1383, 1742). `days_missing` is ALREADY computed and stored
in `metrics["days_missing"]` (lines 1268, 1381, 1738) — the bug is that `_classify_result` never reads
it.

**Design — new parameter(s) on `_classify_result`**:
```python
def _classify_result(*, execution_mode, used_cache, gate_status,
                     validation_status=None,
                     days_missing: list[str] | None = None,
                     max_ticks: int = 0) -> str:
```
Demotion logic (native path only):
```python
if used_cache:
    return RESULT_SCREENING          # unchanged — cache runs already screening
if execution_mode == "nautilus_trade_fill":
    coverage_incomplete = bool(days_missing) or (max_ticks and max_ticks > 0)
    if gate_status.get("gate_status") == "passed" and validation_status != "WARNING" \
            and not coverage_incomplete:
        return RESULT_VALIDATED
    return RESULT_EXPERIMENTAL
if execution_mode == "compat_fixed_slippage":
    return RESULT_COMPAT             # WS-B.3
return RESULT_BLOCKED
```

**Demotion target**: `RESULT_EXPERIMENTAL` for native (consistent with the existing WARNING/untested
demotions). NOT a new "PARTIAL" class — the report TEXT already prints the `(PARTIAL — N days
missing)` annotation (lines 1296, 1412, 1785), so the human-readable detail is preserved while the
machine class is the honest EXPERIMENTAL.

**Threshold semantics (documented)**: ANY missing day demotes (`bool(days_missing)`), and ANY
`--max-ticks > 0` truncation demotes. Rationale: VALIDATED is the promote-to-paper signal; partial
coverage or a truncated run is, by definition, not validated. No "N% coverage is good enough"
fuzziness — fidelity-first means binary.

**Cache-run confirmation (proposal open-question)**: cache runs hit `if used_cache: return
RESULT_SCREENING` first, so they are UNAFFECTED by the new parameters. Confirmed — no change to the
SCREENING contract.

**Wiring**: update the three `_annotate_result_class` call sites to forward `days_missing` and
`max_ticks` (both already in scope as `_days_missing_list` and `args.max_ticks`). Update
`_annotate_result_class` signature to accept + pass them through.

**Reproduce-first test** — `backend_nautilus/tests/test_run_backtest_nautilus_native_metrics.py`
(extend, no Nautilus needed — pure function):
- `test_classify_demotes_to_experimental_when_days_missing` (the exact test from the explore plan).
- `test_classify_demotes_to_experimental_when_max_ticks_truncated`.
- `test_classify_validated_when_full_coverage_and_gate_passed` (guard against over-demotion).
All fail today (function ignores the fields / doesn't accept them).

### WS-B.3 — compat result class (KEY DECISION)

**DECISION: introduce a new explicit `RESULT_COMPAT = "COMPAT"` enum value.** Rejected alternatives:
- *Reuse `RESULT_EXPERIMENTAL`*: loses information — compat is not an experimental native run, it is a
  deliberate legacy baseline. Conflating them hides WHY the result isn't validated.
- *Keep `RESULT_VALIDATED`*: the exact dishonesty this change exists to remove. A compat run has no
  fidelity gate, coverage, or freshness — calling it VALIDATED could promote a strategy to paper
  without native-fill validation. REJECTED.

`RESULT_COMPAT` says precisely: "baseline regression number from the legacy TradeSimulator path, NOT a
validated native-fill result." Add constant next to the others (line 49):
`RESULT_COMPAT = "COMPAT"`.

**EXACT consumer-audit checklist** — every place that reads/produces `result_class`, with required
action. This is the breaking-contract surface the proposal mandates:

| # | File:where | Current behavior | Required action |
|---|------------|------------------|-----------------|
| 1 | `scripts/run_backtest_nautilus.py:354-355` (`_classify_result`) | compat → `RESULT_VALIDATED` | Change to `RESULT_COMPAT`. PRIMARY change. |
| 2 | `scripts/run_backtest_nautilus.py:46-49` constants | no COMPAT | Add `RESULT_COMPAT = "COMPAT"`. |
| 3 | `backend_nautilus/api/backtest_routes.py:783,799` | passes `result_class` through to API payload | No logic change, but confirm the frontend/consumers treat `COMPAT` distinctly (not as VALIDATED). Add to response docs. |
| 4 | `backend/api/generator_routes.py` SCREENING→VALIDATED promotion (line 144, 1367) | promotion lineage keyed on VALIDATED | Confirm promotion only accepts `VALIDATED` and explicitly REJECTS `COMPAT`. Add guard/assert if absent. |
| 5 | `scripts/run_batch_nautilus.py:152-153` | asserts batch emits `SCREENING` | Unaffected (batch is cache/SCREENING). Confirm assertion still holds. |
| 6 | `backend_nautilus/generator/nautilus_batch_worker.py:306` | sets `SCREENING` always | Unaffected. Confirm. |
| 7 | `backend_nautilus/backtest/nautilus_cache_evaluator.py:316` | sets `SCREENING` | Unaffected. Confirm. |
| 8 | `backend/generator/fitness.py:92` | `result_class` default `LEGACY`/`SCREENING` | Confirm no code path coerces COMPAT→VALIDATED; add COMPAT to allowed enum docstring. |
| 9 | `backend/generator/storage.py:411-422,1620-1621` | DB column `result_class` TEXT, promotion invariant "only SCREENING rows" | No schema change (TEXT). Confirm the promotion invariant guard does not accept COMPAT as promotable. |
| 10 | `tests/test_fitness_result_class.py` | tests fitness result_class | Add COMPAT case; assert COMPAT is never treated as VALIDATED. |
| 11 | `backend_nautilus/tests/test_run_backtest_nautilus*.py`, `test_api_backtest.py`, `test_batch_evaluator.py`, `test_native_parity_second_strategy.py` | assert on result_class values | Update any test asserting compat == VALIDATED to expect COMPAT. |
| 12 | Frontend payload consumers (result_class badge) | display VALIDATED/SCREENING | Out-of-repo-scope for this design doc, but flag: any UI badge mapping must add a COMPAT badge and NOT render it as a green "validated" state. sdd-tasks adds a frontend audit task. |

**Mandatory rule**: NO silent `COMPAT → VALIDATED` coercion anywhere. Every consumer either treats
COMPAT distinctly or explicitly rejects it from validated-only paths.

**Reproduce-first test**:
`test_classify_compat_returns_compat_not_validated` — assert
`_classify_result(execution_mode="compat_fixed_slippage", ...) == RESULT_COMPAT`. Fails today (returns
VALIDATED).

### WS-B.7 — Warmup-boundary fidelity test

**Where**: new test `backend_nautilus/tests/test_cache_warmup_boundary.py` (or extend
`test_cache_parallel_fidelity.py`).

**Design**: build a cache over a 2-chunk range with `chunk_days=2, warmup_days=14, workers=1` (and a
parallel variant `workers=2`). Assert a warmup-dependent indicator (e.g. a percentile-based one like
`volume_15m_percentile`, or `vwap_weekly`) is non-None on the FIRST save-day of the SECOND chunk, and
that its value matches a single-chunk reference build covering the same days (cross-boundary
equality). This is the regression guard the proposal calls for; it reuses the spot-check helper from
WS-A.3 for the value comparison.

**FIDELITY**: this is a fidelity test, no production code change. It guards against future chunk-logic
regressions silently breaking warmup propagation.

---

## 4. Slice 3 — Native Exit Timing (HIGH RISK, LAST)

### WS-C — Delay `_current_position` clear until fill confirmation

**Problem (confirmed in code)** — `_check_exit_at_price` (line 548-553):
```python
if self._sim is not None:
    self._sim.on_exit_signal(...)        # compat path
else:
    self._submit_native_exit(...)        # native: order SUBMITTED, fill NOT confirmed
self._process_exit_inline(exit_sig)      # clears _current_position synchronously, BOTH paths
return exit_sig.close_pct >= 100.0
```
`_process_exit_inline` (line 555) sets `_current_position = None` on full close, before Nautilus's
`on_position_closed` fires for the native path. Window: strategy thinks flat while the Nautilus ledger
still holds the trade. Operationally zero in backtest (SimulatedExchange fills synchronously in the
same dispatch), real in live/async.

**Design — split the two paths; native defers, compat stays bit-exact**:

1. **Compat path UNCHANGED**: when `self._sim is not None`, keep the exact current sequence
   (`on_exit_signal` + `_process_exit_inline`). This is the bit-exact contract — the compat path must
   produce identical output before/after. Do NOT route compat through the deferred logic.

2. **Native path**: replace the synchronous `_process_exit_inline` call with a deferred clear keyed on
   the position-closed event:
   - `_submit_native_exit(...)` submits the order as today.
   - For a PARTIAL exit (TP1, `close_pct < 100`): the position remains open; apply the
     `remaining_pct`/`tp1_hit` update immediately (this is local strategy bookkeeping, not a
     flat-state claim) — same as `_process_exit_inline`'s else branch. No async hazard here.
   - For a FULL close (`close_pct >= 100`): do NOT set `_current_position = None` inline. Instead set a
     pending flag (`self._native_exit_pending = True` / store the exit signal) and clear
     `_current_position` only inside `on_position_closed` (the Nautilus event handler) when the fill
     for this position confirms.

3. **Synchronization point**: `on_position_closed(self, event)` (Nautilus `Strategy` lifecycle hook).
   On that event: assert it corresponds to the pending exit, set `_current_position = None`, clear
   `_native_open_trade` / `_native_exit_pending`. This closes the window: position state and ledger
   state flip together, atomically from the strategy's view.

4. **Return value**: `_check_exit_at_price` returns `exit_sig.close_pct >= 100.0` to tell the caller
   "stop iterating prices this bar". KEEP this return as-is — it is a per-bar iteration guard, not a
   flat-state assertion. Even though `_current_position` is not yet None, returning True is correct:
   we've submitted the closing order and must not fire another exit on the same position this bar.
   This is the subtle point that keeps backtest output identical.

**Why backtest output stays bit-exact**: in `BacktestEngine`, `submit_order` for a market order fills
synchronously WITHIN the same event dispatch — `on_position_closed` fires before control returns to
the next bar/tick. So by the time the next entry evaluation runs, `_current_position` IS already None
(set by the event handler). The OBSERVABLE sequence of (entry, exit, fill, next-entry) is unchanged;
only the INTERNAL mechanism of WHO clears the field moves from inline to event-driven. PnL, fills,
trade ledger, equity curve → identical. In live (async), the event genuinely arrives later and the
window is correctly closed.

**FIDELITY — this is the rule-#1-critical decision.** Gate (per proposal): the slice ships ONLY if
ALL of these pass bit-identical before vs after:
- `backend_nautilus/tests/test_native_parity*.py` (entire suite — `test_native_parity_second_strategy.py`, etc.)
- `backend_nautilus/tests/test_backtest_determinism.py`
- `backend_nautilus/tests/test_determinism_nautilus_fill.py`
- compat path output unchanged (compat is not touched, but assert it).

If `on_position_closed` does NOT fire synchronously in the BacktestEngine for market orders (must be
verified empirically before coding), this design is INVALID and the fallback is: keep inline clear for
backtest, add a live-only deferred path guarded by `live_mode` — but that reintroduces a
backtest/live branch in execution logic, which CLAUDE.md discourages. PREFER the unified deferred
design IF the synchronous-fill assumption holds. **sdd-tasks must include an empirical verification
task (a probe test that asserts `on_position_closed` fires within the same `engine.run` dispatch
before the next bar) as the FIRST step of this slice.**

**Reproduce-first test** — `backend_nautilus/tests/test_native_exit_fill_timing.py` (new,
integration): drive a BacktestEngine through an entry then a full-close exit; assert that
`_current_position` becomes None only after `on_position_closed` has fired (not immediately after
`_submit_native_exit`). On current code this is hard to observe because both happen in the same call;
the test instead asserts the invariant "there is never a tick where `_native_open_trade is not None`
AND `_current_position is None`" — which FAILS on current inline code (the window exists, even if
zero-width in wall-time, the state ordering is wrong) and PASSES after the deferred design.

---

## 5. Cross-cutting: data flow & integration points

```
build_cache_range_driver.py  (NEW — WS-A.2)
    │  per range, subprocess →
    ▼
build_cache_nautilus.py
    │  _build_chunk (WS-A.1 skip guard, WS-B.4 failures)
    │      └─ resolve_nautilus_cache_context() ──┐  (canonical key — shared)
    │  cache_status.json heartbeat (WS-A.4)       │
    ▼                                             │
backend_nautilus/backtest/cache.py               │
    _compute_hash_for_backend_nautilus (WS-B.5) ──┘ (now includes snapshot/runner/adapter)
    check_nautilus_cache_coverage  ← WS-A.3 verify gate
    spot_check_day_against_fresh (NEW, shared by driver + WS-B.7 test)

run_backtest_nautilus.py  (single-run + API path)
    _classify_result (WS-B.1 coverage demotion, WS-B.3 RESULT_COMPAT)
        → _annotate_result_class → metrics["result_class"]
            → backtest_routes.py → API/frontend (consumer audit #3, #12)
            → generator promotion (consumer audit #4, #9)

yaml_signal_strategy.py  (Slice 3, isolated)
    _check_exit_at_price → native: defer clear to on_position_closed (WS-C)
```

**Single sim-time source**: none of these changes introduce `time.monotonic()` / `datetime.now()`
into the indicator/signal output path. `cache_status.json` uses wall-clock UTC for the HEARTBEAT
timestamp only (observability metadata, never read by the pipeline) — compliant. `_GATE_STALENESS`
already uses wall-clock for gate-age, which is metadata, not pipeline output.

---

## 6. ADR-style decisions

- **ADR-1 (WS-A.2)**: Range driver is a NEW script, not a mode flag. *Rationale*: single-responsibility,
  thin subprocess orchestration, no risk to the builder's hot path. *Rejected*: mode flag inside
  `build_cache_nautilus.py` (couples orchestration to the worker, harder to reason about exit codes).
- **ADR-2 (WS-B.3)**: Introduce `RESULT_COMPAT` rather than reuse EXPERIMENTAL or keep VALIDATED.
  *Rationale*: most honest, preserves "why not validated" information, fidelity-first. *Rejected*:
  EXPERIMENTAL (lossy), VALIDATED (the dishonesty being removed).
- **ADR-3 (WS-B.1)**: Binary demotion — ANY missing day or ANY truncation → EXPERIMENTAL.
  *Rationale*: VALIDATED is the promote-to-paper gate; partial coverage is not validated, full stop.
  *Rejected*: percentage-coverage threshold (fuzzy, invites "good enough" promotion).
- **ADR-4 (WS-B.5)**: Hash specific files (snapshot/runner/adapter) not the whole `backtest/` dir.
  *Rationale*: avoid volatile-file churn (report.py, cache.py self-reference). *Rejected*: full-dir
  glob (over-invalidates).
- **ADR-5 (WS-C)**: Unified event-driven clear for native, compat untouched, gated on empirical
  synchronous-fill verification. *Rationale*: avoids a backtest/live branch while closing the live
  hazard; preserves bit-exact backtest. *Rejected*: live-only `if live_mode` branch (violates the
  no-branch-in-execution-logic preference unless the unified design proves infeasible).
- **ADR-6 (WS-B.4)**: Missing parquet AND replay exception both fail the exit code by default;
  `--allow-missing-days` downgrades only missing-parquet. *Rationale*: silent skip of an expected day
  is the dishonest-success failure mode; explicit opt-out for known-empty ranges.

---

## 7. Risks (architectural)

1. **CONTRACT (WS-B.3)** — `RESULT_COMPAT` breaks any consumer keying on VALIDATED. Mitigated by the
   12-item audit checklist; tasks must touch every row.
2. **FIDELITY (WS-C)** — depends on the unverified assumption that `on_position_closed` fires
   synchronously in BacktestEngine for market orders. MUST be probed first; if false, design falls
   back to a `live_mode` branch. This is the single highest-risk unresolved item.
3. **OPERATIONAL (WS-A.1)** — skip guard correctness hinges on reusing `resolve_nautilus_cache_context`.
   Tested by the chunk-skip reproduction test.
4. **REBUILD-FREQUENCY (WS-B.5, accepted)** — more frequent cache invalidation by design.
5. **SHARED-HELPER drift (WS-A.3/B.7)** — extracting the spot-check forces driver and fidelity tests to
   share one comparison; if not extracted cleanly they could diverge. Mitigated by making the tests
   consume the same function.
