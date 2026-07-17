"""FIX 3 — async reject of the compensating overfill-flatten must fail-closed.

When the overfill guard (`_guard_bracket_overfill_flip`) submits a reduce_only
MARKET flatten to unwind a naked reverse left by a stale-reduce_only SL overfill,
that flatten can be REJECTED/DENIED asynchronously. `_handle_exit_rejection`
discarded the cid and re-armed the guard (`_native_overfill_flatten_in_flight=False`)
but — unlike the SYNC build/submit-fail paths, which set
`_native_overfill_unrecovered=True` — it never fail-closed. So if the naked reverse
is STILL open at reject time, new entries were NOT halted (fabricated PnL, fidelity
break).

Fix: on a compensating-flatten reject, if the net position is still non-flat (the
reverse remains), set `_native_overfill_unrecovered=True` (halt new entries) in
addition to re-arming. If the net is already flat (benign reduce_only-on-flat), keep
re-arm-only (no false halt).

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_overfill_async_reject_failclosed_fix3.py -v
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

_INSTRUMENT = "BTCUSDT-PERP.BINANCE"


def _build_strategy(*, net: float):
    """REAL YAMLSignalStrategy positioned at `_handle_exit_rejection` with a
    compensating-flatten cid in flight and a portfolio reporting `net`."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_compensating_close_ids = {"FLATTEN-CID"}
    strat._native_overfill_flatten_in_flight = True
    strat._native_overfill_unrecovered = False
    strat._native_routine_cancel_ids = set()
    strat._pending_native_exit = None
    strat._pending_native_entry = None
    strat._instrument_id = _INSTRUMENT
    strat._fake_portfolio = SimpleNamespace(net_position=lambda iid: net)
    return strat


def _reject(strat, *args, **kwargs):
    with patch.object(YAMLSignalStrategy, "portfolio", new_callable=PropertyMock) as p:
        p.return_value = strat._fake_portfolio
        strat._handle_exit_rejection(*args, **kwargs)


def test_async_reject_while_net_still_reverse_halts_entries():
    """(a) Compensating flatten rejected while net is still a reverse → fail-closed:
    `_native_overfill_unrecovered` True and a subsequent entry is refused."""
    strat = _build_strategy(net=-0.005)  # naked short reverse still open

    _reject(strat, "denied", "reduce_only rejected", client_order_id="FLATTEN-CID")

    assert strat._native_overfill_unrecovered is True, (
        "an async reject with the naked reverse still open must fail-closed"
    )
    # Guard is still re-armed (a future overfill can be caught).
    assert strat._native_overfill_flatten_in_flight is False
    assert "FLATTEN-CID" not in strat._native_compensating_close_ids

    # A subsequent entry is refused by the fail-closed gate in _submit_native_entry.
    strat._current_position = object()
    strat._pending_native_entry = object()
    strat._open_native_position_id = "P-1"
    sig = SimpleNamespace(strategy_name="fix3", type=SignalType.LONG)
    accepted = strat._submit_native_entry(sig, 50_000.0, 1_000.0)
    assert accepted is False, "entries must be halted while overfill is unrecovered"


def test_async_reject_while_net_already_flat_keeps_entries_allowed():
    """(b) Compensating flatten rejected while net is already flat (the benign
    reduce_only-on-flat case) → re-arm only, no false halt."""
    strat = _build_strategy(net=0.0)  # already flat

    _reject(strat, "denied", "reduce_only on flat", client_order_id="FLATTEN-CID")

    assert strat._native_overfill_unrecovered is False, (
        "an already-flat net must NOT trip a false halt"
    )
    assert strat._native_overfill_flatten_in_flight is False
    assert "FLATTEN-CID" not in strat._native_compensating_close_ids
