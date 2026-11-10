# Issue #268 — delta/cvd history timestamps mix seconds and milliseconds after restart

Both engines publish `delta_history_{tf}` (and `cvd_history_{tf}`) with warm-up bars in one unit and live bars in another. Canonical unit after this fix: **milliseconds**, in both engines, for seed and live bars. Consumers of these histories read the numeric `delta`/`cvd_value` fields (AI percentiles, probability features, public publisher validation); none of them computes with the timestamp unit, but the public publisher rejects a mixed series.

## Specs

- S1. Legacy engine (`backend/`): the klines seeds for Delta and CVD store bar `timestamp` in milliseconds (the raw Binance `k[0]`), matching the live bar close which already receives `period_start` in milliseconds from the scheduler (`backend/utils/indicator_scheduler.py:447`). After a seed followed by a live close, every entry of `delta_history_{tf}` and `cvd_history_{tf}` is in milliseconds and strictly increasing.
- S2. Nautilus engine (`backend_nautilus/`): `DeltaActor.on_bar` and `CVDActor.on_bar` close the period with `period_start_ms` (not `/1000`), matching their warm-up seeds which already use the klines `open_time` in milliseconds. After `_seed_all` followed by `on_bar`, every entry of the published history is in milliseconds and strictly increasing, and the live entry equals `bar_close_ms - TIMEFRAMES[tf]*1000`.
- S3. Parity tests that fed the master calculator with seconds are updated to milliseconds so they keep proving element-wise equality (including `timestamp`) against the fixed actors. No other value changes.
- S4. This edits the cache-hash surface (`backend_nautilus/indicators/orderflow/`): the producer `code_hash` changes and cache artifacts built with `1f15e06d72896c4a` become stale. Inventory at decision time: 2 audit days under `results/selection_audit_20260831_20260901_90b0801/cache`, no operating cache. The owner asked for this fix explicitly before caching ("te pido que lo hagas ahorita porque posiblemente vas a tocar data que vamos a cachear").

## Tasks

- [x] T1 (S1) Legacy seeds in ms + RED/GREEN test. Route: inline. Commit: 9af9dd9 — RED 4 FAIL (seed seconds + live ms, delta & cvd, 1h/4h) → GREEN 22 PASS incl. determinism/cvd tests.
- [x] T2 (S2) Nautilus actors close with ms + RED/GREEN test. Route: inline. Commit: 9af9dd9 — RED 4 FAIL (live in seconds) → GREEN.
- [x] T3 (S3) Update parity tests' master-calculator units; run delta/cvd parity + audit hardening + legacy orderflow tests. Route: inline. Commit: 9af9dd9 — 9 files: 91 PASS / 3 skip (Nautilus), 22 PASS (Legacy).
- [x] T4 (S4) Record new producer hash: 1178ae1b1dc2cdf6 (was 1f15e06d72896c4a). Issue comment deferred to owner (publishing). Commit: n/a

## Log

- L1 (user, verbatim): "Antes de continuar con el cacheo, solucionemos el siguiente problema.Investiga primero si es que en realidad es un problema.Recuerda no romper el programa. El programa ya funciona y te pido que lo hagas ahorita porque posiblemente vas a tocar data que vamos a cachesr.  https://github.com/ramtraderbook/RTB-Flow-v1.0/issues/268"
- L2 (evidence): legacy seed `float(k[0]) / 1000.0` (module.py:883 delta, :928 cvd) vs live `period_start` ms (scheduler:447 → on_period_close_sync → delta.close_period stores verbatim). Nautilus seed `r.get("open_time")` ms (delta_actor.py:228, cvd_actor.py:537) vs close `period_start_s = period_start_ms / 1000.0` (delta_actor.py:166-168, cvd_actor.py:420-425). Both mixed, opposite directions.
