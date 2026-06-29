# Proposal: nautilus-cache-replay-fidelity-fixes

> **Engine affected:** CANÓNICO (`backend_nautilus/`). LEGACY (`backend/`) is NOT touched.
> **Fidelity impact:** Finding 1 is fidelity-critical (it corrupts the ONE drift detector). The fix changes
> only metadata written into NEW cache files and does NOT bump `code_hash`, so existing on-disk cache stays valid.

## Intent

### The problem (WHY now)

The Nautilus indicator cache is the backbone of edge-hunting at scale: without it, 1000 strategies × 6
months ≈ 21 days of wall time; with it, ≈ 2 hours. Every strategy promoted toward paper/real is validated
on data the cache replays per 5m bar close. CLAUDE.md states the inviolable rule of this project: *FIDELITY
backtest ↔ live is INVIOLABLE; the backtester must be DETERMINISTIC (same code + data + config → bit-exact
metrics). If the backtester lies, everything else is smoke.*

The cache has exactly ONE mechanism that catches drift: the fidelity verifier
`cache_verify.py::spot_check_day_against_fresh`. It re-replays each cached day against a fresh Nautilus run
and asserts bit-equality. A dual-judge "Judgment Day" adversarial review of `backend_nautilus/backtest/`
surfaced four defects that were each independently VERIFIED against the consuming code. The most severe one
feeds the fidelity verifier WRONG warmup metadata — which means the verifier can either raise spurious
errors on clean days or, far worse, MASK a genuine fidelity bug. A corrupt fidelity verifier silently
invalidates every strategy ever validated on cached data. That is precisely the failure mode the fidelity
rule exists to prevent.

This is Change #1 of 2 (Tier 1 + Tier 2). A later change handles Tier 3 (`code_hash` coverage expansion,
`snapshot_copy` nested-mutation hardening) because that one invalidates the on-disk cache and forces a ~3h
rebuild. This change is deliberately scoped to fixes that do NOT invalidate the cache.

### What success looks like

- The fidelity verifier always receives the EXACT warmup window each cached day was built with — `0` for
  every chunk-0 (cold-start) day, the real injected count otherwise. No spurious spot-check failures, no
  masked drift.
- Both cache builders (in-process facade and CLI) follow identical engine-shutdown discipline; shutdown
  failures are reported in `report.errors` so `is_complete` reflects shutdown health.
- A structurally corrupt but gzip-readable cache pickle is treated as a cache MISS (rebuild), never crashing
  `load()`/`load_strict()`.
- Per-build tick accounting reflects only days that successfully cached.
- Determinism and backtest↔live fidelity remain bit-exact; no indicator pipeline values change; existing
  cache files remain valid (no `code_hash` bump).

This is a **fidelity-verifier correctness + builder-robustness** change, not a feature.

## Scope

The four VERIFIED findings below, all in `backend_nautilus/` and `scripts/`.

### Finding 1 — CRITICAL — warmup_days metadata inversion (fidelity verifier corruption)

- **File:** `backend_nautilus/backtest/nautilus_cache.py` (`build_nautilus_cache`, line ~449).
- **Bug (verified):** the `DayCache.metadata` write stamps `"warmup_days": warmup_days` — the RAW configured
  parameter (e.g. 14) — for EVERY cached day, including chunk-0 days. By design (`chunk_with_warmup`: "chunk 0
  siempre arranca frío") chunk-0 days receive ZERO injected warmup. The correct per-chunk value is already
  computed at line ~333 as `save_start = chunk_warmup_counts[chunk_idx]`.
- **Consumers verified to read this field:**
  - `cache_verify.py` line ~195 (`warmup_days = int(day_cache.metadata.get("warmup_days", 0))`); line ~280
    prepends a `[day - warmup_days, day]` replay before comparing. Its docstring (lines ~149-153) documents
    the exact contract being VIOLATED: *"Cold chunk-0 exemption: when warmup_days == 0 (the first day of every
    range, built without any warmup prefix)."*
  - `nautilus_cache_evaluator.py` line ~134 (`raw = day.metadata.get("warmup_days")`) — second consumer, broader blast radius.
