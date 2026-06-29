"""Tests FASE B puntos 6-7 — estructura de mercado + fidelidad narrativa."""

from __future__ import annotations

from backend.ai_analysis.fidelity import check_narrative_fidelity
from backend.ai_analysis.prompt_builder import AnalysisPromptBuilder
from backend.ai_analysis.response_parser import AnalysisResponseParser


# ── Punto 7: estructura de mercado ────────────────────────────────────────────

def test_structure_uptrend():
    s = AnalysisPromptBuilder._market_structure(high=100, low=90, prev_high=95, prev_low=85)
    assert s.startswith("ALCISTA")


def test_structure_downtrend():
    s = AnalysisPromptBuilder._market_structure(high=90, low=80, prev_high=95, prev_low=85)
    assert s.startswith("BAJISTA")


def test_structure_expansion():
    s = AnalysisPromptBuilder._market_structure(high=100, low=80, prev_high=95, prev_low=85)
    assert s.startswith("EXPANSIÓN")


def test_structure_contraction():
    s = AnalysisPromptBuilder._market_structure(high=90, low=88, prev_high=95, prev_low=85)
    assert s.startswith("CONTRACCIÓN")


def test_structure_nd_when_missing():
    assert AnalysisPromptBuilder._market_structure(None, 90, 95, 85) == "N/D"


def test_structure_section_in_prompt():
    builder = AnalysisPromptBuilder()
    snap = {
        "price_last": 95000.0,
        "price_high_daily": 96000.0, "price_low_daily": 94000.0,
        "price_prev_high_daily": 95000.0, "price_prev_low_daily": 93000.0,
        "system_uptime_hours": 200.0, "data_gaps": [],
    }
    _, prompt = builder.build(snap, {}, "")
    assert "ESTRUCTURA DE MERCADO" in prompt
    assert "ALCISTA" in prompt  # daily HH+HL


# ── Punto 6: fidelidad narrativa ──────────────────────────────────────────────

def test_fidelity_flags_contradiction():
    text = "En 4H el CVD es claramente alcista y sostiene la subida."
    snap = {"cvd_direction_4h": "BEARISH"}
    warnings = check_narrative_fidelity(text, snap)
    assert len(warnings) == 1
    assert warnings[0]["type"] == "fidelity_contradiction"
    assert "CVD" in warnings[0]["message"]


def test_fidelity_no_flag_when_consistent():
    text = "En 4H el CVD es bajista, confirmando la presión vendedora."
    snap = {"cvd_direction_4h": "BEARISH"}
    assert check_narrative_fidelity(text, snap) == []


def test_fidelity_no_flag_when_ambiguous():
    # Sin término direccional claro → no opinar
    text = "El CVD 4H se mantiene en niveles relevantes."
    snap = {"cvd_direction_4h": "BEARISH"}
    assert check_narrative_fidelity(text, snap) == []


def test_fidelity_no_flag_when_no_snapshot_value():
    text = "El CVD 4H es alcista."
    snap = {"cvd_direction_4h": None}
    assert check_narrative_fidelity(text, snap) == []


def test_fidelity_requires_matching_tf():
    # Claim sobre 1H, contradicción solo existiría en 4H → no debe marcar
    text = "El CVD 1H es alcista."
    snap = {"cvd_direction_4h": "BEARISH", "cvd_direction_1h": "BULLISH"}
    assert check_narrative_fidelity(text, snap) == []


def test_fidelity_wired_into_parser():
    raw = """PASO 1 — INTERPRETACIÓN POR TIMEFRAME
El CVD 4H es alcista y empuja al precio.

PASO 2 — SEÑALES CLAVE
- nada

PASO 3 — ANÁLISIS CONVERGENTE
ok

PASO 4 — PLAN DE ACCIÓN OPERATIVO
Dirección: LARGOS
"""
    snap = {"cvd_direction_4h": "BEARISH"}
    parsed = AnalysisResponseParser().parse(raw, snapshot=snap)
    fidelity = [w for w in parsed["parse_warnings"] if w["type"] == "fidelity_contradiction"]
    assert len(fidelity) == 1


# ── FIX 5: negation handling ──────────────────────────────────────────────────

def test_fidelity_no_flag_when_term_negated():
    """'CVD 4H no es alcista' con snapshot BEARISH → no debe generar warning (FIX 5)."""
    text = "El CVD 4H no es alcista, confirmando la presión vendedora."
    snap = {"cvd_direction_4h": "BEARISH"}
    assert check_narrative_fidelity(text, snap) == []


