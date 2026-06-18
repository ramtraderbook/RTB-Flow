# Tasks: Nautilus Cache Integrity & Honesty

Delivery: `auto-chain` / `stacked-to-main`. 3 independently mergeable PRs, each targets `main` directly, file-disjoint, low stacking risk.

Dependency diagram (PR1 -> PR2 -> PR3, stacked-to-main; each can merge independently once its own tests pass):

```
main
 └─ PR1 (integrity hardening: R1+R2+R3) 📍 first to merge
     └─ PR2 (R5 fail-loud hash)
         └─ PR3 (R4 CLI counter honesty)
```

Note: PR2 and PR3 touch files disjoint from PR1's hot zone (cache.py overlaps only at the `_engine_order_hash` function added in PR1's neighborhood vs PR2's target — see Risk note in PR2). Branches are stacked for review ordering/history cleanliness, not because of a hard code dependency beyond shared file `backend_nautilus/cache.py`.

---

## PR1 — Integrity Hardening (R1 + R2 + R3)

Branch: `fix/nautilus-cache-integrity-corrupt-detection`
Spec refs: `cache-integrity/spec.md` — Requirement 1 (Corrupt Cache File Surfaced), Requirement 2 (Engine-Order Hash Propagated Through Public Wrapper), Requirement 3 (Skip-Guard Detects Corrupt-but-Present Artifacts).

### Implementation

- [x] T1.1 — `backend_nautilus/cache.py`: change `CacheStorage.check_integrity` (around line 572-617) to return `tuple[list[str], list[str], list[str]]` = `(valid, stale, corrupt)`. Wrap the per-file integrity read in `try/except Exception as exc`, recover the date via `path.name.split("__", 1)[0]`, append to `corrupt`, and `_log.error(...)` with path + exception. Keep the existing `CacheIntegrityError` raise path for engine-order-hash mismatch untouched.
- [x] T1.2 — `backend_nautilus/cache.py`: add private helper `CacheStorage._is_corrupt(self, path: Path) -> bool` — attempts `_read_raw` + `_raw_key`, returns `True` on any exception, `False` otherwise. Reuse this helper inside `check_integrity` (T1.1) instead of duplicating the try/except.
- [x] T1.3 — `scripts/benchmark_nautilus_cache.py` line ~93: update caller to unpack 3-tuple: `valid, _stale, _corrupt = storage.check_integrity(ctx.code_hash)`.
- [x] T1.4 — `backend_nautilus/nautilus_cache.py` lines 117-118: `NautilusCacheStorage.check_integrity` now forwards `current_engine_order_hash=_engine_order_hash()` to `self._storage.check_integrity(...)` and returns the 3-tuple. Import `_engine_order_hash` from `cache.py` if not already imported in this module.
- [x] T1.5 — `scripts/build_cache_nautilus.py` skip-guard (~lines 221-235): replace the filename/`exists()`-only check with `path.exists() and not storage._is_corrupt(path)` (or equivalent using the new primitive) before treating a day as "already cached." Do NOT add any warmup/schema completeness check — corrupt-detection only, per HARD CONSTRAINT (no regression on `test_cache_warmup_visibility`).

### Tests

- [x] T1.6 — `tests/test_cache_key_integrity.py`: update the 4 existing tests (~lines 105, 132 and surrounding) to unpack `valid, stale, corrupt = check_integrity(...)`. The 2 `pytest.raises(CacheIntegrityError)` tests are unaffected by arity — confirm they still pass unchanged.
- [x] T1.7 — Create `tests/test_cache_corrupt_detection.py`:
  - Scenario: write a valid `.pkl.gz`, a stale one, and a corrupted one (truncated/garbage bytes) into a temp cache dir → `check_integrity` returns them correctly partitioned into `(valid, stale, corrupt)`, and an ERROR log line is emitted for the corrupt entry.
  - Scenario: healthy-only directory → `corrupt == []`, behavior identical to pre-change (regression guard).
- [x] T1.8 — Create `tests/test_cache_engine_order_wrapper.py`:
  - Scenario: `NautilusCacheStorage.check_integrity()` called with a deliberately mismatched stored `engine_order_hash` → raises `CacheIntegrityError` (proves R2 propagation actually reaches the C3 guard).
  - Scenario: matching hash (builder/evaluator both derive from `FULL_ACTOR_ORDER`) → no raise, returns 3-tuple normally.
