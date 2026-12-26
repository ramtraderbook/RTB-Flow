"""T25 guards for the mutations that survived T23/T24 in round 13.

#4 cancelling a stop on the wrong side (``_cancel_wrong_side_stops``) and
#9 the immediate stop cover at shutdown (``ensure_venue_stop_cover``), plus
the stale-fill rejection log/snapshot telemetry.
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import PropertyMock, patch

import pytest

from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


@DIRS
def test_mutation_4_old_wrong_side_stop_is_cancelled_after_second_hand_reverse(
    tmp_path, direction,
):
    """A second hand reverse leaves the prior stop on the wrong side; service
    must cancel it instead of leaving it as a live wrong-side algo order."""
    s, v = R8._open(tmp_path, direction, 16_500)
    v.px = 50_000.0 - v.sign * 8.0
    v.fail["close"] = lambda _c: D.err(-1008, "overloaded")
    rev1 = "SELL" if direction == "LONG" else "BUY"
    o1 = dict(
        c="web_rev1", S=rev1, k="MARKET", q=0.15, z=0.0, r=False,
        p=None, f="GTC", oid=next(v.oid), live=True,
    )
    v.o[o1["c"]] = o1
    v.otu(o1, "NEW", "NEW")
    v.at(5, lambda: v.fill(o1, 0.15))
    for _ in range(30):
        D.tick(s, v, v.t + 50, v.px)
    assert abs(v.pos) > 1e-9
    first_side = "BUY" if v.pos < 0 else "SELL"
    old_stop = next(
        o for o in v.o.values()
        if o.get("algo") and o["live"] and o["S"] == first_side
    )
    assert old_stop["c"]
    rev2 = "BUY" if direction == "LONG" else "SELL"
    q2 = round(abs(v.pos) + 0.05, 3)
    o2 = dict(
        c="web_rev2", S=rev2, k="MARKET", q=q2, z=0.0, r=False,
        p=None, f="GTC", oid=next(v.oid), live=True,
    )
    v.o[o2["c"]] = o2
    v.otu(o2, "NEW", "NEW")
    v.at(5, lambda: v.fill(o2, q2))
    asked = len(v.reqt)
    for _ in range(30):
        D.tick(s, v, v.t + 50, v.px)
    cancel_stops = [
        c for _t, kind, c in v.reqt[asked:]
        if kind == "cancel_stop"
    ]
    assert old_stop["c"] in cancel_stops, v.reqt[asked:]
    assert old_stop["live"] is False
    live = [o for o in v.o.values() if o.get("algo") and o["live"]]
    assert all(o["S"] != old_stop["S"] for o in live), [
        (o["c"], o["S"], o["q"]) for o in live
    ]


@DIRS
def test_mutation_9_immediate_stop_cover_at_shutdown_before_refused_close(
    tmp_path, direction,
):
    """At shutdown of an intervened episode the whole venue quantity gets a
    stop immediately, before the market close is even attempted."""
    s, v = R8._make(tmp_path, direction, cool=10**7)
    D.enter(s, v)
    R8._run(s, v, 1_200, 50_000.0)
    v.fail["stop"] = lambda _c: D.err(-1008, "overloaded")
    side = "BUY" if direction == "LONG" else "SELL"
    o = dict(
        c="web_add9", S=side, k="MARKET", q=0.02, z=0.0, r=False,
        p=None, f="GTC", oid=next(v.oid), live=True,
    )
    v.o[o["c"]] = o
    v.otu(o, "NEW", "NEW")
    v.at(5, lambda: v.fill(o, 0.02))
    v.run_to(v.t + 200)
    v.pump()
    assert v.pos == pytest.approx(0.12 if direction == "LONG" else -0.12)
    v.fail.pop("stop", None)
    v.fail["close"] = lambda _c: D.err(-1008, "overloaded")
    owner = s._protection_owner()
    assert owner.provisional_stop is None
    before_stop = v.req["stop"]
    s.stop()
    v.pump()
    # The cover is requested immediately at shutdown (not after a later retry).
    assert v.req["stop"] > before_stop, v.reqt
    assert v.pos == pytest.approx(0.12 if direction == "LONG" else -0.12)
    repl = owner.stop_replacement or {}
    assert float(repl.get("target_quantity") or 0.0) >= 0.12 - 1e-9
    # The old no-cover situation is still protected while the close is refused.
    for _ in range(6):
        v.run_to(v.t + 10)
        v.pump()
    assert v.stops() + 1e-9 >= abs(v.pos)


def test_stale_fill_rejection_log_not_halted_and_snapshot_field(tmp_path, caplog):
    caplog.set_level(logging.CRITICAL, logger="signals.yaml_signal_strategy")
    strat = YAMLSignalStrategy.__new__(YAMLSignalStrategy)
    strat._instrument_id = "BTCUSDT-PERP.BINANCE"
    strat._native_compensating_close_ids = {"COMP-RECON"}
    strat._native_overfill_flatten_in_flight = True
    strat._native_overfill_unrecovered = False
    fake_cache = SimpleNamespace(order=lambda _cid: SimpleNamespace(
        tags={"RTB-LEG:reconcile_stale_fill"},
    ))
    portfolio = SimpleNamespace(net_position=lambda _iid: 0.05)
    with patch.object(YAMLSignalStrategy, "portfolio", new_callable=PropertyMock) as p, \
            patch.object(YAMLSignalStrategy, "cache", new_callable=PropertyMock) as c:
        p.return_value = portfolio
        c.return_value = fake_cache
        strat._handle_exit_rejection(
            "denied", "reduce_only", client_order_id="COMP-RECON",
        )
    assert strat._native_overfill_unrecovered is False
    messages = [r.getMessage() for r in caplog.records]
    assert messages
    text = messages[-1]
    assert "HALTED" not in text
    assert "entries_halted=False" in text
    assert "NOT halted" in text

    s, v = R8._make(tmp_path, "LONG", cool=10**7)
    assert s.entry_execution_result_metadata()["entries_halted"] is False
    s._native_overfill_unrecovered = True
    assert s.entry_execution_result_metadata()["entries_halted"] is True
