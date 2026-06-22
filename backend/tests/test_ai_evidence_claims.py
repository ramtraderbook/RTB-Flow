"""Tests v2.1 — evidence chips extraídos del texto de Claude."""
from __future__ import annotations

from backend.ai_analysis.claim_extractor import extract_evidence_blocks_from_text
from backend.ai_analysis.response_parser import AnalysisResponseParser


def _minimal_snapshot() -> dict:
    return {
        "cvd_4h": -1250.5,
        "cvd_divergence_4h": "BEARISH",
        "cvd_divergence_strength_4h": 0.82,
        "oi_current": 98_500.0,
        "oi_change_day_pct": -1.2,
        "absorption_detected_4h": True,
        "absorption_signal_4h": "REVERSAL",
        "vpoc_4h": 95_200.0,
        "trapped_longs": [{"price": 95100, "qty": 0.5}],
        "funding_rate": 0.0003,
        "volume_4h_regime": "HIGH",
        "ohlcv_4h_close": 95400.0,
    }


_SAMPLE_ANALYSIS = """
PASO 1 — INTERPRETACIÓN POR TIMEFRAME
En 4H el CVD muestra divergencia bajista respecto al precio.
El OI diario contrajo levemente en las últimas 24h.

PASO 2 — SEÑALES CLAVE
- Absorción 4H detectada en la zona de soporte.
- VPOC 4H actúa como imán de precio.

PASO 3 — ANÁLISIS CONVERGENTE
La narrativa combina flujo vendedor en CVD 4H con funding rate moderado.

PASO 4 — PLAN DE ACCIÓN OPERATIVO
⚠️ Escenario de alta probabilidad: divergencia CVD 4H sin confirmación de OI.

PASO 5 — TWEETS
Versión A — ignorado por extractor

RESUMEN EJECUTIVO
Sesgo corto plazo: bajista por CVD 4H.
"""


def test_extracts_claims_from_claude_text_not_snapshot_dump():
    parser = AnalysisResponseParser()
    parsed = parser.parse(_SAMPLE_ANALYSIS, snapshot=_minimal_snapshot())
    blocks = parsed["evidence_blocks"]

    assert blocks, "Debe haber chips cuando Claude menciona indicadores"
    assert all(b.get("source") == "text_v2_1" for b in blocks)

    indicators = {b["indicator"] for b in blocks}
    assert "cvd_divergence_4h" in indicators or "cvd_4h" in indicators
    assert "absorption_detected_4h" in indicators or "absorption_signal_4h" in indicators
    assert "vpoc_4h" in indicators or "footprint_vpoc_4h" in indicators

    # No debe incluir indicadores no mencionados (ej: trapped, ohlcv close)
    assert "trapped_longs" not in indicators
    assert "ohlcv_4h_close" not in indicators


def test_claim_is_real_sentence_not_generic_description():
    parser = AnalysisResponseParser()
    parsed = parser.parse(_SAMPLE_ANALYSIS, snapshot=_minimal_snapshot())
    cvd_blocks = [
        b for b in parsed["evidence_blocks"]
        if "cvd" in b["indicator"].lower()
    ]
    assert cvd_blocks
    claim = cvd_blocks[0]["claim"].lower()
    assert "cvd" in claim
    assert "divergencia" in claim or "4h" in claim or "4 h" in claim
    assert not claim.startswith("CVD acumulado [")


def test_tf_resolved_from_sentence_context():
    snapshot = {"cvd_divergence_4h": "BEARISH", "cvd_divergence_1h": "NEUTRAL"}
    blocks = extract_evidence_blocks_from_text(
        "En 4H el CVD muestra divergencia bajista respecto al precio.",
        snapshot,
        resolve_indicator=AnalysisResponseParser()._resolve_indicator,
        format_value=AnalysisResponseParser()._format_value,
    )
    assert len(blocks) == 1
    assert blocks[0]["indicator"] == "cvd_divergence_4h"
    assert blocks[0]["timeframe"] == "4h"


def test_fallback_to_snapshot_when_no_mentions():
    parser = AnalysisResponseParser()
    text = """
PASO 1 — INTERPRETACIÓN POR TIMEFRAME
El mercado está indeciso sin señales claras de flujo.

PASO 2 — SEÑALES CLAVE
Nada relevante por ahora.

PASO 3 — ANÁLISIS CONVERGENTE
Esperar confirmación.

PASO 4 — PLAN DE ACCIÓN OPERATIVO
⚠️ Escenario de alta probabilidad: esperar mejor definición.

PASO 5 — TWEETS
Versión A — tweet

RESUMEN EJECUTIVO
Sesgo corto plazo: neutral.
"""
    parsed = parser.parse(text, snapshot=_minimal_snapshot())
    assert parsed["evidence_blocks"]
    assert any(b.get("source") == "snapshot_v2_0" for b in parsed["evidence_blocks"])
    assert any(w["type"] == "evidence_fallback" for w in parsed["parse_warnings"])


def test_empty_snapshot_returns_no_blocks():
    parser = AnalysisResponseParser()
    parsed = parser.parse(_SAMPLE_ANALYSIS, snapshot={})
    assert parsed["evidence_blocks"] == []