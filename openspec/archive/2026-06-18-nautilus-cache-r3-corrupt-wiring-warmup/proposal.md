# Proposal: nautilus-cache-r3-corrupt-wiring-warmup

**Change:** `nautilus-cache-r3-corrupt-wiring-warmup`
**Project:** rtb-flow-v1.0
**Type:** bug-fix bundle (fidelity + integrity/honesty + debuggability) + one dead-code removal
**Delivery:** auto-chain, stacked-to-main (3 PRs)
**Origin:** Judgment Day round-3 adversarial review of the Nautilus cache subsystem.

---

## Intent

### Problem

The Nautilus indicator-stream cache is the backbone of edge-hunting at scale (1000 strategies × 6 months goes from ~21 days wall to ~2 hours). Its trustworthiness is therefore load-bearing: a cached value that diverges from a fresh replay is a silent fidelity violation, and an unreadable cache file that crashes or is silently accepted is an integrity violation. The round-3 review confirmed six defects across three trust dimensions:

- **Fidelity** — the CLI cache builder bakes extra history into chunk-0 days that a fresh `[date_from, date_to]` replay would NOT have, producing cached values that silently diverge from live/fresh for the project's most common build case (sub-range build with pre-existing parquet history).
- **Integrity / honesty** — corrupt cache files are detected in some call sites but not others: `load()` crashes instead of returning `None`, and `dates_missing_in_cache()` accepts a corrupt-but-present file as "cached", so incremental builds skip rebuilding it forever.
- **Debuggability / trust** — the integrity scanner raises on the first mismatch and discards everything else; the spot-check replays cold (no warmup) and produces false mismatches plus leaks engine resources; the cache evaluator silently drops indicator values and logs evaluation failures at DEBUG; and a dead `CacheReader` path carries a latent unit bug while its stub test gives false parity confidence.

### Why now

The cache is already in routine use for screening. Each of these defects erodes a different leg of the "the backtester must not lie" invariant (CLAUDE.md "Fidelity Backtester ↔ Live/Paper/Real (CORE)"). F1 in particular is an active, confirmed fidelity gap for any CLI sub-range build with prior history — the routine case given 69 days of downloaded data. Fixing them together now, while the round-3 findings have exact `file:line` locations and confirmed call-site maps, is cheaper than rediscovering them later from divergent screening results.

### Success looks like

