"""T27: the provisional stop life as one table, and a random walk over it.

Every row is (state, event) -> one action and next state, exercised for LONG
and SHORT and both ambiguity paths (missing-order reports vs live own order).
The random walk drives a small venue double through the table and checks the
four rules: at most a replacement pair of stops; no stop on a flat account;
no stop of ours on a hand position once known; no hold without a cause.
"""
from __future__ import annotations

import random

import pytest

from backend_nautilus.live import provisional_stop as PS


def _net(direction, qty=0.04):
    return qty if direction == "LONG" else -qty


def _trigger(direction, price=50_000.0):
    return price - 250.0 if direction == "LONG" else price + 250.0


def _apply(state, event, **payload):
    return PS.reduce(state, event, **payload)


def _scenario(phase, direction, path):
    net = _net(direction)
    trigger = _trigger(direction)
    state = PS.new_state()
    state = PS.reduce(state, "start", net=0.0, now_ms=0)[0]
    state, acts = PS.reduce(
        state, "doubt_start", net=net, direction=direction, trigger=trigger,
        entry_cid="E-" + path, now_ms=1_000, initial_delay_ms=0,
    )
    assert state["phase"] == PS.SENDING
    assert acts and acts[0]["kind"] == "submit"
    if phase == PS.NONE:
        return PS.new_state()
    state = PS.reduce(
        state, "stop_submitted", cid="P1", role="initial", now_ms=1_010,
    )[0]
    if phase == PS.SENDING:
        return state
    state = PS.reduce(state, "stop_accepted", cid="P1", now_ms=1_020)[0]
    if phase == PS.RESTING:
        return state
    if phase == PS.FILLED:
        state = PS.reduce(
            state, "stop_filled", cid="P1", qty=abs(net), whole=True,
            now_ms=1_030,
        )[0]
        assert state["phase"] == PS.FILLED
        return state
    if phase == PS.CLOSING:
        state, acts = PS.reduce(
            state, "proof_hand", net=net, now_ms=1_030,
        )
        assert state["phase"] == PS.CLOSING
        assert any(a["kind"] == "cancel" for a in acts)
        return state
    if phase == PS.REPLACING:
        grown = _net(direction, 0.07)
        state, acts = PS.reduce(
            state, "venue_grow", net=grown, trigger=trigger, now_ms=1_030,
        )
        assert state["phase"] == PS.REPLACING
        assert any(a["kind"] == "submit" and a.get("role") == "replacement"
                   for a in acts)
        state = PS.reduce(
            state, "stop_submitted", cid="P2", role="replacement",
            now_ms=1_040,
        )[0]
        assert state["pending_cid"] == "P2"
        return state
    raise AssertionError(phase)


def _kinds(actions):
    return [a["kind"] for a in actions]


