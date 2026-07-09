"""Shared test helper: production-matching venue fill config (G1).

FIDELITY (backtest <-> paper/real): production always sets
``bar_execution=False, trade_execution=True`` on the replay/live venue
(``scripts/run_backtest_nautilus.py``, paper ``SandboxExecutionClientConfig``
in ``scripts/run_live_nautilus.py``) so a native MARKET entry fills against a
real TRADE tick, never against the just-closed bar. Without these kwargs,
``BacktestEngine.add_venue`` inherits Nautilus's default (``bar_execution=True``),
which can fill a MARKET order optimistically at the bar-close price — a
look-ahead divergence the native fidelity tests must NOT be blind to.

Use ``add_fidelity_venue`` in place of a bare ``engine.add_venue(...)`` call in
any test whose purpose is asserting entry/exit fill fidelity, so those tests
exercise the SAME fill model production uses. Do NOT use this helper to
change production runners themselves (``scripts/run_backtest_nautilus.py``,
``scripts/run_live_nautilus.py``) — those already set these kwargs directly.
"""
from __future__ import annotations

from typing import Any


def add_fidelity_venue(engine: Any, **kwargs: Any) -> None:
    """Call ``engine.add_venue(**kwargs)`` with production fill-model kwargs.

    ``bar_execution=False, trade_execution=True`` are always applied,
    overriding Nautilus's default (``bar_execution=True``) so a MARKET order
    can only fill against a real TRADE tick — never against a bar-close price.
    Any ``bar_execution``/``trade_execution`` passed in ``kwargs`` is
    overridden (this helper's whole point is to guarantee the production
    config, not to be silently bypassed by a caller-supplied override).
    """
    kwargs["bar_execution"] = False
    kwargs["trade_execution"] = True
    engine.add_venue(**kwargs)
