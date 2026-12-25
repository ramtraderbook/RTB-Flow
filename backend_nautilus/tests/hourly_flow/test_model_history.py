"""Model history files, virtual trade derivation and read-only endpoints (display only)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

HOUR_MS = 3_600_000
NOW_MS = int(datetime(2026, 12, 25, 15, 30, tzinfo=timezone.utc).timestamp() * 1000)


def _ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)


def _history_record(hour_ts: str, *, source="recalculated", score=50.0, **overrides):
    base = {
        "approved_for_trading": True,  # service must force false
        "hour_ts": hour_ts,
        "source": source,
        "generated_at": "2026-12-25T15:12:00Z",
        "score_status": "ok",
        "reason": [],
        "score_percentile": score,
        "label": "neutral",
        "price_close": 50000.0,
        "price_high": 50100.0,
        "price_low": 49900.0,
        "forecasts": {"8h": 0.1, "24h": 0.2, "72h": -0.3},
        "contributions_ridge": {
            "order_flow": 0.1, "order_book": -0.2, "positioning": 0.3,
            "price_volatility": 0.0, "levels": 0.05,
        },
        "decision_ts": "2026-12-25T12:00:00Z",
        "execution_ts": "2026-12-25T12:05:00Z",
        "decision_score_percentile": 61.0,
        "decision_status": "applied",
        "target_exposure": 0.02,
        "previous_exposure": 0.02,
        "rules": {"long": 1, "short": 0, "flat": 11},
        "decision_model_month": "2026-12",
        "model_month": "2026-12",
        "inputs": {
            "large_trade_delta_btc": -10.0, "small_trade_delta_btc": -2.0,
            "delta_ratio_24h": -0.1, "dom_imbalance_1pct": 0.01,
            "dom_imbalance_2pct": -0.02, "open_interest": 90000.0,
            "funding_bps": 0.0, "top_trader_ratio": 1.5, "global_ratio": 1.8,
            "prior_day_vpoc": 49500.0, "prior_day_vpoc_distance_pct": 1.01,
        },
    }
    base.update(overrides)
    return base


def _write_lines(path: Path, items) -> None:
    lines = []
    for item in items:
        lines.append(item if isinstance(item, str) else json.dumps(item))
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_history_loader_filters_hours_skips_corrupt_and_forces_approval_false(tmp_path):
    from backend_nautilus.hourly_flow.model_history import load_model_history

    path = tmp_path / "model_history.jsonl"
    items = [
        _history_record("2026-12-25T12:00:00Z", score=40.0),
        "{not json",
        _history_record("2026-12-25T13:00:00Z", source="live", score=55.0),
        _history_record("2026-12-25T14:00:00Z", score=60.0),
        _history_record("2026-12-25T15:00:00Z", source="live", score=65.0),
    ]
    _write_lines(path, items)
    out = load_model_history(path, NOW_MS, hours=3)
    assert out["status"] == "ok"
    assert out["approved_for_trading"] is False
    assert out["skipped_lines"] == 1
    assert [h["hour_ts"] for h in out["hours"]] == [
        "2026-12-25T13:00:00Z", "2026-12-25T14:00:00Z", "2026-12-25T15:00:00Z",
    ]
    assert all(h["approved_for_trading"] is False for h in out["hours"])
    assert out["hours"][0]["source"] == "live"
    assert out["hours"][1]["score_percentile"] == pytest.approx(60.0)
    assert out["hours"][1]["inputs"]["large_trade_delta_btc"] == pytest.approx(-10.0)
    assert out["latest_hour_ts"] == "2026-12-25T15:00:00Z"


def test_history_loader_absent_empty_all_corrupt_and_stale(tmp_path):
    from backend_nautilus.hourly_flow.model_history import load_model_history

    absent = load_model_history(tmp_path / "missing.jsonl", NOW_MS, hours=168)
    assert absent["status"] == "not_available"
    assert absent["reason"] == "history_file_absent"
    assert absent["approved_for_trading"] is False
    assert absent["hours"] == []

    empty_path = tmp_path / "empty.jsonl"
    empty_path.write_text("", encoding="utf-8")
    empty = load_model_history(empty_path, NOW_MS, hours=168)
    assert empty["status"] == "not_available"
    assert empty["hours"] == []

    bad_path = tmp_path / "bad.jsonl"
    bad_path.write_text('{"hour_ts": "2026-\nnot json\n', encoding="utf-8")
    broken = load_model_history(bad_path, NOW_MS, hours=168)
    assert broken["status"] == "error"
    assert broken["hours"] == []
    assert broken["approved_for_trading"] is False

    stale_path = tmp_path / "stale.jsonl"
    _write_lines(stale_path, [_history_record("2026-12-25T12:00:00Z", score=42.0)])
    stale = load_model_history(stale_path, NOW_MS, hours=168)
    assert stale["status"] == "stale"
    assert stale["reason"] == "latest_hour_stale"
    assert len(stale["hours"]) == 1
    assert stale["hours"][0]["score_percentile"] == pytest.approx(42.0)
    assert stale["approved_for_trading"] is False

    with pytest.raises(ValueError):
        load_model_history(stale_path, NOW_MS, hours=0)
    with pytest.raises(ValueError):
        load_model_history(stale_path, NOW_MS, hours=1441)


def _position(decision_ts, execution_ts, price, before, after, *, funding_bps=0.0,
              rules=None, pct=50.0):
    return {
        "approved_for_trading": False,
        "virtual": True,
        "decision_ts": decision_ts,
        "execution_ts": execution_ts,
        "execution_price": price,
        "exposure_before": before,
        "exposure_after": after,
        "rules": rules or {"long": 0, "short": 0, "flat": 12},
        "decision_score_percentile": pct,
        "decision_status": "applied",
        "model_month": "2026-12",
        "funding_bps": funding_bps,
    }


def test_virtual_trade_open_entry_add_reduce_costs_and_funding():
    from backend_nautilus.hourly_flow.model_history import virtual_trades

    positions = [
        _position("2026-12-25T00:00:00Z", "2026-12-25T00:05:00Z", 100.0, 0.0, 0.5, funding_bps=10.0),
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", 110.0, 0.5, 0.8, funding_bps=0.0),
        _position("2026-12-25T08:00:00Z", "2026-12-25T08:05:00Z", 120.0, 0.8, 0.4, funding_bps=0.0),
    ]
    out = virtual_trades(positions, current_price=130.0, current_ts="2026-12-25T12:00:00Z")
    assert out["closed"] == []
    assert len(out["open"]) == 1
    trade = out["open"][0]
    assert trade["virtual"] is True
    assert trade["side"] == "long"
    assert trade["status"] == "open"
    assert trade["entry_ts"] == "2026-12-25T00:05:00Z"
    assert trade["entry_price"] == pytest.approx(100.0)
    assert trade["average_entry"] == pytest.approx((100.0 * 0.5 + 110.0 * 0.3) / 0.8)
    assert len(trade["additions"]) == 1
    add = trade["additions"][0]
    assert add["ts"] == "2026-12-25T04:05:00Z"
    assert add["price"] == pytest.approx(110.0)
    assert add["added"] == pytest.approx(0.3)
    assert trade["exposure"] == pytest.approx(0.4)
    # gross: 0.5*(110/100-1) + 0.8*(120/110-1) + 0.4*(130/120-1) (percent)
    gross = (0.5 * (110 / 100 - 1) + 0.8 * (120 / 110 - 1) + 0.4 * (130 / 120 - 1)) * 100
    costs = 6.5 * (0.5 + 0.3 + 0.4) / 100
    funding = 0.5 * 10.0 / 100
    assert trade["gross_percent"] == pytest.approx(gross)
    assert trade["costs_percent"] == pytest.approx(costs)
    assert trade["funding_percent"] == pytest.approx(funding)
    assert trade["unrealized_percent_of_capital"] == pytest.approx(gross - costs - funding)
    assert trade["result_percent_of_capital"] is None
    assert trade["close_ts"] is None and trade["close_price"] is None


def test_virtual_trade_flip_and_close_realized_result():
    from backend_nautilus.hourly_flow.model_history import virtual_trades

    positions = [
        _position("2026-12-25T00:00:00Z", "2026-12-25T00:05:00Z", 100.0, 0.0, 0.5, funding_bps=10.0),
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", 110.0, 0.5, 0.8, funding_bps=0.0),
        _position("2026-12-25T08:00:00Z", "2026-12-25T08:05:00Z", 120.0, 0.8, 0.4, funding_bps=0.0),
        _position("2026-12-25T12:00:00Z", "2026-12-25T12:05:00Z", 115.0, 0.4, -0.3, funding_bps=10.0),
        _position("2026-12-25T16:00:00Z", "2026-12-25T16:05:00Z", 110.0, -0.3, 0.0, funding_bps=0.0),
    ]
    out = virtual_trades(positions, current_price=110.0, current_ts="2026-12-25T16:30:00Z")
    assert out["open"] == []
    assert len(out["closed"]) == 2
    long_trade, short_trade = out["closed"]
    assert long_trade["side"] == "long"
    gross_long = (0.5 * (110 / 100 - 1) + 0.8 * (120 / 110 - 1)
                  + 0.4 * (115 / 120 - 1)) * 100
    costs_long = 6.5 * (0.5 + 0.3 + 0.4 + 0.4) / 100
    funding_long = 0.5 * 10.0 / 100
    assert long_trade["gross_percent"] == pytest.approx(gross_long)
    assert long_trade["costs_percent"] == pytest.approx(costs_long)
    assert long_trade["funding_percent"] == pytest.approx(funding_long)
    assert long_trade["result_percent_of_capital"] == pytest.approx(
        gross_long - costs_long - funding_long)
    assert long_trade["unrealized_percent_of_capital"] is None
    assert long_trade["close_ts"] == "2026-12-25T12:05:00Z"
    assert long_trade["close_price"] == pytest.approx(115.0)
    assert long_trade["average_entry"] == pytest.approx((100.0 * 0.5 + 110.0 * 0.3) / 0.8)

    assert short_trade["side"] == "short"
    gross_short = (-0.3 * (110 / 115 - 1)) * 100
    costs_short = 6.5 * (0.3 + 0.3) / 100
    funding_short = (-0.3) * 10.0 / 100
    assert short_trade["result_percent_of_capital"] == pytest.approx(
        gross_short - costs_short - funding_short)
    assert short_trade["entry_price"] == pytest.approx(115.0)
    assert short_trade["close_price"] == pytest.approx(110.0)


def _make_service(tmp_path: Path, *, with_files=True):
    from backend_nautilus.hourly_flow.service import HourlyFlowService, create_app

    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    score_file = data_root / "results" / "multi_signal" / "live" / "score.json"
    score_file.parent.mkdir(parents=True, exist_ok=True)
    svc = HourlyFlowService(
        data_root, state_root, clock=lambda: NOW_MS, rebuild_hours=0,
        positioning_enabled=False, background_rebuild=False,
    )
    return svc, create_app(svc), data_root / "results" / "multi_signal" / "live"


def test_api_model_history_and_trades_endpoints_bounds_absent_corrupt_stale(tmp_path):
    svc, app, live_dir = _make_service(tmp_path)
    client = TestClient(app)

    absent_h = client.get("/api/hourly-flow/model-history?hours=168")
    assert absent_h.status_code == 200
    assert absent_h.json()["status"] == "not_available"
    assert absent_h.json()["approved_for_trading"] is False
    absent_t = client.get("/api/hourly-flow/model-trades")
    assert absent_t.status_code == 200
    body = absent_t.json()
    assert body["status"] == "not_available"
    assert body["virtual"] is True
    assert body["approved_for_trading"] is False
    assert body["open"] == [] and body["closed"] == []

    # bounds: 1..1440 only, default 168, GET only
    assert client.get("/api/hourly-flow/model-history?hours=0").status_code == 422
    assert client.get("/api/hourly-flow/model-history?hours=1441").status_code == 422
    assert client.get("/api/hourly-flow/model-history").status_code == 200
    assert client.post("/api/hourly-flow/model-history").status_code == 405
    assert client.post("/api/hourly-flow/model-trades").status_code == 405
    assert client.get("/api/hourly-flow/model-history?hours=1").status_code == 200
    assert client.get("/api/hourly-flow/model-history?hours=1440").status_code == 200

    history_path = live_dir / "model_history.jsonl"
    positions_path = live_dir / "model_positions.jsonl"
    _write_lines(history_path, [
        _history_record("2026-12-25T13:00:00Z", score=50.0),
        "corrupt line",
        _history_record("2026-12-25T14:00:00Z", score=60.0),
        _history_record("2026-12-25T15:00:00Z", source="live", score=70.0),
    ])
    _write_lines(positions_path, [
        _position("2026-12-25T12:00:00Z", "2026-12-25T12:05:00Z", 100.0, 0.0, 0.5, funding_bps=10.0),
        _position("2026-12-25T14:00:00Z", "2026-12-25T14:05:00Z", 110.0, 0.5, 0.8, funding_bps=0.0),
        _position("2026-12-25T15:00:00Z", "2026-12-25T15:05:00Z", 120.0, 0.8, 0.4, funding_bps=0.0),
        "{broken",
    ])
    hist = client.get("/api/hourly-flow/model-history?hours=2")
    assert hist.status_code == 200
    hb = hist.json()
    assert hb["status"] in ("ok", "stale")
    assert hb["skipped_lines"] == 1
    assert [h["hour_ts"] for h in hb["hours"]] == [
        "2026-12-25T14:00:00Z", "2026-12-25T15:00:00Z"]
    assert all(h["approved_for_trading"] is False for h in hb["hours"])

    trades = client.get("/api/hourly-flow/model-trades")
    assert trades.status_code == 200
    tb = trades.json()
    assert tb["status"] in ("ok", "stale")
    assert tb["virtual"] is True
    assert tb["approved_for_trading"] is False
    assert tb["skipped_lines"] == 1
    assert tb["current_price"] == pytest.approx(50000.0)
    assert tb["current_price_hour_ts"] == "2026-12-25T15:00:00Z"
    assert len(tb["open"]) == 1
    trade = tb["open"][0]
    # current price from latest history record is 50000; interval from 120 to 50000
    gross = (0.5 * (110 / 100 - 1) + 0.8 * (120 / 110 - 1)
             + 0.4 * (50000.0 / 120 - 1)) * 100
    costs = 6.5 * (0.5 + 0.3 + 0.4) / 100
    funding = 0.5 * 10.0 / 100
    assert trade["unrealized_percent_of_capital"] == pytest.approx(gross - costs - funding)

    # stale history (latest at 12:00 vs NOW 15:30 -> > 2h30)
    _write_lines(history_path, [_history_record("2026-12-25T12:00:00Z")])
    stale = client.get("/api/hourly-flow/model-history").json()
    assert stale["status"] == "stale"

    # all-corrupt files degrade to error, never crash other endpoints
    history_path.write_text("garbage\n", encoding="utf-8")
    positions_path.write_text("garbage\n", encoding="utf-8")
    assert client.get("/api/hourly-flow/model-history").json()["status"] == "error"
    assert client.get("/api/hourly-flow/model-trades").json()["status"] == "error"
    assert client.get("/api/hourly-flow/health").status_code == 200


def _pending_base():
    return [
        _position("2026-12-25T00:00:00Z", "2026-12-25T00:05:00Z", 100.0, 0.0, 0.5, funding_bps=0.0),
    ]


def _assert_pending_common(trade, *, pending=True):
    assert trade["pending_execution_price"] is pending
    assert "funding_complete" in trade


def test_pending_price_hold_continuous_and_equals_final():
    from backend_nautilus.hourly_flow.model_history import virtual_trades

    pending_positions = _pending_base() + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", None, 0.5, 0.5, funding_bps=0.0),
    ]
    out = virtual_trades(pending_positions, current_price=130.0, current_ts="2026-12-25T05:00:00Z")
    trade = out["open"][0]
    _assert_pending_common(trade)
    gross = 0.5 * (130.0 / 100.0 - 1.0) * 100.0
    costs = 6.5 * 0.5 / 100.0
    assert trade["gross_percent"] == pytest.approx(gross)
    assert trade["unrealized_percent_of_capital"] == pytest.approx(gross - costs)
    assert trade["average_entry"] == pytest.approx(100.0)
    assert trade["entry_provisional"] is False
    assert trade["average_entry_provisional"] is False
    assert trade["reason"] is None

    arrived = _pending_base() + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", 130.0, 0.5, 0.5, funding_bps=0.0),
    ]
    final = virtual_trades(arrived, current_price=130.0, current_ts="2026-12-25T05:00:00Z")["open"][0]
    assert final["unrealized_percent_of_capital"] == pytest.approx(
        trade["unrealized_percent_of_capital"])
    assert final["pending_execution_price"] is False


def test_pending_price_add_continuous_provisional_and_equals_final():
    from backend_nautilus.hourly_flow.model_history import virtual_trades

    pending_positions = _pending_base() + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", None, 0.5, 0.8, funding_bps=0.0),
    ]
    out = virtual_trades(pending_positions, current_price=130.0, current_ts="2026-12-25T05:00:00Z")
    trade = out["open"][0]
    _assert_pending_common(trade)
    gross = 0.5 * (130.0 / 100.0 - 1.0) * 100.0
    costs = 6.5 * (0.5 + 0.3) / 100.0
    assert trade["gross_percent"] == pytest.approx(gross)
    assert trade["unrealized_percent_of_capital"] == pytest.approx(gross - costs)
    # unpriced addition is provisional and the average entry is not silently reused
    assert trade["entry_provisional"] is False
    assert trade["average_entry"] is None
    assert trade["average_entry_provisional"] is True
    add = trade["additions"][0]
    assert add["price"] is None
    assert add["provisional"] is True

    arrived = _pending_base() + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", 130.0, 0.5, 0.8, funding_bps=0.0),
    ]
    final = virtual_trades(arrived, current_price=130.0, current_ts="2026-12-25T05:00:00Z")["open"][0]
    assert final["unrealized_percent_of_capital"] == pytest.approx(
        trade["unrealized_percent_of_capital"])
    assert final["pending_execution_price"] is False
    assert final["average_entry"] == pytest.approx((100.0 * 0.5 + 130.0 * 0.3) / 0.8)
    assert final["average_entry_provisional"] is False
    assert final["additions"][0]["provisional"] is False


def test_pending_price_reduce_continuous_and_equals_final():
    from backend_nautilus.hourly_flow.model_history import virtual_trades

    base = [_position("2026-12-25T00:00:00Z", "2026-12-25T00:05:00Z", 100.0, 0.0, 0.8)]
    pending_positions = base + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", None, 0.8, 0.4),
    ]
    out = virtual_trades(pending_positions, current_price=130.0, current_ts="2026-12-25T05:00:00Z")
    trade = out["open"][0]
    _assert_pending_common(trade)
    gross = 0.8 * (130.0 / 100.0 - 1.0) * 100.0
    costs = 6.5 * (0.8 + 0.4) / 100.0
    assert trade["gross_percent"] == pytest.approx(gross)
    assert trade["unrealized_percent_of_capital"] == pytest.approx(gross - costs)
    assert trade["average_entry"] == pytest.approx(100.0)
    assert trade["average_entry_provisional"] is False

    arrived = base + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", 130.0, 0.8, 0.4),
    ]
    final = virtual_trades(arrived, current_price=130.0, current_ts="2026-12-25T05:00:00Z")["open"][0]
    assert final["unrealized_percent_of_capital"] == pytest.approx(
        trade["unrealized_percent_of_capital"])
    assert final["pending_execution_price"] is False


def test_pending_price_flip_continuous_and_equals_final():
    from backend_nautilus.hourly_flow.model_history import virtual_trades

    pending_positions = _pending_base() + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", None, 0.5, -0.3),
    ]
    out = virtual_trades(pending_positions, current_price=130.0, current_ts="2026-12-25T05:00:00Z")
    assert len(out["closed"]) == 1 and len(out["open"]) == 1
    old = out["closed"][0]
    new = out["open"][0]
    gross_old = 0.5 * (130.0 / 100.0 - 1.0) * 100.0
    costs_old = 6.5 * (0.5 + 0.5) / 100.0
    assert old["side"] == "long"
    assert old["gross_percent"] == pytest.approx(gross_old)
    assert old["result_percent_of_capital"] == pytest.approx(gross_old - costs_old)
    assert old["pending_execution_price"] is True
    assert old["close_price"] is None
    assert old["reason"] is None

    assert new["side"] == "short"
    assert new["pending_execution_price"] is True
    assert new["entry_provisional"] is True
    assert new["entry_price"] is None
    assert new["average_entry"] is None
    assert new["average_entry_provisional"] is True
    costs_new = 6.5 * 0.3 / 100.0
    assert new["unrealized_percent_of_capital"] == pytest.approx(-costs_new)

    arrived = _pending_base() + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", 130.0, 0.5, -0.3),
    ]
    final = virtual_trades(arrived, current_price=130.0, current_ts="2026-12-25T05:00:00Z")
    assert final["closed"][0]["result_percent_of_capital"] == pytest.approx(
        old["result_percent_of_capital"])
    assert final["closed"][0]["pending_execution_price"] is False
    assert final["closed"][0]["close_price"] == pytest.approx(130.0)
    assert final["open"][0]["unrealized_percent_of_capital"] == pytest.approx(
        new["unrealized_percent_of_capital"])
    assert final["open"][0]["pending_execution_price"] is False
    assert final["open"][0]["entry_provisional"] is False
    assert final["open"][0]["average_entry"] == pytest.approx(130.0)


def test_pending_price_close_continuous_and_equals_final():
    from backend_nautilus.hourly_flow.model_history import virtual_trades

    pending_positions = _pending_base() + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", None, 0.5, 0.0),
    ]
    out = virtual_trades(pending_positions, current_price=130.0, current_ts="2026-12-25T05:00:00Z")
    assert out["open"] == [] and len(out["closed"]) == 1
    trade = out["closed"][0]
    gross = 0.5 * (130.0 / 100.0 - 1.0) * 100.0
    costs = 6.5 * (0.5 + 0.5) / 100.0
    assert trade["gross_percent"] == pytest.approx(gross)
    assert trade["result_percent_of_capital"] == pytest.approx(gross - costs)
    assert trade["pending_execution_price"] is True
    assert trade["close_price"] is None
    assert trade["reason"] is None

    arrived = _pending_base() + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", 130.0, 0.5, 0.0),
    ]
    final = virtual_trades(arrived, current_price=130.0, current_ts="2026-12-25T05:00:00Z")["closed"][0]
    assert final["result_percent_of_capital"] == pytest.approx(
        trade["result_percent_of_capital"])
    assert final["pending_execution_price"] is False
    assert final["close_price"] == pytest.approx(130.0)


def test_missing_funding_is_flagged_not_silently_zero():
    from backend_nautilus.hourly_flow.model_history import virtual_trades

    positions = [
        _position("2026-12-25T00:00:00Z", "2026-12-25T00:05:00Z", 100.0, 0.0, 0.5,
                  funding_bps=None),
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", 110.0, 0.5, 0.5,
                  funding_bps=10.0),
    ]
    trade = virtual_trades(positions, current_price=130.0, current_ts="2026-12-25T05:00:00Z")["open"][0]
    assert trade["funding_complete"] is False
    assert trade["funding_percent"] == pytest.approx(0.5 * 10.0 / 100.0)
    assert trade["pending_execution_price"] is False

    known = [
        _position("2026-12-25T00:00:00Z", "2026-12-25T00:05:00Z", 100.0, 0.0, 0.5,
                  funding_bps=10.0),
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", 110.0, 0.5, 0.5,
                  funding_bps=10.0),
    ]
    ok = virtual_trades(known, current_price=130.0, current_ts="2026-12-25T05:00:00Z")["open"][0]
    assert ok["funding_complete"] is True
    assert ok["funding_percent"] == pytest.approx(0.5 * 10.0 / 100.0 + 0.5 * 10.0 / 100.0)


def test_no_price_at_all_returns_null_with_reason():
    from backend_nautilus.hourly_flow.model_history import virtual_trades

    no_entry = [
        _position("2026-12-25T00:00:00Z", "2026-12-25T00:05:00Z", None, 0.0, 0.5),
    ]
    trade = virtual_trades(no_entry, current_price=None, current_ts=None)["open"][0]
    assert trade["pending_execution_price"] is True
    assert trade["entry_provisional"] is True
    assert trade["average_entry"] is None
    assert trade["average_entry_provisional"] is True
    assert trade["gross_percent"] is None
    assert trade["unrealized_percent_of_capital"] is None
    assert trade["result_percent_of_capital"] is None
    assert trade["reason"] == "no_price_available"

    no_close = _pending_base() + [
        _position("2026-12-25T04:00:00Z", "2026-12-25T04:05:00Z", None, 0.5, 0.0),
    ]
    closed = virtual_trades(no_close, current_price=None, current_ts=None)["closed"][0]
    assert closed["pending_execution_price"] is True
    assert closed["gross_percent"] is None
    assert closed["result_percent_of_capital"] is None
    assert closed["reason"] == "no_price_after_pending_close"

def test_model_history_endpoint_adds_execution_price_from_positions(tmp_path):
    svc, app, live_dir = _make_service(tmp_path)
    client = TestClient(app)
    history_path = live_dir / "model_history.jsonl"
    positions_path = live_dir / "model_positions.jsonl"
    _write_lines(history_path, [
        _history_record("2026-12-25T13:00:00Z", decision_ts="2026-12-25T12:00:00Z"),
        _history_record("2026-12-25T14:00:00Z", decision_ts="2026-12-25T12:00:00Z"),
        _history_record("2026-12-25T15:00:00Z", source="live", decision_ts="2026-12-25T12:00:00Z"),
        _history_record("2026-12-25T16:00:00Z", source="live", decision_ts="2026-12-25T16:00:00Z"),
    ])
    _write_lines(positions_path, [
        _position("2026-12-25T12:00:00Z", "2026-12-25T12:05:00Z", 51234.5, 0.0, 0.5),
    ])
    body = client.get("/api/hourly-flow/model-history?hours=4").json()
    by_hour = {h["hour_ts"]: h for h in body["hours"]}
    assert by_hour["2026-12-25T15:00:00Z"]["execution_price"] == pytest.approx(51234.5)
    assert by_hour["2026-12-25T16:00:00Z"]["execution_price"] is None
