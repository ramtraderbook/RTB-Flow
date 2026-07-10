"""Guard: las claves de orderflow que pide el collector deben existir de verdad.

Una clave que el collector pide pero nadie publica NO desaparece silenciosamente
sin dejar rastro. Verificado empíricamente (ver judgment-day de este archivo):
`_prune_dead_lines()` NO borra la línea del prompt en este caso — cualquier
línea que contenga un dígito se conserva, y frases como "Delta 1H cerrado: N/D
BTC" o "CVD 1H Divergencia: N/D (fuerza: N/D, barras atrás: N/D)" SÍ contienen
un dígito (el "1" de "1H"). El rastro real de una clave fantasma es doble:
(a) la línea queda renderizada al modelo como N/D permanente, en vez de
desaparecer, y (b) la clave queda como entrada permanente en `data_gaps`. Este
test cierra el lazo comparando lo PEDIDO contra lo PRODUCIDO, en vez de
confiar en que el nombre "se ve bien".
"""
from __future__ import annotations

from datetime import datetime, timezone

from backend.ai_analysis.claim_extractor import extract_evidence_blocks_from_text
from backend.ai_analysis.collector import MarketDataCollector
from backend.ai_analysis.prompt_builder import AnalysisPromptBuilder
from backend.ai_analysis.response_parser import AnalysisResponseParser
from backend.indicators.orderflow.absorption import AbsorptionDetector
from backend.indicators.orderflow.aggressive import AggressiveOrderTracker
from backend.indicators.orderflow.cvd import CVDCalculator
from backend.indicators.orderflow.delta import DeltaCalculator
from backend.indicators.orderflow.footprint import FootprintCalculator
from backend.indicators.orderflow.imbalance import ImbalanceCalculator
from backend.indicators.orderflow.level_rejection import LevelRejectionCalculator
from backend.indicators.orderflow.liquidations import LiquidationTracker
from backend.indicators.orderflow.oi_signals import OISignalDetector
from backend.indicators.orderflow.sweep import SweepDetector
from backend.indicators.orderflow.trapped import TrappedTraderDetector

_AI_TIMEFRAMES = ("1h", "4h", "1D")


# ── Deuda de phantoms — CERRADA ──────────────────────────────────────────────
# Las 17 claves fantasma originales (judgment-day, hallazgo H7) fueron
# arregladas: cada una ahora se cablea al nombre real del productor (o se
# sintetiza honestamente cuando no hay productor — ver absorption_type_{tf} en
# collector.py — o se elimina cuando no hay nada honesto que sintetizar — ver
# absorption_signal_{tf}, removida del snapshot y del prompt). La lista queda
# VACÍA a propósito: si alguien introduce una clave fantasma nueva, el test de
# abajo (`test_every_orderflow_key_requested_by_collector_is_published_or_known_debt`)
# falla de inmediato porque `phantom` ya no tiene nada que restar.
_KNOWN_PHANTOM_DEBT: frozenset[str] = frozenset()


class _RecordingRegistry:
    """Registra cada (módulo, indicador) pedido y devuelve None."""

    def __init__(self) -> None:
        self.requested: list[tuple[str, str]] = []

    def get(self, module: str, indicator: str):
        self.requested.append((module, indicator))
        return None


