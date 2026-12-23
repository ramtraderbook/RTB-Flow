"""FIX 5 — tp1_close_pct=0.0 must NOT be coerced to a 100% full close.

In the bracket construction path (`_submit_protective_orders`) the TP1 close pct was
read as ``float(getattr(exit_cfg, "tp1_close_pct", 100.0) or 100.0)``. The ``or 100.0``
turns a genuine ``0.0`` (a 0% no-op TP1 leg) into a FULL close: 0.0 → 100.0 → the leg
is sized to the whole position and submitted as a full-qty TP1. A sibling site in
``on_order_filled`` (``_bracket_close_pct``) had the same coercion.

Fix: None-only coercion (``X if X is not None else 100.0``) so 0.0 stays 0.0. A 0%
TP1 rounds to zero qty and is skipped cleanly (no-op leg) — consistent with FIX I in
``_submit_native_exit``.

Mutation-proof: with the old ``or 100.0`` a 0% TP1 is submitted at FULL qty → the
``kinds == ["SL"]`` assertion RED.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_bracket_tp1_close_pct_zero_fix5.py -v
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, PropertyMock, patch

_NAUTILUS_ROOT = str(Path(__file__).resolve().parents[2])
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
for _p in [_NAUTILUS_ROOT, _PROJECT_ROOT]:
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy  # noqa: E402


def _bare_protect_strategy(direction, sl, tp1, tp2, tp1_close_pct):
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat._native_bracket_exits = True
    strat._bracket_sl_id = None
    strat._bracket_tp1_id = None
    strat._bracket_tp2_id = None
    strat._bracket_sl_trailing_raised = False
    strat._native_open_trade = None
    strat._pending_native_exit = None
    strat._current_position = SimpleNamespace(
        direction=direction, current_sl=sl, tp1_price=tp1, tp2_price=tp2,
        exit_config=SimpleNamespace(tp1_close_pct=tp1_close_pct),
    )
    strat._record_submitted_client_order_id = Mock()
    submitted = []  # (kind, qty_float)
    strat._submitted = submitted
    return strat, submitted


def _run_protect(strat, intended_qty=None) -> None:
    submitted = strat._submitted
    _counter = {"n": 0}

    def _mk_order(quantity):
        _counter["n"] += 1
        return SimpleNamespace(client_order_id=f"CID-{_counter['n']}", quantity=quantity)

    def _stop_market(**kw):
        submitted.append(("SL", float(str(kw["quantity"]))))
        return _mk_order(kw["quantity"])

    def _limit(**kw):
        submitted.append(("TP", float(str(kw["quantity"]))))
        return _mk_order(kw["quantity"])

    inst = SimpleNamespace(make_price=lambda x: x, make_qty=lambda x: x)
    with (
        patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c,
        patch.object(YAMLSignalStrategy, "order_factory", new_callable=PropertyMock) as of,
        patch.object(YAMLSignalStrategy, "submit_order", new_callable=PropertyMock) as so,
    ):
        c.return_value = SimpleNamespace(instrument=lambda _id: inst)
        of.return_value = SimpleNamespace(stop_market=_stop_market, limit=_limit)
        so.return_value = Mock()
        strat._submit_protective_orders({"quantity": strat._test_qty}, intended_qty=intended_qty)


def test_tp1_close_pct_zero_does_not_submit_full_close_tp1():
    """tp1_close_pct=0.0 → the TP1 leg is a 0% no-op (rounds to zero qty, skipped),
    NOT a full-qty close. With NO tp2 level, only the SL should be submitted.

    NOTE: tp2 is None here to isolate the FIX 5 concern (TP1-coercion) from the
    FIX 8 concern (a 0% TP1 WITH a tp2 level must still submit TP2) — that
    interaction is owned by test_native_bracket_tp1_zero_still_submits_tp2_fix8.py."""
    strat, submitted = _bare_protect_strategy("LONG", 49_000.0, 51_000.0, None, 0.0)
    strat._test_qty = 0.010
    _run_protect(strat)

    kinds = [k for k, _ in submitted]
    assert kinds == ["SL"], (
        "a 0% TP1 must NOT be submitted as a full close — got "
        f"{submitted} (tp1_close_pct=0 was coerced to 100)"
    )
    assert strat._bracket_tp1_id is None


def test_tp1_close_pct_missing_still_defaults_full_close():
    """Control: a MISSING tp1_close_pct (None) still defaults to a 100% full TP1."""
    strat, submitted = _bare_protect_strategy("LONG", 49_000.0, 51_000.0, None, None)
    strat._test_qty = 0.010
    _run_protect(strat)

    kinds = [k for k, _ in submitted]
    assert kinds == ["SL", "TP"], f"expected SL+full TP1 for None, got {submitted}"
    assert submitted[1][1] == 0.010  # full close
