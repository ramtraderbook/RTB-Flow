# OrderFlow Coverage Matrix

Single source of truth for Módulo 3.0 (General) and 3.1 (OrderFlow) indicator
coverage in the canonical Nautilus engine. This matrix documents every indicator
family, its Nautilus port status, value type, semantic definition, absent-data
behavior, and canonical status.

**Last updated**: 2026-06-30 (orderflow-aggtrade-indicators)

---

## Módulo 3.0 — General

| Key Pattern | Actor (Nautilus) | Status | Value Type | Absent Data | Canonical | Notes |
|---|---|---|---|---|---|---|
| `vwap_session*`, `vwap_*_tap`, `price_vs_vwap_*` | VWAPActor | ✅ ported | float | None (warmup) | CANONICAL | Session VWAP, tap levels, price vs VWAP |
| `vwap_weekly*`, `vwap_monthly*`, `vwap_semiannual*`, `vwap_annual*` | VwapMultiperiodActor | ✅ ported | float | None (warmup) | CANONICAL | Multi-period VWAP anchors |
| `vwap_{tf}` | VWAPActor | ✅ ported | float | None (warmup) | CANONICAL | TF-specific VWAP |
| `ohlcv_close`, `ohlcv_{tf}_open/high/low/close` | OHLCVActor | ✅ ported | float | None (warmup) | CANONICAL | OHLCV bars |
| `bar_stats_{tf}_*`, `bar_stats_4h_history` | BarStatsActor | ✅ ported | float | None (warmup) | CANONICAL | Bar statistics (range, volume-weighted price, etc.) |
| `volume_{tf}*`, `trades_{tf}*` | GeneralAccumulatorsActor | ✅ ported | float | None (warmup) | CANONICAL | Volume and trade count accumulators |
| `oi_current`, `oi_trend_*`, `oi_change_*`, `oi_percentile_*`, `oi_divergence`, `oi_flush` | OITrackerActor | ✅ ported | float / dict | None (absent history) | CANONICAL | Open Interest tracking and signals |
| `vpoc_{tf}`, `vah_{tf}`, `val_{tf}`, `naked_vpoc*` | VolumeProfileActor | ✅ ported | float | None (warmup) | CANONICAL | Volume Profile levels |
| `price_high_*`, `price_low_*`, `price_range_*`, `price_daily_*`, `price_weekly_*` | PriceLevelsActor | ✅ ported | float | None (warmup) | CANONICAL | Price level extremes |
| `funding_*` | FundingActor | ✅ ported (PR2) | float / str | None (no mark data) | CANONICAL | Funding rate indicators. Ported in canonical-orderflow-coverage PR2. |
| `net_ls_ratio`, `net_*` | NetPositionsActor | ✅ ported (PR3) | float / dict | None (no REST history) | CANONICAL | Net long/short position ratios. 8-key parity with legacy. Ported in canonical-orderflow-coverage PR3. |

## Módulo 3.1 — Order Flow

