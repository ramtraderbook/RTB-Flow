"""T15: guards for the mutants that survived mut8.py (T13/T14 code)."""
from __future__ import annotations

import msgspec
import pytest

from backend_nautilus.live.data_pump import DataDelayMonitor
from backend_nautilus.tests import _t9_live_venue_double as D
from backend_nautilus.tests import test_verifier_round8 as R8

DIRS = pytest.mark.parametrize("direction", ["LONG", "SHORT"])


@DIRS
def test_anchor_is_not_refreshed_while_an_order_is_in_flight(tmp_path, direction):
    s, v = R8._open(tmp_path, direction, 12_000)
    reconciler = s._live_mass_status_reconciler
    before = reconciler.status()["anchor_ts"]
    assert before is not None
    target = R8._targets(v)[0]
    now_ms = D.B + v.t
    reconciler._note_activity(target["c"], now_ms, material=False)
    reconciler.request_read()
    R8._run(s, v, v.t + 800, 50_000.0)
    assert reconciler.status()["anchor_ts"] == before


@DIRS
def test_booked_fill_after_anchor_is_not_counted_as_unbooked(tmp_path, direction):
    s, v = R8._open(tmp_path, direction, 16_500)
    reconciler = s._live_mass_status_reconciler
    assert reconciler.status()["anchor_ts"] is not None
    target = R8._targets(v)[0]
    v.fill(target, 0.02)
    R8._run(s, v, v.t + 300, 50_000.0)
    value = v.loop.run_until_complete(
        reconciler._unbooked_venue_qty(float(D.B + v.t)),
    )
    assert value == pytest.approx(0.0, abs=1e-9), value


@DIRS
def test_anchor_is_cleared_after_a_position_repair(tmp_path, direction):
    s, v = R8._open(tmp_path, direction, 16_500)
    reconciler = s._live_mass_status_reconciler
    assert reconciler.status()["anchor_ts"] is not None
    sign = 1 if direction == "LONG" else -1
    side = "BUY" if direction == "LONG" else "SELL"
    v.trades.append((
        next(v.tid), int(v.t + 100),
        {"oid": 987_654_321, "S": side}, 0.01, v.px,
    ))
    v.pos = round(v.pos + sign * 0.01, 3)
    for _ in range(120):
        R8._run(s, v, v.t + 500, 50_000.0)
        if reconciler.status()["repairs"] >= 1:
            break
    assert reconciler.status()["repairs"] >= 1, reconciler.status()
    assert reconciler.status()["anchor_ts"] is None


@DIRS
def test_repair_attempts_are_spaced_at_least_twelve_seconds(tmp_path, direction):
    s, v = R8._open(tmp_path, direction, 12_000)
    query = v.query_futures_position_risk

    async def half(symbol=None, **_):
        return [msgspec.structs.replace(
            (await query(symbol))[0], positionAmt="%.3f" % (v.pos / 2),
        )]
    v.query_futures_position_risk = half
    emitter = s._live_mass_status_reconciler
    times = []
    seen = 0
    for _ in range(120):
        R8._run(s, v, v.t + 200, 50_000.0)
        failures = emitter.status()["repair_failures"]
        while seen < failures:
            seen += 1
            times.append(D.B + v.t)
        if len(times) >= 2:
            break
    assert len(times) >= 2, emitter.status()
    assert times[1] - times[0] >= 11_000.0, times


def test_deferred_entry_is_refused_while_the_data_delay_hold_is_active(tmp_path):
    from backend_nautilus.tests import test_intrabar_partial_entries as h

    strat, venue, _ = h._build(
        tmp_path, "t15_deferred_hold", entry_order="market",
        direction="LONG", live=True,
    )
    now = [100.0]
    mon = DataDelayMonitor(use_l2=False, now_fn=lambda: now[0])
    strat.__dict__["_live_data_delay_state"] = mon
    for _ in range(5):
        mon.record_ms("trade", 150.0)
    strat._bridge._adapter.set("ohlcv_close", 50_000.0)
    strat._last_quote_ts_ns = 0
    strat.on_trade_tick(h._trade_tick(1000, 50_000.0))
    assert strat._deferred_native_entry is not None
    assert not venue.tagged("RTB-LEG:entry")
    mon.record_ms("trade", 900.0)
    assert mon.entry_hold_active() is True
    strat.on_quote_tick(h._quote(1010, 50_000.0))
    assert not venue.tagged("RTB-LEG:entry")
    assert "data_delay" in strat.evaluation_result_metadata().get(
        "entries_refused_by_reason", {},
    )


def test_every_intrabar_live_lane_installs_the_data_pump():
    from pathlib import Path

    src = (Path(__file__).resolve().parents[2] / "scripts" / "run_live_nautilus.py").read_text(
        encoding="utf-8",
    )
    for marker, end_marker in (
        ("Building TradingNode for testnet execution", "Testnet-exec: skipping paper"),
        ("Building TradingNode for MAINNET execution", "Mainnet-exec: skipping paper"),
        ("Building TradingNode for paper", "Paper trading: skipping"),
    ):
        if marker not in src:
            continue
        start = src.index(marker)
        end = src.index(end_marker, start) if end_marker in src[start:] else start + 8000
        segment = src[start:end]
        assert "node.build()" in segment, marker
        assert "_install_intrabar_data_pump(node, log)" in segment, marker
