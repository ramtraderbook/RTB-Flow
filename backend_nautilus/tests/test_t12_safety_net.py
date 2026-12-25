"""T12 (S6/S12): periodic cached-only safety net in live intrabar sessions."""
from __future__ import annotations

import logging

import pytest

from backend_nautilus.tests._t5k_fault_guard import (  # noqa: F401
    _t5k_no_swallowed_protection_faults,
)
from backend_nautilus.tests import test_intrabar_partial_entries as H


def _tick(strat, ts_ms, price=50_000.0):
    strat.on_trade_tick(H._trade_tick(ts_ms, price))


def _open(strat, venue, direction):
    entry = H._place_entry(strat, venue, entry_order="market")
    venue.fill_order(entry, float(entry.quantity), 50_000.0, 1_500)
    venue.accept_all(1_600)
    assert abs(venue.net) > 1e-9
    assert venue.active_stops()


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_safety_net_is_silent_in_a_healthy_session(
    tmp_path, direction, caplog,
):
    strat, venue, instrument = H._build(
        tmp_path, f"t12_net_healthy_{direction}",
        entry_order="market", direction=direction, live=True,
    )
    _open(strat, venue, direction)
    H._settle_deferred_targets(venue, strat, 1_700)
    caplog.clear()
    submits_before = len([
        o for o in venue.submissions
        if not any("take_profit" in str(t) for t in (o.tags or ()))
    ])
    for ts in range(2_000, 4_200, 100):
        _tick(strat, ts)
    assert strat._protection_owner().safety_net_count == 0
    assert strat.protection_fault_status()["safety_net_count"] == 0
    assert not [r for r in caplog.records if r.levelno >= logging.CRITICAL]
    submits_after = len([
        o for o in venue.submissions
        if not any("take_profit" in str(t) for t in (o.tags or ()))
    ])
    assert submits_after == submits_before


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_safety_net_waits_one_second_then_starts_protection_once(
    tmp_path, direction, caplog,
):
    strat, venue, instrument = H._build(
        tmp_path, f"t12_net_{direction}",
        entry_order="market", direction=direction, live=True,
    )
    _open(strat, venue, direction)
    # Belief lost while the cache still holds the covered position: normal
    # event service has nothing missing to cover, so only the safety net sees it.
    strat._current_position = None
    strat._native_open_trade = None
    strat._open_native_position_id = None
    caplog.clear()
    _tick(strat, 2_000)
    _tick(strat, 2_400)
    _tick(strat, 2_900)
    owner = strat._protection_owner()
    assert owner.safety_net_count == 0
    assert not [r for r in caplog.records if r.levelno >= logging.CRITICAL]
    _tick(strat, 3_100)
    assert owner.safety_net_count == 1
    critical = [r for r in caplog.records if r.levelno >= logging.CRITICAL]
    assert len(critical) == 1
    assert "safety net" in critical[0].getMessage()
    assert strat.protection_fault_status()["safety_net_count"] == 1
    meta = strat.entry_execution_result_metadata()
    assert meta["safety_net_count"] == 1
    assert meta["safety_net"]["count"] == 1
    truth = [
        o for o in venue.orders_open()
        if any(str(t) == "RTB-LEG:truth_close" for t in (o.tags or ()))
    ]
    assert truth, "safety net did not start protection/close"
    # Still the same unresolved episode: no second CRITICAL.
    _tick(strat, 3_500)
    assert owner.safety_net_count == 1
    assert len([r for r in caplog.records if r.levelno >= logging.CRITICAL]) == 1


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_safety_net_does_not_act_while_entry_order_explains_difference(
    tmp_path, direction, caplog,
):
    strat, venue, instrument = H._build(
        tmp_path, f"t12_net_inflight_{direction}",
        entry_order="market", direction=direction, live=True,
        entry_qty_override=0.2,
    )
    entry = H._place_entry(strat, venue, entry_order="market")
    venue.fill_order(entry, 0.05, 50_000.0, 1_500)
    venue.accept_all(1_600)
    # Stop submitted for the intended size covers the partial fill.
    assert venue.active_stops()
    strat._current_position = None
    strat._native_open_trade = None
    strat._open_native_position_id = None
    caplog.clear()
    for ts in range(2_000, 4_300, 100):
        _tick(strat, ts)
    owner = strat._protection_owner()
    assert not [r for r in caplog.records if r.levelno >= logging.CRITICAL]
    assert owner.safety_net_count == 0
    assert not [
        o for o in venue.orders_open()
        if any(str(t) == "RTB-LEG:truth_close" for t in (o.tags or ()))
    ]
    # The entry order is gone now: the same disagreement is no longer explained.
    venue.expire_order(entry, 4_400)
    _tick(strat, 4_500)
    _tick(strat, 5_700)
    assert owner.safety_net_count == 1
    assert len([r for r in caplog.records if r.levelno >= logging.CRITICAL]) == 1
