# Design: Nautilus Cache Integrity & Honesty

## Technical Approach

Five surgical fixes closing silent-failure holes in the Nautilus indicator-cache stack, delivered as a 3-PR chain (auto-chain, stacked-to-main). Per CLAUDE.md fidelity CORE, silent corruption / collidable hashes / false-failure reporting make screening "edge" illusory. No new features; no behavior change for healthy caches. All decisions below preserve the existing no-warmup/no-schema-hard-reject contract documented in `test_cache_warmup_visibility`.

## Architecture Decisions

### Decision R1: `check_integrity` shape — 3-tuple `(valid, stale, corrupt)`

**Choice**: Change `check_integrity` to return `tuple[list[str], list[str], list[str]]` = `(valid, stale, corrupt)`. The `except Exception` at cache.py:602 captures the date from the filename prefix (not from unreadable payload) and appends to `corrupt`, plus `_log.error`. Keep raising `CacheIntegrityError` for engine-order mismatch (that path is intentional hard-fail, unrelated to corruption).

**Alternatives considered**: (b) keep 2-tuple + only ERROR-log corrupt. Rejected: the value of R1 is making corrupt files *visible to the caller* so the benchmark can subtract them from "valid". A log line alone is invisible to programmatic callers and to tests.

**Rationale**: Only one caller (`benchmark_nautilus_cache.py:93`) and 4 tests. Migration cost is trivial and the 3-tuple gives a machine-readable corrupt signal. Date is recoverable from `path.name.split("__",1)[0]` even when the payload is unreadable.

**Caller update** (`benchmark_nautilus_cache.py:93`): `valid, _stale, _corrupt = storage.check_integrity(ctx.code_hash)`.

**Test updates** (4 tests in `test_cache_key_integrity.py`): change every `valid, stale = storage.check_integrity(...)` to `valid, stale, corrupt = storage.check_integrity(...)` (lines ~105, 132). The two `pytest.raises(CacheIntegrityError)` tests are unaffected by arity (the raise happens before return).

### Decision R2: propagate `_engine_order_hash()` in wrapper

**Choice**: `NautilusCacheStorage.check_integrity` (nautilus_cache.py:117-118) forwards the current engine-order hash:
`return self._storage.check_integrity(current_hash, current_engine_order_hash=_engine_order_hash())` (3-tuple now). Import `_engine_order_hash` from `cache.py`.

**Rationale**: Wrapper currently drops the C3 guard. Zero callers today (dead code → risk-free). Passing the *real current* hash against a legitimately-built current cache cannot spuriously raise: builder and evaluator both derive the hash from the same `FULL_ACTOR_ORDER`, so stored == current.

### Decision R3: corrupt-detection primitive shared with skip-guard

**Choice**: Introduce one private helper `CacheStorage._is_corrupt(path) -> bool` that attempts `self._read_raw(path)` + `self._raw_key(...)` and returns `True` on any exception, `False` otherwise. R1's `check_integrity` loop and the skip-guard both call it. Detection is presence-of-readable-payload ONLY — it does NOT impose warmup, snapshot-count, or schema minimums. Add corrupt detection to the build skip-guard (`build_cache_nautilus.py` save_dates skip path, ~line 221-235): a date whose canonical file `exists()` but `_is_corrupt()` is True must NOT be treated as "already cached" — it falls through to rebuild.

**`load()`/`load_strict()` decision**: leave as-is (do NOT wrap in try/except). Confirmed: both call `_read_raw` with no guard, so a corrupt file already crashes loud there — which is the desired fail-loud behavior on the read path. The bug is only that `exists()`-based skip-guards accept corrupt-but-present files, so only the skip-guard needs the new detection.

**Rationale**: Single corrupt-detection primitive (DRY); honors the HARD CONSTRAINT of no warmup/schema hard-reject; avoids touching the 5 warmup_days=0 fixtures and the slow cache_parity/batch_evaluator suites.

### Decision R5: fail-loud `_engine_order_hash`

**Choice**: Replace the `except Exception: payload = b""` fallback (cache.py:102-103) with a re-raise wrapped in a named error. Add `class CacheActorOrderError(CacheContractError)` (cache.py:49-65 hierarchy: `CacheContractError(RuntimeError)` is the existing base). On import failure:
`raise CacheActorOrderError("Cannot resolve FULL_ACTOR_ORDER for cache key — actor_planner import failed; engine_order_hash would collide to a constant. Fix the import before building/reading cache.") from exc`.

