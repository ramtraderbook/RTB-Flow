"""T35/S24: the rows that are read from a live session say `intervened`."""
import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_t22_live as T
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _rows(s):
    exported = s.native_trades_for_metrics()
    return exported, [_snapshot(t) for t in exported]


def _snapshot(t):
    return runner._PublisherThread._native_trade_to_snapshot(t)


def _close(s, v):
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    R8._run(s, v, v.t + 15_000, v.px)
    assert v.pos == 0


@DIRS
@pytest.mark.parametrize("hand", ["add", "reduce"])
def test_every_row_of_an_intervened_episode_says_it(tmp_path, direction, hand):
    s, v = R8._open(tmp_path, direction, 16_500)
    buy, sell = ("BUY", "SELL") if v.sign > 0 else ("SELL", "BUY")
    T._hand(v, buy if hand == "add" else sell, .04, "web_hand", price=50_000.0 + v.sign * 40.0)
    R8._run(s, v, v.t + 15_000, v.px)

    exported, snapshot = _rows(s)  # position still open
    assert exported and all(r.get("intervened") is True for r in exported)
    assert all(r["intervened"] is True for r in snapshot)

    _close(s, v)
    exported, snapshot = _rows(s)
    assert len(exported) >= (2 if hand == "reduce" else 1)
    assert all(r.get("intervened") is True for r in exported)
    assert all(r["intervened"] is True for r in snapshot)


@DIRS
def test_session_without_intervention_has_no_mark(tmp_path, direction):
    s, v = R8._open(tmp_path, direction, 16_500)
    _close(s, v)
    exported, snapshot = _rows(s)
    assert exported and all("intervened" not in r for r in exported)
    assert all(r["intervened"] is False for r in snapshot)
