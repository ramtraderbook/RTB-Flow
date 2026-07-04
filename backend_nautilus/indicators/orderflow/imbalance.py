"""ImbalanceCalculator — Imbalance comprador/vendedor + stacked."""
from __future__ import annotations
from collections import defaultdict, deque
# Local constants (drop backend.config dependency for Nautilus isolation)
TIMEFRAMES: dict[str, int] = {
    "5m":  300,
    "15m": 900,
    "1h":  3600,
    "4h":  14400,
    "1D":  86400,
}

TICK_SIZE = 10.0          # Agrupación de $10 por nivel de precio
IMBALANCE_RATIO = 3.0     # Mínimo 3:1 para considerar imbalance significativo
MIN_VOL_THRESHOLD = 0.001 # BTC mínimo en un nivel para considerar

# Sentinel finito para ratio "pure-side" (100%-one-sided, un solo lado con
# volumen y el otro en cero). Debe ser FINITO — float("inf") rompe la
# serialización JSON estricta de FastAPI (JSONResponse allow_nan=False ->
# ValueError 500 en /api/indicators/*). >=100x el umbral asegura que un
# pure-side SIEMPRE registre como imbalance (>= IMBALANCE_RATIO), a prueba de
# futuros cambios de IMBALANCE_RATIO. NO es una cota superior del ratio: un
# ratio real de dos lados puede superarlo (ej. bv=0.9/sv=0.002 -> ratio=450).
PURE_SIDE_RATIO = IMBALANCE_RATIO * 100

# Lookback unificado — mismo horizonte que Delta, CVD y Absorption
# Permite calcular percentiles históricos de conteo de imbalances
IMBALANCE_LOOKBACK = {"5m": 96, "15m": 64, "1h": 24, "4h": 42, "1D": 30}

# Umbral para stacked: ≥3 niveles adyacentes con imbalance del mismo lado
STACKED_MIN_COUNT = 3

# Umbral para dominance: un lado supera al otro en al menos 50%
DOMINANT_RATIO = 1.5


def _percentile_rank(value: float, history: list[float]) -> float:
    """Percentil rank rank-based (0-100). Robusto contra outliers."""
    if not history:
        return 0.0
    count_below = sum(1 for h in history if h < value)
    return count_below / len(history) * 100.0


