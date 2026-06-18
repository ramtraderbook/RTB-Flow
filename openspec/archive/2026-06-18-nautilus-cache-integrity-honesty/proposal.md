# Proposal: nautilus-cache-integrity-honesty

## Summary

Five small, low-risk bug fixes that close silent-failure holes in the Nautilus
indicator-cache stack (`cache.py`, `nautilus_cache.py`, `scripts/build_cache_nautilus.py`).
Each finding violates the project's core honesty/fidelity invariant: the cache
tooling currently swallows corruption, drops an integrity guard, or reports false
failure/partial state. This change makes those conditions **visible and loud**,
consistent with the established `CacheBuildReport`/`BuildChunkResult` idiom. No new
features, no behavior change for the healthy path.

## Problem

The Nautilus cache feeds backtest screening. Per CLAUDE.md "Fidelity Backtester ↔
Live (CORE)", if the cache silently serves rotten or collidable data, any "edge"
found in screening is illusory. A second judgment-day panel surfaced — and the
exploration phase confirmed against `master` with file:line evidence — five real
defects where the tooling lies (by omission) about its own state:

- **R1 — corruption swallowed.** `CacheStorage.check_integrity()`
  (cache.py:599-603) wraps `_read_raw`/`_raw_key` in `try: ... except Exception:
  continue`. A corrupt/unreadable `.pkl.gz` is dropped from BOTH the valid and
  stale lists — the operator is never told the cache is rotten. Sole non-test
  caller: `scripts/benchmark_nautilus_cache.py:93`.

- **R2 — integrity guard bypassed.** `NautilusCacheStorage.check_integrity()`
  wrapper (nautilus_cache.py:117-118) calls the inner method WITHOUT
  `current_engine_order_hash`, so the C3 actor-order guard (cache.py:605, only
  fires when the arg is not None) never activates through the wrapper. Confirmed
  ZERO callers today (dead code) — risk-free to fix, but it is public API a future
  caller would reasonably trust.

- **R3 — asymmetric strictness at the skip-guard.** The build skip-guard uses
  `storage.exists(key)` (filename match only, no content read). A corrupt-but-
  present file is accepted as "covered" and the rebuild is silently skipped.
  (Note: `load()`/`check_nautilus_cache_coverage()` already CRASH loudly on a
  corrupt pickle — they have no swallowing except clause — so the silent path is
  specifically the `exists()`-based skip-guard.)

- **R4 — false partial / false non-zero exit.** `scripts/build_cache_nautilus.py::_build_chunk`
  (lines 303-311, 327-335) increments `days_skipped_missing_data` / `days_failed`
  **unconditionally** for every day in the chunk — including injected warmup days
  — without checking `day_str in save_dates`. A missing or failing warmup-day
  parquet inflates the counters → `is_partial=True` → non-zero exit, even when
  every user-requested day cached successfully. The canonical sequential impl in
  `nautilus_cache.py` already gates these by `is_warmup_day`; the parallel CLI
  impl does not.

- **R5 — collidable hash on import failure.** `_engine_order_hash()`
  (cache.py:98-104) catches any exception importing `FULL_ACTOR_ORDER` and falls
  back to `payload = b""`, producing a constant `sha256(b"")[:16]`. If the import
  ever fails, every CacheKey for that run gets the same engine_order_hash and can
  collide with prior failed-import runs' caches — silent cross-run contamination.

## Goals

- Surface corrupt cache files instead of swallowing them (R1, R3).
- Keep the C3 actor-order integrity guard active through every public entry point
  (R2).
- Report build success/partial/exit honestly regardless of warmup-day data gaps
  (R4).
- Fail loud on an environment/install fault rather than emitting a collidable hash
  (R5).
- Follow the existing honesty idiom (explicit counters/lists, named errors) — do
  not invent a new style.

## Non-Goals (explicit out of scope)

- **No security-theater hardening**: pickle/MD5/path-traversal/DoS/"RCE" concerns
  for a local single-operator tool. Filtered as hallucination.
- **snapshot_copy one-level depth** — proven sufficient; untouched.
- **on_bar / exit-ordering / on_trade_tick cache approximation** — known SCREENING
  behavior, documented in ADR-0008; untouched.
- **Unifying the two parallel chunk implementations** — deferred tech debt. R4
  fixes ONLY the specific counter bug, NOT the duplication.
- **No warmup/schema hard-reject.** HARD CONSTRAINT: do not impose minimum-warmup
  or schema-minimum rejection at build/coverage/skip-guard time.
  `test_cache_warmup_visibility.py` documents the deliberate decision to make
  warmup explicit rather than reject — breaking it cascades into ~5 suites
  (several slow: cache_parity, batch_evaluator). R3 adds corrupt-file DETECTION
  only; it must NOT change the `warmup_days=0` path.
- **Legacy `backend/` engine** — off-limits, not touched.

