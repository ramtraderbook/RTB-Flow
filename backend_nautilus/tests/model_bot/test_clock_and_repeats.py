"""The runner's clock, wrong clocks at start, and repeated trades."""
from __future__ import annotations

import inspect

import pytest

from backend_nautilus.model_bot.freshness import MarketGate, SteadyClock
from backend_nautilus.tests.model_bot.venue import NOW


def test_a_host_clock_step_does_not_move_the_steady_clock():
    host = {"wall": NOW / 1000, "mono": 50.0}
    clock = SteadyClock(wall=lambda: host["wall"], mono=lambda: host["mono"])
    host.update(wall=NOW / 1000 - 3600, mono=80.0)
    assert clock() == NOW + 30_000


def test_the_runner_runs_the_session_and_strategy_on_the_steady_clock():
    import scripts.run_model_paper as runner

    source = inspect.getsource(runner.main)
    assert "clock = SteadyClock()" in source and source.count("now_fn=clock") == 2


def test_a_wrong_clock_is_accepted_after_consistent_trades_only():
    gate, ahead = MarketGate(), 3_600_000
    for i in range(3):  # a burst arriving at once proves nothing
        gate.observe_trade(1.0, 1.0, NOW - 4000 + i * 2000, NOW + ahead + i)
    assert gate.status(NOW + ahead + 3) == (False, "clock_difference")
    for i in range(3, 9):
        gate.observe_trade(1.0, 1.0, NOW + i * 2000, NOW + ahead + i * 2000)
    at = NOW + ahead + 16_000
    assert (gate.status(at), gate.exchange_time(at)) == ((True, None), NOW + 16_000)


@pytest.mark.parametrize("trade_id", ["7", None])
def test_each_trade_reaches_each_consumer_once(trade_id):
    gate = MarketGate()

    def see(consumer, size=1.0, side="SELLER"):
        return gate.observe_trade(1.0, size, NOW, NOW, trade_id=trade_id, side=side,
                                  consumer=consumer).accepted

    assert [see("venue"), see("session"), see("venue"), see("session")] == [True, True,
                                                                          False, False]
    # Without an id, equal price, size, side and millisecond count as one trade.
    assert see("venue", size=2.0) is (trade_id is None)