class ImbalanceCalculator:
    """Imbalance por nivel de precio + Stacked + Diagonal + Tendencia histórica."""

    def __init__(self):
        # Footprint del periodo actual: {tf: {price_level: {buy_vol, sell_vol}}}
        self._footprint: dict[str, dict] = {
            tf: defaultdict(lambda: {"buy_vol": 0.0, "sell_vol": 0.0})
            for tf in TIMEFRAMES
        }
        # Historial de barras cerradas con lookback unificado por TF
        self._history: dict[str, deque] = {
            tf: deque(maxlen=IMBALANCE_LOOKBACK[tf]) for tf in TIMEFRAMES
        }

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
        """Analiza el footprint de una barra: imbalances, stacked, diagonal, dominance."""
        buy_zones = []
        sell_zones = []

        for level, vols in fp.items():
            bv = vols["buy_vol"]
            sv = vols["sell_vol"]
            total = bv + sv
            if total < MIN_VOL_THRESHOLD:
                continue
            if sv == 0 and bv > 0:
                # Pure-side level: 100%-one-sided volume. Finite sentinel
                # (JSON-safe), not inf; NOT an upper bound on the ratio.
                buy_zones.append({
                    "price": level,
                    "ratio": PURE_SIDE_RATIO,
                    "buy_vol": round(bv, 4),
                    "sell_vol": 0.0,
                })
            elif bv == 0 and sv > 0:
                sell_zones.append({
                    "price": level,
                    "ratio": PURE_SIDE_RATIO,
                    "buy_vol": 0.0,
                    "sell_vol": round(sv, 4),
                })
            elif sv > 0 and bv / sv >= IMBALANCE_RATIO:
                buy_zones.append({
                    "price": level,
                    "ratio": round(bv / sv, 2),
                    "buy_vol": round(bv, 4),
                    "sell_vol": round(sv, 4),
                })
            elif bv > 0 and sv / bv >= IMBALANCE_RATIO:
                sell_zones.append({
                    "price": level,
                    "ratio": round(sv / bv, 2),
                    "buy_vol": round(bv, 4),
                    "sell_vol": round(sv, 4),
                })

        buy_zones.sort(key=lambda x: x["price"])
        sell_zones.sort(key=lambda x: x["price"])

        stacked_buy = self._detect_stacked(buy_zones)
        stacked_sell = self._detect_stacked(sell_zones)

        # Diagonal imbalances — buy vs sell del nivel siguiente (alcista) y viceversa (bajista)
        sorted_levels = sorted(fp.keys())
        diagonal_buy = 0   # buy[n] vs sell[n+1] ≥ 3:1 (presión compradora diagonal, nivel de arriba)
        diagonal_sell = 0  # sell[n] vs buy[n-1] ≥ 3:1 (presión vendedora diagonal, nivel de abajo)

        for i in range(len(sorted_levels) - 1):
            lvl_curr = sorted_levels[i]
            lvl_next = sorted_levels[i + 1]
            if abs(lvl_next - lvl_curr - TICK_SIZE) < 0.01:
                bv_curr = fp[lvl_curr]["buy_vol"]
                sv_next = fp[lvl_next]["sell_vol"]
                if bv_curr + sv_next < MIN_VOL_THRESHOLD:
                    # Mismo piso de volumen que el path same-level: sin esto,
                    # cualquier dust one-sided cuenta como imbalance maximal.
                    continue
                # diagonal_buy: buy[lvl_curr] vs sell[lvl_next] (nivel ARRIBA)
                if bv_curr > 0 and sv_next == 0:
                    diagonal_buy += 1  # pure-side: 100% buy vs sell nulo, siempre cuenta como imbalance
                elif sv_next > 0 and bv_curr / sv_next >= IMBALANCE_RATIO:
                    diagonal_buy += 1
                # diagonal_sell: sell[lvl_next] vs buy[lvl_curr] (nivel ABAJO,
                # o sea buy[n-1] visto desde lvl_next = n)
                if sv_next > 0 and bv_curr == 0:
                    diagonal_sell += 1  # pure-side: 100% sell vs buy nulo, siempre cuenta como imbalance
                elif bv_curr > 0 and sv_next / bv_curr >= IMBALANCE_RATIO:
                    diagonal_sell += 1

        # Dominance: lado que supera al otro en ≥ 50%
        n_buy = len(buy_zones)
        n_sell = len(sell_zones)
        dominant = "NEUTRAL"
        if n_buy > n_sell * DOMINANT_RATIO:
            dominant = "BUY"
        elif n_sell > n_buy * DOMINANT_RATIO:
            dominant = "SELL"

        return {
            "buy_zones": buy_zones[:20],
            "sell_zones": sell_zones[:20],
            "buy_count": n_buy,
            "sell_count": n_sell,
            "stacked_buy": stacked_buy["detected"],
            "stacked_sell": stacked_sell["detected"],
            "stacked_buy_count": stacked_buy["count"],
            "stacked_sell_count": stacked_sell["count"],
            "stacked_buy_zone": stacked_buy["zone"],
            "stacked_sell_zone": stacked_sell["zone"],
            "dominant": dominant,
            "diagonal_buy": diagonal_buy,
            "diagonal_sell": diagonal_sell,
        }

    def _detect_stacked(self, zones: list) -> dict:
        """Detecta ≥3 imbalances consecutivos (niveles de $10 adyacentes)."""
        if len(zones) < STACKED_MIN_COUNT:
            return {"detected": False, "count": 0, "zone": None}

        max_streak = 0
        current_streak = 1
        streak_start = zones[0]["price"]
        streak_end = zones[0]["price"]
        best_zone = None

        for i in range(1, len(zones)):
            if abs(zones[i]["price"] - zones[i - 1]["price"] - TICK_SIZE) < 0.01:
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
            "detected": max_streak >= STACKED_MIN_COUNT,
            "count": max_streak,
            "zone": best_zone if max_streak >= STACKED_MIN_COUNT else None,
        }

    def _get_trend(self, timeframe: str) -> str:
        """Tendencia del dominance en las últimas 3 barras.

        Analiza si el dominance está cambiando de dirección o persistiendo.
        Returns: 'BUY_PERSISTING' | 'SELL_PERSISTING' | 'SHIFTING_BULL' | 'SHIFTING_BEAR' | 'NEUTRAL'
        """
        hist = list(self._history[timeframe])[-3:]
        if len(hist) < 2:
            return "NEUTRAL"

        dominants = [b.get("dominant", "NEUTRAL") for b in hist]
        last = dominants[-1]
        prev = dominants[-2]

        if all(d == "BUY" for d in dominants):
            return "BUY_PERSISTING"
        if all(d == "SELL" for d in dominants):
            return "SELL_PERSISTING"
        if prev != "BUY" and last == "BUY":
            return "SHIFTING_BULL"
        if prev != "SELL" and last == "SELL":
            return "SHIFTING_BEAR"
        return "NEUTRAL"

    def get_current_indicators(self, timeframe: str) -> dict:
        """Imbalance de la barra en curso (footprint vivo, sin cerrar).

        Requiere al menos 5 bins activos para análisis confiable.
        En los primeros 15-30 segundos de una barra 5m el footprint es
        demasiado escaso y puede reportar stacked=True con solo 3-4 niveles.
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
            f"imbalance_diagonal_buy_live_{timeframe}": result["diagonal_buy"],
            f"imbalance_diagonal_sell_live_{timeframe}": result["diagonal_sell"],
        }

    def get_all_indicators(self, timeframe: str) -> dict:
        hist = list(self._history[timeframe])
        last = hist[-1] if hist else {}

        # Percentiles históricos para buy_count y sell_count
        buy_counts = [b.get("buy_count", 0) for b in hist]
        sell_counts = [b.get("sell_count", 0) for b in hist]
        cur_buy = last.get("buy_count", 0)
        cur_sell = last.get("sell_count", 0)
        buy_pct = _percentile_rank(cur_buy, buy_counts[:-1]) if len(buy_counts) > 1 else None
        sell_pct = _percentile_rank(cur_sell, sell_counts[:-1]) if len(sell_counts) > 1 else None

        trend = self._get_trend(timeframe)

        return {
            f"imbalance_buy_count_{timeframe}": cur_buy,
            f"imbalance_sell_count_{timeframe}": cur_sell,
            f"imbalance_buy_percentile_{timeframe}": round(buy_pct, 1) if buy_pct is not None else None,
            f"imbalance_sell_percentile_{timeframe}": round(sell_pct, 1) if sell_pct is not None else None,
            f"imbalance_buy_zones_{timeframe}": last.get("buy_zones", []),
            f"imbalance_sell_zones_{timeframe}": last.get("sell_zones", []),
            f"imbalance_stacked_buy_{timeframe}": last.get("stacked_buy", False),
            f"imbalance_stacked_sell_{timeframe}": last.get("stacked_sell", False),
            f"imbalance_stacked_buy_count_{timeframe}": last.get("stacked_buy_count", 0),
            f"imbalance_stacked_sell_count_{timeframe}": last.get("stacked_sell_count", 0),
            f"imbalance_stacked_buy_zone_{timeframe}": last.get("stacked_buy_zone"),
            f"imbalance_stacked_sell_zone_{timeframe}": last.get("stacked_sell_zone"),
            f"imbalance_dominant_{timeframe}": last.get("dominant", "NEUTRAL"),
            f"imbalance_diagonal_buy_{timeframe}": last.get("diagonal_buy", 0),
            f"imbalance_diagonal_sell_{timeframe}": last.get("diagonal_sell", 0),
            f"imbalance_trend_{timeframe}": trend,
        }