def _produced_orderflow_keys() -> set[str]:
    """Claves reales que los productores de OrderFlowModule publican al registry.

    Enumera TODOS los sub-calculadores instanciados en `OrderFlowModule.__init__`
    (ver module.py), no solo delta_/cvd_ — el guard original solo cubría esos
    dos y judgment-day probó que la misma clase de bug vive en absorción,
    liquidaciones, OI signals, sweeps, trapped traders y aggressive orders.
    Todos los constructores son no-arg o solo con defaults, así que se
    instancian directo (documentado explícitamente acá para que un
    constructor futuro con args obligatorios no se salte en silencio).

    OJO — `OISignalDetector.get_all_indicators(tf)` retorna `{}` si no hay
    NINGÚN período cerrado todavía (guard `if not hist: return {}` en
    oi_signals.py). Sin seed, esto produciría FALSOS phantoms para
    oi_alignment_1D/oi_alignment_4h/oi_squeeze_4h (que SÍ son reales — no
    están en `_KNOWN_PHANTOM_DEBT`). Se siembra con UN solo
    `on_period_close()` por TF: alcanza para poblar las claves — el mínimo de
    10 barras solo gatea el VALOR de `oi_squeeze_{tf}` a `None`
    (warmup insuficiente), no la PRESENCIA de la clave.

    Los demás calculadores (delta, cvd, imbalance, absorción, trapped,
    footprint, liquidaciones, aggressive, sweep, level_rejection) devuelven
    su dict completo de claves incluso sin historial — verificado leyendo
    cada `get_all_indicators`/`get_indicators` (patrón `last = hist[-1] if
    hist else {}` con `.get(..., default)`), así que no requieren seed.
    """
    keys: set[str] = set()

    delta, cvd = DeltaCalculator(), CVDCalculator()
    imbalance = ImbalanceCalculator()
    absorption = AbsorptionDetector()
    trapped = TrappedTraderDetector()
    footprint = FootprintCalculator()
    oi_signals = OISignalDetector()

    for tf in _AI_TIMEFRAMES:
        keys |= set(delta.get_all_indicators(tf))
        keys |= set(cvd.get_all_indicators(tf))
        keys |= set(imbalance.get_all_indicators(tf))
        keys |= set(absorption.get_all_indicators(tf))
        keys |= set(trapped.get_all_indicators(tf))
        keys |= set(footprint.get_all_indicators(tf))
        oi_signals.on_period_close(
            tf, {"oi": 100.0}, delta_value=1.0, price_open=100.0, price_close=101.0
        )
        keys |= set(oi_signals.get_all_indicators(tf))

    # Productores module-wide: no toman timeframe como argumento, publican
    # todos los TFs internamente en un solo dict.
    keys |= set(LiquidationTracker().get_all_indicators())
    keys |= set(AggressiveOrderTracker().get_all_indicators())
    keys |= set(SweepDetector().get_all_indicators())
    keys |= set(LevelRejectionCalculator().get_indicators())

    return keys


def test_every_orderflow_key_requested_by_collector_is_published_or_known_debt():
    """Cierra el lazo PEDIDO vs PRODUCIDO para TODO el módulo orderflow.

    Antes este guard solo miraba `delta_`/`cvd_`. Judgment-day probó que la
    misma clase de bug (clave pedida que nadie publica con ese nombre) vive
    en absorción/liquidaciones/OI/sweeps/trapped/aggressive — 17 claves
    fantasma adicionales, todas documentadas en `_KNOWN_PHANTOM_DEBT` con su
    causa raíz. No se arreglan acá porque varias necesitan una decisión
    semántica del owner. Si aparece un fantasma NUEVO (no listado), este test
    falla de inmediato — la deuda existente queda visible en código, no oculta.
    """
    registry = _RecordingRegistry()
    MarketDataCollector(registry, state=None).collect()

    requested = {ind for mod, ind in registry.requested if mod == "orderflow"}
    assert requested, "el collector debería pedir claves de orderflow"

    produced = _produced_orderflow_keys()
    phantom = sorted(requested - produced - _KNOWN_PHANTOM_DEBT)
    assert not phantom, (
        "El collector pide claves NUEVAS que ningún productor publica y que "
        f"NO están documentadas en _KNOWN_PHANTOM_DEBT: {phantom}"
    )


# NOTA: el test `test_known_phantom_debt_is_still_actually_phantom` (asertaba
# que `_KNOWN_PHANTOM_DEBT & produced` seguía vacío, para detectar si un
# fantasma "arreglado" olvidaba salir de la allowlist) se ELIMINÓ acá, no se
# dejó en el archivo. Con `_KNOWN_PHANTOM_DEBT` vacío por diseño (deuda
# cerrada), esa intersección es SIEMPRE el conjunto vacío sin importar qué
# publiquen los productores — la aserción quedaría vacuamente verdadera para
# siempre y dejaría de ser un guard real. El guard real que queda vivo es
# `test_every_orderflow_key_requested_by_collector_is_published_or_known_debt`
# de arriba: con la allowlist vacía, CUALQUIER clave pedida-pero-no-producida
# (nueva o reintroducida) hace fallar ese test de inmediato.


