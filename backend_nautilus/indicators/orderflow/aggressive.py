"""AggressiveOrderTracker — Tracking mejorado de órdenes agresivas whale/large."""
from __future__ import annotations
import bisect
import logging
import time  # noqa: F401 — referenced by wall-clock-leak parity tests via monkeypatch
from collections import deque

from backend_nautilus.indicators.errors import MissingSimTimeError

logger = logging.getLogger(__name__)

WHALE_THRESHOLD = 0.1   # BTC — orden whale
LARGE_THRESHOLD = 0.01  # BTC — orden large (mínimo para trackear)
BURST_WINDOW = 60.0     # segundos — ventana de detección de burst
BURST_MIN_COUNT = 5     # mínimo whales en la misma dirección para burst

# Techo de memoria fail-safe del `_burst_window`. NO es el bound real: el cutoff
# temporal de 60s (BURST_WINDOW) en add_trade poda ANTES de cada append (prune
# entonces append — nunca al revés, ver add_trade) y limita el deque al
# contenido real de la ventana. maxlen solo protege contra un feed con
# timestamps estancados (que dejaría al cutoff sin podar). Derivación: peor caso
# ~1.000 órdenes agresivas (≥ LARGE_THRESHOLD) por segundo en un flash event ×
# 60s de ventana = 60.000; ×2 de margen = 120.000. A diferencia de las ventanas
# de liquidations.py (throttle de Binance a 1 evento/s, cap exacto) y de las de
# sweep (debounce de 1000ms, cap exacto), este cap es una HEURÍSTICA — asume
# ≤~1.000 órdenes ≥0.01 BTC/s sostenidas durante 60s. No está garantizado por
# ningún rate-limit del exchange; un flash event más extremo que ese supuesto
# SÍ podría truncar dentro de la ventana. (El cap viejo de 2.000 = 33/s SÍ podía
# truncar whales dentro de los 60s bajo carga normal y silenciar bursts — ese
# era un bug de correctitud confirmado, distinto de este supuesto heurístico.)
BURST_WINDOW_MAXLEN = 120_000

# Historial de snapshots de ventanas rolling — mismo mapa unificado que Delta/CVD/Absorption
# Cada snapshot = conteo de whale+large en esa ventana en ese momento
SNAPSHOT_HISTORY = {
    "5m":  96,   # ≈ 8 horas de sesión completa
    "15m": 64,   # ≈ 16 horas de día completo
    "1h":  24,   # ≈ 1 día operativo
}

# Umbrales de percentil para clasificar la actividad actual
PERCENTILE_EXTREME = 95  # top 5%  — evento excepcional
PERCENTILE_HIGH    = 80  # top 20% — actividad institucional elevada
PERCENTILE_ABOVE   = 60  # top 40% — por encima del promedio
PERCENTILE_NORMAL  = 40  # rango normal
# < 40 → LOW — mercado en calma

# PASS 2 fix: finite pure-side sentinel for `aggressive_whale_ratio`, mirroring
# imbalance.py's PURE_SIDE_RATIO. `buy/sell if sell>0 else 0.0` collapsed an
# all-BUY whale tape (sell_vol==0, buy_vol>0 — the strongest possible bullish
# read) onto the exact same 0.0 as genuine "no whale activity at all"
# (buy_vol==0 and sell_vol==0), making the two indistinguishable to any
# consumer. Must be FINITE (JSON-safe — float("inf") breaks FastAPI's strict
# allow_nan=False serialization) and large enough to be unambiguous against
# any realistic two-sided ratio.
WHALE_PURE_SIDE_RATIO = 1000.0


def _percentile_rank(value: float, history: list[float]) -> float:
    """Percentil rank-based (0-100). Robusto contra outliers."""
    if not history:
        return 0.0
    count_below = sum(1 for h in history if h < value)
    return count_below / len(history) * 100.0


def _classify_percentile(pct: float) -> str:
    """Clasifica un percentil en categoría de actividad."""
    if pct >= PERCENTILE_EXTREME:
        return "EXTREME"
    if pct >= PERCENTILE_HIGH:
        return "HIGH"
    if pct >= PERCENTILE_ABOVE:
        return "ABOVE_AVG"
    if pct >= PERCENTILE_NORMAL:
        return "NORMAL"
    return "LOW"


