"""API, CORS, loopback and failure-isolation tests for hourly flow (S7)."""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient

HOUR_MS = 3_600_000
DAY_MS = 86_400_000
DAY_START = int(datetime(2026, 12, 20, tzinfo=timezone.utc).timestamp() * 1000)


def _trade(agg_id, ts, price, qty, buyer_maker):
    return {"agg_trade_id": agg_id, "price": price, "quantity": qty,
            "first_trade_id": agg_id, "last_trade_id": agg_id,
            "timestamp": ts, "is_buyer_maker": buyer_maker}


def _write_depth(root, hour_start):
    base = root / "data" / "btcusdt" / "depth_l2_raw"
    date = "2026-12-20"
    cp_dir = base / "checkpoint" / date
    df_dir = base / "diff" / date
    cp_dir.mkdir(parents=True, exist_ok=True)
    df_dir.mkdir(parents=True, exist_ok=True)
    bids = {100.0: 10.0, 99.0: 5.0, 95.0: 2.0}
    asks = {101.0: 4.0, 102.0: 6.0, 106.0: 1.0}
    bp = sorted(bids, reverse=True); ap = sorted(asks)
    ts0 = hour_start - 1000
    pq.write_table(pa.Table.from_pylist([{
        "timestamp": int(ts0), "bid_prices": [float(p) for p in bp],
        "bid_qtys": [float(bids[p]) for p in bp],
        "ask_prices": [float(p) for p in ap],
        "ask_qtys": [float(asks[p]) for p in ap], "last_u": 0,
    }]), cp_dir / f"{ts0}-{ts0}.1.parquet")
    rows = []
    u = 1
    for s in range(0, 3600, 300):
        ts = hour_start + s * 1000 + 1000
        rows.append({"timestamp": ts, "U": u, "u": u, "pu": u - 1,
                     "bid_prices": [95.0], "bid_qtys": [2.0],
                     "ask_prices": [], "ask_qtys": []})
        u += 1
    pq.write_table(pa.Table.from_pylist(rows), df_dir / f"{rows[0]['timestamp']}-{rows[-1]['timestamp']}.1.parquet")


