"""Tests de integración del scorecard en AIAnalysisModule."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch


def _make_module(rest_client=None):
    from backend.ai_analysis.module import AIAnalysisModule

    with patch("backend.ai_analysis.module.LLMAnalysisClient"):
        module = AIAnalysisModule(
            registry=MagicMock(),
            dom_store=MagicMock(),
            db=None,
            rest_client=rest_client,
        )
    return module


def _prev_analysis(direction="LARGOS", price_then=94900.0, age_hours=2.0):
    """Crea un análisis previo con timestamp dinámico para evitar que el age guard lo filtre."""
    recent_ts = (datetime.now(timezone.utc) - timedelta(hours=age_hours)).isoformat()
    return {
        "generated_at": recent_ts,
        "executive": {
            "direction": direction,
            "entry": "94.800",
            "stop_loss": "93.500",
            "invalidation": "93.000",
        },
        "snapshot": {"price_last": price_then},
    }


def test_scorecard_uses_klines_when_rest_available():
    async def run():
        # klines: [open_time, open, high, low, close, ...]
        rest = MagicMock()
        rest.get_klines = AsyncMock(return_value=[
            [0, "95000", "96420", "94200", "96000"],
            [0, "96000", "96500", "95800", "96000"],
        ])
        module = _make_module(rest_client=rest)
        module._last_analysis = _prev_analysis()

        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is not None
        assert result["mode"] == "klines"
        assert result["verdict"] == "ACIERTO"
        assert result["sl_hit"] is False
        rest.get_klines.assert_awaited_once()

    asyncio.run(run())


def test_scorecard_degrades_when_klines_fail():
    async def run():
        rest = MagicMock()
        rest.get_klines = AsyncMock(side_effect=RuntimeError("network down"))
        module = _make_module(rest_client=rest)
        module._last_analysis = _prev_analysis()

        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is not None
        assert result["mode"] == "discrete"  # cayó a puntos discretos sin romper

    asyncio.run(run())


def test_scorecard_none_without_rest_client():
    async def run():
        module = _make_module(rest_client=None)
        module._last_analysis = _prev_analysis()
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        # Sin rest_client igual evalúa en modo discreto (no None)
        assert result is not None
        assert result["mode"] == "discrete"

    asyncio.run(run())


def test_scorecard_none_without_prev_analysis():
    async def run():
        module = _make_module()
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is None

    asyncio.run(run())


# ── FIX 2: age guard ─────────────────────────────────────────────────────────

def test_scorecard_returns_none_when_analysis_older_than_memory_limit():
    """Un análisis más viejo que el límite de memoria devuelve None (FIX 2).

    El límite pasó de 48h fijas a `settings.ai_analysis_memory_max_age_hours`
    (168h por default) cuando el módulo se reorientó a horizonte swing: un call a
    días de vista no se puede evaluar ni descartar a las 48h. El test se ancla al
    setting, no al número, para que siga midiendo el GUARD y no la constante.
    """
    from backend.config import settings

    async def run():
        module = _make_module(rest_client=None)
        module._last_analysis = _prev_analysis(
            age_hours=settings.ai_analysis_memory_max_age_hours + 1.0
        )
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is None

    asyncio.run(run())


def test_scorecard_accepts_analysis_within_memory_limit():
    """Un análisis dentro del límite no debe ser filtrado por el age guard.

    Se usa el límite menos una hora: con el horizonte swing (168h) esto cubre
    justamente el rango que antes el guard de 48h descartaba de más.
    """
    from backend.config import settings

    async def run():
        module = _make_module(rest_client=None)
        module._last_analysis = _prev_analysis(
            age_hours=settings.ai_analysis_memory_max_age_hours - 1.0
        )
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is not None

    asyncio.run(run())


def test_scorecard_accepts_analysis_older_than_legacy_48h_limit():
    """Guard de regresión del cambio a swing: 72h ya NO se descarta.

    Antes del horizonte swing, un análisis de 72h moría en el guard de 48h. Si
    alguien revierte el límite a 48h sin querer, este test lo detecta.
    """
    async def run():
        module = _make_module(rest_client=None)
        module._last_analysis = _prev_analysis(age_hours=72.0)
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is not None

    asyncio.run(run())


# ── FIX 3: no fabricate price_then from entry level ──────────────────────────

def test_scorecard_sin_datos_when_price_last_absent():
    """Si el snapshot no tiene price_last, el veredicto debe ser SIN_DATOS (FIX 3)."""
    async def run():
        module = _make_module(rest_client=None)
        analysis = _prev_analysis()
        # Remover price_last del snapshot
        analysis["snapshot"] = {}
        module._last_analysis = analysis
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is not None
        assert result["verdict"] == "SIN_DATOS"

    asyncio.run(run())


# ── FIX 4: UTC guard (timestamp naive) ────────────────────────────────────────

def test_scorecard_handles_naive_timestamp():
    """Un timestamp sin tzinfo no debe crashear; debe tratarse como UTC (FIX 4)."""
    async def run():
        module = _make_module(rest_client=None)
        analysis = _prev_analysis()
        # Sobreescribir con timestamp naive (sin +00:00)
        naive_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).replace(tzinfo=None).isoformat()
        assert "+" not in naive_ts, "El timestamp de prueba debe ser naive"
        analysis["generated_at"] = naive_ts
        module._last_analysis = analysis
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is not None  # no crashea; resuelve en modo discreto

    asyncio.run(run())


# ── R2: _extract_prev_summary UTC guard (timestamp naive no debe bypassear age) ─

def test_extract_prev_summary_utc_guard_rejects_old_naive():
    """Un análisis naive más viejo que el límite se descarta, sin bypassear el guard (R2).

    El punto del test es el guard de UTC (un timestamp naive no debe restar contra
    un aware y tirar TypeError, ni saltarse la verificación de antigüedad). La edad
    se deriva del setting para que siga siendo "viejo" si el límite cambia.
    """
    from backend.config import settings

    module = _make_module(rest_client=None)
    naive_old = (
        datetime.now(timezone.utc)
        - timedelta(hours=settings.ai_analysis_memory_max_age_hours + 24)
    ).replace(tzinfo=None).isoformat()
    module._last_analysis = {
        "generated_at": naive_old,
        "executive": {"direction": "LARGOS", "sesgo_corto": "x", "sesgo_largo": "y", "invalidation": "z"},
    }
    assert module._extract_prev_summary() is None  # descartado por antigüedad, sin TypeError


# ── R3: fail-closed con timestamp inválido (no bypassear guards) ──────────────

def test_scorecard_fail_closed_on_invalid_timestamp():
    """generated_at no parseable → _evaluate_prev_scorecard devuelve None (R3)."""
    async def run():
        module = _make_module(rest_client=None)
        analysis = _prev_analysis()
        analysis["generated_at"] = "not-a-real-date"
        module._last_analysis = analysis
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is None
    asyncio.run(run())


def test_extract_prev_summary_fail_closed_on_invalid_timestamp():
    """generated_at corrupto → _extract_prev_summary devuelve None, no fail-open (R3)."""
    module = _make_module(rest_client=None)
    module._last_analysis = {
        "generated_at": "GARBAGE",
        "executive": {"direction": "LARGOS", "sesgo_corto": "x", "sesgo_largo": "y", "invalidation": "z"},
    }
    assert module._extract_prev_summary() is None


# ── FIX 7: nuevos tests de integración ───────────────────────────────────────

def test_scorecard_degrades_when_klines_all_malformed():
    """Klines con rows de longitud < 4 → degrada a modo discreto (FIX 4)."""
    async def run():
        rest = MagicMock()
        # Cada row tiene solo 3 elementos: len(k) > 3 es False → ningún high/low extraído
        rest.get_klines = AsyncMock(return_value=[
            [0, "95000", "96420"],  # len=3, no len>3
        ])
        module = _make_module(rest_client=rest)
        module._last_analysis = _prev_analysis()

        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is not None
        assert result["mode"] == "discrete"

    asyncio.run(run())


def test_scorecard_accepts_analysis_at_exactly_the_limit():
    """Un análisis justo por debajo del límite no debe ser filtrado (FIX 7).

    Se resta 1 minuto al límite para evitar una condición de carrera en el borde
    exacto: el timestamp se crea con el límite justo, pero la verificación corre
    milisegundos después y empujaría el age efectivo por encima.
    """
    from backend.config import settings

    async def run():
        module = _make_module(rest_client=None)
        recent_ts = (
            datetime.now(timezone.utc)
            - timedelta(hours=settings.ai_analysis_memory_max_age_hours, minutes=-1)
        ).isoformat()
        analysis = _prev_analysis()
        analysis["generated_at"] = recent_ts
        module._last_analysis = analysis
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is not None

    asyncio.run(run())


def test_scorecard_skips_malformed_row_keeps_valid():
    """Una row malformada mezclada con rows válidas no debe tirar el cálculo (FIX 4)."""
    async def run():
        rest = MagicMock()
        # Primera row: high="x" (no numérico) → se salta; segunda row válida
        rest.get_klines = AsyncMock(return_value=[
            [0, "95000", "x", "y", "95500"],   # high/low no numéricos → skipped
            [0, "95500", "96420", "94200", "96000"],  # válida
        ])
        module = _make_module(rest_client=rest)
        module._last_analysis = _prev_analysis()

        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result is not None
        assert result["mode"] == "klines"      # al menos una row válida → klines
        assert result["verdict"] in ("ACIERTO", "PARCIAL", "FALLO", "EN_CURSO", "SIN_DATOS")

    asyncio.run(run())
