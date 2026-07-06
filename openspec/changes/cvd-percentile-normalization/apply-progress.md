# Apply Progress: CVD Percentile Normalization

Status: complete (pre-JD).

## Files changed

- `backend_nautilus/indicators/orderflow/cvd.py` — `_percentile_rank` + `get_cvd_percentile` + key.
- `backend/indicators/orderflow/cvd.py` — identical (byte-parity).
- `backend_nautilus/indicators/orderflow/cvd_actor.py` — `CVDSnapshot.cvd_percentile` + wiring.
- `backend_nautilus/registry/adapter.py` — `set_snapshot` publishes `cvd_percentile_{tf}` (8 keys).
- `backend_nautilus/tests/test_cvd_percentile.py` — new.
- `backend_nautilus/tests/test_cvd_parity.py` — extended to cover the new key.
- `backend/llm/semantic_catalog.yaml` — 5 TF entries.
- `openspec/changes/cvd-percentile-normalization/`.

## Determinism / fidelity note

- Rank-based, prior-bars-only → no look-ahead; the current bar is excluded from
  its own population (proven by `test_cvd_percentile_excludes_current_bar_no_lookahead`).
- `round(...,1)` + identical arithmetic in both engines → byte-identical
  (covered by the extended `test_cvd_parity` and a direct cross-engine test).
- No wall-clock introduced. `cvd_percentile` is a `close_period` indicator (computable
  in vectorized/Cribado, like `cvd_`), so no availability-gate change needed.

## Gotcha caught during apply

The Nautilus `CVDActor` publishes via a **typed `CVDSnapshot`** with a fixed
schema exploded by `RegistryAdapter.set_snapshot` — adding the key to
`get_all_indicators` alone left it unpublished in canonical Nautilus (the exact
silent-dead class from prior audits). The extended parity assertion caught it;
fixed by threading `cvd_percentile` through the snapshot + set_snapshot.

## Test evidence

```text
pytest test_cvd_percentile.py test_cvd_parity.py test_delta_parity.py \
       test_no_wall_clock_backtest_paths.py -q   -> 44 passed, 3 skipped
pytest tests/test_catalog_serialize.py tests/test_role_hint_audit.py -q -> 12 passed
```