- **Impact:** for chunk-0 days the verifier prepends warmup the cache never had → spurious `SpotCheckError`
  OR masked genuine drift. Direct violation of the fidelity invariant.
- **Fix intent:** write `"warmup_days": chunk_warmup_counts[chunk_idx]` (the per-chunk count) instead of the raw parameter.

### Finding 2 — WARNING — facade vs CLI builder shutdown/cleanup parity

- **Files:** `backend_nautilus/backtest/nautilus_cache.py` (facade `build_nautilus_cache`, line ~461-464
  wraps `engine.end()` in a try/except that SWALLOWS the failure) and `scripts/build_cache_nautilus.py`
  (CLI builder — VERIFIED: it never calls `engine.end()` at all).
- **Bug:** the two builders are meant to be identical via the shared `cache_build_core.replay_one_day()`
  seam, but diverge on engine shutdown. The facade swallows `engine.end()` failures (so `report.is_complete`
  stays True even when shutdown failed); the CLI skips shutdown entirely. Neither wraps the engine
  creation + chunk loop in try/finally, so `engine.end()` can be skipped on an early error.
- **Fix intent:** make both builders share the SAME shutdown discipline; record `engine.end()` failures in
  `report.errors` so `is_complete` reflects shutdown health; wrap the engine lifecycle in try/finally.

### Finding 3 — WARNING — `_is_corrupt` does not validate the snapshots payload

- **File:** `backend_nautilus/backtest/cache.py` (`_is_corrupt`, lines ~440-457).
- **Bug (verified):** `_is_corrupt` only calls `_raw_key(...)` to provoke an exception; it never validates
  that `data["snapshots"]` is a well-formed list of 3-tuples. A pickle that is gzip-readable but structurally
  corrupt (wrong tuple arity, non-dict values) passes `_is_corrupt() == False`, so `dates_missing_in_cache()`
  treats it as present. `_build_day_cache()` (used by `load()`/`load_strict()`) then raises an unhandled
  exception when unpacking `for ts, vals, meta in data.get("snapshots", [])`.
