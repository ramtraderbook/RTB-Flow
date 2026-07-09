"""Regression tests: las ventanas temporales NO truncan por conteo dentro de su ventana.

Cubren la deuda de los `# TODO: revisar maxlen` (motor Legacy). El bug: un `maxlen`
adivinado más chico que la cantidad de eventos que caben en la ventana temporal
descarta silenciosamente eventos DENTRO de la ventana (bug de correctitud), porque
`deque.append` evacúa el elemento más viejo ANTES de que corra el cutoff temporal.

Sitios:
  - AggressiveOrderTracker._burst_window (ventana 60s) — cap viejo 2.000.
  - LiquidationTracker._windows/_period_window por TF (ventana time-based) — cap viejo 5.000.
"""
from __future__ import annotations

from backend.indicators.orderflow.aggressive import AggressiveOrderTracker, BURST_MIN_COUNT
from backend.indicators.orderflow.liquidations import LiquidationTracker as IndicatorLiquidationTracker
from backend.engine.liquidations import LiquidationTracker as EngineLiquidationTracker
from backend.indicators.orderflow.sweep import SWEEP_WINDOW_MAXLEN, SweepDetector


def _emit_sweep(det: SweepDetector, base_ms: int) -> None:
    """Emite exactamente un sweep BUY registrable en base_ms.

    3 trades BUY en precios ascendentes dentro de 2ms (>=3 niveles, 0.06 BTC >=
    SWEEP_MIN_VOLUME). El sweep se detecta en el 3.º trade. Grupos separados por
    >= SWEEP_DEBOUNCE_MS (1000ms) para que cada uno registre.
    """
    for j in range(3):
        det.add_trade({
            "timestamp": base_ms + j,
            "price": 100.0 + j,
            "quantity": 0.02,
            "is_buyer_maker": False,  # BUY (taker)
        })


# ── Aggressive burst window ──────────────────────────────────────────────────

def test_burst_window_no_count_truncation():
    """>2.000 órdenes agresivas dentro de 60s no deben evacuar whales vigentes.

    Escenario que el cap viejo (2.000) rompía: 6 whale BUY al inicio de la ventana,
    seguidas de 2.050 LARGE (que no cuentan para burst) — todas dentro de 60s. Con
    maxlen=2.000, append evacúa los 56 más viejos (los 6 whales incluidos) y
    detect_burst deja de ver el burst. Sin truncado, los 6 whales sobreviven.
    """
    tracker = AggressiveOrderTracker()
    t0 = 1_000_000_000  # ms

    for i in range(6):  # 6 >= BURST_MIN_COUNT (5)
        tracker.add_trade({"price": 100.0, "quantity": 0.1, "is_buyer_maker": False, "timestamp": t0 + i})
    for i in range(2050):  # LARGE (0.02 BTC): no son whale, solo llenan la ventana
        tracker.add_trade({"price": 100.0, "quantity": 0.02, "is_buyer_maker": True, "timestamp": t0 + 10 + i})

    assert BURST_MIN_COUNT <= 6
    # Ningún evento cae fuera de los 60s → nada podado por tiempo → todo presente.
    assert len(tracker._burst_window) == 2056

    now_s = (t0 + 10 + 2050) / 1000.0  # ~2s después de t0, dentro de la ventana
    burst = tracker.detect_burst(now_ts_s=now_s)
    assert burst["detected"] is True
    assert burst["direction"] == "BUY"


# ── Liquidation per-TF windows ───────────────────────────────────────────────

def _feed_liqs(tracker, n: int, *, start_ts_ms: int, step_ms: int, side: str, add_method: str):
    add = getattr(tracker, add_method)
    for i in range(n):
        add({
            "timestamp": start_ts_ms + i * step_ms,
            "price": 85_000.0,
            "quantity": 1.0,
            "side": side,
        })


