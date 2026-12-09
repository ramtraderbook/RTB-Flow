"""C2/C5 — el gate de lag de /health/hot-path debe ver stalls SOSTENIDOS.

H6 hizo que el sampler fino de 100ms ([LOOP-LAG]) alimente `record_sample`,
pero eso también hizo que `current_lag_ms` se sobreescriba con un valor
casi-0 ~100ms después de terminar cualquier stall: un gate que solo lee
`current_lag_ms > 5000` quedaba ciego a un stall real de ≥5s que terminó
150ms antes del poll. El gate ahora lee el peak RECIENTE (`recent_max_lag_ms`,
ventana con decay), así el estado degradado es observable durante una ventana
usable — sin que un spike benigno de 100ms dispare healthy=false.

C5: `record_sample()` también debe incrementar `sample_count` — sin eso,
`stats()["sample_count"]` subcontaba ~20× las muestras que alimentaron los
valores de lag expuestos.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from backend.api import routes
from backend.utils.eventloop_monitor import EventLoopMonitor


class _FakeState:
    """Estado mínimo para get_hot_path_health: solo el monitor importa acá."""

    def __init__(self, monitor: EventLoopMonitor) -> None:
        self.eventloop_monitor = monitor
        self.signal_engine = None
        self.ws_manager = None
        self.indicator_scheduler = SimpleNamespace(
            node_health_state=lambda: {'fresh': True, 'age_ms': 0, 'last_trade_ts_ms': None, 'seq': 1},
            _node_client=None,
        )


def _health_after_samples(samples: list[float]) -> dict:
    """Arranca el monitor, alimenta muestras y consulta el endpoint."""

    async def scenario() -> dict:
        monitor = EventLoopMonitor(interval_s=2.0)
        await monitor.start()
        try:
            for lag_ms in samples:
                monitor.record_sample(lag_ms)
            routes.set_app_state(_FakeState(monitor))
            try:
                return await routes.get_hot_path_health()
            finally:
                routes.set_app_state(None)
        finally:
            await monitor.stop()

    return asyncio.run(scenario())


def test_ended_stall_still_degrades_health_within_recent_window() -> None:
    """Un stall ≥5s que terminó (la muestra siguiente lo sobreescribió con
    casi-0) debe seguir reportando healthy=false — no solo durante los
    ~100ms previos a la próxima muestra del sampler."""
    payload = _health_after_samples([6200.0, 0.8])

    assert payload["healthy"] is False
    assert any("Event loop lag" in issue for issue in payload["issues"]), (
        f"esperaba issue de lag, issues={payload['issues']}"
    )


def test_benign_100ms_spike_does_not_degrade_health() -> None:
    """Un spike benigno de ~100ms NO debe voltear healthy=false."""
    payload = _health_after_samples([120.0, 0.8])

    assert payload["healthy"] is True
    assert not any("Event loop lag" in issue for issue in payload["issues"])


def test_recent_max_decays_after_window_but_session_max_persists() -> None:
    """El peak reciente decae pasada la ventana (para no dejar el health
    degradado para siempre por un stall viejo); el peak de sesión
    (`max_lag_ms`) se conserva como registro histórico."""

    async def scenario() -> None:
        monitor = EventLoopMonitor(interval_s=2.0, recent_window_s=0.05)
        monitor.record_sample(6200.0)
        assert monitor.stats()["recent_max_lag_ms"] >= 6000.0

        await asyncio.sleep(0.1)
        monitor.record_sample(0.8)

        stats = monitor.stats()
        assert stats["recent_max_lag_ms"] < 5000.0, "el peak reciente debe decaer"
        assert stats["max_lag_ms"] >= 6000.0, "el peak de sesión se conserva"

    asyncio.run(scenario())


def test_record_sample_increments_sample_count() -> None:
    """C5: las muestras externas (sampler 100ms de [LOOP-LAG]) también deben
    contar en `sample_count` — alimentan los mismos valores de lag."""
    monitor = EventLoopMonitor(interval_s=2.0)
    before = monitor.stats()["sample_count"]

    monitor.record_sample(1.0)
    monitor.record_sample(2.0)

    assert monitor.stats()["sample_count"] == before + 2


def test_hot_path_health_exposes_instance_identity(monkeypatch) -> None:
    """Identity gate del supervisor: el endpoint debe devolver el token de
    instancia inyectado por env al lanzar ESTE uvicorn (+ el pid del proceso)
    para que un probe indeterminado pueda probar identidad sin netstat."""
    import os

    monkeypatch.setenv("RTB_BACKEND_INSTANCE_TOKEN", "tok-test-1234")
    payload = _health_after_samples([0.8])

    assert payload["instance_token"] == "tok-test-1234"
    assert payload["pid"] == os.getpid()


def test_hot_path_health_instance_token_none_without_env(monkeypatch) -> None:
    """Backend lanzado a mano (sin supervisor): el campo existe y es None —
    el gate del supervisor lo trata como identidad no demostrable."""
    monkeypatch.delenv("RTB_BACKEND_INSTANCE_TOKEN", raising=False)
    payload = _health_after_samples([0.8])

    assert payload["instance_token"] is None