class AggressiveOrderTracker:
    """Tracking de órdenes agresivas whale (≥0.1 BTC) y large (≥0.01 BTC).

    Incluye análisis estadístico de percentiles sobre historial de ventanas
    rolling para determinar si la actividad actual es inusual o normal.
    """

    def __init__(self):
        self._orders: deque = deque(maxlen=5000)
        self._recent: deque = deque(maxlen=100)
        self._burst_window: deque = deque(maxlen=BURST_WINDOW_MAXLEN)  # bound real = cutoff 60s; ver BURST_WINDOW_MAXLEN

        # ── Buckets pre-categorizados por (category, side) ───────────────────
        # Optimización para get_all_indicators / _get_rolling_raw, que antes
        # filtraban _orders por categoría/side en cada llamada (~10 list comps
        # x 5000 items por publish). Manteniendo buckets en add_trade, las
        # consultas iteran solo el bucket relevante. Como add_trade preserva
        # orden temporal, los buckets quedan ordenados por timestamp y las
        # ventanas rolling se resuelven iterando desde el final hasta cutoff
        # (saliendo temprano), en lugar de filtrar todo el deque.
        # Fidelity: cero cambio — los buckets contienen exactamente los mismos
        # objetos que _orders, solo particionados.
        self._whale_buy: deque = deque()
        self._whale_sell: deque = deque()
        self._large_buy: deque = deque()
        self._large_sell: deque = deque()
        # Running sums de quantity por bucket — evita iterar el bucket entero
        # en cada get_all_indicators. Mantenidos incrementalmente en add_trade
        # y _trim_old. Resultado matemáticamente idéntico al sum() recomputado.
        self._whale_buy_qty: float = 0.0
        self._whale_sell_qty: float = 0.0
        # Cache de _get_rolling_raw por (seconds, now_ts_floor). Se invalida
        # cuando add_trade cambia los buckets. Optimiza el caso común: en una
        # sola llamada a get_all_indicators, _get_rolling_raw se invoca hasta
        # 9 veces para los mismos (windows × seconds), todas con el mismo
        # now_ts. Sin cache son 9 cómputos; con cache es 3 (uno por ventana).
        self._rolling_cache: dict = {}
        # ── Ventanas rolling incrementales ───────────────────────────────────
        # Reemplazo del scan O(items_in_window) que hacía _count_and_sum_recent.
        # Por cada combinación (bucket, window_seconds) mantenemos un deque de
        # (ts_ms, qty) más un running count + sum. add_trade añade a las 3
        # ventanas (5m, 15m, 1h) en su bucket. La query expira lazy desde el
        # frente. Amortizado O(1) por query — cada item entra y sale una vez
        # por ventana. Resultado bit-idéntico al scan previo.
        self._win_seconds = (300, 900, 3600)
        bucket_keys = ("whale_buy", "whale_sell", "large_buy", "large_sell")
        self._win: dict[tuple, deque] = {
            (b, s): deque() for b in bucket_keys for s in self._win_seconds
        }
        self._win_count: dict[tuple, int] = {
            (b, s): 0 for b in bucket_keys for s in self._win_seconds
        }
        self._win_qty: dict[tuple, float] = {
            (b, s): 0.0 for b in bucket_keys for s in self._win_seconds
        }

        # Historial de snapshots de ventanas rolling para percentiles
        # Cada entrada: {whale_buy, whale_sell, large_buy, large_sell, whale_vol_buy, whale_vol_sell}
        self._snap_history: dict[str, deque] = {
            tf: deque(maxlen=bars) for tf, bars in SNAPSHOT_HISTORY.items()
        }

        # Cache de arrays sorted por (tf, campo) para percentile_rank con bisect.
        # Reconstruido en snapshot_rolling_window — barato porque pasa cada N min
        # sim. Antes get_percentile_stats hacía 8 list comps × 3 TFs × 126k calls
        # por día (~96M iteraciones), todo recomputable solo cuando hist cambia.
        # Con este cache, las 8 list comps suceden ~288 veces/día (por snap),
        # no 126k. Y _percentile_rank usa bisect O(log n) en vez de O(n).
        self._snap_sorted: dict[str, dict[str, list]] = {
            tf: {} for tf in SNAPSHOT_HISTORY
        }

        # Último snapshot guardado por ventana (para evitar duplicados)
        self._last_snap_ts: dict[str, float] = {tf: 0.0 for tf in SNAPSHOT_HISTORY}

        # One-shot (no wall-clock, no per-event spam) visibility flag: se activa
        # la primera vez que `_burst_window` llega a maxlen tras un append, para
        # que una truncación silenciosa del cap heurístico (ver BURST_WINDOW_MAXLEN)
        # nunca pase desapercibida. No afecta valores publicados.
        self._burst_window_maxlen_warned: bool = False

    @staticmethod
    def _trim_old(bucket: deque, max_keep: int = 5000) -> None:
        """Mantiene el bucket bajo un techo similar al deque principal."""
        while len(bucket) > max_keep:
            bucket.popleft()

    def _trim_whale_buy(self, max_keep: int = 5000) -> None:
        """Trim manteniendo running sum sincronizado."""
        while len(self._whale_buy) > max_keep:
            self._whale_buy_qty -= self._whale_buy.popleft()["quantity"]

    def _trim_whale_sell(self, max_keep: int = 5000) -> None:
        while len(self._whale_sell) > max_keep:
            self._whale_sell_qty -= self._whale_sell.popleft()["quantity"]

    @staticmethod
    def _count_and_sum_recent(bucket: deque, cutoff_ms: float) -> tuple[int, float]:
        """Cuenta items y suma quantity en bucket con timestamp >= cutoff_ms.

        Itera desde el final (más reciente) hacia atrás y corta apenas pasa el
        cutoff. Como add_trade preserva orden temporal, esto evita escanear
        items viejos cuando solo se quiere la ventana reciente.

        DEPRECATED: usar _window_stats que es O(1) amortizado. Se mantiene
        para tests y compatibilidad puntual.
        """
        count = 0
        qty_sum = 0.0
        for o in reversed(bucket):
            if o["timestamp"] < cutoff_ms:
                break
            count += 1
            qty_sum += o["quantity"]
        return count, qty_sum

    def _window_stats(
        self, bucket_key: str, window_seconds: int, cutoff_ms: float
    ) -> tuple[int, float]:
        """Devuelve (count, qty_sum) de la ventana rolling.

        Expira items con ts < cutoff_ms desde el frente del deque,
        actualizando los running counters incrementalmente. O(1) amortizado.
        """
        key = (bucket_key, window_seconds)
        dq = self._win[key]
        while dq and dq[0][0] < cutoff_ms:
            old_ts, old_qty = dq.popleft()
            self._win_count[key] -= 1
            self._win_qty[key] -= old_qty
        return self._win_count[key], self._win_qty[key]

    def add_trade(self, trade: dict) -> dict | None:
        qty = trade["quantity"]
        if qty < LARGE_THRESHOLD:
            return None

        category = "WHALE" if qty >= WHALE_THRESHOLD else "LARGE"
        side = "BUY" if not trade["is_buyer_maker"] else "SELL"

        order = {
            "timestamp": trade["timestamp"],
            "price": trade["price"],
            "quantity": qty,
            "side": side,
            "category": category,
            "value_usd": qty * trade["price"],
        }

        self._orders.append(order)
        self._recent.append(order)

        # Actualizar bucket por (category, side). El bucket recibe el MISMO
        # dict (no copia) — comparte identidad con _orders.
        if category == "WHALE":
            if side == "BUY":
                self._whale_buy.append(order)
                self._whale_buy_qty += qty
                self._trim_whale_buy()
                bucket_key = "whale_buy"
            else:
                self._whale_sell.append(order)
                self._whale_sell_qty += qty
                self._trim_whale_sell()
                bucket_key = "whale_sell"
        else:
            if side == "BUY":
                self._large_buy.append(order)
                self._trim_old(self._large_buy)
                bucket_key = "large_buy"
            else:
                self._large_sell.append(order)
                self._trim_old(self._large_sell)
                bucket_key = "large_sell"

        # Alimentar las 3 ventanas rolling incrementales para este bucket
        ts_ms = order["timestamp"]
        for ws in self._win_seconds:
            wk = (bucket_key, ws)
            self._win[wk].append((ts_ms, qty))
            self._win_count[wk] += 1
            self._win_qty[wk] += qty

        # Invalidar cache de rolling — los buckets cambiaron
        if self._rolling_cache:
            self._rolling_cache.clear()

        # Actualizar ventana deslizante para burst. Poda ANTES de append (no al
        # revés): con append-then-prune, al tocar maxlen el deque descarta el
        # item más viejo en el propio append, ANTES de que el cutoff temporal
        # pueda correr — silenciando eventos aún dentro de la ventana de 60s.
        # Podar primero con el cutoff derivado del evento nuevo produce el
        # mismo contenido que append-then-prune en todo caso donde maxlen no
        # evictúa (mismo cutoff, mismo orden temporal) y es estrictamente
        # correcto en el caso límite donde sí evictúa.
        now_ts = trade["timestamp"] / 1000  # a segundos
        cutoff = now_ts - BURST_WINDOW
        while self._burst_window and self._burst_window[0]["ts"] < cutoff:
            self._burst_window.popleft()
        self._burst_window.append({"ts": now_ts, "side": side, "category": category})
        if len(self._burst_window) == self._burst_window.maxlen:
            self._warn_burst_window_maxlen_once()

        return order

    def _warn_burst_window_maxlen_once(self) -> None:
        """One-shot WARNING the first time `_burst_window` hits maxlen.

        `BURST_WINDOW_MAXLEN` is a heuristic ceiling (see comment above), not a
        rate-limit-derived exact bound like liquidations.py/sweep. If it is
        ever actually reached, a genuinely-in-window event could be silently
        evicted — that must be observable, not silent. Emitted once per
        tracker lifetime (not per-event) so a sustained flash event doesn't
        spam the log; does not use wall-clock and does not affect published
        values.
        """
        if self._burst_window_maxlen_warned:
            return
        self._burst_window_maxlen_warned = True
        logger.warning(
            "AggressiveOrderTracker: _burst_window reached maxlen=%d — the "
            "heuristic cap (BURST_WINDOW_MAXLEN) was hit; events older than "
            "the newest %d may have been evicted before the 60s cutoff could "
            "prune them.",
            BURST_WINDOW_MAXLEN, BURST_WINDOW_MAXLEN,
        )

    def snapshot_rolling_window(self, window: str, now_ts_s: float | None = None) -> None:
        """Guarda un snapshot de la ventana rolling para el historial de percentiles.

        Debe llamarse al cierre de cada barra (on_period_close) con el TF correspondiente:
          - "5m"  → al cierre de cada vela de 5 minutos
          - "15m" → al cierre de cada vela de 15 minutos
          - "1h"  → al cierre de cada vela de 1 hora

        Args:
            window: "5m", "15m" o "1h"
            now_ts_s: timestamp actual en segundos
        """
        if window not in SNAPSHOT_HISTORY:
            return

        if now_ts_s is None:
            raise MissingSimTimeError(
                "AggressiveOrderTracker.snapshot_rolling_window() requiere "
                "now_ts_s (sim-time). El Actor siempre lo inyecta desde "
                "bar.ts_event — recibir None indica un wiring bug."
            )
        now_ts = now_ts_s
        # Evitar duplicados si se llama dos veces en el mismo período
        if now_ts - self._last_snap_ts[window] < 10:
            return

        snap = self._get_rolling_raw(
            seconds={"5m": 300, "15m": 900, "1h": 3600}[window],
            now_ts_s=now_ts,
        )
        self._snap_history[window].append({
            "ts": now_ts,
            "whale_buy": snap["whale_buy_count"],
            "whale_sell": snap["whale_sell_count"],
            "large_buy": snap["large_buy_count"],
            "large_sell": snap["large_sell_count"],
            "whale_vol_buy": snap["whale_buy_vol"],
            "whale_vol_sell": snap["whale_sell_vol"],
            "total_whale": snap["whale_buy_count"] + snap["whale_sell_count"],
            "total_large": snap["large_buy_count"] + snap["large_sell_count"],
        })
        self._last_snap_ts[window] = now_ts

        # Reconstruir arrays sorted del cache. Una sola pasada por hist, 8
        # listas, luego sort. ~96 items × constant = barato. Esto reemplaza
        # las 8 list comps por call que hacía get_percentile_stats.
        hist = self._snap_history[window]
        whale_buy_arr  = []
        whale_sell_arr = []
        large_buy_arr  = []
        large_sell_arr = []
        total_whale_arr = []
        total_large_arr = []
        vol_buy_arr    = []
        vol_sell_arr   = []
        for b in hist:
            whale_buy_arr.append(b["whale_buy"])
            whale_sell_arr.append(b["whale_sell"])
            large_buy_arr.append(b["large_buy"])
            large_sell_arr.append(b["large_sell"])
            total_whale_arr.append(b["total_whale"])
            total_large_arr.append(b["total_large"])
            vol_buy_arr.append(b["whale_vol_buy"])
            vol_sell_arr.append(b["whale_vol_sell"])
        whale_buy_arr.sort()
        whale_sell_arr.sort()
        large_buy_arr.sort()
        large_sell_arr.sort()
        total_whale_arr.sort()
        total_large_arr.sort()
        vol_buy_arr.sort()
        vol_sell_arr.sort()
        self._snap_sorted[window] = {
            "whale_buy": whale_buy_arr,
            "whale_sell": whale_sell_arr,
            "large_buy": large_buy_arr,
            "large_sell": large_sell_arr,
            "total_whale": total_whale_arr,
            "total_large": total_large_arr,
            "vol_buy": vol_buy_arr,
            "vol_sell": vol_sell_arr,
            "count": len(hist),
        }

    def detect_burst(self, now_ts_s: float | None = None) -> dict:
        """Detecta ≥5 whales en la misma dirección en <60s."""
        if now_ts_s is None:
            raise MissingSimTimeError(
                "AggressiveOrderTracker.detect_burst() requiere now_ts_s "
                "(sim-time). El Actor siempre lo inyecta — recibir None "
                "indica un wiring bug."
            )
        now_ts = now_ts_s
        cutoff = now_ts - BURST_WINDOW
        while self._burst_window and self._burst_window[0]["ts"] < cutoff:
            self._burst_window.popleft()

        window = list(self._burst_window)
        whales = [o for o in window if o["category"] == "WHALE"]
        buy_whales = [o for o in whales if o["side"] == "BUY"]
        sell_whales = [o for o in whales if o["side"] == "SELL"]

        if len(buy_whales) >= BURST_MIN_COUNT:
            return {"detected": True, "direction": "BUY"}
        if len(sell_whales) >= BURST_MIN_COUNT:
            return {"detected": True, "direction": "SELL"}
        return {"detected": False, "direction": None}

    def _get_rolling_raw(self, seconds: int, now_ts_s: float | None = None) -> dict:
        """Stats detalladas de órdenes en la última ventana de N segundos.

        Optimizado: en vez de filtrar el deque _orders entero por categoría/side
        (cuatro list comprehensions sobre hasta 5000 items), itera los 4 buckets
        pre-categorizados desde el final hacia atrás y corta apenas pasa cutoff.
        Resultado bit-idéntico al cálculo original.
        Cachea por (seconds, now_ts_floor): en una sola llamada a
        get_all_indicators, este método se invoca hasta 9 veces con los mismos
        params; el cache reduce a 3 (uno por window).
        """
        if now_ts_s is None:
            raise MissingSimTimeError(
                "AggressiveOrderTracker._get_rolling_raw() requiere now_ts_s "
                "(sim-time). El Actor siempre lo inyecta — recibir None "
                "indica un wiring bug."
            )
        now_ts = now_ts_s
        cache_key = (seconds, int(now_ts))
        cached = self._rolling_cache.get(cache_key)
        if cached is not None:
            return cached

        cutoff_ms = (now_ts - seconds) * 1000

        # Usar ventanas incrementales O(1) en vez de scan O(items_in_window).
        # _window_stats expira items con ts < cutoff_ms y devuelve count/sum
        # acumulados. Cada item entra y sale del deque exactamente una vez
        # por ventana — amortizado O(1) por query.
        wbc, wbv = self._window_stats("whale_buy",  seconds, cutoff_ms)
        wsc, wsv = self._window_stats("whale_sell", seconds, cutoff_ms)
        lbc, lbv = self._window_stats("large_buy",  seconds, cutoff_ms)
        lsc, lsv = self._window_stats("large_sell", seconds, cutoff_ms)

        result = {
            "whale_buy_count":  wbc,
            "whale_sell_count": wsc,
            "large_buy_count":  lbc,
            "large_sell_count": lsc,
            "whale_buy_vol":  round(wbv, 4),
            "whale_sell_vol": round(wsv, 4),
            "buy_count":  wbc + lbc,
            "sell_count": wsc + lsc,
            "buy_vol":  round(wbv + lbv, 4),
            "sell_vol": round(wsv + lsv, 4),
        }
        self._rolling_cache[cache_key] = result
        return result

    def _get_rolling(self, seconds: int, now_ts_s: float | None = None) -> dict:
        """Stats de órdenes en la última ventana de N segundos (formato legado)."""
        raw = self._get_rolling_raw(seconds, now_ts_s)
        return {
            "buy_count": raw["buy_count"],
            "sell_count": raw["sell_count"],
            "buy_vol": raw["buy_vol"],
            "sell_vol": raw["sell_vol"],
        }

    def get_percentile_stats(self, now_ts_s: float | None = None) -> dict:
        """Calcula percentiles de la actividad actual vs historial por ventana.

        Compara los conteos actuales (whale + large) de cada ventana rolling
        contra el historial de snapshots de esa misma ventana.

        Returns dict con métricas de percentil para 5m, 15m y 1h:
          - whale_buy_pct, whale_sell_pct: percentil del conteo actual de whales
          - large_buy_pct, large_sell_pct: percentil del conteo actual de larges
          - total_whale_pct: percentil de whales totales (buy+sell)
          - regime: clasificación de la actividad (EXTREME/HIGH/ABOVE_AVG/NORMAL/LOW)
          - dominant: dirección dominante si hay sesgo claro (BUY/SELL/NEUTRAL)
        """
        if now_ts_s is None:
            raise MissingSimTimeError(
                "AggressiveOrderTracker.get_percentile_stats() requiere "
                "now_ts_s (sim-time). El Actor siempre lo inyecta — recibir "
                "None indica un wiring bug."
            )
        now_ts = now_ts_s
        result = {}

        window_seconds = {"5m": 300, "15m": 900, "1h": 3600}

        for tf, seconds in window_seconds.items():
            sorted_arrays = self._snap_sorted.get(tf) or {}
            n_hist = sorted_arrays.get("count", 0)
            current = self._get_rolling_raw(seconds, now_ts_s=now_ts)

            if n_hist < 5:
                # Historial insuficiente — no calcular percentiles
                result[tf] = {
                    "whale_buy_pct": None,
                    "whale_sell_pct": None,
                    "large_buy_pct": None,
                    "large_sell_pct": None,
                    "total_whale_pct": None,
                    "total_large_pct": None,
                    "vol_buy_pct": None,
                    "vol_sell_pct": None,
                    "regime": None,
                    "dominant": "NEUTRAL",
                    "bars_history": n_hist,
                }
                continue

            # bisect_left(sorted, value) = count_below = misma semántica que
            # sum(1 for h in history if h < value). O(log n) vs O(n).
            n = n_hist
            whale_buy_pct  = bisect.bisect_left(sorted_arrays["whale_buy"],  current["whale_buy_count"])  / n * 100.0
            whale_sell_pct = bisect.bisect_left(sorted_arrays["whale_sell"], current["whale_sell_count"]) / n * 100.0
            large_buy_pct  = bisect.bisect_left(sorted_arrays["large_buy"],  current["large_buy_count"])  / n * 100.0
            large_sell_pct = bisect.bisect_left(sorted_arrays["large_sell"], current["large_sell_count"]) / n * 100.0
            total_whale_pct = bisect.bisect_left(
                sorted_arrays["total_whale"],
                current["whale_buy_count"] + current["whale_sell_count"],
            ) / n * 100.0
            total_large_pct = bisect.bisect_left(
                sorted_arrays["total_large"],
                current["large_buy_count"] + current["large_sell_count"],
            ) / n * 100.0
            vol_buy_pct  = bisect.bisect_left(sorted_arrays["vol_buy"],  current["whale_buy_vol"])  / n * 100.0
            vol_sell_pct = bisect.bisect_left(sorted_arrays["vol_sell"], current["whale_sell_vol"]) / n * 100.0

            # Régimen basado en el percentil total de whales (indicador principal)
            regime = _classify_percentile(total_whale_pct)

            # Dominant: sesgo direccional por volumen whale
            wbv = current["whale_buy_vol"]
            wsv = current["whale_sell_vol"]
            if wbv > wsv * 1.3:
                dominant = "BUY"
            elif wsv > wbv * 1.3:
                dominant = "SELL"
            else:
                dominant = "NEUTRAL"

            result[tf] = {
                "whale_buy_pct":   round(whale_buy_pct, 1),
                "whale_sell_pct":  round(whale_sell_pct, 1),
                "large_buy_pct":   round(large_buy_pct, 1),
                "large_sell_pct":  round(large_sell_pct, 1),
                "total_whale_pct": round(total_whale_pct, 1),
                "total_large_pct": round(total_large_pct, 1),
                "vol_buy_pct":     round(vol_buy_pct, 1),
                "vol_sell_pct":    round(vol_sell_pct, 1),
                "regime":          regime,
                "dominant":        dominant,
                "bars_history":    n_hist,
                # Valores actuales (para referencia en frontend)
                "whale_buy_now":   current["whale_buy_count"],
                "whale_sell_now":  current["whale_sell_count"],
                "whale_vol_buy":   current["whale_buy_vol"],
                "whale_vol_sell":  current["whale_sell_vol"],
            }

        return result

    def get_all_indicators(self, now_ts_s: float | None = None) -> dict:
        # Optimizado: usa los buckets pre-categorizados (whale_buy/sell,
        # large_buy/sell) en lugar de filtrar self._orders 4 veces.
        whale_buy_count  = len(self._whale_buy)
        whale_sell_count = len(self._whale_sell)
        large_buy_count  = len(self._large_buy)
        large_sell_count = len(self._large_sell)

        # Sumas de quantity sobre la cola entera (no rolling) — usadas para
        # whale_dominance y whale_ratio. Mantenidas como running sums en
        # add_trade/_trim_whale_*; antes era sum() sobre 5000 items por call.
        whale_buy_vol  = self._whale_buy_qty
        whale_sell_vol = self._whale_sell_qty
        if whale_buy_vol == 0 and whale_sell_vol == 0:
            # No whale activity at all → no data, not a ratio. Emitting 0.0
            # here (as before) collided with the genuine pure-sell case
            # (buy==0, sell>0 → buy/sell == 0.0), making "no whale activity"
            # indistinguishable from "100% whale selling". None means "no
            # data"; once this is None, 0.0 unambiguously means pure-sell
            # (buy==0, sell>0) and WHALE_PURE_SIDE_RATIO unambiguously means
            # pure-buy (sell==0, buy>0). Intentional divergence from the
            # legacy engine (backend/indicators/orderflow/aggressive.py,
            # in retiro) which still fabricates 0.0 for this case.
            whale_ratio = None
        elif whale_sell_vol > 0:
            whale_ratio = whale_buy_vol / whale_sell_vol
        else:
            # Pure-side: all whale volume is on the buy side. Finite sentinel
            # (PASS 2 fix), not the fabricated 0.0 that made this
            # indistinguishable from "no whale activity" — see
            # WHALE_PURE_SIDE_RATIO docstring above.
            whale_ratio = WHALE_PURE_SIDE_RATIO

        if whale_buy_vol > whale_sell_vol * 1.2:
            whale_dominance = "BUY"
        elif whale_sell_vol > whale_buy_vol * 1.2:
            whale_dominance = "SELL"
        else:
            whale_dominance = "NEUTRAL"

        burst = self.detect_burst(now_ts_s=now_ts_s)
        pct_stats = self.get_percentile_stats(now_ts_s=now_ts_s)

        return {
            "aggressive_whale_buy_count":    whale_buy_count,
            "aggressive_whale_sell_count":   whale_sell_count,
            "aggressive_whale_buy_volume":   whale_buy_vol,
            "aggressive_whale_sell_volume":  whale_sell_vol,
            "aggressive_large_buy_count":    large_buy_count,
            "aggressive_large_sell_count":   large_sell_count,
            "aggressive_whale_ratio":        whale_ratio,
            "aggressive_whale_dominance":    whale_dominance,
            "aggressive_burst_detected":     burst["detected"],
            "aggressive_burst_direction":    burst["direction"],
            "aggressive_recent_list":        list(self._recent),
            "aggressive_rolling_5m":         self._get_rolling(300,  now_ts_s=now_ts_s),
            "aggressive_rolling_15m":        self._get_rolling(900,  now_ts_s=now_ts_s),
            "aggressive_rolling_1h":         self._get_rolling(3600, now_ts_s=now_ts_s),
            "aggressive_percentile_5m":      pct_stats.get("5m", {}),
            "aggressive_percentile_15m":     pct_stats.get("15m", {}),
            "aggressive_percentile_1h":      pct_stats.get("1h", {}),
        }
