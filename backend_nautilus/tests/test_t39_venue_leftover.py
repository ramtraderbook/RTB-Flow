"""T39 - bar_close on a real venue: a lost EXPIRED report must not block for ever."""
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

import backend_nautilus.signals.yaml_signal_strategy as y
from backend_nautilus.tests import _t9_live_venue_double as D


def _stuck_close(tmp_path, monkeypatch, direction):
    """Flat on the venue, the half-filled market close left open in the cache."""
    s, v = D.make(tmp_path, direction, cool=3600)
    sign = 1 if direction == "LONG" else -1
    for x in s._strategies.values():
        x.exit_config.tp1_close_pct = 100.0
        x.exit_config.trailing_enabled = False
    D.enter(s, v, 1_000)
    D.run(s, v, 1_010, 2_000, 50_000.0, 50)
    v.close_plan = [(3, round(abs(v.pos) / 2, 3))]
    v.drop = lambda m: (
        m.get("e") == "ORDER_TRADE_UPDATE" and m["o"]["X"] == "EXPIRED"
        and m["o"]["o"] == "MARKET"
    )
    monkeypatch.setattr(y, "_live_intrabar_active", lambda self: False)
    monkeypatch.setattr(type(s), "_live_intrabar_protection_active", lambda self: False)
    s.close_all_positions(s._instrument_id)
    v.pump()
    D.run(s, v, v.t, v.t + 100, 50_000.0, 10)
    D.run(s, v, v.t, v.t + 1_000, 50_000.0 - sign * 400.0, 50)
    assert v.pos == 0 and s.has_open_protective_orders(), v.hist
    return s, v, 50_000.0 - sign * 400.0


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_bar_close_asks_the_venue_about_a_leftover_order(tmp_path, monkeypatch, direction):
    s, v, price = _stuck_close(tmp_path, monkeypatch, direction)
    D.run(s, v, v.t, v.t + 15_000, price, 500)
    assert not s.has_open_protective_orders()
    assert all(o.is_closed for o in s.cache.orders() if o.is_reduce_only)


def test_a_long_refusal_with_the_account_flat_warns_once(tmp_path, monkeypatch, caplog):
    s, v, price = _stuck_close(tmp_path, monkeypatch, "LONG")
    s._live_mass_status_reconciler.poll = lambda *a, **k: None
    sig = SimpleNamespace(strategy_name="bd")

    def warnings():
        return [r for r in caplog.records if "over 60 s" in r.getMessage()]

    with caplog.at_level(logging.WARNING):
        assert s._native_entry_blocked_at_start(sig)
        D.run(s, v, v.t, v.t + 30_000, price, 1_000)
        assert s._native_entry_blocked_at_start(sig)
        assert not warnings()
        D.run(s, v, v.t, v.t + 40_000, price, 1_000)
        assert s._native_entry_blocked_at_start(sig)
        assert s._native_entry_blocked_at_start(sig)
    assert len(warnings()) == 1
    assert s._entry_refusal_metadata()["entries_refused_by_reason"]["entry_deferred_protective"]
