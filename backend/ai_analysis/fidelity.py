"""Fidelity — Verificación de coherencia entre la narrativa del LLM y el snapshot.

Análogo, para el análisis textual, de la regla de fidelidad del backtester: no
confiar en lo que el modelo DICE, verificarlo contra la verdad independiente (el
snapshot numérico). Si el modelo afirma "CVD 4H alcista" pero el snapshot dice que
la dirección del CVD 4H es bajista, eso es una contradicción que el trader debe ver.

Diseño DELIBERADAMENTE conservador: solo verifica claims direccionales inequívocos
sobre indicadores que tienen una dirección objetiva en el snapshot (CVD, Delta). Un
verificador ruidoso que produce falsos positivos es peor que no tenerlo — preferimos
no marcar una contradicción dudosa que inventar una que no existe.
"""

from __future__ import annotations

import re
from typing import Any

# Términos de dirección y su polaridad normalizada
_BULLISH_TERMS = ("alcista", "comprador", "compradora", "bullish", "positivo", "al alza")
_BEARISH_TERMS = ("bajista", "vendedor", "vendedora", "bearish", "negativo", "a la baja")

# Tokens de negación que invalidan un término direccional inmediatamente siguiente
_NEGATION_TOKENS = frozenset(("no", "sin", "tampoco", "ni"))

# Indicadores con dirección objetiva verificable: (etiqueta en texto, clave snapshot)
# La clave snapshot lleva sufijo de TF que se completa al construir.
_DIRECTIONAL_INDICATORS = {
    "cvd": "cvd_direction",
    "delta": "delta_direction",
}

_TFS = ("1h", "4h", "1D")
# Sinónimos de TF tal como el modelo los escribe en español
_TF_ALIASES = {
    "1h": ("1h", "1 h", "1hora", "1 hora", "horario"),
    "4h": ("4h", "4 h", "4hs", "4 horas"),
    "1D": ("1d", "1 d", "diario", "diaria", "1día", "1 día"),
}


def _term_is_negated(text_lower: str, term: str) -> bool:
    """Devuelve True si TODAS las apariciones del término están inmediatamente
    precedidas (dentro de ~15 chars / ~3 palabras) por un token de negación.

    Si hay al menos una aparición no negada, devuelve False.
    """
    idx = text_lower.find(term)
    found_any = False
    while idx >= 0:
        found_any = True
        window = text_lower[max(0, idx - 15):idx]
        words_before = window.split()
        if not any(w in _NEGATION_TOKENS for w in words_before[-3:]):
            return False  # hay al menos una ocurrencia no negada → el término aplica
        idx = text_lower.find(term, idx + 1)
    return found_any  # True solo si todas las ocurrencias estaban negadas


def _polarity(text: str) -> str | None:
    """Devuelve 'bull' | 'bear' | None según los términos direccionales presentes.

    Los términos inmediatamente precedidos por una negación ("no", "sin",
    "tampoco", "ni") dentro de ~15 chars / ~3 palabras se excluyen del cómputo.
    Si tras la negación la polaridad queda ambigua o ausente, devuelve None.
    """
    t = text.lower()
    has_bull = any(
        term in t and not _term_is_negated(t, term)
        for term in _BULLISH_TERMS
    )
    has_bear = any(
        term in t and not _term_is_negated(t, term)
        for term in _BEARISH_TERMS
    )
    if has_bull and not has_bear:
        return "bull"
    if has_bear and not has_bull:
        return "bear"
    return None  # ambiguo o ausente → no opinar


def _snapshot_polarity(value: Any) -> str | None:
    """Normaliza el valor de dirección del snapshot a 'bull' | 'bear' | None."""
    if value is None:
        return None
    v = str(value).lower()
    if any(term in v for term in ("alcista", "bull", "buy", "comprador", "up", "positivo")):
        return "bull"
    if any(term in v for term in ("bajista", "bear", "sell", "vendedor", "down", "negativo")):
        return "bear"
    return None


def check_narrative_fidelity(text: str, snapshot: dict) -> list[dict]:
    """Detecta contradicciones entre la narrativa y el snapshot.

    Escanea el texto buscando claims direccionales sobre CVD/Delta por timeframe y
    los compara con la dirección objetiva del snapshot. Devuelve una lista de
    warnings con estructura {type, message, detail} para mostrar en la UI.

    Solo marca contradicciones de polaridad OPUESTA y clara. Si el claim es ambiguo
    o el snapshot no tiene dato, no genera warning.
    """
    if not text or not snapshot:
        return []

    warnings: list[dict] = []
    lines = text.split("\n")

    for indicator_label, snap_base in _DIRECTIONAL_INDICATORS.items():
        for tf in _TFS:
            snap_key = f"{snap_base}_{tf}"
            snap_val = snapshot.get(snap_key)
            snap_pol = _snapshot_polarity(snap_val)
            if snap_pol is None:
                continue  # sin verdad objetiva → no se puede verificar

            aliases = _TF_ALIASES.get(tf, (tf,))
            for line in lines:
                low = line.lower()
                if indicator_label not in low:
                    continue
                # ¿menciona este TF en la misma línea?
                if not any(alias in low for alias in aliases):
                    continue
                claim_pol = _polarity(line)
                if claim_pol is None:
                    continue
                if claim_pol != snap_pol:
                    warnings.append({
                        "type": "fidelity_contradiction",
                        "message": (
                            f"{indicator_label.upper()} {tf.upper()}: la narrativa sugiere "
                            f"{'alcista' if claim_pol == 'bull' else 'bajista'} pero el dato es "
                            f"{'alcista' if snap_pol == 'bull' else 'bajista'} ({snap_val})."
                        ),
                        "detail": {
                            "indicator": snap_key,
                            "claim_polarity": claim_pol,
                            "snapshot_polarity": snap_pol,
                            "snapshot_value": str(snap_val),
                        },
                    })
                    break  # un warning por indicador+TF basta

    return warnings
