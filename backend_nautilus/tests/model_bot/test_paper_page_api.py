"""Additive status fields and the equity series the /modelo page reads."""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from backend_nautilus.tests.model_bot.test_paper_status_api import NOW_MS, _make_service

HOUR = 3_600_000


def _state(svc, **overrides):
    from backend_nautilus.model_bot.config import PaperPaths, default_bot_config
    from backend_nautilus.model_bot.state import PaperStateStore, new_state

    cfg = default_bot_config()
    store = PaperStateStore(PaperPaths.from_config(cfg, "B", state_root=svc.paper_root))
    state = new_state(cfg, cfg.accounts["B"], NOW_MS)
    state.update(overrides)
    store.save(state)
    return store


def _account(svc, app):
    return TestClient(app).get("/api/hourly-flow/paper-status").json()["accounts"]["B"]


def test_status_has_the_day_result_peak_and_limits(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    store = _state(svc, equity=240.0, day_start_equity=250.0, peak_equity=260.0, last_price=50000.0)
    state = store.load()
    state["limits"].update(day_loss_pct=4.0, drawdown_pct=7.7, last_evaluated_ts=NOW_MS)
    store.save(state)
    out = _account(svc, app)
    assert (out["initial_capital"], out["leverage"]) == (250.0, 3)
    assert (out["day_start_equity"], out["peak_equity"]) == (250.0, 260.0)
    assert out["day_result_usdt"] == pytest.approx(-10.0)
    assert out["day_result_pct"] == pytest.approx(-4.0)
    limits = out["limits"]
    assert limits["day_loss_pct"] == 4.0  # existing meaning: today's loss
    assert (limits["pause_day_loss_pct"], limits["warn_drawdown_pct"],
            limits["pause_drawdown_pct"], limits["end_drawdown_pct"]) == (24, 30, 45, 60)


def test_unknown_values_are_null_not_zero(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    absent = _account(svc, app)
    for key in ("initial_capital", "leverage", "day_start_equity", "day_result_usdt",
                "day_result_pct", "peak_equity", "limits"):
        assert absent[key] is None
    _state(svc, day_date="2026-12-25")  # no price yet, day not evaluated today
    out = _account(svc, app)
    assert (out["last_price"], out["avg_entry_price"], out["day_start_equity"],
            out["day_result_usdt"], out["day_result_pct"], out["drawdown_pct"],
            out["day_loss_pct"]) == (None,) * 7


def _equity(app, **params):
    return TestClient(app).get("/api/hourly-flow/paper-equity", params={"account": "B", **params})


def test_equity_absent_corrupt_window_and_bounds(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    absent = _equity(app).json()
    assert (absent["status"], absent["account"], absent["simulated"], absent["points"],
            absent["downsampled"]) == ("not_available", "B", True, [], False)
    store = _state(svc)
    lines = [
        json.dumps({"ts_ms": NOW_MS - 800 * HOUR, "equity": 1.0}),
        "{torn", "[1]", json.dumps({"ts_ms": NOW_MS - 2000, "equity": None}),
        json.dumps({"ts_ms": NOW_MS - 2 * HOUR, "equity": 251.0}),
        json.dumps({"ts_ms": NOW_MS - 1000, "equity": 249.5}),
    ]
    store.paths.equity_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = _equity(app).json()
    assert out["status"] == "ok" and out["approved_for_trading"] is False
    assert out["points"] == [{"ts": NOW_MS - 2 * HOUR, "equity": 251.0},
                             {"ts": NOW_MS - 1000, "equity": 249.5}]
    assert len(_equity(app, hours=1).json()["points"]) == 1
    assert len(_equity(app, hours=2160).json()["points"]) == 3
    for bad in (0, 2161):
        assert _equity(app, hours=bad).status_code == 422
    assert _equity(app, account="C").status_code == 422
    assert TestClient(app).post("/api/hourly-flow/paper-equity").status_code == 405


def test_equity_downsampling_keeps_drawdowns_and_the_last_value(tmp_path):
    svc, app, _ = _make_service(tmp_path)
    store = _state(svc)
    count = 10_000
    values = [250.0 + (i % 7) for i in range(count)]
    values[4321] = 100.0
    store.paths.equity_path.write_text("".join(
        json.dumps({"ts_ms": NOW_MS - (count - i) * 60_000, "equity": v}) + "\n"
        for i, v in enumerate(values)), encoding="utf-8")
    out = _equity(app).json()
    points = out["points"]
    assert out["downsampled"] is True and 1000 <= len(points) <= 2000
    assert min(p["equity"] for p in points) == 100.0
    assert points[-1] == {"ts": NOW_MS - 60_000, "equity": values[-1]}
    assert [p["ts"] for p in points] == sorted({p["ts"] for p in points})
