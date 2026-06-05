# Tasks: Nautilus Fidelity CI Data Provisioning

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~280 (tests) + ~0.6 MB binary fixture |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | single-pr |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: stacked-to-main
400-line budget risk: Low

## Phase 1: Fixture Data & Resolver Module (Foundation)

- [x] 1.1 Create `backend_nautilus/tests/fixtures/__init__.py` (empty, makes package importable)
- [x] 1.2 Create `backend_nautilus/tests/fixtures/fixture_data.py` with `resolve_data_dir(required_files=()) -> Path` — prefers `PROJECT_ROOT/data` when files exist, falls back to `backend_nautilus/tests/fixtures/data`, raises `FileNotFoundError` if required files absent in both
- [x] 1.3 Generate fixture binary files (50k-row aggTrades zstd parquet + OI + 1-day klines from 2026-03-10) under `backend_nautilus/tests/fixtures/data/btcusdt/{aggTrades,oi_history,klines_1m}/`

## Phase 2: Test File Modifications (Core)

- [x] 2.1 **[RED]** Write failing test in `backend_nautilus/tests/test_ci_fixtures.py`: `test_resolve_data_dir_prefers_local` (local data exists), `test_resolve_data_dir_falls_back_to_fixture` (rename local, fixture present), `test_resolve_data_dir_raises_when_missing` — run and confirm RED
- [x] 2.2 **[GREEN]** Implement `resolve_data_dir()` in `fixture_data.py` until tests pass
- [x] 2.3 **[REFACTOR]** Move any duplicate `_resolve_data_dir()` from 5 test files into import of `fixture_data.resolve_data_dir`; pass `--data-dir` flag to subprocess `run_backtest_nautilus.py` calls

Files to modify:
- `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py`
- `backend_nautilus/tests/test_actor_planner_parity.py`
- `backend_nautilus/tests/test_determinism_nautilus_fill.py`
- `backend_nautilus/tests/test_native_parity.py`
- `backend_nautilus/tests/test_native_event_ledger_consistency.py`

## Phase 3: Regeneration Script & Documentation

- [x] 3.1 Create `scripts/regenerate_ci_fixtures.py` with CLI args `--source`, `--output`, `--symbol`, `--day`, `--agg-rows`, `--compression`; asserts row counts (aggTrades=50000, oi>0, klines=1440) and total size < 1 MB
- [x] 3.2 Create `backend_nautilus/tests/fixtures/data/README.md` documenting origin date (2026-03-10), row counts, schema columns, size bound, and regeneration command

## Phase 4: CI/Gate Verification

- [x] 4.1 Update `.gitignore` to add `!backend_nautilus/tests/fixtures/data/` negation
- [x] 4.2 Temporarily rename local `data/` and run `python scripts/run_fidelity_gates.py` — assert `GATE_PASS` with zero skips and `untested_gates=[]`
- [x] 4.3 Run `python scripts/regenerate_ci_fixtures.py` and diff fixture output — verify byte-exact regeneration

## Implementation Order

Resolver module (1.2) must precede test modifications (2.3). Fixture binary (1.3) is independent of code but gates need it to pass. Regeneration script (3.1) validated last (4.3). Gate verification (4.2) is the final acceptance check.