- [x] T1.9 — Extend or create a focused test for the skip-guard in `build_cache_nautilus.py`: a corrupt-but-present cache file for a requested day is NOT treated as "already cached" — the day is rebuilt. Verify `test_cache_warmup_visibility` (existing suite) still passes untouched — confirms no warmup/schema hard-reject was introduced.

### Verification (PR1, narrow/fast — Nautilus venv)

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
  tests/test_cache_key_integrity.py \
  tests/test_cache_corrupt_detection.py \
  tests/test_cache_engine_order_wrapper.py \
  tests/test_cache_warmup_visibility.py \
  -v
```

Do NOT run `test_cache_parity.py`, `test_batch_evaluator.py`, or any full-replay determinism suite in this PR's gate — those are reserved for the chain-close gate (see below).

---

## PR2 — Fail-Loud Engine-Order Hash Derivation (R5)

Branch: `fix/nautilus-cache-engine-order-fail-loud` (note: tasks.md originally specified `fix/nautilus-cache-actor-order-failloud`; the apply prompt explicitly directed this branch name, followed as authoritative — consistent with PR1's same deviation pattern)
Spec ref: `cache-integrity/spec.md` — Requirement 4 (Fail-Loud Engine-Order Hash Derivation).
Depends on: PR1 merged (stacked branch base), but the code change itself does not require PR1's diff — independently revertible.

### Implementation

- [x] T2.1 — `backend_nautilus/backtest/cache.py`: added `class CacheActorOrderError(CacheContractError)` near the existing `CacheContractError`/`CacheIntegrityError` definitions.
- [x] T2.2 — `backend_nautilus/backtest/cache.py` `_engine_order_hash()`: replaced `except Exception: payload = b""` with re-raise as `CacheActorOrderError(...) from exc`.

### Tests

- [x] T2.3 — Created `backend_nautilus/tests/test_engine_order_hash_fail_loud.py` (filename differs from tasks.md's `test_cache_actor_order_failloud.py`; functionally equivalent):
  - Scenario: monkeypatch `builtins.__import__` to raise on `actor_planner` import → `_engine_order_hash()` raises `CacheActorOrderError`.
  - Scenario: failure path must NOT silently return the old constant `sha256(b"")` fallback hash.
  - Scenario: healthy import path → returns a deterministic 16-char hash string, stable across calls (regression guard — confirms no behavior change for the non-failure path).

### Verification (PR2, narrow/fast — Nautilus venv)

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_engine_order_hash_fail_loud.py \
  backend_nautilus/tests/test_cache_key_integrity.py \
  backend_nautilus/tests/test_cache_contract.py \
  -q
```

Result: 27 passed. Also re-ran `test_cache_engine_order_wrapper.py`, `test_cache_corrupt_detection.py`, `test_cache_corrupt_skip_guard.py`, `test_cache_warmup_visibility.py` (PR1 tests) — 12 passed, no regression from the PR2 change.

---

## PR3 — Build Exit-Code Honesty for Warmup Days (R4)

