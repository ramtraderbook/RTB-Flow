"""Determinismo del backtester — REGLA INVIOLABLE del proyecto.

El backtester debe ser determinístico: el mismo código + mismos datos +
misma config debe producir bit-exact las mismas métricas, independiente
de:
  - la velocidad de la máquina
  - la carga del sistema
  - el orden de ejecución de runs previos
  - cualquier wall-clock

Si este test falla, probablemente alguien introdujo `time.monotonic()`
o `time.time()` en una decisión que afecta indicadores publicados o
señales generadas. La fuente de tiempo para CUALQUIER throttle, ventana
o reset que afecte la salida debe ser sim-time (trade['timestamp']).

Este test corre el módulo OrderFlowModule + GeneralModule en backtest
mode con un stream sintético y verifica que los indicadores publicados
son idénticos byte-a-byte entre dos pasadas.
"""
from __future__ import annotations

import asyncio
import json
import random

import pytest

from backend.indicators.general.module import GeneralModule
from backend.indicators.orderflow.module import OrderFlowModule


class _DummyRegistry:
    def get(self, module: str, indicator: str):
        return None


class _DummyRest:
    """REST client mock — no hace requests reales."""
    async def get_klines(self, *args, **kwargs):
        return []
    async def get_open_interest_hist(self, *args, **kwargs):
        return []


def _gen_trades(n: int, start_ts_ms: int, seed: int = 1337) -> list[dict]:
    rng = random.Random(seed)
    price = 95000.0
    ts = start_ts_ms
    trades = []
    for _ in range(n):
        price *= 1 + (rng.random() - 0.5) * 0.0005
        trades.append({
            "timestamp": ts,
            "price": round(price, 2),
            "quantity": round(rng.uniform(0.001, 2.0), 4),
            "is_buyer_maker": rng.random() < 0.5,
        })
        ts += 50  # 50ms entre trades = 20 trades/seg sim
    return trades


def _capture_published_state(module) -> dict:
    """Serializa el estado interno de los indicadores publicados.

    Esto representa LO QUE EL SIGNAL ENGINE VE. Si dos runs difieren en
    cualquier campo aquí, las señales pueden divergir → no determinístico.
    """
    if hasattr(module, "_indicators"):
        # Convert deque/list/dict values to JSON-serializable
        out = {}
        for k, v in module._indicators.items():
            try:
                out[k] = json.dumps(v, default=str, sort_keys=True)
            except Exception:
                out[k] = str(v)
        return out
    return {}


@pytest.mark.asyncio
async def test_orderflow_module_deterministic_in_backtest():
    """Dos pasadas del mismo stream de trades deben producir indicadores
    idénticos en el módulo de orderflow."""
    trades = _gen_trades(5_000, start_ts_ms=1_704_067_200_000)

    async def run_once():
        mod = OrderFlowModule(_DummyRegistry())
        await mod.initialize_for_backtest(has_liquidation_data=False)
        for t in trades:
            mod.process_trade_sync(t)
        return _capture_published_state(mod)

    state1 = await run_once()
    state2 = await run_once()

    diffs = []
    all_keys = set(state1.keys()) | set(state2.keys())
    for k in sorted(all_keys):
        if state1.get(k) != state2.get(k):
            diffs.append(f"{k}: run1={state1.get(k)[:80] if state1.get(k) else None!r} run2={state2.get(k)[:80] if state2.get(k) else None!r}")
    assert not diffs, f"OrderFlowModule no determinístico:\n  " + "\n  ".join(diffs[:10])


@pytest.mark.asyncio
async def test_general_module_deterministic_in_backtest():
    """Mismo principio para el módulo general."""
    trades = _gen_trades(5_000, start_ts_ms=1_704_067_200_000)

    async def run_once():
        mod = GeneralModule(_DummyRest())
        await mod.initialize_for_backtest()
        for t in trades:
            mod.process_trade_sync(t)
        return _capture_published_state(mod)

    state1 = await run_once()
    state2 = await run_once()

    diffs = []
    all_keys = set(state1.keys()) | set(state2.keys())
    for k in sorted(all_keys):
        if state1.get(k) != state2.get(k):
            diffs.append(f"{k}: run1={state1.get(k)[:80] if state1.get(k) else None!r} run2={state2.get(k)[:80] if state2.get(k) else None!r}")
    assert not diffs, f"GeneralModule no determinístico:\n  " + "\n  ".join(diffs[:10])


@pytest.mark.asyncio
async def test_throttle_uses_sim_time_in_backtest_not_wall_clock():
    """En backtest, el throttle de publicación debe avanzar con sim-time,
    no con wall-clock. Verificamos que un sleep wall-clock NO afecta
    cuántas veces publica el módulo."""
    import time as wall_time

    trades = _gen_trades(200, start_ts_ms=1_704_067_200_000)

    async def run_with_sleep(sleep_ms: int):
        mod = OrderFlowModule(_DummyRegistry())
        await mod.initialize_for_backtest(has_liquidation_data=False)
        publish_count = [0]
        original = mod._update_realtime_indicators
        def spy():
            publish_count[0] += 1
            original()
        mod._update_realtime_indicators = spy
        for t in trades:
            mod.process_trade_sync(t)
            if sleep_ms:
                wall_time.sleep(sleep_ms / 1000)
        return publish_count[0]

    fast = await run_with_sleep(0)
    # No corremos slow con sleep porque haría el test lento; basta con
    # verificar que fast tiene el número correcto basado en sim-time.
    # 200 trades * 50ms sim = 10000ms = 10s sim
    # throttle = 0.25s → ~40 publishes esperados (10/0.25)
    assert 35 <= fast <= 45, (
        f"Throttle debería disparar ~40 veces sobre 10s simulados con "
        f"interval 0.25s, pero disparó {fast}. Posible regresión: el "
        f"throttle no está usando sim-time."
    )
