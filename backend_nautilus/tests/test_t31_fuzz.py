"""T31 — randomized live-double sessions with a lost, flapping or deaf stream.

``run_session(seed)`` is the generator of the acceptance fuzz (the driver under
results/ imports it); the seeds pinned below failed before their fix.
"""
from __future__ import annotations

import random
import shutil
import tempfile
from pathlib import Path

import pytest

import scripts.run_live_nautilus as runner
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_intrabar_partial_entries as H
from backend_nautilus.tests.test_t31_support import make_t31_session, watch_poll

DIRECTIONS = ("LONG", "SHORT")
MODES = ("down_forever", "down_while", "flapping", "deaf")


def _cash(v):
    return sum(
        (1 if o["S"] == "SELL" else -1) * q * px - q * px * .0005
        for _, _, o, q, px in v.trades
    )


def _booked(s):
    return sum(float(r.get("realized_pnl") or 0) for r in s.native_trade_history)


def _configure_exit(s, rng):
    for strategy in s._strategies.values():
        cfg = strategy.exit_config
        cfg.tp1_close_pct = rng.choice([0.0, 50.0, 100.0])
        cfg.trailing_enabled = rng.random() < 0.8
        cfg.trailing_type = "percentage"
        cfg.trailing_pct = rng.choice([0.05, 0.08, 0.12])
        cfg.trailing_activation_rr = 0.1
        cfg.context_invalidation = False
        cfg.max_hold_seconds = rng.choice([0, 2, 3, 4])


FAULTS = ("none", "late", "unknown_done", "unknown_lost", "unknown_late")


def _inject_faults(v, seed):
    """Late acceptance (within recvWindow) and unknown answers, one per role.

    Its own random stream, so that sessions without faults stay as they were.
    """
    rng = random.Random(seed * 7 + 1)
    plans = {
        role: (rng.choice(FAULTS), rng.choice([-1007, -1006]),
               rng.randint(0, 4_900), rng.choice([0, 0, 0, 1]))
        for role in ("entry", "stop", "close")
    }
    seen = dict.fromkeys(plans, 0)
    applied = []
    original = v.call
    v.client._rtb_clock_offset_ms = 0.0  # a session measures it on connect

    async def call(role, cid, perform):
        plan = plans.get(role)
        if plan is None:
            return await original(role, cid, perform)
        kind, code, delay, nth = plan
        index = seen[role]
        seen[role] += 1
        if index != nth or kind == "none":
            return await original(role, cid, perform)
        applied.append((role, kind, code, delay, v.t))

        def unknown():
            raise D.err(code, "unknown")

        if kind == "late":
            arrived = v.loop.create_future()
            v.at(delay, lambda: arrived.set_result(None))
            await arrived
            return await original(role, cid, perform)
        if kind == "unknown_done":
            def done():
                perform()
                unknown()
            return await original(role, cid, done)
        if kind == "unknown_late":
            def land():
                try:
                    perform()
                except Exception:
                    pass  # the venue refuses it on arrival
                v.pump()
            v.at(delay, land)
        return await original(role, cid, unknown)

    v.call = call
    return applied


