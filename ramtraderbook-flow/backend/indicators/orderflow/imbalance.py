"""ImbalanceCalculator — Imbalance comprador/vendedor + stacked."""
from __future__ import annotations
from collections import defaultdict, deque
from backend.config import TIMEFRAMES

TICK_SIZE = 10.0  # Agrupación de $10 por nivel
IMBALANCE_RATIO = 3.0  # 3:1 mínimo para imbalance
MIN_VOL_THRESHOLD = 0.001  # BTC mínimo en un nivel para considerar


class ImbalanceCalculator:
    """Imbalance por nivel de precio + Imbalance Stacked."""

    def __init__(self):
        # Footprint del periodo actual: {tf: {price_level: {buy_vol, sell_vol}}}
        self._footprint: dict[str, dict] = {tf: defaultdict(lambda: {"buy_vol": 0.0, "sell_vol": 0.0}) for tf in TIMEFRAMES}
        # Historial de imbalances por barra
        self._history: dict[str, deque] = {tf: deque(maxlen=20) for tf in TIMEFRAMES}

    def _price_level(self, price: float) -> float:
        import math
        return math.floor(price / TICK_SIZE) * TICK_SIZE

    def add_trade(self, trade: dict) -> None:
        level = self._price_level(trade["price"])
        qty = trade["quantity"]
        for tf in TIMEFRAMES:
            if not trade["is_buyer_maker"]:
                self._footprint[tf][level]["buy_vol"] += qty
            else:
                self._footprint[tf][level]["sell_vol"] += qty

    def close_period(self, timeframe: str) -> dict:
        fp = dict(self._footprint[timeframe])
        result = self._analyze_footprint(fp)
        self._history[timeframe].append(result)
        self._footprint[timeframe] = defaultdict(lambda: {"buy_vol": 0.0, "sell_vol": 0.0})
        return result

    def _analyze_footprint(self, fp: dict) -> dict:
        buy_zones = []
        sell_zones = []

        for level, vols in fp.items():
            bv = vols["buy_vol"]
            sv = vols["sell_vol"]
            total = bv + sv
            if total < MIN_VOL_THRESHOLD:
                continue
            if sv > 0 and bv / sv >= IMBALANCE_RATIO:
                buy_zones.append({"price": level, "ratio": bv/sv, "buy_vol": bv, "sell_vol": sv})
            elif bv > 0 and sv / bv >= IMBALANCE_RATIO:
                sell_zones.append({"price": level, "ratio": sv/bv, "buy_vol": bv, "sell_vol": sv})

        buy_zones.sort(key=lambda x: x["price"])
        sell_zones.sort(key=lambda x: x["price"])

        stacked_buy = self._detect_stacked(buy_zones)
        stacked_sell = self._detect_stacked(sell_zones)

        # Diagonal imbalance: compare buy_vol[n] vs sell_vol[n+1]
        sorted_levels = sorted(fp.keys())
        diagonal_buy = 0
        for i in range(len(sorted_levels) - 1):
            lvl_curr = sorted_levels[i]
            lvl_next = sorted_levels[i + 1]
            if abs(lvl_next - lvl_curr - TICK_SIZE) < 0.01:
                bv = fp[lvl_curr]["buy_vol"]
                sv_next = fp[lvl_next]["sell_vol"]
                if sv_next > 0 and bv / sv_next >= IMBALANCE_RATIO:
                    diagonal_buy += 1

        dominant = "NEUTRAL"
        if len(buy_zones) > len(sell_zones) * 1.5:
            dominant = "BUY"
        elif len(sell_zones) > len(buy_zones) * 1.5:
            dominant = "SELL"

        return {
            "buy_zones": buy_zones[:20],
            "sell_zones": sell_zones[:20],
            "stacked_buy": stacked_buy["detected"],
            "stacked_sell": stacked_sell["detected"],
            "stacked_buy_count": stacked_buy["count"],
            "stacked_sell_count": stacked_sell["count"],
            "stacked_buy_zone": stacked_buy["zone"],
            "stacked_sell_zone": stacked_sell["zone"],
            "dominant": dominant,
            "diagonal_buy": diagonal_buy,
        }

    def _detect_stacked(self, zones: list) -> dict:
        """Detecta ≥3 imbalances consecutivos (niveles adyacentes)."""
        if len(zones) < 3:
            return {"detected": False, "count": 0, "zone": None}

        max_streak = 0
        current_streak = 1
        streak_start = zones[0]["price"]
        streak_end = zones[0]["price"]
        best_zone = None

        for i in range(1, len(zones)):
            if abs(zones[i]["price"] - zones[i-1]["price"] - TICK_SIZE) < 0.01:
                current_streak += 1
                streak_end = zones[i]["price"]
            else:
                if current_streak > max_streak:
                    max_streak = current_streak
                    best_zone = [streak_start, streak_end]
                current_streak = 1
                streak_start = zones[i]["price"]
                streak_end = zones[i]["price"]

        if current_streak > max_streak:
            max_streak = current_streak
            best_zone = [streak_start, streak_end]

        return {
            "detected": max_streak >= 3,
            "count": max_streak,
            "zone": best_zone if max_streak >= 3 else None,
        }

    def get_current_indicators(self, timeframe: str) -> dict:
        """Imbalance de la barra en curso (footprint vivo, sin cerrar).

        Requiere al menos 5 bins activos para que el análisis sea estadísticamente
        confiable. En los primeros 15-30 segundos de una barra 5m el footprint es
        demasiado escaso y _analyze_footprint puede reportar stacked=True con solo
        3-4 niveles — técnicamente válido pero frágil.
        """
        fp = dict(self._footprint[timeframe])
        if len(fp) < 5:
            return {}
        result = self._analyze_footprint(fp)
        return {
            f"imbalance_stacked_buy_live_{timeframe}": result["stacked_buy"],
            f"imbalance_stacked_sell_live_{timeframe}": result["stacked_sell"],
            f"imbalance_stacked_buy_zone_live_{timeframe}": result["stacked_buy_zone"],
            f"imbalance_stacked_sell_zone_live_{timeframe}": result["stacked_sell_zone"],
            f"imbalance_dominant_live_{timeframe}": result["dominant"],
        }

    def get_all_indicators(self, timeframe: str) -> dict:
        hist = list(self._history[timeframe])
        last = hist[-1] if hist else {}
        return {
            f"imbalance_buy_count_{timeframe}": len(last.get("buy_zones", [])),
            f"imbalance_sell_count_{timeframe}": len(last.get("sell_zones", [])),
            f"imbalance_buy_zones_{timeframe}": last.get("buy_zones", []),
            f"imbalance_sell_zones_{timeframe}": last.get("sell_zones", []),
            f"imbalance_stacked_buy_{timeframe}": last.get("stacked_buy", False),
            f"imbalance_stacked_sell_{timeframe}": last.get("stacked_sell", False),
            f"imbalance_stacked_buy_count_{timeframe}": last.get("stacked_buy_count", 0),
            f"imbalance_stacked_sell_count_{timeframe}": last.get("stacked_sell_count", 0),
            f"imbalance_stacked_buy_zone_{timeframe}": last.get("stacked_buy_zone"),
            f"imbalance_stacked_sell_zone_{timeframe}": last.get("stacked_sell_zone"),
            f"imbalance_dominant_{timeframe}": last.get("dominant", "NEUTRAL"),
            f"imbalance_diagonal_{timeframe}": last.get("diagonal_buy", 0),
        }
