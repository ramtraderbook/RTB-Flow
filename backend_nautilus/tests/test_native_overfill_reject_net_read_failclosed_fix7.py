"""LOW (JD r2) — net_position READ FAILURE on a compensating-flatten reject fails CLOSED.

When the compensating overfill-flatten order is REJECTED/DENIED, `_handle_exit_rejection`
re-arms the overfill guard and, if the net position is STILL non-flat, fails closed
(``_native_overfill_unrecovered = True`` → new entries halted). The old code read the net
under ``try/except Exception: _net = 0.0`` — a READ FAILURE resolved to "flat" (fail-OPEN),
contradicting the fail-closed intent: a new entry could then pile onto a possibly still-open
naked reverse. The fix treats an unreadable net as UNKNOWN → fail-CLOSED.

Mutation-proof: with the old ``except Exception: _net = 0.0`` the read failure resolves flat →
``_native_overfill_unrecovered`` stays False → this test RED.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_overfill_reject_net_read_failclosed_fix7.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy  # noqa: E402


def _reject_strategy():
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat._native_compensating_close_ids = {"COMP-1"}
    strat._native_overfill_flatten_in_flight = True
    strat._native_overfill_unrecovered = False
    return strat


def _drive_reject(strat, net_position_fn):
    """Reject the compensating flatten (cid COMP-1) with a patched portfolio."""
    portfolio = SimpleNamespace(net_position=net_position_fn)
    with patch.object(YAMLSignalStrategy, "portfolio", new_callable=PropertyMock) as p:
        p.return_value = portfolio
        strat._handle_exit_rejection("denied", "reduce_only", client_order_id="COMP-1")


def test_net_position_read_failure_fails_closed():
    """net_position RAISES during the reject → net is UNKNOWN → halt new entries."""
    strat = _reject_strategy()

    def _raise(_iid):
        raise RuntimeError("portfolio not seeded")

    _drive_reject(strat, _raise)
    assert strat._native_overfill_unrecovered is True, (
        "an unreadable net must fail CLOSED (halt), not resolve to flat (fail-open)"
    )


def test_flat_net_successful_read_rearms_only():
    """Control: a successful read of a FLAT net (|net|<=tol) re-arms only, no false halt."""
    strat = _reject_strategy()
    _drive_reject(strat, lambda _iid: 0.0)
    assert strat._native_overfill_unrecovered is False
    assert strat._native_overfill_flatten_in_flight is False  # guard re-armed


def test_still_open_reverse_successful_read_fails_closed():
    """Control: a successful read showing a STILL-open reverse also fails closed."""
    strat = _reject_strategy()
    _drive_reject(strat, lambda _iid: -0.005)
    assert strat._native_overfill_unrecovered is True