def _feed_cvd_bar(cvd: CVDCalculator, tf: str, price: float, cvd_value: float, period_start: int) -> None:
    """Alimenta una barra cerrada directamente en el estado interno de CVDCalculator.

    Bypassa `add_trade()` para poder fijar price/cvd exactos por barra y así
    construir un fixture determinístico con un PIVOTE de divergencia real —
    una serie de closes monótonos (como en el fixture original de este test)
    nunca produce un pivote local (`_find_pivots` exige `prices[i] <
    prices[i-1] and prices[i] < prices[i+1]`, imposible en una serie
    estrictamente creciente), así que `check_divergence` siempre devolvía
    `strength=None` y la aserción `in (None, "STRONG", "WEAK")` nunca
    ejercitaba la rama STRING que rompía `num_fmt()`. `close_period()` y
    `check_divergence()`/`get_all_indicators()` (invocados por el caller)
    SIGUEN siendo el código de producción real bajo test.
    """
    cvd._current_price = price
    cvd._cvd[tf] = cvd_value
    cvd.close_period(tf, period_start)


def test_direction_and_divergence_keys_carry_real_values_round_trip():
    """Round-trip: el productor escribe → el collector lee un valor no-None.

    Fixture con un pivote de divergencia BULLISH real (precio Lower-Low +
    CVD Higher-Low en las últimas 10 barras, con el pivote a 2 barras del
    cierre → strength="STRONG" por el umbral `bars_ago <= 2` de
    `check_divergence`). Verificado antes de este test:
        CVDCalculator().check_divergence("1h") con este fixture →
        {'divergence': 'BULLISH', 'bars_ago': 2, 'strength': 'STRONG'}
    """
    delta = DeltaCalculator()
    klines = [
        {"volume": 10.0, "taker_buy_base_vol": 8.0, "close": 100.0 + i, "timestamp": i}
        for i in range(12)
    ]
    delta.seed_from_klines("1h", klines)

    cvd = CVDCalculator()
    prices = [100.0, 90.0, 80.0, 90.0, 100.0, 95.0, 70.0, 60.0, 70.0, 100.0]
    cvd_values = [0.0, 5.0, 10.0, 20.0, 25.0, 30.0, 35.0, 50.0, 55.0, 60.0]
    for i, (price, cvd_value) in enumerate(zip(prices, cvd_values)):
        _feed_cvd_bar(cvd, "1h", price, cvd_value, i)

    published = {**delta.get_all_indicators("1h"), **cvd.get_all_indicators("1h")}
    assert published["cvd_divergence_1h"] == "BULLISH"
    assert published["cvd_divergence_1h_strength"] == "STRONG"
    assert published["cvd_divergence_1h_bars_ago"] == 2

    class _Registry:
        def get(self, module: str, indicator: str):
            if module != "orderflow" or indicator not in published:
                return None
            return published[indicator]

    snap = MarketDataCollector(_Registry(), state=None).collect()

    assert snap["delta_direction_1h"] == "BUYERS"
    assert snap["delta_buy_volume_1h"] == 8.0
    assert snap["delta_sell_volume_1h"] == 2.0
    # La fuerza de divergencia es un string real (STRONG/WEAK) — este fixture
    # SÍ ejercita la rama string (ver docstring de _feed_cvd_bar).
    assert snap["cvd_divergence_strength_1h"] == "STRONG"
    assert snap["cvd_divergence_bars_1h"] == 2
    # El gap se registra con el nombre REAL del registry, no con el del snapshot.
    assert "orderflow.delta_dominance_1h" not in snap["data_gaps"]
    assert "orderflow.delta_buy_volume_1h" not in snap["data_gaps"]


def test_prompt_renders_divergence_strength_string_not_nd():
    """Regresión de prompt: `num_fmt("STRONG")` no debe degradar a "N/D".

    `AnalysisPromptBuilder` usa `num_fmt()` internamente en varias líneas.
    Antes del fix, `cvd_divergence_strength_4h` (un string STRONG/WEAK) se
    formateaba con `num_fmt` (que hace `float(val)` y cae a `fallback` en
    `ValueError`) — el string se perdía en "N/D" silenciosamente. Este test
    falla contra ese comportamiento (ver DoD del delegate prompt: se corrió
    con el formateador viejo y volvió a fallar).

    También cubre H1: un snapshot SIN divergencia (bars_ago=None, no 0) no
    debe renderizar "barras atrás: 0" — ese `0` era el sentinel fantasma.
    """
    snap = {
        "cvd_divergence_4h": "BULLISH",
        "cvd_divergence_strength_4h": "STRONG",
        "cvd_divergence_bars_4h": 2,
    }
    system_prompt, user_prompt = AnalysisPromptBuilder().build(snap, dom_analysis={})
    assert "STRONG" in user_prompt
    assert "N/D" not in [
        line for line in user_prompt.split("\n") if "CVD 4H Divergencia" in line
    ][0].split("fuerza: ")[1].split(",")[0]

    no_divergence_snap = {
        "cvd_divergence_4h": None,
        "cvd_divergence_strength_4h": None,
        "cvd_divergence_bars_4h": None,
    }
    _, no_div_prompt = AnalysisPromptBuilder().build(no_divergence_snap, dom_analysis={})
    assert "barras atrás: 0" not in no_div_prompt


