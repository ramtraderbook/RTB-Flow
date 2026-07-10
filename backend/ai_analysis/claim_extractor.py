"""Extracción v2.1 de evidence blocks desde el texto de Claude.

Escanea las afirmaciones del análisis (PASOS 1–4 + RESUMEN) y las cruza con el
snapshot de indicadores. Solo genera chips para conceptos que Claude mencionó
explícitamente — no lista todo el snapshot.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable


# TF detectables en el texto (orden: más específico primero)
_TF_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("1D", re.compile(r"\b1\s*D\b|\bdiari[oa]s?\b", re.I)),
    ("4h", re.compile(r"\b4\s*H\b", re.I)),
    ("1h", re.compile(r"\b1\s*H\b", re.I)),
    ("1W", re.compile(r"\b1\s*W\b|\bsemanal(?:es)?\b", re.I)),
    ("1M", re.compile(r"\b1\s*M\b|\bmensual(?:es)?\b", re.I)),
    ("15m", re.compile(r"\b15\s*M\b", re.I)),
    ("5m", re.compile(r"\b5\s*M\b", re.I)),
]


@dataclass(frozen=True)
class _ConceptRule:
    """Regla de detección: patrón en texto → candidatos de clave en snapshot."""

    pattern: re.Pattern[str]
    base_keys: tuple[str, ...]
    default_tf: str = ""


# Más específico primero — evita que "CVD" capture antes que "divergencia CVD".
_CONCEPT_RULES: tuple[_ConceptRule, ...] = (
    _ConceptRule(
        re.compile(r"divergencia.{0,40}\bCVD\b|\bCVD\b.{0,40}diverg", re.I),
        ("cvd_divergence", "cvd_divergence_strength", "cvd_divergence_bars"),
    ),
    _ConceptRule(re.compile(r"\bCVD\b|cumulative\s+volume\s+delta", re.I), ("cvd", "cvd_direction", "cvd_session")),
    # Percentiles de flujo (delta/CVD). El orden de las reglas NO es load-bearing:
    # el loop de abajo aplica TODAS las reglas que matcheen una oración, y el
    # dedupe es por (base_key, tf) independiente por regla — así que una oración
    # con "percentil de delta" produce el chip del percentil Y el chip genérico
    # de delta (más evidencia, no evidencia contradictoria).
    _ConceptRule(
        re.compile(r"percentil.{0,25}\bCVD\b|\bCVD\b.{0,25}percentil|pctl\s+ciclo", re.I),
        ("cvd_percentile",),
    ),
    # Signed pctl / "percentil de delta" — resolves the SIGNED rank first.
    # Excludes the bare `|pctl|` (magnitude) token via the pipe lookaround so
    # it never fires on a magnitude claim (see the dedicated rule below), and
    # excludes "pctl ciclo" (that belongs to the CVD-cycle rule, not delta).
    _ConceptRule(
        re.compile(
            r"percentil.{0,25}\bdelta\b|\bdelta\b.{0,25}percentil"
            r"|\bdelta\b.{0,25}(?<!\|)\bpctl\b(?!\s*ciclo)(?!\|)"
            r"|(?<!\|)\bpctl\b(?!\s*ciclo)(?!\|).{0,25}\bdelta\b",
            re.I,
        ),
        ("delta_percentile", "delta_abs_percentile"),
    ),
    # Bare `|pctl|` — the legend teaches this as standalone MAGNITUDE
    # vocabulary, so it must resolve even without the word "delta" nearby
    # (G1), and it must resolve delta_abs_percentile FIRST (G2) since the
    # value quoted alongside `|pctl|` is the magnitude rank, not the signed one.
    _ConceptRule(
        re.compile(r"\|\s*pctl\s*\|", re.I),
        ("delta_abs_percentile", "delta_percentile"),
    ),
    _ConceptRule(
        re.compile(r"delta\s+acumulad|acumulado\s+.{0,20}delta", re.I),
        ("delta_accum_24bars", "delta_accum_24bars_n"),
    ),
    _ConceptRule(re.compile(r"\bdelta\b(?!\s*acumul)", re.I), ("delta", "delta_closed", "delta_direction")),
    _ConceptRule(
        re.compile(r"open\s+interest|\bOI\b|inter[eé]s\s+abierto", re.I),
        ("oi_current", "oi_change_day_pct", "oi_change_4h_pct", "oi_change_1h_pct", "oi_squeeze", "oi_alignment"),
    ),
    _ConceptRule(re.compile(r"\bOI\s+squeeze\b|squeeze\s+.{0,20}\bOI\b", re.I), ("oi_squeeze", "oi_squeeze_bars")),
    _ConceptRule(re.compile(r"divergencia.{0,30}\bOI\b|\bOI\b.{0,30}diverg|flush", re.I), ("oi_divergence", "oi_flush")),
    _ConceptRule(
        re.compile(r"absorci[oó]n", re.I),
        ("absorption_detected", "absorption_strength", "absorption_type"),
    ),
    _ConceptRule(
        re.compile(r"imbalance|desequilibrio\s+stacked|stacked\s+(?:buy|sell)", re.I),
        ("imbalance_stacked_buy", "imbalance_stacked_sell", "imbalance_ratio"),
    ),
    _ConceptRule(re.compile(r"\bVPOC\b|punto\s+de\s+control", re.I), ("vpoc", "footprint_vpoc", "vpoc_position", "vpoc_tap")),
    _ConceptRule(re.compile(r"\bVAH\b|value\s+area\s+high", re.I), ("vah", "footprint_vah", "vah_position", "vah_tap")),
    _ConceptRule(re.compile(r"\bVAL\b|value\s+area\s+low", re.I), ("val", "footprint_val", "val_position", "val_tap")),
    _ConceptRule(
        re.compile(r"\bVWAP\b", re.I),
        ("vwap_session", "vwap_weekly", "vwap_monthly", "vwap_semiannual", "vwap_annual", "price_vs_vwap_session_pct"),
    ),
    _ConceptRule(re.compile(r"naked\s+vpoc", re.I), ("naked_vpocs_daily", "naked_vpocs_weekly", "naked_vpocs_monthly")),
    _ConceptRule(
        re.compile(r"\bDOM\b|libro\s+de\s+ordenes|depth\s+of\s+market|muros?\s+(?:pasivos?|bid|ask)", re.I),
        ("dom_pressure", "bid_ask_ratio", "bid_walls", "ask_walls", "nearest_support", "nearest_resistance", "zone_analysis"),
    ),
    _ConceptRule(
        re.compile(r"order\s+book|profundidad\s+.{0,15}libro|ob\s+depth", re.I),
        ("ob_depth_ratio_1pct", "ob_depth_ratio_2pct", "ob_depth_ratio_5pct", "ob_depth_pressure"),
    ),
    # Cascada (ventana GLOBAL de 60s, sin variante por TF): regla dedicada,
    # matcheada por un patrón específico de cascada — no comparte base_keys
    # con la regla de volumen/lado de abajo.
    _ConceptRule(
        re.compile(r"cascada(?:\s+de\s+liquidaci\w*)?|liq\s+cascade", re.I),
        ("liq_cascade_active",),
    ),
    # Liquidaciones por TF (volumen/lado dominante). `liq_cascade_active` es
    # un bool GLOBAL que NUNCA es None — si encabezara esta lista, ganaría
    # SIEMPRE en `_pick_snapshot_key` (primer non-None) para cualquier claim
    # de liquidaciones, dejando las claves per-TF (liq_dominant/liq_long_vol/
    # liq_short_vol) inalcanzables. Van primero; cascade queda de fallback
    # AL FINAL solo por si ninguna key per-TF está disponible.
    _ConceptRule(
        re.compile(r"liquidaciones?", re.I),
        ("liq_dominant", "liq_long_vol", "liq_short_vol", "liq_cascade_active"),
    ),
    _ConceptRule(re.compile(r"trapped|atrapad[oa]s?", re.I), ("trapped_longs_zones", "trapped_shorts_zones")),
    _ConceptRule(re.compile(r"sweep|barrid[oa]s?\s+de\s+liquidez", re.I), ("sweeps_recent",)),
    _ConceptRule(
        re.compile(r"net\s+position|long/short\s+ratio|top\s+traders?", re.I),
        ("net_ls_ratio", "net_divergence", "net_long_pct", "net_short_pct"),
    ),
    _ConceptRule(
        re.compile(r"funding\s+rate|tasa\s+de\s+funding", re.I),
        ("funding_rate", "next_funding_time"),
    ),
    _ConceptRule(
        re.compile(r"volume\s+profile|perfil\s+de\s+volumen|footprint", re.I),
        ("vpoc", "vah", "val", "footprint_vpoc", "footprint_vah", "footprint_val", "footprint_delta"),
    ),
    _ConceptRule(
        re.compile(r"r[eé]gimen\s+de\s+volumen|volume\s+regime|z-?score\s+.{0,10}volumen", re.I),
        ("volume_regime", "volume_zscore", "volume_percentile", "volume_unusual"),
    ),
    _ConceptRule(
        re.compile(r"trade\s+activity|actividad\s+de\s+trades|whale|retail", re.I),
        ("trades_regime", "trades_vol_divergence", "trades_zscore", "aggressive_recent_whales"),
    ),
    _ConceptRule(
        re.compile(r"breakout|ruptura\s+.{0,20}(?:m[aá]ximo|m[ií]nimo|nivel)", re.I),
        (
            "price_high_daily_breakout", "price_low_daily_breakout",
            "price_high_weekly_breakout", "price_low_weekly_breakout",
            "price_high_monthly_breakout", "price_low_monthly_breakout",
        ),
    ),
    _ConceptRule(re.compile(r"\btap\b|toque\s+.{0,15}nivel", re.I), ("vpoc_tap", "vah_tap", "val_tap", "vwap_session_tap")),
)


def _strip_md(text: str) -> str:
    text = re.sub(r"\*{1,3}|~~", "", text)
    text = re.sub(r"(?<!\w)_{1,3}(?!\w)", "", text)
    text = re.sub(r"`+", "", text)
    text = re.sub(r"\[([^\]]+)\]\([^\)]*\)", r"\1", text)
    return text.strip()


def _split_sentences(text: str) -> list[str]:
    """Parte el análisis en unidades cortas aptas para claims."""
    cleaned = _strip_md(text)
    if not cleaned:
        return []

    chunks = re.split(r"(?<=[.!?])\s+|\n+", cleaned)
    sentences: list[str] = []
    for chunk in chunks:
        line = chunk.strip(" -•*\t")
        if len(line) < 12:
            continue
        sentences.append(line)
    return sentences


def _detect_timeframe(sentence: str) -> str:
    for tf, pattern in _TF_PATTERNS:
        if pattern.search(sentence):
            return tf
    return ""


def _snapshot_key_candidates(base_key: str, tf: str) -> list[str]:
    """Genera claves candidatas en el snapshot para un concepto + TF."""
    keys: list[str] = []
    if tf:
        keys.append(f"{base_key}_{tf}")
        if base_key.startswith("volume_"):
            stat = base_key[len("volume_"):]
            keys.append(f"volume_{tf}_{stat}")
        elif base_key.startswith("trades_"):
            stat = base_key[len("trades_"):]
            keys.append(f"trades_{tf}_{stat}")
        elif base_key in ("vpoc", "vah", "val"):
            keys.append(f"{base_key}_{tf}")
            keys.append(f"footprint_{base_key}_{tf}")
        elif base_key.startswith("footprint_"):
            keys.append(f"{base_key}_{tf}")
        elif base_key.startswith("cvd"):
            keys.append(f"{base_key}_{tf}" if "_" in base_key else f"cvd_{tf}")
        elif base_key.startswith("delta"):
            keys.append(f"{base_key}_{tf}")
    keys.append(base_key)
    return keys


def _pick_snapshot_key(
    base_keys: tuple[str, ...],
    tf_hint: str,
    snapshot: dict[str, Any],
) -> str | None:
    """Elige la mejor clave del snapshot para un concepto mencionado."""
    for base in base_keys:
        for candidate in _snapshot_key_candidates(base, tf_hint):
            if candidate in snapshot and snapshot[candidate] is not None:
                return candidate

    # Búsqueda por prefijo cuando el TF está en la clave pero el nombre varía.
    for base in base_keys:
        for key, value in snapshot.items():
            if value is None:
                continue
            if not key.startswith(base):
                continue
            if tf_hint and not key.endswith(f"_{tf_hint}") and f"_{tf_hint}_" not in key:
                continue
            return key
    return None


def extract_evidence_blocks_from_text(
    analysis_text: str,
    snapshot: dict[str, Any],
    *,
    resolve_indicator: Callable[[str], tuple[str, bool, str, str]],
    format_value: Callable[[str, Any], Any],
    max_claim_len: int = 280,
) -> list[dict[str, Any]]:
    """Extrae evidence blocks cruzando texto de Claude con el snapshot.

    Returns:
        Lista de bloques con claim = frase real del análisis (no descripción genérica).
    """
    if not analysis_text.strip() or not snapshot:
        return []

    blocks: list[dict[str, Any]] = []
    seen: set[str] = set()

    for sentence in _split_sentences(analysis_text):
        tf_hint = _detect_timeframe(sentence)

        for rule in _CONCEPT_RULES:
            if not rule.pattern.search(sentence):
                continue

            raw_key = _pick_snapshot_key(rule.base_keys, tf_hint or rule.default_tf, snapshot)
            if not raw_key:
                continue

            section, verifiable, base_key, tf = resolve_indicator(raw_key)
            if not section:
                continue

            dedup_key = f"{base_key}|{tf}"
            if dedup_key in seen:
                continue
            seen.add(dedup_key)

            value = snapshot.get(raw_key)
            if value is None:
                continue

            claim = sentence.strip()
            if len(claim) > max_claim_len:
                claim = claim[: max_claim_len - 1].rstrip() + "…"

            blocks.append({
                "claim": claim,
                "indicator": raw_key,
                "value": format_value(raw_key, value),
                "timeframe": tf,
                "verifiable": verifiable,
                "frontend_section": section,
                "source": "text_v2_1",
            })

    return blocks