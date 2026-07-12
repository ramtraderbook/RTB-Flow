# Indicators Re-Audit Hardening (2026-07-12)

## Why

A fresh adversarial forensic re-audit of all indicator families (5 parallel
code-mappers + OSS ground-truth) over `origin/master` (30c635d1) surfaced a set
of fidelity, correctness and catalog-honesty defects that survived the prior
per-family audits (PRs #171/#181/#192 + module-33). Families 3.1 OrderFlow and
3.3 Technical are otherwise clean; the meat is in 3.0 General (the VALIDATED
path) and 3.2 Depth (SCREENING catalog honesty). Owner selected FULL scope
(6 MED + latentes + LOW).

## What changes

### Fidelity — VALIDATED path (HIGH ROI)
1. **VWAP SD-band variance**: replace the naive two-pass `Σpv²/Σv − vwap²`
   (catastrophic cancellation at BTC price magnitudes → biased `vwap_*_sd`
   bands) with West/Welford online weighted variance, in BOTH engines,
   byte-identical. Add a cross-engine test that mutation-catches the bias.
2. **`emit_bars` fail-loud**: stop swallowing `on_bar` exceptions to DEBUG in
   `engine_runner.py` (a raising actor silently freezes bar-driven VWAPs while
   the run "succeeds").
3. **`naked_vpocs` per-TF isolation**: 4h and 1D currently share one FIFO(30);
   4h churn evicts 1D naked levels. Split per timeframe.
4. **OHLCV/volume seed publish**: `general_accumulators_actor` discards the dict
   returned by `seed_from_klines`; `volume_*`/`trades_*` publish `None` for up to
   one full TF period despite existing seed history. Publish the seed dict.

### Fidelity — latentes
5. **`volume_analyzer.get_all_indicators`** self-includes the current bar in its
   percentile baseline (diverges from the actor path's `window[:-1]`). Align.
6. **OI `_history_short` cadence**: 5m in backtest vs 1/min live → `oi_trend_1h`
   spans differ. Document honestly as an accepted residual (aligning risks a new
   divergence) OR align if safe.
7. **Legacy 3.0 wall-clock fallbacks** (8 value-path sites): fail-loud like the
   Nautilus twins (Legacy is in retirement; only bites if it runs a backtest).

### Catalog honesty — 3.2 Depth (SCREENING)
8. **`sat_on_bid`/`sat_on_offer`**: StackingActor publishes them with stacking
   semantics while `coverage_matrix` declares them `unsupported` — a
   source-of-truth contradiction with actor_planner. Reconcile + note the
   semantic divergence from Legacy's passive-absorption producer.
9. **Coverage inflation**: structurally-`None` keys (`refreshing_*`,
   `dom_best_bid/spread`) count as "mapped" → a strategy with only those refs
   reports VALIDATED coverage. Add a "mapped-but-inert" distinction / WARNING.

### Catalog honesty — 3.1
10. **Trapped dead keys leak**: 8 `trapped_*_pct_*`/`trapped_severity_*` on 4h/1D
    are permanently `None` and survive into the persisted `catalog_snapshot`,
    gated only by semantic-catalog membership. Add an availability gate in
    `build_allowed_catalog_from_registry`.

### Test-coverage debt (systemic)
11. **Cross-engine parity gap**: ~10 OrderFlow + several 3.0 families have
    same-engine parity tests only (blind to Legacy↔Nautilus drift). Add
    dual-construction Legacy-vs-Nautilus byte-identical tests per uncovered
    family, mirroring the trapped/aggressive guardrail pattern.

### LOW
12. Depth F3 (mark vs book mid — doc note), F4 (`stacking_significant_last`
    tie-break → match Legacy last-event), F5 (`dict(zip)` dedup → sum like
    siblings); 3.0 LOW-N2 ($95k synthetic bar → assert), LOW-N3 (per-tick
    datetime in PriceLevelTracker → cache); 3.3 doc count 26→30 + salted-seed
    test hygiene + VPIN/aggressive percentile self-inclusion consistency.

## Impact

- Bumps indicator `code_hash` → **Cribado cache must be rebuilt** after merge.
- VWAP variance fix changes `vwap_*_sd` values (were biased); cross-engine parity
  still holds (fixed identically in both engines).
- SCREENING-tier only for the Depth items; no VALIDATED/paper/real behavior change.
- Test-only additions for #11.
