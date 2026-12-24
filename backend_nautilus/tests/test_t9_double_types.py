"""Unit doubles of orders and events must carry Nautilus ids and OrderSide values."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.tests import test_intrabar_partial_entries as h

_TESTS = Path(__file__).parent
_FILES = sorted(
    p
    for pattern in (
        "test_intrabar_*.py", "test_t5*.py", "test_t8*.py", "test_t9*.py",
        "test_verifier_round3.py", "_t9_live_venue_double.py",
    )
    for p in _TESTS.glob(pattern)
)
_ID_FIELDS = {"client_order_id", "venue_order_id"}
_SIDE_FIELDS = {"order_side", "side"}


def _text_doubles(source: str) -> list[str]:
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "id", getattr(node.func, "attr", None))
        if name not in {"SimpleNamespace", "NS"}:
            continue
        for kw in node.keywords:
            text = isinstance(kw.value, ast.JoinedStr) or (
                isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str)
            )
            if text and kw.arg in _ID_FIELDS | _SIDE_FIELDS:
                found.append(f"line {kw.value.lineno}: {kw.arg} is text")
    return found


@pytest.mark.parametrize("path", _FILES, ids=lambda p: p.name)
def test_event_and_order_doubles_have_no_text_ids_or_sides(path):
    assert not _text_doubles(path.read_text(encoding="utf-8"))


def test_the_check_catches_a_text_id_and_a_text_side():
    bad = 'SimpleNamespace(client_order_id="A", order_side="SELL", venue_order_id=f"V-{1}")'
    assert len(_text_doubles(bad)) == 3


def test_order_double_refuses_a_text_side(tmp_path):
    _, venue, instrument = h._build(
        tmp_path, "t9_types", entry_order="market", direction="LONG", live=True,
    )
    with pytest.raises(AssertionError):
        h._FakeOrder(instrument, order_type=None, side="SELL", quantity=1)
    order = h._FakeOrder(
        instrument, order_type=None, side=h.OrderSide.SELL,
        quantity=instrument.make_qty(0.1),
    )
    assert isinstance(order.client_order_id, ClientOrderId)
