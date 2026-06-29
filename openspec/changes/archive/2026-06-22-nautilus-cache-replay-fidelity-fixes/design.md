# Design: nautilus-cache-replay-fidelity-fixes

Architecture-level HOW for the fidelity-verifier-correctness + builder-robustness change. Tasks
(WHAT-to-do steps) are produced by sdd-tasks. Every behavioral change names the reproduction test
that MUST fail on current code first (REPRODUCE-WITH-TEST-FIRST).

FIDELITY is the gate (CLAUDE.md rule #1): backtest == live, deterministic, single sim-time source,
bit-exact. Finding 1 directly corrupts the ONE drift detector, so it is flagged FIDELITY-CRITICAL.
None of these fixes change a single cached snapshot value, and none bump `code_hash` — existing
on-disk cache stays valid (no ~3h rebuild).

---

## 1. Architecture approach

No new layers, no new modules. The change hardens existing seams in `backend_nautilus/backtest/` and
`scripts/`. The guiding principle is the SAME one that created `cache_build_core.py`: the two cache
builders (in-process facade `nautilus_cache.py::build_nautilus_cache` and CLI
`scripts/build_cache_nautilus.py::_build_chunk`) must behave identically on every shared seam. Today
they diverge on four points; this change re-converges them.

Seams touched:

- **Per-day metadata write** (both builders) — the `warmup_days` field must record the TRUE per-chunk
  injected warmup count, not the raw configured parameter (F1).
- **Engine shutdown lifecycle** (both builders) — a single shared `finalize_engine()` helper in
  `cache_build_core.py`, wrapped in try/finally around the chunk loop, recording `engine.end()`
  failures into the report (F2).
- **Cache readability primitive** (`cache.py::_is_corrupt`) — extend the existing single shared
  readability check to validate the `snapshots` payload structure, preserving the no-hard-reject read
  contract (F3).
- **Tick accounting** (both builders) — only successfully-replayed days contribute ticks (F4).

### CRITICAL discovery during design (scope correction for sdd-tasks)

The proposal scoped Findings 1 and 4 to the FACADE (`nautilus_cache.py`) only. Reading the CLI
builder proves BOTH bugs also live in `scripts/build_cache_nautilus.py`:

- **F1 in CLI**: `scripts/build_cache_nautilus.py:377` writes `"warmup_days": args.warmup_days` — the
  raw configured parameter, identical inversion to the facade's line 449. The CLI is the PRIMARY
  parallel builder (it runs the `multiprocessing.Pool`), so its caches are exactly the ones the
  fidelity verifier re-checks. Fixing only the facade would leave the more-used path corrupt.
- **F4 in CLI**: `scripts/build_cache_nautilus.py:324` runs `result.total_ticks += len(df)` BEFORE the
  `if not outcome.ok:` failure check at line 338 — same inflation as the facade's line 324/403.

Both builders must be fixed in lockstep. This is consistent with the proposal's own parity intent
("the two builders are meant to be identical via the shared seam") and does not expand the change's
risk surface (still metadata + reporting only, no snapshot values, no `code_hash`).

---

## 2. Finding 1 — warmup_days metadata inversion (FIDELITY-CRITICAL)

### Where
- Facade: `backend_nautilus/backtest/nautilus_cache.py:449` (`"warmup_days": warmup_days`).
- CLI: `scripts/build_cache_nautilus.py:377` (`"warmup_days": args.warmup_days`).

### Decision (open question 3 — RESOLVED)
Write the per-chunk injected warmup count, not the raw parameter.

- **Facade**: the correct value is ALREADY in scope as `save_start = chunk_warmup_counts[chunk_idx]`
  (line 333). `chunk_warmup_counts` comes from `chunk_with_warmup(..., return_warmup_counts=True)`,
  which by contract returns `0` for chunk 0 and `warmup` for chunks 1+. Replace the literal at line
  449 with `chunk_warmup_counts[chunk_idx]`. Both `save_start` and `chunk_warmup_counts[chunk_idx]`
  are the SAME integer; use whichever reads clearest (`save_start` is already the local alias).
- **CLI**: `_build_chunk` does not receive the integer count, but it computes the injected-warmup
  prefix exactly: it is `len(chunk_days) - len(save_dates)` (leading days not in `save_dates`).
  Capture this as a local `chunk_warmup_count = len(chunk_days) - len(save_dates)` right after
  `save_dates` is built (around line 201) and write `"warmup_days": chunk_warmup_count` at line 377.
  This avoids changing the `_build_chunk(chunk, save_from, args)` signature (which crosses the
  `multiprocessing.Pool` pickling boundary) — the value is derived locally from data already present.

### Both consumers verified consistent (open question 3 — confirmed, no companion change)
1. **`cache_verify.py:195`** reads `warmup_days = int(day_cache.metadata.get("warmup_days", 0))` and
   at line 280 replays `[day - warmup_days, day]` before comparing. With the corrected value:
   - chunk-0 days store `0` → verifier prepends NO warmup → matches how the cache was actually built
     (cold start). This is the documented "Cold chunk-0 exemption" (docstring lines 149-153). The
     pre-fix value `14` made the verifier prepend 14 phantom warmup days the cache never had →
     spurious `SpotCheckError` or, worse, a masked drift. FIXED.
   - chunk-1+ days store the real injected count (e.g. `14`) → verifier reproduces the exact build
     window. Unchanged from intended behavior.
2. **`nautilus_cache_evaluator.py:134`** (`_warmup_days_seen`) collects the DISTINCT set of
   `warmup_days` across loaded cache days, purely for screening-result VISIBILITY (it is surfaced as
   `"warmup_days": [...]` in the result envelope, line 118). The corrected value makes this MORE
   honest: a range built in chunks now correctly shows `[0, 14]` (chunk-0 day cold + warm days)
   instead of a misleading uniform `[14]`. No logic branches on the value; it is reporting only. NO
   companion change required. (The docstring even anticipates a "mixed set like `[5, 14]`".)

### code_hash impact: NONE
`warmup_days` is a metadata field, not part of `CacheKey`/`code_hash`/`actor_plan_hash`. Existing
on-disk cache files keep matching the current key and stay valid. Confirmed against `_raw_key`
(`cache.py:459`) and `_stale_fields` (`cache.py:472`) — neither reads `metadata["warmup_days"]`.

### REPRODUCE-WITH-TEST-FIRST
- **F1a**: build a tiny 2-chunk cache (or directly stamp via both builders) and assert the chunk-0
  day's `metadata["warmup_days"] == 0` and a chunk-1 day's `== injected_count`. Pre-fix this fails
  (both stamp the raw `14`).
- **F1b**: `spot_check_day_against_fresh` passes (bit-equal, `tolerance=0.0`) on a chunk-0 day built
  with the fixed metadata. Pre-fix the chunk-0 day stamps `14` → verifier prepends phantom warmup →
  mismatch.

---

## 3. Finding 2 — builder shutdown/cleanup parity

### Where
- Facade: `nautilus_cache.py:461-464` — `engine.end()` in a try/except that SWALLOWS the failure
  (only logs a warning; `report.is_complete` stays True). Not wrapped in try/finally, so an early
  error in the chunk loop skips `engine.end()` entirely.
- CLI: `scripts/build_cache_nautilus.py::_build_chunk` — VERIFIED it never calls `engine.end()` at
  all (no occurrence in the file).

### Decision (open question 1 — RESOLVED): shared helper in `cache_build_core.py`
Add `finalize_engine(engine, *, on_error)` to `cache_build_core.py`, used by BOTH builders. This
maximizes the parity that is the entire reason `cache_build_core` exists (mirrors the existing
`replay_one_day` seam). Duplicated try/finally in each builder is rejected — it reintroduces exactly
the drift this module was created to kill.

```python
# cache_build_core.py
def finalize_engine(engine: Any, *, on_error: Callable[[Exception], None] | None = None) -> None:
    """Shut down a BacktestEngine, routing engine.end() failures to on_error.

    Shared shutdown seam for BOTH cache builders (facade + CLI). engine.end()
    failures are NOT swallowed silently: the caller-supplied on_error sink records
    them (e.g. into report.errors) so is_complete reflects shutdown health.
    """
    try:
        engine.end()
    except Exception as exc:
        if on_error is not None:
            on_error(exc)
        else:
            raise
```

### Lifecycle wrapping
Each builder wraps `engine construction → chunk-day loop → finalize_engine` in try/finally so
`finalize_engine` ALWAYS runs even on an early exception in the day loop:

- **Facade** (per-chunk, since it builds one engine per chunk inside the `for chunk_idx` loop): wrap
  the day loop in `try:` and call `finalize_engine(engine, on_error=...)` in `finally:`. The
  `on_error` sink appends to `report.errors` and (decision below) increments a shutdown-failure
  signal so `is_complete` turns False.
- **CLI** (`_build_chunk` builds one engine per chunk): same — wrap the day loop in try/finally and
  call `finalize_engine(engine, on_error=...)` in `finally`, with `on_error` appending to
  `result.errors`.

### Where engine.end() failures get recorded (open question 1 — RESOLVED)
Route them into the report's existing error channel, NOT a new field:

- Facade: `on_error = lambda exc: report.errors.append(f"engine.end(): {type(exc).__name__}({exc})")`.
- CLI: `on_error = lambda exc: result.errors.append(f"engine.end(): {type(exc).__name__}({exc})")`.

`CacheBuildReport.is_complete` / `BuildChunkResult.is_complete` already factor `errors` (verify in
tasks: if `is_complete` only checks the day counters, extend it to also be False when `errors` is
non-empty — this is the minimal change that makes shutdown health visible). Recording into `errors`
(an existing list) keeps the report schema stable for downstream consumers.

### Determinism / fidelity
Shutdown-only seam. The happy path (no `engine.end()` exception) is byte-identical: same snapshots,
same `code_hash`, same cached values. Gate on existing cache build/parity tests.

### REPRODUCE-WITH-TEST-FIRST
- **F2a**: a FAKE engine whose `.end()` raises is finalized by `finalize_engine`; assert the error is
  routed to the sink (and NOT swallowed). Pre-fix the CLI never calls `end()` (fail), and the facade
  swallows it without recording (fail on the "recorded in report.errors" assertion).
- **F2b**: a build where `engine.end()` raises yields `report.is_complete == False` (after the
  `is_complete` extension). Use the FAKE-engine seam already established by the `replay_one_day`
  tests — no real Nautilus engine needed.

---

## 4. Finding 3 — `_is_corrupt` does not validate the snapshots payload

### Where
`backend_nautilus/backtest/cache.py:440-457` (`_is_corrupt`). It only calls `_raw_key(...)` to
provoke an exception; it never inspects `data["snapshots"]`. A gzip-readable but structurally corrupt
pickle (wrong tuple arity, non-dict values, non-int timestamp) passes `_is_corrupt() == False`, so
`dates_missing_in_cache` (line 751) treats it as present, and `_build_day_cache` (line 498) later
raises `ValueError`/`TypeError` while unpacking `for ts, vals, meta in data.get("snapshots", [])`.

### Decision (open question 2 — RESOLVED): validate INSIDE `_is_corrupt`
Extend `_is_corrupt` rather than wrapping `_build_day_cache` in `load()`. Rationale:

- `_is_corrupt` is the SINGLE shared readability primitive used by BOTH `check_integrity()` and the
  build skip-guard (`scripts/build_cache_nautilus.py:224`). Fixing it once protects every caller.
- `load()` already has its own try/except that returns `None` on a raw-read exception (lines 537-548),
  but it currently calls `_build_day_cache` OUTSIDE that try (line 554), so a structural unpack error
  still escapes. Centralizing the structural check in `_is_corrupt` is cleaner than adding a second
  try/except around `_build_day_cache` in two methods (`load` + `load_strict`).
- This keeps the readability contract in ONE place; `load`/`load_strict`/skip-guard all benefit.

### Exact structural contract validated (open question 2 — confirmed)
Inside `_is_corrupt`, after the existing `_raw_key` probe succeeds, validate the snapshots payload:

```python
snapshots = data.get("snapshots", [])
if not isinstance(snapshots, (list, tuple)):
    return True
for entry in snapshots:
    if not (isinstance(entry, (tuple, list)) and len(entry) == 3):
        return True            # arity must be exactly 3: (ts, vals, meta)
    ts, vals, meta = entry
    if not isinstance(ts, int):
        return True            # timestamp_ms must be an int
    if not isinstance(vals, dict):
        return True            # values must be a dict
    # meta is intentionally NOT type-constrained beyond unpacking: legacy
    # pickles may carry None/dict; _build_day_cache already does dict(meta or {}).
```

Decisions inside this contract:
- **Arity == 3** because `_build_day_cache` unpacks exactly `ts, vals, meta`. A 2- or 4-tuple is the
  crash class F3 targets.
- **`ts` must be `int`**. `_build_day_cache` does `int(ts)`; a non-numeric ts is corrupt. Note: bare
  `bool` is an `int` subclass but never occurs here and `int(True)` is harmless — no special-casing
  needed.
- **`vals` must be `dict`**. `_build_day_cache` does `dict(vals or {})`; a non-dict, non-None `vals`
  (e.g. a list) is corrupt.
- **`meta` is NOT constrained** beyond being the 3rd element, because `_build_day_cache` already
  defensively coerces with `dict(meta or {})`. Constraining it risks false-rejecting valid legacy
  pickles. This preserves the no-hard-reject contract.
- **Empty `snapshots == []`** passes (returns not-corrupt). An empty list is a VALID artifact
  (`save_empty` writes exactly that, `cache.py:429`). Must NOT be rejected.

### No false-reject of valid legacy pickles (risk mitigation)
The validation only rejects what `_build_day_cache` would CRASH on. Any pickle that currently loads
successfully has 3-tuples with int ts and dict vals by construction (both builders write
`RegistrySnapshot(timestamp_ms=int(...), values=dict(...), metadata={...})`, serialized as 3-tuples).
Empty-snapshot and legacy-key (pre-C3, no `engine_order_hash`) pickles are unaffected — the new check
never runs `_stale_fields` and never touches the key. Tasks MUST include a test that a well-formed
legacy/empty pickle is still treated as PRESENT (not corrupt).

### Read contract preserved
`_is_corrupt` returning `True` means "treat as a miss / rebuild", exactly as today. `load()` already
maps a corrupt candidate to `None` (miss); we add: when the EXACT path exists but is structurally
corrupt, `load()` must also return `None` instead of letting `_build_day_cache` raise. Implementation:
since `_is_corrupt` now catches structural corruption, route the exact-path branch of `load()` through
`_is_corrupt` (or guard `_build_day_cache` with it) so it returns `None` on a corrupt readable file.
Tasks will choose the minimal wiring; the CONTRACT is: structurally-corrupt-but-readable → miss, never
a crash, for BOTH `load()` and `load_strict()` callers that go through the skip-guard.

### REPRODUCE-WITH-TEST-FIRST
- **F3a**: write a gzip pickle with `snapshots=[(123,)]` (arity 2) or `[("notint", {}, {})]`; assert
  `_is_corrupt(path) is True`. Pre-fix returns `False`.
- **F3b**: `load(key)` and `load_strict(key)` on that corrupt file return a miss / raise the NAMED
  miss error (not a raw `ValueError` from unpacking). Pre-fix `load()` raises an unhandled exception.
- **F3c (no-regression)**: a well-formed pickle and an empty-snapshots pickle (`save_empty`) are
  treated as PRESENT (`_is_corrupt() is False`, `load()` returns the day).

---

## 5. Finding 4 — tick accounting inflates failed days

### Where
- Facade: `nautilus_cache.py:403-404` (`total_ticks += len(df); report.total_ticks += len(df)`) runs
  BEFORE the `if not outcome.ok:` check at line 416.
- CLI: `scripts/build_cache_nautilus.py:324` (`result.total_ticks += len(df)`) runs BEFORE the
  `if not outcome.ok:` check at line 338.

### Decision (open question 4 — RESOLVED): account AFTER the success check
Move the tick increment to after `outcome.ok` is confirmed True (rather than decrement-on-failure).
"Account after success" is the cleaner invariant — `total_ticks` only ever sees ticks that produced a
cached (or warmup-replayed-OK) day, and there is no transient over-count to undo.

Placement decision — what counts as a "successful" day for tick purposes:
- Count ticks for any day whose `replay_one_day` returned `ok=True`, INCLUDING warmup days (a warmup
  day that replayed OK did real engine work / consumed real ticks; it just isn't saved to a cache
  file). This matches the current semantics where ticks are a measure of replay WORK, not of files
  written. The fix only removes ticks from days that FAILED replay.
- Concretely: move the `+= len(df)` lines to immediately after the `if not outcome.ok: ... continue`
  block, before the `is_warmup_day` save-skip branch. A failed day hits `continue` first and never
  reaches the increment.

This keeps `df` read once (the `pd.read_parquet` stays where it is) and only relocates the two
accounting lines (facade) / one line (CLI).

### Reporting-only, no fidelity impact
`total_ticks` is a build-report metric, never an input to snapshot values or `code_hash`. Mitigation
risk is purely a metric-definition shift; covered by one regression test per builder.

### REPRODUCE-WITH-TEST-FIRST
- **F4**: a build (per builder) where one day's `replay_one_day` returns `ok=False` (FAKE engine
  raising in `run`) — assert that failed day's ticks are NOT in `report.total_ticks` /
  `result.total_ticks`, while a succeeding day's ticks ARE counted. Pre-fix the failed day's ticks
  are counted.

