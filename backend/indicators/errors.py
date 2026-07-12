"""Excepciones compartidas para los calculadores de indicadores de backend/
(motor Legacy).

FIDELITY: estas excepciones existen para convertir fallbacks silenciosos a
wall-clock en errores explícitos. Un calculador que necesita sim-time y
recibe None/0 en el seam del caller (replay de aggTrades en backtest, WS de
Binance en live) es un bug de wiring, no una condición de runtime legítima —
debe fallar fuerte en lugar de filtrar wall-clock al pipeline.

Duplicado deliberado del equivalente en backend_nautilus/indicators/errors.py
(no acoplar los motores Legacy/Nautilus).
"""
from __future__ import annotations


class MissingSimTimeError(ValueError):
    """Se lanza cuando un calculador necesita sim-time pero recibe None/0.

    En backtest, el sim-time llega siempre desde el replay de aggTrades/klines
    históricos; en live, desde el WS de Binance — por lo tanto, alcanzar este
    punto sin sim-time indica un wiring bug en el caller, nunca una condición
    esperada.
    """
