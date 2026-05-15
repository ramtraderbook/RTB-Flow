"""Fidelity test: verifica que el cache de window stats produce resultados
idénticos a recomputar el window en cada trade.

La estrategia: parchear temporalmente la versión sin cache (re-implementada
inline aquí como referencia) y comparar contra la versión cacheada usando
exactamente los mismos trades sintéticos. Si difieren en cualquier campo,
falla.
"""
from __future__ import annotations

import math
import random

import pytest

from backend.indicators.general.bar_stats import (
    BarStatsCalculator,
    LOOKBACK,
    MAXLEN,
    MIN_STDDEV,
    _stddev,
    _period_start_ms,
)
from backend.config import TIMEFRAMES
from collections import deque


class _BarStatsReference:
    """Versión sin cache (recomputa window en cada trade). Espejo del código
    original previo a la optimización. Solo para validación de fidelity."""

    def __init__(self) -> None:
        from backend.indicators.general.bar_stats import _BarAccumulator
        self._current = {tf: _BarAccumulator() for tf in TIMEFRAMES}
        self._history: dict[str, deque[dict]] = {
            tf: deque(maxlen=MAXLEN[tf]) for tf in TIMEFRAMES
        }
        self._last_oi = 0.0
        self._period_oi_start = {tf: 0.0 for tf in TIMEFRAMES}
        self._oi_updated = {tf: False for tf in TIMEFRAMES}

    def update_oi(self, oi: float) -> None:
        self._last_oi = oi
        for tf in TIMEFRAMES:
            self._oi_updated[tf] = True

    def update_trade(self, trade: dict) -> dict:
        from backend.indicators.general.bar_stats import _BarAccumulator
        ts_ms = trade["timestamp"]
        result: dict[str, dict] = {}
        for tf, duration in TIMEFRAMES.items():
            ps = _period_start_ms(ts_ms, duration)
            acc = self._current[tf]
            if acc.period_start_ms == 0:
                acc.period_start_ms = ps
                self._period_oi_start[tf] = self._last_oi
            if ps > acc.period_start_ms:
                oi_change = (
                    self._last_oi - self._period_oi_start[tf]
                    if self._oi_updated[tf] else None
                )
                self._history[tf].append(acc.to_dict(oi_change))
                acc2 = _BarAccumulator()
                acc2.period_start_ms = ps
                self._current[tf] = acc2
                acc = acc2
                self._period_oi_start[tf] = self._last_oi
                self._oi_updated[tf] = False
            acc.add_trade(trade)

            hist = list(self._history[tf])
            window = hist[-LOOKBACK[tf]:]
            n = len(window)
            avg_vol = sum(b["total_volume"] for b in window) / n if n else 0.0
            avg_delta = sum(b["delta"] for b in window) / n if n else 0.0
            oi_vals = [b["oi_change"] for b in window if b["oi_change"] is not None]
            avg_oi_change = sum(oi_vals) / len(oi_vals) if oi_vals else None
            if n >= MIN_STDDEV[tf]:
                vols = [b["total_volume"] for b in window]
                deltas = [b["delta"] for b in window]
                vol_std = _stddev(vols)
                delta_std = _stddev(deltas)
                cv = acc.buy_volume + acc.sell_volume
                cd = acc.buy_volume - acc.sell_volume
                vv = round((cv - avg_vol) / avg_vol * 100, 2) if avg_vol > 0 else None
                dv = round((cd - avg_delta) / avg_delta * 100, 2) if avg_delta != 0 else None
            else:
                vol_std = delta_std = None
                vv = dv = None
            result[tf] = {
                f"bar_stats_{tf}_current":       acc.to_dict(),
                f"bar_stats_{tf}_last":          hist[-1] if hist else {},
                f"bar_stats_{tf}_avg_volume":    round(avg_vol, 4),
                f"bar_stats_{tf}_avg_delta":     round(avg_delta, 4),
                f"bar_stats_{tf}_avg_oi_change": round(avg_oi_change, 4) if avg_oi_change is not None else None,
                f"bar_stats_{tf}_volume_stddev": round(vol_std, 4) if vol_std is not None else None,
                f"bar_stats_{tf}_delta_stddev":  round(delta_std, 4) if delta_std is not None else None,
                f"bar_stats_{tf}_vol_vs_avg_pct":   vv,
                f"bar_stats_{tf}_delta_vs_avg_pct": dv,
            }
        return result


def _gen_trades(n: int, start_ts_ms: int, seed: int = 42) -> list[dict]:
    """Genera trades sintéticos cubriendo varios días para forzar cierre de
    barras en todos los TFs (incluido 4h y 1D)."""
    rng = random.Random(seed)
    trades = []
    price = 95000.0
    ts = start_ts_ms
    # ~30ms entre trades → ~120k trades = ~1 hora. Necesitamos varios días.
    # Acelero: 100ms entre trades, 200k trades = ~5.5h, cubre 1h/4h closes.
    # Para incluir 1D forzamos 86_400_000ms = 1 día → 864000 trades. Demasiado.
    # Compromiso: 1 millón de ms entre trades, 100k trades = 100ks ~= 1.16 días.
    step_ms = 1000  # 1 trade por segundo simulado
    for i in range(n):
        price *= 1 + (rng.random() - 0.5) * 0.0005
        trades.append({
            "timestamp": ts,
            "price": round(price, 2),
            "quantity": round(rng.uniform(0.001, 2.0), 4),
            "is_buyer_maker": rng.random() < 0.5,
        })
        ts += step_ms + rng.randint(-100, 100)
    return trades


