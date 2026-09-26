#!/usr/bin/env python3
"""cProfile sobre ``replay_strategy_from_cache`` — RETIRADO (LB-05).

Era el profiler del replay del indicator stream cache LEGACY del motor
viejo (``backend.backtest.indicator_cache.replay_strategy_from_cache``).
Ese subsistema está muerto (sin lector vivo ni productor dedicado — ver
CLAUDE.md § "Indicator Stream Cache — LEGACY") y el motor legacy está
retirado (docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md): ejecutar este script
imprime el contrato de retiro (JSON en stderr) y sale con código 2.

El cache canónico para hunt de edge es el Cribado Nautilus:
``scripts/build_cache_nautilus.py`` + ``scripts/run_backtest_nautilus.py``
(ver docs/NAUTILUS_BACKTESTER_USAGE.md).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.backtest.retirement import emit_cli_refusal

sys.exit(
    emit_cli_refusal(
        stream=sys.stderr,
        extra=(
            "Este profiler del cache legacy está retirado; el cache canónico "
            "es el Cribado Nautilus (scripts/build_cache_nautilus.py + "
            "scripts/run_backtest_nautilus.py)."
        ),
    )
)