# Each row: (name, phase, event, payload, expected action kinds, next phase).
# None action kinds means "no submit/cancel/adopt/resolve/book/leave action".
ROWS = [
    # none
    ("start_flat", "none", "start", {"net": 0.0, "now_ms": 10},
     [], PS.NONE),
    ("start_open_refuses", "none", "start", {"net": 0.04, "now_ms": 10},
     ["refuse_start"], PS.NONE),
    ("none_death", "none", "death", {},
     [], PS.NONE),
    ("none_session_stop", "none", "session_stop", {},
     ["leave"], PS.NONE),
    ("none_venue_zero", "none", "venue_zero", {"now_ms": 10},
     [], PS.NONE),
    ("none_price_crossed", "none", "price_crossed", {"now_ms": 10},
     [], PS.NONE),
    ("none_lookups_down", "none", "lookups_down", {"now_ms": 10},
     [], PS.NONE),
    ("none_lookups_back", "none", "lookups_back", {"now_ms": 10},
     [], PS.NONE),
    ("none_own_resolved", "none", "own_entry_resolved_without_fills",
     {"now_ms": 10}, [], PS.NONE),
    # sending
    ("sending_accept", PS.SENDING, "stop_accepted", {"cid": "P1", "now_ms": 20},
     [], PS.RESTING),
    ("sending_refuse", PS.SENDING, "stop_refused",
     {"cid": "P1", "reason": "busy", "crossed": False, "now_ms": 20},
     [], PS.SENDING),
    ("sending_refuse_crossed", PS.SENDING, "stop_refused",
     {"cid": "P1", "reason": "-2021", "crossed": True, "now_ms": 20},
     ["log_crossed"], PS.SENDING),
    ("sending_filled_part", PS.SENDING, "stop_filled",
     {"cid": "P1", "qty": 0.01, "whole": False, "now_ms": 20},
     [], PS.SENDING),
    ("sending_filled_whole", PS.SENDING, "stop_filled",
     {"cid": "P1", "qty": 0.04, "whole": True, "now_ms": 20},
     [], PS.FILLED),
    ("sending_cancelled", PS.SENDING, "stop_cancelled",
     {"cid": "P1", "reason": "venue", "now_ms": 20},
     [], PS.SENDING),
    ("sending_grow", PS.SENDING, "venue_grow",
     {"net": 0.07, "trigger": 49750.0, "now_ms": 20},
     [], PS.SENDING),
    ("sending_shrink", PS.SENDING, "venue_shrink",
     {"net": 0.03, "now_ms": 20}, [], PS.SENDING),
    ("sending_turn", PS.SENDING, "venue_turn",
     {"net": -0.04, "now_ms": 20},
     ["submit"], PS.REPLACING),
    ("sending_zero", PS.SENDING, "venue_zero", {"now_ms": 20},
     ["cancel"], PS.CLOSING),
    ("sending_price_crossed", PS.SENDING, "price_crossed", {"now_ms": 20},
     ["log_crossed"], PS.SENDING),
    ("sending_price_safe", PS.SENDING, "price_safe", {"now_ms": 20},
     [], PS.SENDING),
    ("sending_proof_ours", PS.SENDING, "proof_ours",
     {"net": 0.04, "now_ms": 20}, ["resolve", "adopt"], PS.NONE),
    ("sending_proof_ours_other", PS.SENDING, "proof_ours",
     {"net": 0.07, "now_ms": 20}, ["resolve", "adopt"], PS.NONE),
    ("sending_proof_hand", PS.SENDING, "proof_hand",
     {"net": 0.04, "now_ms": 20}, ["resolve", "cancel"], PS.CLOSING),
    ("sending_proof_both", PS.SENDING, "proof_both",
     {"net": 0.07, "now_ms": 20}, ["resolve", "adopt"], PS.NONE),
    ("sending_proof_flat", PS.SENDING, "proof_flat",
     {"net": 0.0, "now_ms": 20}, ["resolve", "cancel"], PS.CLOSING),
    ("sending_own_resolved", PS.SENDING,
     "own_entry_resolved_without_fills", {"now_ms": 20},
     ["resolve", "cancel"], PS.CLOSING),
    ("sending_lookups_down", PS.SENDING, "lookups_down", {"now_ms": 20},
     [], PS.SENDING),
    ("sending_lookups_back", PS.SENDING, "lookups_back", {"now_ms": 20},
     ["recheck"], PS.SENDING),
    ("sending_session_stop", PS.SENDING, "session_stop", {},
     ["leave"], PS.SENDING),
    ("sending_death", PS.SENDING, "death", {}, [], PS.SENDING),
    # resting
    ("resting_grow", PS.RESTING, "venue_grow",
     {"net": 0.07, "trigger": 49750.0, "now_ms": 20},
     ["submit"], PS.REPLACING),
    ("resting_shrink", PS.RESTING, "venue_shrink",
     {"net": 0.03, "now_ms": 20}, [], PS.RESTING),
    ("resting_turn", PS.RESTING, "venue_turn",
     {"net": -0.04, "now_ms": 20}, ["submit"], PS.REPLACING),
    ("resting_zero", PS.RESTING, "venue_zero", {"now_ms": 20},
     ["cancel"], PS.CLOSING),
    ("resting_accept_dup", PS.RESTING, "stop_accepted",
     {"cid": "P1", "now_ms": 20}, [], PS.RESTING),
    ("resting_refuse", PS.RESTING, "stop_refused",
     {"cid": "P1", "reason": "busy", "crossed": False, "now_ms": 20},
     [], PS.RESTING),
    ("resting_filled_part", PS.RESTING, "stop_filled",
     {"cid": "P1", "qty": 0.01, "whole": False, "now_ms": 20},
     [], PS.RESTING),
    ("resting_filled_whole", PS.RESTING, "stop_filled",
     {"cid": "P1", "qty": 0.04, "whole": True, "now_ms": 20},
     [], PS.FILLED),
    ("resting_cancelled", PS.RESTING, "stop_cancelled",
     {"cid": "P1", "reason": "venue", "now_ms": 20},
     [], PS.SENDING),
    ("resting_price_crossed", PS.RESTING, "price_crossed", {"now_ms": 20},
     [], PS.RESTING),
    ("resting_price_safe", PS.RESTING, "price_safe", {"now_ms": 20},
     [], PS.RESTING),
    ("resting_proof_ours", PS.RESTING, "proof_ours",
     {"net": 0.04, "now_ms": 20}, ["resolve", "adopt"], PS.NONE),
    ("resting_proof_ours_other", PS.RESTING, "proof_ours",
     {"net": 0.07, "now_ms": 20}, ["resolve", "adopt"], PS.NONE),
    ("resting_proof_hand", PS.RESTING, "proof_hand",
     {"net": 0.04, "now_ms": 20}, ["resolve", "cancel"], PS.CLOSING),
    ("resting_proof_both", PS.RESTING, "proof_both",
     {"net": 0.07, "now_ms": 20}, ["resolve", "adopt"], PS.NONE),
    ("resting_proof_flat", PS.RESTING, "proof_flat",
     {"net": 0.0, "now_ms": 20}, ["resolve", "cancel"], PS.CLOSING),
    ("resting_own_resolved", PS.RESTING,
     "own_entry_resolved_without_fills", {"now_ms": 20},
     ["resolve", "cancel"], PS.CLOSING),
    ("resting_lookups_down", PS.RESTING, "lookups_down", {"now_ms": 20},
     [], PS.RESTING),
    ("resting_lookups_back", PS.RESTING, "lookups_back", {"now_ms": 20},
     ["recheck"], PS.RESTING),
    ("resting_session_stop", PS.RESTING, "session_stop", {},
     ["leave"], PS.RESTING),
    ("resting_death", PS.RESTING, "death", {}, [], PS.RESTING),
    # replacing
    ("replacing_grow_again", PS.REPLACING, "venue_grow",
     {"net": 0.10, "trigger": 49750.0, "now_ms": 20},
     [], PS.REPLACING),
    ("replacing_shrink", PS.REPLACING, "venue_shrink",
     {"net": 0.05, "now_ms": 20}, [], PS.REPLACING),
    ("replacing_turn", PS.REPLACING, "venue_turn",
     {"net": -0.07, "now_ms": 20}, ["cancel"], PS.REPLACING),
    ("replacing_zero", PS.REPLACING, "venue_zero", {"now_ms": 20},
     ["cancel", "cancel"], PS.CLOSING),
    ("replacing_accept_old_dup", PS.REPLACING, "stop_accepted",
     {"cid": "P1", "now_ms": 20}, [], PS.REPLACING),
    ("replacing_accept_new", PS.REPLACING, "stop_accepted",
     {"cid": "P2", "now_ms": 20}, ["cancel"], PS.RESTING),
    ("replacing_refuse_new", PS.REPLACING, "stop_refused",
     {"cid": "P2", "reason": "busy", "crossed": False, "now_ms": 20},
     [], PS.RESTING),
    ("replacing_filled_part_new", PS.REPLACING, "stop_filled",
     {"cid": "P2", "qty": 0.02, "whole": False, "now_ms": 20},
     [], PS.REPLACING),
    ("replacing_filled_whole_new", PS.REPLACING, "stop_filled",
     {"cid": "P2", "qty": 0.07, "whole": True, "now_ms": 20},
     ["cancel"], PS.FILLED),
    ("replacing_filled_part_old", PS.REPLACING, "stop_filled",
     {"cid": "P1", "qty": 0.02, "whole": False, "now_ms": 20},
     [], PS.REPLACING),
    ("replacing_filled_whole_old", PS.REPLACING, "stop_filled",
     {"cid": "P1", "qty": 0.04, "whole": True, "now_ms": 20},
     [], PS.SENDING),
    ("replacing_cancel_new", PS.REPLACING, "stop_cancelled",
     {"cid": "P2", "reason": "venue", "now_ms": 20},
     [], PS.RESTING),
    ("replacing_cancel_old", PS.REPLACING, "stop_cancelled",
     {"cid": "P1", "reason": "venue", "now_ms": 20},
     [], PS.SENDING),
    ("replacing_price_crossed", PS.REPLACING, "price_crossed",
     {"now_ms": 20}, [], PS.REPLACING),
    ("replacing_proof_ours", PS.REPLACING, "proof_ours",
     {"net": 0.07, "now_ms": 20},
     ["resolve", "adopt", "cancel"], PS.NONE),
    ("replacing_proof_ours_same", PS.REPLACING, "proof_ours",
     {"net": 0.04, "now_ms": 20},
     ["resolve", "adopt", "cancel"], PS.NONE),
    ("replacing_proof_hand", PS.REPLACING, "proof_hand",
     {"net": 0.07, "now_ms": 20},
     ["resolve", "cancel", "cancel"], PS.CLOSING),
    ("replacing_proof_both", PS.REPLACING, "proof_both",
     {"net": 0.07, "now_ms": 20},
     ["resolve", "adopt", "cancel"], PS.NONE),
    ("replacing_proof_flat", PS.REPLACING, "proof_flat",
     {"net": 0.0, "now_ms": 20},
     ["resolve", "cancel", "cancel"], PS.CLOSING),
    ("replacing_own_resolved", PS.REPLACING,
     "own_entry_resolved_without_fills", {"now_ms": 20},
     ["resolve", "cancel", "cancel"], PS.CLOSING),
    ("replacing_lookups_down", PS.REPLACING, "lookups_down", {"now_ms": 20},
     [], PS.REPLACING),
    ("replacing_lookups_back", PS.REPLACING, "lookups_back", {"now_ms": 20},
     ["recheck"], PS.REPLACING),
    ("replacing_session_stop", PS.REPLACING, "session_stop", {},
     ["leave"], PS.REPLACING),
    ("replacing_death", PS.REPLACING, "death", {}, [], PS.REPLACING),
    # filled
    ("filled_zero", PS.FILLED, "venue_zero", {"now_ms": 20},
     [], PS.FILLED),
    ("filled_grow", PS.FILLED, "venue_grow",
     {"net": 0.03, "trigger": 49750.0, "now_ms": 20},
     ["submit"], PS.SENDING),
    ("filled_shrink", PS.FILLED, "venue_shrink",
     {"net": 0.0, "now_ms": 20}, [], PS.FILLED),
    ("filled_turn", PS.FILLED, "venue_turn",
     {"net": 0.0, "now_ms": 20}, [], PS.FILLED),
    ("filled_accept_late", PS.FILLED, "stop_accepted",
     {"cid": "P1", "now_ms": 20}, ["cancel"], PS.FILLED),
    ("filled_refuse", PS.FILLED, "stop_refused",
     {"cid": "P1", "reason": "busy", "crossed": False, "now_ms": 20},
     [], PS.FILLED),
    ("filled_filled_part_late", PS.FILLED, "stop_filled",
     {"cid": "P1", "qty": 0.01, "whole": False, "now_ms": 20},
     [], PS.FILLED),
    ("filled_cancelled", PS.FILLED, "stop_cancelled",
     {"cid": "P1", "reason": "venue", "now_ms": 20}, [], PS.FILLED),
    ("filled_price_crossed", PS.FILLED, "price_crossed",
     {"now_ms": 20}, [], PS.FILLED),
    ("filled_proof_ours", PS.FILLED, "proof_ours",
     {"net": 0.0, "now_ms": 20}, ["resolve"], PS.NONE),
    ("filled_proof_ours_other", PS.FILLED, "proof_ours",
     {"net": 0.0, "now_ms": 20}, ["resolve"], PS.NONE),
    ("filled_proof_hand", PS.FILLED, "proof_hand",
     {"net": 0.0, "now_ms": 20}, ["resolve"], PS.NONE),
    ("filled_proof_both", PS.FILLED, "proof_both",
     {"net": 0.0, "now_ms": 20}, ["resolve"], PS.NONE),
    ("filled_proof_flat", PS.FILLED, "proof_flat",
     {"net": 0.0, "now_ms": 20}, ["resolve"], PS.NONE),
    ("filled_own_resolved", PS.FILLED,
     "own_entry_resolved_without_fills", {"now_ms": 20},
     ["resolve"], PS.NONE),
    ("filled_lookups_down", PS.FILLED, "lookups_down", {"now_ms": 20},
     [], PS.FILLED),
    ("filled_lookups_back", PS.FILLED, "lookups_back", {"now_ms": 20},
     ["recheck"], PS.FILLED),
    ("filled_session_stop", PS.FILLED, "session_stop", {},
     ["leave"], PS.FILLED),
    ("filled_death", PS.FILLED, "death", {}, [], PS.FILLED),
    # closing
    ("closing_zero", PS.CLOSING, "venue_zero", {"now_ms": 20},
     [], PS.CLOSING),
    ("closing_grow", PS.CLOSING, "venue_grow",
     {"net": 0.02, "trigger": 49750.0, "now_ms": 20},
     [], PS.CLOSING),
    ("closing_shrink", PS.CLOSING, "venue_shrink",
     {"net": 0.0, "now_ms": 20}, [], PS.CLOSING),
    ("closing_turn", PS.CLOSING, "venue_turn",
     {"net": 0.0, "now_ms": 20}, [], PS.CLOSING),
    ("closing_cancelled_last", PS.CLOSING, "stop_cancelled",
     {"cid": "P1", "reason": "cancelled", "now_ms": 20},
     ["clear"], PS.NONE),
    ("closing_cancel_rejected", PS.CLOSING, "stop_cancel_rejected",
     {"cid": "P1", "reason": "busy", "now_ms": 20},
     ["cancel"], PS.CLOSING),
    ("closing_accept_late", PS.CLOSING, "stop_accepted",
     {"cid": "P1", "now_ms": 20}, ["cancel"], PS.CLOSING),
    ("closing_filled_part", PS.CLOSING, "stop_filled",
     {"cid": "P1", "qty": 0.02, "whole": False, "now_ms": 20},
     [], PS.CLOSING),
    ("closing_filled_whole", PS.CLOSING, "stop_filled",
     {"cid": "P1", "qty": 0.04, "whole": True, "now_ms": 20},
     ["clear"], PS.FILLED),
    ("closing_refuse", PS.CLOSING, "stop_refused",
     {"cid": "P1", "reason": "busy", "crossed": False, "now_ms": 20},
     [], PS.CLOSING),
    ("closing_price_crossed", PS.CLOSING, "price_crossed",
     {"now_ms": 20}, [], PS.CLOSING),
    ("closing_proof_hand", PS.CLOSING, "proof_hand",
     {"net": 0.04, "now_ms": 20}, ["cancel"], PS.CLOSING),
    ("closing_lookups_down", PS.CLOSING, "lookups_down", {"now_ms": 20},
     [], PS.CLOSING),
    ("closing_lookups_back", PS.CLOSING, "lookups_back", {"now_ms": 20},
     ["recheck"], PS.CLOSING),
    ("closing_session_stop", PS.CLOSING, "session_stop", {},
     ["leave"], PS.CLOSING),
    ("closing_death", PS.CLOSING, "death", {}, [], PS.CLOSING),
]


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
@pytest.mark.parametrize("path", ["missing", "working"])
@pytest.mark.parametrize("row", ROWS, ids=[r[0] for r in ROWS])
def test_table_row(direction, path, row):
    name, phase, event, payload, expected_actions, expected_phase = row
    state = _scenario(phase, direction, path)
    if phase == "none" and event == "start":
        net = payload["net"]
        if net != 0.0:
            net = _net(direction)
        payload = {**payload, "net": net}
    if event == "proof_ours" and payload.get("net", 0.0) > 0:
        payload = {**payload, "net": _net(direction, abs(payload["net"]))}
    if event == "proof_hand" and "net" in payload and payload["net"] != 0.0:
        payload = {**payload, "net": _net(direction, abs(payload["net"]))}
    if event == "proof_both" and "net" in payload and payload["net"] != 0.0:
        payload = {**payload, "net": _net(direction, abs(payload["net"]))}
    if event == "proof_flat":
        payload = {**payload, "net": 0.0}
    if event == "venue_grow" and "net" in payload:
        payload = {**payload, "net": _net(direction, abs(payload["net"]))}
    if event == "venue_shrink" and "net" in payload and payload["net"] != 0.0:
        payload = {**payload, "net": _net(direction, abs(payload["net"]))}
    if event == "venue_turn":
        payload = {**payload, "net": -abs(payload["net"]) if direction == "LONG"
                   else abs(payload["net"])}
    if event == "stop_filled" and payload.get("whole") and payload.get("qty"):
        pass
    new_state, actions = _apply(state, event, **payload)
    kinds = _kinds(actions)
    assert new_state["phase"] == expected_phase, (name, new_state, actions)
    assert kinds == expected_actions, (name, kinds, actions)
    if event == "filled_proof_ours" or (
        phase == "filled" and event == "proof_ours"
    ):
        res = [a for a in actions if a["kind"] == "resolve"][0]
        assert res["outcome"] == "ours" and res["book_once"] is True
    if phase == "filled" and event == "own_entry_resolved_without_fills":
        res = [a for a in actions if a["kind"] == "resolve"][0]
        assert res["outcome"] == "flat" and res["book_once"] is False
    if event == "proof_hand" and "resolve" in expected_actions:
        res = [a for a in actions if a["kind"] == "resolve"][0]
        assert res["outcome"] == "hand" and res["book_once"] is False
    if event == "proof_both":
        res = [a for a in actions if a["kind"] == "resolve"][0]
        assert res["outcome"] == "both" and res["book_once"] is True
    if event == "proof_flat" and "resolve" in expected_actions:
        res = [a for a in actions if a["kind"] == "resolve"][0]
        assert res["outcome"] == "flat" and res["book_once"] is False


