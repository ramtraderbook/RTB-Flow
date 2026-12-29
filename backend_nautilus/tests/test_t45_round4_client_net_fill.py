"""Run5 findings: net ALGO_UPDATE handling and fast fill learning."""
from __future__ import annotations

import json

import pytest

from backend_nautilus.live import position_net as PN
from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests.test_t45_bar_close_lost_fill import (
    _bar_close, _open_maker, _run, _schedule_dropped_frames,
    _wire_dropped_trade_lite,
)

RAW_NET_NEW = (
    b'{"e":"ALGO_UPDATE","T":1798474203729,"E":1798474203730,"o":{'
    b'"caid":"RTBNET-a324e1008a4842c4956b18a4","aid":1000000348496223,'
    b'"at":"CONDITIONAL","o":"STOP_MARKET","s":"BTCUSDT","S":"SELL",'
    b'"ps":"BOTH","f":"GTE_GTC","q":"0","X":"NEW","ai":"","tp":"48396.5",'
    b'"p":"0","V":"EXPIRE_MAKER","wt":"CONTRACT_PRICE","pm":"NONE",'
    b'"cp":true,"pP":false,"R":true,"tt":0,"gtd":0,"ia":false}}'
)


def test_net_algo_update_goes_to_position_net_and_never_errors(tmp_path, monkeypatch):
    s, v, watcher, fake = _bar_close(tmp_path, monkeypatch, entry=[(5, 0.1)])
    PN.install_position_net(s, v.client, v.loop)
    net = s._live_position_net
    seen = []
    monkeypatch.setattr(
        net, "on_algo_update",
        lambda order_data, ts_event=None: seen.append(
            (str(order_data.caid), str(getattr(order_data.X, "value", order_data.X)),
             str(order_data.ai)),
        ),
    )
    base = json.loads(RAW_NET_NEW.decode())
    for status, actual_id in (
        ("NEW", ""), ("CANCELED", ""), ("EXPIRED", ""), ("FINISHED", "123456"),
    ):
        raw = dict(base)
        order = dict(base["o"])
        order["X"] = status
        order["ai"] = actual_id
        if status == "FINISHED":
            order["aq"] = "0.0041"
            order["ap"] = "48512.8"
        raw["o"] = order
        v.client._handle_algo_update(json.dumps(raw).encode())
    assert [row[0] for row in seen] == ["RTBNET-a324e1008a4842c4956b18a4"] * 4
    assert [row[1] for row in seen] == ["NEW", "CANCELED", "EXPIRED", "FINISHED"]
    assert seen[-1][2] == "123456"
    # Without a PositionNet installed the net message is ignored, never parsed.
    v.client.rtb_position_net = None
    v.client._handle_algo_update(RAW_NET_NEW)


def _delayed_http(v, fn, delay_ms=250):
    async def slow(**kwargs):
        try:
            result = await fn(**kwargs)
        except Exception as exc:
            fut = v.loop.create_future()

            def fail(exc=exc, fut=fut):
                if not fut.done():
                    fut.set_exception(exc)
                v.pump()

            v.at(delay_ms, fail)
            return await fut
        fut = v.loop.create_future()

        def done(result=result, fut=fut):
            if not fut.done():
                fut.set_result(result)
            v.pump()

        v.at(delay_ms, done)
        return await fut

    return slow


def test_fill_mismatch_retries_order_now_and_books_stop_under_one_second(
    tmp_path, monkeypatch,
):
    s, v, watcher, fake = _bar_close(
        tmp_path, monkeypatch, entry=[(1_000, 0.05), (1_200, 0.05)],
    )
    for spec in s._strategies.values():
        spec.execution = ExecutionConfig(
            entry_order="limit", entry_offset_bps=1.0,
            entry_timeout_seconds=10,
        )
    watcher._deaf_proof_s = 60.0
    _wire_dropped_trade_lite(s, watcher)
    created = {}
    original_new_order = v.new_order

    async def tracking_new_order(**k):
        created["t"] = v.t
        return await original_new_order(**k)

    v.new_order = tracking_new_order
    v.drop = lambda m: m.get("e") == "ORDER_TRADE_UPDATE"
    _open_maker(s, v)
    v.run_to(v.t + 50)
    v.pump()
    entry = next(o for o in v.o.values() if not o["r"])
    base = created["t"]
    # Run5 sequence: two slices ~200 ms apart; notices arrive just after each.
    frames = _schedule_dropped_frames(
        v, entry,
        [(1_100, 0.05, 401), (1_200, 0.05, 402)],
        base, v.t,
    )
    v.query_order = _delayed_http(v, v.query_order, 250)
    v.query_user_trades = _delayed_http(v, v.query_user_trades, 250)
    _run(s, v, watcher, 3_500, dt=25)
    assert len(frames) == 2, frames
    stops = [t for t, k, _c in v.reqt if k == "stop"]
    assert stops, v.reqt
    gap_ms = min(stops) - frames[0]
    print("T45_FAST_FILL_GAP_MS", gap_ms)
    assert gap_ms < 1_000, (gap_ms, frames, v.reqt)
    assert v.pos == pytest.approx(0.1)
    assert s._native_open_trade is not None
    assert float(s._native_open_trade["entry_quantity"]) == pytest.approx(0.1)
    assert v.stops() > 0, v.reqt
