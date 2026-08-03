"""Tests FASE B punto 5 — scorecard de aciertos del análisis IA."""

from __future__ import annotations

from backend.ai_analysis.scorecard import (
    evaluate_scenario,
    first_level,
    parse_price_levels,
)


# ── Parseo de niveles europeos ────────────────────────────────────────────────

def test_parse_european_thousands():
    assert parse_price_levels("94.800") == [94800.0]


def test_parse_european_decimal():
    assert parse_price_levels("$95.432,50") == [95432.5]


def test_parse_range():
    assert parse_price_levels("zona 94.500 - 95.000") == [94500.0, 95000.0]


def test_parse_filters_noise():
    # 2026 (año) y 5 (conteo) están fuera del rango plausible de BTC
    assert parse_price_levels("en 2026 hubo 5 niveles cerca de 94.800") == [94800.0]


def test_parse_dedupes():
    assert parse_price_levels("94.800 y otra vez 94.800") == [94800.0]


def test_first_level_none_when_empty():
    assert first_level("") is None
    assert first_level("sin niveles numéricos") is None


# ── Veredicto LARGOS ──────────────────────────────────────────────────────────

def test_long_acierto_clean():
    r = evaluate_scenario(
        direction="LARGOS", entry="94.800", stop_loss="93.500", invalidation="<93.000",
        price_then=94900.0, price_now=96000.0,
        period_high=96420.0, period_low=94200.0,
    )
    assert r["verdict"] == "ACIERTO"
    assert r["mode"] == "klines"
    assert r["direction_correct"] is True
    assert r["sl_hit"] is False
    assert r["entry_touched"] is True  # low 94200 <= entry 94800


def test_long_fallo_stop_hit():
    r = evaluate_scenario(
        direction="LARGOS", entry="94.800", stop_loss="93.500", invalidation="<93.000",
        price_then=94900.0, price_now=93200.0,
        period_high=95000.0, period_low=93100.0,
    )
    assert r["verdict"] == "FALLO"
    assert r["sl_hit"] is True  # low 93100 <= SL 93500
    assert r["invalidation_hit"] is False  # low 93100 > invalidación 93000, no la toca


def test_long_parcial_dipped_but_recovered():
    # Tocó SL intra-período pero terminó arriba → PARCIAL (no sabemos el orden)
    r = evaluate_scenario(
        direction="LARGOS", entry="94.800", stop_loss="93.500", invalidation="",
        price_then=94900.0, price_now=96000.0,
        period_high=96420.0, period_low=93400.0,
    )
    assert r["verdict"] == "PARCIAL"
    assert r["sl_hit"] is True
    assert r["direction_correct"] is True


# ── Veredicto CORTOS ──────────────────────────────────────────────────────────

def test_short_acierto():
    r = evaluate_scenario(
        direction="CORTOS", entry="95.000", stop_loss="96.500", invalidation="96.800",
        price_then=95000.0, price_now=93000.0,
        period_high=95300.0, period_low=92800.0,
    )
    assert r["verdict"] == "ACIERTO"
    assert r["direction_correct"] is True
    assert r["sl_hit"] is False  # high 95300 < SL 96500


def test_short_stop_hit():
    r = evaluate_scenario(
        direction="CORTOS", entry="95.000", stop_loss="96.500", invalidation="",
        price_then=95000.0, price_now=96900.0,
        period_high=97000.0, period_low=94900.0,
    )
    assert r["verdict"] == "FALLO"
    assert r["sl_hit"] is True  # high 97000 >= 96500


# ── ESPERAR y degradación ─────────────────────────────────────────────────────

def test_esperar_no_directional_verdict():
    r = evaluate_scenario(
        direction="ESPERAR", entry="", stop_loss="", invalidation="",
        price_then=95000.0, price_now=95500.0,
    )
    assert r["verdict"] == "EN_CURSO"
    assert r["direction_correct"] is None


def test_discrete_mode_never_claims_a_clean_acierto():
    """Sin klines NO se puede afirmar que el SL no se tocó.

    El "rango" del modo discreto son solo dos puntos: precio entonces y precio
    ahora. Eso PRUEBA un toque (si uno de los dos ya cruza el nivel) pero nunca
    puede probar lo contrario — entre ambos puntos el precio pudo ir a cualquier
    lado. Acá subió de 94.900 a 96.000 con SL en 93.500: pudo haber bajado a
    93.000 en el medio y volver. El veredicto honesto es PARCIAL, no ACIERTO.

    (Este test afirmaba ACIERTO con el comentario "discrete low=94900 > SL no
    toca". Ese `low` no era el mínimo real del período — era min(entonces, ahora).)
    """
    r = evaluate_scenario(
        direction="LARGOS", entry="94.800", stop_loss="93.500", invalidation="",
        price_then=94900.0, price_now=96000.0,
        period_high=None, period_low=None,
    )
    assert r["mode"] == "discrete"
    assert r["verdict"] == "PARCIAL"
    assert r["sl_hit"] is None, "un 'no me consta' no puede reportarse como False"
    assert "no se pudo verificar" in r["detail"].lower()


