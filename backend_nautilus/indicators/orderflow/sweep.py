"""SweepDetector — Detecta barridas agresivas de liquidez en el orderbook."""
from __future__ import annotations
import logging
from collections import deque
import time  # noqa: F401 — referenced by wall-clock-leak parity tests via monkeypatch

from backend_nautilus.indicators.errors import MissingSimTimeError

logger = logging.getLogger(__name__)

# ── Parámetros de detección ────────────────────────────────────────────────────
SWEEP_WINDOW_MS  = 100    # ms — ventana de agrupación de trades
SWEEP_MIN_LEVELS = 3      # niveles de precio únicos mínimos para confirmar sweep
SWEEP_MIN_VOLUME = 0.05   # BTC — volumen mínimo para considerar el sweep significativo
SWEEP_DEBOUNCE_MS = 1000  # ms — evita registrar el mismo sweep múltiples veces

# ── Clasificación de intensidad ────────────────────────────────────────────────
# Un sweep se clasifica por su score de intensidad = volumen × niveles × rango_usd
# Los umbrales se aplican al score normalizado (ver _classify_intensity)
INTENSITY_EXTREME = 90    # percentil ≥ P90 → EXTREME (top 10%)
INTENSITY_STRONG  = 75    # percentil ≥ P75 → STRONG
INTENSITY_NORMAL  = 50    # percentil ≥ P50 → NORMAL
# < P50 → WEAK

# ── Historial de snapshots por ventana (mismo mapa unificado) ─────────────────
# Se guarda un snapshot al cierre de cada barra para calcular percentiles
SWEEP_SNAPSHOT_HISTORY = {
    "5m":  96,   # ≈ 8 horas de sesión
    "15m": 64,   # ≈ 16 horas
    "1h":  24,   # ≈ 1 día
}

SWEEP_ACTIVE_WINDOW_MS = 30_000  # un sweep permanece "activo" en indicadores 30 segundos

# ── Follow-through (ADR-0013) ──────────────────────────────────────────────────
# sweep_follow_through_{tf} = sign · (close[T+K] − close[T]) / close[T] · 100
# K=3 cerradas velas fijo cross-TF (ver ADR-0013 §1). LAGGING por diseño: el
# valor publicado en la vela T describe un sweep cuya ventana K ya cerró
# (origin bar <= T-K) — nunca la vela de origen ni ninguna vela dentro de su
# ventana llevan el precio futuro. Mecanismo de causalidad en §2 del ADR.
SWEEP_FT_K = 3
SWEEP_FT_TFS = ("5m", "15m", "1h")

# ── Techos de memoria fail-safe de las ventanas deslizantes de sweeps ─────────
# NO son el bound real: el cutoff temporal (_clean_windows) poda por timestamp en
# CADA add_trade, así que cada ventana contiene sólo su volumen real de eventos.
# maxlen sólo protege contra un feed con timestamps estancados (que dejaría al
# cutoff sin podar). Derivación: un sweep se REGISTRA como máximo una vez cada
# SWEEP_DEBOUNCE_MS (1000ms) — el debounce en add_trade rechaza toda segunda
# registración dentro de 1s — así que el pico dentro de una ventana de N segundos
# es <= N sweeps registrados. 5m=300s -> <=300, 15m=900s -> <=900, 1h=3600s ->
# <=3600. Los caps de abajo están a ~3,3x de ese techo, así que NUNCA podan un
# sweep todavía-dentro-de-ventana en condiciones reales — ya son provablemente
# seguros, se mantienen tal cual (cero cambio de valor publicado).
SWEEP_WINDOW_MAXLEN = {
    "5m":  1_000,   # <= 300 in-window (300s / 1s debounce) — 3,3x de margen
    "15m": 3_000,   # <= 900 in-window
    "1h":  12_000,  # <= 3.600 in-window
}


def _percentile_rank(value: float, history: list[float]) -> float:
    """Percentil rank-based (0-100). Robusto contra outliers."""
    if not history:
        return 0.0
    count_below = sum(1 for h in history if h < value)
    return count_below / len(history) * 100.0