def test_no_divergence_snapshot_does_not_produce_bogus_evidence_chip():
    """H1(b): sin divergencia, la regla "divergencia CVD" no debe devolver un
    evidence chip con `indicator=cvd_divergence_bars_4h, value=0`.

    Antes del fix, `_pick_snapshot_key(("cvd_divergence", "cvd_divergence_strength",
    "cvd_divergence_bars"), ...)` devolvía el primer candidato no-None: con
    `cvd_divergence_4h=None` y `cvd_divergence_strength_4h=None`, el `0`
    sentinel de `cvd_divergence_bars_4h` ganaba y el chip afirmaba
    (erróneamente) evidencia sobre una divergencia inexistente.
    """
    parser = AnalysisResponseParser()
    snapshot = {
        "cvd_divergence_4h": None,
        "cvd_divergence_strength_4h": None,
        "cvd_divergence_bars_4h": None,
    }
    text = "No se observa divergencia CVD en el timeframe 4H."
    blocks = extract_evidence_blocks_from_text(
        text,
        snapshot,
        resolve_indicator=parser._resolve_indicator,
        format_value=parser._format_value,
    )
    assert blocks == []


def test_delta_buy_sell_volume_keys_resolve_in_response_parser():
    """H2: `delta_buy_volume_1h`/`delta_sell_volume_1h` deben resolver a un
    section/verifiable real en `_INDICATOR_META` — antes del fix, el rewire
    del collector renombró las claves del snapshot (`delta_buy_vol` →
    `delta_buy_volume`) sin actualizar `_INDICATOR_META`, dejando la línea
    "Volumen 1H" del prompt sin evidence chip posible (`_resolve_indicator`
    devolvía `("", False, "", "")`).
    """
    parser = AnalysisResponseParser()
    section, verifiable, base_key, tf = parser._resolve_indicator("delta_buy_volume_1h")
    assert section == "Delta"
    assert verifiable is True
    assert base_key == "delta_buy_volume"
    assert tf == "1h"

    section, verifiable, base_key, tf = parser._resolve_indicator("delta_sell_volume_1h")
    assert section == "Delta"
    assert verifiable is True

    # delta_closed / delta_1h_closed ya no deben resolver — nadie los publica
    # (el collector dejó de emitir esa clave; ver H2).
    assert parser._resolve_indicator("delta_closed") == ("", False, "", "")
    assert parser._resolve_indicator("delta_1h_closed") == ("", False, "", "")


# ── Deuda de phantoms — verificación de los fixes de este pase ──────────────
#
# Los tests de abajo verifican, uno por uno, los 6 grupos (A-F) de claves
# fantasma cerradas en este pase (absorción, liquidaciones/cascada, OI,
# sweeps, trapped traders, aggressive/whales), incluyendo el detalle de
# timestamps en milisegundos que ninguno de los nombres fantasma originales
# exponía (SweepDetector/AggressiveOrderTracker emiten epoch ms, no ISO).


def _make_registry(values: dict[str, object]):
    """Fake registry mínimo: devuelve values[indicator] o None si no está."""

    class _Registry:
        def get(self, module: str, indicator: str):
            if module != "orderflow":
                return None
            return values.get(indicator)

    return _Registry()


