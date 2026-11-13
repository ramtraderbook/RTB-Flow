"""S6(a)(b), S2: join only identical Fresh bindings, not dispatch IDs alone."""
import asyncio
import threading
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from test_jd_recovery_contract import launches
from backend_nautilus.api import backtest_routes as r, replay_input_evidence as e
from backend_nautilus.api.fresh_run_artifacts import canonical_fresh_economics
from backend.generator.screening_priority import canonical_yaml_sha256


@pytest.mark.asyncio
async def test_fresh_join_never_ignores_conflicting_capital(launches, monkeypatch):
    _, spawn = launches
    entered, release = threading.Event(), threading.Event()
    def inspect(*args):
        entered.set()
        assert release.wait(5)
        return {}
    monkeypatch.setattr(e, "inspect_inputs", inspect)
    def payload(capital):
        binding = dict(date_from="2026-01-01", date_to="2026-01-02",
            economics=canonical_fresh_economics(capital=capital, leverage=5,
                slippage_pct=.01, fees_pct=.055, maker_fees_pct=.02),
            execution_mode="nautilus_trade_fill", cache_mode="none",
            planner_mode="strict", dispatch_id="dispatch_" + "d" * 32,
            yaml_sha256=canonical_yaml_sha256("name: probe"))
        return dict(yaml_content="name: probe", date_from="2026-01-01",
            date_to="2026-01-02", capital=capital, planner_mode="strict",
            expected_binding=binding)
    app = FastAPI()
    app.include_router(r.router)
    timer = threading.Timer(.5, release.set)
    timer.start()
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            first = asyncio.create_task(client.post(
                "/api/nautilus/backtest/run", json=payload(500)))
            for _ in range(400):
                if first.done() or entered.is_set():
                    break
                await asyncio.sleep(.005)
            second = await client.post("/api/nautilus/backtest/run", json=payload(501))
            release.set()
            initial = await first
        print("FRESH_BINDING", initial.status_code, second.status_code,
              second.text, "spawns", spawn.call_count)
        assert initial.status_code == 200
        assert second.status_code >= 400, "conflicting capital silently joined"
        assert spawn.call_count == 1
    finally:
        release.set()
        timer.cancel()
