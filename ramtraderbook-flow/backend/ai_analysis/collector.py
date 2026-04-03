"""MarketDataCollector — Recopila snapshot de todos los módulos de indicadores."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry


TIMEFRAMES = ["5m", "15m", "1h", "4h", "1D"]


class MarketDataCollector:
    """Recopila un snapshot completo del mercado desde el IndicatorRegistry.

    Maneja con try/except cada get individual: si un indicador no existe
    todavía, retorna None y lo documenta en data_gaps.
    """

    def __init__(self, registry: "IndicatorRegistry", state: Any = None) -> None:
        """
        Args:
            registry: IndicatorRegistry con todos los módulos registrados.
            state: AppState opcional — usado como fallback para precio y funding.
        """
        self.registry = registry
        self.state = state

    def _get(self, module: str, indicator: str, gaps: list[str]) -> Any:
        """Obtiene un indicador del registry con manejo de errores."""
        try:
            val = self.registry.get(module, indicator)
            if val is None:
                gaps.append(f"{module}.{indicator}")
            return val
        except Exception:
            gaps.append(f"{module}.{indicator}")
            return None

    def collect(self) -> dict:
        """Construye y retorna el snapshot completo del mercado."""
        gaps: list[str] = []
        snap: dict[str, Any] = {}

        # ── PRECIO Y FUNDING ──────────────────────────────────────────────
        # Intentar desde registry primero, luego fallback al state
        price_last = self._get("general", "price_last", [])
        if price_last is None and self.state:
            price_last = getattr(self.state, "last_price", None)
        if price_last is None:
            gaps.append("general.price_last")

        price_mark = self._get("general", "mark_price", [])
        if price_mark is None and self.state:
            price_mark = getattr(self.state, "last_mark_price", None)
        if price_mark is None:
            gaps.append("general.mark_price")

        funding_rate = self._get("general", "funding_rate", [])
        if funding_rate is None and self.state:
            funding_rate = getattr(self.state, "funding_rate", None)
        if funding_rate is None:
            gaps.append("general.funding_rate")

        next_funding_time = self._get("general", "next_funding_time", [])
        if next_funding_time is None and self.state:
            next_funding_time = getattr(self.state, "next_funding_time", None)
        if next_funding_time is None:
            gaps.append("general.next_funding_time")

        snap["price_last"] = price_last
        snap["price_mark"] = price_mark
        snap["funding_rate"] = funding_rate
        snap["next_funding_time"] = next_funding_time

        # ── VWAPs ─────────────────────────────────────────────────────────
        for tf in ["5m", "15m", "1h", "4h", "1d"]:
            key = f"vwap_{tf}"
            snap[key] = self._get("general", key, gaps)

        # ── OPEN INTEREST ─────────────────────────────────────────────────
        snap["oi_current"] = self._get("general", "oi_current", gaps)
        snap["oi_change_1h_pct"] = self._get("general", "oi_change_1h_pct", gaps)
        snap["oi_change_4h_pct"] = self._get("general", "oi_change_4h_pct", gaps)
        snap["oi_change_day_pct"] = self._get("general", "oi_change_day_pct", gaps)
        snap["oi_trend_1h"] = self._get("general", "oi_trend_1h", gaps)
        snap["oi_trend_4h"] = self._get("general", "oi_trend_4h", gaps)
        snap["oi_percentile_24h"] = self._get("general", "oi_percentile_24h", gaps)
        snap["oi_percentile_week"] = self._get("general", "oi_percentile_week", gaps)
        snap["oi_divergence"] = self._get("general", "oi_divergence", gaps)
        snap["oi_flush"] = self._get("general", "oi_flush", gaps)

        # ── NET POSITIONS ─────────────────────────────────────────────────
        snap["net_ls_ratio"] = self._get("general", "net_ls_ratio", gaps)
        snap["net_long_pct"] = self._get("general", "net_long_pct", gaps)
        snap["net_short_pct"] = self._get("general", "net_short_pct", gaps)
        snap["net_trend_4h"] = self._get("general", "net_trend_4h", gaps)
        snap["net_percentile_7d"] = self._get("general", "net_percentile_7d", gaps)
        snap["net_divergence"] = self._get("general", "net_divergence", gaps)

        # ── OHLCV (de OHLCVCalculator, no de bar_stats) ──────────────────
        for tf in ["1h", "4h", "1D"]:
            for field in ["open", "high", "low", "close"]:
                snap[f"ohlcv_{tf}_{field}"] = self._get("general", f"ohlcv_{tf}_{field}", gaps)

        # ── VOLUME ANALYSIS ───────────────────────────────────────────────
        for tf in ["1h", "4h", "1D"]:
            snap[f"volume_{tf}"] = self._get("general", f"volume_{tf}", gaps)
            snap[f"volume_{tf}_regime"] = self._get("general", f"volume_{tf}_regime", gaps)
            snap[f"volume_{tf}_unusual"] = self._get("general", f"volume_{tf}_unusual", gaps)
            snap[f"volume_{tf}_increasing"] = self._get("general", f"volume_{tf}_increasing", gaps)

        # ── TRADE ACTIVITY ────────────────────────────────────────────────
        for tf in ["1h", "4h", "1D"]:
            snap[f"trades_{tf}"] = self._get("general", f"trades_{tf}", gaps)
            snap[f"trades_{tf}_regime"] = self._get("general", f"trades_{tf}_regime", gaps)
            snap[f"trades_{tf}_vol_divergence"] = self._get("general", f"trades_{tf}_vol_divergence", gaps)

        # ── ORDER FLOW — DELTA ────────────────────────────────────────────
        for tf in TIMEFRAMES:
            snap[f"delta_{tf}"] = self._get("orderflow", f"delta_{tf}", gaps)
            snap[f"delta_{tf}_closed"] = self._get("orderflow", f"delta_{tf}_closed", gaps)
            snap[f"delta_buy_vol_{tf}"] = self._get("orderflow", f"delta_buy_vol_{tf}", gaps)
            snap[f"delta_sell_vol_{tf}"] = self._get("orderflow", f"delta_sell_vol_{tf}", gaps)
            snap[f"delta_accum_24bars_{tf}"] = self._get("orderflow", f"delta_accum_24bars_{tf}", gaps)
            snap[f"delta_accum_24bars_{tf}_n"] = self._get("orderflow", f"delta_accum_24bars_{tf}_n", gaps)
            snap[f"delta_direction_{tf}"] = self._get("orderflow", f"delta_direction_{tf}", gaps)

        # ── ORDER FLOW — CVD ──────────────────────────────────────────────
        for tf in TIMEFRAMES:
            snap[f"cvd_{tf}"] = self._get("orderflow", f"cvd_{tf}", gaps)
            snap[f"cvd_direction_{tf}"] = self._get("orderflow", f"cvd_direction_{tf}", gaps)
            snap[f"cvd_divergence_{tf}"] = self._get("orderflow", f"cvd_divergence_{tf}", gaps)
            snap[f"cvd_divergence_strength_{tf}"] = self._get("orderflow", f"cvd_divergence_strength_{tf}", gaps)
            snap[f"cvd_divergence_bars_{tf}"] = self._get("orderflow", f"cvd_divergence_bars_{tf}", gaps)

        snap["cvd_session"] = self._get("orderflow", "cvd_session", gaps)

        # ── ORDER FLOW — ABSORCIÓN ────────────────────────────────────────
        for tf in TIMEFRAMES:
            snap[f"absorption_detected_{tf}"] = self._get("orderflow", f"absorption_detected_{tf}", gaps)
            snap[f"absorption_type_{tf}"] = self._get("orderflow", f"absorption_type_{tf}", gaps)
            snap[f"absorption_strength_{tf}"] = self._get("orderflow", f"absorption_strength_{tf}", gaps)
            snap[f"absorption_signal_{tf}"] = self._get("orderflow", f"absorption_signal_{tf}", gaps)
            snap[f"absorption_consecutive_{tf}"] = self._get("orderflow", f"absorption_consecutive_{tf}", gaps)

        # ── ORDER FLOW — IMBALANCE ────────────────────────────────────────
        for tf in TIMEFRAMES:
            snap[f"imbalance_stacked_buy_{tf}"] = self._get("orderflow", f"imbalance_stacked_buy_{tf}", gaps)
            snap[f"imbalance_stacked_sell_{tf}"] = self._get("orderflow", f"imbalance_stacked_sell_{tf}", gaps)
            snap[f"imbalance_ratio_{tf}"] = self._get("orderflow", f"imbalance_ratio_{tf}", gaps)

        # ── ORDER FLOW — OI SIGNALS ───────────────────────────────────────
        for tf in TIMEFRAMES:
            snap[f"oi_squeeze_{tf}"] = self._get("orderflow", f"oi_squeeze_{tf}", gaps)
            snap[f"oi_squeeze_bars_{tf}"] = self._get("orderflow", f"oi_squeeze_bars_{tf}", gaps)
            snap[f"oi_alignment_{tf}"] = self._get("orderflow", f"oi_alignment_{tf}", gaps)

        # ── ORDER FLOW — LIQUIDACIONES ────────────────────────────────────
        for tf in TIMEFRAMES:
            snap[f"liq_long_vol_{tf}"] = self._get("orderflow", f"liq_long_vol_{tf}", gaps)
            snap[f"liq_short_vol_{tf}"] = self._get("orderflow", f"liq_short_vol_{tf}", gaps)
            snap[f"liq_dominant_{tf}"] = self._get("orderflow", f"liq_dominant_{tf}", gaps)
            snap[f"liq_cascade_{tf}"] = self._get("orderflow", f"liq_cascade_{tf}", gaps)

        # ── ORDER FLOW — SWEEPS ───────────────────────────────────────────
        snap["sweeps_recent"] = self._get("orderflow", "sweeps_recent", gaps) or []

        # ── ORDER FLOW — TRAPPED TRADERS ──────────────────────────────────
        snap["trapped_longs"] = self._get("orderflow", "trapped_longs", gaps) or []
        snap["trapped_shorts"] = self._get("orderflow", "trapped_shorts", gaps) or []

        # ── ORDER FLOW — FOOTPRINT ────────────────────────────────────────
        for tf in TIMEFRAMES:
            snap[f"footprint_vpoc_{tf}"] = self._get("orderflow", f"footprint_vpoc_{tf}", gaps)
            snap[f"footprint_vah_{tf}"] = self._get("orderflow", f"footprint_vah_{tf}", gaps)
            snap[f"footprint_val_{tf}"] = self._get("orderflow", f"footprint_val_{tf}", gaps)
            snap[f"footprint_delta_{tf}"] = self._get("orderflow", f"footprint_delta_{tf}", gaps)

        # ── ORDER FLOW — ÓRDENES AGRESIVAS (WHALES) ───────────────────────
        snap["aggressive_recent_whales"] = self._get("orderflow", "aggressive_recent_whales", gaps) or []

        # ── METADATA ──────────────────────────────────────────────────────
        snap["collected_at"] = datetime.now(timezone.utc).isoformat()
        snap["data_gaps"] = list(dict.fromkeys(gaps))  # deduplicar

        return snap
