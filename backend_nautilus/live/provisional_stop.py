"""T27: the whole life of the provisional stop as one pure state machine.

The provisional stop exists only while the ownership of a venue position is
in doubt.  Its states are:

    none      no provisional stop (and no stop may be armed while net is zero)
    sending   one stop must be sent / is in flight / is waiting for a retry
    resting   one stop accepted and protecting the venue net
    replacing old primary + new replacement (the only pair allowed); the old
              stop is cancelled only when the new one is accepted
    filled    the provisional stop filled while ownership was still unknown
    closing   a provisional stop is being cancelled and no new one is armed
              from that tear-down

``reduce(state, event, **payload)`` is pure: it returns a new state and the
list of actions the thin callers must send.  Callers only execute actions
(``submit``, ``cancel``, ``adopt``, ``clear``, ``resolve``, ``recheck``,
``log_crossed``, ``leave``, ``refuse_start``) and feed the venue answers back
as events.

Rules encoded here:
  1. the venue net is what is protected; net zero means no stop alive and no
     stop armed again, whatever the cache says;
  2. one order is the stop at any time, except the replacement pair, and the
     old one goes only when the new one is accepted; when ownership is proved
     in the middle of a replacement both orders are known and cleaned or
     adopted;
  3. doubt has one end per cause (ours, hand/both, or venue flat with every
     own order resolved, including after the provisional stop filled) and the
     entry hold always ends with it;
  4. nothing is booked while in doubt; when known it is booked once.
"""
from __future__ import annotations

import copy
import math
from typing import Any

NONE = "none"
SENDING = "sending"
RESTING = "resting"
REPLACING = "replacing"
FILLED = "filled"
CLOSING = "closing"
PHASES = (NONE, SENDING, RESTING, REPLACING, FILLED, CLOSING)

DEFAULT_RETRY_MS = 1_000.0
_EPS = 1e-9


def new_state() -> dict[str, Any]:
    return {
        "phase": NONE,
        "doubt": False,
        "resolution": None,
        "entry_cid": None,
        "direction": None,
        "side": None,
        "net": 0.0,
        "quantity": 0.0,
        "trigger": 0.0,
        "cid": None,
        "pending_cid": None,
        "last_cid": None,
        "retiring": [],
        "accepted": False,
        "pending_accepted": False,
        "primary_qty": 0.0,
        "primary_filled": 0.0,
        "pending_qty": 0.0,
        "pending_filled": 0.0,
        "fill_seen": False,
        "fill_qty": 0.0,
        "crossed": False,
        "crossed_logged": False,
        "price_blocked": False,
        "cancelling": False,
        "cancel_reason": None,
        "created_ms": None,
        "retry_at_ms": None,
        "lookups_down": False,
        "submit_requested": False,
        "submit_role": None,
        "submit_quantity": 0.0,
        "pending_requested": False,
        "booked": False,
        "own_orders_resolved": False,
    }


def _side_for(direction: str) -> str:
    return "SELL" if direction == "LONG" else "BUY"


def _direction_for_net(net: float) -> str:
    return "LONG" if net > 0 else "SHORT"


def _leaves(state: dict[str, Any], cid: str | None) -> float:
    if not cid:
        return 0.0
    if cid == state.get("cid"):
        return max(float(state.get("primary_qty") or 0.0)
                   - float(state.get("primary_filled") or 0.0), 0.0)
    if cid == state.get("pending_cid"):
        return max(float(state.get("pending_qty") or 0.0)
                   - float(state.get("pending_filled") or 0.0), 0.0)
    return 0.0


def _primary_covers(state: dict[str, Any]) -> bool:
    cid = state.get("cid")
    if not cid:
        return False
    side = state.get("side")
    # A stop protects when it is on the reducing side of the venue net.
    direction = state.get("direction")
    if direction == "LONG" and side != "SELL":
        return False
    if direction == "SHORT" and side != "BUY":
        return False
    leaves = _leaves(state, cid)
    return leaves + _EPS >= float(state.get("quantity") or 0.0)


def _needs_primary_replace(state: dict[str, Any]) -> bool:
    if float(state.get("quantity") or 0.0) <= _EPS:
        return False
    cid = state.get("cid")
    if not cid:
        return True
    return not _primary_covers(state)


