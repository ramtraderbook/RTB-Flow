"""FIX 1 (ronda-3) — the overfill guard's INITIAL net_position read fails CLOSED.

`_guard_bracket_overfill_flip` runs after every bracket exit fill and reads
``portfolio.net_position`` to check whether THIS exit overfilled into a naked
reverse. The old code read it under ``try/except Exception: return`` — a read
FAILURE returned WITHOUT setting the halt (fail-OPEN). That is asymmetric with the
flatten build/submit failure paths (~L3109/L3125) and the async-reject read (fix7),
which all fail CLOSED (``_native_overfill_unrecovered = True`` → new entries
halted). If the read throws we cannot confirm the position is flat after an exit
fill, so a fresh entry must NOT be opened on top of a possibly-naked reverse.

Mutation-proof: reverting to ``except Exception: return`` leaves
``_native_overfill_unrecovered`` False → ``test_net_read_failure_halts_entries``
RED.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_overfill_guard_net_read_failclosed_fix_r3.py -v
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
from backend_nautilus.signals.models import SignalType  # noqa: E402


def _guard_strategy():
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_bracket_exits = True
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat._native_overfill_flatten_in_flight = False
    strat._native_overfill_unrecovered = False
    return strat


def _drive_guard(strat, net_position_fn):
    portfolio = SimpleNamespace(net_position=net_position_fn)
    with patch.object(YAMLSignalStrategy, "portfolio", new_callable=PropertyMock) as p:
        p.return_value = portfolio
        # A SELL exit fill (closing a LONG) — side is irrelevant when the read raises.
        strat._guard_bracket_overfill_flip({"order_side": "SELL"})


def test_net_read_failure_halts_entries():
    """net_position RAISES during the guard's initial read → fail CLOSED (halt),
    AND a subsequent _submit_native_entry is refused."""
    strat = _guard_strategy()

    def _raise(_iid):
        raise RuntimeError("portfolio not seeded")

    _drive_guard(strat, _raise)
    assert strat._native_overfill_unrecovered is True, (
        "an unreadable net after an exit fill must fail CLOSED, not fail-open return"
    )

    # The halt must actually refuse a fresh entry.
    refused = strat._submit_native_entry(
        SimpleNamespace(strategy_name="s", type=SignalType.LONG),
        price=100.0,
        now_ms=0.0,
    )
    assert refused is False


def test_normal_flat_read_does_not_halt():
    """Control: a healthy read of a flat net (0.0) does NOT set the halt."""
    strat = _guard_strategy()
    _drive_guard(strat, lambda _iid: 0.0)
    assert strat._native_overfill_unrecovered is False