@pytest.mark.parametrize("direction", ["LONG", "SHORT"])
def test_filled_provisional_stop_flat_event_ends_doubt_once(direction):
    """A stopped provisional stop (fill_seen) still resolves when flat is
    proved; ignoring the flat event would leave the hold open for ever."""
    state = _scenario(PS.FILLED, direction, "missing")
    assert state["phase"] == PS.FILLED and state["fill_seen"]
    state, acts = PS.reduce(state, "venue_zero", now_ms=1_100)
    assert acts == [] and state["phase"] == PS.FILLED
    state, acts = PS.reduce(
        state, "own_entry_resolved_without_fills", now_ms=1_110,
    )
    assert state["phase"] == PS.NONE
    assert state["doubt"] is False
    assert state["resolution"] == "flat"
    assert _kinds(acts) == ["resolve"]
    assert acts[0]["outcome"] == "flat" and acts[0]["book_once"] is False


class TableDouble:
    """A tiny venue with at most a replacement pair of provisional stops."""

    def __init__(self, seed, direction, path):
        self.rng = random.Random(seed)
        self.sign = 1 if direction == "LONG" else -1
        self.direction = direction
        self.path = path
        self.state = PS.new_state()
        self.net = 0.0
        self.orders = {}  # cid -> {side, qty, trigger, live, accepted, filled}
        self.adopted = set()
        self.adopted_orders = {}  # cid -> same shape, now normal protection
        self.books = 0
        self.violations = []
        self.resolved = False
        self.removed_accepted_by_own = False

    def apply_actions(self, actions, now_ms):
        queue = list(actions)
        while queue:
            action = queue.pop(0)
            kind = action["kind"]
            if kind == "submit":
                self._counter = getattr(self, "_counter", 0) + 1
                cid = action.get("cid") or f"R{self._counter}"
                self.orders[cid] = {
                    "side": action["side"],
                    "qty": float(action["quantity"]),
                    "trigger": float(action["trigger"]),
                    "live": True,
                    "accepted": False,
                    "filled": 0.0,
                }
                self.state, more = self.state, []
                self.state, more = PS.reduce(
                    self.state, "stop_submitted", cid=cid,
                    role=action.get("role", "initial"), now_ms=now_ms,
                )
                queue.extend(more)
            elif kind == "cancel":
                cid = action["cid"]
                if cid in self.orders and self.orders[cid]["live"]:
                    order = self.orders[cid]
                    if order["accepted"] \
                            and order["qty"] - order["filled"] > 1e-9:
                        self.removed_accepted_by_own = True
                    order["live"] = False
                    self.state, more = PS.reduce(
                        self.state, "stop_cancelled", cid=cid,
                        reason="cancel", now_ms=now_ms,
                    )
                    queue.extend(more)
            elif kind == "adopt":
                cid = action.get("cid")
                if cid:
                    self.adopted.add(cid)
                    # the adopted stop becomes the normal protection; the
                    # provisional table no longer owns it
                    order = self.orders.pop(cid, None)
                    if order is not None:
                        self.adopted_orders[cid] = order
            elif kind == "resolve":
                self.resolved = True
                if action.get("book_once"):
                    self.books += 1
            elif kind == "clear":
                # clear only the visible stop bookkeeping; the doubt state of
                # the table remains authoritative until resolved
                pass
            elif kind == "leave":
                pass

    def _accepted_cover(self, net=None):
        net = self.net if net is None else net
        if abs(net) <= 1e-9:
            return 0.0
        want = "SELL" if net > 0 else "BUY"
        cover = 0.0
        for order in list(self.orders.values()) + list(
            self.adopted_orders.values()
        ):
            if not order.get("live", True) or not order.get("accepted"):
                continue
            if order["side"] != want:
                continue
            cover += max(order["qty"] - order["filled"], 0.0)
        return cover

    def step(self, event, **payload):
        now = payload.get("now_ms", 100 + len(self.orders))
        self.removed_accepted_by_own = False
        before_cover = self._accepted_cover()
        if event in ("venue_grow", "venue_shrink", "venue_turn", "venue_zero"):
            if event == "venue_zero":
                self.net = 0.0
                payload["net"] = 0.0
            else:
                self.net = float(payload["net"])
        if event == "stop_accepted":
            cid = payload.get("cid")
            if cid in self.orders:
                self.orders[cid]["accepted"] = True
            elif cid in self.adopted_orders:
                self.adopted_orders[cid]["accepted"] = True
        if event == "stop_filled":
            qty = float(payload["qty"])
            mag = max(0.0, abs(self.net) - qty)
            self.net = self.sign * mag
            cid = payload["cid"]
            if cid in self.orders:
                self.orders[cid]["filled"] += qty
                self.orders[cid]["live"] = False
        new_state, actions = PS.reduce(self.state, event, **payload)
        self.state = new_state
        self.apply_actions(actions, now)
        if (
            self.removed_accepted_by_own
            and event not in ("stop_filled", "stop_cancelled")
            and abs(self.net) > 1e-9
            and self.state.get("resolution") != "hand"
        ):
            after_cover = self._accepted_cover()
            required = min(abs(self.net), before_cover)
            if after_cover + 1e-9 < required:
                self.violations.append((
                    "accepted_stop_removed_by_own", event, before_cover,
                    after_cover, required, self.net, self.state,
                    dict(self.orders), dict(self.adopted_orders),
                ))
        self.check(event)

    def _live_cids(self):
        return sorted(cid for cid, o in self.orders.items() if o["live"])

    def check(self, event):
        live = self._live_cids()
        phase = self.state["phase"]
        # 1. never two stops outside a replacement
        if len(live) > 2:
            self.violations.append(("more_than_two", event, live, self.state))
        if len(live) == 2 and phase != PS.REPLACING:
            self.violations.append(("pair_outside_replacement", event, live,
                                   self.state))
        if len(live) == 2 and phase == PS.REPLACING:
            known = {self.state.get("cid"), self.state.get("pending_cid")}
            if not set(live) <= known:
                self.violations.append(("pair_unknown", event, live, self.state))
        # 2. never a stop on a flat account
        if abs(self.net) <= 1e-9 and live:
            self.violations.append(("stop_on_flat", event, live, self.net,
                                   self.state))
        # 3. never our stop on a hand position once known
        if self.state.get("resolution") in ("hand", "flat") and live:
            self.violations.append(("hand_with_stop", event, live, self.state))
        # 4. no hold without cause; hold always ends with doubt
        hold = bool(self.state.get("doubt"))
        if hold and self.state.get("resolution"):
            self.violations.append(("hold_without_cause", event, self.state))
        if self.resolved and self.state.get("doubt"):
            self.violations.append(("doubt_after_resolution", event, self.state))
        if self.resolved and hold:
            self.violations.append(("hold_after_resolution", event, self.state))
        if self.books > 1:
            self.violations.append(("booked_twice", event, self.books))
        if self.resolved and self.books and self.state.get("resolution") in (
            "hand", "flat",
        ):
            self.violations.append(("booked_hand_or_flat", event, self.state,
                                   self.books))