def test_absorption_type_synthesizes_from_buy_sell_bools():
    """Grupo A: `absorption_type_{tf}` no tiene productor real — se sintetiza
    en el collector desde `absorption_buy_{tf}`/`absorption_sell_{tf}`.

    Casos: solo compradora, solo vendedora, ambas, ninguna, y datos ausentes
    (None) — en este último caso el tipo debe ser None (no hay base para
    afirmar una dirección sin dato).
    """
    cases = [
        (True, False, "COMPRADORA"),
        (False, True, "VENDEDORA"),
        (True, True, "AMBAS"),
        (False, False, None),
        (None, None, None),
        (None, False, None),
        (True, None, None),
    ]
    for buy, sell, expected in cases:
        registry = _make_registry({
            "absorption_buy_1h": buy,
            "absorption_sell_1h": sell,
            "absorption_active_1h": bool(buy) or bool(sell),
            "absorption_buy_cluster_1h": False,
            "absorption_sell_cluster_1h": False,
        })
        snap = MarketDataCollector(registry, state=None).collect()
        assert snap["absorption_type_1h"] == expected, (buy, sell, expected)


def test_absorption_strength_uses_active_side_percentile():
    """Grupo A: `absorption_strength_1h` toma el percentil del lado con
    CLUSTER activo (no el bool de última barra) — ninguno activo → None.
    """
    registry = _make_registry({
        "absorption_buy_1h": True,
        "absorption_sell_1h": False,
        "absorption_active_1h": True,
        "absorption_buy_cluster_1h": True,
        "absorption_sell_cluster_1h": False,
        "absorption_buy_strength_1h": 87.5,
        "absorption_sell_strength_1h": 12.0,
    })
    snap = MarketDataCollector(registry, state=None).collect()
    assert snap["absorption_strength_1h"] == 87.5

    registry_none = _make_registry({
        "absorption_buy_cluster_1h": False,
        "absorption_sell_cluster_1h": False,
    })
    snap_none = MarketDataCollector(registry_none, state=None).collect()
    assert snap_none["absorption_strength_1h"] is None


def test_sweeps_table_renders_real_field_names_and_ms_timestamp():
    """Grupo D: SweepDetector emite {timestamp(ms), direction, volume,
    price_range, levels, ...} — el prompt debe leer `direction`/`volume`
    (no `side`/`qty`, que no existen en el dict real) y formatear el
    timestamp epoch-ms a HH:MM:SS, no imprimir el entero crudo.

    Este test hubiera FALLADO contra el código viejo: `s.get('side')` y
    `s.get('qty')` devolvían None (`?`/N/D` en el render) y
    `datetime.fromisoformat(str(ts_ms))` lanzaba dentro de un try/except mudo,
    dejando el entero de milisegundos crudo en la línea.
    """
    ts_ms = int(datetime(2027, 1, 15, 12, 34, 56, tzinfo=timezone.utc).timestamp() * 1000)
    snap = {
        "sweeps_recent": [{
            "timestamp": ts_ms,
            "direction": "BUY",
            "volume": 0.2534,
            "price_range": 12.5,
            "levels": 4,
            "score": 1.2345,
            "intensity": "STRONG",
        }],
    }
    _, user_prompt = AnalysisPromptBuilder().build(snap, dom_analysis={})
    sweep_line = [ln for ln in user_prompt.split("\n") if "BUY" in ln and "niveles" in ln][0]

    assert "BUY" in sweep_line
    assert "0,2534" in sweep_line
    assert "$12,50" in sweep_line
    assert "4 niveles" in sweep_line
    assert "12:34:56" in sweep_line
    assert "?" not in sweep_line
    assert str(ts_ms) not in sweep_line


def test_trapped_table_renders_real_field_names_and_two_timeframes():
    """Grupo E: TrappedTraderDetector emite zonas {level, buy_vol, sell_vol,
    bars_ago, loss_pct} por TF — el owner decidió una sola tabla con columna
    TF, 4h antes que 1h, `bars_ago` renderizado como "N barras" (es BARRAS,
    no minutos — el prompt viejo decía "age_minutes", un campo que ni
    siquiera existe en el productor real).
    """
    snap = {
        "trapped_longs_zones_4h": [
            {"level": 95400.0, "buy_vol": 12.3, "sell_vol": 0.0, "bars_ago": 3, "loss_pct": 2.10},
        ],
        "trapped_shorts_zones_4h": [
            {"level": 98200.0, "buy_vol": 0.0, "sell_vol": 8.7, "bars_ago": 2, "loss_pct": 1.40},
        ],
        "trapped_longs_zones_1h": [
            {"level": 96000.0, "buy_vol": 3.1, "sell_vol": 0.0, "bars_ago": 1, "loss_pct": 0.50},
        ],
        "trapped_shorts_zones_1h": [],
    }
    _, user_prompt = AnalysisPromptBuilder().build(snap, dom_analysis={})

    long_4h_line = [ln for ln in user_prompt.split("\n") if "LONG" in ln and "4h" in ln][0]
    short_4h_line = [ln for ln in user_prompt.split("\n") if "SHORT" in ln and "4h" in ln][0]
    long_1h_line = [ln for ln in user_prompt.split("\n") if "LONG" in ln and "1h" in ln][0]

    assert "$95.400,00" in long_4h_line
    assert "12,3000" in long_4h_line
    assert "-2,10%" in long_4h_line
    assert "3 barras" in long_4h_line

    assert "$98.200,00" in short_4h_line
    assert "8,7000" in short_4h_line
    assert "-1,40%" in short_4h_line

    # 4h debe aparecer ANTES que 1h en el texto (orden del owner).
    assert user_prompt.index(long_4h_line) < user_prompt.index(long_1h_line)

    assert "age_minutes" not in user_prompt
    assert "min" not in long_4h_line  # no quedó el sufijo viejo "N min"


