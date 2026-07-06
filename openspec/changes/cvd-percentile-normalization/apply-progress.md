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

## Judgment Day (2 blind judges + reliability + risk)

Both blind judges + risk: MERGE-READY (risk verified the full wiring end-to-end,
no other CVDSnapshot consumer). Reliability raised a **CRITICAL**: ranking the raw
CVD across a reset boundary is misleading — post-reset the deque still holds
pre-reset highs, so the first bars after a daily/weekly/quarterly reset rank ~P0
("extreme selling") as a reset artifact, and this was exposed to the Generator via
`typical_thresholds: bearish "< 20"`.

**Adjudicated + fixed (reset-aware):** `get_cvd_percentile` now ranks ONLY within
the current reset cycle. Added `_bars_since_reset` (both engines): incremented in
`close_period`/`seed_from_klines`, zeroed in `reset_daily/weekly/quarterly`. The
percentile uses the last `bars_since_reset - 1` prior bars and returns `None` for
5 bars after each reset (post-reset warmup, mirroring `check_divergence`). This is
also more correct — a within-session normalization. New test
`test_cvd_percentile_ranks_only_within_current_reset_cycle` discriminates it (a
post-reset bar tops the NEW cycle at P100 instead of ~45.5 mixing pre-reset highs).

Also addressed (MINOR): exactly-4-prior boundary test, all-equal + negative-CVD
edge tests, `set_snapshot` docstring key enumeration, `CVDSnapshot.__repr__`,
catalog reset caveat. Byte-parity re-verified (only the pre-existing import header
differs between engines).

## Test evidence

```text
pytest test_cvd_percentile.py test_cvd_parity.py test_delta_parity.py \
       test_no_wall_clock_backtest_paths.py -q   -> 48 passed, 3 skipped
pytest tests/test_catalog_serialize.py tests/test_role_hint_audit.py -q -> 12 passed
```