| Key Pattern | Actor (Nautilus) | Status | Value Type | Absent Data | Canonical | Notes |
|---|---|---|---|---|---|---|
| `cvd_*` | CVDActor | ✅ ported | float / str | None (warmup) | CANONICAL | Cumulative Volume Delta |
| `delta_*` | DeltaActor | ✅ ported | float / str | None (warmup) | CANONICAL | Delta per bar |
| `aggressive_*` | AggressiveOrderTrackerActor | ✅ ported | float / dict | None (warmup) | CANONICAL | Aggressive order detection |
| `absorption_*` | AbsorptionActor | ✅ ported | float / dict | None (warmup) | **CANONICAL** · Future redesign: `canonical-orderflow-semantics-redesign` | Absorption detection. Current definition is parity-proven and canonical. |
| `imbalance_*` | ImbalanceActor | ✅ ported | float / dict | None (warmup) | **CANONICAL** · Future redesign: `canonical-orderflow-semantics-redesign` | Order book imbalance. Current definition is parity-proven and canonical. |
| `trapped_*` | TrappedActor | ✅ ported | float / dict | None (warmup) | **CANONICAL** · Future redesign: `canonical-orderflow-semantics-redesign` | Trapped traders detection. Current definition is parity-proven and canonical. |
| `sweep_*` | SweepActor | ✅ ported | float / str / dict | None (warmup) | **CANONICAL** · Future redesign: `canonical-orderflow-semantics-redesign` | Sweep/liquidity grab detection. `sweep_direction`: BUY/SELL (legacy) → UP/DOWN (canonical). Normalized in trigger_evaluator. |
| `footprint_*` | FootprintActor | ✅ ported | dict | None (warmup) | CANONICAL | DOM Footprint (bid/ask volume per level) |
| `level_rejection_*` | LevelRejectionActor | ✅ ported | float / dict | None (warmup) | CANONICAL | Level rejection signals |
| `oi_squeeze_*`, `oi_alignment_*`, `oi_longs_*`, `oi_shorts_*` | OISignalsActor | ✅ ported | float / str | Absent (period skipped, no fabricated 0.0) | CANONICAL | OI-derived signals from OISignalsActor. **Feed-window caveat**: Binance `openInterestHist` only serves feb-13-2026+ (older OI is irrecoverable). Missing 5m OI polls are SKIPPED by `OISignalsActor.on_bar` (`OILookup.get()` returns `None` on miss → actor returns without publishing) — keys are simply absent for that bar. If genuine recorded OI rows are `0.0` (all-zero window), `oi_squeeze_*` returns `None` (all-zero guard) but `oi_*_entering/exiting_{tf}` (position flow) have no such guard and may still emit directional `False`. Treat as feed-window-dependent context, not a hard trigger, outside a well-seeded (>= feb-13-2026) window. |
| `liq_*` | LiquidationActor | ✅ ported (PR1) | float / str / dict | None (no forceOrder data) | CANONICAL | Liquidation cascade indicators. 145-key parity. Ported in canonical-orderflow-coverage PR1. **Actor+calc parity-tested but the forceOrder feed is NOT wired in Nautilus** (`seed_events` never called) → publishes `None` ALWAYS. Re-gated OFF in the generator (not usable until the feed is wired w/ sim-time as-of ordering); mirrors `net_*`/`funding_*`. |
| `vpin_*` | AggTradeOrderFlowExtrasActor | ✅ ported | float / bool / str | None (warmup) | CANONICAL | VPIN volume-bucket toxicity metrics from aggTrades only. `V=50 BTC`, `N=50`, toxicity active at percentile >= 90. |
| `poi_*` | AggTradeOrderFlowExtrasActor | ✅ ported | int / list / float | None (warmup) | CANONICAL | Trade-footprint POI zones from `$10` price-level bins. No Depth/DOM dependency. **Computed + published to the registry but NOT bridged to the LLM catalog** (absent from `indicator_catalog.py` + `semantic_catalog.yaml`) → unreachable by any strategy; downgraded to `partial` in `coverage_matrix.py`. |
| `unfinished_auction_*` | AggTradeOrderFlowExtrasActor | ✅ ported | bool / float | None (warmup/empty) | CANONICAL | Trade-footprint two-sided high/low bin heuristic; not DOM resting-liquidity semantics. **Computed + published to the registry but NOT bridged to the LLM catalog** → unreachable by any strategy; downgraded to `partial` in `coverage_matrix.py`. |

## Módulo 3.2 — Depth (NOT PORTED)

