"""Tests FASE A — mejoras de calidad del prompt AI (puntos 1-4).

Cubre:
- Punto 1: omisión de líneas de datos muertas (N/D) del prompt.
- Punto 2: el bloque <razonamiento> previo no contamina el parseo de secciones.
- Punto 3: principios de anclaje cuantitativo presentes en el system prompt.
- Punto 4: extracción de probabilidades de escenario del resumen ejecutivo.
"""

from __future__ import annotations

from backend.ai_analysis.prompt_builder import AnalysisPromptBuilder
from backend.ai_analysis.response_parser import AnalysisResponseParser


# ── Punto 1: pruning de líneas muertas ────────────────────────────────────────

def test_prune_drops_fully_dead_line() -> None:
    text = "CVD diario: N/D | Dirección: N/D | Divergencia: N/D"
    assert AnalysisPromptBuilder._prune_dead_lines(text) == ""


def test_prune_keeps_line_with_numbers() -> None:
    text = "OI actual: 98500 BTC | Cambio 1H: N/D"
    assert AnalysisPromptBuilder._prune_dead_lines(text) == text


def test_prune_keeps_boolean_line_absence_is_signal() -> None:
    # La ausencia de absorción (NO) es información — no debe eliminarse
    text = "Absorción 4H: NO | Tipo: N/D | Señal: N/D"
    assert AnalysisPromptBuilder._prune_dead_lines(text) == text


def test_prune_keeps_headers_and_instructions() -> None:
    text = "## TIMEFRAME DIARIO — MACRO\n- 1D primero: macro y sesgo dominante"
    assert AnalysisPromptBuilder._prune_dead_lines(text) == text


def test_build_user_prompt_has_no_fully_dead_lines() -> None:
    builder = AnalysisPromptBuilder()
    sparse_snapshot = {
        "price_last": 95000.0,
        "system_uptime_hours": 200.0,
        "data_gaps": [],
    }
    _, user_prompt = builder.build(sparse_snapshot, {}, "")
    for line in user_prompt.split("\n"):
        if "N/D" in line and not any(ch.isdigit() for ch in line):
            # Una línea con N/D sin dígitos solo se permite si tiene booleano informativo
            assert ("NO" in line or "SÍ" in line), f"Línea muerta no podada: {line!r}"


# ── Punto 2: razonamiento previo no rompe el parseo ───────────────────────────

def test_scratchpad_before_step1_is_ignored() -> None:
    raw = """<razonamiento>
El flujo macro es comprador pero el 4H muestra agotamiento.
Sopeso la contradicción antes de decidir.
</razonamiento>

PASO 1 — INTERPRETACIÓN POR TIMEFRAME
El diario es alcista.

PASO 2 — SEÑALES CLAVE
- Absorción 4H.

PASO 3 — ANÁLISIS CONVERGENTE
Convergencia alcista.

PASO 4 — PLAN DE ACCIÓN OPERATIVO
🔍 Trade de alta probabilidad detectado: largos en soporte.
Dirección: LARGOS

PASO 5 — TWEETS DE ANÁLISIS
📝 Versión A — Tweet
texto

RESUMEN EJECUTIVO
Dirección: Largos
"""
    parser = AnalysisResponseParser()
    parsed = parser.parse(raw, snapshot={})
    # El razonamiento NO debe filtrarse al step1
    assert "razonamiento" not in parsed["sections"]["step1"].lower()
    assert "agotamiento" not in parsed["sections"]["step1"].lower()
    assert parsed["sections"]["step1"].strip().startswith("El diario es alcista")
    assert parsed["executive"]["direction"] == "LARGOS"
    # El razonamiento se conserva aparte para auditoría
    assert "agotamiento" in parsed["reasoning"].lower()


def test_reasoning_empty_when_no_block() -> None:
    raw = "PASO 1 — INTERPRETACIÓN\nsin razonamiento previo"
    parsed = AnalysisResponseParser().parse(raw, snapshot={})
    assert parsed["reasoning"] == ""


# ── Punto 3: principios profesionales en el system prompt ─────────────────────