## Approach (per finding)

- **R1**: Add a third `corrupt` classification (return a 3rd list and/or emit an
  ERROR log with path + exception) in place of the bare `continue`. Purely
  additive to the return value. Update the one real caller
  (`benchmark_nautilus_cache.py:93`) and the 4 tests in
  `test_cache_key_integrity.py` that destructure `(valid, stale)`.

- **R2**: Have the wrapper derive `current_engine_order_hash` via
  `resolve_nautilus_cache_context()` / `_engine_order_hash()` and pass it through
  to the inner `check_integrity`. New regression test asserting the wrapper raises
  `CacheIntegrityError` on actor-order mismatch.

- **R3**: Harden the `exists()`/skip-guard to do a lightweight try/except head-read
  (reusing R1's corrupt-detection primitive) → treat a corrupt file as NOT present
  (return False + log) so it gets rebuilt. No schema/warmup minimums; the
  `warmup_days=0` path is unchanged.

- **R4**: Gate both increments with `if day_str in save_dates:` (mirroring the
  already-correct `is_warmup_day` logic in `nautilus_cache.py`); else log a
  separate "warmup day skipped/failed, not counted" message. New test with
  `warmup_days > 0` and a missing warmup-day parquet asserting the counter is NOT
  incremented and exit stays zero.

- **R5**: Replace the `except Exception: payload = b""` fallback with a fail-loud
  raise. This import is a stable in-repo module; failure means a broken install
  that must be visible immediately. Consistent with the project honesty theme.

## Recommended PR chain (auto-chain, stacked-to-main)

A prior multi-PR session hit a stacked-PR cascade incident, and these are five
small low-risk fixes. **Consolidate into 3 PRs** instead of the exploration's 5,
grouping tightly-coupled work and isolating the risky pieces:

- **PR1 — integrity hardening (R1 + R2 + R3).** All three touch
  `check_integrity` / corrupt-detection in `cache.py` + `nautilus_cache.py`, and
  R3 depends on R1's corrupt-detection primitive (so they must ship together to
  avoid a half-built primitive across PR boundaries). R2 is dead-code-safe and
  rides along naturally on the same files. Tests: update R1's 4 existing tests;
  add R2 wrapper regression test; add R3 corrupt-skip test.

- **PR2 — fail-loud hash (R5).** Isolated single-function change in `cache.py`
  (`_engine_order_hash`). No return-shape change, no test breakage on the healthy
  path. New test asserting it raises on simulated import failure.

- **PR3 — CLI counter honesty (R4).** Independent file
  (`scripts/build_cache_nautilus.py`); no overlap with PR1/PR2. New
  `warmup_days > 0` missing-parquet test.

Rationale for 3 over 5: R1/R2/R3 share files and a primitive (splitting them
risks mid-chain inconsistency and rebase churn); R5 and R4 are each isolated to a
single distinct file. Three stacked PRs minimize cascade surface while keeping
each PR independently reviewable and revertible. PRs are mutually independent in
file scope (PR1 = cache.py+nautilus_cache.py integrity paths; PR2 = cache.py hash
fn; PR3 = CLI script) so stacking order is low-risk.

## Test strategy

- **New tests**: R2 wrapper `CacheIntegrityError`-on-mismatch; R3 corrupt-file
  skip → rebuild; R4 `warmup_days > 0` missing-parquet not counted; R5 raise on
  import failure.
- **Updated tests**: R1's 4 `(valid, stale)`-destructuring tests in
  `test_cache_key_integrity.py` to handle the new corrupt classification.
- **Narrow asserts only** — no slow suites inline (cache_parity ~1h,
  batch_evaluator ~45m). Target the specific functions; run fast subsets during
  development.
- **Full determinism suite** (`backend/tests/test_backtest_determinism.py` +
  the relevant `backend_nautilus` determinism/fidelity asserts) runs **only at
  chain close**, per the mandatory determinism gate for cache/replay changes.

## Rollback & risk notes

- **R5 fail-loud could surface a previously-masked import failure.** That is the
  intended outcome, not a regression — the silent fallback was hiding a broken
  install. If it fires in CI/prod, the fix is to repair the install, not revert.
- **R1 return-shape change** is additive (extra list/log); the single real caller
  is updated in the same PR, so no external breakage.
- **R3 is the highest test-interaction risk** — it must be verified against all
  five named `warmup_days=0` fixture suites without running the slow ones. It is
  bundled in PR1 but is the last logical step there; if it destabilizes fixtures,
  PR1 can be reverted as a unit while PR2/PR3 (independent files) stand.
- **R2/R4 are behavior-additive for the healthy path** (R2 is dead code today; R4
  only changes counting for warmup-day gaps), so rollback risk is minimal.
- Each PR is independently revertible: PR1 (integrity), PR2 (hash), PR3 (CLI) do
  not share files.