---

## 6. Components & data flow (unchanged shape)

```
build_nautilus_cache (facade)          _build_chunk (CLI, via mp.Pool worker)
        │                                         │
        ├── chunk_with_warmup(return_warmup_counts=True)  (shared, cache_build_core)
        │      → chunk_warmup_counts[idx]  ──┐    │  → len(chunk)-len(save_dates)
        │                                    │    │
        ├── per-day: replay_one_day(...)  ───┼────┤  (shared seam, cache_build_core)
        │      → ReplayDayOutcome(ok,ticks) │    │
        │                                    ▼    ▼
        │   F1: metadata["warmup_days"] = per-chunk count  (both)
        │   F4: total_ticks += len(df) AFTER outcome.ok    (both)
        │                                    │    │
        └── finally: finalize_engine(engine, on_error=→report.errors)  (NEW shared, F2)
                                             │
                                             ▼
                              CacheStorage.save(DayCache)  →  *.pkl.gz
                                             │
        load()/load_strict()/skip-guard ────┤
                                             ▼
                         _is_corrupt()  (F3: + structural snapshots validation)
                                             │
                          cache_verify.spot_check_day_against_fresh
                            reads metadata["warmup_days"] (F1 makes it correct)
```

Integration points: no signatures change across the pickling boundary (`_build_chunk` keeps
`(chunk_days, save_from_day, args)`; the warmup count is derived locally). `finalize_engine` is a new
module-level function in `cache_build_core.py` and is picklable-by-reference (consistent with that
module's D1 constraint — pure, no heavy imports at module scope).

---

## 7. ADR-style decisions

### ADR-1 — Fix BOTH builders for F1 and F4, not just the facade
- **Decision**: apply F1 and F4 to `scripts/build_cache_nautilus.py` in addition to
  `nautilus_cache.py`.
- **Rationale**: the CLI is the primary parallel builder; its caches are the ones the verifier
  checks. Reading the code proved both bugs exist there too. The proposal's parity intent demands it.
- **Rejected**: facade-only fix — would leave the more-used path producing corrupt warmup metadata,
  defeating the entire purpose (a corrupt fidelity verifier).

### ADR-2 — `finalize_engine` shared helper over duplicated try/finally
- **Decision**: one `finalize_engine(engine, on_error=...)` in `cache_build_core.py`, called by both
  builders inside try/finally.
- **Rationale**: maximizes the facade/CLI parity that is the reason `cache_build_core` exists; mirrors
  the `replay_one_day` seam; single shutdown discipline.
- **Rejected**: per-builder try/finally — reintroduces the exact drift the module exists to prevent.

### ADR-3 — Record engine.end() failures in the existing `errors` list, flip `is_complete`
- **Decision**: route shutdown failures into `report.errors` / `result.errors` (existing channel);
  ensure `is_complete` is False when `errors` is non-empty.
- **Rationale**: no schema change; shutdown health becomes observable through the same field operators
  already read for partial-build honesty.
- **Rejected**: a new `shutdown_ok` field — unnecessary schema churn; `errors` already exists and is
  consumed.

### ADR-4 — Validate snapshots structure inside `_is_corrupt`, not in `_build_day_cache`/`load`
- **Decision**: extend the single shared `_is_corrupt` readability primitive.
- **Rationale**: one place protects `check_integrity`, the build skip-guard, and `load`/`load_strict`;
  avoids duplicating a try/except across two load methods.
- **Rejected**: wrapping `_build_day_cache` in each load path — duplicated, misses the skip-guard
  caller. Doing BOTH — redundant once `_is_corrupt` is authoritative.

### ADR-5 — Validate ONLY structural well-formedness (arity 3, int ts, dict vals)
- **Decision**: reject exactly what `_build_day_cache` would crash on; leave `meta` and empty lists
  alone.
- **Rationale**: preserves the documented no-hard-reject-on-read contract; no false-reject of valid
  legacy/empty pickles.
- **Rejected**: schema-version or warmup minimums in `_is_corrupt` — that is a HARD reject and is
  Tier-3 (out of scope; would invalidate cache).

### ADR-6 — Tick accounting AFTER success, not decrement-on-failure
- **Decision**: increment `total_ticks` only after `outcome.ok` confirms success.
- **Rationale**: cleaner invariant, no transient over-count to undo; identical in both builders.
- **Rejected**: decrement-on-failure — leaves a window of wrong state and is harder to reason about.

---

## 8. Test plan (new/updated files for sdd-tasks)

Test command:
`C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/`

Proposed new test files (names are guidance for sdd-tasks; reuse the existing FAKE-engine seam from
the `replay_one_day` tests so no real Nautilus engine is required for F2/F4):

- `backend_nautilus/tests/test_cache_warmup_metadata.py` — F1a (per-chunk `warmup_days` value for
  both builders) + F1b (`spot_check_day_against_fresh` bit-equal on a chunk-0 day post-fix).
- `backend_nautilus/tests/test_cache_is_corrupt_snapshots.py` — F3a/F3b/F3c (structural corruption →
  corrupt; `load`/`load_strict` → miss/named-error not crash; legacy/empty pickle → present).
- `backend_nautilus/tests/test_cache_builder_shutdown.py` — F2a/F2b (`finalize_engine` routes
  `engine.end()` failure to the report; `is_complete` flips False) for BOTH builders via FAKE engine.
- `backend_nautilus/tests/test_cache_tick_accounting.py` — F4 (failed day excluded from `total_ticks`)
  for BOTH builders.

Existing suites that MUST stay green (determinism/parity gates): the cache build/parity tests and any
`replay_one_day` / `chunk_with_warmup` tests already under `backend_nautilus/tests/`. No indicator
pipeline value changes, so determinism tests are unaffected by construction.

---

## 9. Risks & mitigations (architectural)

1. **FIDELITY-CRITICAL (F1)**: a wrong warmup window corrupts the only drift detector. Mitigation:
   REPRODUCE-WITH-TEST-FIRST on a chunk-0 day; verify both consumers (done in §2). Metadata-only, no
   `code_hash` bump, existing cache stays valid.
2. **Builder parity (F2)**: shared shutdown must not change cached values. Mitigation: shutdown-only
   seam; happy path byte-identical; gate on parity tests.
3. **Read contract (F3)**: tightening `_is_corrupt` must not reject valid caches. Mitigation: validate
   only what `_build_day_cache` crashes on; explicit no-regression test for legacy/empty pickles.
4. **Reporting-only (F4)**: metric-definition shift only. Mitigation: one regression test per builder.
5. **Scope-correction risk**: fixing the CLI for F1/F4 (not in the proposal's file list for those
   findings) widens the diff. Mitigation: it is still metadata + reporting only, the proposal already
   lists `scripts/build_cache_nautilus.py` as affected (for F2), and the parity intent demands it.
   Flagged here so sdd-tasks plans both builders explicitly.

### Assumptions requiring validation in tasks/apply
- `CacheBuildReport.is_complete` / `BuildChunkResult.is_complete` currently consider `errors`; if not,
  the tiny extension to make them False on non-empty `errors` is part of F2 (verify in apply).
- The FAKE-engine seam used by `replay_one_day` tests is reusable for `finalize_engine` and the F4
  failed-day tests (no real Nautilus engine). Verify when writing tests.
