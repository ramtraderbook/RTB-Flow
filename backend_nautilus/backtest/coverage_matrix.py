"""Official indicator coverage matrix for Nautilus migration.

This is the single source of truth mapping every legacy indicator family
to its Nautilus actor and parity test. Used by the Actor Planner to gate
backtests and by the CLI to report coverage in metrics.json.

Status fields are hand-curated in this module (NOT derived from
actor_planner.py or test file presence — nothing outside the tests
imports this module to derive statuses). Edit them here when actor/feed
coverage changes. Run `test_coverage_matrix.py` to validate.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Status = Literal["ready", "partial", "unsupported", "not_mapped"]


@dataclass(frozen=True)
class CoverageEntry:
    family: str
    module: str
    actor: str
    parity_test: str
    status: Status
    notes: str = ""


COVERAGE_ENTRIES: list[CoverageEntry] = [
    # ── Módulo 3.0 — General ──
    CoverageEntry("vwap_session*, vwap_*_tap, price_vs_vwap_*", "3.0", "VWAPActor", "test_vwap_parity.py", "ready"),
    CoverageEntry("vwap_weekly*, vwap_monthly*, vwap_semiannual*, vwap_annual*", "3.0", "VwapMultiperiodActor", "test_vwap_multiperiod_parity.py", "ready"),
    CoverageEntry("vwap_{tf}", "3.0", "VWAPActor", "test_vwap_parity.py", "ready"),
    CoverageEntry("ohlcv_close, ohlcv_{tf}_open/high/low/close", "3.0", "OHLCVActor", "test_ohlcv_parity.py", "ready"),
    CoverageEntry("bar_stats_{tf}_*, bar_stats_4h_history", "3.0", "BarStatsActor", "test_bar_stats_parity.py", "ready"),
    CoverageEntry("volume_{tf}*, trades_{tf}*", "3.0", "GeneralAccumulatorsActor", "test_general_accumulators_parity.py", "ready"),
    CoverageEntry("oi_current, oi_trend_*, oi_change_*, oi_percentile_*, oi_divergence, oi_flush", "3.0", "OITrackerActor", "test_oi_tracker_parity.py", "ready"),
    CoverageEntry("vpoc_{tf}, vah_{tf}, val_{tf}, naked_vpoc*", "3.0", "VolumeProfileActor", "test_volume_profile_parity.py", "ready"),
    CoverageEntry("price_high_*, price_low_*, price_range_*, price_daily_*, price_weekly_*", "3.0", "PriceLevelsActor", "test_price_levels_parity.py", "ready"),
    CoverageEntry("funding_*", "3.0", "FundingActor", "test_funding_parity.py", "partial", "COVERAGE-HONESTY (meta-audit): status is 'partial', NOT 'ready' — counting it ready inflated coverage_pct for a permanently-silent family. Actor+calc ported/parity-tested (PR2) BUT the markPrice feed is NOT wired in Nautilus (seed_mark_events never called) -> publishes None always. NOT usable until feed wired w/ sim-time as-of lookup (Module 3.0 audit). Removed from catalog; blocked by backend/generator/nautilus_indicator_gate.py denylist."),
    CoverageEntry("net_ls_ratio, net_*", "3.0", "NetPositionsActor", "test_net_positions_parity.py", "ready", "feed wired, sim-time as-of cursor, replay_start_ms-scoped"),

    # ── Módulo 3.1 — Order Flow ──
    CoverageEntry("cvd_*", "3.1", "CVDActor", "test_cvd_parity.py", "ready"),
    CoverageEntry("delta_*", "3.1", "DeltaActor", "test_delta_parity.py", "ready"),
    CoverageEntry("flow_ema_*", "3.1", "FlowEmaActor", "test_flow_ema_parity.py", "ready", "EMA of bar-close delta_{tf}; no daily reset; cold ~period bars; Nautilus-only."),
    CoverageEntry("aggressive_*", "3.1", "AggressiveOrderTrackerActor", "test_aggressive_parity.py", "ready"),
    CoverageEntry("absorption_*", "3.1", "AbsorptionActor", "test_absorption_parity.py", "ready"),
    CoverageEntry("imbalance_*", "3.1", "ImbalanceActor", "test_imbalance_parity.py", "ready"),
    CoverageEntry("trapped_*", "3.1", "TrappedActor", "test_trapped_parity.py", "ready"),
    CoverageEntry("sweep_*", "3.1", "SweepActor", "test_sweep_parity.py", "ready"),
    CoverageEntry("footprint_*", "3.1", "FootprintActor", "test_footprint_parity.py", "ready"),
    CoverageEntry("level_rejection_*", "3.1", "LevelRejectionActor", "test_level_rejection_parity.py", "ready"),
    CoverageEntry("oi_squeeze_*, oi_alignment_*, oi_longs_*, oi_shorts_*", "3.1", "OISignalsActor", "test_oi_signals_parity.py", "partial", "COVERAGE-HONESTY (meta-audit R2): downgraded to partial — publishes None/degraded under common feed conditions; not counted in coverage_pct until feed guaranteed. OI feed is context-window-dependent: Binance openInterestHist only serves feb-13-2026+ (older OI is irrecoverable). Missing 5m OI polls (gaps, or before feb-13-2026) are SKIPPED by OISignalsActor.on_bar (post-#189/G1: OILookup.get() returns None on miss, actor returns without publishing) -> oi_* keys are simply ABSENT for that bar, no fabricated 0.0. If genuine recorded OI rows have 0.0 (all-zero history window), oi_squeeze_* returns None (all-zero guard in _detect_squeeze) BUT oi_*_entering/exiting_{tf} (position_flow) have NO such guard and may still emit directional False. Treat oi_* as feed-window-dependent context (backtest windows should start >= feb-13-2026), not a hard trigger; mirrors the feed caveat on liq_/net_."),
    CoverageEntry("liq_*", "3.1", "LiquidationActor", "test_liquidation_parity.py", "partial", "COVERAGE-HONESTY (meta-audit R2): downgraded to partial — publishes None/degraded under common feed conditions; not counted in coverage_pct until feed guaranteed. Actor+calc ported/parity-tested (PR1, 145-key). Feed wired via a sim-time as-of cursor (_drain_up_to(), drained on every on_trade_tick before publish, no lookahead) — usable. Publishes None only when no forceOrder Parquet exists for the range, and there is currently no historical forceOrder data recorded."),
    CoverageEntry("vpin_*", "3.1", "AggTradeOrderFlowExtrasActor", "test_aggtrade_extras_vpin.py", "ready", "AggTrades-only VPIN + toxicity gate. Warmup: None until enough volume buckets."),
    CoverageEntry("poi_*", "3.1", "AggTradeOrderFlowExtrasActor", "test_aggtrade_extras_footprint.py", "ready", "Trade-footprint POI zones from $10 price-level bins; no Depth dependency. The 8 SCALAR keys per TF (poi_buy_count/poi_sell_count/poi_nearest_buy/poi_nearest_sell + 4 unfinished_auction_*) ARE now bridged to the LLM catalog (indicator_catalog.py + semantic_catalog.yaml; change: indicator-debt, resolves finding #6). The poi_*_zones_{tf} LISTS remain DELIBERATELY unbridged (sentinel-bearing DISPLAY-ONLY `ratio`; _should_skip_key skips list/dict by design)."),
    CoverageEntry("unfinished_auction_*", "3.1", "AggTradeOrderFlowExtrasActor", "test_aggtrade_extras_footprint.py", "ready", "Trade-footprint two-sided high/low bin heuristic; not DOM resting-liquidity semantics. The 4 scalar keys (high/low bool + high_price/low_price float, can be None) ARE now bridged to the LLM catalog (change: indicator-debt, resolves finding #6)."),
    CoverageEntry("trade_velocity_*", "3.1", "TradeVelocityActor", "test_trade_velocity_parity.py", "ready", "Intrabar sim-time-bucketed (10s) trade velocity z-score; single global stream, NOT a per-TF trades_{tf}_zscore duplicate. Warmup: None until 180 closed buckets; z=0.0 warm-but-flat."),

    # ── Módulo 3.2 — Depth ──
    CoverageEntry("dom_*", "3.2", "DepthSnapshotActor", "test_dom_parity.py", "partial", "SCREENING-only (Cribado). Portado con parity+determinism tests; NO VALIDATED/paper/real hasta P1.3 fills book-aware. Ver docs/BACKTEST_INDICATOR_TIERS.md."),
    CoverageEntry("ob_depth_*", "3.2", "unsupported", "none", "unsupported", "Requiere modo full con depth snapshots"),
    CoverageEntry("pulling_*", "3.2", "PullingActor", "test_raw_depth_native_delivery.py", "partial", "Exact published keys only; SCREENING/non-promotable fresh Replay with raw L2 + trades. Cribado rejects; no live parity claim."),
    CoverageEntry("stacking_*", "3.2", "StackingActor", "test_stacking_parity.py", "partial", "SCREENING-only (Cribado). Portado con parity+determinism tests; NO VALIDATED/paper/real hasta P1.3 fills book-aware. Ver docs/BACKTEST_INDICATOR_TIERS.md."),
    CoverageEntry("walls_*", "3.2", "WallActor", "test_walls_parity.py", "partial", "SCREENING-only (Cribado). Portado con parity+determinism tests; NO VALIDATED/paper/real hasta P1.3 fills book-aware. Ver docs/BACKTEST_INDICATOR_TIERS.md."),
    CoverageEntry("lthttf_*", "3.2", "unsupported", "none", "unsupported", "Not an alias for the exact LTHTActor keys."),
    CoverageEntry("ltht_*, stht_*, channeling_*", "3.2", "LTHTActor", "test_raw_depth_native_delivery.py", "partial", "Exact published keys only; SCREENING/non-promotable fresh Replay with raw L2. Native delivery tested, not live parity."),
    CoverageEntry("spoofing_*", "3.2", "SpoofingActor", "test_raw_depth_native_delivery.py", "partial", "SCREENING/non-promotable fresh Replay; strictly >80% inferred withdrawal excluding matched executions. Not manipulation/fill proof."),
    CoverageEntry("layering_*", "3.2", "unsupported", "none", "unsupported", "Requiere BookTracker Nautilus"),
    CoverageEntry("flipping_*", "3.2", "FlippingActor", "test_raw_depth_native_delivery.py", "partial", "Exact published keys only; SCREENING/non-promotable fresh Replay with raw L2. Native delivery tested, not live parity."),
    CoverageEntry("exhaustion_*", "3.2", "ExhaustionActor", "test_exhaustion_parity.py", "partial", "SCREENING-only (Cribado). Portado con parity+determinism tests; NO VALIDATED/paper/real hasta P1.3 fills book-aware. Ver docs/BACKTEST_INDICATOR_TIERS.md."),
    CoverageEntry("sat_on_bid, sat_on_offer", "3.2", "StackingActor", "test_stacking_parity.py", "partial", "SCREENING-only (Cribado). Published by StackingActor (backend_nautilus/indicators/depth/stacking_actor.py::_publish) from stacking-volume-near-mark-price -- SEMANTICS DIFFER from Legacy: Legacy's canonical producer is PassiveAbsorptionDetector (passive-absorption-derived sat_on_bid/sat_on_offer), which OVERWRITES StackingDetector's own stacking-derived value in Legacy's registry (backend/indicators/depth/module.py wiring order). PassiveAbsorptionActor deliberately does NOT own these 2 keys: they retain ONLY the stacking-derived meaning here, never the passive-absorption one. NO VALIDATED/paper/real hasta P1.3 fills book-aware. Ver docs/BACKTEST_INDICATOR_TIERS.md."),
    CoverageEntry("passive_absorption_*", "3.2", "PassiveAbsorptionActor", "test_raw_depth_native_delivery.py", "partial", "Five explicit keys only; exact-price/aggressor-side attribution differs from Legacy; SAT unchanged. SCREENING/non-promotable fresh Replay; Cribado/live rejected."),
    CoverageEntry("pay_up_*, pay_down_*, pay_movement_direction", "3.2", "PayMovementActor", "test_raw_depth_native_delivery.py", "partial", "Seven explicit keys only; raw L2 plus trades, exchange-time Legacy pull/stack heuristic. SCREENING/non-promotable fresh Replay; no participant identity or live/fill parity."),
    CoverageEntry("refreshing_*", "3.2", "RefreshingActor", "test_refreshing_native_delivery.py", "partial", "Three explicit raw keys; strict execution/refill cycles. SCREENING/non-promotable fresh Replay and private observation callbacks only; Cribado/live execution rejected, no empirical parity."),
    CoverageEntry("nearest_persistent_*, persistent_*", "3.2", "unsupported", "none", "unsupported", "Requiere BookTracker Nautilus"),
    CoverageEntry("passive_levels_*", "3.2", "unsupported", "none", "unsupported", "Requiere PassiveLevelTracker Nautilus"),
    CoverageEntry("heatmap_*", "3.2", "unsupported", "none", "unsupported", "Requiere BookTracker Nautilus"),

    # ── Módulo 3.3 — Technical (net-new in Nautilus) ──
    CoverageEntry("atr_{tf}, rsi_{tf}, ema_{tf}_*, sma_{tf}_*, wma_{tf}_*, bb_{tf}_*, macd_{tf}, macd_signal_{tf}, macd_hist_{tf}, adx_{tf}, stoch_{tf}_*, donchian_{tf}_*, keltner_{tf}_*, dmi_*_{tf}, roc_{tf}, macd_cross_{tf}, stoch_cross_{tf}, ema_20_50_cross_{tf}", "3.3", "TechnicalIndicatorsActor", "test_technical_indicators.py", "ready", "Net-new Nautilus: sin legacy counterpart. Wilder-aligned (TradingView): ATR/RSI + Keltner-ATR use Wilder RMA; dmi_plus/minus are canonical DI% in [0,100] (100*Wilder(±DM)/ATR), NOT raw DM; adx_{tf} is Wilder ADX(14) (trend STRENGTH 0-100, direction-agnostic). macd_signal_{tf}/macd_hist_{tf} (EMA9 of the MACD line + histogram) published once the signal EMA inits. WMA is a real linear WMA. stoch_{tf}_k/_d is the CLASSIC Slow Stochastic (14,3,3): %K=SMA(fastK,3), %D=SMA(%K,3) (ADR-0012 Pass 1 fix — was the raw ratio %D before). roc_{tf} is a TRUE 14-bar ROC (RateOfChange(15), lookback=period-1). bb_{tf}_pctb (%B) and the 3 numeric cross flags (macd_cross_{tf}/stoch_cross_{tf}/ema_20_50_cross_{tf}) are net-new Pass 1 keys. adx/macd_signal/macd_hist bridged to the LLM catalog (change: indicator-debt). ADR-0012 CONVERGENCE GATE (Pass 1): `initialized` != converged — recursive/chained smoothers (EMA/Wilder/MACD/ADX) now stay None past `.initialized` until a per-(indicator,tf) fed-bar counter reaches the ADR-0012 §1 threshold (~3x the slowest feeding period). With the recommended 60-day cache warmup, `ema_4h_200`, `ema_1D_200`, `ema_1D_50`, `macd_1D`, `macd_signal_1D`, `macd_hist_1D`, and `adx_1D` are MASKED (always None in the cache) — see ADR-0012 and docs/BACKTEST_INDICATOR_TIERS.md. Backtest windows for high-TF long-period MAs must include enough lead-in beyond that threshold."),
]


def get_ready_families() -> list[str]:
    return [e.family for e in COVERAGE_ENTRIES if e.status == "ready"]


def get_unsupported_families() -> list[str]:
    return [e.family for e in COVERAGE_ENTRIES if e.status == "unsupported"]


def get_coverage_summary() -> dict:
    total = len(COVERAGE_ENTRIES)
    ready = sum(1 for e in COVERAGE_ENTRIES if e.status == "ready")
    unsupported = sum(1 for e in COVERAGE_ENTRIES if e.status == "unsupported")
    return {
        "total_families": total,
        "ready": ready,
        "unsupported": unsupported,
        "partial": total - ready - unsupported,
        "coverage_pct": round(ready / total * 100, 1) if total > 0 else 0.0,
    }
