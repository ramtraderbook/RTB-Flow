#!/usr/bin/env python3
"""Reproducción puntual del audit del motor legacy — RETIRADO (LB-05).

Era un script de repro one-off del arnés ``audit_indicator_edge``: corría
un replay legacy (``backend.backtest.replay`` /
``backend.backtest.config``) con una config fija. Ese motor está retirado
(ver docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md): ejecutar este script imprime
el contrato de retiro (JSON en stderr) y sale con código 2.

El edge se valida hoy con el motor Nautilus (canónico):
``scripts/run_backtest_nautilus.py``.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.backtest.retirement import emit_cli_refusal

sys.exit(
    emit_cli_refusal(
        stream=sys.stderr,
        extra=(
            "Este repro del arnés legacy está retirado; usa "
            "scripts/run_backtest_nautilus.py."
        ),
    )
)