def test_whales_table_renders_real_field_name_and_ms_timestamp():
    """Grupo F: AggressiveOrderTracker emite `quantity`, no `qty` — y
    `timestamp` en epoch ms, igual que sweeps.
    """
    ts_ms = int(datetime(2027, 1, 15, 8, 15, 3, tzinfo=timezone.utc).timestamp() * 1000)
    snap = {
        "aggressive_recent_whales": [{
            "timestamp": ts_ms,
            "price": 95000.5,
            "quantity": 0.35,
            "side": "SELL",
            "category": "WHALE",
            "value_usd": 33250.175,
        }],
    }
    _, user_prompt = AnalysisPromptBuilder().build(snap, dom_analysis={})
    whale_line = [ln for ln in user_prompt.split("\n") if "SELL" in ln and "$95.000,50" in ln][0]

    assert "0,3500" in whale_line
    assert "08:15:03" in whale_line
    assert str(ts_ms) not in whale_line


def test_whale_collector_excludes_large_category():
    """Grupo F: `aggressive_recent_whales` debe filtrar a category == "WHALE" —
    AggressiveOrderTracker.get_all_indicators() emite aggressive_recent_list
    SIN filtrar (whale + large mezclados); el header del prompt dice
    "whales >= 0.1 BTC", así que un elemento LARGE (>=0.01 BTC pero <0.1 BTC)
    debe quedar excluido.
    """
    registry = _make_registry({
        "aggressive_recent_list": [
            {"timestamp": 1_800_000_000_000, "price": 95000.0, "quantity": 0.5,
             "side": "BUY", "category": "WHALE", "value_usd": 47500.0},
            {"timestamp": 1_800_000_001_000, "price": 95001.0, "quantity": 0.02,
             "side": "SELL", "category": "LARGE", "value_usd": 1900.02},
        ],
    })
    snap = MarketDataCollector(registry, state=None).collect()

    categories = {o["category"] for o in snap["aggressive_recent_whales"]}
    assert categories == {"WHALE"}
    assert len(snap["aggressive_recent_whales"]) == 1


# ── J1 — "recientes" renderizaba lo más VIEJO del buffer ────────────────────
#
# Los productores (`_recent_sweeps = deque(maxlen=20)` en sweep.py,
# `_recent = deque(maxlen=100)` en aggressive.py) son append-ordered: índice 0
# es el MÁS VIEJO. `sweeps[:5]`/`whales[:10]` tomaban la CABEZA del buffer —
# con un buffer lleno (o parcialmente lleno de más de N elementos), esas eran
# las entradas MÁS VIEJAS, no las recientes, y con el buffer de 100 whales
# lleno la cabeza nunca avanza: las mismas filas viejas se renderizarían en
# CADA análisis, mientras la actividad reciente real nunca aparecería.


def _sweep_at(minute: int) -> dict:
    ts_ms = int(datetime(2027, 3, 1, 10, minute, 0, tzinfo=timezone.utc).timestamp() * 1000)
    return {
        "timestamp": ts_ms,
        "direction": "BUY",
        "volume": 0.1 * (minute + 1),
        "price_range": 10.0,
        "levels": 3,
    }


