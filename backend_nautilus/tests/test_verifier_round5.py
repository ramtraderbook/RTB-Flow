"""Fifth verifier round (target: backend_nautilus/tests/). S6, S12, S18: Nautilus' own periodic checks."""
import importlib.util
from pathlib import Path

import pytest

from backend_nautilus.signals.exit_manager import ExitSignal
from backend_nautilus.tests import _t9_live_venue_double as D

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


def _runner_config():
    path = Path(__file__).resolve().parents[2] / "scripts" / "run_live_nautilus.py"
    spec = importlib.util.spec_from_file_location("_r5_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module._intrabar_real_venue_exec_engine_config()


@pytest.fixture
def make(tmp_path, monkeypatch):
    config, engine = _runner_config(), D.LiveExecutionEngine
    monkeypatch.setattr(D, "LiveExecutionEngine", lambda **k: engine(config=config, **k))

    def build(direction, **k):
        D.EXQ.clear()
        s, v = D.make(tmp_path, direction, **k)
        v.sign, v.due, v.config = (1 if direction == "LONG" else -1), {"o": 10_000, "p": 10_000}, config
        return s, v
    return build


def _run(s, v, until, px=50_000.0, dt=100):
    """Ticks plus the node's open-order and position checks on exchange time."""
    def checks(_t):
        for key, secs, fn in (
            ("o", v.config.open_check_interval_secs, v.ee._check_orders_consistency),
            ("p", v.config.position_check_interval_secs, v.ee._check_positions_consistency),
        ):
            if secs and v.t >= v.due[key] + secs * 1000:
                v.due[key] = v.t
                v.loop.create_task(fn())
                for _ in range(6):
                    v.pump()
    D.run(s, v, v.t, until, px, dt, checks)


def _open(make, direction):
    s, v = make(direction)
    D.enter(s, v)
    _run(s, v, 12_000)
    return s, v


@DIRS
@pytest.mark.parametrize("event", ["stop", "close"])
def test_one_failed_position_query_does_not_break_the_next_exit(make, direction, event):  # W1
    s, v = _open(make, direction)
    query = v.query_futures_position_risk

    async def flaky(symbol=None, **k):
        if 40_000 <= v.t <= 42_000:
            raise D.err(-1021, "Timestamp for this request is outside of the recvWindow.")
        return await query(symbol)
    v.query_futures_position_risk = flaky
    _run(s, v, 45_000)
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos)
    if event == "stop":
        _run(s, v, 60_000, 50_000.0 - v.sign * 300)
    else:
        s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t)
        v.pump()
    _run(s, v, 100_000, v.px)
    assert v.pos == 0 and not D.problems(s, v)


@DIRS
def test_stop_filled_in_a_silent_stream_is_booked_after_reconnect(make, direction):  # W1
    s, v = _open(make, direction)
    v.drop = lambda m: True
    _run(s, v, 14_000, 50_000.0 - v.sign * 300)
    _run(s, v, 74_000)
    v.drop = None
    v.reconnect()
    _run(s, v, 100_000)
    assert not D.problems(s, v)


@DIRS
def test_stop_missing_at_the_venue_is_replaced(make, direction):  # W2
    s, v = _open(make, direction)
    next(o for o in v.o.values() if o.get("algo"))["live"] = False  # its report is lost
    _run(s, v, 80_000)
    assert v.stops() + 1e-9 >= abs(v.pos)


@DIRS
def test_late_slice_closed_by_its_stop_beside_a_position_frees_entries(make, direction):  # W3 / S18
    s, v = make(direction, entry=[(5, .06), (3200, .04)], cool=0.2)
    D.enter(s, v)
    _run(s, v, 1_500, dt=20)
    s._submit_native_exit(ExitSignal("max_hold_time", 50_000.0), 50_000.0, D.B + v.t)
    _run(s, v, 2_700, dt=20)
    v.entry_plan = [(5, .1)]
    s._last_signal_time.clear()
    s._bridge._adapter.set("ohlcv_close", 50_003.0)
    _run(s, v, 3_900, 50_100.0, 20)
    v.fail["close"] = lambda c: D.err(-1008, "overloaded") if v.t < 14_000 else None
    _run(s, v, 8_000, 50_100.0, 20)
    assert abs(v.pos) == pytest.approx(.14)
    _run(s, v, 20_000, 50_000.0 - v.sign * 400, 20)
    assert v.pos == 0 and not s._protection_owner().has_pending_corrective()
    assert all(row["status"] == "CLOSED" for row in s.native_trade_history)