def _cancel_actions(state: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for cid in [state.get("cid"), state.get("pending_cid"),
                *(state.get("retiring") or [])]:
        if cid and cid not in seen:
            seen.add(cid)
            out.append({"kind": "cancel", "cid": cid})
    return out


def _known_live(state: dict[str, Any]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for cid in [state.get("cid"), state.get("pending_cid"),
                *(state.get("retiring") or [])]:
        if cid and cid not in seen:
            seen.add(cid)
            out.append(cid)
    return out


def _clear_stop_fields(state: dict[str, Any]) -> None:
    state["cid"] = None
    state["pending_cid"] = None
    state["pending_requested"] = False
    state["accepted"] = False
    state["pending_accepted"] = False
    state["primary_qty"] = 0.0
    state["primary_filled"] = 0.0
    state["pending_qty"] = 0.0
    state["pending_filled"] = 0.0
    state["retiring"] = []
    state["submit_requested"] = False
    state["submit_role"] = None


def _visible(state: dict[str, Any] | None) -> bool:
    if not isinstance(state, dict):
        return False
    if state.get("phase") != NONE:
        return True
    return bool(state.get("fill_seen"))


def status(state: dict[str, Any] | None) -> dict[str, Any] | None:
    """Observability dict compatible with the live session snapshot."""
    if not isinstance(state, dict) or not _visible(state):
        return None
    qty = max(
        float(state.get("quantity") or 0.0),
        float(state.get("primary_qty") or 0.0),
        float(state.get("pending_qty") or 0.0),
        float(state.get("fill_qty") or 0.0),
    )
    return {
        "client_order_id": state.get("cid"),
        "pending_client_order_id": state.get("pending_cid"),
        "last_client_order_id": state.get("last_cid"),
        "side": state.get("side"),
        "direction": state.get("direction"),
        "quantity": qty,
        "trigger_price": state.get("trigger"),
        "accepted": bool(
            state.get("accepted") or state.get("pending_accepted")
        ),
        "fill_seen": bool(state.get("fill_seen")),
        "filled_qty": float(state.get("fill_qty") or 0.0),
        "crossed": bool(state.get("crossed")),
        "cancelling": bool(
            state.get("cancelling") or state.get("phase") == CLOSING
        ),
        "entry_client_order_id": state.get("entry_cid"),
        "since_ms": state.get("created_ms"),
    }


def visible(state: dict[str, Any] | None) -> bool:
    return _visible(state)


def is_cid(state: dict[str, Any] | None, cid: Any) -> bool:
    if not isinstance(state, dict) or not cid:
        return False
    text = str(getattr(cid, "value", cid))
    ids = {
        state.get("cid"), state.get("pending_cid"),
        state.get("last_cid"), *(state.get("retiring") or []),
    }
    return text in {str(x) for x in ids if x}


def price_passed(direction: Any, trigger: Any, price: Any) -> bool:
    try:
        trig = float(trigger)
        px = float(price)
        d = str(direction).upper()
    except (TypeError, ValueError):
        return False
    if not (math.isfinite(trig) and math.isfinite(px)) or trig <= 0 or px <= 0:
        return False
    if d == "LONG":
        return px <= trig
    if d == "SHORT":
        return px >= trig
    return False


def classify_venue_event(state: dict[str, Any], net: float) -> str:
    old = float(state.get("net") or 0.0)
    new = float(net)
    if abs(new) <= _EPS:
        return "venue_zero"
    if abs(old) <= _EPS:
        return "venue_grow"
    if old * new < 0:
        return "venue_turn"
    if abs(new) > abs(old) + _EPS:
        return "venue_grow"
    return "venue_shrink"


def _submit_action(state: dict[str, Any], role: str) -> dict[str, Any]:
    return {
        "kind": "submit",
        "role": role,
        "side": state.get("side"),
        "quantity": float(state.get("quantity") or 0.0),
        "trigger": float(state.get("trigger") or 0.0),
    }


def _begin_submit(state: dict[str, Any], role: str,
                  actions: list[dict[str, Any]]) -> None:
    state["submit_requested"] = True
    state["submit_role"] = role
    state["submit_quantity"] = float(state.get("quantity") or 0.0)
    actions.append(_submit_action(state, role))


def _resolve(
    state: dict[str, Any], outcome: str, *, book_once: bool,
    actions: list[dict[str, Any]],
) -> None:
    already = state.get("resolution") == outcome and not state.get("doubt")
    if not already:
        actions.append({
            "kind": "resolve", "outcome": outcome, "book_once": bool(book_once),
        })
    state["doubt"] = False
    state["resolution"] = outcome
    if book_once:
        state["booked"] = True


def _adopt_live(state: dict[str, Any],
                actions: list[dict[str, Any]]) -> bool:
    """Adopt one known live stop and cancel every other known order."""
    live = _known_live(state)
    if not live:
        return False
    # An order is a stop only from its acceptance.  Prefer the replacement
    # only when the venue already accepted it; otherwise keep the accepted
    # primary and let normal protection (S12) replace it with the current
    # trigger, quantity and side.  Both are known and the rest is cleaned up
    # below.
    adopted = None
    pending = state.get("pending_cid")
    if pending in live and state.get("pending_accepted"):
        adopted = pending
    elif state.get("cid") in live:
        adopted = state.get("cid")
    else:
        adopted = live[0]
    actions.append({
        "kind": "adopt",
        "cid": adopted,
        "quantity": float(state.get("quantity") or 0.0),
        "resize": bool(
            not _primary_covers(state) or adopted != state.get("cid")
        ),
    })
    for cid in live:
        if cid != adopted:
            actions.append({"kind": "cancel", "cid": cid})
    return True


def _close_all(state: dict[str, Any], reason: str,
               actions: list[dict[str, Any]]) -> None:
    state["phase"] = CLOSING
    state["cancelling"] = True
    state["cancel_reason"] = reason
    state["price_blocked"] = False
    state["pending_requested"] = False
    actions.extend(_cancel_actions(state))


def reduce(
    state: dict[str, Any] | None, event: str, **payload: Any,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Apply one event and return (new_state, actions)."""
    s = copy.deepcopy(state) if isinstance(state, dict) else new_state()
    actions: list[dict[str, Any]] = []
    now = float(payload.get("now_ms") or 0.0)
    spacing = float(payload.get("retry_spacing_ms") or DEFAULT_RETRY_MS)

    if event == "venue_net":
        event = classify_venue_event(s, float(payload.get("net") or 0.0))

    if event == "start":
        net = float(payload.get("net") or 0.0)
        s = new_state()
        if abs(net) > _EPS:
            actions.append({"kind": "refuse_start", "net": net})
        return s, actions

    if event == "death":
        return s, actions

    if event == "session_stop":
        actions.append({"kind": "leave"})
        return s, actions

    if event == "doubt_start":
        net = float(payload.get("net") or 0.0)
        direction = str(payload.get("direction") or "LONG").upper()
        s["doubt"] = True
        s["resolution"] = None
        s["entry_cid"] = payload.get("entry_cid")
        s["direction"] = direction
        s["side"] = _side_for(direction)
        s["net"] = net
        s["trigger"] = float(payload.get("trigger") or 0.0)
        s["created_ms"] = now
        s["quantity"] = abs(net) if abs(net) > _EPS else 0.0
        s["fill_seen"] = False
        s["fill_qty"] = 0.0
        s["booked"] = False
        s["own_orders_resolved"] = False
        s["lookups_down"] = bool(payload.get("lookups_down"))
        if abs(net) <= _EPS:
            s["phase"] = NONE
            return s, actions
        s["phase"] = SENDING
        delay = float(payload.get("initial_delay_ms") or 0.0)
        s["retry_at_ms"] = now + delay
        if delay <= 0.0 and not s.get("price_blocked"):
            _begin_submit(s, "initial", actions)
        return s, actions

    if event in ("venue_grow", "venue_shrink", "venue_turn", "venue_zero"):
        net = 0.0 if event == "venue_zero" else float(payload.get("net") or 0.0)
        if event == "venue_zero":
            net = 0.0
        s["net"] = net
        if payload.get("trigger") is not None:
            s["trigger"] = float(payload.get("trigger") or 0.0)
        if event == "venue_turn":
            sign = 1.0 if net > 0 else -1.0
            if abs(net) > _EPS:
                s["direction"] = _direction_for_net(net)
                s["side"] = _side_for(s["direction"])
        if abs(net) <= _EPS:
            s["quantity"] = 0.0
            if s.get("phase") in (SENDING, RESTING, REPLACING):
                _close_all(s, "venue_zero", actions)
            elif s.get("phase") == CLOSING:
                # already tearing down: never arm another stop while flat
                s["pending_requested"] = False
            return s, actions

        s["quantity"] = abs(net)
        phase = s.get("phase")
        if phase == NONE:
            if s.get("doubt") and not s.get("resolution"):
                s["phase"] = SENDING
                s["retry_at_ms"] = now
                if not s.get("price_blocked"):
                    _begin_submit(s, "initial", actions)
            return s, actions
        if phase == SENDING:
            if event == "venue_turn" and s.get("cid"):
                # The in-flight stop is on the old side: keep it as the old
                # one of a replacement pair and submit the new side.
                s["phase"] = REPLACING
                _begin_submit(s, "replacement", actions)
            return s, actions
        if phase == RESTING:
            if event == "venue_turn" or _needs_primary_replace(s):
                s["phase"] = REPLACING
                if not s.get("retiring"):
                    _begin_submit(s, "replacement", actions)
            return s, actions
        if phase == REPLACING:
            if event == "venue_turn":
                pending = s.get("pending_cid")
                if pending:
                    s.setdefault("retiring", []).append(pending)
                    s["pending_cid"] = None
                    s["pending_requested"] = False
                    actions.append({"kind": "cancel", "cid": pending})
                elif s.get("pending_requested"):
                    s["pending_requested"] = False
                    s["phase"] = RESTING
                    if not s.get("retiring"):
                        _begin_submit(s, "replacement", actions)
                elif not s.get("retiring"):
                    _begin_submit(s, "replacement", actions)
            return s, actions
        if phase == FILLED:
            s["phase"] = SENDING
            s["retry_at_ms"] = now
            if not s.get("price_blocked"):
                _begin_submit(s, "initial", actions)
            return s, actions
        if phase == CLOSING:
            return s, actions
        return s, actions

    if event == "stop_submitted":
        cid = payload.get("cid")
        role = payload.get("role") or s.get("submit_role") or "initial"
        qty = float(payload.get("quantity") or s.get("submit_quantity")
                    or s.get("quantity") or 0.0)
        if s.get("phase") not in (SENDING, REPLACING):
            if cid:
                actions.append({"kind": "cancel", "cid": cid})
            return s, actions
        if abs(float(s.get("net") or 0.0)) <= _EPS:
            if cid:
                actions.append({"kind": "cancel", "cid": cid})
            return s, actions
        if role == "replacement" or s.get("phase") == REPLACING:
            s["pending_cid"] = cid
            s["pending_qty"] = qty
            s["pending_filled"] = 0.0
            s["pending_accepted"] = False
            s["pending_requested"] = False
            s["phase"] = REPLACING
        else:
            s["cid"] = cid
            s["primary_qty"] = qty
            s["primary_filled"] = 0.0
            s["accepted"] = False
            s["submit_requested"] = False
            s["submit_role"] = None
            s["phase"] = SENDING
        return s, actions

    if event == "submit_failed":
        role = payload.get("role") or s.get("submit_role") or "initial"
        s["submit_requested"] = False
        s["submit_role"] = None
        s["pending_requested"] = False
        s["retry_at_ms"] = now + spacing
        if s.get("phase") == REPLACING:
            s["phase"] = RESTING if s.get("cid") else SENDING
        return s, actions

    if event == "stop_accepted":
        cid = payload.get("cid")
        phase = s.get("phase")
        if phase == SENDING:
            if cid != s.get("cid"):
                return s, actions
            s["accepted"] = True
            s["note_venue"] = True
            if _needs_primary_replace(s) and not s.get("retiring"):
                s["phase"] = REPLACING
                _begin_submit(s, "replacement", actions)
            else:
                s["phase"] = RESTING
            return s, actions
        if phase == REPLACING:
            if cid == s.get("pending_cid"):
                old = s.get("cid")
                new_qty = float(s.get("pending_qty") or 0.0)
                new_filled = float(s.get("pending_filled") or 0.0)
                s["cid"] = cid
                s["accepted"] = True
                s["primary_qty"] = new_qty
                s["primary_filled"] = new_filled
                s["pending_cid"] = None
                s["pending_qty"] = 0.0
                s["pending_filled"] = 0.0
                s["pending_accepted"] = False
                s["pending_requested"] = False
                if old and old != cid:
                    retiring = list(s.get("retiring") or [])
                    if old not in retiring:
                        retiring.append(old)
                    s["retiring"] = retiring
                    actions.append({"kind": "cancel", "cid": old})
                s["phase"] = RESTING
            return s, actions
        if phase in (FILLED, CLOSING):
            if cid:
                actions.append({"kind": "cancel", "cid": cid})
            return s, actions
        return s, actions

    if event == "stop_refused":
        cid = payload.get("cid")
        crossed = bool(payload.get("crossed"))
        phase = s.get("phase")
        if crossed:
            s["crossed"] = True
        if phase == SENDING and cid == s.get("cid"):
            s["last_cid"] = cid
            s["cid"] = None
            s["primary_qty"] = 0.0
            s["primary_filled"] = 0.0
            s["accepted"] = False
            s["retry_at_ms"] = now + spacing
            if crossed and not s.get("crossed_logged"):
                s["crossed_logged"] = True
                actions.append({"kind": "log_crossed", "cid": cid})
            return s, actions
        if phase == REPLACING and cid == s.get("pending_cid"):
            s["last_cid"] = cid
            s["pending_cid"] = None
            s["pending_qty"] = 0.0
            s["pending_filled"] = 0.0
            s["pending_accepted"] = False
            s["pending_requested"] = False
            s["retry_at_ms"] = now + spacing
            s["phase"] = RESTING if s.get("cid") else SENDING
            if crossed and not s.get("crossed_logged"):
                s["crossed_logged"] = True
                actions.append({"kind": "log_crossed", "cid": cid})
            return s, actions
        if phase == CLOSING:
            return s, actions
        return s, actions

    if event == "stop_filled":
        cid = payload.get("cid")
        qty = float(payload.get("qty") or 0.0)
        whole = bool(payload.get("whole"))
        phase = s.get("phase")
        if phase == FILLED:
            # Late/repeated report after the decisive fill: never count twice.
            return s, actions
        if qty > 0.0:
            s["fill_seen"] = True
            s["fill_qty"] = float(s.get("fill_qty") or 0.0) + qty
            mag = max(0.0, abs(float(s.get("net") or 0.0)) - qty)
            s["net"] = (1.0 if float(s.get("net") or 0.0) > 0 else -1.0) * mag
            s["quantity"] = mag
            if cid == s.get("cid"):
                s["primary_filled"] = float(s.get("primary_filled") or 0.0) + qty
            elif cid == s.get("pending_cid"):
                s["pending_filled"] = float(s.get("pending_filled") or 0.0) + qty
        mag = abs(float(s.get("net") or 0.0))
        if not whole:
            return s, actions
        was_pending = cid == s.get("pending_cid")
        was_primary = cid == s.get("cid")
        if cid not in (s.get("cid"), s.get("pending_cid")):
            # Fill of a retiring old order while the pair is live.
            retiring = [x for x in (s.get("retiring") or []) if x != cid]
            s["retiring"] = retiring
        if phase == CLOSING:
            if cid == s.get("cid"):
                s["cid"] = None
            if cid == s.get("pending_cid"):
                s["pending_cid"] = None
            s["retiring"] = [x for x in (s.get("retiring") or []) if x != cid]
            if not _known_live(s):
                s["phase"] = FILLED
                actions.append({"kind": "clear"})
            return s, actions
        if phase == REPLACING:
            if was_pending:
                s["pending_cid"] = None
                s["pending_qty"] = 0.0
                s["pending_filled"] = 0.0
                s["pending_accepted"] = False
                s["last_cid"] = cid
                if mag > _EPS:
                    # Old order still protects the remaining quantity.
                    if _primary_covers(s):
                        s["phase"] = RESTING
                    else:
                        s["phase"] = SENDING
                else:
                    # Net is flat: the old stop cannot stay alive.
                    old = s.get("cid")
                    if old:
                        actions.append({"kind": "cancel", "cid": old})
                    s["cid"] = None
                    s["primary_qty"] = 0.0
                    s["primary_filled"] = 0.0
                    s["phase"] = FILLED
                return s, actions
            if was_primary:
                s["last_cid"] = cid
                s["cid"] = None
                s["primary_qty"] = 0.0
                s["primary_filled"] = 0.0
                pending = s.get("pending_cid")
                if pending:
                    s["cid"] = pending
                    s["primary_qty"] = s.get("pending_qty") or 0.0
                    s["primary_filled"] = s.get("pending_filled") or 0.0
                    s["accepted"] = bool(s.get("pending_accepted"))
                    s["pending_cid"] = None
                    s["pending_qty"] = 0.0
                    s["pending_filled"] = 0.0
                    s["pending_accepted"] = False
                    if mag <= _EPS:
                        actions.append({"kind": "cancel", "cid": pending})
                        s["cid"] = None
                        s["phase"] = FILLED
                    elif s.get("accepted"):
                        s["phase"] = RESTING
                    else:
                        s["phase"] = SENDING
                elif mag <= _EPS:
                    s["phase"] = FILLED
                else:
                    s["phase"] = SENDING
                    _begin_submit(s, "initial", actions)
                return s, actions
        if was_pending:
            s["last_cid"] = cid
            s["pending_cid"] = None
            s["pending_qty"] = 0.0
            s["pending_filled"] = 0.0
            s["pending_accepted"] = False
            if mag <= _EPS:
                old = s.get("cid")
                if old:
                    actions.append({"kind": "cancel", "cid": old})
                s["cid"] = None
                s["primary_qty"] = 0.0
                s["primary_filled"] = 0.0
                s["phase"] = FILLED
            else:
                # Replacement did not cover the whole net; keep primary/retry.
                s["phase"] = RESTING if s.get("cid") else SENDING
            return s, actions
        if was_primary:
            s["last_cid"] = cid
            s["cid"] = None
            s["primary_qty"] = 0.0
            s["primary_filled"] = 0.0
            s["accepted"] = False
            if mag <= _EPS:
                others = _cancel_actions(s)
                s["phase"] = FILLED
                actions.extend(others)
            else:
                s["phase"] = SENDING
                s["retry_at_ms"] = now
                if not s.get("price_blocked"):
                    _begin_submit(s, "initial", actions)
            return s, actions
        return s, actions

    if event == "stop_cancelled":
        cid = payload.get("cid")
        phase = s.get("phase")
        if phase == CLOSING:
            if cid in (s.get("retiring") or []):
                s["retiring"] = [x for x in s["retiring"] if x != cid]
            if cid == s.get("cid"):
                s["cid"] = None
                s["primary_qty"] = 0.0
                s["primary_filled"] = 0.0
            if cid == s.get("pending_cid"):
                s["pending_cid"] = None
                s["pending_qty"] = 0.0
                s["pending_filled"] = 0.0
            s["last_cid"] = cid or s.get("last_cid")
            if not _known_live(s):
                s["cancelling"] = False
                resolution = s.get("resolution")
                if resolution in ("hand", "flat"):
                    s["phase"] = NONE
                    actions.append({"kind": "clear"})
                elif resolution in ("ours", "both"):
                    s["phase"] = NONE
                    actions.append({"kind": "clear"})
                elif s.get("doubt") and abs(float(s.get("net") or 0.0)) > _EPS \
                        and s.get("cancel_reason") != "venue_zero":
                    s["phase"] = SENDING
                    s["retry_at_ms"] = now
                    _begin_submit(s, "initial", actions)
                else:
                    s["phase"] = NONE
                    actions.append({"kind": "clear"})
            return s, actions
        if phase == REPLACING:
            if cid in (s.get("retiring") or []):
                s["retiring"] = [x for x in s["retiring"] if x != cid]
                if not s.get("pending_cid") and not s.get("pending_requested") \
                        and not s.get("retiring") and _needs_primary_replace(s):
                    s["phase"] = REPLACING
                    _begin_submit(s, "replacement", actions)
                    return s, actions
                if not s.get("pending_cid") and not s.get("retiring"):
                    s["phase"] = RESTING if s.get("cid") else SENDING
                return s, actions
            if cid == s.get("pending_cid"):
                s["last_cid"] = cid
                s["pending_cid"] = None
                s["pending_qty"] = 0.0
                s["pending_filled"] = 0.0
                s["pending_accepted"] = False
                s["pending_requested"] = False
                s["phase"] = RESTING if s.get("cid") else SENDING
                return s, actions
            if cid == s.get("cid"):
                s["last_cid"] = cid
                pending = s.get("pending_cid")
                if pending:
                    s["cid"] = pending
                    s["primary_qty"] = s.get("pending_qty") or 0.0
                    s["primary_filled"] = s.get("pending_filled") or 0.0
                    s["accepted"] = bool(s.get("pending_accepted"))
                    s["pending_cid"] = None
                    s["pending_qty"] = 0.0
                    s["pending_filled"] = 0.0
                    s["pending_accepted"] = False
                    s["phase"] = RESTING if s["accepted"] else SENDING
                else:
                    s["cid"] = None
                    s["primary_qty"] = 0.0
                    s["primary_filled"] = 0.0
                    s["accepted"] = False
                    s["phase"] = RESTING if s.get("cid") else SENDING
                return s, actions
            return s, actions
        if phase == SENDING and cid == s.get("cid"):
            s["last_cid"] = cid
            s["cid"] = None
            s["primary_qty"] = 0.0
            s["primary_filled"] = 0.0
            s["accepted"] = False
            if abs(float(s.get("net") or 0.0)) <= _EPS:
                s["phase"] = FILLED if s.get("fill_seen") else NONE
                if s["phase"] == NONE:
                    actions.append({"kind": "clear"})
            else:
                s["phase"] = SENDING
                s["retry_at_ms"] = now
            return s, actions
        if phase == RESTING and cid == s.get("cid"):
            s["last_cid"] = cid
            s["cid"] = None
            s["primary_qty"] = 0.0
            s["primary_filled"] = 0.0
            s["accepted"] = False
            if abs(float(s.get("net") or 0.0)) <= _EPS:
                s["phase"] = FILLED if s.get("fill_seen") else NONE
                if s["phase"] == NONE:
                    actions.append({"kind": "clear"})
            else:
                s["phase"] = SENDING
                s["retry_at_ms"] = now
            return s, actions
        if cid in (s.get("retiring") or []):
            s["retiring"] = [x for x in s["retiring"] if x != cid]
            if s.get("phase") == RESTING and not s.get("retiring") \
                    and _needs_primary_replace(s):
                s["phase"] = REPLACING
                _begin_submit(s, "replacement", actions)
        return s, actions

    if event == "stop_cancel_rejected":
        cid = payload.get("cid")
        if s.get("phase") == CLOSING and cid:
            actions.append({"kind": "cancel", "cid": cid})
        return s, actions

    if event == "price_crossed":
        s["price_blocked"] = True
        s["crossed"] = True
        if s.get("phase") == SENDING and not s.get("crossed_logged"):
            s["crossed_logged"] = True
            actions.append({"kind": "log_crossed"})
        s["retry_at_ms"] = now + spacing
        return s, actions

    if event == "price_safe":
        s["price_blocked"] = False
        return s, actions

    if event == "tick":
        if payload.get("price") is not None and s.get("phase") in (
            SENDING, RESTING, REPLACING,
        ):
            passed = price_passed(
                s.get("direction"), s.get("trigger"), payload.get("price"),
            )
            if passed:
                s["price_blocked"] = True
                s["crossed"] = True
                if s.get("phase") == SENDING and not s.get("crossed_logged"):
                    s["crossed_logged"] = True
                    actions.append({"kind": "log_crossed"})
                s["retry_at_ms"] = now + spacing
            else:
                s["price_blocked"] = False
        if abs(float(s.get("net") or 0.0)) <= _EPS:
            if s.get("phase") in (SENDING, RESTING, REPLACING) and s.get("cid") is None \
                    and s.get("pending_cid") is None:
                s["phase"] = NONE
            return s, actions
        phase = s.get("phase")
        if phase == SENDING:
            due = s.get("retry_at_ms")
            if s.get("cid") or s.get("submit_requested"):
                return s, actions
            if s.get("price_blocked"):
                return s, actions
            if due is not None and now < float(due) - _EPS:
                return s, actions
            _begin_submit(s, "initial", actions)
            return s, actions
        if phase == RESTING:
            if s.get("retiring"):
                return s, actions
            if _needs_primary_replace(s) and not s.get("price_blocked"):
                due = s.get("retry_at_ms")
                if due is not None and now < float(due) - _EPS:
                    return s, actions
                s["phase"] = REPLACING
                _begin_submit(s, "replacement", actions)
            return s, actions
        if phase == REPLACING:
            if s.get("pending_cid") or s.get("pending_requested") or s.get("retiring"):
                return s, actions
            if _needs_primary_replace(s) and not s.get("price_blocked"):
                _begin_submit(s, "replacement", actions)
            return s, actions
        if phase == FILLED:
            if abs(float(s.get("net") or 0.0)) > _EPS and not s.get("price_blocked"):
                s["phase"] = SENDING
                s["retry_at_ms"] = now
                _begin_submit(s, "initial", actions)
            return s, actions
        if phase == NONE:
            if s.get("doubt") and not s.get("resolution") and not s.get("price_blocked"):
                s["phase"] = SENDING
                s["retry_at_ms"] = now
                _begin_submit(s, "initial", actions)
            return s, actions
        return s, actions

    if event in ("proof_ours", "proof_hand", "proof_both", "proof_flat"):
        if "net" in payload and payload.get("net") is not None:
            net = float(payload.get("net") or 0.0)
            s["net"] = net
            s["quantity"] = abs(net)
        outcome = {
            "proof_ours": "ours",
            "proof_hand": "hand",
            "proof_both": "both",
            "proof_flat": "flat",
        }[event]
        if outcome in ("hand", "flat"):
            cancel = _cancel_actions(s)
            _resolve(s, outcome, book_once=False, actions=actions)
            if cancel:
                actions.extend(cancel)
                s["phase"] = CLOSING
                s["cancelling"] = True
                s["cancel_reason"] = outcome
            else:
                _clear_stop_fields(s)
                s["phase"] = NONE
            return s, actions
        # ours / both: keep one stop covering the net, clean the rest
        book = True if outcome == "both" else bool(s.get("fill_seen"))
        if abs(float(s.get("net") or 0.0)) <= _EPS:
            cancel = _cancel_actions(s)
            _resolve(s, outcome, book_once=book, actions=actions)
            if cancel:
                actions.extend(cancel)
                s["phase"] = CLOSING
                s["cancelling"] = True
                s["cancel_reason"] = outcome
            else:
                _clear_stop_fields(s)
                s["phase"] = NONE
            return s, actions
        if _known_live(s):
            # Ensure the target reflects the proved venue quantity.
            _resolve(s, outcome, book_once=book, actions=actions)
            _adopt_live(s, actions)
            _clear_stop_fields(s)
            s["phase"] = NONE
            s["cancelling"] = False
            s["price_blocked"] = False
            return s, actions
        _resolve(s, outcome, book_once=book, actions=actions)
        _clear_stop_fields(s)
        s["phase"] = NONE
        return s, actions

    if event == "own_entry_resolved_without_fills":
        s["own_orders_resolved"] = True
        if not s.get("doubt"):
            return s, actions
        net = float(s.get("net") or 0.0)
        outcome = "flat" if abs(net) <= _EPS else "hand"
        cancel = _cancel_actions(s)
        _resolve(s, outcome, book_once=False, actions=actions)
        if cancel:
            actions.extend(cancel)
            s["phase"] = CLOSING
            s["cancelling"] = True
            s["cancel_reason"] = outcome
        else:
            _clear_stop_fields(s)
            s["phase"] = NONE
        return s, actions

    if event == "lookups_down":
        s["lookups_down"] = True
        return s, actions

    if event == "lookups_back":
        s["lookups_down"] = False
        if s.get("doubt") or s.get("phase") != NONE:
            actions.append({"kind": "recheck"})
        return s, actions

    return s, actions
