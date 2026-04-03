"""FootprintCalculator — Volume Profile por periodo (footprint de cada barra)."""
from __future__ import annotations
import logging
import math
from collections import defaultdict, deque
from datetime import datetime

from backend.config import TIMEFRAMES

logger = logging.getLogger(__name__)

TICK_SIZE = 10.0  # $10 bins


class NakedVPOCTracker:
    """Rastrea VPOCs no visitados (naked) por timeframe.

    Un VPOC naked es un nivel de alto volumen que el precio no ha vuelto
    a tocar desde que se formó. Son zonas gravitacionales — el precio tiende
    a regresar a ellas.
    """

    # Tolerancia por TF para marcar un VPOC como visitado.
    # TFs cortos usan tolerancia estrecha (1 bin de $10 en 5m) para evitar
    # que un roce de scalping cancele VPOCs de TF largo que el AI Module necesita.
    _TOLERANCE_BY_TF: dict[str, float] = {
        "5m":  0.0001,   # 0.01% → ~$9 en $90k (≈1 bin)
        "15m": 0.0003,   # 0.03% → ~$27 en $90k (≈3 bins)
        "1h":  0.0003,   # 0.03% → ~$27 en $90k
        "4h":  0.0005,   # 0.05% → ~$45 en $90k
        "1D":  0.0005,   # 0.05% → ~$45 en $90k
    }

    def __init__(self, max_history: int = 50, touch_tolerance_pct: float = 0.05) -> None:
        self.max_history = max_history
        self.touch_tolerance = touch_tolerance_pct / 100  # fallback si TF no está en _TOLERANCE_BY_TF
        self._vpocs: dict[str, list] = {tf: [] for tf in TIMEFRAMES}

    def _get_tolerance(self, timeframe: str) -> float:
        return self._TOLERANCE_BY_TF.get(timeframe, self.touch_tolerance)

    def add_vpoc(
        self,
        timeframe: str,
        vpoc_price: float,
        vpoc_volume: float,
        bar_close_time: datetime,
    ) -> None:
        """Registra el VPOC de una barra recién cerrada."""
        if timeframe not in self._vpocs:
            return
        # No duplicar si ya existe uno muy cercano naked (usa tolerancia del TF)
        tol = self._get_tolerance(timeframe)
        for existing in self._vpocs[timeframe]:
            if not existing["visited"]:
                if abs(existing["price"] - vpoc_price) / vpoc_price < tol:
                    return
        self._vpocs[timeframe].append({
            "price": vpoc_price,
            "volume": vpoc_volume,
            "bar_close_time": bar_close_time,
            "timeframe": timeframe,
            "visited": False,
            "visited_at": None,
            "bars_ago": 0,
        })
        # Gestionar límite: priorizar eliminar los más antiguos visitados
        naked = [v for v in self._vpocs[timeframe] if not v["visited"]]
        visited = [v for v in self._vpocs[timeframe] if v["visited"]]
        if len(naked) > self.max_history:
            naked = naked[-self.max_history:]
        self._vpocs[timeframe] = naked + visited[-10:]

    def check_price(self, current_price: float, timeframe: str | None = None) -> list[dict]:
        """Verifica si el precio actual toca algún VPOC naked.

        Cada TF usa su propia tolerancia — evita que un toque de scalping en 5m
        cancele un VPOC de 1D que el AI Module necesita para contexto macro.
        Si se pasa timeframe, solo evalúa ese TF.

        Retorna lista de VPOCs recién visitados.
        """
        newly_visited = []
        tfs = [timeframe] if timeframe else list(self._vpocs.keys())
        for tf in tfs:
            tol = self._get_tolerance(tf)
            for vpoc in self._vpocs.get(tf, []):
                if vpoc["visited"]:
                    continue
                if abs(vpoc["price"] - current_price) / vpoc["price"] <= tol:
                    vpoc["visited"] = True
                    vpoc["visited_at"] = datetime.utcnow()
                    newly_visited.append(vpoc.copy())
        return newly_visited

    def increment_bars(self, timeframe: str) -> None:
        """Incrementa bars_ago para todos los VPOCs naked del timeframe."""
        for vpoc in self._vpocs.get(timeframe, []):
            if not vpoc["visited"]:
                vpoc["bars_ago"] += 1

    def get_naked_vpocs(
        self,
        timeframe: str | None = None,
        max_distance_pct: float = 5.0,
        current_price: float = 0.0,
    ) -> list[dict]:
        """Retorna VPOCs naked, opcionalmente filtrados por TF y distancia."""
        results = []
        tfs = [timeframe] if timeframe else list(TIMEFRAMES.keys())
        for tf in tfs:
            for vpoc in self._vpocs.get(tf, []):
                if vpoc["visited"]:
                    continue
                item = vpoc.copy()
                if current_price > 0:
                    distance_pct = (vpoc["price"] - current_price) / current_price * 100
                    item["distance_pct"] = round(distance_pct, 4)
                    item["direction"] = "ABOVE" if distance_pct > 0 else "BELOW"
                    if max_distance_pct and abs(distance_pct) > max_distance_pct:
                        continue
                results.append(item)
        if current_price > 0:
            results.sort(key=lambda x: abs(x.get("distance_pct", 999)))
        return results

    def get_summary(self, current_price: float) -> dict:
        """Resumen de naked VPOCs dentro del 3% del precio, por timeframe."""
        summary = {}
        for tf in TIMEFRAMES:
            naked = self.get_naked_vpocs(tf, max_distance_pct=3.0, current_price=current_price)
            above = [v for v in naked if v.get("direction") == "ABOVE"]
            below = [v for v in naked if v.get("direction") == "BELOW"]
            summary[tf] = {
                "count_above": len(above),
                "count_below": len(below),
                "nearest_above": above[0] if above else None,
                "nearest_below": below[0] if below else None,
            }
        return summary


