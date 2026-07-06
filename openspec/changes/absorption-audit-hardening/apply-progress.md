# Apply Progress: Absorption Forensic Audit + Hardening

Status: complete (pre-JD).

## Files changed

- `backend_nautilus/indicators/orderflow/absorption_actor.py` — intrabar live publish (#3).
- `backend_nautilus/indicators/orderflow/absorption.py` — LOOKBACK comment (#5) + cluster strength `is not None` (#6).
- `backend/indicators/orderflow/absorption.py` — cluster strength `is not None` (#6, parity mirror).
- `backend_nautilus/tests/test_absorption_audit_hardening.py` — new (#3, #6).
- `tests/test_absorption_fade_gated_in_nautilus.py` — new (#1 gate lock).
- `openspec/changes/absorption-audit-hardening/`.

## Determinism / fidelity note

- #3 uses a sim-time throttle (`tick.ts_event`), no wall-clock; publishes only the
  existing `get_current_absorption` keys (same symmetric band as `close_period`).
- #6 is byte-parity-preserving: absorption bars always rank ≥ P75, so the
  `is not None` filter changes no output today (verified Legacy buy_strength=40.0
  == Nautilus for a synthetic P0 bar). Applied to both engines to keep the
  calculators identical.
- #5 is comment-only. #1 is a test-only regression lock.

## Test evidence

```text
pytest test_absorption_audit_hardening.py test_absorption_parity.py \
       test_absorption_symmetric_band.py test_no_wall_clock_backtest_paths.py -q
17 passed, 1 skipped   (skip = real-day parquet; data/ gitignored)

pytest tests/test_absorption_fade_gated_in_nautilus.py -q   -> 3 passed
```

## Documented-only

- #2 passive-absorption wall-clock — Legacy-only, unported, blocked on L2 depth infra.
- z-score/percentile normalization — backlog (shared with Delta/CVD audit).
