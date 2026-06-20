"""Excepciones compartidas para los calculadores de indicadores de backend_nautilus.

FIDELITY: estas excepciones existen para convertir fallbacks silenciosos a
wall-clock en errores explícitos. Un calculador que recibe sim-time ausente
(None) en el seam del actor es un bug de wiring, no una condición de runtime
legítima — debe fallar fuerte en lugar de filtrar wall-clock al pipeline.
"""
from __future__ import annotations


class MissingSimTimeError(ValueError):
    """Se lanza cuando un calculador necesita sim-time pero recibe None.

    El seam del Actor (NautilusTrader) inyecta tick.ts_event tanto en modo
    live como en backtest — por lo tanto, alcanzar este punto sin sim-time
    indica un wiring bug en el caller, nunca una condición esperada.
    """
