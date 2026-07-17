"""FIX 4 — legacy/market-close exits must export a non-null exit_signal_price.

FIX H populated exit_signal_price / exit_intended_price for the NATIVE bracket path,
but the legacy/condition-exit (market-close via ``close_all_positions``) path lost
it: ``_submit_native_exit`` stamps ``_pending_native_exit`` (with ``exit_price`` =
the signal level), then ``_process_exit_inline`` clears ``_pending_native_exit=None``
and stashes the open trade into ``_native_ledger_trade_pending_close``. When the
close fill lands in ``on_order_filled`` with ``_native_open_trade is None`` (the
stash-close branch), it reads ``(self._pending_native_exit or {}).get("exit_price")``
— but pending was already cleared → exit_signal_price exported NULL.

Fix: preserve the exit-level audit fields onto the stashed trade record BEFORE the
clear, and have the stash-close branch fall back to them when pending is None.
Audit/display-only — must NOT touch realized_pnl.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_legacy_exit_signal_price_fix4.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy  # noqa: E402

_EXIT_LEVEL = 49_875.0        # exit_signal.exit_price (the signal level)
_EXIT_INTENDED = 49_880.0     # the mark/intended price at dispatch


def _base_strategy():
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._sim = None
    strat._config = SimpleNamespace(live_mode=False)
    strat._native_submitted_client_ids = {"EXIT-CID"}
    strat.native_orphan_fills = []
    strat._native_compensating_close_ids = set()
    strat._native_ledger = SimpleNamespace(
        record_order_event=Mock(), record_commission=Mock(), record_trade=Mock(),
    )
    strat._native_ledger_trade_pending_close = None
    strat._current_position = SimpleNamespace(
        direction="LONG", remaining_pct=100.0, tp1_hit=False,
    )
    strat._native_open_trade = {
        "id": 1, "entry_side": "BUY", "position_id": "P-1",
        "entry_position_id": "P-1", "entry_quantity": 0.010, "status": "OPEN",
    }
    # As stamped by _submit_native_exit's full-close branch.
    strat._pending_native_exit = {
        "reason": "context_invalidation",
        "intended_price": _EXIT_INTENDED,
        "exit_price": _EXIT_LEVEL,
        "intended_time": 900,
        "close_pct": 100.0,
    }
    strat._pending_native_exit_reason = "context_invalidation"
    return strat


def _exit_signal():
    return SimpleNamespace(
        reason="context_invalidation", exit_price=_EXIT_LEVEL, close_pct=100.0,
    )


def _close_fill_event():
    return SimpleNamespace(
        ts_event=1_000, client_order_id="EXIT-CID", order_id="O-EXIT",
        position_id="P-1", order_side="SELL", last_px=_EXIT_LEVEL, price=_EXIT_LEVEL,
        last_qty=0.010, commission=0.05, realized_pnl=None,
        instrument_id="BTCUSDT-PERP.BINANCE",
    )


def test_legacy_market_close_preserves_exit_signal_price_through_stash():
    """Full end-to-end of the stash path: _process_exit_inline clears the pending
    gate and stashes the trade; the later close fill (pending already None) must
    still export exit_signal_price == the signal level, not null."""
    strat = _base_strategy()

    # 1) Inline full close: clears _pending_native_exit, stashes the open trade.
    strat._process_exit_inline(_exit_signal())
    assert strat._pending_native_exit is None
    stash = strat._native_ledger_trade_pending_close
    assert stash is not None, "full close must stash the open trade"
    assert stash["exit_signal_price"] == _EXIT_LEVEL, (
        "the exit level must be preserved onto the stash BEFORE the clear, got "
        f"{stash.get('exit_signal_price')}"
    )
    assert stash["exit_intended_price"] == _EXIT_INTENDED

    # 2) The async close fill lands with _native_open_trade is None (stashed) and
    #    _pending_native_exit already None → stash-close branch must keep the level.
    YAMLSignalStrategy.on_order_filled(strat, _close_fill_event())
    assert stash["exit_signal_price"] == _EXIT_LEVEL, (
        "the stash-close branch must not overwrite the preserved level with null"
    )
    assert stash["exit_intended_price"] == _EXIT_INTENDED
    assert stash["exit_intended_time"] == 900


def test_native_sync_exit_path_still_populates_exit_signal_price():
    """Control: when the exit fill is SYNCHRONOUS (open trade still bound, pending
    still set), the normal exit branch still populates exit_signal_price — the native
    path is unaffected by FIX 4."""
    strat = _base_strategy()
    strat._native_bracket_exits = False  # legacy-bar-exits lane

    # Fill arrives BEFORE _process_exit_inline clears pending (sync case).
    YAMLSignalStrategy.on_order_filled(strat, _close_fill_event())

    assert strat._native_open_trade["exit_signal_price"] == _EXIT_LEVEL
    assert strat._native_open_trade["exit_intended_price"] == _EXIT_INTENDED
