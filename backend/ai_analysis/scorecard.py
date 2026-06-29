"""Scorecard — Evaluación de aciertos del análisis IA anterior.

Compara el escenario que el modelo planteó en el análisis previo (dirección,
entrada, stop loss, invalidación) contra el recorrido REAL del precio entre ese
análisis y el momento actual.

Filosofía (alineada con la regla de fidelidad del proyecto): no confiar en la
narrativa, verificar contra la verdad independiente. Acá la verdad es el high/low
real del período obtenido de klines. Si no hay klines disponibles (red caída),
degrada a una comparación de puntos discretos (precio entonces vs ahora) sin
romper — un scorecard más débil pero honesto sobre su limitación.

Este módulo es PURO y testeable: la lógica de parseo de niveles y veredicto no
toca la red. El fetch de klines vive en el caller (module.py) y se inyecta como
high/low ya resueltos.
"""

from __future__ import annotations

import re
from typing import Any

# ── Parseo de niveles de precio en formato europeo/latino ─────────────────────
# El LLM escribe niveles como texto libre: "94.800", "$95.432,50", "zona 94.500
# - 95.000", "ruptura de 96.000". Formato europeo: punto = miles, coma = decimal.

# Token numérico europeo: 1-3 dígitos, grupos de .ddd, opcional ,dd decimal.
# También admite enteros simples sin separador de miles (ej: "94800").
_NUM_RE = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?")

# Rango de precio plausible para BTCUSDT — descarta números espurios (años como
# 2026, porcentajes, "5 niveles", etc.). El piso de 10.000 filtra años de 4 dígitos;
# BTC no cotiza por debajo desde 2020. Ajustar si el activo cambia de orden de magnitud.
_MIN_PLAUSIBLE = 10_000.0
_MAX_PLAUSIBLE = 10_000_000.0


def _european_to_float(token: str) -> float | None:
    """Convierte un token numérico europeo a float.

    "94.800"      → 94800.0
    "95.432,50"   → 95432.5
    "1.234,5"     → 1234.5
    "94800"       → 94800.0
    "0,5"         → 0.5
    """
    try:
        normalized = token.replace(".", "").replace(",", ".")
        return float(normalized)
    except (TypeError, ValueError):
        return None


def parse_price_levels(text: str) -> list[float]:
    """Extrae todos los niveles de precio plausibles de un string libre.

    Filtra a un rango plausible para BTC para descartar ruido (años como 2026,
    porcentajes, conteos). Devuelve la lista en orden de aparición, deduplicada.
    """
    if not text:
        return []
    levels: list[float] = []
    seen: set[float] = set()
    for m in _NUM_RE.finditer(text):
        val = _european_to_float(m.group(0))
        if val is None:
            continue
        if not (_MIN_PLAUSIBLE <= val <= _MAX_PLAUSIBLE):
            continue
        if val in seen:
            continue
        seen.add(val)
        levels.append(val)
    return levels


def first_level(text: str) -> float | None:
    """Devuelve el primer nivel de precio plausible de un string, o None."""
    levels = parse_price_levels(text)
    return levels[0] if levels else None


# ── Formato europeo/latino para strings de UI ─────────────────────────────────

def _eur(num: float, decimals: int = 0, signed: bool = False) -> str:
    """Formatea un número con separadores europeos (punto miles, coma decimal).

    _eur(94900.0)         → "94.900"
    _eur(95432.5, 2)      → "95.432,50"
    _eur(1.16, 2, True)   → "+1,16"
    _eur(-0.5, 2, True)   → "-0,50"

    NOTA: la lógica de formato europeo está intencionalmente duplicada en
    prompt_builder.py (num_fmt). Mantener ambas en sincronía si cambia el formato.
    """
    sign = "+" if signed else ""
    formatted = f"{num:{sign},.{decimals}f}"
    return formatted.replace(",", "_").replace(".", ",").replace("_", ".")


# ── Veredicto ─────────────────────────────────────────────────────────────────