def test_system_prompt_includes_quant_anchoring_and_reasoning() -> None:
    builder = AnalysisPromptBuilder()
    system_prompt, _ = builder.build({"price_last": 1.0}, {}, "")
    assert "<razonamiento>" in system_prompt
    assert "ANCLAJE CUANTITATIVO" in system_prompt
    assert "Probabilidades de escenario" in system_prompt


# ── Punto 4: extracción de probabilidades ─────────────────────────────────────

def test_extract_scenarios_parses_three_bands() -> None:
    summary = """
🎲 Probabilidades de escenario (deben sumar 100):
   Alcista: 55%
   Lateral: 30%
   Bajista: 15%
"""
    s = AnalysisResponseParser._extract_scenarios(summary)
    assert s == {"alcista": 55, "lateral": 30, "bajista": 15}


def test_extract_scenarios_accepts_rango_synonym() -> None:
    summary = "Alcista: 20%\nRango: 60%\nBajista: 20%"
    s = AnalysisResponseParser._extract_scenarios(summary)
    assert s == {"alcista": 20, "lateral": 60, "bajista": 20}


def test_extract_scenarios_returns_empty_when_incomplete() -> None:
    summary = "Alcista: 70%\nBajista: 30%"  # falta lateral
    assert AnalysisResponseParser._extract_scenarios(summary) == {}


def test_executive_carries_scenarios_field() -> None:
    raw = """PASO 4 — PLAN DE ACCIÓN OPERATIVO
Dirección: LARGOS

RESUMEN EJECUTIVO
🎲 Probabilidades de escenario:
   Alcista: 50%
   Lateral: 35%
   Bajista: 15%
"""
    parser = AnalysisResponseParser()
    parsed = parser.parse(raw, snapshot={})
    assert parsed["executive"]["scenarios"] == {"alcista": 50, "lateral": 35, "bajista": 15}


# ── FIX 7: scenario sum validation ───────────────────────────────────────────

def test_extract_scenarios_returns_empty_when_sum_exceeds_100() -> None:
    """Si la suma de los tres escenarios no es ≈100, devuelve {} (FIX 7)."""
    summary = "Alcista: 80%\nLateral: 50%\nBajista: 30%"  # suma = 160
    assert AnalysisResponseParser._extract_scenarios(summary) == {}


def test_extract_scenarios_accepts_sum_within_tolerance() -> None:
    """Suma de 99 (diferencia de 1) sí debe aceptarse (FIX 7, tolerancia ±1)."""
    summary = "Alcista: 50%\nLateral: 30%\nBajista: 19%"  # suma = 99
    result = AnalysisResponseParser._extract_scenarios(summary)
    assert result == {"alcista": 50, "lateral": 30, "bajista": 19}


def test_extract_scenarios_rejects_sum_below_100() -> None:
    """Suma de 60 también debe ser rechazada como inválida (FIX 7)."""
    summary = "Alcista: 20%\nLateral: 20%\nBajista: 20%"  # suma = 60
    assert AnalysisResponseParser._extract_scenarios(summary) == {}


# ── FIX 7: suma 101 aceptada dentro de tolerancia ±1 ─────────────────────────

def test_extract_scenarios_accepts_sum_101():
    """Suma de 101 (51+30+20) debe aceptarse — tolerancia ±1 (FIX 7)."""
    summary = "Alcista: 51%\nLateral: 30%\nBajista: 20%"  # suma = 101
    result = AnalysisResponseParser._extract_scenarios(summary)
    assert result != {}


# ── R2: el pruner NO debe comerse su propia instrucción de campos no disponibles ─

def test_prune_keeps_instruction_about_unavailable_fields():
    """La nota de instrucción sobre campos no disponibles debe sobrevivir al pruner (R2)."""
    builder = AnalysisPromptBuilder()
    _, prompt = builder.build({"price_last": 95000.0, "system_uptime_hours": 200.0, "data_gaps": []}, {}, "")
    assert "no lo infieras" in prompt  # la instrucción sigue presente
