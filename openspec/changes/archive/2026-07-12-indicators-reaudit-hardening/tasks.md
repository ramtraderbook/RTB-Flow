# Tasks — Indicators Re-Audit Hardening

## Cluster A — VWAP variance (Welford/West), both engines
- [ ] A1 `backend_nautilus/indicators/general/vwap.py:_sd_session` → online weighted variance (M2 accumulator)
- [ ] A2 `backend_nautilus/indicators/general/vwap_multiperiod.py` → 4 SD sites (472/538/573/716)
- [ ] A3 `backend/indicators/general/vwap.py` + `vwap_multiperiod.py` → mirror byte-identical
- [ ] A4 Cross-engine test: BTC-magnitude feed, assert Welford ≈ true σ and naive form would diverge (mutation)

## Cluster B — 3.0 General fidelity + latentes + LOW
- [ ] B1 `engine_runner.py` emit_bars/flush_open_bars → fail-loud on on_bar exception
- [ ] B2 `volume_profile.py` naked_vpocs → split 4h/1D buckets (+ tap key)
- [ ] B3 `general_accumulators_actor.py` → publish seed_from_klines dict to registry
- [ ] B4 `volume_analyzer.get_all_indicators` → window[:-1] baseline (align actor path)
- [ ] B5 OI `_history_short` cadence → document accepted residual (docstring + BACKTEST_INDICATOR_TIERS note)
- [ ] B6 Legacy 3.0 wall-clock fallbacks (8 sites) → fail-loud MissingSimTimeError
- [ ] B7 LOW-N2 assert on acc is None; LOW-N3 cache period-start per TF
- [ ] B8 Tests: RED→GREEN for each behavioral change

## Cluster C — 3.2 Depth catalog honesty + LOW
- [ ] C1 sat_on_bid/sat_on_offer: reconcile coverage_matrix vs actor_planner + semantic note
- [ ] C2 Coverage inflation: mapped-but-inert bucket / planner WARNING for structurally-None-only strategies
- [ ] C3 F4 stacking_significant_last tie-break → last event (match Legacy)
- [ ] C4 F5 dict(zip) dedup → sum duplicates like sibling actors
- [ ] C5 F3 mid-price mark-vs-book → doc note in BACKTEST_INDICATOR_TIERS
- [ ] C6 Tests

## Cluster D — 3.1 catalog + percentile consistency
- [ ] D1 trapped dead keys availability gate in build_allowed_catalog_from_registry
- [ ] D2 VPIN + aggressive percentile self-inclusion → window[:-1] (consistency with CVD)
- [ ] D3 Tests

## Cluster E — 3.3 doc/test hygiene
- [ ] E1 doc count 26→30 (actor docstring + test docstring)
- [ ] E2 salted seed → deterministic seed in presence test

## Cluster F — cross-engine parity tests (systemic #11)
- [ ] F1 Dual-construction Legacy-vs-Nautilus tests for uncovered families (absorption, delta, flow_ema, imbalance, oi_signals, trade_velocity, + 3.0 same-engine ones)

## Gates
- [x] Full pytest green (backend 1403 + backend_nautilus 3767 + tests/ 590; all failures name-matched pre-existing/data-dependent vs clean origin/master)
- [x] Determinism gates green (non-data-dependent)
- [x] Judgment Day (fable + sonnet + 4R) verde — round 1: no BLOCKER/CRITICAL, HIGH/MED fixed; round 2: both judges APPROVE

## Follow-ups (documented, non-blocking — deferred by adjudication)
- [ ] FU-1 (readability MED R2-001): extract `backend/indicators/errors.py` to dedupe `MissingSimTimeError` (×4 in legacy general package).
- [ ] FU-2 (readability MED R2-002): extract a shared West-step/bootstrap helper for weekly/monthly (intra-file duplication).
- [ ] FU-3 (reliability WARNING R2-007): `_run_daily_close_followups` fire-and-forget (`run_coroutine_threadsafe` w/o `.result()`) can swallow the new fail-loud `MissingSimTimeError` at GC on a cold-start path (unreachable in practice given BTC trade frequency). Attach an exception-logging done-callback to complete the fail-loud contract.
- [ ] FU-4 (pre-existing, not introduced): `sat_on_bid`/`sat_on_offer` Legacy↔Nautilus semantic drift — consider a runtime lint/warning when a YAML references them under Nautilus.
