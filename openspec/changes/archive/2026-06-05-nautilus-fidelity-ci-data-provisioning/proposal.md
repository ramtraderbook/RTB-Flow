# Proposal: Nautilus Fidelity CI Data Provisioning

## Intent

Fidelity gates in CI currently fail silently — `data/` is gitignored, tests skip when parquet files are absent, and `run_fidelity_gates.py` treats skips as failures. This makes the CI gate unreliable: it either fails for the wrong reason (missing data) or would pass trivially if tests were modified to skip gracefully. The goal is to make fidelity gates **executable and meaningful in CI** with zero network dependency.

## Scope

### In Scope
- Commit a tiny fixture dataset: aggTrades (50k rows, ~0.6 MB), OI (~9 KB), optionally klines 1m (~110 KB) from day `2026-03-10`
- Add `backend_nautilus/tests/fixtures/data/btcusdt/` fixture directory
- Add `_resolve_data_dir()` helper or equivalent fallback logic in the 3–5 affected test files
- Add `scripts/regenerate_ci_fixtures.py` to reproduce fixture from local data
- Verify CI workflow runs gates against fixture with zero skips and produces GATE_PASS

### Out of Scope
- External data download in CI (no network dependency)
- Synthetic-only gate data (fixture is truncated real data, not fabricated)
- Indicator stream cache work
- Full Nautilus test suite changes
- Performance benchmark gates
- L2 queue modeling or depth-based fill modeling

## Capabilities

### New Capabilities
- None

### Modified Capabilities
- `fidelity`: CI Fidelity Gate Enforcement requirement — gates MUST run against committed fixture data when local `data/` is absent, eliminating false-green skips in CI

## Approach

**Committed fixture with automatic fallback** (exploration Option 1):

1. Truncate `data/btcusdt/aggTrades/2026-03-10.parquet` to first 50k rows → `backend_nautilus/tests/fixtures/data/btcusdt/aggTrades/2026-03-10.parquet`
2. Copy `data/btcusdt/oi_history/2026-03-10.parquet` → fixture dir (unchanged, ~9 KB)
3. Optionally copy 1 day of klines → fixture dir for actor seeding paths
4. Add `_resolve_data_dir()` in each test file: returns `PROJECT_ROOT / "data"` if exists, else fixture dir
5. Add `scripts/regenerate_ci_fixtures.py` — reads from local `data/`, truncates, writes to fixture dir
6. Add `backend_nautilus/tests/fixtures/data/README.md` documenting origin and regeneration

Total fixture size: <1 MB. No schema changes to tests — only data source resolution changes.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/tests/fixtures/data/btcusdt/` | New | Fixture parquet files (aggTrades, OI, klines) |
| `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py` | Modified | Fallback to fixture dir when `data/` absent |
| `backend_nautilus/tests/test_actor_planner_parity.py` | Modified | Fallback to fixture dir when `data/` absent |
| `backend_nautilus/tests/test_determinism_nautilus_fill.py` | Modified | Fallback to fixture dir when `data/` absent |
| `backend_nautilus/tests/test_native_parity.py` | Modified | Fallback to fixture dir when `data/` absent |
| `backend_nautilus/tests/test_native_event_ledger_consistency.py` | Modified | Fallback to fixture dir when `data/` absent |
| `scripts/regenerate_ci_fixtures.py` | New | Script to reproduce fixture from local data |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Schema drift (aggTrades/OI parquet format changes) | Low | `regenerate_ci_fixtures.py` + fixture README documents regeneration process |
| Fixture insufficient for future gates | Low | Extend fixture only when a new gate explicitly requires it; document scope |
| Divergence local vs CI for other strategies | Low | Acceptable — gates use diagnostic strategy only; fixture covers that path |

## Rollback Plan

1. Delete `backend_nautilus/tests/fixtures/data/` directory
2. Revert `_resolve_data_dir()` changes in test files (restore hardcoded `DATA_DIR`)
3. Delete `scripts/regenerate_ci_fixtures.py`
4. CI returns to current behavior (fails on missing data — same as before)

Git revert of the single PR is sufficient.

## Dependencies

- Local `data/btcusdt/` with 2026-03-10 data (exists — 69 days downloaded)
- No external dependencies

## Success Criteria

- [ ] `scripts/run_fidelity_gates.py` runs against fixture data with **zero skips**
- [ ] All 3 default gates (wall_clock, determinism, signal_parity) produce GATE_PASS locally with fixture
- [ ] CI workflow runs green without network calls for data
- [ ] `scripts/regenerate_ci_fixtures.py` reproduces fixture from local data
- [ ] Fixture total size < 1 MB

## Fidelity Impact

This change affects the **CANÓNICO** engine (`backend_nautilus/`) test infrastructure only. No changes to backtester economics, signal engine, indicator computation, or execution paths. Determinism and parity are preserved by using truncated real data (not synthetic). The fixture dataset produces the same gate outcomes as full local data for the diagnostic strategy.
