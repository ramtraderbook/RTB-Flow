"""El scorecard debe sobrevivir a un reinicio del backend.

Contexto (2026-08-03): `save_ai_analysis` excluye `snapshot` del JSON persistido
porque pesa ~750 indicadores. El scorecard necesita de ahí UN solo dato —
`price_last`, el precio de referencia del análisis anterior— así que tras un
reinicio el historial se recargaba sin él y el veredicto salía `SIN_DATOS`.

Con el guard viejo de 48h el impacto era chico. Con la ventana de 168h del
horizonte swing es sistemático: un call de una semana atraviesa reinicios casi
con certeza, y el scorecard es justamente la parte que dice si el análisis acertó.

La solución es un anclaje mínimo (`scorecard_anchor`) que SÍ se persiste. Estos
tests fijan el round-trip completo: generar → persistir → reiniciar → evaluar.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest


def _make_module(rest_client=None):
    from backend.ai_analysis.module import AIAnalysisModule

    with patch("backend.ai_analysis.module.LLMAnalysisClient"):
        return AIAnalysisModule(
            registry=MagicMock(), dom_store=MagicMock(), db=None, rest_client=rest_client,
        )


def _rest_with_klines(high="96420", low="94200"):
    """REST client que devuelve el recorrido real — el camino de producción.

    Sin klines el scorecard degrada a modo discreto y NUNCA puede afirmar un
    acierto limpio (ver `test_ai_scorecard.py`). Estos tests miden el anclaje,
    no la degradación, así que le dan el recorrido real.
    """
    from unittest.mock import AsyncMock

    rest = MagicMock()
    rest.get_klines = AsyncMock(return_value=[[0, "95000", high, low, "96000"]])
    return rest


def _analysis(price_then=94900.0, age_hours=2.0, with_snapshot=True, with_anchor=True):
    """Análisis previo con el shape real que produce `generate_analysis`."""
    ts = (datetime.now(timezone.utc) - timedelta(hours=age_hours)).isoformat()
    entry = {
        "generated_at": ts,
        "executive": {
            "direction": "LARGOS",
            "entry": "94.800",
            "stop_loss": "93.500",
            "invalidation": "93.000",
        },
    }
    if with_snapshot:
        entry["snapshot"] = {"price_last": price_then, "collected_at": ts}
    if with_anchor:
        entry["scorecard_anchor"] = {"price_last": price_then, "collected_at": ts}
    return entry


# ── El bug: sin anclaje y sin snapshot no hay veredicto ──────────────────────

def test_without_anchor_a_restarted_analysis_yields_sin_datos():
    """Reproduce el estado previo al arreglo: así se veía tras cada reinicio."""
    async def run():
        module = _make_module()
        module._last_analysis = _analysis(with_snapshot=False, with_anchor=False)
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result["verdict"] == "SIN_DATOS"

    asyncio.run(run())


def test_anchor_alone_is_enough_to_produce_a_verdict():
    """EL ARREGLO: sin `snapshot` (el estado post-restart) el anclaje alcanza."""
    async def run():
        module = _make_module(rest_client=_rest_with_klines())
        module._last_analysis = _analysis(with_snapshot=False, with_anchor=True)
        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result["verdict"] != "SIN_DATOS"
        assert result["mode"] == "klines"
        assert result["verdict"] == "ACIERTO"  # 94.900 → 96.000, mínimo real 94.200 > SL
        assert result["direction_correct"] is True

    asyncio.run(run())


def test_restart_without_klines_degrades_to_partial_not_a_false_acierto():
    """El anclaje NO puede convertir un 'no sé' en un acierto confiado.

    Escenario real: reiniciás el backend y además falla el fetch de klines. Ahora
    hay precio de referencia (el anclaje) pero NO hay recorrido. Antes del arreglo
    esto daba SIN_DATOS por falta de precio; el riesgo era cambiarlo por un
    ACIERTO que afirma "sin tocar el stop loss" sin poder verlo. Debe dar PARCIAL.
    """
    async def run():
        module = _make_module(rest_client=None)  # sin klines
        module._last_analysis = _analysis(with_snapshot=False, with_anchor=True)
        result = await module._evaluate_prev_scorecard(current_price=96000.0)

        assert result["mode"] == "discrete"
        assert result["verdict"] == "PARCIAL"
        assert result["sl_hit"] is None
        assert "no se pudo verificar" in result["detail"].lower()

    asyncio.run(run())


def test_snapshot_still_wins_when_present():
    """En memoria nada cambia: el snapshot sigue siendo la fuente primaria.

    Se le pone al anclaje un precio ABSURDO: si el resultado lo usara, el
    veredicto se invertiría. Debe seguir mandando el snapshot.
    """
    async def run():
        module = _make_module(rest_client=_rest_with_klines())
        entry = _analysis(price_then=94900.0)
        entry["scorecard_anchor"]["price_last"] = 999_000.0  # veneno
        module._last_analysis = entry

        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result["verdict"] == "ACIERTO"  # con el veneno daría FALLO

    asyncio.run(run())


def test_corrupt_anchor_type_does_not_crash():
    """Una fila corrupta puede traer un string donde esperamos un dict.

    `.get()` sobre un string es AttributeError. El guard es por TIPO, no por valor.
    """
    async def run():
        module = _make_module(rest_client=_rest_with_klines())
        entry = _analysis(with_snapshot=False)
        entry["scorecard_anchor"] = '{"price_last": 94900.0}'  # doble-encodeado
        module._last_analysis = entry

        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result["verdict"] == "SIN_DATOS"  # degrada, no explota

    asyncio.run(run())


def test_stringified_price_is_coerced_not_exploded():
    """`json.dumps(default=str)` puede persistir un numérico raro como string.

    Un string pasa el guard `is None` de evaluate_scenario y revienta recién al
    comparar. Se coacciona antes.
    """
    async def run():
        module = _make_module(rest_client=_rest_with_klines())
        entry = _analysis(with_snapshot=False)
        entry["scorecard_anchor"]["price_last"] = "94900.0"
        module._last_analysis = entry

        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result["verdict"] == "ACIERTO"

    asyncio.run(run())


def test_klines_window_starts_at_observation_not_at_generation():
    """La ventana arranca cuando se OBSERVÓ el precio, no cuando terminó el LLM.

    `generated_at` se estampa después de la llamada al modelo (25-60s). Si la
    ventana arrancara ahí, el primer tramo del recorrido quedaría afuera del
    high/low y un toque temprano de SL sería invisible.
    """
    async def run():
        rest = _rest_with_klines()
        module = _make_module(rest_client=rest)

        observed = datetime.now(timezone.utc) - timedelta(hours=3)
        generated = observed + timedelta(minutes=1)
        entry = _analysis(with_snapshot=False)
        entry["generated_at"] = generated.isoformat()
        entry["scorecard_anchor"]["collected_at"] = observed.isoformat()
        module._last_analysis = entry

        await module._evaluate_prev_scorecard(current_price=96000.0)

        start_ms = rest.get_klines.await_args.kwargs["start_ms"]
        assert start_ms == int(observed.timestamp() * 1000)
        assert start_ms < int(generated.timestamp() * 1000)

    asyncio.run(run())


def test_anchor_with_null_price_does_not_fabricate_a_verdict():
    """Un anclaje presente pero vacío no debe inventar un precio de referencia."""
    async def run():
        module = _make_module()
        entry = _analysis(with_snapshot=False)
        entry["scorecard_anchor"] = {"price_last": None, "collected_at": None}
        module._last_analysis = entry

        result = await module._evaluate_prev_scorecard(current_price=96000.0)
        assert result["verdict"] == "SIN_DATOS"

    asyncio.run(run())


# ── Round-trip real por SQLite (el escenario que importa) ────────────────────

@pytest.mark.asyncio
async def test_full_restart_roundtrip_through_sqlite(tmp_path):
    """El test que vale: generar → persistir → 'reiniciar' → evaluar.

    Usa la Database real contra un archivo temporal. Si `save_ai_analysis`
    volviera a excluir el anclaje, o `initialize()` no lo recargara, este test
    cae con SIN_DATOS.
    """
    from backend.storage.database import Database

    db = Database(str(tmp_path / "roundtrip.db"))
    await db.connect()
    try:
        analysis = _analysis(price_then=94900.0, age_hours=30.0)
        analysis["snapshot"]["ruido"] = list(range(500))  # el peso que NO debe persistirse
        await db.save_ai_analysis(analysis)

        # ── Reinicio: instancia nueva, memoria vacía, historial desde disco ──
        restarted = _make_module(rest_client=_rest_with_klines())
        restarted._db = db
        await restarted.initialize()

        assert restarted._last_analysis is not None
        # El snapshot NO sobrevive (es el punto del slim)...
        assert "snapshot" not in restarted._last_analysis
        # ...pero el anclaje sí.
        assert restarted._last_analysis["scorecard_anchor"]["price_last"] == 94900.0

        verdict = await restarted._evaluate_prev_scorecard(current_price=96000.0)
        assert verdict is not None
        assert verdict["verdict"] == "ACIERTO"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_legacy_rows_without_anchor_degrade_cleanly(tmp_path):
    """Las filas guardadas ANTES del arreglo no tienen anclaje.

    Deben degradar a SIN_DATOS sin romper — nunca un KeyError ni un veredicto
    inventado.
    """
    from backend.storage.database import Database

    db = Database(str(tmp_path / "legacy.db"))
    await db.connect()
    try:
        await db.save_ai_analysis(_analysis(age_hours=30.0, with_anchor=False))

        restarted = _make_module(rest_client=_rest_with_klines())
        restarted._db = db
        await restarted.initialize()

        verdict = await restarted._evaluate_prev_scorecard(current_price=96000.0)
        assert verdict["verdict"] == "SIN_DATOS"
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_generate_analysis_actually_writes_the_anchor():
    """El eslabón que faltaba: que `generate_analysis` PRODUZCA el anclaje.

    Los tests de round-trip arman el dict a mano, así que pasarían aunque
    `generate_analysis` nunca escribiera `scorecard_anchor`. Este lo maneja de
    punta a punta con todo lo externo mockeado.
    """
    from unittest.mock import AsyncMock
    from backend.ai_analysis.module import AIAnalysisModule

    with patch("backend.ai_analysis.module.LLMAnalysisClient"):
        module = AIAnalysisModule(registry=MagicMock(), dom_store=MagicMock(), db=None)

    module.collector = MagicMock()
    module.collector.collect.return_value = {
        "price_last": 94900.0,
        "collected_at": "2026-08-03T12:00:00+00:00",
        "data_gaps": [], "used_indicators": [], "omitted_indicators": [],
    }
    module.dom_store.get_indicators.return_value = {"dom_levels": []}

    response = MagicMock()
    response.text = "PASO 1 — a\nPASO 4 — PLAN\nDirección: LARGOS\nRESUMEN EJECUTIVO\nx"
    for attr, val in (
        ("model", "t"), ("provider", "t"), ("input_tokens", 1), ("output_tokens", 1),
        ("total_tokens", 2), ("estimated_cost_usd", 0.0), ("latency_ms", 1.0),
        ("temperature", 0.5),
    ):
        setattr(response, attr, val)
    module.claude_client = AsyncMock()
    module.claude_client.analyze = AsyncMock(return_value=response)

    result = await module.generate_analysis(use_memory=False)

    assert result["scorecard_anchor"]["price_last"] == 94900.0
    assert result["scorecard_anchor"]["collected_at"] == "2026-08-03T12:00:00+00:00"


@pytest.mark.asyncio
async def test_anchor_is_tiny_compared_to_the_snapshot_it_replaces(tmp_path):
    """El anclaje reemplaza al snapshot, no lo reintroduce por la puerta de atrás.

    Si alguien "arreglara" esto persistiendo el snapshot entero, el JSON crecería
    órdenes de magnitud. El anclaje son dos campos.
    """
    from backend.storage.database import Database
    import json

    db = Database(str(tmp_path / "size.db"))
    await db.connect()
    try:
        analysis = _analysis()
        analysis["snapshot"]["ruido"] = {f"indicador_{i}": i * 1.5 for i in range(750)}
        await db.save_ai_analysis(analysis)

        rows = await db.load_ai_analysis_history()
        persisted = json.dumps(rows[0]["analysis"])
        full = json.dumps(analysis, default=str)

        assert len(persisted) < len(full) / 5, "el snapshot se coló en el JSON persistido"
        assert rows[0]["analysis"]["scorecard_anchor"]["price_last"] == 94900.0
    finally:
        await db.close()
