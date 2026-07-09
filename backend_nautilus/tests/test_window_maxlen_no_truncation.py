"""Regression tests: las ventanas temporales NO truncan por conteo (motor Nautilus canónico).

Espejo de backend/tests/test_window_maxlen_no_truncation.py — la fidelidad exige que
las ventanas del actor Nautilus tengan exactamente el mismo comportamiento que las
del Legacy. Un `maxlen` más chico que la cantidad de eventos que caben en la ventana
temporal descarta eventos DENTRO de la ventana (bug de correctitud), porque
`deque.append` evacúa el elemento más viejo ANTES del cutoff temporal.
"""
from __future__ import annotations

from backend_nautilus.indicators.orderflow.aggressive import (
    AggressiveOrderTracker,
    BURST_MIN_COUNT,
)
from backend_nautilus.indicators.orderflow.liquidations import LiquidationCalculator
from backend_nautilus.indicators.orderflow.sweep import (
    SWEEP_WINDOW_MAXLEN,
    SweepDetector,
)


def _emit_sweep(det: SweepDetector, base_ms: int) -> None:
    """Emite exactamente un sweep BUY registrable en base_ms.

    3 trades BUY en precios ascendentes dentro de 2ms (>=3 niveles, 0.06 BTC >=
    SWEEP_MIN_VOLUME). El sweep se detecta en el 3.º trade. Grupos separados por
    >= SWEEP_DEBOUNCE_MS (1000ms) para que cada uno registre (el debounce no lo
    rechaza).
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
    """6 whale BUY + 2.050 LARGE dentro de 60s: el burst debe seguir detectándose."""
    tracker = AggressiveOrderTracker()
    t0 = 1_000_000_000  # ms

    for i in range(6):  # 6 >= BURST_MIN_COUNT (5)
        tracker.add_trade({"price": 100.0, "quantity": 0.1, "is_buyer_maker": False, "timestamp": t0 + i})
    for i in range(2050):  # LARGE (0.02 BTC): llenan la ventana pero no son whale
        tracker.add_trade({"price": 100.0, "quantity": 0.02, "is_buyer_maker": True, "timestamp": t0 + 10 + i})

    assert BURST_MIN_COUNT <= 6
    assert len(tracker._burst_window) == 2056  # nada fuera de 60s → nada podado

    now_s = (t0 + 10 + 2050) / 1000.0
    burst = tracker.detect_burst(now_ts_s=now_s)
    assert burst["detected"] is True
    assert burst["direction"] == "BUY"


# ── Liquidation per-TF window ────────────────────────────────────────────────

def test_liq_tf_window_no_count_truncation():
    """>5.000 liquidaciones dentro de la ventana 1h deben contarse todas."""
    calc = LiquidationCalculator()
    n = 6_000
    start = 1_741_000_000_000  # ms
    step_ms = 10_000  # span 60.000s < 86.400s (ventana 1h)
    for i in range(n):
        calc.add_liquidation({
            "timestamp": start + i * step_ms,
            "price": 85_000.0,
            "quantity": 1.0,
            "side": "SELL",
        })

    assert len(calc._windows["1h"]) == n
    summary = calc.get_summary("1h")
    assert summary["total_count"] == n


def test_cascade_buffer_holds_past_throttle_ceiling():
    """La ventana de cascada retiene 100 eventos/60s (throttle real de Binance ≤~60)."""
    calc = LiquidationCalculator()
    start = 1_741_000_000_000
    for i in range(100):
        calc.add_liquidation({
            "timestamp": start + i * 500,
            "price": 85_000.0,
            "quantity": 1.0,
            "side": "BUY",
        })

    assert len(calc._cascade_buffer) == 100
    cascade = calc.detect_cascade(now_ts_s=(start + 100 * 500) / 1000.0)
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
