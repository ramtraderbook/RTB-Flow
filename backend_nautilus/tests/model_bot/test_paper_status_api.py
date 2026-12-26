"""Status API on hourly-flow loopback service: GET only, simulated, bounded."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

NOW_MS = int(datetime(2026, 12, 26, 13, 0, tzinfo=timezone.utc).timestamp() * 1000)


def _make_service(tmp_path: Path):
    from backend_nautilus.hourly_flow.service import HourlyFlowService, create_app

    paper_root = tmp_path / "paper"
    svc = HourlyFlowService(
        tmp_path / "data",
        tmp_path / "state",
        clock=lambda: NOW_MS,
        rebuild_hours=0,
        positioning_enabled=False,
        background_rebuild=False,
        paper_root=paper_root,
    )
    return svc, create_app(svc), paper_root / "btc_multi_signal_v1"


def _write_state(root: Path, account: str, *, heartbeat_ms=NOW_MS, **overrides):
    from backend_nautilus.model_bot.config import default_bot_config
    from backend_nautilus.model_bot.state import PaperStateStore, new_state

    cfg = default_bot_config()
    acc = cfg.accounts[account]
    paths = cfg.account_paths(account, state_root=root.parents[1] if False else None) if False else None
    from backend_nautilus.model_bot.config import PaperPaths

    paths = PaperPaths.from_config(cfg, account)
    store = PaperStateStore(paths)
    state = new_state(cfg, acc, NOW_MS)
    state["last_heartbeat_ts"] = heartbeat_ms
    state.update(overrides)
    store.save(state)
    return state


def test_status_not_available_and_stale_and_simulated(tmp_path):
    svc, app, bot_root = _make_service(tmp_path)
    client = TestClient(app)
    # service paper root override is wired via create_app/service; we use tmp path through config
    absent = client.get("/api/hourly-flow/paper-status")
    assert absent.status_code == 200
    body = absent.json()
    assert body["approved_for_trading"] is False
    assert body["simulated"] is True
    assert body["display_name"] == "MAREA"
    assert body["bot_id"] == "btc_multi_signal_v1"
    assert body["accounts"]["A"]["status"] in ("not_available", "stale")
    assert client.post("/api/hourly-flow/paper-status").status_code == 405

    # Write A fresh, B stale
    from backend_nautilus.model_bot.config import default_bot_config, PaperPaths
    from backend_nautilus.model_bot.state import PaperStateStore, new_state

    cfg = default_bot_config()
    for account, hb in (("A", NOW_MS), ("B", NOW_MS - 10 * 60_000)):
        paths = PaperPaths.from_config(cfg, account, state_root=svc.paper_root)
        store = PaperStateStore(paths)
        state = new_state(cfg, cfg.accounts[account], NOW_MS)
        state["last_heartbeat_ts"] = hb
        state["status"] = "running"
        store.save(state)
    out = client.get("/api/hourly-flow/paper-status").json()
    assert out["approved_for_trading"] is False
    assert out["simulated"] is True
    assert out["accounts"]["A"]["status"] == "running"
    assert out["accounts"]["A"]["stale"] is False
    assert out["accounts"]["A"]["data_safety"]["market_data_status"] == "missing"
    assert out["accounts"]["B"]["stale"] is True
    assert out["accounts"]["B"]["status"] in ("stale", "running")
    assert out["accounts"]["A"]["simulated"] is True


def test_paper_trades_requires_valid_account_and_is_bounded_and_missing_handled(tmp_path):
    svc, app, bot_root = _make_service(tmp_path)
    client = TestClient(app)
    missing = client.get("/api/hourly-flow/paper-trades", params={"account": "A"})
    assert missing.status_code == 200
    body = missing.json()
    assert body["approved_for_trading"] is False
    assert body["simulated"] is True
    assert body["account"] == "A"
    assert body["status"] in ("not_available", "stale")
    assert client.get("/api/hourly-flow/paper-trades", params={"account": "C"}).status_code in (400, 422)
    assert client.post("/api/hourly-flow/paper-trades", params={"account": "A"}).status_code == 405

    from backend_nautilus.model_bot.config import default_bot_config, PaperPaths
    from backend_nautilus.model_bot.state import PaperStateStore, new_state

    cfg = default_bot_config()
    paths = PaperPaths.from_config(cfg, "A", state_root=svc.paper_root)
    store = PaperStateStore(paths)
    state = new_state(cfg, cfg.accounts["A"], NOW_MS)
    state["last_heartbeat_ts"] = NOW_MS
    state["status"] = "running"
    store.save(state)
    # write many fill lines
    for i in range(2500):
        store.append(
            "fills",
            {
                "client_order_id": f"CID-{i}",
                "side": "BUY",
                "quantity": 0.001,
                "price": 50000.0,
                "commission": 0.01,
                "ts_ms": NOW_MS - 3000 + i,
            },
        )
    out = client.get("/api/hourly-flow/paper-trades", params={"account": "A"}).json()
    assert out["approved_for_trading"] is False
    assert out["simulated"] is True
    assert out["account"] == "A"
    assert out["status"] == "ok"
    assert out["truncated"] is True
    assert 0 < len(out["fills"]) <= 1000
    assert out["fills"][0]["client_order_id"] == "CID-1500" or len(out["fills"]) == 1000


def test_optional_bot_id_defaults_for_other_calls(tmp_path):
    svc, app, bot_root = _make_service(tmp_path)
    client = TestClient(app)
    default = client.get("/api/hourly-flow/paper-status").json()
    explicit = client.get(
        "/api/hourly-flow/paper-status", params={"bot_id": "btc_multi_signal_v1"}
    ).json()
    assert default["bot_id"] == "btc_multi_signal_v1"
    assert explicit["bot_id"] == "btc_multi_signal_v1"
    other = client.get("/api/hourly-flow/paper-status", params={"bot_id": "other"})
    assert other.status_code == 422
