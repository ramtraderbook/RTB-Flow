"""LOW (JD r2) — tp1_close_pct=0 with a tp2_price set must STILL submit TP2.

With ``tp1_close_pct=0.0`` the TP1 leg is a deliberate no-op (rounds to zero qty, skipped —
FIX 5). But the TP2 submission was gated on ``tp1_qty is not None``, so a 0% TP1 suppressed TP2
TOO → the position rode SL-only. A 0% TP1 must skip ONLY the TP1 leg; TP2 then covers the WHOLE
position (nothing closed at TP1). SL is submitted independently, so no naked state is created.

Mutation-proof: with the old ``if tp1_qty is not None and partial and tp2_level is not None``
gate a 0% TP1 leaves ``kinds == ["SL"]`` → ``test_tp1_zero_still_submits_tp2`` RED.

Run via .venv-nautilus ONLY:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_native_bracket_tp1_zero_still_submits_tp2_fix8.py -v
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
        tag = kw.get("tags", [""])[0]
        kind = "TP2" if "take_profit_2" in tag else ("TP1" if "take_profit_1" in tag else "TP")
        submitted.append((kind, float(str(kw["quantity"]))))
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


def test_tp1_zero_still_submits_tp2():
    """tp1_close_pct=0 + tp2_price set → SL + TP2 submitted, TP1 skipped. TP2 covers
    the FULL position (TP1 closed nothing)."""
    strat, submitted = _bare_protect_strategy("LONG", 49_000.0, 51_000.0, 52_000.0, 0.0)
    strat._test_qty = 0.010
    _run_protect(strat)

    kinds = [k for k, _ in submitted]
    assert "TP2" in kinds, f"a 0% TP1 must still submit TP2, got {submitted}"
    assert "SL" in kinds, f"SL must still protect the position, got {submitted}"
    assert "TP1" not in kinds, f"a 0% TP1 leg must be skipped, got {submitted}"
    assert strat._bracket_tp1_id is None
    # TP2 covers the whole position (nothing taken at TP1).
    tp2_qty = next(q for k, q in submitted if k == "TP2")
    assert tp2_qty == 0.010, f"TP2 must cover the full position, got {tp2_qty}"


def test_tp1_partial_still_splits_tp1_tp2():
    """Control (unchanged): a 50% TP1 submits TP1 (half) + TP2 (remainder)."""
    strat, submitted = _bare_protect_strategy("LONG", 49_000.0, 51_000.0, 52_000.0, 50.0)
    strat._test_qty = 0.010
    _run_protect(strat)

    kinds = [k for k, _ in submitted]
    assert kinds == ["SL", "TP1", "TP2"], f"expected SL+TP1+TP2, got {submitted}"
    tp1_qty = next(q for k, q in submitted if k == "TP1")
    tp2_qty = next(q for k, q in submitted if k == "TP2")
    assert tp1_qty == 0.005 and tp2_qty == 0.005, submitted


def test_tp1_zero_no_tp2_level_rides_sl_only():
    """Control: tp1_close_pct=0 with NO tp2_price → only SL (degenerate but protected)."""
    strat, submitted = _bare_protect_strategy("LONG", 49_000.0, 51_000.0, None, 0.0)
    strat._test_qty = 0.010
    _run_protect(strat)

    kinds = [k for k, _ in submitted]
    assert kinds == ["SL"], f"no tp2 level → SL-only, got {submitted}"