- A CLI cache build of a sub-range with prior parquet history produces, for chunk-0 days, the SAME indicator values as a fresh `[date_from, date_to]` replay and as the `nautilus_cache.py` facade — no baked-in warmup divergence.
- A corrupt cache file is NEVER silently treated as "cached"/"valid" and NEVER crashes a caller (API status route, Generator preflight, range driver, incremental build) — it is surfaced consistently as "uncovered"/"missing" via the same `None` contract used for missing/stale.
- The integrity scanner reports the COMPLETE picture (all mismatches + any corrupt files) before failing loud, instead of stopping at the first mismatch.
- The spot-check compares apples to apples (warmup-prefixed replay matching the build) and cleans up its engine; the evaluator counts/logs dropped values and surfaces eval failures; the dead `CacheReader` and its false-confidence stub test are gone.
- Every existing suite still passes (notably `test_cache_warmup_visibility.py`'s no-hard-reject contract and all `warmup_days=0` fixtures); new targeted tests cover each fix; the full determinism gate passes at chain close.

---

## Scope

### In scope — the six confirmed findings (F1–F6)

**F1 — CLI chunk-0 warmup injection (fidelity-critical).**
`scripts/build_cache_nautilus.py::_chunk_days` (line ~110) uses `if warmup > 0:` with NO `i > 0` guard, so chunk 0 gets `warmup` leading days prepended from BEFORE `date_from`. The facade `backend_nautilus/backtest/nautilus_cache.py::build_nautilus_cache` (line ~310) already has the correct `if warmup_days > 0 and i > 0:` guard with an explicit comment. Fix: add the `and i > 0` guard; fix `--dry-run` slicing (lines ~486–489) and `save_from` dispatch (line ~501), both of which assume warmup is ALWAYS prepended — replace the `len(chunk) > warmup_days` inference with explicit per-chunk warmup-count tracking (mirror `nautilus_cache.py`'s `chunk_warmup_counts` pattern) so chunk 0's zero-warmup case is classified correctly.

**F2 — corrupt-detection wiring incomplete (integrity/honesty).**
Root fix: make `CacheStorage.load()` (cache.py line ~500) corrupt-safe — wrap `_read_raw`/`_raw_key` in try/except using the existing `_is_corrupt` contract; on corrupt, log ERROR and return `None` (same contract as missing/stale, which callers already handle). This single change auto-heals `check_nautilus_cache_coverage()` (it already calls `load()` and checks for `None`, so it will start correctly reporting corrupt dates as "uncovered" instead of crashing the `/api/cache/nautilus-status` route, the Generator preflight, and the range driver). Also extend `dates_missing_in_cache()` (line ~731) from `if not storage.exists(key):` to also treat `_is_corrupt(...)` as missing, reusing the exact pattern already proven in the build skip-guard, so incremental builds rebuild corrupt days. **HARD CONSTRAINT:** corrupt = unreadable/unpicklable payload ONLY; do NOT add a warmup/schema hard-reject — preserve `_is_corrupt`'s existing docstring contract and `test_cache_warmup_visibility.py`.

**F3 — `check_integrity` raises on first mismatch (debuggability).**
`check_integrity()` (cache.py line ~652) raises `CacheIntegrityError` immediately on the first `engine_order_hash` mismatch, discarding the `valid`/`stale`/`corrupt` state already accumulated and never scanning the rest. Fix: collect ALL mismatches (and any corrupt files found in the same pass) during the full scan, then raise ONCE at the end with the complete list. Keep fail-loud — it still raises, just with a complete report.

**F4 — `spot_check_day_against_fresh` false mismatch + engine leak (debuggability).**
`backend_nautilus/backtest/cache_verify.py::spot_check_day_against_fresh()` builds a fresh single-day engine with NO warmup prefix, so history-dependent indicators (VWAP weekly, percentile windows) diverge from the warmup-fed cached values and raise FALSE mismatches; the engine is never closed in a `finally`, leaking native/Rust resources on any `SpotCheckError`. Fix: thread the configured `warmup_days` through (and the call site in `scripts/build_cache_range_driver.py`), replay `[day - warmup_days, day]` while comparing snapshots for `day` only, and wrap the engine lifecycle in try/finally with the verified Nautilus dispose/reset call.

**F5 — silent registry drop + DEBUG-level eval failures (debuggability).**
`backend_nautilus/backtest/nautilus_cache_evaluator.py::_feed_snapshot` (line ~264) wraps `registry.set(...)` in `except Exception: pass` (silent indicator drop) and logs `_evaluate(...)` failures at DEBUG (line ~305–306), invisible without `--verbose`. Fix: count dropped values and surface the count in the function's return/metrics, raise the swallowed-exception log to at least WARNING (gated to avoid per-snapshot spam), and raise the `_evaluate` failure log level so eval errors are visible in normal runs. Pure observability — no change to indicator values or signals.

**F6 — remove dead `CacheReader` / `feed_to_registry` (trust).**
`backend_nautilus/backtest/cache.py::CacheReader` (line ~667) and `feed_to_registry()` (line ~684) have ZERO production callers — production cache replay goes through `nautilus_cache_evaluator.py`. The dead path carries a latent unit bug (`feed_to_registry` passes `ts_s` seconds to `_evaluate`, which expects milliseconds per `yaml_signal_strategy.py:447` and the production path), and its only consumer is a stub test (`test_cache_parity.py::test_cache_reader_matches_fresh_snapshot_replay_at_1e10`) that gives FALSE parity confidence (it only validates stub internal consistency, not the real path). Fix: remove the class + `feed_to_registry` + that stub test. The sibling `test_cache_vs_fresh_replay_end_to_end_3days_at_1e10` already validates real parity via the production path and stays.

### Out of scope (non-goals)

- **Unifying the two parallel chunk/actor implementations** (`scripts/build_cache_nautilus.py` vs `backend_nautilus/backtest/nautilus_cache.py`) — this is the ROOT CAUSE of the recurring "one side fixed, the other drifts" class of bug (F1 is exactly an instance: the facade had the guard, the CLI did not). This change only PATCHES the specific confirmed divergences (F1) and completes the corrupt wiring (F2). **Recommended follow-up:** a separate, dedicated effort to unify the two implementations behind one chunk/warmup planner so this class of divergence cannot recur. Explicitly deferred here to keep this change a tight, reviewable bug-fix bundle.
- `snapshot_copy` one-level depth (proven sufficient in prior rounds).
- "SCREENING is metadata, consumers gate" — unchanged; consumers already enforce.
- pickle / MD5 / security hardening — out of scope for a local-only tool.
- ADR-0008 and any documentation-only ADR work.
- Legacy `backend/` engine — untouched; all changes are in `backend_nautilus/` and `scripts/`.

---

## Approach & rationale

### Guiding principle

Each fix restores ONE leg of the trust contract without changing indicator semantics:
- F1 restores **fidelity** (cached == fresh == facade for chunk 0).
- F2 restores **honesty** (corrupt never silently "valid", never crashes) using the single existing `_is_corrupt` primitive — extend, don't reinvent.
- F3/F4/F5 restore **debuggability** (complete reports, apples-to-apples spot-checks, visible drops/failures).
- F6 restores **trust** by deleting a dead path whose stub test lies about parity.

The `nautilus_cache.py` facade's already-correct chunk-0 behavior is the ground truth for F1; the proven build skip-guard pattern is the ground truth for F2. We reuse both rather than invent new contracts.

### PR plan (3 PRs, auto-chain, stacked-to-main)

Kept low (prior session had stacked-PR pain). All three target master directly with independent file sets — no inter-PR chaining required.

**PR1 — F1 (fidelity).**
Files: `scripts/build_cache_nautilus.py` (`_chunk_days` guard, `--dry-run` slicing, `save_from` dispatch) + new warmup-boundary test.
Rationale: highest severity (fidelity-breaking), most surgical (one guard + two downstream slicing fixups sharing the same root cause). Isolated so the diff is small and verifiable against the facade. Est. ~30–50 lines.

**PR2 — F2 + F3 (integrity + integrity-report completeness).**
Files: `backend_nautilus/backtest/cache.py` (`load()` corrupt-safe, `dates_missing_in_cache()` corrupt-aware, `check_integrity()` collect-then-raise) + test extensions.
Rationale: both touch `cache.py` exclusively and both concern the SAME conceptual contract (how corrupt/mismatched files are detected and reported). Splitting would mean two PRs over overlapping code/tests for marginal benefit. Est. ~60–90 lines.

**PR3 — F4 + F5 + F6 (debuggability + dead-code removal).**
Files: `cache_verify.py` (F4) + `scripts/build_cache_range_driver.py` call site, `nautilus_cache_evaluator.py` (F5), `cache.py` + `test_cache_parity.py` (F6 net-deletion).
Rationale: different files, no shared blast radius with PR1/PR2; F6 is a net deletion. Grouped because all three are quality/debuggability (no fidelity impact) and `--spot-check` is opt-in/off-by-default. Est. ~80–120 lines (F4 warmup-threading is the largest; F5 ~10 lines; F6 deletion).

### Test strategy

New, TARGETED tests per finding (NO slow suites run inline):

- **F1:** new test (e.g. `test_chunk_warmup_boundary.py` or extend `test_build_cache_nautilus_cli_honesty.py`) asserting `warmup > 0, i == 0` → NO prefix on chunk 0, prefix present from chunk 1 onward, mirroring `nautilus_cache.py`. Also assert `--dry-run` slicing and `save_from` classify chunk 0's zero-warmup case correctly.
- **F2:** corrupt-file cases — `load()` returns `None` (not crash); `dates_missing_in_cache()` returns a corrupt-but-present date as missing; `check_nautilus_cache_coverage()` reports it as uncovered (not crash). Assert `warmup_days=0` fixtures and `test_cache_warmup_visibility.py` remain green (no hard-reject).
- **F3:** new test — multiple mismatching files (+ a corrupt one in the same dir) → raises ONCE with the complete mismatch list. Existing single-file raise test stays compatible.
- **F4:** test that a warmup-dependent indicator no longer false-mismatches when the spot-check is given the build's warmup; assert engine cleanup runs on the error path.
- **F5:** test that a forced `registry.set` failure increments the drop counter and emits a WARNING-level log; eval-failure log level raised.
- **F6:** remove the stub parity test; confirm the real-path parity test (`..._end_to_end_3days...`) remains the authority.

**Slow suites are EXCLUDED inline** (`test_cache_parity.py` ~1h, `test_batch_evaluator.py` ~45m, full-replay determinism ~22m). The **full determinism gate** (`backend/tests/test_backtest_determinism.py` plus the Nautilus determinism suite) runs ONCE at chain close, since F1 touches cache build fidelity.

### Rollback & risk

- **Per-PR rollback:** each PR is an independent revert (stacked-to-main, no chaining). Reverting PR1 restores the prior (buggy) chunk-0 behavior; PR2 restores the prior corrupt-crash behavior; PR3 restores the dead code — all clean reverts.
- **F1 risk:** if NOT fixed, any CLI sub-range build with prior parquet history silently bakes warmup into chunk-0 days — the project's common case — violating the fidelity invariant. HIGH priority, LOW regression risk (no existing test covers `warmup>0, i==0`, so nothing currently passing can break).
- **F2 risk:** until fixed, a corrupt file crashes the status route / Generator preflight / range driver and makes incremental builds skip a corrupt day forever. Operational, not silent-fidelity. LOW regression risk — `_is_corrupt` is proven; corrupt is a NEW third case, not a reclassification.
- **F3/F4/F5 risk:** observability/report improvements only. F4 changes `spot_check_day_against_fresh`'s signature (threads through `build_cache_range_driver.py`); contained because `--spot-check` is off by default.
- **F6 risk:** removal would break an external caller IF one existed — none found in repo. Acceptable.
- **Cross-cutting:** verify the exact Nautilus engine dispose/reset API (F4) against the installed `nautilus_trader` before finalizing.

---

## Open questions / risks for downstream phases

1. **F4 Nautilus cleanup API** — confirm whether `engine.dispose()`, `engine.reset()`, or both is the correct teardown for a `BacktestEngine` in the installed version; spec/design should pin this.
2. **F5 drop-counter surface** — decide where the dropped-values/eval-error counts are exposed (function return, metrics dict, or summary log) so they are countable, not just logged.
3. **F1 test fixture** — confirm whether a warmup-boundary test can run fast with a tiny synthetic date set, or whether it needs real parquet (prefer synthetic to keep it out of the slow tier).

These do not block proposal acceptance; they are inputs for `sdd-spec` and `sdd-design`.
