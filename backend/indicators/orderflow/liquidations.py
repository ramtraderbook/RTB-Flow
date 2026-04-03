"""LiquidationTracker — Liquidaciones + detección de cascadas."""
from __future__ import annotations
import time
from collections import deque
from backend.config import TIMEFRAMES

CASCADE_WINDOW = 60.0  # segundos
CASCADE_MIN_COUNT = 10  # liquidaciones para cascada


class LiquidationTracker:
    """Liquidaciones forzadas + detección de cascadas."""

    def __init__(self):
        self._liqs: deque = deque(maxlen=200)
        self._recent: deque = deque(maxlen=50)
        self._cascade_window: deque = deque()
        # Acumuladores por timeframe: {tf: {long_vol, short_vol, ...}}
        self._period: dict[str, dict] = {
            tf: {"long_vol": 0.0, "short_vol": 0.0, "long_count": 0, "short_count": 0,
                 "long_value_usd": 0.0, "short_value_usd": 0.0}
            for tf in TIMEFRAMES
        }
        # Historial de periodos cerrados para calcular promedio
        self._history: dict[str, deque] = {tf: deque(maxlen=20) for tf in TIMEFRAMES}

    def add_liquidation(self, data: dict) -> None:
        """data = {timestamp, price, quantity, side, order_type}"""
        # side=BUY → liquidación de short (precio subió); side=SELL → liquidación de long
        qty = data["quantity"]
        price = data["price"]
        value_usd = qty * price
        ts = data["timestamp"]
        side = data["side"]  # "BUY" o "SELL"

        liq_type = "SHORT" if side == "BUY" else "LONG"

        enriched = {
            "timestamp": ts,
            "price": price,
            "quantity": qty,
            "side": side,
            "liq_type": liq_type,
            "value_usd": value_usd,
        }

        self._liqs.append(enriched)
        self._recent.append(enriched)

        # Actualizar acumuladores de todos los TFs
        for tf in TIMEFRAMES:
            p = self._period[tf]
            if liq_type == "LONG":
                p["long_vol"] += qty
                p["long_count"] += 1
                p["long_value_usd"] += value_usd
            else:
                p["short_vol"] += qty
                p["short_count"] += 1
                p["short_value_usd"] += value_usd

        # Ventana deslizante para cascada
        now_ts = ts / 1000 if ts > 1e10 else ts
        self._cascade_window.append({"ts": now_ts, "liq_type": liq_type, "qty": qty})
        cutoff = now_ts - CASCADE_WINDOW
        while self._cascade_window and self._cascade_window[0]["ts"] < cutoff:
            self._cascade_window.popleft()

    def close_period(self, timeframe: str) -> None:
        p = self._period[timeframe]
        self._history[timeframe].append(dict(p))
        self._period[timeframe] = {"long_vol": 0.0, "short_vol": 0.0, "long_count": 0,
                                    "short_count": 0, "long_value_usd": 0.0, "short_value_usd": 0.0}

    def detect_cascade(self) -> dict:
        """Detecta cascada de liquidaciones en la ventana de 60s.

        Limpia entradas viejas con time.time() antes de evaluar — evita que
        liq_cascade_active quede activo si no llegan nuevas liquidaciones
        después de una cascada (mercado lateral puede pasar 5-10 min sin ellas).
        """
        now_ts = time.time()
        cutoff = now_ts - CASCADE_WINDOW
        while self._cascade_window and self._cascade_window[0]["ts"] < cutoff:
            self._cascade_window.popleft()

        window = list(self._cascade_window)
        long_liqs = [o for o in window if o["liq_type"] == "LONG"]
        short_liqs = [o for o in window if o["liq_type"] == "SHORT"]

        if len(long_liqs) >= CASCADE_MIN_COUNT:
            return {
                "active": True,
                "direction": "LONG_LIQUIDATION",
                "volume": sum(o["qty"] for o in long_liqs),
                "count": len(long_liqs),
            }
        if len(short_liqs) >= CASCADE_MIN_COUNT:
            return {
                "active": True,
                "direction": "SHORT_LIQUIDATION",
                "volume": sum(o["qty"] for o in short_liqs),
                "count": len(short_liqs),
            }
        return {"active": False, "direction": None, "volume": 0.0, "count": 0}

    def get_all_indicators(self) -> dict:
        cascade = self.detect_cascade()
        result = {
            "liq_cascade_active": cascade["active"],
            "liq_cascade_direction": cascade["direction"],
            "liq_cascade_volume": cascade["volume"],
            "liq_cascade_count": cascade["count"],
            "liq_recent_list": list(self._recent),
        }
        for tf in TIMEFRAMES:
            p = self._period[tf]
            long_v = p["long_vol"]
            short_v = p["short_vol"]
            if long_v > short_v * 1.5:
                dominant = "LONGS"
            elif short_v > long_v * 1.5:
                dominant = "SHORTS"
            else:
                dominant = "BALANCED"

            # Comparar con promedio de 5 barras
            hist = list(self._history[tf])
            above_avg = False
            if hist:
                avg = sum(b["long_vol"] + b["short_vol"] for b in hist[-5:]) / min(len(hist), 5)
                above_avg = (long_v + short_v) > avg * 1.5

            result[f"liq_long_volume_{tf}"] = long_v
            result[f"liq_short_volume_{tf}"] = short_v
            result[f"liq_long_count_{tf}"] = p["long_count"]
            result[f"liq_short_count_{tf}"] = p["short_count"]
            result[f"liq_long_value_usd_{tf}"] = p["long_value_usd"]
            result[f"liq_short_value_usd_{tf}"] = p["short_value_usd"]
            result[f"liq_dominant_{tf}"] = dominant
            result[f"liq_above_avg_{tf}"] = above_avg

        return result

    def reset_daily(self) -> None:
        pass  # No resetear — las liquidaciones son rolling
