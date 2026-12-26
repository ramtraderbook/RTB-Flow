"""S20, S24: one exit order is one row of its own strategy, whoever reports its slices."""
import pytest

from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
from backend_nautilus.tests import test_verifier_round8 as R


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("lost", [(1,), (2,)])
def test_stop_slice_recovered_from_the_journal_stays_in_its_row(tmp_path, direction, lost):
    s, v = R._make(tmp_path, direction, cool=10**7, eo="market", entry=[(5, .1)], lat=20, ack=20)
    D.enter(s, v)
    R._run(s, v, 6_000)
    v.price(50_000. + v.sign * 510.)
    R._run(s, v, 17_500)
    assert abs(v.pos) == pytest.approx(.05)
    missing = {len(v.trades) + i for i in lost}
    v.stop_plan = lambda q: [(4, .02), (30, .03)]
    v.drop = lambda m: (m.get("o") or {}).get("t") in missing and m["o"].get("x") == "TRADE"
    R._run(s, v, v.t + 20_000, 50_000. - v.sign * 300.)
    assert v.pos == 0
    rows = [r for r in s.native_trade_history if r["status"] == "CLOSED"]
    assert [(r["strategy_name"], r["exit_reason"], r["is_partial"]) for r in rows] == [
        ("bd", "take_profit_1", True), ("bd", "stop_loss", False)]
    assert [r["exit_fill_quantity"] for r in rows] == pytest.approx([.05, .05])
    cash = sum((1 if o["S"] == "SELL" else -1) * q * p - q * p * .0005 for _, _, o, q, p in v.trades)
    assert sum(r["realized_pnl"] for r in rows) == pytest.approx(cash, abs=1e-8)


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_partial_stop_finished_by_a_close_keeps_the_strategy(tmp_path, direction):
    s, v = R._make(tmp_path, direction, cool=10**7, eo="market", entry=[(5, .1)], lat=20, ack=20)
    D.enter(s, v)
    R._run(s, v, 6_000)
    v.stop_plan = lambda q: [(4, .04)]
    v.price(50_000. - v.sign * 260.)
    v.stop_plan = None
    R._run(s, v, v.t + 15_000, 50_000. - v.sign * 260.)
    assert v.pos == 0
    rows = [r for r in s.native_trade_history if r["status"] == "CLOSED"]
    assert not any(r.get("intervened") for r in rows)
    assert {r["strategy_name"] for r in rows} == {"bd"}


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_close_and_its_retries_are_one_row(tmp_path, direction):
    s, v = R._make(tmp_path, direction, cool=10**7, eo="market", entry=[(5, .1)], lat=20, ack=20)
    D.enter(s, v)
    R._run(s, v, 3_000)
    v.close_plan = [(3, .03)]
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    R._run(s, v, v.t + 400, v.px)
    v.close_plan = None
    R._run(s, v, v.t + 15_000, 50_000. - v.sign * 20.)
    assert v.pos == 0
    assert len({o["c"] for _, _, o, _, _ in v.trades}) >= 3  # entry and two closes
    assert [(r["strategy_name"], r["exit_reason"], r["is_partial"]) for r in s.native_trade_history] == [
        ("bd", "max_hold_time", False)]
    assert s.native_trade_history[0]["exit_fill_quantity"] == pytest.approx(.1)
    assert len(s.native_trades_for_metrics()) == 1


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_tp1_and_stop_with_a_lost_slice_count_as_two_trades(tmp_path, direction):
    s, v = R._make(tmp_path, direction, cool=10**7, eo="market", entry=[(5, .1)], lat=20, ack=20)
    D.enter(s, v)
    R._run(s, v, 6_000)
    v.price(50_000. + v.sign * 510.)
    R._run(s, v, 17_500)
    n = len(v.trades)
    v.stop_plan = lambda q: [(4, .02), (30, .01), (60, .02)]
    v.drop = lambda m: (m.get("o") or {}).get("t") in {n + 2, n + 3} and m["o"].get("x") == "TRADE"
    R._run(s, v, v.t + 20_000, 50_000. - v.sign * 300.)
    assert v.pos == 0
    # origin/master counts two trades here: the TP1 and the stop.
    assert [(t["strategy_name"], t["exit_reason"]) for t in s.native_trades_for_metrics()] == [
        ("bd", "take_profit_1"), ("bd", "stop_loss")]


def test_a_repair_order_of_the_bot_keeps_its_own_reason():
    trades = [
        {"own": True, "side": "BUY", "cid": "E", "qty": .1, "price": 100.0, "ts": 10},
        {"own": True, "side": "SELL", "cid": "F", "qty": .1, "price": 100.0, "ts": 20,
         "tags": ["RTB-LEG:reconcile_stale_fill"]},
    ]
    rows, _, _ = YAMLSignalStrategy._project_episode_rows(
        [{"entry_side": "BUY", "result": 0.0, "trades": trades}], [], next_id=0,
    )
    assert [r["exit_reason"] for r in rows] == ["reconcile_stale_fill"]
