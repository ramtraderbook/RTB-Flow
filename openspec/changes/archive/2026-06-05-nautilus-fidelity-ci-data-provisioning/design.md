# Design: Nautilus Fidelity CI Data Provisioning

## Technical Approach

Commit a tiny, real-market fixture under the Nautilus test tree and route only fidelity-gate tests through a shared resolver. Local runs keep using `PROJECT_ROOT/data` when present; CI falls back to `backend_nautilus/tests/fixtures/data` with no network download and no backtester/economics/signal changes.

## Architecture Decisions

| Decision | Choice | Alternatives considered | Rationale |
|---|---|---|---|
| Fixture location | `backend_nautilus/tests/fixtures/data/btcusdt/` | root `data/`, Git LFS, CI download | Keeps fixture scoped to tests, avoids ignored production data, removes CI network dependency. |
| Layout | `aggTrades/2026-03-10.parquet` first 50k rows; `oi_history/2026-03-10.parquet`; `klines_1m/2026-03-09.parquet`; `README.md` | aggTrades only; synthetic data | Real aggTrades exercise diagnostic signals; OI/klines keep actor warmup/seeding paths representative while staying under 1 MB. |
| Resolver | New `backend_nautilus/tests/fixtures/fixture_data.py` with `resolve_data_dir(required_files=None) -> Path` and `fixture_path()` | Duplicate `_resolve_data_dir()` per test | One helper prevents drift and can fail explicitly when neither local nor fixture has required files. |
| Subprocess tests | Pass `--data-dir str(DATA_DIR)` to `scripts/run_backtest_nautilus.py` | Only change skip guard | The runner defaults to `PROJECT_ROOT/data`; CI would still fail even if the test-level skip check sees the fixture. |
| CI | Keep `.github/workflows/fidelity-gates.yml` data-free; `scripts/run_fidelity_gates.py` remains skip-intolerant | Download in CI; cache external data | Existing runner already turns pytest skips into `GATE_FAIL`; fixture fallback makes active gates execute. |
| Git include | Add `.gitignore` negations for `backend_nautilus/tests/fixtures/data/**` | Move fixture outside any `data/` dir | Preserve the expected data shape while overriding the broad `data/` ignore rule. |

## Data Flow

```text
pytest gate test
  └─ resolve_data_dir(required aggTrades/OI/klines)
       ├─ local PROJECT_ROOT/data when files exist
       └─ committed fixture data otherwise
            └─ build_registry_and_actors / run_backtest_nautilus --data-dir
                 └─ real bounded replay → zero skips → GATE_PASS/GATE_FAIL
```

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/tests/fixtures/__init__.py` | Create | Makes fixture helpers importable. |
| `backend_nautilus/tests/fixtures/fixture_data.py` | Create | Shared data resolver and required-file assertion. |
| `backend_nautilus/tests/fixtures/data/README.md` | Create | Documents origin date, row counts, schemas, size bound, regeneration command. |
| `backend_nautilus/tests/fixtures/data/btcusdt/aggTrades/2026-03-10.parquet` | Create | 50k-row real aggTrades fixture, zstd parquet. |
| `backend_nautilus/tests/fixtures/data/btcusdt/oi_history/2026-03-10.parquet` | Create | OI fixture copied from local data. |
| `backend_nautilus/tests/fixtures/data/btcusdt/klines_1m/2026-03-09.parquet` | Create | One-day kline seed fixture for actor warmup paths. |
| `scripts/regenerate_ci_fixtures.py` | Create | Deterministically regenerates fixture from local `data/btcusdt`. |
| five listed `backend_nautilus/tests/test_*.py` files | Modify | Replace hardcoded `DATA_DIR`/`AGG_TRADES`; subprocess tests pass `--data-dir`. |
| `.gitignore` | Modify | Unignore committed fixture data under test tree. |

## Interfaces / Contracts

```python
def resolve_data_dir(required_files: Iterable[str] = ()) -> Path:
    """Prefer PROJECT_ROOT/data; fallback to fixture; raise FileNotFoundError if required files are absent."""
```

Required files use repo-relative data paths, e.g. `btcusdt/aggTrades/2026-03-10.parquet`.

`scripts/regenerate_ci_fixtures.py` inputs: `--source data`, `--output backend_nautilus/tests/fixtures/data`, `--symbol btcusdt`, `--day 2026-03-10`, `--agg-rows 50000`, `--compression zstd`. It writes bounded parquet files, asserts exact columns, row counts (`aggTrades=50000`, `oi_history>0`, `klines_1m=1440`), and total fixture size `< 1_000_000` bytes.

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | Resolver preference/fallback/fail-fast | Monkeypatch local/fixture paths and assert selected dir or `FileNotFoundError`. |
| Script | Regeneration bounds and schemas | Run against local data; compare row counts, columns, and total size. |
| Gate | No skipped active gates | Run `python scripts/run_fidelity_gates.py` with local `data/` temporarily absent/renamed and assert `GATE_PASS`, `untested_gates=[]`. |
| Extended | Future native gates | Run `pytest backend_nautilus/tests/test_native_parity.py backend_nautilus/tests/test_native_event_ledger_consistency.py -v`. |

## Migration / Rollout

No migration required. This is test infrastructure only. Rollback is deleting fixture/helper/script, reverting test imports, and removing `.gitignore` negations.

## Open Questions

None.
