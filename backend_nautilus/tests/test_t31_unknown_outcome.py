"""T31/S25: a stop, target or close of unknown outcome is never a proved refusal."""
import pytest
from nautilus_trader.model.identifiers import ClientOrderId

from backend_nautilus.tests import _t9_live_venue_double as D, test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("side", ["LONG", "SHORT"])
CODES = pytest.mark.parametrize("code", [-1007, -1006])
REPORTS = pytest.mark.parametrize("reports", ["delivered", "lost"])


def _make(tmp_path, side, monkeypatch, lane="intrabar", **kw):
    if lane == "bar_close":
        build = D.H._build
        monkeypatch.setattr(D.H, "_build", lambda *a, **k: build(*a, **{**k, "mode": lane}))
    eo = "market" if lane == "bar_close" else "limit_fok"
    return R8._make(tmp_path, side, cool=10**7, eo=eo, entry=[(5, .1)], **kw)


def _enter(s, v, lane):
    if lane == "intrabar":
        D.enter(s, v)
        return
    D.tick(s, v, 1_000, 50_000.0)
    s._bridge._adapter.set("ohlcv_close", 50_000.0)
    s._evaluate(float(D.B + v.t))
    v.pump()


def _run(s, v, ms, px=None):
    """Advance, checking the venue never goes through flat; longest naked time."""
    sign = None
    naked = since = 0
    end = v.t + ms
    while v.t < end:
        D.run(s, v, v.t, v.t + 50, px or v.px, 50)
        if v.pos:
            sign = sign or (v.pos > 0)
            assert (v.pos > 0) == sign, v.hist
        if abs(v.pos) > v.stops() + 1e-9:
            since += 50
            naked = max(naked, since)
        else:
            since = 0
    return naked


def _first(v, kind, code, delivered):
    """The first request of `kind` is answered unknown, executed or not."""
    seen = []

    def once(cid):
        if seen:
            return None
        seen.append(str(cid))
        return D.err(code, "unknown")

    v.fail[kind + (":after" if delivered else "")] = once
    return seen


def _lose(v, seen):
    v.drop = lambda m: m.get("o", {}).get("c", m.get("o", {}).get("caid")) in seen


def _settled(s, v, side):
    assert abs(v.pos) == pytest.approx(.1), v.reqt
    assert float(v.pf.net_position(v.inst.id)) == pytest.approx(v.pos)
    assert v.stops() == pytest.approx(.1), v.reqt
    assert s._current_position is not None


@DIRS
@CODES
@REPORTS
@pytest.mark.parametrize("delivered", [True, False])
@pytest.mark.parametrize("role", ["stop", "target"])
def test_protective_order_answered_unknown(tmp_path, monkeypatch, side, code, reports, delivered, role):
    s, v = _make(tmp_path, side, monkeypatch)
    seen = _first(v, role, code, delivered)
    if reports == "lost":
        _lose(v, seen)
    _enter(s, v, "intrabar")
    naked = _run(s, v, 20_000)
    assert seen
    _settled(s, v, side)
    assert naked <= 3_000, (naked, v.reqt)
    order = v.cache.order(ClientOrderId(seen[0]))
    assert order.status.name != "REJECTED"
    if role == "stop":
        # Executed stop: found by the read. Lost one: exactly one substitute.
        assert v.req["stop"] == (1 if delivered else 2), v.reqt


@DIRS
@CODES
@REPORTS
@pytest.mark.parametrize("delivered", [True, False])
@pytest.mark.parametrize("lane", ["intrabar", "bar_close"])
def test_close_answered_unknown(tmp_path, monkeypatch, side, code, reports, delivered, lane):
    s, v = _make(tmp_path, side, monkeypatch, lane)
    _enter(s, v, lane)
    _run(s, v, 2_000)
    seen = _first(v, "close", code, delivered)
    if reports == "lost":
        _lose(v, seen)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    v.pump()
    naked = _run(s, v, 20_000)
    assert seen
    assert v.pos == 0, v.reqt
    assert v.req["close"] == (1 if delivered else 2), v.reqt
    assert [r["status"] for r in s.native_trade_history] == ["CLOSED"]
    assert v.stops() == 0
    if lane == "intrabar":
        assert naked <= 3_000, (naked, v.reqt)


def _delay_first(v, kind, ms):
    original, ids = v.call, []

    async def call(role, cid, perform):
        if role == kind and not ids:
            ids.append(str(cid))
            fut = v.loop.create_future()
            v.at(ms, lambda: fut.set_result(None))
            await fut
        return await original(role, cid, perform)

    v.call = call
    return ids


