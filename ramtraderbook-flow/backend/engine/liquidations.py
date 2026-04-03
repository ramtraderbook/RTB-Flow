"""Tracker de liquidaciones forzadas del stream forceOrder."""

from __future__ import annotations

from collections import deque

from backend.config import MAX_LIQUIDATIONS, TIMEFRAMES


class LiquidationTracker:
    """Registra y acumula datos de liquidaciones forzadas por timeframe.

    Mantiene un historial circular de las últimas MAX_LIQUIDATIONS liquidaciones.
    """

    def __init__(self) -> None:
        self._history: deque[dict] = deque(maxlen=MAX_LIQUIDATIONS)

        # Acumulados por timeframe: {tf: {liq_long_vol, liq_short_vol, ...}}
        self._accum: dict[str, dict] = {
            tf: {
                "liq_long_vol": 0.0,
                "liq_short_vol": 0.0,
                "liq_long_count": 0,
                "liq_short_count": 0,
            }
            for tf in TIMEFRAMES
        }

    def add(self, liq_data: dict) -> dict:
        """Registra una nueva liquidación y actualiza acumulados.

        Args:
            liq_data: Dict parseado por parse_force_order.

        Returns:
            Liquidación enriquecida con value_usd.
        """
        price = liq_data.get("price", 0.0)
        qty = liq_data.get("quantity", 0.0)
        side = liq_data.get("side", "SELL")

        enriched = {
            "timestamp": liq_data.get("timestamp", 0),
            "price": price,
            "quantity": qty,
            "side": side,
            "value_usd": price * qty,
        }
        self._history.append(enriched)

        # Acumular en todos los timeframes activos
        for tf_data in self._accum.values():
            if side == "BUY":
                # BUY = liquidación de short → long gana
                tf_data["liq_short_vol"] += qty
                tf_data["liq_short_count"] += 1
            else:
                # SELL = liquidación de long → short gana
                tf_data["liq_long_vol"] += qty
                tf_data["liq_long_count"] += 1

        return enriched

    def reset_timeframe(self, timeframe: str) -> None:
        """Reinicia los acumulados de un timeframe al cerrar un periodo.

        Args:
            timeframe: Clave del timeframe a reiniciar.
        """
        if timeframe in self._accum:
            self._accum[timeframe] = {
                "liq_long_vol": 0.0,
                "liq_short_vol": 0.0,
                "liq_long_count": 0,
                "liq_short_count": 0,
            }

    def get_summary(self, timeframe: str | None = None) -> dict:
        """Retorna resumen de liquidaciones.

        Args:
            timeframe: Si se especifica, retorna acumulados de ese timeframe.
                       Si es None, retorna acumulados del timeframe '5m'.

        Returns:
            Dict con volúmenes y conteos de liquidaciones long/short.
        """
        tf = timeframe or "5m"
        return dict(self._accum.get(tf, {}))

    def get_recent(self, limit: int = 50) -> list[dict]:
        """Retorna las liquidaciones más recientes.

        Args:
            limit: Número máximo de liquidaciones a retornar.

        Returns:
            Lista de liquidaciones, de más reciente a más antigua.
        """
        items = list(self._history)
        return list(reversed(items))[:limit]