def test_sweeps_table_renders_newest_first_not_oldest_from_full_buffer():
    """Buffer de 8 sweeps (> cap de 5 de la tabla) con timestamps crecientes
    09:00..09:07 — antes del fix, `sweeps[:5]` renderizaba 09:00..09:04 (los
    MÁS VIEJOS). Debe renderizar 09:07..09:03, en ese orden (más reciente
    primero).
    """
    sweeps = [
        {**s, "timestamp": int(datetime(2027, 3, 1, 9, m, 0, tzinfo=timezone.utc).timestamp() * 1000)}
        for m, s in enumerate([_sweep_at(m) for m in range(8)])
    ]
    snap = {"sweeps_recent": sweeps}
    _, user_prompt = AnalysisPromptBuilder().build(snap, dom_analysis={})

    lines = [ln for ln in user_prompt.split("\n") if "BUY" in ln and "niveles" in ln]
    assert len(lines) == 5

    # El más reciente (09:07) debe ser la PRIMERA fila; el más viejo del
    # buffer completo (09:00) NO debe aparecer en absoluto.
    assert "09:07:00" in lines[0]
    assert "09:03:00" in lines[-1]
    assert not any("09:00:00" in ln or "09:01:00" in ln or "09:02:00" in ln for ln in lines)

    # Orden estrictamente descendente (newest → oldest).
    rendered_times = [ln.split("| ")[-1].strip() for ln in lines]
    assert rendered_times == ["09:07:00", "09:06:00", "09:05:00", "09:04:00", "09:03:00"]


def _whale_at(second: int) -> dict:
    """`second` = segundos desde 2027-03-01T11:00:00Z — evita overflow de
    minutos/horas al generar 100 timestamps estrictamente crecientes."""
    ts_ms = int(datetime(2027, 3, 1, 11, 0, 0, tzinfo=timezone.utc).timestamp() * 1000) + second * 1000
    return {
        "timestamp": ts_ms,
        "price": 95000.0 + second,
        "quantity": 0.15,
        "side": "BUY",
        "category": "WHALE",
    }


def test_whales_table_renders_newest_first_from_full_100_buffer():
    """Buffer lleno de 100 whales (el cap real del productor) + una entrada
    MÁS RECIENTE al final — antes del fix, con la cabeza del buffer llena
    permanentemente, la tabla renderizaba SIEMPRE las mismas 10 filas viejas
    (índices 0-9) y la actividad reciente jamás aparecía.
    """
    old_whales = [_whale_at(s) for s in range(100)]  # 11:00:00..11:01:39, creciente
    newest = {
        "timestamp": int(datetime(2027, 3, 1, 13, 0, 0, tzinfo=timezone.utc).timestamp() * 1000),
        "price": 96000.0,
        "quantity": 0.9,
        "side": "SELL",
        "category": "WHALE",
    }
    whales = old_whales + [newest]
    snap = {"aggressive_recent_whales": whales}
    _, user_prompt = AnalysisPromptBuilder().build(snap, dom_analysis={})

    # La entrada más reciente (SELL, $96.000,00, 13:00:00) debe ser la
    # PRIMERA fila de la tabla.
    table_lines = [ln for ln in user_prompt.split("\n") if "0,9000 BTC" in ln]
    assert table_lines, "La entrada más reciente debe estar en la tabla"
    assert "SELL" in table_lines[0]
    assert "13:00:00" in table_lines[0]

    # La entrada más vieja del buffer (minuto 0, 11:00:00) NUNCA debe
    # aparecer: con cap=10 y 101 elementos, cae fuera de la cola.
    assert "11:00:00" not in user_prompt


# ── J2 — `oi_squeeze_4h_bars` era un sentinel 0 durante warmup/OI-cero ──────


def test_oi_squeeze_bars_gated_to_none_when_squeeze_itself_is_none():
    """`oi_squeeze_4h_bars` publica 0 aun cuando `oi_squeeze_4h` es None
    (warmup <10 barras u OI todo-cero, ver oi_signals.py). Antes del fix, el
    collector publicaba ese 0 igual, y `_pick_snapshot_key` lo tomaba como
    evidence chip de un claim de squeeze nunca confirmado. Debe fallar contra
    el código viejo: `snap["oi_squeeze_bars_4h"] == 0` con squeeze en None.
    """
    registry = _make_registry({
        "oi_squeeze_4h": None,
        "oi_squeeze_4h_bars": 0,
    })
    snap = MarketDataCollector(registry, state=None).collect()
    assert snap["oi_squeeze_4h"] is None
    assert snap["oi_squeeze_bars_4h"] is None
    # El gap del sentinel de barras no debe registrarse cuando no se pidió.
    assert "orderflow.oi_squeeze_4h_bars" not in snap["data_gaps"]