def test_discrete_mode_still_proves_a_touch():
    """Lo que el modo discreto SÍ puede probar: que un nivel fue tocado.

    Si el precio de ahora ya cruzó el SL, el toque es un hecho observado —
    ahí no hay incertidumbre y el veredicto es FALLO, no PARCIAL.
    """
    r = evaluate_scenario(
        direction="LARGOS", entry="94.800", stop_loss="93.500", invalidation="",
        price_then=94900.0, price_now=93000.0,
        period_high=None, period_low=None,
    )
    assert r["mode"] == "discrete"
    assert r["sl_hit"] is True
    assert r["verdict"] == "FALLO"


def test_discrete_mode_without_levels_can_still_be_acierto():
    """Sin SL ni invalidación no hay nada que verificar: no se degrada por las dudas."""
    r = evaluate_scenario(
        direction="LARGOS", entry="", stop_loss="", invalidation="",
        price_then=94900.0, price_now=96000.0,
        period_high=None, period_low=None,
    )
    assert r["mode"] == "discrete"
    assert r["verdict"] == "ACIERTO"


def test_sin_datos_when_no_price():
    r = evaluate_scenario(
        direction="LARGOS", entry="94.800", stop_loss="93.500", invalidation="",
        price_then=None, price_now=96000.0,
    )
    assert r["verdict"] == "SIN_DATOS"


# ── FIX 1: European number format in detail strings ───────────────────────────

def test_detail_uses_european_format_for_prices():
    """Los precios en detail deben usar formato europeo (punto miles, coma decimal)."""
    r = evaluate_scenario(
        direction="LARGOS", entry="94.800", stop_loss="93.500", invalidation="",
        price_then=94900.0, price_now=96000.0,
        period_high=96420.0, period_low=94200.0,
    )
    # Precio debe aparecer como "94.900" y "96.000", NO como "94,900" o "96,000"
    assert "94.900" in r["detail"]
    assert "96.000" in r["detail"]
    # Sin punto de miles americano (coma como separador de miles)
    assert "94,900" not in r["detail"]


def test_detail_uses_european_format_for_percentage():
    """El porcentaje en detail debe usar coma decimal (+1,16%, no +1.16%)."""
    # precio_now = 94900 * 1.0116 ≈ 96001
    r = evaluate_scenario(
        direction="LARGOS", entry="94.800", stop_loss="93.500", invalidation="",
        price_then=94900.0, price_now=96001.0,
    )
    # El % debe tener coma decimal (formato europeo)
    assert "," in r["detail"]
    assert "%" in r["detail"]


def test_detail_esperar_uses_european_format():
    """El porcentaje en ESPERAR también debe usar coma decimal."""
    r = evaluate_scenario(
        direction="ESPERAR", entry="", stop_loss="", invalidation="",
        price_then=95000.0, price_now=96160.0,
    )
    assert r["verdict"] == "EN_CURSO"
    # +1,22...% aprox — coma decimal presente
    assert "," in r["detail"]
    assert "%" in r["detail"]


def test_detail_klines_range_uses_european_format():
    """El rango real (klines) en detail debe usar formato europeo."""
    r = evaluate_scenario(
        direction="LARGOS", entry="94.800", stop_loss="93.500", invalidation="",
        price_then=94900.0, price_now=96000.0,
        period_high=96420.5, period_low=94100.0,
    )
    # "Rango real:" debe aparecer con precios europeos
    assert "Rango real:" in r["detail"]
    assert "96.420" in r["detail"]
    assert "94.100" in r["detail"]


# ── FIX 7: nuevos tests de regresión ─────────────────────────────────────────

def test_short_parcial_dipped_but_recovered():
    """CORTOS: tocó SL intra-período pero terminó abajo → PARCIAL."""
    r = evaluate_scenario(
        direction="CORTOS", entry="95.000", stop_loss="96.500", invalidation="",
        price_then=95000.0, price_now=93000.0,
        period_high=97000.0, period_low=92800.0,
    )
    assert r["verdict"] == "PARCIAL"
    assert r["sl_hit"] is True        # high 97000 >= SL 96500
    assert r["direction_correct"] is True  # price_now 93000 < price_then 95000


def test_short_acierto_entry_and_invalidation_flags():
    """CORTOS acierto: entry_touched debe ser True, invalidation_hit False."""
    r = evaluate_scenario(
        direction="CORTOS", entry="95.000", stop_loss="96.500", invalidation="96.800",
        price_then=95000.0, price_now=93000.0,
        period_high=95300.0, period_low=92800.0,
    )
    assert r["verdict"] == "ACIERTO"
    assert r["entry_touched"] is True   # high 95300 >= entry 95000
    assert r["invalidation_hit"] is False  # high 95300 < invalidation 96800


def test_detail_uses_european_format_for_negative_percentage():
    """Pérdida (price_now < price_then) debe mostrar '-' y ',' en el detalle."""
    r = evaluate_scenario(
        direction="LARGOS", entry="94.800", stop_loss="93.500", invalidation="",
        price_then=96000.0, price_now=94000.0,
        period_high=96200.0, period_low=93800.0,
    )
    # El precio bajó → porcentaje negativo con coma decimal (formato europeo)
    assert "-" in r["detail"]
    assert "," in r["detail"]
    assert "%" in r["detail"]