def test_fidelity_no_flag_when_term_negated_with_sin():
    """'sin sesgo alcista' con snapshot BEARISH → no warning (FIX 5)."""
    # "compradora" también es term bullish, así que se usa una frase sin otros términos polares
    text = "El CVD 4H sin sesgo alcista en este período."
    snap = {"cvd_direction_4h": "BEARISH"}
    assert check_narrative_fidelity(text, snap) == []


def test_fidelity_still_flags_when_term_not_negated():
    """'CVD 4H es alcista' sin negación con snapshot BEARISH → sí genera warning."""
    text = "El CVD 4H es alcista, aunque el volumen no confirma."
    snap = {"cvd_direction_4h": "BEARISH"}
    warnings = check_narrative_fidelity(text, snap)
    assert len(warnings) == 1
    assert warnings[0]["type"] == "fidelity_contradiction"


# ── FIX 6: market structure LATERAL and strict BAJISTA ───────────────────────

def test_structure_lateral_when_both_equal():
    """Si high y low son iguales al período anterior → LATERAL (FIX 6)."""
    s = AnalysisPromptBuilder._market_structure(high=95, low=85, prev_high=95, prev_low=85)
    assert s.startswith("LATERAL")


def test_structure_bajista_requires_strictly_lower_both():
    """BAJISTA solo cuando AMBOS son estrictamente menores (FIX 6)."""
    # Estrictamente menor en ambos → BAJISTA
    s = AnalysisPromptBuilder._market_structure(high=90, low=80, prev_high=95, prev_low=85)
    assert s.startswith("BAJISTA")


def test_structure_equal_high_not_bajista():
    """Equal high + lower low no debe clasificarse como BAJISTA (FIX 6)."""
    s = AnalysisPromptBuilder._market_structure(high=95, low=80, prev_high=95, prev_low=85)
    # Equal high means NOT strictly LH → must NOT be BAJISTA
    assert not s.startswith("BAJISTA")


# ── R2: etiquetas equal-on-one-side precisas (EH/EL, no mentir LH/HH) ─────────

def test_structure_equal_high_label_uses_eh_not_lh():
    """Equal high + lower low → debe etiquetar EH (no LH, que sería falso)."""
    s = AnalysisPromptBuilder._market_structure(high=95, low=80, prev_high=95, prev_low=85)
    assert "EH" in s and "LH" not in s


def test_structure_equal_low_label_uses_el_not_ll():
    """Higher high + equal low → debe etiquetar EL (no LL, que sería falso)."""
    s = AnalysisPromptBuilder._market_structure(high=100, low=85, prev_high=95, prev_low=85)
    assert "EL" in s and "LL" not in s


# ── R3: sección de estructura omitida si no hay datos (no header huérfano) ────

def test_structure_section_omitted_when_no_data():
    """Sin price levels, la sección ESTRUCTURA DE MERCADO no debe aparecer (R3)."""
    builder = AnalysisPromptBuilder()
    _, prompt = builder.build({"price_last": 95000.0, "system_uptime_hours": 200.0, "data_gaps": []}, {}, "")
    assert "## ESTRUCTURA DE MERCADO" not in prompt


# ── R4: el cierre del veredicto se adapta (no contradice un ACIERTO) ──────────

def _build_with_outcome(verdict: str) -> str:
    builder = AnalysisPromptBuilder()
    prev = {
        "generated_at": "2026-06-28T12:00:00+00:00",
        "direction": "LARGOS", "sesgo_corto": "x", "sesgo_largo": "y",
        "invalidation": "z", "entry": "94.800", "stop_loss": "93.500",
        "outcome_verdict": verdict, "outcome_detail": "detalle",
    }
    _, prompt = builder.build({"price_last": 95000.0, "system_uptime_hours": 200.0, "data_gaps": []}, {}, "", prev_summary=prev)
    return prompt


def test_outcome_acierto_does_not_inject_failure_text():
    """En ACIERTO no debe aparecer la instrucción de 'tu call falló' (R4)."""
    prompt = _build_with_outcome("ACIERTO")
    assert "se cumplió" in prompt
    assert "tu call anterior falló" not in prompt


def test_outcome_fallo_injects_self_critique():
    """En FALLO sí debe pedir reconocer el fallo y ajustar (R4)."""
    prompt = _build_with_outcome("FALLO")
    assert "falló" in prompt and "ajustá la tesis" in prompt


def test_outcome_sin_datos_injects_nothing():
    """SIN_DATOS no debe inyectar veredicto objetivo (R4)."""
    prompt = _build_with_outcome("SIN_DATOS")
    assert "VEREDICTO OBJETIVO" not in prompt