class FootprintCalculator:
    """Construye el footprint (volume profile) por cada barra/periodo."""

    def __init__(self):
        # Footprint del periodo actual: {tf: {price_level: {buy, sell, count}}}
        self._current: dict[str, dict] = {tf: defaultdict(lambda: {"buy_vol": 0.0, "sell_vol": 0.0, "trade_count": 0}) for tf in TIMEFRAMES}
        # Historial de footprints cerrados
        self._history: dict[str, deque] = {tf: deque(maxlen=20) for tf in TIMEFRAMES}
        # Naked VPOC tracker
        self.naked_vpoc_tracker = NakedVPOCTracker(max_history=50, touch_tolerance_pct=0.05)
        self._check_counter: int = 0

    def _price_level(self, price: float) -> float:
        return math.floor(price / TICK_SIZE) * TICK_SIZE

    def add_trade(self, trade: dict) -> None:
        level = self._price_level(trade["price"])
        qty = trade["quantity"]
        for tf in TIMEFRAMES:
            slot = self._current[tf][level]
            if not trade["is_buyer_maker"]:
                slot["buy_vol"] += qty
            else:
                slot["sell_vol"] += qty
            slot["trade_count"] += 1

        # Verificar si el precio toca algún VPOC naked (throttled: cada 10 trades)
        self._check_counter += 1
        if self._check_counter >= 10:
            self._check_counter = 0
            newly_visited = self.naked_vpoc_tracker.check_price(trade["price"])
            for vpoc in newly_visited:
                logger.info("VPOC visitado: %s $%.0f", vpoc["timeframe"], vpoc["price"])

    def close_period(self, timeframe: str, period_start: float) -> dict:
        fp = dict(self._current[timeframe])
        result = self._analyze(fp, period_start)
        self._history[timeframe].append(result)
        self._current[timeframe] = defaultdict(lambda: {"buy_vol": 0.0, "sell_vol": 0.0, "trade_count": 0})

        # Registrar el VPOC cerrado en el tracker
        vpoc_price = result.get("vpoc", 0.0)
        if vpoc_price > 0:
            vpoc_volume = 0.0
            for p in result.get("profile", []):
                if p["price"] == vpoc_price:
                    vpoc_volume = p["total_vol"]
                    break
            self.naked_vpoc_tracker.add_vpoc(
                timeframe=timeframe,
                vpoc_price=vpoc_price,
                vpoc_volume=vpoc_volume,
                bar_close_time=datetime.utcnow(),
            )
            self.naked_vpoc_tracker.increment_bars(timeframe)

        return result

    def _analyze(self, fp: dict, period_start: float) -> dict:
        if not fp:
            return {"timestamp": period_start, "vpoc": 0.0, "vah": 0.0, "val": 0.0, "profile": [], "single_prints": [], "poc_delta": 0.0, "high_vol_nodes": [], "low_vol_nodes": []}

        # Construir perfil
        profile = [
            {
                "price": level,
                "buy_vol": data["buy_vol"],
                "sell_vol": data["sell_vol"],
                "total_vol": data["buy_vol"] + data["sell_vol"],
                "trade_count": data["trade_count"],
            }
            for level, data in fp.items()
        ]
        profile.sort(key=lambda x: x["price"])

        total_vol = sum(p["total_vol"] for p in profile)
        if total_vol == 0:
            return {"timestamp": period_start, "vpoc": 0.0, "vah": 0.0, "val": 0.0, "profile": profile, "single_prints": [], "poc_delta": 0.0, "high_vol_nodes": [], "low_vol_nodes": []}

        # VPOC: nivel con más volumen
        vpoc_entry = max(profile, key=lambda x: x["total_vol"])
        vpoc = vpoc_entry["price"]
        poc_delta = vpoc_entry["buy_vol"] - vpoc_entry["sell_vol"]

        # Value Area (70%)
        target = total_vol * 0.70
        va_vol = vpoc_entry["total_vol"]
        vpoc_idx = profile.index(vpoc_entry)
        lo, hi = vpoc_idx, vpoc_idx

        while va_vol < target and (lo > 0 or hi < len(profile) - 1):
            down_vol = profile[lo-1]["total_vol"] if lo > 0 else 0
            up_vol = profile[hi+1]["total_vol"] if hi < len(profile)-1 else 0
            if down_vol >= up_vol and lo > 0:
                lo -= 1
                va_vol += down_vol
            elif hi < len(profile) - 1:
                hi += 1
                va_vol += up_vol
            else:
                lo -= 1
                va_vol += down_vol

        val = profile[lo]["price"]
        vah = profile[hi]["price"]

        # Single prints: gaps en el perfil
        all_prices = sorted(fp.keys())
        single_prints = []
        for i in range(1, len(all_prices)):
            if all_prices[i] - all_prices[i-1] > TICK_SIZE * 1.5:
                single_prints.append({"from": all_prices[i-1], "to": all_prices[i]})

        # High/low volume nodes
        avg_vol = total_vol / len(profile)
        high_vol_nodes = [p["price"] for p in profile if p["total_vol"] > avg_vol * 2]
        low_vol_nodes = [p["price"] for p in profile if p["total_vol"] < avg_vol * 0.5 and p["total_vol"] > 0]

        return {
            "timestamp": period_start,
            "vpoc": vpoc,
            "vah": vah,
            "val": val,
            "profile": profile,
            "single_prints": single_prints,
            "poc_delta": poc_delta,
            "high_vol_nodes": high_vol_nodes[:10],
            "low_vol_nodes": low_vol_nodes[:10],
        }

    def get_current_vpoc(self, timeframe: str) -> dict:
        """VPOC de la barra en curso (footprint vivo, sin cerrar).

        Requiere al menos 5 bins activos — mismo guard que imbalance.get_current_indicators().
        Con menos bins el VPOC no es representativo (barra demasiado joven).
        """
        fp = dict(self._current[timeframe])
        if len(fp) < 5:
            return {}

        vpoc_entry = max(fp.items(), key=lambda x: x[1]["buy_vol"] + x[1]["sell_vol"])
        vpoc_price = vpoc_entry[0]
        vpoc_data = vpoc_entry[1]
        poc_delta = vpoc_data["buy_vol"] - vpoc_data["sell_vol"]

        return {
            f"footprint_vpoc_live_{timeframe}": vpoc_price,
            f"footprint_poc_delta_live_{timeframe}": poc_delta,
        }

    def get_all_indicators(self, timeframe: str) -> dict:
        hist = list(self._history[timeframe])
        last = hist[-1] if hist else {}
        return {
            f"footprint_vpoc_{timeframe}": last.get("vpoc", 0.0),
            f"footprint_vah_{timeframe}": last.get("vah", 0.0),
            f"footprint_val_{timeframe}": last.get("val", 0.0),
            f"footprint_profile_{timeframe}": last.get("profile", []),
            f"footprint_single_prints_{timeframe}": last.get("single_prints", []),
            f"footprint_poc_delta_{timeframe}": last.get("poc_delta", 0.0),
            f"footprint_high_vol_nodes_{timeframe}": last.get("high_vol_nodes", []),
            f"footprint_low_vol_nodes_{timeframe}": last.get("low_vol_nodes", []),
        }
