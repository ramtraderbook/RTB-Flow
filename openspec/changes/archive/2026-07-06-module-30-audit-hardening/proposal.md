# Proposal: Module 3.0 (General) Forensic Audit + Hardening

## Intent

Intense forensic audit of all 10 Module 3.0 (General) actors across both engines
(VWAP, Volume Profile / Price Levels, OI / Funding / Net Positions, OHLCV /
Bar Stats / Volume / Trade Activity), cross-referenced against an OSS checklist
(TradingView/pandas-ta VWAP, CBOT value area, Binance OI/funding/top-trader-ratio
docs), plus the two highest-impact fixes it surfaced.

## Audit verdict

Unlike Imbalance/Footprint, **Module 3.0 has real actionable findings.** Three
systemic themes emerged; the two highest-impact are fixed here, the rest are
documented backlog.

### Systemic themes
1. **The 3.0 "parity" tests are same-engine** (actor vs its own calculator), NOT
   Legacy↔Nautilus — so the "byte-identical Legacy≡Nautilus" invariant was
   UNVERIFIED across all of 3.0 (confirmed in VWAP, Volume Profile, OI).
2. **Legacy retains `datetime.now()` wall-clock fallbacks** in value-producing
   paths (Volume Profile `get_nearest`/`_calc_age_days`, price_levels, VWAP,
   `NetPositionTracker.poll`). Nautilus is fail-loud/clean. Legacy-only, guarded.
3. **Several Nautilus silent-dead / under-seeded surfaces** (funding/net dead,
   VWAP long-period seed None, OI 24h warmup, volume/trades seed discarded).

## Findings & disposition

| # | Sev | Family | Finding | Disposition |
|---|-----|--------|---------|-------------|
| 1 | HIGH | OI/Funding | Funding (9) + Net-Positions (7) keys publish `None` in the **canonical Nautilus** engine (backtest + Nautilus live) — `FundingActor.seed_mark_events()/NetPositionsActor.seed_events()` is never called anywhere. (The **Legacy** engine DOES feed them via markPrice WS + REST, but the Generator screens on Nautilus Cribado, so a generated strategy using them is silently dead.) Yet advertised across the catalog + combinator + LLM prompt/archetypes → silent-dead. | **Fixed** — removed all `funding_*`/`net_*` from the semantic catalog, the `combinator.py` candidate lists, the LLM `prompt_builder` coaching text + `archetypes` example, and clarified `coverage_matrix` notes. Wiring the feed (funding via markPrice WS, net via topLongShort REST) with a sim-time as-of lookup to avoid look-ahead is a separate feature (backlog). |
| 2 | HIGH | VWAP+VP | Cross-engine parity unverified; VP files hand-maintained ~1000-line duplicates that had drifted. | **Fixed** — added cross-engine parity tests (Legacy calc vs Nautilus calc, identical trades) for VWAP session (incl. bands) and Volume Profile core (VPOC/VAH/VAL). Both pass byte-identical → invariant locked, no numeric drift in core paths. |
| OI-4 | LOW | OI | `test_inject_publishes_oi_trend` asserts trend enum `"up"/"down"` but `_calc_trend` returns `"rising"/"falling"` (false-green). | **Fixed** — corrected the assertion to `("rising","falling","flat")`. |

### Documented backlog (not fixed here)
- **VWAP #1 (MED-HIGH)**: two-pass variance `E[X²]−E[X]²` cancels at BTC price
  magnitudes → biased `vwap_*_sd` bands. Fidelity preserved (identical both
  engines); Welford/Kahan accumulation would fix the accuracy.
- **VWAP #4 (MED)**: `emit_bars` swallows `on_bar` exceptions at DEBUG → can
  silently freeze bar-driven VWAPs (shared engine-runner infra).
- **OI #3 (MED)**: OI 24h-stats warmup diverges backtest↔live (~4h vs 24h span)
  until ~24h of replay elapses.
- **VP #4 (MED)**: `naked_vpocs_daily` conflates 4h + 1D VPOCs in one 30-slot
  FIFO → 1D levels evicted by 4h churn.
- **OHLCV #1 (MED)**: Nautilus discards the volume/trades warmup-seed indicators
  (published in Legacy) → `volume_*`/`trades_*` = None at window edge.
- **Systemic #2 (Legacy wall-clock fallbacks)**, VP tap cadence-dependence,
  kline point-mass profiles, and the OI dead-code seed-limit divergence.
- **Funding/Net feed wiring (from #1)** with sim-time as-of lookup (finding #2
  latent: the current seed seam is look-ahead-prone if bulk-fed).

## Scope

### In Scope
- Finding #1 (funding/net catalog removal + regression test).
- Finding #2 (cross-engine parity tests for VWAP + Volume Profile).
- OI-4 broken-test fix.

### Out of Scope
- All documented-backlog items (each needs its own slice; several touch shared
  infra or the retiring Legacy engine).

## Success Criteria
- No `funding_*`/`net_*` keys advertised in the catalog; validator rejects them.
- VWAP session + Volume Profile core are proven byte-identical Legacy↔Nautilus.
- Catalog-consistency + OI tests still pass.
