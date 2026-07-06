# Apply Progress: Delta/CVD Forensic Audit + Hardening

Status: complete (pre-JD).

## Files changed

- `backend_nautilus/indicators/orderflow/delta_actor.py` — `_seed_all` upper time bound (#2).
- `backend_nautilus/indicators/orderflow/cvd_actor.py` — `_on_daily_reset_timer` idempotency (#4).
- `backend/llm/semantic_catalog.yaml` — removed `delta_cumulative_session`, breadcrumb to `cvd_5m` (#1).
- `backend_nautilus/tests/test_delta_cvd_audit_hardening.py` — new (#2, #4).
- `tests/test_delta_cumulative_session_removed.py` — new (#1).
- `openspec/changes/delta-cvd-audit-hardening/`.

## Determinism / fidelity note

All three fixes are **no-ops on the canonical backtest path**:
- #2: in backtest `replay_start_ms` is set (the sim start) and the klines df is
  already filtered `< replay_start_ms`; the new bound is redundant there.
- #4: in backtest the daily timer always fires before the post-midnight tick, so
  `_last_date` is still the previous day and the reset proceeds as before.
- #1: catalog-only; no runtime indicator value changes.
The Delta/CVD calculators' arithmetic is untouched → parity preserved.

## Test evidence

```text
pytest test_delta_cvd_audit_hardening.py test_delta_parity.py test_cvd_parity.py -q
38 passed, 3 skipped   (skips = real-day parquet fixtures; data/ gitignored)

pytest test_no_wall_clock_backtest_paths.py -q            -> 4 passed
pytest tests/test_delta_cumulative_session_removed.py -q  -> 2 passed
pytest tests/test_catalog_serialize.py test_role_hint_audit.py test_vpin_llm_bridge.py -q -> 25 passed
```

## Documented-only findings (no code change)

- #3 Legacy vectorized CVD price source (Legacy `precise` retiring).
- #5 `delta_accum_24bars_{tf}` misnomer (true window exposed as `delta_accum_window_{tf}`).
- GAP: delta/CVD z-score / percentile normalization — backlog.
