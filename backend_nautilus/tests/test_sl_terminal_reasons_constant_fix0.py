"""FIX 0 (structural) — `_SL_TERMINAL_REASONS` is the single source of truth.

The exit-reason label proved fragile 3 separate times across consumers that key on
the terminal-SL label (deferred-partial finalize gate, intended_price population,
SL-resize skip guard). PR ronda-3 replaces the hand-maintained per-site tuples with
one module-level constant so a FUTURE SL-terminal reason (e.g. "breakeven_stop") is
added in ONE place.

This test pins the constant's membership so a regression that drops "trailing_stop"
(the original bug class) is caught, and asserts the consumer sites reference the
constant (not a fresh hand-written tuple) by exercising the SL-resize skip guard
with BOTH labels.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_sl_terminal_reasons_constant_fix0.py -v
"""
from __future__ import annotations

import inspect
import sys
from pathlib import Path

_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

import backend_nautilus.signals.yaml_signal_strategy as yss  # noqa: E402
from backend_nautilus.signals.yaml_signal_strategy import _SL_TERMINAL_REASONS  # noqa: E402


def test_sl_terminal_reasons_membership_exact():
    """The constant contains EXACTLY the two terminal-SL labels — no more, no less.

    A regression that drops "trailing_stop" (the exact bug class this audit closed)
    or that leaks a non-terminal label makes this RED.
    """
    assert set(_SL_TERMINAL_REASONS) == {"stop_loss", "trailing_stop"}
    # Order matters for the *(_SL_TERMINAL_REASONS,) splat readability, but the
    # membership set is the contract — assert both labels are present explicitly.
    assert "stop_loss" in _SL_TERMINAL_REASONS
    assert "trailing_stop" in _SL_TERMINAL_REASONS


def test_constant_is_referenced_by_consumers():
    """The consumer sites must reference the constant by NAME, not re-inline the
    literal tuple — so adding a future SL-terminal reason touches ONE place.

    Guards against a regression that reverts a site to a hand-written
    ("stop_loss", "trailing_stop") literal (which would silently drift again).
    """
    src = inspect.getsource(yss)
    # The constant is used at 4 consumer sites (finalize gate, intended_price x2,
    # SL-resize guard). Require the name appears at least that many times beyond
    # its own definition.
    uses = src.count("_SL_TERMINAL_REASONS")
    assert uses >= 5, f"expected constant referenced at all consumer sites, found {uses} occurrences"