def _compare_results(a: dict, b: dict) -> list[str]:
    """Retorna lista de diferencias. Vacía si idénticos."""
    diffs = []
    for tf in TIMEFRAMES:
        ra = a.get(tf, {})
        rb = b.get(tf, {})
        all_keys = set(ra.keys()) | set(rb.keys())
        for k in sorted(all_keys):
            va, vb = ra.get(k), rb.get(k)
            if isinstance(va, float) and isinstance(vb, float):
                if not (math.isnan(va) and math.isnan(vb)) and abs(va - vb) > 1e-9:
                    diffs.append(f"{k}: ref={va} new={vb}")
            elif isinstance(va, dict) and isinstance(vb, dict):
                # bar_stats_{tf}_current/last — compare key-by-key
                for sk in set(va.keys()) | set(vb.keys()):
                    sva, svb = va.get(sk), vb.get(sk)
                    if isinstance(sva, float) and isinstance(svb, float):
                        if abs(sva - svb) > 1e-9:
                            diffs.append(f"{k}.{sk}: ref={sva} new={svb}")
                    elif sva != svb:
                        diffs.append(f"{k}.{sk}: ref={sva} new={svb}")
            elif va != vb:
                diffs.append(f"{k}: ref={va} new={vb}")
    return diffs


def test_bar_stats_cache_matches_reference_basic():
    """20k trades — empieza con history vacío, va llenando."""
    trades = _gen_trades(20_000, start_ts_ms=1_704_067_200_000)  # 2026-01-01
    ref = _BarStatsReference()
    cached = BarStatsCalculator()
    for t in trades:
        r1 = ref.update_trade(t)
        r2 = cached.update_trade(t)
        diffs = _compare_results(r1, r2)
        assert not diffs, f"Mismatch on trade ts={t['timestamp']}: {diffs[:5]}"


def test_bar_stats_cache_matches_reference_with_oi_updates():
    """Inyectar update_oi() intercalados — verifica que oi_change se preserva."""
    trades = _gen_trades(10_000, start_ts_ms=1_704_067_200_000)
    ref = _BarStatsReference()
    cached = BarStatsCalculator()
    for i, t in enumerate(trades):
        if i % 500 == 0:
            oi = 5_000_000_000.0 + i * 1000
            ref.update_oi(oi)
            cached.update_oi(oi)
        r1 = ref.update_trade(t)
        r2 = cached.update_trade(t)
        diffs = _compare_results(r1, r2)
        assert not diffs, f"OI test mismatch at trade {i}: {diffs[:5]}"


def test_bar_stats_cache_with_push_period_bar():
    """push_period_bar() inyecta barras pre-computadas — debe invalidar cache."""
    cached = BarStatsCalculator()
    ref = _BarStatsReference()

    # Inyectar 50 barras 5m via push_period_bar
    ts_base = 1_704_067_200_000
    for i in range(50):
        data = {
            "open": 95000.0 + i, "high": 95100.0 + i, "low": 94900.0 + i,
            "close": 95050.0 + i, "buy_volume": 100.0 + i, "sell_volume": 80.0 + i,
            "trade_count": 500, "oi_change": (i % 5 - 2) * 1000.0,
            "period_start": ts_base + i * 300_000,
        }
        cached.push_period_bar("5m", data)
        # ref no tiene push_period_bar — simulamos manualmente
        from backend.indicators.general.bar_stats import _BarAccumulator
        bar = {
            "open": data["open"], "high": data["high"], "low": data["low"],
            "close": data["close"], "delta": round(data["buy_volume"] - data["sell_volume"], 4),
            "buy_volume": round(data["buy_volume"], 4),
            "sell_volume": round(data["sell_volume"], 4),
            "total_volume": round(data["buy_volume"] + data["sell_volume"], 4),
            "trade_count": data["trade_count"], "oi_change": data["oi_change"],
            "range_pct": round((data["high"] - data["low"]) / data["open"] * 100, 4),
            "buy_sell_ratio": round(data["buy_volume"] / data["sell_volume"], 4),
            "period_start_ms": data["period_start"],
        }
        ref._history["5m"].append(bar)

    # Después de las inyecciones, mandar trades y verificar que ambas
    # versiones derivan los mismos avg/std/etc.
    trades = _gen_trades(5_000, start_ts_ms=ts_base + 50 * 300_000)
    for t in trades:
        r1 = ref.update_trade(t)
        r2 = cached.update_trade(t)
        diffs = _compare_results(r1, r2)
        assert not diffs, f"push_period_bar test mismatch: {diffs[:5]}"