def run_session(seed: int, faults: bool = False, sparse_events: bool = True) -> dict:
    rng = random.Random(seed)
    direction = DIRECTIONS[seed % 2]
    mode = MODES[seed % len(MODES)] if seed % 17 else rng.choice(MODES)
    tmp = Path(tempfile.mkdtemp(prefix=f"t31fuzz_{seed}_"))
    entry_plan = rng.choice([
        [(5, 0.05), (40, 0.05)],
        [(5, 0.04), (300, 0.06)],
        [(5, 0.1)],
        [(5, 0.06), (1500, 0.04)],
    ])
    eo = rng.choice(["limit_ioc", "limit_fok", "market"])
    try:
        s, v, watcher, fake = make_t31_session(
            tmp, direction, cool=0.5, eo=eo, entry=entry_plan,
            lat=rng.choice([20, 40]), ack=rng.choice([20, 40]),
        )
        _configure_exit(s, rng)
        applied = _inject_faults(v, seed) if faults else []
        for strategy in s._strategies.values():
            strategy.max_daily_trades = 20
        sign = 1 if direction == "LONG" else -1
        entry_t = rng.randint(12, 22) * 50
        stop_at = rng.randint(70, 180) * 50
        price_start = 50_000.0
        drift = sign * rng.choice([120.0, 220.0, 320.0])
        trail_delta = sign * rng.choice([120.0, 220.0])

        mode_params = {}
        if mode == "down_forever":
            mode_params["down_at"] = entry_t + rng.randint(600, 2200)
        elif mode == "down_while":
            down_at = entry_t + rng.randint(600, 1800)
            up_at = down_at + rng.randint(1500, 4500)
            mode_params.update(down_at=down_at, up_at=up_at)
        elif mode == "flapping":
            flap_period = rng.randint(1200, 3000)
            flap_down = rng.randint(300, 900)
            mode_params.update(period=flap_period, down=flap_down,
                               phase=rng.randint(0, flap_period))
        else:
            mode_params["deaf_at"] = entry_t + 5
            fake.stay_deaf = rng.random() < 0.35

        # T34: sparse events are a normal condition.  Nothing arrives for 3 to
        # 10 s before the entry, then the market speaks and falls quiet in turns,
        # while the clock timers and the watcher heartbeat keep running.
        sparse = random.Random(seed * 11 + 5)
        warm = sparse.randint(3_000, 10_000) // 50 * 50 if sparse_events else 0
        entry_t += warm
        stop_at += warm
        for key in ("down_at", "up_at", "deaf_at"):
            if key in mode_params:
                mode_params[key] += warm
        windows = []  # (start, end) without market data
        at = entry_t + sparse.randint(100, 1_000)
        while sparse_events and at < stop_at + 10_000:
            length = sparse.randint(200, 2_500)
            windows.append((at, at + length))
            at += length + sparse.randint(200, 2_000)

        state = {"entered": False, "stopped": False, "deaf_set": False,
                 "max_naked": 0, "naked": 0}

        def set_down():
            if fake.allow_connect():
                fake.allow_connect = lambda: False
            fake.close_stream(reason=mode)

        def apply_schedule(t):
            if mode == "down_while":
                if mode_params["down_at"] <= t < mode_params["up_at"]:
                    if fake.allow_connect():
                        set_down()
                elif t >= mode_params["up_at"]:
                    if not fake.allow_connect():
                        fake.allow_connect = lambda: True
            elif mode == "flapping":
                phase = (t + mode_params["phase"]) % mode_params["period"]
                should_down = phase < mode_params["down"]
                if should_down and fake.allow_connect():
                    set_down()
                elif not should_down and not fake.allow_connect():
                    fake.allow_connect = lambda: True
            elif mode == "down_forever":
                if t >= mode_params["down_at"] and fake.allow_connect():
                    set_down()
            elif mode == "deaf":
                if t >= mode_params["deaf_at"] and not state["deaf_set"]:
                    state["deaf_set"] = True
                    fake.deliver_events = False

        t = 0
        dt = 50
        max_end = stop_at + 10_000
        while t < max_end:
            t += dt
            apply_schedule(t)
            if not state["entered"] and t >= entry_t:
                state["entered"] = True
                s._last_signal_time.clear()
                s._bridge._adapter.set("ohlcv_close", price_start)
                D.tick(s, v, t, price_start)
                s._bridge._adapter.set("ohlcv_close", price_start + sign * 3.0)
                t = max(t + 1, int(v.t) + 1)
                v.run_to(t)
                s.on_trade_tick(H._trade_tick(t, price_start))
                v.pump()
                s.on_quote_tick(H._quote(t, price_start))
                v.pump()
            elif not state["stopped"] and (
                (sparse_events and t < entry_t) or any(a <= t < b for a, b in windows)
            ):
                v.run_to(t)
                v.pump()
                s._live_status_poll_now()
            elif not state["stopped"]:
                cycle = ((t - entry_t) / 1000.0) % 4.0
                if cycle < 1.5:
                    px = price_start + drift * (cycle / 1.5)
                elif cycle < 2.2:
                    peak = price_start + drift
                    px = peak - trail_delta * ((cycle - 1.5) / 0.7)
                else:
                    px = price_start + sign * 10.0
                D.tick(s, v, t, round(px, 1))
            else:
                v.run_to(t)
                v.pump()
            watch_poll(v, watcher)
            if not state["stopped"] and t >= stop_at:
                state["stopped"] = True
                s.stop()
                v.pump()
            if abs(v.pos) > 1e-9 and (
                v.stops() + v.closes() + 1e-9 < abs(v.pos)
            ):
                state["naked"] += dt
                state["max_naked"] = max(state["max_naked"], state["naked"])
            else:
                state["naked"] = 0

        log = type("L", (), {
            "critical": lambda *a: None, "info": lambda *a: None,
            "warning": lambda *a: None,
        })()
        if state["stopped"]:
            runner._wait_for_shutdown_close_booking(s, log, wait_s=0.05)
        end_no_stop = (
            abs(v.pos) > 1e-9
            and v.stops() + v.closes() + 1e-9 < abs(v.pos)
        )
        venue_cash = _cash(v)
        booked = _booked(s)
        net_ok = abs(v.pos) <= 1e-9
        result_diff = False
        result_detail = ""
        if net_ok:
            if abs(booked - venue_cash) > 0.05:
                result_diff = True
                result_detail = f"booked={booked:.4f} venue={venue_cash:.4f}"
            elif abs(s._native_current_equity - (100000.0 + venue_cash)) > 0.1:
                result_diff = True
                result_detail = (
                    f"equity={s._native_current_equity:.4f} "
                    f"venue={100000.0 + venue_cash:.4f}"
                )
        problems = D.problems(s, v)
        if problems and not result_diff and not end_no_stop:
            result_diff = True
            result_detail = ",".join(problems)
        return {
            "seed": seed,
            "direction": direction,
            "mode": mode,
            "eo": eo,
            "entry_plan": entry_plan,
            "entries_sent": int(v.req.get("entry", 0)),
            "entry_while_down": [
                # A delayed request reaches the venue later than its decision.
                (at, cid) for at, cid in v.entry_while_down
                if not any(
                    f[0] == "entry" and f[1] in ("late", "unknown_late")
                    and f[4] <= at <= f[4] + f[3] + 100 for f in applied
                )
            ],
            "naked_at_end": bool(end_no_stop),
            "venue_pos_at_end": v.pos,
            "result_diff": bool(result_diff),
            "result_detail": result_detail,
            "max_without_stop_ms": state["max_naked"],
            "watcher": watcher.status(),
            "watcher_reconnects": watcher.status()["reconnects"],
            "venue_cash": venue_cash,
            "booked": booked,
            "problems": problems,
            "faults": applied,
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.mark.parametrize("seed", range(26_000_000, 26_000_012))
def test_late_and_unknown_answers(seed):
    row = run_session(seed, faults=True)
    assert not row["naked_at_end"] and not row["entry_while_down"]
    assert not row["result_diff"], (row["result_detail"], row["faults"])


@pytest.mark.parametrize("seed,longest_ms", [
    (22000003, 1500),  # flat at shutdown left an own stop alive
    (22000017, 1500),  # a late slice booked after on_stop was missing from the result
    (22000264, 2750),  # unresolved owner at shutdown; own close lost with the stream down
])
def test_pinned_seed(seed, longest_ms):
    # These pins reproduce old defects with their original, steady timing.
    row = run_session(seed, sparse_events=False)
    assert not row["naked_at_end"] and not row["entry_while_down"]
    assert not row["result_diff"], row["result_detail"]
    assert row["max_without_stop_ms"] <= longest_ms