**Rationale**: A swallowed import made every key share one collidable constant hash — silent fidelity break. Fail-loud surfaces a previously-masked import failure (intended, not a regression).

### Decision R4: `save_dates`-membership gate on `_build_chunk` counters

**Choice**: In `build_cache_nautilus.py:_build_chunk` (lines 306, 328), gate the counter increments by `day_str in save_dates` (mirroring `nautilus_cache.py:390,422-424` `is_warmup_day` logic). Missing-parquet: only `if day_str in save_dates: result.days_skipped_missing_data += 1`. Replay-failure: only `if day_str in save_dates: result.days_failed += 1; result.errors.append(...)`. Warmup-day misses/failures still log (warning/error) but never touch counters.

**Rationale**: Injected warmup days are outside the requested range; counting them inflates `days_skipped_missing_data`/`days_failed`, producing false `is_partial` and a false non-zero exit in `main()`. `main()` aggregation (lines 481-482, 543) and exit logic (562-568) are unchanged — once the per-chunk counters are honest, `is_partial = total_skipped_missing>0 or total_failed_days>0` reports correctly.

## Data Flow

    build_cache_nautilus._build_chunk ──(per day, gated by save_dates)──→ honest counters ──→ main() is_partial/exit
    CacheStorage._is_corrupt ──shared──→ check_integrity (R1 corrupt list)  +  build skip-guard (R3)
    _engine_order_hash ──(fail-loud R5)──→ resolve_nautilus_cache_context ──→ check_integrity (R2 wrapper)

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/backtest/cache.py` | Modify | R1 3-tuple + corrupt list; R3 `_is_corrupt` helper; R5 `CacheActorOrderError` + fail-loud |
| `backend_nautilus/backtest/nautilus_cache.py` | Modify | R2 propagate `_engine_order_hash()`; return 3-tuple |
| `scripts/benchmark_nautilus_cache.py` | Modify | R1 caller: unpack 3-tuple |
| `scripts/build_cache_nautilus.py` | Modify | R3 skip-guard corrupt detection; R4 `save_dates` counter gate |
| `backend_nautilus/tests/test_cache_key_integrity.py` | Modify | R1: 4 tests unpack 3-tuple |
| `backend_nautilus/tests/test_cache_corrupt_detection.py` | Create | R3 corrupt-but-present skip-guard + R1 corrupt-list tests |
| `backend_nautilus/tests/test_cache_engine_order_wrapper.py` | Create | R2 wrapper propagation regression |
| `backend_nautilus/tests/test_cache_actor_order_failloud.py` | Create | R5 raise on import failure |
| `backend_nautilus/tests/test_build_chunk_warmup_counters.py` | Create | R4 warmup-day miss/fail not counted |

## Interfaces / Contracts

```python
def check_integrity(
    self, current_code_hash: str, current_engine_order_hash: str | None = None,
) -> tuple[list[str], list[str], list[str]]:  # (valid, stale, corrupt)

def _is_corrupt(self, path: Path) -> bool: ...

class CacheActorOrderError(CacheContractError): ...  # R5
```

## Testing Strategy

| PR | What to Test | Approach (narrow asserts, NO slow suites inline) |
|----|--------------|--------------------------------------------------|
| PR1 (R1+R2+R3) | corrupt file → in `corrupt` list + ERROR; healthy unaffected; wrapper forwards real hash; skip-guard rebuilds corrupt-but-present; load() still crashes loud | new `test_cache_corrupt_detection.py`, `test_cache_engine_order_wrapper.py`; update 4 tests in `test_cache_key_integrity.py` |
| PR2 (R5) | import failure → `CacheActorOrderError` with message; healthy → deterministic 16-char hash | new `test_cache_actor_order_failloud.py` (monkeypatch import) |
| PR3 (R4) | warmup-day missing parquet / replay fail → counters stay 0, `is_complete`/exit unaffected; requested-day miss still counted | new `test_build_chunk_warmup_counters.py` |
| Chain close | full determinism + cache/replay gate | `test_backtest_determinism.py` + cache suites — ONLY at merge gate |

## Migration / Rollout

No data migration. 3 mutually file-independent PRs (low stacking risk). R1's 3-tuple is the only signature break and has exactly one caller + 4 tests, all updated in PR1. Existing healthy caches pass unchanged.

## Open Questions

- None — all deferred decisions (R1 shape, R3 primitive scope, load() wrapping) resolved above.
