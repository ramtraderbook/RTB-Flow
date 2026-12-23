"""BLOCKER (JD r2) — the SL-resize skip guard must treat "trailing_stop" like "stop_loss".

PR #225's FIX G relabels a trailing-RAISED stop's exit reason "stop_loss" -> "trailing_stop".
`_record_native_partial_close` skips the `_resize_bracket_sl_to_remaining` call when the SL
ITSELF is the exit reducing the position (a multi-slice SL fill fires one PositionChanged per
slice; resizing the SL that is MID-FILL would shrink it to the not-yet-final remainder and
UNDER-close, stranding an unprotected residual). The old guard only skipped ``"stop_loss"`` —
so a trailing-raised SL (now labelled ``"trailing_stop"``) slipped through and got resized on
every intermediate slice. This is the THIRD stale consumer of the relabel (after the finalize
tuple and intended_price), so the guard now keys on the tuple ``("stop_loss", "trailing_stop")``.

This exercises the path the 5 prior tests missed: a MULTI-SLICE PositionChanged driven through
``on_position_changed`` -> ``_record_native_partial_close``, NOT ``on_order_filled`` directly.

Mutation-proof: reverting the guard to ``!= "stop_loss"`` makes
``test_trailing_stop_self_close_skips_sl_resize`` RED (the trailing-SL self-close would resize
its own mid-fill order).

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_trailing_sl_resize_skip_guard_fix6.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from nautilus_trader.model.identifiers import ClientOrderId  # noqa: E402

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy  # noqa: E402


def _bare_partial_close_strategy(reason: str, sl_order_closed: bool = False):
    """A kernel-less strategy in the MID of a multi-slice partial-close.

    ``cache.order`` returns an SL order that is still WORKING (``is_closed=False``)
    so ``_record_native_partial_close`` takes the defer-finalize branch (snapshot +
    return) right AFTER the resize guard — isolating the guard under test.
    """
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat._pending_native_exit_reason = reason
    strat._pending_native_exit = None
    strat._native_open_trade = {
        "exit_fill_quantity": 0.003,          # a partial slice has landed
        "exit_client_order_id": "EXIT-CID",
        "entry_quantity": 0.010,
        "position_id": "P1",
    }
    # Spy on the consumer the guard protects.
    strat._resize_bracket_sl_to_remaining = Mock(name="_resize_bracket_sl_to_remaining")
    strat._record_native_equity_snapshot = Mock(name="_record_native_equity_snapshot")
    strat._native_partial_close_no_cache_warned_positions = set()

    strat._exit_order = SimpleNamespace(is_closed=sl_order_closed)

    # Ledger + matcher stubs so on_position_changed reaches _record_native_partial_close.
    strat._native_ledger = Mock()
    strat._native_event_dict = Mock(
        return_value={"quantity": 0.007, "position_id": "P1", "realized_pnl": 0.0}
    )
    strat._position_event_matches_trade = Mock(return_value=True)
    return strat


def _strict_order_lookup(strat):
    """Enforces the REAL Cache.order() contract (Cython-typed
    `cpdef Order order(self, ClientOrderId client_order_id)`, cache.pyx:4632) —
    a bare str MUST raise TypeError there, so this fake must never be more
    permissive than the real dependency (a str-coercing fake hid a production
    dead-code bug for two full JD rounds)."""

    def _order(cid):
        if not isinstance(cid, ClientOrderId):
            raise TypeError(
                f"Cache.order() requires a ClientOrderId, got {type(cid).__name__} ({cid!r})"
            )
        return strat._exit_order

    return _order


@contextmanager
def _patched_cache(strat):
    """`cache` is a read-only property on the Actor base — patch it (as FIX5 does)."""
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = SimpleNamespace(order=_strict_order_lookup(strat))
        yield


def test_trailing_stop_self_close_skips_sl_resize():
    """A trailing-raised SL reducing the position (reason "trailing_stop") is the SL
    ITSELF exiting — the resize must be SKIPPED on every intermediate slice, exactly
    as a plain "stop_loss" self-close is. Driven through on_position_changed (the
    MULTI-SLICE PositionChanged path)."""
    strat = _bare_partial_close_strategy("trailing_stop")
    with _patched_cache(strat):
        strat.on_position_changed(SimpleNamespace())  # event dict is stubbed
    strat._resize_bracket_sl_to_remaining.assert_not_called()


def test_plain_stop_loss_self_close_still_skips_sl_resize():
    """Control (unchanged behavior): a non-trailing stop_loss self-close also skips."""
    strat = _bare_partial_close_strategy("stop_loss")
    with _patched_cache(strat):
        strat.on_position_changed(SimpleNamespace())
    strat._resize_bracket_sl_to_remaining.assert_not_called()


def test_tp1_partial_close_still_resizes_sl():
    """Control: a genuine TP1 partial (reason "take_profit_1", NOT an SL self-close)
    DOES resize the resting SL down to the confirmed remainder."""
    strat = _bare_partial_close_strategy("take_profit_1")
    with _patched_cache(strat):
        strat.on_position_changed(SimpleNamespace())
    strat._resize_bracket_sl_to_remaining.assert_called_once_with(0.007)
