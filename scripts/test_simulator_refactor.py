#!/usr/bin/env python3
"""Test de validación del refactor simulator.py + replay.py — RETIRADO (LB-05).

Era el harness de validación del refactor del simulador legacy
(``backend.backtest.simulator``). El motor legacy está retirado (ver
docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md): ejecutar este script imprime el
contrato de retiro (JSON en stderr) y sale con código 2. Los asserts de
fills/fidelity equivalente viven hoy en el motor Nautilus (canónico):
``backend_nautilus/backtest/simulator.py`` (TradeSimulator, rol
compat/baseline) y el Replay Nautilus con fills del ``SimulatedExchange``
(``scripts/run_backtest_nautilus.py``).
"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.backtest.retirement import emit_cli_refusal


def main() -> int:
    """Emit the legacy simulator harness retirement payload."""
    return emit_cli_refusal(
        stream=sys.stderr,
        extra=(
            "Este harness de validación del simulador legacy está retirado; "
            "usa scripts/run_backtest_nautilus.py (Replay Nautilus, fills "
            "del SimulatedExchange)."
        ),
    )


if __name__ == "__main__":
    sys.exit(main())
