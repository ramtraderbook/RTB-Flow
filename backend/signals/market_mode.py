"""Clasificador de Modo de Mercado."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING

from backend.signals.models import MarketMode
from backend.utils.logger import get_logger

if TYPE_CHECKING:
    from backend.indicators.base import IndicatorRegistry

logger = get_logger("signals.market_mode")


class MarketModeClassifier:
    """Clasifica el mercado en: Tendencial Alcista, Tendencial Bajista, Rango, Transición."""

    def __init__(self, registry: "IndicatorRegistry") -> None:
        self.registry = registry
        self.current_mode = MarketMode.RANGE
        self.mode_since: float = datetime.now(timezone.utc).timestamp() * 1000
        self._backtest_mode: bool = False

    async def classify(self) -> MarketMode:
        """Clasifica el modo de mercado actual."""
        bar_history = self.registry.get("general", "bar_stats_4h_history")
        vwap_session = self.registry.get("general", "vwap_session")
        vah = self.registry.get("general", "vah_4h")
        val = self.registry.get("general", "val_4h")
        price = self.registry.get("general", "ohlcv_4h_close")
        oi_squeeze = self.registry.get("orderflow", "oi_squeeze_4h")
        cvd_divergence = self.registry.get("orderflow", "cvd_divergence_4h")

        if not bar_history or not isinstance(bar_history, list) or len(bar_history) < 6:
            return self.current_mode

        last_bars = bar_history[-6:]

        is_hh_hl = self._detect_hh_hl(last_bars)
        is_lh_ll = self._detect_lh_ll(last_bars)
        closes_above_vwap = self._count_closes_above_vwap(last_bars, vwap_session)
        closes_below_vwap = self._count_closes_below_vwap(last_bars, vwap_session)

        price_in_range = (
            val is not None and vah is not None and price is not None
            and val <= price <= vah
        )
        is_transition = (oi_squeeze is True) or (
            cvd_divergence in ("BULLISH", "BEARISH")
        )

        if is_transition:
            new_mode = MarketMode.TRANSITION
        elif is_hh_hl and closes_above_vwap >= 2:
            new_mode = MarketMode.TRENDING_BULLISH
        elif is_lh_ll and closes_below_vwap >= 2:
            new_mode = MarketMode.TRENDING_BEARISH
        elif price_in_range:
            new_mode = MarketMode.RANGE
        else:
            new_mode = self.current_mode

        if new_mode != self.current_mode:
            self.mode_since = datetime.now(timezone.utc).timestamp() * 1000
            self.current_mode = new_mode
            _mode_log = logger.debug if self._backtest_mode else logger.info
            _mode_log("Modo de mercado cambiado a: %s", new_mode.value)

        return self.current_mode

    def _detect_hh_hl(self, bars: list) -> bool:
        if len(bars) < 3:
            return False
        highs = [b.get("high", 0) for b in bars[-3:]]
        lows = [b.get("low", 0) for b in bars[-3:]]
        hh_count = sum(1 for i in range(1, len(highs)) if highs[i] > highs[i - 1])
        hl_count = sum(1 for i in range(1, len(lows)) if lows[i] > lows[i - 1])
        return hh_count >= 2 and hl_count >= 1

    def _detect_lh_ll(self, bars: list) -> bool:
        if len(bars) < 3:
            return False
        highs = [b.get("high", 0) for b in bars[-3:]]
        lows = [b.get("low", 0) for b in bars[-3:]]
        lh_count = sum(1 for i in range(1, len(highs)) if highs[i] < highs[i - 1])
        ll_count = sum(1 for i in range(1, len(lows)) if lows[i] < lows[i - 1])
        return lh_count >= 2 and ll_count >= 1

    def _count_closes_above_vwap(self, bars: list, vwap: float | None) -> int:
        if not vwap:
            return 0
        return sum(1 for b in bars[-3:] if b.get("close", 0) > vwap)

    def _count_closes_below_vwap(self, bars: list, vwap: float | None) -> int:
        if not vwap:
            return 0
        return sum(1 for b in bars[-3:] if b.get("close", 0) < vwap)
