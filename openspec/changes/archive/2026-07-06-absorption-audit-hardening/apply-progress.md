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

## Judgment Day (2 blind judges + reliability + risk)

Both blind judges (Fable + Sonnet): **MERGE-READY**, no CRITICAL/MAJOR. Addressed:
- **Risk — real gap this commit introduced**: the new `absorption_*_live_{tf}` keys are
  tick-only (like the cluster keys) but weren't registered in the availability gate.
  **Fixed**: added `absorption_buy_live_`/`absorption_sell_live_` to
  `_ORDERFLOW_TRADE_ONLY_PREFIXES` + `_ORDERFLOW_TRADE_AWARE_UNLOCKED`
  (`backend_nautilus/backtest/indicator_availability.py`) + test — now fail-loud in
  Cribado, unlocked in trade-aware Replay.
- **Reliability — missing boundary test**: added exactly-4-vs-5 history-bar guard test.
- **Sonnet — stale docstring**: updated `absorption_actor.py` to document the intrabar live keys.
- Confirmed by all reviewers: #6 is honest defensive hardening (unreachable today), #3 is
  purely additive with the same symmetric band + sim-time throttle (no wall-clock, no look-ahead),
  parity preserved. Documented-only residuals: CLI advisory-only path (both `absorption_fade`
  YAMLs are `enabled: false`), stale-across-rollover (by-design, footprint precedent).

Post-JD: 22 passed, 1 skipped.

## Documented-only

- #2 passive-absorption wall-clock — Legacy-only, unported, blocked on L2 depth infra.
- z-score/percentile normalization — backlog (shared with Delta/CVD audit).
