"""Guards del horizonte SWING del AI Analysis Engine.

Contexto del cambio (2026-08-03): el informe IA anclaba la tesis en niveles
pegados al precio. Caso real reportado por el owner: con BTC en $63.896 el
análisis nombró una "resistencia" en $63.900 — $4 de distancia, 0,006%. Para
cuando el trader lee el informe ese nivel ya fue barrido.

Estos tests fijan las tres piezas del arreglo:
  1. `compute_noise_band` — la banda mínima anclada a volatilidad real.
  2. `DOMProcessor` — pisos de distancia y peso; `nearest_*` deja de ser
     "el muro más cercano" y pasa a ser "el estructural más cercano".
  3. `AnalysisPromptBuilder` — muros persistentes como fuente primaria,
     snapshot instantáneo degradado a contexto, y el horizonte swing declarado.

El escenario numérico de los tests es EL DEL REPORTE REAL, no uno inventado:
precio 63.896, muro ask de 489 BTC en 63.900 (ruido), muros de 220 y 250 BTC
en 64.075 y 64.200 (los que el owner quería ver).
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.ai_analysis.dom_processor import DOMProcessor, compute_noise_band
from backend.ai_analysis.prompt_builder import AnalysisPromptBuilder
from backend.ai_analysis.response_parser import AnalysisResponseParser


# ── Escenario real del reporte del owner ─────────────────────────────────────

_PRICE = 63896.0
_DAILY_RANGE = 2000.0
# Banda esperada: max(63896 * 0.001, 2000 * 0.05) = max(63,896 ; 100,0) = 100,0
_EXPECTED_BAND = 100.0


def _reported_levels() -> list[dict]:
    """DOM del caso real + relleno para que el umbral relativo 3x sea alcanzable."""
    levels = [
        {"price": 63900.0, "bid_qty": 0.0,   "ask_qty": 489.0},  # $4  → RUIDO
        {"price": 64075.0, "bid_qty": 0.0,   "ask_qty": 220.0},  # $179 → estructural
        {"price": 64200.0, "bid_qty": 0.0,   "ask_qty": 250.0},  # $304 → estructural
        {"price": 63890.0, "bid_qty": 300.0, "ask_qty": 0.0},    # $6  → RUIDO
        {"price": 63600.0, "bid_qty": 210.0, "ask_qty": 0.0},    # $296 → estructural
    ]
    # 20 niveles de relleno de 5 BTC, dentro del ±5% (60.701 – 67.091)
    for i in range(20):
        levels.append({"price": 63000.0 - i * 10, "bid_qty": 5.0, "ask_qty": 5.0})
    return levels


def _process() -> dict:
    return DOMProcessor().process(
        _reported_levels(),
        _PRICE,
        min_distance_usd=_EXPECTED_BAND,
        min_wall_btc=50.0,
    )


# ── 1. Banda de ruido ─────────────────────────────────────────────────────────

def test_noise_band_matches_hand_computed_value():
    """Verificación independiente: el valor se calcula a mano, no se lee del código.

    max(63.896 × 0,001 ; 2.000 × 0,05) = max(63,896 ; 100,0) = 100,0
    Cap = 63.896 × 0,01 = 638,96 → no aplica.
    """
    assert compute_noise_band(_PRICE, _DAILY_RANGE) == pytest.approx(100.0)


def test_noise_band_falls_back_to_price_pct_without_daily_range():
    """Sin rango diario queda solo el 0,10% del precio: 63.896 × 0,001 = 63,896."""
    assert compute_noise_band(_PRICE, None) == pytest.approx(63.896)


def test_noise_band_is_capped_at_one_pct_of_price():
    """Un rango diario absurdo no puede esconder todo el libro.

    50.000 × 0,05 = 2.500, pero el cap es 63.896 × 0,01 = 638,96.
    """
    assert compute_noise_band(_PRICE, 50000.0) == pytest.approx(638.96)


def test_noise_band_fails_open_on_invalid_price():
    """Sin precio válido no se inventa banda: 0.0 deja pasar todo (fail-open)."""
    assert compute_noise_band(0.0, _DAILY_RANGE) == 0.0
    assert compute_noise_band("no-soy-un-precio", _DAILY_RANGE) == 0.0


def test_noise_band_ignores_non_numeric_daily_range():
    """Un rango no numérico degrada a la fracción del precio, no rompe."""
    assert compute_noise_band(_PRICE, "N/D") == pytest.approx(63.896)


# ── 2. DOMProcessor — pisos de distancia y peso ───────────────────────────────

def test_wall_glued_to_price_is_not_nearest_resistance():
    """EL BUG REPORTADO: el muro de 489 BTC a $4 no puede ser la resistencia.

    Es el muro MÁS GRANDE del libro y el MÁS CERCANO — bajo la lógica vieja
    ganaba por goleada. A días de vista es el precio actual con otro nombre.
    """
    dom = _process()
    nr = dom["nearest_resistance"]
    assert nr is not None
    assert nr["price"] != 63900.0
    assert nr["price"] == 64075.0  # el estructural más cercano


def test_owner_requested_levels_survive_the_filter():
    """Los niveles que el owner pidió ver (64.075 y 64.200) deben quedar."""
    dom = _process()
    prices = {w["price"] for w in dom["structural_ask_walls"]}
    assert prices == {64075.0, 64200.0}


def test_structural_walls_sorted_by_weight_not_distance():
    """El orden es por PESO: 250 BTC antes que 220, aunque 220 esté más cerca."""
    dom = _process()
    qtys = [w["qty"] for w in dom["structural_ask_walls"]]
    assert qtys == sorted(qtys, reverse=True)
    assert dom["structural_ask_walls"][0]["price"] == 64200.0


def test_nearest_support_skips_the_noise_band():
    """El muro BID de 300 BTC a $6 se descarta; gana el de 210 BTC a $296."""
    dom = _process()
    ns = dom["nearest_support"]
    assert ns is not None
    assert ns["price"] == 63600.0


def test_discarded_counters_are_reported_not_silent():
    """Los descartes se cuentan y se exponen — el prompt los declara.

    Dos muros caen por cercanía (ask 63.900 y bid 63.890). Ninguno por tamaño:
    todos los que pasan el 3x relativo superan los 50 BTC.
    """
    dom = _process()
    assert dom["discarded_near_price"] == 2
    assert dom["discarded_light"] == 0
    assert dom["noise_band_usd"] == pytest.approx(100.0)
    assert dom["min_wall_btc"] == pytest.approx(50.0)


def test_light_walls_are_discarded_by_absolute_floor():
    """El umbral 3x es relativo: en un libro delgado deja pasar muros de juguete.

    Acá el promedio ask es bajísimo, así que 12 BTC pasa el 3x — pero 12 BTC no
    sostiene un nivel durante días. El piso absoluto lo corta.
    """
    levels = [{"price": 64500.0, "bid_qty": 0.1, "ask_qty": 12.0}]
    levels += [{"price": 63000.0 - i * 10, "bid_qty": 0.1, "ask_qty": 0.5} for i in range(20)]
    dom = DOMProcessor().process(levels, _PRICE, min_distance_usd=100.0, min_wall_btc=50.0)

    assert any(w["price"] == 64500.0 for w in dom["ask_walls"])  # pasa el 3x relativo
    assert dom["structural_ask_walls"] == []                      # no pasa el piso absoluto
    assert dom["discarded_light"] == 1
    assert dom["nearest_resistance"] is None  # preferimos None a un nivel que no sostiene


def test_structural_selection_scans_all_walls_not_just_top5():
    """Regresión: si los 5 muros más grandes están pegados al precio, el top-5
    por qty no puede ser el universo de la selección estructural — el 6º muro,
    más chico pero lejos, sigue siendo el único nivel válido."""
    # Los tamaños se eligen para que TODOS pasen el umbral relativo 3x:
    # promedio = (5×200 + 150 + 40×1) / 46 = 25,87 → 3x = 77,6.
    # Así el test aísla la variable que quiere medir (el recorte a top-5),
    # sin que el 3x descarte el muro lejano por efecto secundario.
    levels = [
        {"price": _PRICE + 5 + i, "bid_qty": 0.1, "ask_qty": 200.0 - i} for i in range(5)
    ]
    levels.append({"price": 64500.0, "bid_qty": 0.1, "ask_qty": 150.0})
    levels += [{"price": 63000.0 - i * 10, "bid_qty": 0.1, "ask_qty": 1.0} for i in range(40)]

    dom = DOMProcessor().process(levels, _PRICE, min_distance_usd=100.0, min_wall_btc=50.0)

    # El top-5 por qty son los cinco pegados al precio...
    assert all(w["price"] < 64000.0 for w in dom["ask_walls"])
    # ...y aun así el estructural aparece.
    assert [w["price"] for w in dom["structural_ask_walls"]] == [64500.0]


def test_zero_floors_preserve_legacy_behaviour():
    """Sin pisos, la selección estructural equivale al comportamiento histórico.

    Garantiza que los pisos son una POLÍTICA, no una reescritura de la detección:
    quien pase 0/0 obtiene lo de antes.
    """
    dom = DOMProcessor().process(_reported_levels(), _PRICE, 0.0, 0.0)
    assert dom["nearest_resistance"]["price"] == 63900.0
    assert dom["discarded_near_price"] == 0
    assert dom["discarded_light"] == 0


def test_empty_result_carries_the_new_keys():
    """El resultado vacío debe tener el mismo shape — nada de KeyError río abajo."""
    dom = DOMProcessor().process([], _PRICE)
    for key in (
        "structural_bid_walls", "structural_ask_walls",
        "noise_band_usd", "min_wall_btc",
        "discarded_near_price", "discarded_light",
    ):
        assert key in dom


# ── 3. Prompt — muros persistentes y horizonte ───────────────────────────────

_PERSISTENT = {
    "analysis_period_hours": 168,
    "total_snapshots": 4820,
    "analysis_quality": "HIGH",
    "persistent_bid_walls": [
        {
            "price": 62400.0, "avg_bid_qty": 180.0, "max_bid_qty": 402.0,
            "persistence_pct": 78.2, "distance_pct": -2.34,
            "first_seen_hours_ago": 31.4, "is_new": False, "direction": "BELOW",
        },
    ],
    "persistent_ask_walls": [
        # Deliberadamente desordenados: el analyzer los entrega por CERCANÍA.
        {
            "price": 64075.0, "avg_ask_qty": 120.0, "max_ask_qty": 260.0,
            "persistence_pct": 41.0, "distance_pct": 0.28,
            "first_seen_hours_ago": 6.1, "is_new": False, "direction": "ABOVE",
        },
        {
            "price": 65500.0, "avg_ask_qty": 340.0, "max_ask_qty": 610.0,
            "persistence_pct": 88.5, "distance_pct": 2.51,
            "first_seen_hours_ago": 96.0, "is_new": False, "direction": "ABOVE",
        },
    ],
}


def _build_prompt(persistent_walls=None) -> str:
    snap = {"price_last": _PRICE, "price_range_daily": _DAILY_RANGE}
    _, user_prompt = AnalysisPromptBuilder().build(
        snap, _process(), persistent_walls=persistent_walls
    )
    return user_prompt


def test_prompt_renders_persistent_walls_as_primary_source():
    prompt = _build_prompt(_PERSISTENT)
    assert "DOM — MUROS PERSISTENTES (FUENTE PRIMARIA DE NIVELES)" in prompt
    assert "65.500" in prompt          # muro de 340 BTC / 88,5% / 96h
    assert "88,5%" in prompt           # persistencia en formato europeo
    assert "Calidad: HIGH" in prompt


def test_prompt_orders_persistent_walls_by_weight_not_proximity():
    """El analyzer devuelve por cercanía; el prompt debe reordenar por peso.

    Si no se reordena, el modelo vuelve a leer primero el nivel más cercano —
    exactamente el sesgo que este cambio vino a corregir.
    """
    prompt = _build_prompt(_PERSISTENT)
    assert prompt.index("65.500") < prompt.index("64.075")


def test_prompt_declares_the_noise_band_and_discards():
    prompt = _build_prompt(_PERSISTENT)
    assert "BANDA DE RUIDO" in prompt
    assert "Descartados por cercanía: 2" in prompt


def test_prompt_demotes_live_snapshot_to_context():
    """El snapshot instantáneo ya no puede presentarse como nivel operable."""
    prompt = _build_prompt(_PERSISTENT)
    assert "DOM — ESTADO INSTANTÁNEO (contexto, NO niveles del plan)" in prompt
    assert "Soporte inmediato" not in prompt
    assert "Resistencia inmediata" not in prompt
    assert "Soporte estructural más cercano" in prompt


def test_prompt_without_history_says_so_instead_of_going_silent():
    """Sin historial, el prompt instruye explícitamente — no deja un hueco mudo.

    Un hueco silencioso haría que el modelo rellene con el snapshot instantáneo,
    que es justo lo que no queremos.
    """
    prompt = _build_prompt(None)
    assert "Sin historial de profundidad disponible" in prompt
    assert "NO sustituyas esta ausencia" in prompt


def test_prompt_declares_swing_horizon():
    prompt = _build_prompt(_PERSISTENT)
    assert "HORIZONTE DE ESTE ANÁLISIS" in prompt
    assert "SWING" in prompt
    assert "1W / 1M primero" in prompt


def test_system_prompt_carries_the_distance_rule():
    system_prompt, _ = AnalysisPromptBuilder().build({}, {})
    assert "REGLA 6" in system_prompt
    assert "HORIZONTE SWING Y DISTANCIA MÍNIMA DE NIVELES" in system_prompt
    assert "BANDA DE RUIDO" in system_prompt
    assert "Horizonte de validez" in system_prompt


def test_prompt_builds_without_dom_or_persistence():
    """Arranque en frío: sin DOM ni historial el prompt se construye igual."""
    _, prompt = AnalysisPromptBuilder().build({"price_last": _PRICE}, {})
    assert "Análisis BTCUSDT" in prompt


# ── 4. Parser — horizonte de validez ──────────────────────────────────────────

def _parse(step4: str = "", summary: str = "") -> dict:
    raw = (
        "PASO 1 — a\nPASO 2 — b\nPASO 3 — c\n"
        f"PASO 4 — PLAN DE ACCIÓN OPERATIVO\n{step4}\n"
        "PASO 5 — TWEETS DE ANÁLISIS\nx\n"
        f"RESUMEN EJECUTIVO\n{summary}\n"
    )
    return AnalysisResponseParser().parse(raw)["executive"]


def test_validity_horizon_parsed_from_step4():
    exec_data = _parse(step4="Dirección: LARGOS\nHorizonte de validez: 5-7 días\n")
    assert exec_data["validity_horizon"] == "5-7 días"


def test_validity_horizon_from_summary_wins_over_step4():
    """El resumen es la tabla canónica que el trader copia — manda sobre el paso 4."""
    exec_data = _parse(
        step4="Dirección: LARGOS\nHorizonte de validez: 3 días\n",
        summary="⏳ Horizonte de validez: 8 días\n",
    )
    assert exec_data["validity_horizon"] == "8 días"


def test_validity_horizon_absent_is_empty_not_missing():
    """Un modelo que no lo declare deja el campo vacío, nunca ausente."""
    exec_data = _parse(step4="Dirección: ESPERAR\n")
    assert exec_data["validity_horizon"] == ""


# ── 5. Módulo — wiring del analyzer de persistencia ──────────────────────────

def _make_module(wall_analyzer=None, dom_levels=None):
    """AIAnalysisModule con registry/dom_store mockeados."""
    from backend.ai_analysis.module import AIAnalysisModule

    depth_module = MagicMock()
    depth_module.wall_persistence = wall_analyzer
    registry = MagicMock()
    registry.get_module.return_value = depth_module

    dom_store = MagicMock()
    dom_store.get_indicators.return_value = {"dom_levels": dom_levels or _reported_levels()}

    with patch("backend.ai_analysis.module.LLMAnalysisClient"):
        return AIAnalysisModule(
            registry=registry, dom_store=dom_store, db=None, rest_client=None
        )


def test_module_derives_noise_band_from_daily_range(monkeypatch):
    """`_process_dom` ancla la banda al rango diario del snapshot, no a un $ fijo.

    El piso de peso se pinea explícitamente: leerlo del `.env` haría que un
    override del operador (AI_ANALYSIS_DOM_MIN_WALL_BTC) rompiera el test sin
    que haya una regresión real.
    """
    from backend.config import settings

    monkeypatch.setattr(settings, "ai_analysis_dom_min_wall_btc", 50.0)
    module = _make_module()
    dom = module._process_dom({"price_last": _PRICE, "price_range_daily": _DAILY_RANGE})
    assert dom["noise_band_usd"] == pytest.approx(100.0)
    assert dom["nearest_resistance"]["price"] == 64075.0


def test_module_fetches_persistent_walls_with_configured_window(monkeypatch):
    """Los settings se pinean: un override del `.env` fuera de rango dispararía el
    clamp y rompería la aserción sin que haya regresión real."""
    from backend.config import settings

    monkeypatch.setattr(settings, "ai_analysis_persistent_walls_hours", 168)
    monkeypatch.setattr(settings, "ai_analysis_persistent_walls_range_pct", 3.0)

    analyzer = MagicMock()
    analyzer.analyze = AsyncMock(return_value=_PERSISTENT)
    module = _make_module(wall_analyzer=analyzer)

    result = asyncio.run(module._fetch_persistent_walls(_PRICE))

    assert result == _PERSISTENT
    analyzer.analyze.assert_awaited_once_with(
        hours_back=168, current_price=_PRICE, price_range_pct=3.0,
    )


def test_module_fails_soft_when_analyzer_missing():
    """Sin analyzer (recorder no listo) el análisis sigue: devuelve None, no rompe."""
    module = _make_module(wall_analyzer=None)
    assert asyncio.run(module._fetch_persistent_walls(_PRICE)) is None


def test_module_fails_soft_when_analyzer_raises():
    analyzer = MagicMock()
    analyzer.analyze = AsyncMock(side_effect=RuntimeError("db locked"))
    module = _make_module(wall_analyzer=analyzer)
    assert asyncio.run(module._fetch_persistent_walls(_PRICE)) is None


def test_module_skips_persistence_without_price():
    """Sin precio de referencia el analyzer ni se llama (devolvería basura)."""
    analyzer = MagicMock()
    analyzer.analyze = AsyncMock(return_value=_PERSISTENT)
    module = _make_module(wall_analyzer=analyzer)

    assert asyncio.run(module._fetch_persistent_walls(None)) is None
    assert asyncio.run(module._fetch_persistent_walls(0)) is None
    analyzer.analyze.assert_not_awaited()


def test_analyzer_is_resolved_lazily_not_cached():
    """DepthModule asigna `wall_persistence` recién cuando el recorder está listo.

    Cachear el None del arranque dejaría el bloque de persistencia apagado para
    toda la vida del proceso — el peor modo de falla: silencioso y permanente.
    """
    analyzer = MagicMock()
    analyzer.analyze = AsyncMock(return_value=_PERSISTENT)
    module = _make_module(wall_analyzer=None)

    assert asyncio.run(module._fetch_persistent_walls(_PRICE)) is None

    module.registry.get_module.return_value.wall_persistence = analyzer
    assert asyncio.run(module._fetch_persistent_walls(_PRICE)) == _PERSISTENT


def _snapshot_module():
    analyzer = MagicMock()
    analyzer.analyze = AsyncMock(return_value=_PERSISTENT)
    module = _make_module(wall_analyzer=analyzer)
    module.collector = MagicMock()
    module.collector.collect.return_value = {
        "price_last": _PRICE, "price_range_daily": _DAILY_RANGE, "data_gaps": [],
    }
    return module, analyzer


def test_snapshot_opt_in_shows_exactly_what_the_model_gets():
    module, _ = _snapshot_module()
    payload = asyncio.run(module.get_snapshot_only(include_persistence=True))

    assert payload["persistent_walls"] == _PERSISTENT
    assert payload["dom_analysis"]["noise_band_usd"] == pytest.approx(100.0)
    assert payload["confidence_metadata"]["persistent_depth"]["status"] == "READY"


def test_snapshot_skips_the_expensive_query_by_default():
    """`/snapshot` no tiene throttle (a diferencia de `/generate`).

    Dejar la agregación SQLite de 168h siempre activa convierte un endpoint de
    debug en un amplificador: cualquier refresh automático la re-dispara sin
    límite. Debe ser opt-in.
    """
    module, analyzer = _snapshot_module()
    payload = asyncio.run(module.get_snapshot_only())

    analyzer.analyze.assert_not_awaited()
    assert payload["persistent_walls"] is None
    # Y no se miente sobre el estado: no se consultó ≠ falta.
    assert payload["confidence_metadata"]["persistent_depth"]["status"] == "NOT_QUERIED"


# ── 6. Correcciones de la ronda de Judgment Day ──────────────────────────────

def test_nearest_structural_is_the_closest_not_the_heaviest_of_the_top5():
    """F2: con 6+ muros estructurales de un lado, el más cercano puede ser el más
    chico. Elegirlo del top-5 POR PESO reportaría un muro mucho más lejos como
    'el más cercano' — el mismo error de ordenar-antes-de-filtrar que el archivo
    ya evita para la banda de ruido."""
    # 6 muros bid estructurales; el más cercano (63.700) es el más liviano.
    # Promedio bid = (150+300+290+280+270+260 + 40×1) / 46 = 34,6 → 3x = 103,7:
    # los seis pasan el umbral relativo, así que el test mide SOLO el recorte.
    levels = [
        {"price": 63700.0, "bid_qty": 150.0, "ask_qty": 0.1},  # más cercano, más chico
        {"price": 63500.0, "bid_qty": 300.0, "ask_qty": 0.1},
        {"price": 63400.0, "bid_qty": 290.0, "ask_qty": 0.1},
        {"price": 63300.0, "bid_qty": 280.0, "ask_qty": 0.1},
        {"price": 63200.0, "bid_qty": 270.0, "ask_qty": 0.1},
        {"price": 63100.0, "bid_qty": 260.0, "ask_qty": 0.1},
    ]
    levels += [{"price": 62000.0 - i * 10, "bid_qty": 1.0, "ask_qty": 0.1} for i in range(40)]

    dom = DOMProcessor().process(levels, _PRICE, min_distance_usd=100.0, min_wall_btc=50.0)

    # El top-5 publicado sigue siendo por peso y NO contiene al más cercano...
    assert 63700.0 not in {w["price"] for w in dom["structural_bid_walls"]}
    # ...pero el "más cercano" sí es el genuinamente más cercano.
    assert dom["nearest_support"]["price"] == 63700.0


def test_absent_structural_level_is_declared_and_survives_pruning():
    """F1: `_prune_dead_lines` borra líneas con N/D, sin dígitos y sin SÍ/NO.

    Si la ausencia de nivel se renderizara como 'N/D (N/D BTC, N/D)', la
    declaración deliberada desaparecería del prompt y el modelo leería silencio.
    """
    empty = DOMProcessor().process([], _PRICE)
    _, prompt = AnalysisPromptBuilder().build({"price_last": _PRICE}, empty)

    assert "Soporte estructural más cercano: ninguno supera los pisos" in prompt
    assert "Resistencia estructural más cercana: ninguno supera los pisos" in prompt


def test_insufficient_history_uses_the_no_history_branch():
    """F3: el analyzer devuelve un dict TRUTHY con INSUFFICIENT en recorder frío.

    Ramificar por truthiness renderizaría 'se analizó y no calificó nada' y
    perdería la instrucción anti-sustitución justo en el peor estado de datos.
    """
    cold = {
        "analysis_period_hours": 168, "total_snapshots": 0,
        "analysis_quality": "INSUFFICIENT",
        "persistent_bid_walls": [], "persistent_ask_walls": [],
    }
    prompt = _build_prompt(cold)

    assert "Sin historial de profundidad disponible" in prompt
    assert "NO sustituyas esta ausencia" in prompt
    assert "historial insuficiente (0 snapshots" in prompt


def test_persistence_health_reaches_confidence_metadata():
    """F6: si la fuente PRIMARIA cae, tiene que verse en la metadata de confianza,
    no solo en el texto del prompt."""
    from backend.ai_analysis.module import AIAnalysisModule as M

    assert M._persistence_status(None) == "MISSING"
    assert M._persistence_status({"total_snapshots": 0, "analysis_quality": "INSUFFICIENT"}) == "MISSING"
    assert M._persistence_status({"total_snapshots": 100, "analysis_quality": "LOW"}) == "LIMITED"
    assert M._persistence_status({"total_snapshots": 900, "analysis_quality": "MEDIUM"}) == "PARTIAL"
    assert M._persistence_status({"total_snapshots": 4820, "analysis_quality": "HIGH"}) == "READY"


def test_persistent_walls_window_is_clamped_to_the_rest_contract(monkeypatch):
    """F4: los settings salen del `.env` sin validar. El endpoint REST del MISMO
    analyzer acota hours a [1,168] y range_pct a [0.5,10]; el módulo AI no puede
    emitir una query que ese contrato rechazaría."""
    from backend.config import settings

    monkeypatch.setattr(settings, "ai_analysis_persistent_walls_hours", 99999)
    monkeypatch.setattr(settings, "ai_analysis_persistent_walls_range_pct", 50.0)

    analyzer = MagicMock()
    analyzer.analyze = AsyncMock(return_value=_PERSISTENT)
    module = _make_module(wall_analyzer=analyzer)

    asyncio.run(module._fetch_persistent_walls(_PRICE))

    analyzer.analyze.assert_awaited_once_with(
        hours_back=168, current_price=_PRICE, price_range_pct=10.0
    )


def test_memory_max_age_is_clamped_to_the_klines_budget(monkeypatch):
    """F5: el scorecard verifica con klines 15m limit=1000 (≈250h). Binance con
    startTime+endTime+limit devuelve las velas MÁS VIEJAS, así que una ventana
    mayor calcularía high/low sobre un período que no llega hasta 'ahora' —
    veredicto falso y silencioso."""
    from backend.config import settings
    from backend.ai_analysis.module import _MEMORY_MAX_AGE_CEILING_H

    module = _make_module()

    monkeypatch.setattr(settings, "ai_analysis_memory_max_age_hours", 300.0)
    assert module._memory_max_age_hours() == _MEMORY_MAX_AGE_CEILING_H

    monkeypatch.setattr(settings, "ai_analysis_memory_max_age_hours", 168.0)
    assert module._memory_max_age_hours() == 168.0


def test_history_listing_excludes_persistent_walls():
    """F7: el listado slim excluye los bloques pesados. `persistent_walls` trae
    las listas completas de muros del historial — mismo criterio."""
    module = _make_module()
    module._analysis_history.appendleft({
        "generated_at": "x", "snapshot": {"a": 1},
        "dom_analysis": {"b": 2}, "persistent_walls": _PERSISTENT,
    })

    slim = module.get_analysis_history()[0]
    assert "persistent_walls" not in slim
    assert "snapshot" not in slim
    assert "dom_analysis" not in slim
    assert slim["generated_at"] == "x"
