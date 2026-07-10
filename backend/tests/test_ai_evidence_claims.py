"""Tests v2.1 — evidence chips extraídos del texto de Claude."""
from __future__ import annotations

from backend.ai_analysis.claim_extractor import extract_evidence_blocks_from_text
from backend.ai_analysis.response_parser import AnalysisResponseParser


def _minimal_snapshot() -> dict:
    # Keys reales que `MarketDataCollector.collect()` produce hoy (ver
    # collector.py) — `absorption_signal_4h`/`trapped_longs`/`ohlcv_4h_close`
    # eran nombres fantasma sin productor y ya fueron removidos del pipeline;
    # se reemplazan acá por sus equivalentes reales (`absorption_type_4h`,
    # `trapped_longs_zones_4h`) para que el fixture deje de aceptar claves
    # muertas por accidente.
    return {
        "cvd_4h": -1250.5,
        "cvd_divergence_4h": "BEARISH",
        "cvd_divergence_strength_4h": 0.82,
        "oi_current": 98_500.0,
        "oi_change_day_pct": -1.2,
        "absorption_detected_4h": True,
        "absorption_type_4h": "COMPRADORA",
        "vpoc_4h": 95_200.0,
        "trapped_longs_zones_4h": [{"level": 95100, "buy_vol": 0.5}],
        "funding_rate": 0.0003,
        "volume_4h_regime": "HIGH",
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
    # `absorption_signal_4h` es un nombre fantasma sin productor (removido del
    # pipeline) — el real es `absorption_detected_4h`; ya no aceptar el
    # fantasma como alternativa válida.
    assert "absorption_detected_4h" in indicators
    assert "vpoc_4h" in indicators or "footprint_vpoc_4h" in indicators

    # No debe incluir indicadores no mencionados (ej: trapped)
    assert "trapped_longs_zones_4h" not in indicators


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


# ── Percentile claim extraction (F1/F3 regression) ─────────────────────────
#
# These pin the bug two independent judges found: before the fix,
# _INDICATOR_META had no "cvd_percentile"/"delta_percentile"/"delta_abs_percentile"
# entries, so _resolve_indicator returned ("", False, "", "") for every
# percentile key and extract_evidence_blocks_from_text silently dropped the
# chip (`if not section: continue`). Confirmed locally: reverting the
# _INDICATOR_META additions makes these three tests fail with empty `blocks`.

def _percentile_snapshot() -> dict:
    return {
        # Plain delta/cvd keys included alongside the percentiles — a real
        # production snapshot always has both (collector wires them
        # together). Without the plain keys present, _pick_snapshot_key's
        # prefix-fallback loop (unrelated to G1-G4) would loosely cross-match
        # the generic "delta"/"cvd" concept rules onto the percentile keys —
        # an artifact of an unrealistic fixture, not the bug under test here.
        "cvd_4h": -1250.5,
        "delta_4h": 5.0,
        "cvd_percentile_4h": 87.0,
        "delta_percentile_4h": 92.0,
        "delta_abs_percentile_4h": 95.0,
    }


def test_percentil_de_cvd_mention_resolves_to_cvd_percentile_chip():
    resolver = AnalysisResponseParser()
    blocks = extract_evidence_blocks_from_text(
        "El percentil de CVD en 4H está en zona extrema.",
        _percentile_snapshot(),
        resolve_indicator=resolver._resolve_indicator,
        format_value=resolver._format_value,
    )
    matches = [b for b in blocks if b["indicator"] == "cvd_percentile_4h"]
    assert matches, "Debe resolver un chip para cvd_percentile_4h"
    assert matches[0]["value"] == 87.0
    assert matches[0]["timeframe"] == "4h"


def test_percentil_de_delta_mention_resolves_to_delta_percentile_chip():
    resolver = AnalysisResponseParser()
    blocks = extract_evidence_blocks_from_text(
        "El percentil de delta en 4H confirma un desequilibrio fuerte.",
        _percentile_snapshot(),
        resolve_indicator=resolver._resolve_indicator,
        format_value=resolver._format_value,
    )
    matches = [b for b in blocks if b["indicator"] == "delta_percentile_4h"]
    assert matches, "Debe resolver un chip para delta_percentile_4h"
    assert matches[0]["value"] == 92.0
    assert matches[0]["timeframe"] == "4h"


def test_bare_pctl_with_delta_word_resolves_signed_delta_percentile_chip():
    # "El pctl de delta 92 en 4H" — bare (unpiped) pctl next to "delta" must
    # resolve the SIGNED rank (delta_percentile), not the magnitude one.
    resolver = AnalysisResponseParser()
    blocks = extract_evidence_blocks_from_text(
        "El pctl de delta 92 en 4H es extremo.",
        _percentile_snapshot(),
        resolve_indicator=resolver._resolve_indicator,
        format_value=resolver._format_value,
    )
    matches = [b for b in blocks if b["indicator"] == "delta_percentile_4h"]
    assert matches, "Debe resolver un chip para delta_percentile_4h"
    assert matches[0]["value"] == 92.0
    assert not any(b["indicator"] == "delta_abs_percentile_4h" for b in blocks)


def test_bare_pipe_pctl_without_delta_word_resolves_abs_delta_percentile_chip():
    # G1/G2 regression: a bare `|pctl|` claim with NO "delta" word nearby must
    # still produce a chip (G1), and it must be the MAGNITUDE one
    # (delta_abs_percentile), because `|pctl|` is taught as the magnitude
    # token in the legend — never the signed rank (G2). This test MUST FAIL
    # before the fix (no rule matched a bare `|pctl|` at all).
    resolver = AnalysisResponseParser()
    blocks = extract_evidence_blocks_from_text(
        "|pctl| 95 en 4H es un evento claro.",
        _percentile_snapshot(),
        resolve_indicator=resolver._resolve_indicator,
        format_value=resolver._format_value,
    )
    matches = [b for b in blocks if b["indicator"] == "delta_abs_percentile_4h"]
    assert matches, "Debe resolver un chip para delta_abs_percentile_4h"
    assert matches[0]["value"] == 95.0
    assert not any(b["indicator"] == "delta_percentile_4h" for b in blocks)


def test_piped_pctl_with_delta_word_resolves_abs_delta_percentile_chip():
    # G2 regression: the model quotes the MAGNITUDE value (95) alongside the
    # explicit `|pctl|` token, even with "delta" nearby — the chip must match
    # what was quoted, not silently swap in the signed rank (92).
    resolver = AnalysisResponseParser()
    blocks = extract_evidence_blocks_from_text(
        "|pctl| de delta 95 en 4H confirma un evento, no ruido.",
        _percentile_snapshot(),
        resolve_indicator=resolver._resolve_indicator,
        format_value=resolver._format_value,
    )
    matches = [b for b in blocks if b["indicator"] == "delta_abs_percentile_4h"]
    assert matches, "Debe resolver un chip para delta_abs_percentile_4h"
    assert matches[0]["value"] == 95.0
    assert not any(b["indicator"] == "delta_percentile_4h" for b in blocks)


def test_percentil_de_cvd_pins_exact_value_no_or_escape_hatch():
    resolver = AnalysisResponseParser()
    blocks = extract_evidence_blocks_from_text(
        "percentil de CVD 87 en 1H fue confirmado.",
        {"cvd_percentile_1h": 87.0},
        resolve_indicator=resolver._resolve_indicator,
        format_value=resolver._format_value,
    )
    matches = [b for b in blocks if b["indicator"] == "cvd_percentile_1h"]
    assert matches, "Debe resolver un chip para cvd_percentile_1h"
    assert matches[0]["value"] == 87.0
    assert matches[0]["timeframe"] == "1h"


def test_pctl_ciclo_cross_match_does_not_produce_delta_chip():
    # G3 regression: "el delta acompaña el pctl ciclo del CVD" must NOT get a
    # delta-percentile chip — "pctl ciclo" belongs to the CVD-cycle rule.
    resolver = AnalysisResponseParser()
    blocks = extract_evidence_blocks_from_text(
        "el delta acompaña el pctl ciclo del CVD",
        _percentile_snapshot(),
        resolve_indicator=resolver._resolve_indicator,
        format_value=resolver._format_value,
    )
    indicators = {b["indicator"] for b in blocks}
    assert not any(ind.startswith("delta_percentile") for ind in indicators)
    assert not any(ind.startswith("delta_abs_percentile") for ind in indicators)


def test_delta_rule_does_not_fire_on_volume_or_trades_percentile_sentences():
    # Negative controls: the delta percentile rule must stay scoped to delta.
    resolver = AnalysisResponseParser()
    snapshot = {
        "volume_percentile_4h": 70.0,
        "trades_percentile_4h": 55.0,
        "delta_percentile_4h": 92.0,
        "delta_abs_percentile_4h": 95.0,
    }
    for sentence in [
        "El percentil de volumen en 4H está elevado.",
        "El percentil de trades en 4H muestra actividad inusual.",
    ]:
        blocks = extract_evidence_blocks_from_text(
            sentence,
            snapshot,
            resolve_indicator=resolver._resolve_indicator,
            format_value=resolver._format_value,
        )
        indicators = {b["indicator"] for b in blocks}
        assert "delta_percentile_4h" not in indicators, sentence
        assert "delta_abs_percentile_4h" not in indicators, sentence


# ── J3 — la regla de liquidaciones ponía `liq_cascade_active` PRIMERO ──────
#
# `liq_cascade_active` es un bool GLOBAL (ventana 60s) que NUNCA es None —
# encabezando la lista de base_keys, `_pick_snapshot_key` (primer non-None
# gana) lo elegía SIEMPRE para cualquier claim de liquidaciones, dejando las
# claves per-TF (`liq_dominant`/`liq_long_vol`/`liq_short_vol`) inalcanzables
# — incluso para un claim de VOLUMEN por TF que nada tenía que ver con la
# cascada global.


def test_liquidation_volume_claim_resolves_per_tf_key_not_cascade_bool():
    """Con `liq_long_vol_4h` presente, un claim de VOLUMEN de liquidaciones en
    4H debe resolver a la clave per-TF — no al bool global de cascada. Este
    test FALLA contra el orden viejo de `base_keys`
    (`("liq_cascade_active", "liq_dominant", "liq_long_vol", "liq_short_vol")`):
    `liq_cascade_active` (bool, nunca None) ganaba siempre.
    """
    resolver = AnalysisResponseParser()
    snapshot = {"liq_long_vol_4h": 123.4, "liq_cascade_active": False}
    blocks = extract_evidence_blocks_from_text(
        "Las liquidaciones de longs en 4H fueron masivas.",
        snapshot,
        resolve_indicator=resolver._resolve_indicator,
        format_value=resolver._format_value,
    )
    indicators = {b["indicator"] for b in blocks}
    assert "liq_long_vol_4h" in indicators
    assert "liq_cascade_active" not in indicators


def test_liquidation_cascade_claim_still_resolves_cascade_bool():
    """Un claim que SÍ menciona "cascada" debe seguir resolviendo el bool
    global de cascada — la regla dedicada para cascada no debe romperse por
    el reordenamiento del volumen per-TF.
    """
    resolver = AnalysisResponseParser()
    snapshot = {"liq_cascade_active": True, "liq_long_vol_4h": 5.0}
    blocks = extract_evidence_blocks_from_text(
        "Se detectó una cascada de liquidaciones en el mercado.",
        snapshot,
        resolve_indicator=resolver._resolve_indicator,
        format_value=resolver._format_value,
    )
    indicators = {b["indicator"] for b in blocks}
    assert "liq_cascade_active" in indicators
