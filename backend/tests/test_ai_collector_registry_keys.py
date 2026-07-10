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


# ── Deuda de phantoms CONOCIDA (judgment-day, hallazgo H7) ──────────────────
# Cada entrada es una clave que el collector PIDE pero ningún productor real
# publica bajo ese nombre exacto — confirmado leyendo el calculador real que
# SÍ publica el dato bajo otro nombre (anotado abajo). NO se arreglan en este
# pase porque varios necesitan una decisión semántica del owner (ej: a qué TF
# mapear un "trapped_longs" bare cuando el productor real es per-TF). El test
# de abajo garantiza que (a) esta lista no crece sin que alguien la vea —una
# clave fantasma NUEVA hace fallar el test inmediatamente— y (b) no puede
# rotar a una mentira: si alguien arregla uno, la segunda aserción lo detecta.
_KNOWN_PHANTOM_DEBT: frozenset[str] = frozenset({
    # AbsorptionDetector publica absorption_buy_{tf}/absorption_sell_{tf}/
    # absorption_buy_cluster_{tf}/absorption_buy_strength_{tf}/etc — NUNCA
    # absorption_detected_{tf}/absorption_type_{tf}/absorption_signal_{tf}/
    # absorption_strength_{tf}.
    "absorption_detected_1h", "absorption_detected_4h",
    "absorption_type_1h", "absorption_type_4h",
    "absorption_signal_1h", "absorption_signal_4h",
    "absorption_strength_1h",
    # LiquidationTracker publica liq_long_volume_{tf}/liq_short_volume_{tf}
    # (sufijo "_volume_", no "_vol_"), y la cascada es GLOBAL
    # (liq_cascade_active, sin variante por TF) — no existe liq_cascade_4h.
    "liq_long_vol_1h", "liq_long_vol_4h",
    "liq_short_vol_1h", "liq_short_vol_4h",
    "liq_cascade_4h",
    # OISignalDetector publica oi_squeeze_{tf}_bars (sufijo "_bars" AL FINAL
    # del nombre ya sufijado con TF), no oi_squeeze_bars_{tf}.
    "oi_squeeze_bars_4h",
    # SweepDetector publica sweep_recent_list, no sweeps_recent.
    "sweeps_recent",
    # TrappedTraderDetector publica trapped_longs_zones_{tf}/
    # trapped_shorts_zones_{tf} (per-TF) — no existe un "trapped_longs"/
    # "trapped_shorts" bare sin timeframe.
    "trapped_longs", "trapped_shorts",
    # AggressiveOrderTracker publica aggressive_recent_list, no
    # aggressive_recent_whales.
    "aggressive_recent_whales",
})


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


def test_known_phantom_debt_is_still_actually_phantom():
    """La allowlist de deuda no puede rotar a una mentira.

    Si alguien arregla uno de los fantasmas de `_KNOWN_PHANTOM_DEBT` (renombra
    la clave real o ajusta el collector), ese entry debe salir de la lista —
    de lo contrario deja de ser deuda documentada y pasa a ser una mentira
    documentada (un fantasma que ya no lo es, escondido bajo la allowlist).
    """
    produced = _produced_orderflow_keys()
    still_phantom = _KNOWN_PHANTOM_DEBT & produced
    assert not still_phantom, (
        "Estas claves de _KNOWN_PHANTOM_DEBT YA se publican de verdad — "
        f"sacarlas de la allowlist (ya no son deuda): {sorted(still_phantom)}"
    )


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