- **Fix intent:** have `_is_corrupt` validate the snapshots structure (or wrap `_build_day_cache` inside
  `load()`'s existing try/except) so a structurally-corrupt-but-readable pickle is treated as a cache MISS,
  not a crash. Must preserve the existing no-hard-reject-on-read contract documented in the `_is_corrupt` docstring.

### Finding 4 — WARNING (low severity, reporting only) — tick accounting inflates failed days

- **File:** `backend_nautilus/backtest/nautilus_cache.py` lines ~403-404
  (`total_ticks += len(df); report.total_ticks += len(df)`), which run BEFORE the `if not outcome.ok:` check
  at line ~416, so days whose replay FAILED still count their ticks.
- **Impact:** reporting only — does NOT affect cached values or fidelity. Cosmetic but real.
- **Fix intent:** count ticks only for days that successfully cached (move the accounting after the success
  check, or subtract on failure).

## Non-Goals (explicit)

- **Tier 3 is OUT of scope** (deferred to a separate later change because it INVALIDATES the on-disk cache
  and forces a ~3h rebuild):
  - `code_hash` coverage expansion to include replay-core files (e.g. `actor_planner.py` and other
    `backend_nautilus/backtest/` replay sources).
  - `snapshot_copy` nested-mutation hardening (deep-copy / immutability of nested snapshot values).
- Do NOT change any indicator pipeline values. Indicator math is entirely out of scope.
- Do NOT bump `code_hash`. Existing cache files MUST stay valid after this change.
- Do NOT break determinism or backtest↔live fidelity. Every touched path remains bit-exact.
- Do NOT touch the LEGACY `backend/` engine.

## Approach (high level)

1. **Finding 1** — replace the single metadata literal in `build_nautilus_cache` so each day stores its true
   per-chunk warmup count (`chunk_warmup_counts[chunk_idx]`, already available as `save_start`). This is a
   one-value change to metadata written into NEW files only; it does NOT alter snapshot values nor the
   `code_hash`, so existing cache remains valid.
2. **Finding 2** — extract/share a shutdown helper and wrap the engine lifecycle (creation → chunk loop →
   shutdown) in try/finally across BOTH builders; surface `engine.end()` failures via `report.errors`.
3. **Finding 3** — strengthen `_is_corrupt` to structurally validate `snapshots` (list of 3-tuples with
   dict values), keeping the no-hard-reject read contract; a corrupt-readable pickle becomes a miss.
4. **Finding 4** — move tick accounting after the success check so only cached days contribute to `total_ticks`.

Each behavioral fix is gated by a REPRODUCE-WITH-TEST-FIRST step: write the failing test that proves the bug
is live before touching code. Strict TDD is active for all `backend_nautilus/` work.

## Affected files

- `backend_nautilus/backtest/nautilus_cache.py` (Findings 1, 2, 4)
- `backend_nautilus/backtest/cache.py` (Finding 3)
- `scripts/build_cache_nautilus.py` (Finding 2 — CLI builder shutdown parity)
- New/updated tests under `backend_nautilus/tests/`

## Risks / impact

1. **FIDELITY-CRITICAL (Finding 1).** This is the whole reason the change exists: a wrong warmup window
   silently corrupts the only drift detector. Mitigation: reproduce-with-test-first (assert a chunk-0 day
   stores `warmup_days == 0`), then assert `spot_check_day_against_fresh` passes on a chunk-0 day after the
   fix. The fix touches ONLY metadata written into new files; it does NOT change snapshot values and does NOT
   bump `code_hash`, so existing on-disk cache stays valid (no ~3h rebuild). The second consumer
   (`nautilus_cache_evaluator.py`) must be re-checked to confirm the corrected value does not break its logic.
2. **BUILDER-PARITY (Finding 2).** Sharing shutdown discipline must not change cached values. Mitigation:
   the shared seam is shutdown/cleanup only; replay output stays identical; gate on existing cache build/parity tests.
3. **READ-CONTRACT (Finding 3).** Tightening `_is_corrupt` must not start rejecting currently-valid caches.
   Mitigation: validate ONLY structural well-formedness (arity + value types), preserve the documented
   no-hard-reject-on-read contract, and test that a well-formed legacy pickle is still treated as present.
4. **REPORTING-ONLY (Finding 4).** No fidelity or cached-value impact; the only risk is a metric definition
   shift. Mitigation: a single regression test asserting failed days do not contribute ticks.

## Testing

- **Strict TDD is ENABLED for `backend_nautilus/`.**
- **Test command:** `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/`
- New tests MUST cover:
  - **Finding 1a:** a chunk-0 day stores `metadata["warmup_days"] == 0`; a non-chunk-0 day stores its real injected count.
  - **Finding 1b:** `spot_check_day_against_fresh` passes (bit-equal) on a chunk-0 day AFTER the fix
    (reproduces the spurious-failure / masked-drift bug pre-fix).
  - **Finding 3:** a structurally-corrupt-but-gzip-readable pickle is treated as a cache miss (rebuild), and
    `load()`/`load_strict()` do not raise on it.
  - **Finding 4:** a build where one day's replay fails does NOT count that day's ticks in `report.total_ticks`.
  - **Finding 2:** both builders apply `engine.end()` and a shutdown failure is reflected in `report.errors`
    / `is_complete` (where reproducible without a real engine, via a stubbed/failing `engine.end()`).

## Open questions for sdd-spec / sdd-design

- Finding 2: factor the shutdown discipline into a shared helper in `cache_build_core` (recommended, mirrors
  the existing `replay_one_day` seam) vs. duplicating the try/finally in both builders.
- Finding 3: validate inside `_is_corrupt` (preferred — single readability primitive shared by
  `check_integrity` and the build skip-guard) vs. wrapping `_build_day_cache` in `load()`. Confirm the exact
  structural contract (3-tuple `(ts, vals, meta)` with `vals`/`meta` dicts).
- Finding 1: confirm `nautilus_cache_evaluator.py` (line ~134) interprets the corrected per-chunk value
  correctly and needs no companion change.