Branch: `fix/nautilus-cache-cli-counter-honesty` (note: tasks.md originally specified `fix/nautilus-build-chunk-warmup-counters`; the apply prompt explicitly directed this branch name, followed as authoritative — consistent with PR1/PR2's same deviation pattern)
Spec ref: `cache-resilience/spec.md` — "Build Exit-Code Honesty" (MODIFIED requirement, new scenario "Missing parquet for an injected warmup day — not counted, exit 0").
Depends on: PR2 merged (stacked branch base), file-independent from PR1/PR2 changes (`scripts/build_cache_nautilus.py` only).

### Implementation

- [x] T3.1 — `scripts/build_cache_nautilus.py` `_build_chunk` (~lines 313-335): gated the missing-parquet counter — `is_warmup_day = day_str not in save_dates`; `if is_warmup_day: log only, continue` else `result.days_skipped_missing_data += 1`. Mirrors the existing `is_warmup_day` pattern from `backend_nautilus/backtest/nautilus_cache.py:403,412-419`.
- [x] T3.2 — `scripts/build_cache_nautilus.py` `_build_chunk` (~lines 345-362): applied the same gate to the replay-failure counter — warmup day logs the error but does not increment `days_failed` or append to `errors`; requested day behaves as before.
- [x] T3.3 — Confirmed `main()` aggregation and exit-code logic require NO changes — honest per-chunk counters now propagate correctly with no edits needed there.

### Tests

- [x] T3.4 — Added `test_build_chunk_excludes_warmup_day_from_missing_data_counter` and `test_build_chunk_excludes_warmup_day_from_failed_counter` to `backend_nautilus/tests/test_build_cache_nautilus_cli_honesty.py` (co-located with the existing CLI honesty suite for this file, not a separate new file as originally planned):
  - Scenario: missing parquet for an injected warmup day only (not in `save_dates`), requested day succeeds → `days_skipped_missing_data == 0`, `is_complete == True`.
  - Scenario: replay exception for a warmup day only (via patched `trade_ticks_from_df`), requested day succeeds → `days_failed == 0`, `is_complete == True`.
  - Existing T1/T4 tests (`test_build_chunk_counts_missing_parquet_days`, `test_main_exits_nonzero_when_days_skipped_missing_parquet`) already cover the requested-day-still-counted regression guard since they use `warmup_days=0` (chunk == save_dates).

### Verification (PR3, narrow/fast — Nautilus venv)

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_build_cache_nautilus_cli_honesty.py \
  backend_nautilus/tests/test_cache_range_driver.py \
  -q
```

Result: 12 passed. Also re-ran `test_cache_chunk_skip.py` + `test_cache_warmup_visibility.py` (PR1 regression check, same file area) — 8 passed, no regression.

---

## Chain-Close Gate (run once, before/at the last PR's merge)

Mandatory full determinism + fidelity suite — run once after PR3 is ready to merge (not per-PR, to avoid 3x redundant slow runs):

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
  backend/tests/test_backtest_determinism.py \
  backend_nautilus/tests/test_determinism_nautilus_fill.py \
  -v
```

Notes:
- `test_api_backtest*` (if touched by any future related work) needs the BACKEND venv (`python -m pytest backend/tests/test_api_backtest*.py`, plain `.venv`, FastAPI installed) — NOT the Nautilus venv. Not required for this change's scope, called out here only to avoid confusion since both venvs exist in this repo.
- Do NOT run `test_cache_parity.py` / `test_batch_evaluator.py` as part of any of the 3 PR gates above — those are slow full-replay suites, reserved only if the chain-close gate surfaces a regression that needs deeper triage.
- If the chain-close gate fails, do not merge PR3 (or any unmerged PR in the chain) until root-caused — likely culprit would be R3's skip-guard interacting with one of the 5 `warmup_days=0` fixtures (highest-risk item per design.md).

---

## Review Workload Forecast

| PR | Files touched | Est. changed lines (add+del) | 400-line budget risk | Independently reviewable/revertible? |
|----|---------------|-------------------------------|-----------------------|----------------------------------------|
| PR1 | `cache.py`, `nautilus_cache.py`, `scripts/benchmark_nautilus_cache.py`, `tests/test_cache_key_integrity.py` (modify) + `tests/test_cache_corrupt_detection.py`, `tests/test_cache_engine_order_wrapper.py` (new) | ~260-320 | Medium — largest PR in the chain (3 findings: R1+R2+R3) but stays under budget. `_is_corrupt` helper is shared/reused (not duplicated) between R1 and R3, which keeps the diff tight. New test files are the bulk of the line count (~150-180 of the total), source changes are small (~80-100 lines across 3 files). | Yes — single cohesive theme (corrupt-detection plumbing), reverts cleanly as one unit, no dependency on PR2/PR3 code. |
| PR2 | `cache.py` (new exception class + 1 function body), `tests/test_cache_actor_order_failloud.py` (new) | ~60-90 | Low | Yes — isolated function, single new exception class, trivially revertible without affecting R1/R3 changes. |
| PR3 | `scripts/build_cache_nautilus.py` (2 counter gates + possible exit-logic tweak), `tests/test_build_chunk_warmup_counters.py` (new) | ~90-130 | Low | Yes — single file outside `cache.py`/`nautilus_cache.py` entirely, fully independent of PR1/PR2. |

**Decision needed before apply: No.** All 3 PRs are comfortably under the 400-line budget. PR1 is the largest by finding-count (R1+R2+R3 bundled per the proposal's consolidation rationale — avoiding a prior stacked-PR cascade incident from over-splitting into 5 PRs) but the actual diff size stays well within budget because:
- `_is_corrupt` is one shared primitive, not duplicated logic.
- R2's wrapper change is a 2-line forward (zero callers today, risk-free).
- Most of PR1's line count is test code, which reviewers typically scan faster than source logic.

No sub-split is required. If PR1 review in practice exceeds ~60 minutes, the natural sub-split point (not pre-planned, only as a fallback) would be: PR1a = R1 (corrupt-list + tests) ; PR1b = R2+R3 (wrapper propagation + skip-guard reuse, both depend on R1's `_is_corrupt`/3-tuple shape).
