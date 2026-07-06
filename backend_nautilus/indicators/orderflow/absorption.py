"""AbsorptionDetector — Detecta absorción agresiva (precio no se mueve con delta fuerte)."""
from __future__ import annotations
from collections import deque

# Local constants (drop backend.config dependency for Nautilus isolation)
TIMEFRAMES: dict[str, int] = {
    "5m":  300,
    "15m": 900,
    "1h":  3600,
    "4h":  14400,
    "1D":  86400,
}


# Retención del buffer de historial por TF (deque maxlen).
# OJO: NO es la ventana del percentil. El percentil rank y avg_abs_delta se
# computan SIEMPRE sobre las últimas 20 barras (`hist[-20:]`), independiente del
# TF. Cambiar estos valores solo altera cuántas barras retiene el historial (para
# cluster/streak/count), no la sensibilidad del percentil de absorción.
ABSORPTION_LOOKBACK = {"5m": 96, "15m": 64, "1h": 24, "4h": 42, "1D": 30}

# Percentil mínimo del |delta| para considerar absorción significativa.
# Rank-based: robusto contra outliers y adaptativo a cualquier régimen de volatilidad.
# No asume distribución normal — funciona igual en mercados quietos, normales o extremos.
ABSORPTION_PERCENTILE_MIN = 75    # top 25% → señal de absorción básica
ABSORPTION_PERCENTILE_STRONG = 90 # top 10% → señal fuerte

# Tolerancia máxima de cambio de precio por TF (absorción = precio NO se mueve mucho).
# Calibrado contra movimiento promedio real de BTCUSDT por timeframe:
#   5m  → avg |price_change| ≈ 0.04%  → tolerancia 2× = 0.08%
#   15m → avg |price_change| ≈ 0.08%  → tolerancia 1.5× = 0.12%
#   1h  → avg |price_change| ≈ 0.18%  → tolerancia 1× = 0.20%
#   4h  → avg |price_change| ≈ 0.45%  → tolerancia ~1× = 0.40%
#   1D  → avg |price_change| ≈ 1.20%  → tolerancia 0.7× = 0.80%
ABSORPTION_MAX_PRICE_PCT = {
    "5m":  0.08,
    "15m": 0.12,
    "1h":  0.20,
    "4h":  0.40,
    "1D":  0.80,
}

# Lookback para cluster detection — proporcional al horizonte del TF
ABSORPTION_CLUSTER_LOOKBACK = {"5m": 5, "15m": 5, "1h": 3, "4h": 3, "1D": 3}


def _percentile_rank(value: float, history: list[float]) -> float:
    """Calcula el percentil rank de un valor en una lista (0-100).

    Rank-based: cuenta cuántos valores del historial son menores al actual.
    Robusto contra outliers — un spike extremo no infla el stddev como en Z-score.
    Adaptativo a cualquier régimen: funciona igual en volatilidad alta o baja.
    """
    if not history:
        return 0.0
    count_below = sum(1 for h in history if h < value)
    return count_below / len(history) * 100.0