| Key Pattern | Actor (Nautilus) | Status | Value Type | Absent Data | Canonical | Notes |
|---|---|---|---|---|---|---|
| `dom_*`, `ob_depth_*` | unsupported | ❌ not ported | — | N/A | N/A | Requires full mode with depth snapshots |
| `pulling_*`, `stacking_*`, `walls_*` | unsupported | ❌ not ported | — | N/A | N/A | Requires BookTracker Nautilus |
| `lthttf_*`, `channeling_*`, `spoofing_*`, `layering_*` | unsupported | ❌ not ported | — | N/A | N/A | Requires BookTracker Nautilus |
| `flipping_*`, `exhaustion_*` | unsupported | ❌ not ported | — | N/A | N/A | Requires BookTracker Nautilus |
| `sat_on_bid`, `sat_on_offer`, `passive_absorption_*` | unsupported | ❌ not ported | — | N/A | N/A | Requires BookTracker Nautilus |
| `pay_movement_*` | unsupported | ❌ not ported | — | N/A | N/A | Requires BookTracker Nautilus |
| `nearest_persistent_*`, `persistent_*` | unsupported | ❌ not ported | — | N/A | N/A | Requires BookTracker Nautilus |
| `passive_levels_*` | unsupported | ❌ not ported | — | N/A | N/A | Requires PassiveLevelTracker Nautilus |
| `heatmap_*` | unsupported | ❌ not ported | — | N/A | N/A | Requires BookTracker Nautilus |

## Módulo 3.3 — Technical

| Key Pattern | Actor (Nautilus) | Status | Value Type | Absent Data | Canonical | Notes |
|---|---|---|---|---|---|---|
| `atr_{tf}`, `rsi_{tf}`, `ema_{tf}_*`, `sma_{tf}_*`, `wma_{tf}_*`, `bb_{tf}_*`, `macd_{tf}`, `stoch_{tf}_*`, `donchian_{tf}_*`, `keltner_{tf}_*`, `dmi_*_{tf}`, `roc_{tf}` | TechnicalIndicatorsActor | ✅ ported | float / dict | None (warmup) | CANONICAL | Net-new Nautilus: no legacy counterpart |

---

## Contract: sweep_direction Normalization

`canonical-orderflow-coverage` PR4 (2026-06-30):

- **Canonical values**: `"UP"`, `"DOWN"`
- **Deprecated aliases**: `"BUY"` → `"UP"`, `"SELL"` → `"DOWN"`
- **Normalization point**: `TriggerEvaluator._evaluate_condition()` resolves legacy to canonical at evaluation time
- **Deprecation warning**: One-time `logging.WARNING` per legacy value per indicator key
- **Absent data**: `None` when no sweep event is active (30s decay window)
- **Backward-compatible**: Existing YAML strategies using `"BUY"`/`"SELL"` continue to work
- **Internal storage**: SweepDetector may store `"BUY"`/`"SELL"` internally; normalization is contract-level only

---

## Deferral: Semantics Redesign

The following indicators are marked **CANONICAL** with their current parity-proven definitions.
A future change, `canonical-orderflow-semantics-redesign`, will revisit their semantic
definitions (naming, classification, signal interpretation). Until then:

- Current definitions are the **single source of truth**
- Parity tests validate current behavior against legacy
- No semantic changes are applied in `canonical-orderflow-coverage`

| Indicator Family | Deferred Change | Rationale |
|---|---|---|
| `sweep_*` | Direction naming, intensity classification | Current BUY/SELL → UP/DOWN alias is contract-only; deeper semantic review deferred |
| `trapped_*` | Classification tiers, threshold tuning | Parity-proven; semantic redesign is separate scope |
| `absorption_*` | Multi-level vs single-level, time-window semantics | Parity-proven; semantic redesign is separate scope |
| `imbalance_*` | Direction encoding, persistence tracking | Parity-proven; semantic redesign is separate scope |

---

## Summary

| Module | Total Families | Ported | Not Ported | Coverage |
|---|---|---|---|---|
| 3.0 General | 11 | 11 | 0 | 100% |
| 3.1 OrderFlow | 14 | 14 | 0 | 100% |
| 3.2 Depth | 14 | 0 | 14 | 0% |
| 3.3 Technical | 1 | 1 | 0 | 100% |
| **Total** | **40** | **26** | **14** | **65.0%** |

> **Note**: The 14 unported Módulo 3.2 (Depth) families require BookTracker Nautilus.
> Depth indicators are available in the legacy engine (`backend/`) but not in the
> canonical Nautilus backtest/live path.