def test_indicator_liq_tf_window_no_count_truncation():
    """>5.000 liquidaciones dentro de la ventana 1h (1 día) deben contarse todas."""
    tracker = IndicatorLiquidationTracker()
    n = 6_000
    start = 1_741_000_000_000  # ms
    step_ms = 10_000  # 10s → span 60.000s < 86.400s (ventana 1h)
    _feed_liqs(tracker, n, start_ts_ms=start, step_ms=step_ms, side="SELL", add_method="add_liquidation")

    # Nada fuera de la ventana 1h → sin truncado por conteo, la ventana tiene los 6.000.
    assert len(tracker._period_window("1h")) == n
    summary = tracker.get_summary("1h")
    assert summary["total_count"] == n


def test_engine_liq_tf_window_no_count_truncation():
    """Idéntico para el tracker del motor de datos (backend/engine/liquidations.py)."""
    tracker = EngineLiquidationTracker()
    n = 6_000
    start = 1_741_000_000_000
    step_ms = 10_000
    _feed_liqs(tracker, n, start_ts_ms=start, step_ms=step_ms, side="SELL", add_method="add")

    # get_summary de este tracker usa time.time() (leak pre-existente), así que se
    # valida la ventana directamente: poda por tiempo de evento en add() no descarta
    # nada (span < 1h) y ya no hay tope de conteo por debajo de la ventana.
    assert len(tracker._windows["1h"]) == n


# ── Cascade window (ya seguro a 500; guard de regresión) ─────────────────────

def test_cascade_window_holds_past_throttle_ceiling():
    """La ventana de cascada retiene 100 eventos/60s sin problema (throttle real ≤~60)."""
    tracker = IndicatorLiquidationTracker()
    start = 1_741_000_000_000
    _feed_liqs(tracker, 100, start_ts_ms=start, step_ms=500, side="BUY", add_method="add_liquidation")

    # 100 eventos en 50s (< 60s) → todos vigentes.
    assert len(tracker._cascade_window) == 100
    cascade = tracker.detect_cascade(now_ts_s=(start + 100 * 500) / 1000.0)
    assert cascade["active"] is True
    assert cascade["count"] == 100


# ── Sweep sliding windows ────────────────────────────────────────────────────

def test_sweep_5m_window_no_count_truncation():
    """El pico real de sweeps registrables en 5m (<=300, por el debounce de 1s)
    entra entero: ni el cutoff temporal ni maxlen podan un sweep vigente.

    El debounce (SWEEP_DEBOUNCE_MS=1000) limita la registración a <=1 sweep/seg,
    así que en 300s caben como mucho 300 sweeps — muy por debajo de maxlen 1000.
    Feed de 300 sweeps a 1000ms de distancia (span 299s < 300s) → los 300 quedan
    dentro de la ventana y ninguno se descarta.
    """
    det = SweepDetector()
    t0 = 1_000_000_000  # ms
    n = 300  # = 300s / 1s debounce = pico teórico dentro de la ventana 5m

    for k in range(n):
        _emit_sweep(det, t0 + k * 1000)

    # span = 299s < 300s → nada podado por tiempo; n < maxlen → nada por conteo.
    assert len(det._window_5m) == n
    assert SWEEP_WINDOW_MAXLEN["5m"] > n  # el cap está por encima del pico real

    last_ms = t0 + (n - 1) * 1000 + 2
    inds = det.get_all_indicators(now_ts_ms=last_ms)
    assert inds["sweep_count_5m"] == n  # el valor publicado cuenta los 300


def test_sweep_window_caps_exceed_debounce_ceiling():
    """Los tres caps superan el pico provable (window_s / debounce_s)."""
    assert SWEEP_WINDOW_MAXLEN["5m"] > 300     # 300s / 1s
    assert SWEEP_WINDOW_MAXLEN["15m"] > 900    # 900s / 1s
    assert SWEEP_WINDOW_MAXLEN["1h"] > 3_600   # 3600s / 1s