class AbsorptionDetector:
    """Detecta absorción compradora y vendedora."""

    def __init__(self):
        # Buffer del periodo actual: {tf: {buy_vol, sell_vol, open_price, current_price}}
        self._current: dict[str, dict] = {}
        for tf in TIMEFRAMES:
            self._current[tf] = {"buy_vol": 0.0, "sell_vol": 0.0, "open": 0.0, "close": 0.0, "initialized": False}
        # Historial de barras con maxlen unificado por TF
        self._history: dict[str, deque] = {
            tf: deque(maxlen=ABSORPTION_LOOKBACK[tf]) for tf in TIMEFRAMES
        }

    def add_trade(self, trade: dict) -> None:
        qty = trade["quantity"]
        price = trade["price"]
        for tf in TIMEFRAMES:
            buf = self._current[tf]
            if not buf["initialized"]:
                buf["open"] = price
                buf["initialized"] = True
            buf["close"] = price
            if not trade["is_buyer_maker"]:
                buf["buy_vol"] += qty
            else:
                buf["sell_vol"] += qty

    def close_period(self, timeframe: str) -> dict:
        buf = self._current[timeframe]
        buy = buf["buy_vol"]
        sell = buf["sell_vol"]
        total = buy + sell
        delta = buy - sell
        open_p = buf["open"]
        close_p = buf["close"]
        price_change = close_p - open_p if open_p > 0 else 0.0
        price_change_pct = price_change / open_p * 100 if open_p > 0 else 0.0

        hist = list(self._history[timeframe])

        # Guard: con menos de 5 barras el percentil es inestable
        if len(hist) < 5:
            bar = {
                "delta": delta, "buy_vol": buy, "sell_vol": sell, "total_vol": total,
                "price_change_pct": price_change_pct,
                "percentile": None, "avg_abs_delta": None,
                "absorption_buy": False, "absorption_sell": False,
            }
            self._history[timeframe].append(bar)
            self._current[timeframe] = {"buy_vol": 0.0, "sell_vol": 0.0, "open": 0.0, "close": 0.0, "initialized": False}
            return bar

        # Percentil rank del delta actual vs historial (adaptativo a cualquier volatilidad)
        abs_deltas = [abs(b["delta"]) for b in hist[-20:]]
        avg_abs_delta = sum(abs_deltas) / len(abs_deltas) if abs_deltas else 0.0
        abs_delta = abs(delta)
        percentile = _percentile_rank(abs_delta, abs_deltas)

        # Tolerancia de precio por timeframe
        max_price_pct = ABSORPTION_MAX_PRICE_PCT.get(timeframe, 0.20)

        # Absorción: delta en cuartil superior (≥P75) + precio se mantiene FLAT
        # (banda simétrica: |price_change_pct| <= max_price_pct).
        absorption_sell = (
            percentile >= ABSORPTION_PERCENTILE_MIN
            and delta > 0
            and abs(price_change_pct) <= max_price_pct
            and total > 0
        )
        absorption_buy = (
            percentile >= ABSORPTION_PERCENTILE_MIN
            and delta < 0
            and abs(price_change_pct) <= max_price_pct
            and total > 0
        )

        bar = {
            "delta": delta,
            "buy_vol": buy,
            "sell_vol": sell,
            "total_vol": total,
            "price_change_pct": price_change_pct,
            "percentile": round(percentile, 1),
            "avg_abs_delta": round(avg_abs_delta, 2),
            "absorption_buy": absorption_buy,
            "absorption_sell": absorption_sell,
        }
        self._history[timeframe].append(bar)
        self._current[timeframe] = {"buy_vol": 0.0, "sell_vol": 0.0, "open": 0.0, "close": 0.0, "initialized": False}
        return bar

    def detect_cluster(self, timeframe: str) -> dict:
        """Detecta cluster de absorción: ≥2 barras CONSECUTIVAS de absorción.

        Mejoras v2:
        - Exige barras consecutivas (no cualquier par en el lookback)
        - Lookback proporcional al TF
        - Strength = percentil promedio del cluster
        """
        lookback = ABSORPTION_CLUSTER_LOOKBACK.get(timeframe, 5)
        hist = list(self._history[timeframe])[-lookback:]

        # Contar rachas consecutivas de absorción (desde la barra más reciente)
        buy_streak = 0
        sell_streak = 0
        for bar in reversed(hist):
            if bar.get("absorption_buy"):
                buy_streak += 1
            else:
                break
        for bar in reversed(hist):
            if bar.get("absorption_sell"):
                sell_streak += 1
            else:
                break

        # Conteo total en el lookback (para referencia)
        buy_count = sum(1 for b in hist if b.get("absorption_buy"))
        sell_count = sum(1 for b in hist if b.get("absorption_sell"))

        # Cluster = racha consecutiva ≥ 2
        buy_cluster = buy_streak >= 2
        sell_cluster = sell_streak >= 2

        # Strength = percentil promedio de las barras del cluster consecutivo
        buy_bars_consecutive = [b for b in list(reversed(hist))[:buy_streak] if b.get("absorption_buy")]
        sell_bars_consecutive = [b for b in list(reversed(hist))[:sell_streak] if b.get("absorption_sell")]

        # Strength = percentil promedio de las barras del cluster. Filtramos por
        # `is not None` (no por truthiness): una barra con percentil 0.0 es un
        # valor legítimo, no ausencia de dato. En la práctica las barras de
        # absorción siempre tienen percentil >= 75 (requisito de absorción), así
        # que este guard es defensivo — evita que un cambio futuro del umbral
        # deje caer silenciosamente una barra P0 del promedio.
        buy_strength = 0.0
        sell_strength = 0.0
        if buy_bars_consecutive:
            pcts = [b.get("percentile") for b in buy_bars_consecutive if b.get("percentile") is not None]
            buy_strength = sum(pcts) / len(pcts) if pcts else 0.0
        if sell_bars_consecutive:
            pcts = [b.get("percentile") for b in sell_bars_consecutive if b.get("percentile") is not None]
            sell_strength = sum(pcts) / len(pcts) if pcts else 0.0

        return {
            "buy_cluster": buy_cluster,
            "sell_cluster": sell_cluster,
            "buy_streak": buy_streak,
            "sell_streak": sell_streak,
            "buy_count": buy_count,
            "sell_count": sell_count,
            "buy_strength": round(buy_strength, 1),
            "sell_strength": round(sell_strength, 1),
        }

    def get_current_absorption(self, timeframe: str) -> dict:
        """Absorción de la barra en curso (sin cerrar).

        Requiere al menos 5 barras en historial para que el percentil sea confiable.
        Si no hay historial suficiente, devuelve {}.
        """
        hist = list(self._history[timeframe])
        if len(hist) < 5:
            return {}

        buf = self._current[timeframe]
        if not buf["initialized"] or (buf["buy_vol"] + buf["sell_vol"]) == 0:
            return {}

        buy = buf["buy_vol"]
        sell = buf["sell_vol"]
        total = buy + sell
        delta = buy - sell
        open_p = buf["open"]
        close_p = buf["close"]
        price_change_pct = (close_p - open_p) / open_p * 100 if open_p > 0 else 0.0

        abs_deltas = [abs(b["delta"]) for b in hist[-20:]]
        abs_delta = abs(delta)
        percentile = _percentile_rank(abs_delta, abs_deltas)
        max_price_pct = ABSORPTION_MAX_PRICE_PCT.get(timeframe, 0.20)

        return {
            f"absorption_buy_live_{timeframe}": (
                percentile >= ABSORPTION_PERCENTILE_MIN
                and delta < 0
                and abs(price_change_pct) <= max_price_pct
                and total > 0
            ),
            f"absorption_sell_live_{timeframe}": (
                percentile >= ABSORPTION_PERCENTILE_MIN
                and delta > 0
                and abs(price_change_pct) <= max_price_pct
                and total > 0
            ),
        }

    def get_all_indicators(self, timeframe: str) -> dict:
        hist = list(self._history[timeframe])
        last = hist[-1] if hist else {}
        cluster = self.detect_cluster(timeframe)
        any_active = cluster["buy_cluster"] or cluster["sell_cluster"]
        return {
            f"absorption_buy_{timeframe}": last.get("absorption_buy", False),
            f"absorption_sell_{timeframe}": last.get("absorption_sell", False),
            f"absorption_percentile_{timeframe}": last.get("percentile", None),
            f"absorption_avg_delta_{timeframe}": last.get("avg_abs_delta", None),
            f"absorption_buy_cluster_{timeframe}": cluster["buy_cluster"],
            f"absorption_sell_cluster_{timeframe}": cluster["sell_cluster"],
            f"absorption_buy_streak_{timeframe}": cluster.get("buy_streak", 0),
            f"absorption_sell_streak_{timeframe}": cluster.get("sell_streak", 0),
            f"absorption_buy_count_{timeframe}": cluster["buy_count"],
            f"absorption_sell_count_{timeframe}": cluster["sell_count"],
            f"absorption_buy_strength_{timeframe}": cluster["buy_strength"],
            f"absorption_sell_strength_{timeframe}": cluster["sell_strength"],
            f"absorption_active_{timeframe}": any_active,
        }

    def seed_from_klines(self, timeframe: str, klines: list[dict]) -> None:
        """Pre-carga historial de absorción desde klines REST de Binance.

        Klines format esperado:
            - "taker_buy_base_vol": volumen comprador
            - "volume": volumen total
            - "open": precio apertura
            - "close": precio cierre

        Calcula percentil y detecta absorción en cada barra usando las barras
        anteriores como contexto — igual que close_period en vivo.
        """
        max_price_pct = ABSORPTION_MAX_PRICE_PCT.get(timeframe, 0.20)

        for k in klines:
            try:
                vol_total = float(k.get("volume", 0.0))
                buy_vol = float(k.get("taker_buy_base_vol", 0.0))
                sell_vol = max(0.0, vol_total - buy_vol)
                delta = buy_vol - sell_vol

                open_p = float(k.get("open", 0.0))
                close_p = float(k.get("close", 0.0))
                price_change_pct = ((close_p - open_p) / open_p * 100) if open_p > 0 else 0.0

                hist = list(self._history[timeframe])
                abs_delta = abs(delta)
                percentile = None
                avg_abs_delta = None
                absorption_buy = False
                absorption_sell = False

                if len(hist) >= 5:
                    abs_deltas = [abs(b["delta"]) for b in hist[-20:]]
                    avg_abs_delta = sum(abs_deltas) / len(abs_deltas) if abs_deltas else 0.0
                    percentile = _percentile_rank(abs_delta, abs_deltas)

                    absorption_sell = (
                        percentile >= ABSORPTION_PERCENTILE_MIN
                        and delta > 0
                        and abs(price_change_pct) <= max_price_pct
                        and vol_total > 0
                    )
                    absorption_buy = (
                        percentile >= ABSORPTION_PERCENTILE_MIN
                        and delta < 0
                        and abs(price_change_pct) <= max_price_pct
                        and vol_total > 0
                    )

                bar = {
                    "delta": delta,
                    "buy_vol": buy_vol,
                    "sell_vol": sell_vol,
                    "total_vol": vol_total,
                    "price_change_pct": price_change_pct,
                    "percentile": round(percentile, 1) if percentile is not None else None,
                    "avg_abs_delta": round(avg_abs_delta, 2) if avg_abs_delta is not None else None,
                    "absorption_buy": absorption_buy,
                    "absorption_sell": absorption_sell,
                }
                self._history[timeframe].append(bar)
            except (ValueError, TypeError):
                continue