@pytest.mark.parametrize("path", ["missing", "working"])
def test_random_walk_2000_sequences(path):
    min_seq = 2000
    total_sequences = 0
    for seed in range(13000000, 13000000 + min_seq):
        direction = "LONG" if seed % 2 == 0 else "SHORT"
        d = TableDouble(seed, direction, path)
        d.step("start", net=0.0, now_ms=10)
        qty = 0.04 if seed % 3 else 0.07
        net = qty if direction == "LONG" else -qty
        d.net = net
        trigger = 49_750.0 if direction == "LONG" else 50_250.0
        d.step("doubt_start", net=net, direction=direction, trigger=trigger,
               entry_cid=f"E{seed}", now_ms=1_000, initial_delay_ms=0)
        total_sequences += 1
        for i in range(40):
            if d.resolved and not d._live_cids():
                break
            r = d.rng
            now = 2_000 + i * 10
            live = d._live_cids()
            choices = [
                "lookups_down", "lookups_back", "price_crossed",
                "price_safe", "venue_grow", "venue_shrink", "venue_turn",
                "venue_zero",
            ]
            if live:
                choices += ["accept", "refuse", "fill_part", "fill_whole",
                            "cancel", "cancel_rejected"]
            if d.state.get("phase") == PS.FILLED:
                choices += ["own_resolved", "proof_ours", "proof_hand",
                            "proof_both", "proof_flat"]
            else:
                choices += ["proof_hand", "proof_both", "proof_flat"]
                if path == "working":
                    choices += ["own_resolved"]
                else:
                    choices += ["proof_ours"]
            ev = r.choice(choices)
            phase = d.state["phase"]
            if ev == "lookups_down":
                d.step("lookups_down", now_ms=now)
            elif ev == "lookups_back":
                d.step("lookups_back", now_ms=now)
            elif ev == "price_crossed":
                d.step("price_crossed", now_ms=now)
            elif ev == "price_safe":
                d.step("price_safe", now_ms=now)
            elif ev == "venue_grow":
                mag = abs(d.net) + r.choice([0.01, 0.02, 0.03])
                new_net = d.sign * mag
                d.step("venue_grow", net=new_net, trigger=trigger, now_ms=now)
            elif ev == "venue_shrink":
                mag = max(0.0, abs(d.net) - r.choice([0.01, 0.02]))
                if mag <= 1e-9:
                    d.step("venue_zero", now_ms=now)
                else:
                    d.step("venue_shrink", net=d.sign * mag, now_ms=now)
            elif ev == "venue_turn":
                d.sign = -d.sign
                d.direction = "SHORT" if d.direction == "LONG" else "LONG"
                d.step("venue_turn", net=d.sign * max(0.03, abs(d.net)), now_ms=now)
            elif ev == "venue_zero":
                d.step("venue_zero", now_ms=now)
            elif ev == "accept":
                cid = r.choice(live)
                d.step("stop_accepted", cid=cid, now_ms=now)
            elif ev == "refuse":
                cid = r.choice(live)
                d.orders[cid]["live"] = False
                d.step("stop_refused", cid=cid, reason="busy",
                       crossed=bool(r.getrandbits(1)), now_ms=now)
            elif ev == "fill_part":
                cid = r.choice(live)
                q = round(min(d.orders[cid]["qty"] * 0.5, max(0.01, abs(d.net) * 0.5)), 4)
                if q > 0:
                    d.step("stop_filled", cid=cid, qty=q, whole=False, now_ms=now)
            elif ev == "fill_whole":
                cid = r.choice(live)
                d.step("stop_filled", cid=cid,
                       qty=abs(d.net) if abs(d.net) > 1e-9 else d.orders[cid]["qty"],
                       whole=True, now_ms=now)
            elif ev == "cancel":
                cid = r.choice(live)
                d.orders[cid]["live"] = False
                d.step("stop_cancelled", cid=cid, reason="venue", now_ms=now)
            elif ev == "cancel_rejected":
                if d.state.get("resolution") in ("hand", "flat"):
                    continue
                cid = r.choice(live)
                d.step("stop_cancel_rejected", cid=cid, reason="busy", now_ms=now)
            elif ev == "proof_ours":
                mag = abs(d.net) if r.random() < 0.5 else abs(d.net) + 0.03
                new_net = d.sign * mag
                d.net = new_net
                d.step("proof_ours", net=new_net, now_ms=now)
            elif ev == "proof_hand":
                d.step("proof_hand", net=d.net, now_ms=now)
            elif ev == "proof_both":
                d.step("proof_both", net=d.net, now_ms=now)
            elif ev == "proof_flat":
                d.net = 0.0
                d.step("proof_flat", net=0.0, now_ms=now)
            elif ev == "own_resolved":
                d.step("own_entry_resolved_without_fills", now_ms=now)
        assert not d.violations, (seed, path, direction, d.violations[:3],
                                  d.state)
    assert total_sequences >= min_seq
