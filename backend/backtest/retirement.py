"""Single source of the legacy-backtester retirement contract (LB-05).

Every remaining caller of the retiring legacy engine (HTTP endpoints in
``backend/api/routes.py``, the legacy CLI ``scripts/run_backtest.py`` and the
Generator CLI ``scripts/llm_generator.py``) refuses through the same
machine-readable payload defined here, so the contract survives the engine
deletion commit untouched.

This module MUST import ONLY the standard library. It must never import
``backend.backtest.replay``, ``backend.backtest.config`` or any other legacy
engine module — it is deliberately decoupled so it keeps working after those
files are deleted. (Pinned by ``backend/tests/test_full_mode_fail_loud.py``
and ``backend/tests/test_legacy_backtest_refusal.py``.)
"""
from __future__ import annotations

import json
import sys
from typing import IO

RETIRED_CODE = "legacy_backtest_retired"
REPLACEMENT = "scripts/run_backtest_nautilus.py"


def legacy_backtest_retired_payload(*, extra: str | None = None) -> dict:
    """Build the machine-readable retirement payload.

    Same shape as the HTTP 410 body of the retired legacy backtest
    endpoints (``backend/api/routes.py``, LB-04). ``extra`` may append
    caller-specific context (e.g. the canonical Generator path) to
    ``message``.
    """
    message = (
        "La ejecución de backtests del motor legacy está RETIRADA. "
        "Usa el motor Nautilus (canónico): scripts/run_backtest_nautilus.py "
        "(Cribado con --use-nautilus-cache para filtrar candidatos por "
        "señales; Replay Nautilus para PnL fiel). El historial "
        "(GET /api/backtest/runs) y la disponibilidad de datos "
        "(GET /api/backtest/data-availability) siguen disponibles."
    )
    if extra:
        message = f"{message} {extra}"
    return {
        "success": False,
        "status": "retired",
        "code": RETIRED_CODE,
        "message": message,
        "replacement": REPLACEMENT,
    }


def emit_cli_refusal(stream: IO[str] | None = None, *, extra: str | None = None) -> int:
    """Print the retirement payload as one JSON line and return exit code 2.

    ``stream`` defaults to the CURRENT ``sys.stderr`` at call time (late
    binding, so test capture and runtime redirection work) — callers may
    pass ``sys.stdout`` or another stream when the payload is the
    machine-readable output of a CLI subcommand. The returned value is the
    process exit code the caller should propagate.
    """
    if stream is None:
        stream = sys.stderr
    payload = legacy_backtest_retired_payload(extra=extra)
    print(json.dumps(payload, ensure_ascii=False), file=stream)
    return 2
