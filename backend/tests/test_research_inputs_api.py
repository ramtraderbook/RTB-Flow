"""Private Data research-input producer; run only from an isolated checkout."""
from types import SimpleNamespace

from fastapi import FastAPI

import httpx
import pytest

from backend.api import research_routes

PATH = "/api/data/v1/research/live-inputs"


class Module:
    def __init__(self, values):
        self.values = values

    def get_all_values(self):
        return self.values


class Registry:
    def __init__(self, general, orderflow):
        self.modules = {"general": general, "orderflow": orderflow}

    def get_module(self, name):
        return self.modules[name]


class Freshness:
    def has_critical_stale(self, now_ms):
        return False, []


def state(general=None, orderflow=None, price=0.0):
    return SimpleNamespace(
        symbol="btcusdt", last_price=price,
        indicator_registry=Registry(general, orderflow),
        signal_engine=SimpleNamespace(freshness=Freshness()),
    )


@pytest.fixture
def app_factory(monkeypatch):
    def make(enabled):
        if enabled:
            monkeypatch.setenv("RTB_DATA_RESEARCH_INPUTS", "1")
        else:
            monkeypatch.delenv("RTB_DATA_RESEARCH_INPUTS", raising=False)
        app = FastAPI()
        research_routes.mount_data_research_inputs(app)
        return app

    monkeypatch.setattr(research_routes, "_app_state", None)
    return make


async def request(app, client=("127.0.0.1", 1234), headers=None):
    transport = httpx.ASGITransport(app=app, client=client)
    async with httpx.AsyncClient(transport=transport, base_url="http://data") as session:
        return await session.get(PATH, headers=headers)


@pytest.mark.asyncio
async def test_opt_in_inventory_and_openapi(app_factory):
    disabled = app_factory(False)
    assert (await request(disabled)).status_code == 404
    assert PATH not in disabled.openapi()["paths"]
    enabled = app_factory(True)
    research_routes.set_research_components(state(Module({}), Module({})))
    response = await request(enabled)
    assert response.status_code == 200
    assert response.json()["symbol"] == "BTCUSDT"
    assert PATH not in enabled.openapi()["paths"]


@pytest.mark.asyncio
async def test_live_snapshot_allowlist_order_and_no_store(app_factory, monkeypatch):
    app = app_factory(True)
    general = Module({"volume_5m_zscore": 0.0, "price_prev_high_daily": None,
                      "price_prev_low_daily": 10.5, "unrelated": "private"})
    orderflow = Module({"delta_history_5m": [
        {"timestamp": 1.0, "delta": 0.0, "buy_volume": 3.0},
        {"timestamp": 2.0, "delta": -4.0, "buy_volume": 0.0},
    ], "unrelated": "private"})
    research_routes.set_research_components(state(general, orderflow))
    monkeypatch.setattr(research_routes.time, "time", lambda: 1700000000.125)
    response = await request(app)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "symbol": "BTCUSDT", "is_stale": False, "captured_at_ms": 1700000000125,
        "price": 0.0,
        "general_values": {"volume_5m_zscore": 0.0, "price_prev_high_daily": None,
                           "price_prev_low_daily": 10.5},
        "orderflow_values": {"delta_history_5m": [{"delta": 0.0}, {"delta": -4.0}]},
    }


@pytest.mark.asyncio
async def test_missing_modules_and_keys_remain_distinct(app_factory):
    app = app_factory(True)
    research_routes.set_research_components(state(None, Module({}), price=None))
    response = await request(app)
    assert response.status_code == 200
    payload = response.json()
    assert payload["price"] is None
    assert payload["general_values"] is None
    assert payload["orderflow_values"] == {}
    research_routes.set_research_components(state(Module({"price_low_daily": None}),
                                                   Module({"delta_history_5m": None})))
    response = await request(app)
    assert response.status_code == 200
    assert response.json()["general_values"] == {"price_low_daily": None}
    assert response.json()["orderflow_values"] == {"delta_history_5m": None}


@pytest.mark.asyncio
@pytest.mark.parametrize("history", [{"delta": 1}, [1], [{"other": 1}],
                                     [{"delta": float("nan")}], [{"delta": float("inf")}],
                                     [{"delta": {"nested": 1}}]])
async def test_reject_unsupported_delta_shapes(app_factory, history):
    app = app_factory(True)
    research_routes.set_research_components(state(Module({}), Module({"delta_history_5m": history})))
    response = await request(app)
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
@pytest.mark.parametrize("price,general", [(float("nan"), {}), (float("inf"), {}),
                                           (1.0, {"volume_5m_zscore": float("nan")}),
                                           (1.0, {"price_low_daily": [1]})])
async def test_reject_unsafe_values(app_factory, price, general):
    app = app_factory(True)
    research_routes.set_research_components(state(Module(general), Module({}), price))
    response = await request(app)
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
@pytest.mark.parametrize("values", [[], [1], "invalid"])
async def test_reject_unsupported_module_collection(app_factory, values):
    app = app_factory(True)
    research_routes.set_research_components(state(Module(values), Module({})))
    response = await request(app)
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_only_direct_loopback_not_forwarded_identity(app_factory):
    app = app_factory(True)
    research_routes.set_research_components(state(Module({}), Module({})))
    assert (await request(app, ("::1", 1234))).status_code == 200
    response = await request(app, ("192.0.2.1", 1234), {"X-Forwarded-For": "127.0.0.1"})
    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.asyncio
async def test_uninitialized_state_is_unavailable(app_factory):
    app = app_factory(True)
    response = await request(app)
    assert response.status_code == 503
    assert response.headers["cache-control"] == "no-store"
