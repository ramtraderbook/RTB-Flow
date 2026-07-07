# Tasks: OrderFlow 3.1 (rest) Forensic Audit + Hardening

## Slice 0 — Audit (done)

- [x] 0.1 Re-audit all 10 remaining 3.1 actors × both engines on canonical origin/master (4 mappers + OSS research).
- [x] 0.2 Verify HIGH findings against code (OI fabrication trace, liq dead seam grep).

## Slice 1 — P1 fidelity / runtime (findings #1, #2, #3)

- [~] 1.1 OI carry-forward — **DROPPED (superseded by #189/G1 on rebase).** G1 (`OILookup.get()`→None on miss + `OISignalsActor.on_bar` skip) already closes finding #1. Our `get_asof()` variant and `test_oi_lookup_carry_forward.py` were removed; no OI-feed file is touched by this change.
- [x] 1.2 VPIN percentile bounded: `_vpin_history` → `deque(maxlen=VPIN_PERCENTILE_WINDOW=500)`; fixed `semantic_catalog.yaml` "rolling" wording to match. RED test: two calcs with different elapsed bucket counts converge on the same window; memory bounded. (`test_aggtrade_extras_vpin_bounded_window.py`)
- [x] 1.3 LIQ re-gate: restored `liq_*` to unsupported in `nautilus_indicator_gate.py` (covers `nautilus_batch_worker.py` via the shared gate); corrected `coverage_matrix` note to "feed not wired → always None" (mirror net_positions, status kept "ready" as net_positions is). RED test: generator flags a `liq_*` strategy as unsupported in Nautilus. (`test_liq_regated_in_nautilus.py`)

## Slice 2 — P2 silent-dead (findings #4, #5, #6)

- [x] 2.1 OI honest no-data — **detector None-not-False DROPPED (superseded by #189/G1 on rebase; mostly-dead once missing polls are skipped). KEPT: an ACCURATE annotation only.** The `coverage_matrix` oi_* note + `semantic_catalog.yaml` OI family header carry the feb-13-2026+ feed-window caveat and describe ACTUAL post-G1 behavior (missing polls skipped; genuine recorded `0.0` rows still emit directional flags via `_detect_position_flow`) — it does NOT claim None-not-False. NO `has_oi_data` runtime gate (the Nautilus `has_liquidation_data` is a legacy-only artifact with no screening caller; OI is only CONDITIONALLY dead so a static prefix gate does not fit). The detector change (`_has_oi_data`), `test_oi_no_data_honest_none.py`, and the legacy `test_oi_flat_is_neutral_not_exit_flow` edit were all reverted; `oi_signals.py` (both engines) is untouched vs origin/master.
- [x] 2.2 Dropped 8 dead trapped 4h/1D percentile/severity keys from `semantic_catalog.yaml`; 5m/15m/1h variants + base active flags retained. RED test: `test_trapped_dead_keys_absent_from_catalog.py`.
- [x] 2.3 Downgraded `poi_*`/`unfinished_auction_*` `coverage_matrix` status `"ready"` → `"partial"` (schema-valid tier = "computed + published to registry but NOT bridged to the LLM catalog, unreachable by strategies"); notes updated. RED test: `test_coverage_poi_unfinished_downgraded.py`.

## Slice 3 — P3 test / parity hardening (findings #7, #8, #9)

- [x] 3.1 Aggressive: 250 ms sim-time throttled tick publish in `on_trade_tick` (mirror `SweepActor`; `AGG_PUBLISH_THROTTLE_MS=250`, `_last_publish_ts_ms` state, bar-close aligns throttle). Added `TestAggressiveIntrabarBurst::test_burst_detected_intrabar_via_throttled_publish` (RED pre-fix: burst key None until bar close; GREEN post-fix: burst True intra-bar) + `TestAggressiveScalarCrossEngineParity::test_scalar_keys_byte_identical_legacy_vs_nautilus` (Legacy calc vs Nautilus calc, all scalar keys 1e-9 byte-equal — guardrail lock, passes: calcs identical). `test_aggressive_parity.py` 10 passed / 1 skipped.
- [x] 3.2 Level_rejection: aligned `LR_UPDATE_THROTTLE_S` 5.0s → 0.25s (Legacy/sweep/aggressive cadence; behavior-change comment added). Inverted `test_fast_burst_confirmed_by_legacy_cadence_missed_by_actor_cadence` → `test_fast_rejection_now_confirmed_after_cadence_alignment` (now asserts the actor CONFIRMS the fast rejection). Added `TestLevelRejectionCrossEngineParity::test_calc_byte_identical_with_distinct_1h_4h_levels` (Legacy vs Nautilus calc, 6 base keys byte-equal over a full rejection lifecycle with a mid-stream distinct-4h REPLACE). Coincident dispatch regression already covered by pre-existing `test_coincident_1h_4h_close_4h_wins_last` (4h wins last), still green at 0.25s. `test_level_rejection_parity.py` 11 passed / 1 skipped.
- [x] 3.3 Trapped/env-less: added import-time `os.environ.setdefault("BINANCE_API_KEY"/"BINANCE_API_SECRET", "test")` in `backend_nautilus/tests/conftest.py` (session-wide, before any `backend.config` import; `setdefault` never clobbers a real env). Unblocks the 5 collection ERRORS across `test_{aggressive,funding,liquidation,net_positions,sweep}_parity.py` + the trapped `TestTrappedEngineParity::test_legacy_nautilus_calc_parity`. All 6 parity files now collect+run (63 passed / 3 skipped together).

## Slice 4 — #3b actor_planner dead-feed re-gate — ATTEMPTED, REVERTED

- [~] 4.1 Un-mapping `liq_`/`net_`/`funding_` in `_actors_for_ref` was implemented and dual-verified, then REVERTED after a focused re-JD proved it flips 12 shipped strategies (liq_ as secondary exit) VALIDATED→WARNING, hard-gating the Paso 6 WFO/Robustness pipeline for the core catalog. The targeted footgun is benign (`is_promotable` already False; PnL ladder discards zero-trade strategies). Deferred to a follow-up that distinguishes load-bearing vs inert dead-feed refs. See proposal Out-of-Scope #3b.

## Verification

```bash
cd C:/Users/ramir/Desktop/RTB-Flow-v1.0/.claude/worktrees/audit-orderflow-31-rest
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/ -k "oi or vpin or aggtrade or liq or aggressive or trapped or level_rejection or sweep or coverage or catalog" -q
```

## Judgment Day
- [ ] JD dual-blind (fable + sonnet) + 4R lenses per risk; adjudicate; iterate to green.
