"""S2/S6: JD4 cancellation timing and named Fresh rejection regressions."""
import asyncio
import threading
import pytest
from fastapi import FastAPI, Response
from httpx import ASGITransport, AsyncClient
from test_jd_recovery_contract import launches, hashes
from test_jd4_replay import fresh_body
from test_verify_jd4_independent import seed
from backend_nautilus.api import backtest_routes as r, replay_tracking as t
from backend_nautilus.api import replay_input_evidence as e


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["scan", "inserted"])
async def test_cancel_reservation_both_sides_of_insert(launches, monkeypatch, phase):
    _, spawn = launches
    entered, release, dropped = (threading.Event() for _ in range(3))
    class Runs(dict):
        def __setitem__(self, key, value):
            super().__setitem__(key, value)
            if phase == "inserted":
                entered.set()
                assert release.wait(3)
        def pop(self, *args):
            value = super().pop(*args)
            dropped.set()
            return value
    monkeypatch.setattr(r, "_RUNS", Runs())
    def scan(_):
        if phase == "scan":
            entered.set()
            assert release.wait(3)
        return None
    monkeypatch.setattr(r, "_find_associated_replay", scan)
    body = r.RunBody(yaml_content="name: probe", date_from="2026-01-01",
        date_to="2026-01-02", generator_association={"strategy_id": 1, "generator_run_id": "gen"})
    task = asyncio.create_task(r.run_backtest(body, Response()))
    watchdog = threading.Timer(1, release.set)
    watchdog.start()
    try:
        assert await asyncio.to_thread(entered.wait, 2)
        assert bool(r._RUNS) == (phase == "inserted")
        task.cancel()
        await asyncio.sleep(.02)
        assert not release.is_set(), "cancellation blocked the event loop"
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        release.set()
        watchdog.cancel()
        watchdog.join()
    assert await asyncio.to_thread(dropped.wait, 2)
    assert r._RUNS == {}
    spawn.assert_not_called()
    print("CANCEL", phase, "responsive; no spawn; no ghost")


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["launch", "terminal", "unreadable", "done"])
async def test_fresh_rejects_named_without_mutation(launches, monkeypatch, tmp_path, kind):
    _, spawn = launches
    monkeypatch.setattr(e, "inspect_inputs", lambda *a: {})
    body = fresh_body("7")
    rid = seed(body, "done")
    if kind in ("launch", "terminal"):
        (r._tracking_root() / rid / (kind + ".json")).write_text("[]")
    if kind == "unreadable":
        original = t.load
        def load(root, run_id, *args, **kwargs):
            if run_id == rid:
                raise OSError("synthetic read denied")
            return original(root, run_id, *args, **kwargs)
        monkeypatch.setattr(t, "load", load)
    reason = ("existing done tracking" if kind == "done" else
        "synthetic read denied" if kind == "unreadable" else "missing or corrupt tracking evidence")
    before = hashes(tmp_path)
    app = FastAPI()
    app.include_router(r.router)
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False),
                           base_url="http://test") as client:
        response = await client.post("/api/nautilus/backtest/run", json=body.model_dump())
    expected = f"Cannot persist replay tracking: record {rid}: {reason}"
    assert response.status_code == 409
    assert response.json() == {"detail": expected}
    assert hashes(tmp_path) == before
    assert not list(r._tracking_root().glob(".superseded-*"))
    assert r._RUNS == {}
    spawn.assert_not_called()
    print("REJECT", kind, response.status_code, response.text, "unchanged; no archive/spawn")