@DIRS
@REPORTS
@pytest.mark.parametrize("delay", [1_700, 3_000, 4_900])
def test_doubtful_stop_that_arrives_late_leaves_one_stop(tmp_path, monkeypatch, side, reports, delay):
    s, v = _make(tmp_path, side, monkeypatch)
    ids = _delay_first(v, "stop", delay)
    if reports == "lost":
        _lose(v, ids)
    _enter(s, v, "intrabar")
    naked = _run(s, v, 20_000)
    _settled(s, v, side)
    assert naked <= 3_000, (naked, v.reqt)


@DIRS
@REPORTS
def test_doubtful_stop_that_fires_leaves_nothing_behind(tmp_path, monkeypatch, side, reports):
    s, v = _make(tmp_path, side, monkeypatch)
    ids = _delay_first(v, "stop", 3_000)
    v.fail["cancel_stop"] = D.err(-1008, "busy")  # the extra stop stays alive
    if reports == "lost":
        _lose(v, ids)
    _enter(s, v, "intrabar")
    _run(s, v, 5_000)
    assert v.stops() == pytest.approx(.2), v.reqt
    # Only the late first stop fills: the substitute is made unreachable.
    for o in v.o.values():
        if o.get("algo") and o["c"] != ids[0]:
            o["sp"] = 1.0 if side == "LONG" else 10**9
    trigger = v.o[ids[0]]["sp"]
    px = trigger - 1 if side == "LONG" else trigger + 1
    del v.fail["cancel_stop"]
    v.price(px)
    _run(s, v, 12_000, px)
    assert v.pos == 0, v.reqt
    assert v.stops() == 0, [o for o in v.o.values() if o["live"]]
    assert float(v.pf.net_position(v.inst.id)) == 0
    assert [r["status"] for r in s.native_trade_history] == ["CLOSED"]


@DIRS
@pytest.mark.parametrize("lane", ["intrabar", "bar_close"])
def test_close_that_arrives_after_its_substitute_cannot_reverse(tmp_path, monkeypatch, side, lane):
    s, v = _make(tmp_path, side, monkeypatch, lane)
    _enter(s, v, lane)
    _run(s, v, 2_000)
    _delay_first(v, "close", 4_900)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    v.pump()
    _run(s, v, 20_000)
    assert v.pos == 0 and v.req["close"] == 2, v.reqt
    assert float(v.pf.net_position(v.inst.id)) == 0
    assert [r["status"] for r in s.native_trade_history] == ["CLOSED"]
    assert v.stops() == 0


@DIRS
def test_normal_session_asks_and_sends_nothing_extra(tmp_path, monkeypatch, side):
    s, v = _make(tmp_path, side, monkeypatch)
    queries = []
    for name in ("query_order", "query_algo_order"):
        real = getattr(v, name)

        async def counted(*a, _real=real, **k):
            queries.append(k)
            return await _real(*a, **k)

        setattr(v, name, counted)
    _enter(s, v, "intrabar")
    _run(s, v, 6_000)
    _settled(s, v, side)
    assert not queries
    assert v.req["stop"] == 1 and v.req["entry"] == 1
    assert not s._protection_owner().doubted_ids


def _live_targets(v):
    return sorted(o["q"] for o in v.o.values() if o["live"] and o["k"] == "LIMIT")


@DIRS
@CODES
def test_target_that_was_never_placed_is_back_after_its_final_absence(tmp_path, monkeypatch, side, code):
    s, v = _make(tmp_path, side, monkeypatch)
    v.client._rtb_clock_offset_ms = 0.0
    _first(v, "target", code, False)
    _enter(s, v, "intrabar")
    _run(s, v, 20_000)
    assert _live_targets(v) == [.05, .05], v.reqt
    assert v.req["target"] == 3


@DIRS
@pytest.mark.parametrize("delivered", [True, False])
@pytest.mark.parametrize("role", ["stop", "target"])
def test_nothing_is_left_on_a_flat_account(tmp_path, monkeypatch, side, delivered, role):
    s, v = _make(tmp_path, side, monkeypatch)
    _first(v, role, -1007, delivered)
    _enter(s, v, "intrabar")
    _run(s, v, 4_000)
    s._submit_native_exit(D.ExitSignal("max_hold_time", v.px), v.px, D.B + v.t)
    v.pump()
    _run(s, v, 20_000)
    assert v.pos == 0
    assert not [o for o in v.o.values() if o["live"]], v.reqt