def _classify_intensity(pct: float | None) -> str:
    """Clasifica la intensidad del sweep basado en su percentil histórico."""
    if pct is None:
        return "UNKNOWN"
    if pct >= INTENSITY_EXTREME:
        return "EXTREME"
    if pct >= INTENSITY_STRONG:
        return "STRONG"
    if pct >= INTENSITY_NORMAL:
        return "NORMAL"
    return "WEAK"


class SweepDetector:
    """Detecta sweeps (barridas agresivas de liquidez) en tiempo real.

    Agrupa trades agresivos en ventanas de 100ms que:
    - Avanzan progresivamente en precio (compra → precios suben, venta → bajan)
    - Atraviesan ≥3 niveles de precio únicos
    - Acumulan ≥0.05 BTC de volumen

    Añade análisis estadístico: percentiles de intensidad vs historial,
    multi-ventana (5m/15m/1h), clasificación y tendencia.
    """

    def __init__(self):
        # Ventana de 100ms mantenida incrementalmente (O(1) amortizado por
        # trade) en vez de re-filtrar un buffer O(n) en cada trade. Sin
        # maxlen: se auto-recorta por timestamp en add_trade, no crece sin
        # límite.
        self._window100: deque = deque()
        self._recent_sweeps: deque = deque(maxlen=20)  # últimos 20 sweeps
        self._last_sweep: dict | None = None
        self._last_sweep_ts: float = 0.0

        # Ventanas deslizantes de sweeps por duración. Caps derivados del debounce
        # (ver SWEEP_WINDOW_MAXLEN) — el bound real es el cutoff temporal en
        # _clean_windows; maxlen sólo es techo de memoria contra un feed estancado.
        self._window_5m:  deque = deque(maxlen=SWEEP_WINDOW_MAXLEN["5m"])   # últimos 5 min
        self._window_15m: deque = deque(maxlen=SWEEP_WINDOW_MAXLEN["15m"])  # últimos 15 min
        self._window_1h:  deque = deque(maxlen=SWEEP_WINDOW_MAXLEN["1h"])   # última hora

        # Historial de snapshots para percentiles (al cierre de barra)
        self._snap_history: dict[str, deque] = {
            tf: deque(maxlen=bars) for tf, bars in SWEEP_SNAPSHOT_HISTORY.items()
        }
        self._last_snap_ts: dict[str, float] = {tf: 0.0 for tf in SWEEP_SNAPSHOT_HISTORY}

        # ── Follow-through state (ADR-0013) ──────────────────────────────────
        # _ft_candidate[tf]: best-score sweep registrado desde el último cierre
        #   de barra de ese TF (se limpia en cada on_bar_close_ft).
        # _ft_pending[tf]: deque de sweeps enrolados esperando su cierre T+K
        #   (maxlen=K — nunca puede haber más de K pendientes concurrentes,
        #   ver ADR-0013 §3 "New sweep before previous resolved").
        # _ft_last[tf]: último valor RESUELTO (hold-last, None hasta la
        #   primera resolución o tras un restart — sin seed, sin decay).
        self._ft_candidate: dict[str, dict | None] = {tf: None for tf in SWEEP_FT_TFS}
        self._ft_pending: dict[str, deque] = {
            tf: deque(maxlen=SWEEP_FT_K) for tf in SWEEP_FT_TFS
        }
        self._ft_last: dict[str, float | None] = {tf: None for tf in SWEEP_FT_TFS}

    # ── Detección en tiempo real ───────────────────────────────────────────────

    def add_trade(self, trade: dict) -> dict | None:
        """Procesa un trade y detecta sweep si aplica."""
        ts_ms = trade["timestamp"]

        self._window100.append({
            "ts":    ts_ms,
            "price": trade["price"],
            "qty":   trade["quantity"],
            "side":  "BUY" if not trade["is_buyer_maker"] else "SELL",
        })

        # Mantener la ventana de 100ms incrementalmente: solo se descartan
        # trades cuando su ts cae por debajo del cutoff (O(1) amortizado por
        # trade, en vez de re-filtrar todo el buffer en cada llamada). El
        # conjunto resultante es idéntico al filtro anterior
        # `t["ts"] >= ts_ms - SWEEP_WINDOW_MS` — solo cambia CÓMO se llega a
        # ese conjunto, no su contenido.
        window_cutoff = ts_ms - SWEEP_WINDOW_MS
        while self._window100 and self._window100[0]["ts"] < window_cutoff:
            self._window100.popleft()

        # Analizar en CADA trade (sin gate de 25ms) — un sweep sub-25ms puede
        # formarse y disolverse entre dos muestras de 25ms y quedar sin
        # detectar si se gatea el análisis. El debounce de 1s más abajo sigue
        # evitando registrar el mismo sweep dos veces.
        self._clean_windows(ts_ms)

        # Intentar detectar sweep en ventana de 100ms
        sweep = self._analyze_window(list(self._window100), ts_ms)

        if sweep:
            # Debounce: no registrar el mismo sweep dos veces en < 1s. Si el
            # sweep fue detectado pero está debounced, NO devolver el sweep —
            # devolver un sweep no registrado dispara alertas (module.py)
            # sin límite mientras dure el sweep sostenido.
            if ts_ms - self._last_sweep_ts >= SWEEP_DEBOUNCE_MS:
                self._register_sweep(sweep, ts_ms)
                return sweep
            return None
        return None

    def _register_sweep(self, sweep: dict, ts_ms: float) -> None:
        """Registra un nuevo sweep en todas las estructuras."""
        entry = {"ts": ts_ms, "direction": sweep["direction"], "score": sweep["score"]}
        self._recent_sweeps.append(sweep)
        self._window_5m.append(entry)
        self._window_15m.append(entry)
        self._window_1h.append(entry)
        self._last_sweep = sweep
        self._last_sweep_ts = ts_ms

        # Follow-through candidate capture (ADR-0013 §2, O(1)): best-score
        # sweep since the last bar close, per TF. Cleared/enrolled at the
        # next on_bar_close_ft(tf, ...) call — NOT here (causality: the
        # sweep only becomes a pending window at ITS origin bar's close).
        for tf in SWEEP_FT_TFS:
            cand = self._ft_candidate[tf]
            if cand is None or sweep["score"] > cand["score"]:
                self._ft_candidate[tf] = {"direction": sweep["direction"], "score": sweep["score"]}

    def _clean_windows(self, ts_ms: float) -> None:
        """Limpia entradas antiguas de las ventanas deslizantes."""
        cutoffs = {
            "_window_5m":  ts_ms - 300_000,    # 5 min
            "_window_15m": ts_ms - 900_000,    # 15 min
            "_window_1h":  ts_ms - 3_600_000,  # 1h
        }
        for attr, cutoff in cutoffs.items():
            window = getattr(self, attr)
            while window and window[0]["ts"] < cutoff:
                window.popleft()

    def _analyze_window(self, window: list, ts_ms: float) -> dict | None:
        """Analiza la ventana de 100ms en busca de un sweep."""
        if not window:
            return None

        buy_trades  = [t for t in window if t["side"] == "BUY"]
        sell_trades = [t for t in window if t["side"] == "SELL"]

        for trades, direction in [(buy_trades, "BUY"), (sell_trades, "SELL")]:
            if not trades:
                continue

            total_vol = sum(t["qty"] for t in trades)
            if total_vol < SWEEP_MIN_VOLUME:
                continue

            # Preserve chronological order — sweep detection depends on
            # price progression direction (BUY: ascending, SELL: descending).
            # sorted(set(...)) destroys this by always sorting ascending,
            # making SELL sweeps impossible to detect.
            seen = set()
            unique_prices = []
            for t in trades:
                if t["price"] not in seen:
                    seen.add(t["price"])
                    unique_prices.append(t["price"])
            if len(unique_prices) < SWEEP_MIN_LEVELS:
                continue

            # Progresión de precios: BUY sube, SELL baja
            if direction == "BUY" and not all(
                unique_prices[i] <= unique_prices[i + 1]
                for i in range(len(unique_prices) - 1)
            ):
                continue
            if direction == "SELL" and not all(
                unique_prices[i] >= unique_prices[i + 1]
                for i in range(len(unique_prices) - 1)
            ):
                continue

            price_range = max(unique_prices) - min(unique_prices)
            # Score de intensidad: combina volumen, niveles y rango de precio
            # Normalización: volumen en BTC × niveles × rango (en USD/10 para escalar)
            score = total_vol * len(unique_prices) * (price_range / 10.0)

            return {
                "timestamp":    ts_ms,
                "direction":    direction,
                "volume":       round(total_vol, 4),
                "price_range":  round(price_range, 2),
                "levels":       len(unique_prices),
                "score":        round(score, 4),
                "intensity":    None,  # se calcula post-registro con percentil histórico
            }

        return None

    # ── Snapshot para percentiles ──────────────────────────────────────────────

    def snapshot_window(self, window: str, now_ts_s: float | None = None) -> None:
        """Guarda un snapshot de la ventana al cierre de barra para percentiles.

        Debe llamarse desde on_period_close del módulo:
          "5m"  → al cierre de cada vela 5m
          "15m" → al cierre de cada vela 15m
          "1h"  → al cierre de cada vela 1h
        """
        if window not in SWEEP_SNAPSHOT_HISTORY:
            return

        if now_ts_s is None:
            raise MissingSimTimeError(
                "SweepDetector.snapshot_window() requiere now_ts_s (sim-time). "
                "El Actor siempre lo inyecta desde bar.ts_event — recibir "
                "None indica un wiring bug, no una condición de runtime válida."
            )
        now_ts = now_ts_s
        if now_ts - self._last_snap_ts[window] < 10:
            return  # evitar duplicados

        now_ms = now_ts * 1000
        window_attrs = {"5m": "_window_5m", "15m": "_window_15m", "1h": "_window_1h"}
        win = list(getattr(self, window_attrs[window]))

        buy_sweeps  = [s for s in win if s["direction"] == "BUY"]
        sell_sweeps = [s for s in win if s["direction"] == "SELL"]
        scores      = [s.get("score", 0) for s in win]

        self._snap_history[window].append({
            "ts":         now_ts,
            "count":      len(win),
            "buy_count":  len(buy_sweeps),
            "sell_count": len(sell_sweeps),
            "max_score":  max(scores) if scores else 0.0,
            "avg_score":  sum(scores) / len(scores) if scores else 0.0,
        })
        self._last_snap_ts[window] = now_ts

    # ── Follow-through: resolve-then-enroll (ADR-0013 §2) ─────────────────────

    def on_bar_close_ft(self, tf: str, close_price: float, now_ts_s: float | None) -> None:
        """Resuelve pendings + enrola el candidato de follow-through al cierre de barra `tf`.

        Debe llamarse desde on_bar del Actor ANTES de get_all_indicators()/publish,
        para cada TF en SWEEP_FT_TFS, con el close de ESA barra. Orden estricto
        (ADR-0013 §2): 1) resolve — decrementa bars_remaining de cada pending,
        cualquiera que llegue a 0 resuelve con el close de ESTA barra; 2) enroll —
        si hay candidato, lo empuja a pending con ref_close=close_price (el close
        de la barra de origen) y limpia el candidato.

        Causalidad: un pending recién enrolado con bars_remaining=K NUNCA puede
        resolver en esta misma llamada (K>=1) — solo pendings YA existentes
        (decrementados desde llamadas anteriores) pueden alcanzar 0 acá. El
        valor publicado en la vela T por lo tanto siempre describe un sweep de
        origen <= T-K, nunca la vela T misma.
        """
        if now_ts_s is None:
            raise MissingSimTimeError(
                "SweepDetector.on_bar_close_ft() requiere now_ts_s (sim-time). "
                "El Actor siempre lo inyecta desde bar.ts_event — recibir "
                "None indica un wiring bug, no una condición de runtime válida."
            )
        if tf not in SWEEP_FT_TFS:
            return

        # 1) Resolve — decrementar bars_remaining; recolectar resueltos en
        #    orden FIFO (orden de iteración del deque = orden de enrolamiento).
        pending = self._ft_pending[tf]
        still_pending: deque = deque(maxlen=SWEEP_FT_K)
        resolved: list[dict] = []
        for pend in pending:
            pend["bars_remaining"] -= 1
            if pend["bars_remaining"] <= 0:
                resolved.append(pend)
            else:
                still_pending.append(pend)
        self._ft_pending[tf] = still_pending

        for pend in resolved:
            sign = 1.0 if pend["direction"] == "BUY" else -1.0
            ref_close = pend["ref_close"]
            if ref_close <= 0:
                # Defensivo: un close real de BTC nunca es <= 0 — esto es
                # inalcanzable en producción, pero evita división por cero
                # si algún día llega un ref_close corrupto (convención del
                # repo: manejar división por cero gracefully). Se salta la
                # resolución (mantiene hold-last del valor previo).
                continue
            value = sign * (close_price - ref_close) / ref_close * 100.0
            # Última resolución en orden FIFO gana la publicación de esta barra.
            self._ft_last[tf] = value

        # 2) Enroll — el candidato capturado desde el último cierre (si hay)
        #    entra a pending con ref_close = ESTE close (la vela de origen).
        cand = self._ft_candidate[tf]
        if cand is not None:
            pending_q = self._ft_pending[tf]
            if len(pending_q) >= SWEEP_FT_K:
                # El invariante "a lo sumo 1 enroll por cierre de barra"
                # garantiza que este deque(maxlen=K) nunca debería llenarse
                # antes de un append (ver ADR-0013 §3). Si esto dispara, hay
                # una regresión de wiring en on_bar_close_ft() que llamaría
                # más de una vez por cierre — fail-loud en vez de dejar que
                # el maxlen descarte un sweep pendiente en silencio.
                logger.warning(
                    "SweepDetector._ft_pending[%s] ya está lleno (K=%d) al "
                    "enrolar un nuevo candidato — posible violación del "
                    "invariante 'una llamada por cierre de barra' (ADR-0013 "
                    "§3); el deque(maxlen=K) va a descartar el pending más "
                    "viejo en silencio.",
                    tf, SWEEP_FT_K,
                )
            pending_q.append({
                "direction": cand["direction"],
                "ref_close": close_price,
                "bars_remaining": SWEEP_FT_K,
            })
            self._ft_candidate[tf] = None

    # ── Análisis por ventana ───────────────────────────────────────────────────

    def _get_window_stats(self, window_attr: str, now_ms: float, seconds: int) -> dict:
        """Stats de una ventana deslizante."""
        win = list(getattr(self, window_attr))
        buy_sweeps  = [s for s in win if s["direction"] == "BUY"]
        sell_sweeps = [s for s in win if s["direction"] == "SELL"]
        total = len(win)

        if total == 0:
            dominant = "BALANCED"
        elif len(buy_sweeps) > len(sell_sweeps) * 1.5:
            dominant = "BUY"
        elif len(sell_sweeps) > len(buy_sweeps) * 1.5:
            dominant = "SELL"
        else:
            dominant = "BALANCED"

        return {
            "count":       total,
            "buy_count":   len(buy_sweeps),
            "sell_count":  len(sell_sweeps),
            "dominant":    dominant,
        }

    def _get_percentile_stats(self, window: str) -> dict:
        """Percentiles de la actividad actual vs historial de snapshots."""
        hist = list(self._snap_history[window])
        if len(hist) < 5:
            return {
                "count_pct":     None,
                "score_pct":     None,
                "intensity":     None,
                "bars_history":  len(hist),
            }

        window_attrs = {"5m": "_window_5m", "15m": "_window_15m", "1h": "_window_1h"}
        win = list(getattr(self, window_attrs[window]))
        scores = [s.get("score", 0) for s in win]

        hist_counts     = [b["count"]     for b in hist]
        hist_max_scores = [b["max_score"] for b in hist]

        current_count = len(win)
        current_score = max(scores) if scores else 0.0

        count_pct = _percentile_rank(current_count, hist_counts)
        score_pct = _percentile_rank(current_score, hist_max_scores)

        # Intensidad se basa en el percentil del score (más discriminativo)
        intensity = _classify_intensity(score_pct)

        return {
            "count_pct":    round(count_pct, 1),
            "score_pct":    round(score_pct, 1),
            "intensity":    intensity,
            "bars_history": len(hist),
        }

    # ── Indicadores públicos ───────────────────────────────────────────────────

    def get_all_indicators(self, now_ts_ms: float | None = None) -> dict:
        if now_ts_ms is None:
            raise MissingSimTimeError(
                "SweepDetector.get_all_indicators() requiere now_ts_ms "
                "(sim-time). El Actor siempre lo inyecta desde tick.ts_event "
                "— recibir None indica un wiring bug."
            )
        now_ms = now_ts_ms
        last   = self._last_sweep
        active = last is not None and (now_ms - self._last_sweep_ts) < SWEEP_ACTIVE_WINDOW_MS

        # Intensidad del último sweep basada en percentil del score en 5m
        last_intensity = None
        if active and last:
            hist_5m = list(self._snap_history["5m"])
            if len(hist_5m) >= 5:
                hist_scores = [b["max_score"] for b in hist_5m]
                score_pct   = _percentile_rank(last.get("score", 0), hist_scores)
                last_intensity = _classify_intensity(score_pct)

        # Stats por ventana
        stats_5m  = self._get_window_stats("_window_5m",  now_ms, 300)
        stats_15m = self._get_window_stats("_window_15m", now_ms, 900)
        stats_1h  = self._get_window_stats("_window_1h",  now_ms, 3600)

        # Percentiles por ventana
        pct_5m  = self._get_percentile_stats("5m")
        pct_15m = self._get_percentile_stats("15m")
        pct_1h  = self._get_percentile_stats("1h")

        return {
            # Estado del último sweep (activo 30s)
            "sweep_detected":    active,
            "sweep_direction":   last["direction"]   if active else None,
            "sweep_volume":      last["volume"]       if active else 0.0,
            "sweep_price_range": last["price_range"]  if active else 0.0,
            "sweep_levels":      last["levels"]       if active else 0,
            "sweep_score":       last["score"]        if active else 0.0,
            "sweep_intensity":   last_intensity,

            # Lista reciente (siempre disponible)
            "sweep_recent_list": list(self._recent_sweeps),

            # Stats por ventana
            "sweep_count_5m":    stats_5m["count"],
            "sweep_buy_5m":      stats_5m["buy_count"],
            "sweep_sell_5m":     stats_5m["sell_count"],
            "sweep_dominant_5m": stats_5m["dominant"],

            "sweep_count_15m":    stats_15m["count"],
            "sweep_buy_15m":      stats_15m["buy_count"],
            "sweep_sell_15m":     stats_15m["sell_count"],
            "sweep_dominant_15m": stats_15m["dominant"],

            "sweep_count_1h":    stats_1h["count"],
            "sweep_buy_1h":      stats_1h["buy_count"],
            "sweep_sell_1h":     stats_1h["sell_count"],
            "sweep_dominant_1h": stats_1h["dominant"],

            # Percentiles por ventana
            "sweep_percentile_5m":  pct_5m,
            "sweep_percentile_15m": pct_15m,
            "sweep_percentile_1h":  pct_1h,

            # Follow-through (ADR-0013): lagging, causal, hold-last-resolved.
            "sweep_follow_through_5m":  self._ft_last["5m"],
            "sweep_follow_through_15m": self._ft_last["15m"],
            "sweep_follow_through_1h":  self._ft_last["1h"],
        }
