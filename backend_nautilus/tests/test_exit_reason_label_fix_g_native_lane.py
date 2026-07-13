"""FIX G R2 — on-fill lane label parity for a trailing-RAISED native SL.

The step-1 ExitManager rule ("a trailing-raised SL that is hit books trailing_stop,
not stop_loss") is covered by ``test_exit_reason_label_fix_g.py``. But in the
DEFAULT native-bracket execution mode (``nautilus_trade_fill``,
``price_levels_owned_externally``) ExitManager price exits are SKIPPED — the SL
fill is reported through ``YAMLSignalStrategy.on_order_filled``, which used to
HARDCODE ``reason="stop_loss"`` whenever the filled order == ``_bracket_sl_id``,
WITHOUT checking whether trailing had raised that SL. Because the trailing modify
reuses the SAME ``_bracket_sl_id`` (in-place trigger move), a trailing-raised SL
that fills intrabar was still booked "stop_loss" — the exact per-reason WR
divergence FIX G claimed to close, in the mode most runs use.

Fix: ``on_order_filled`` now labels a bracket-SL fill "trailing_stop" when
``_bracket_sl_trailing_raised`` is set (mirroring ExitManager step 1's rule), else
"stop_loss". Label-only: fill price/qty/pnl are untouched.

CRITICAL (judgment-day insight): drive the REAL ``on_order_filled`` on the native
lane, not the ExitManager mirror probe.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_exit_reason_label_fix_g_native_lane.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

_NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy  # noqa: E402


class _FakeOrder:
    def __init__(self, cid: str, is_closed: bool) -> None:
        self.client_order_id = cid
        self.is_closed = is_closed
        self.quantity = 0.010


class _FakeCache:
    def __init__(self, orders: dict[str, _FakeOrder]) -> None:
        self._orders = orders

    def order(self, cid):
        return self._orders.get(str(cid))


def _build_strategy(*, trailing_raised: bool) -> YAMLSignalStrategy:
    """REAL YAMLSignalStrategy positioned at the exit-fill branch of on_order_filled
    with a single-leg SL bracket (SL=49_000). ``trailing_raised`` seeds the flag the
    trailing modify path sets when it moves the SL trigger toward profit."""
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._native_bracket_exits = True
    strat._sim = None
    strat._native_submitted_client_ids = {"SL-CID"}
    strat.native_orphan_fills = []
    strat._native_ledger = SimpleNamespace(
        record_order_event=Mock(), record_commission=Mock(), record_trade=Mock(),
    )
    strat._native_last_realized_pnl = 0.0
    strat._native_trade_counter = 1
    strat._native_exit_rejection_count = 0
    strat._native_partial_close_no_cache_warned_positions = set()
    strat._bracket_sl_id = "SL-CID"
    strat._bracket_tp1_id = None
    strat._bracket_tp2_id = None
    strat._bracket_sl_trailing_raised = trailing_raised
    strat._pending_native_exit = None
    strat._pending_native_exit_reason = None
    strat._current_position = SimpleNamespace(
        direction="LONG",
        current_sl=49_000.0, tp1_price=51_000.0, tp2_price=None,
        exit_config=SimpleNamespace(tp1_close_pct=100.0),
    )
    strat._native_open_trade = {
        "id": 1,
        "entry_side": "BUY",
        "position_id": "P-1",
        "entry_position_id": "P-1",
        "entry_quantity": 0.010,
        "status": "OPEN",
    }
    orders = {"SL-CID": _FakeOrder("SL-CID", is_closed=True)}
    strat._fake_cache = _FakeCache(orders)
    strat.cancel_order = Mock()
    return strat


def _sl_fill_event(*, qty: float, price: float, ts: int):
    return SimpleNamespace(
        ts_event=ts, client_order_id="SL-CID", order_id="O-SL",
        position_id="P-1", order_side="SELL", last_px=price, price=price,
        last_qty=qty, commission=0.05, realized_pnl=None,
        instrument_id="BTCUSDT-PERP.BINANCE",
    )


def _run_on_order_filled(strat, event):
    with patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        c.return_value = strat._fake_cache
        YAMLSignalStrategy.on_order_filled(strat, event)


def test_trailing_raised_bracket_sl_fill_labeled_trailing_stop():
    """A native SL whose trigger trailing RAISED, when it fills intrabar, books
    trailing_stop through on_order_filled — parity with ExitManager step 1."""
    strat = _build_strategy(trailing_raised=True)

    _run_on_order_filled(strat, _sl_fill_event(qty=0.010, price=49_000.0, ts=1_000))

    assert strat._pending_native_exit_reason == "trailing_stop", (
        "a trailing-raised bracket SL fill must label trailing_stop, got "
        f"{strat._pending_native_exit_reason}"
    )
    assert strat._pending_native_exit is not None
    assert strat._pending_native_exit["reason"] == "trailing_stop"


def test_non_trailing_bracket_sl_fill_still_labeled_stop_loss():
    """Control: an SL that trailing never moved (flag False) still books stop_loss."""
    strat = _build_strategy(trailing_raised=False)

    _run_on_order_filled(strat, _sl_fill_event(qty=0.010, price=49_000.0, ts=1_000))

    assert strat._pending_native_exit_reason == "stop_loss", (
        "an initial (non-trailing) bracket SL fill must stay stop_loss, got "
        f"{strat._pending_native_exit_reason}"
    )
    assert strat._pending_native_exit["reason"] == "stop_loss"