def _write_hour_sources(root: Path, hour_start: int):
    date = datetime.fromtimestamp(hour_start / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    day_dir = root / "data" / "btcusdt" / "aggTrades_tape" / date
    day_dir.mkdir(parents=True, exist_ok=True)
    rows = [_trade(1_000_000 + (hour_start // HOUR_MS) * 1000 + i,
                   hour_start + i * 1000, 100.0, 1.0, i % 2 == 0) for i in range(60)]
    pd.DataFrame(rows).to_parquet(day_dir / f"seg-{rows[0]['agg_trade_id']}-{rows[-1]['agg_trade_id']}.parquet", index=False)
    _write_depth(root, hour_start)


def _make_service(tmp_path, *, now=None):
    from backend_nautilus.hourly_flow.service import HourlyFlowService
    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    now = now if now is not None else DAY_START + 2 * HOUR_MS + 120_000
    for i in range(2):
        _write_hour_sources(data_root, DAY_START + i * HOUR_MS)
    svc = HourlyFlowService(data_root, state_root, clock=lambda: now, rebuild_hours=24,
                            positioning_enabled=False, background_rebuild=False)
    return svc, data_root, state_root, now


def test_api_shape_nulls_and_series_order(tmp_path):
    from backend_nautilus.hourly_flow.service import create_app
    svc, root, state, now = _make_service(tmp_path)
    svc.refresh(now)
    app = create_app(svc)
    client = TestClient(app)
    r = client.get("/api/hourly-flow?hours=4")
    assert r.status_code == 200
    payload = r.json()
    assert "hours" in payload and len(payload["hours"]) == 4
    hours = payload["hours"]
    # newest last, contiguous hourly timestamps
    assert [h["ts"] for h in hours] == [now // HOUR_MS * HOUR_MS - (3 - i) * HOUR_MS for i in range(4)]
    assert all(h["ts"] < h2["ts"] for h, h2 in zip(hours, hours[1:]))
    # closed hours have data; future/unknown or current hour valid shape
    h0 = hours[0]
    required = {
        "ts", "closed", "price_close",
        "buy_t0", "sell_t0", "buy_t1", "sell_t1", "buy_t2", "sell_t2", "buy_t3", "sell_t3",
        "large_net", "small_net", "total_net", "depth", "trades_complete",
        "depth_status", "depth_as_of",
    }
    assert required <= set(h0)
    assert set(h0["depth"]) == {"1", "2", "3", "5"}
    for band in h0["depth"].values():
        assert set(band) == {"bid", "ask", "imbalance"}
        # numbers as JSON numbers (or null), never strings
        for v in band.values():
            assert v is None or isinstance(v, (int, float))
    # missing hour -> null numbers, missing status, closed flag
    missing = [h for h in hours if h["depth_status"] == "missing"]
    assert missing
    m = missing[0]
    assert m["price_close"] is None
    assert m["buy_t0"] is None
    assert m["depth"]["1"]["bid"] is None
    assert m["trades_complete"] is False
    # current developing hour exists and is not closed
    cur = [h for h in hours if h["ts"] == now // HOUR_MS * HOUR_MS][0]
    assert cur["closed"] is False
    assert cur["depth_as_of"] is not None


def test_api_health_and_read_only(tmp_path):
    from backend_nautilus.hourly_flow.service import create_app
    svc, root, state, now = _make_service(tmp_path)
    svc.refresh(now)
    client = TestClient(create_app(svc))
    r = client.get("/api/hourly-flow/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] in ("ok", "degraded")
    assert "positioning" in body
    assert isinstance(body["latest_hour_ts"], int) or body["latest_hour_ts"] is None
    # read-only: POST rejected
    assert client.post("/api/hourly-flow").status_code == 405
    assert client.post("/api/hourly-flow/health").status_code == 405


def test_api_cors_only_local_ui_origins(tmp_path):
    from backend_nautilus.hourly_flow.service import create_app
    svc, root, state, now = _make_service(tmp_path)
    svc.refresh(now)
    client = TestClient(create_app(svc))
    allowed = (
        "http://localhost:5173", "http://127.0.0.1:5173",
        "http://localhost:5174", "http://127.0.0.1:5174",
        "http://localhost:5175", "http://127.0.0.1:5175",
        "http://localhost", "http://127.0.0.1",
    )
    for origin in allowed:
        r = client.get("/api/hourly-flow/health", headers={"Origin": origin})
        assert r.headers.get("access-control-allow-origin") == origin
    refused = (
        "https://evil.example", "http://127.0.0.1.evil.example",
        "http://localhost.evil.com", "null", "",
        "http://example.com", "http://192.168.1.5:5173",
        "https://localhost:5173", "https://127.0.0.1:5175",
    )
    for origin in refused:
        r = client.get("/api/hourly-flow/health", headers={"Origin": origin})
        assert "access-control-allow-origin" not in r.headers, origin


def test_api_cors_preflight_allows_any_loopback_port(tmp_path):
    from backend_nautilus.hourly_flow.service import create_app
    svc, root, state, now = _make_service(tmp_path)
    svc.refresh(now)
    client = TestClient(create_app(svc))
    for origin in ("http://127.0.0.1:5175", "http://localhost:5175",
                   "http://localhost:5173", "http://127.0.0.1:5174"):
        r = client.options(
            "/api/hourly-flow/health",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
        assert r.status_code == 200, (origin, r.status_code, r.text)
        assert r.headers.get("access-control-allow-origin") == origin
    for origin in ("https://evil.example", "http://127.0.0.1.evil.example",
                   "http://localhost.evil.com", "null", ""):
        r = client.options(
            "/api/hourly-flow/health",
            headers={"Origin": origin, "Access-Control-Request-Method": "GET"},
        )
        assert r.status_code == 400, (origin, r.status_code)
        assert "access-control-allow-origin" not in r.headers


def test_loopback_binding_validation():
    from backend_nautilus.hourly_flow.service import is_loopback_host, validate_bind
    assert is_loopback_host("127.0.0.1")
    assert is_loopback_host("::1")
    assert is_loopback_host("localhost")
    assert not is_loopback_host("0.0.0.0")
    assert not is_loopback_host("192.168.1.4")
    host, port = validate_bind("127.0.0.1", 8003)
    assert (host, port) == ("127.0.0.1", 8003)
    with pytest.raises(ValueError):
        validate_bind("0.0.0.0", 8003)
    with pytest.raises(ValueError):
        validate_bind("127.0.0.1", 0)


def test_cli_flags_rebuild_and_no_background_rebuild():
    import importlib.util

    script = Path(__file__).resolve().parents[2] / "scripts" / "run_hourly_flow.py"
    spec = importlib.util.spec_from_file_location("run_hourly_flow_cli_test", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    args = mod.parse_args(["--rebuild-hours", "3", "--no-background-rebuild"])
    assert args.rebuild_hours == 3
    assert args.no_background_rebuild is True
    assert mod.parse_args([]).no_background_rebuild is False


def test_rest_failure_does_not_break_api_or_hours(tmp_path):
    from backend_nautilus.hourly_flow.service import HourlyFlowService, create_app
    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    now = DAY_START + HOUR_MS + 30_000
    _write_hour_sources(data_root, DAY_START)

    class BadClient:
        def get(self, *a, **k):
            raise RuntimeError("rest down")

    svc = HourlyFlowService(data_root, state_root, clock=lambda: now, rebuild_hours=24,
                            positioning_enabled=True, background_rebuild=False)
    svc.positioning_client_factory = lambda: BadClient()
    svc.refresh(now)
    client = TestClient(create_app(svc))
    r = client.get("/api/hourly-flow?hours=2")
    assert r.status_code == 200
    assert len(r.json()["hours"]) == 2
    h = client.get("/api/hourly-flow/health").json()
    assert h["status"] in ("ok", "degraded")
    assert h["positioning"]["status"] in ("error", "ok", "disabled")


def test_api_not_blocked_and_live_refresh_while_background_builds(tmp_path, monkeypatch):
    import backend_nautilus.hourly_flow.service as svc_mod
    from backend_nautilus.hourly_flow.service import HourlyFlowService, create_app

    data_root = tmp_path / "data_root"
    state_root = tmp_path / "state"
    closed_hours = [DAY_START + i * HOUR_MS for i in (1, 2, 3)]
    live_hour = DAY_START + 4 * HOUR_MS
    for h in closed_hours + [live_hour]:
        _write_hour_sources(data_root, h)
    now = live_hour + 720_000

    real_build = svc_mod.build_hour
    started = threading.Event()

    def slow_build(root, ts, **kwargs):
        started.set()
        time.sleep(0.3)
        return real_build(root, ts, **kwargs)

    monkeypatch.setattr(svc_mod, "build_hour", slow_build)
    svc = HourlyFlowService(data_root, state_root, clock=lambda: now, rebuild_hours=3,
                            positioning_enabled=False)
    try:
        t0 = time.monotonic()
        svc.refresh(now)
        assert time.monotonic() - t0 < 0.25
        assert started.wait(1.0)
        client = TestClient(create_app(svc))

        t1 = time.monotonic()
        hr = client.get("/api/hourly-flow/health")
        elapsed_health = time.monotonic() - t1
        assert hr.status_code == 200
        assert elapsed_health < 0.25
        body = hr.json()
        rb = body["rebuild"]
        assert rb["pending"] >= 1
        assert rb["current_build_ts"] in closed_hours
        assert body["last_refresh_ms"] == now

        t2 = time.monotonic()
        ho = client.get("/api/hourly-flow?hours=4")
        elapsed_hours = time.monotonic() - t2
        assert ho.status_code == 200
        assert elapsed_hours < 0.25
        live = ho.json()["hours"][-1]
        assert live["ts"] == live_hour
        assert live["closed"] is False
        assert live["price_close"] is not None

        # live refresh keeps working while the background build continues
        for step in range(2):
            t3 = time.monotonic()
            svc.refresh(now + (step + 1) * 10_000)
            assert time.monotonic() - t3 < 0.25
        assert svc.health()["last_refresh_ms"] == now + 20_000

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if client.get("/api/hourly-flow/health").json()["rebuild"]["pending"] == 0:
                break
            time.sleep(0.02)
        assert client.get("/api/hourly-flow/health").json()["rebuild"]["pending"] == 0
        rows = client.get("/api/hourly-flow?hours=4").json()["hours"]
        assert [r["ts"] for r in rows if r["ts"] in closed_hours] == closed_hours
        assert all(r["price_close"] is not None for r in rows if r["ts"] in closed_hours)
    finally:
        shutdown = getattr(svc, "shutdown", None)
        if callable(shutdown):
            shutdown(timeout=5.0)