def test_oi_squeeze_bars_published_when_squeeze_is_real():
    registry = _make_registry({
        "oi_squeeze_4h": True,
        "oi_squeeze_4h_bars": 4,
    })
    snap = MarketDataCollector(registry, state=None).collect()
    assert snap["oi_squeeze_4h"] is True
    assert snap["oi_squeeze_bars_4h"] == 4


# ── J4 — absorción: cluster (`absorption_detected_{tf}`) vs última barra
# (`absorption_type_{tf}`) son DOS señales distintas, no una sola ──────────


def test_absorption_line_labels_cluster_and_last_bar_separately_single_bar():
    """Un único bar de absorción (sin cluster de 2+) es alcanzable vía el
    AbsorptionDetector real — `absorption_active_1h=False` (no cluster) con
    `absorption_type_1h="COMPRADORA"` (última barra) NO es una contradicción
    del productor: son dos señales distintas. El prompt debe rotularlas por
    separado, nunca fusionarlas en un solo "detectada: no, tipo: compradora"
    sin aclarar a qué se refiere cada campo.
    """
    snap = {
        "absorption_detected_1h": False,
        "absorption_type_1h": "COMPRADORA",
        "absorption_strength_1h": None,
    }
    _, user_prompt = AnalysisPromptBuilder().build(snap, dom_analysis={})
    line = [ln for ln in user_prompt.split("\n") if ln.startswith("Absorción 1H")][0]

    assert "NO" in line
    assert "cluster" in line.lower()
    assert "COMPRADORA" in line
    assert "Última barra" in line


def test_absorption_line_cluster_state_active_1h():
    snap = {
        "absorption_detected_1h": True,
        "absorption_type_1h": "VENDEDORA",
        "absorption_strength_1h": 62.0,
    }
    _, user_prompt = AnalysisPromptBuilder().build(snap, dom_analysis={})
    line = [ln for ln in user_prompt.split("\n") if ln.startswith("Absorción 1H")][0]

    assert "SÍ" in line
    assert "VENDEDORA" in line
    assert "62,0" in line


# ── J5 — liq_long_vol/liq_short_vol/liq_dominant no distinguen "sin feed"
# de "cero medido" — se anota `liq_readiness_{tf}` en vez de ocultar cifras ─


def test_collector_wires_liq_readiness_per_tf():
    registry = _make_registry({
        "liq_long_volume_1h": 0.0,
        "liq_short_volume_1h": 0.0,
        "liq_dominant_1h": "BALANCED",
        "liq_readiness_1h": "warming_up",
        "liq_readiness_4h": "mature",
    })
    snap = MarketDataCollector(registry, state=None).collect()
    assert snap["liq_readiness_1h"] == "warming_up"
    assert snap["liq_readiness_4h"] == "mature"


def test_liquidation_line_annotates_warmup_readiness_cold_start():
    """Cold start: cero forceOrder events, `liq_long_vol_1h`/`liq_short_vol_1h`
    en su default 0.0 y `liq_dominant_1h` en su default "BALANCED" — sin la
    anotación de madurez, el prompt afirmaría esos ceros como si fueran una
    medición real. Con `liq_readiness_1h="warming_up"`, la línea debe
    anotarlo.
    """
    snap = {
        "liq_long_vol_1h": 0.0,
        "liq_short_vol_1h": 0.0,
        "liq_dominant_1h": "BALANCED",
        "liq_readiness_1h": "warming_up",
    }
    _, user_prompt = AnalysisPromptBuilder().build(snap, dom_analysis={})
    line = [ln for ln in user_prompt.split("\n") if ln.startswith("Liquidaciones 1H")][0]
    assert "calentando" in line.lower()


def test_liquidation_line_mature_state_no_warmup_label():
    snap = {
        "liq_long_vol_1h": 3.2,
        "liq_short_vol_1h": 1.1,
        "liq_dominant_1h": "LONGS",
        "liq_readiness_1h": "mature",
    }
    _, user_prompt = AnalysisPromptBuilder().build(snap, dom_analysis={})
    line = [ln for ln in user_prompt.split("\n") if ln.startswith("Liquidaciones 1H")][0]
    assert "maduro" in line.lower()
    assert "calentando" not in line.lower()