def evaluate_scenario(
    *,
    direction: str,
    entry: str,
    stop_loss: str,
    invalidation: str,
    price_then: float | None,
    price_now: float | None,
    period_high: float | None = None,
    period_low: float | None = None,
) -> dict[str, Any]:
    """Evalúa si el escenario del análisis previo se cumplió.

    Args:
        direction: "LARGOS" | "CORTOS" | "ESPERAR".
        entry, stop_loss, invalidation: strings de texto libre del LLM.
        price_then: precio al momento del análisis previo.
        price_now: precio actual.
        period_high/period_low: extremos reales del período (de klines). Si son
            None, el veredicto degrada a comparación de puntos discretos.

    Returns:
        Dict con:
          - verdict: "ACIERTO" | "FALLO" | "PARCIAL" | "EN_CURSO" | "SIN_DATOS"
          - mode: "klines" | "discrete" — fidelidad del veredicto
          - direction_correct: bool | None
          - entry_touched / sl_hit / invalidation_hit: bool | None
          - detail: str legible para la UI
          - levels: niveles parseados {entry, sl, invalidation}
    """
    dir_u = (direction or "").upper()
    entry_lvl = first_level(entry)
    sl_lvl = first_level(stop_loss)
    inval_lvl = first_level(invalidation)
    levels = {"entry": entry_lvl, "sl": sl_lvl, "invalidation": inval_lvl}

    has_klines = period_high is not None and period_low is not None
    mode = "klines" if has_klines else "discrete"

    # Sin precio de referencia no hay nada que evaluar
    if price_then is None or price_now is None:
        return {
            "verdict": "SIN_DATOS",
            "mode": mode,
            "direction_correct": None,
            "entry_touched": None,
            "sl_hit": None,
            "invalidation_hit": None,
            "detail": "Sin precio de referencia para evaluar el escenario anterior.",
            "levels": levels,
        }

    # ESPERAR: no hay tesis direccional que evaluar
    if dir_u == "ESPERAR" or dir_u not in ("LARGOS", "CORTOS"):
        moved_pct = (price_now - price_then) / price_then * 100 if price_then else 0.0
        return {
            "verdict": "EN_CURSO",
            "mode": mode,
            "direction_correct": None,
            "entry_touched": None,
            "sl_hit": None,
            "invalidation_hit": None,
            "detail": f"Escenario ESPERAR — sin tesis direccional. Precio movió {_eur(moved_pct, 2, signed=True)}%.",
            "levels": levels,
        }

    is_long = dir_u == "LARGOS"

    # Dirección correcta: ¿el precio se movió a favor de la tesis?
    direction_correct = (price_now > price_then) if is_long else (price_now < price_then)

    # Con klines: usar los extremos reales del período para tocar niveles
    hi = period_high if has_klines else max(price_then, price_now)
    lo = period_low if has_klines else min(price_then, price_now)

    # Entrada tocada: para LARGOS se entra comprando en retroceso (low <= entry);
    # para CORTOS se entra vendiendo en rebote (high >= entry).
    entry_touched: bool | None = None
    if entry_lvl is not None:
        entry_touched = (lo <= entry_lvl) if is_long else (hi >= entry_lvl)

    # SL tocado: LARGOS si low <= SL; CORTOS si high >= SL.
    sl_hit: bool | None = None
    if sl_lvl is not None:
        sl_hit = (lo <= sl_lvl) if is_long else (hi >= sl_lvl)

    # Invalidación tocada: misma direccionalidad que el SL.
    invalidation_hit: bool | None = None
    if inval_lvl is not None:
        invalidation_hit = (lo <= inval_lvl) if is_long else (hi >= inval_lvl)

    # ── Veredicto ─────────────────────────────────────────────────────────
    # Limitación honesta: con solo high/low del período NO conocemos el orden
    # temporal (si tocó target antes o después que SL). Lo reflejamos en PARCIAL.
    stopped = bool(sl_hit) or bool(invalidation_hit)

    if stopped and direction_correct:
        verdict = "PARCIAL"
        detail = (
            "Escenario tocó SL/invalidación en algún momento del período, aunque el "
            "precio terminó a favor. Sin orden intra-período no se puede afirmar acierto limpio."
        )
    elif stopped:
        verdict = "FALLO"
        detail = "El precio alcanzó el stop loss / nivel de invalidación. Escenario invalidado."
    elif direction_correct:
        verdict = "ACIERTO"
        detail = "El precio se movió a favor de la tesis sin tocar el stop loss ni la invalidación."
    else:
        verdict = "FALLO"
        detail = "El precio se movió en contra de la tesis."

    moved_pct = (price_now - price_then) / price_then * 100 if price_then else 0.0
    detail += f" Precio {_eur(price_then, 2)}→{_eur(price_now, 2)} ({_eur(moved_pct, 2, signed=True)}%)."
    if has_klines:
        detail += f" Rango real: {_eur(lo, 2)}–{_eur(hi, 2)}."

    return {
        "verdict": verdict,
        "mode": mode,
        "direction_correct": direction_correct,
        "entry_touched": entry_touched,
        "sl_hit": sl_hit,
        "invalidation_hit": invalidation_hit,
        "detail": detail,
        "levels": levels,
    }
