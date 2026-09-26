#!/usr/bin/env python3
"""Auditoría empírica de cobertura de indicadores del motor legacy — RETIRADA (LB-05).

Este script era el arnés de medición de cobertura del backtester legacy:
monkeypatcheaba ``BaseIndicatorModule._set``, corría el replay legacy
(``backend.backtest.replay`` / ``backend.backtest.config``) y emitía
``backend/backtest/indicator_coverage.json`` +
``indicator_coverage_effective.json``. Ese motor está retirado (ver
docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md): ejecutar este script imprime el
contrato de retiro (JSON en stderr) y sale con código 2.

Estado de los JSON de cobertura:
  - ``backend/backtest/indicator_coverage.json`` y
    ``indicator_coverage_effective.json`` quedan como FROZEN artifacts:
    ya no se regeneran y NO tienen ningún lector en runtime (verificado:
    ``backend/api/cache_routes.py`` solo cuenta archivos de cache por
    nombre; el catálogo del Generator no los lee).
  - La evidencia de cobertura actual sale del runner Nautilus:
    ``scripts/run_backtest_nautilus.py`` emite ``metrics["indicator_coverage"]``.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.backtest.retirement import emit_cli_refusal

sys.exit(
    emit_cli_refusal(
        stream=sys.stderr,
        extra=(
            "Este arnés de diagnóstico del motor legacy está retirado; "
            "los JSON de cobertura quedan congelados y la cobertura actual "
            "la emite scripts/run_backtest_nautilus.py "
            "(metrics['indicator_coverage'])."
        ),
    )
)
