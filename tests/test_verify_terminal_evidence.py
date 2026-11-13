"""S2/S6(b)(i): same-identity corrupt terminal evidence must fail closed."""
import asyncio
import os
import time
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from test_jd_recovery_contract import launches, hashes
from backend_nautilus.api import backtest_routes as r


@pytest.mark.asyncio
@pytest.mark.parametrize("raw,expired,reason", [
    ("{", False, "missing or corrupt tracking evidence"),
    ('{"status":"error"}', False, "tracking launch mismatch"),
    ('{"status":"error"}', True, "tracking launch mismatch"),
    ("[]", True, "missing or corrupt tracking evidence"),
])
async def test_corrupt_terminal_rejects_without_mutation(
    launches, tmp_path, monkeypatch, raw, expired, reason
):
    launch, spawn = launches
    old = (await asyncio.to_thread(launch))["run_id"]
    r._RUNS.clear()
    receipt = tmp_path / "tracking" / old / "terminal.json"
    receipt.write_text(raw)
    if expired:
        stamp = time.time() - 31 * 86400
        os.utime(receipt, (stamp, stamp))
    monkeypatch.setattr(r, "_last_tracking_prune", 0.0, raising=False)
    before = hashes(tmp_path)
    app = FastAPI()
    app.include_router(r.router)
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        response = await client.post("/api/nautilus/backtest/run", json={
            "yaml_content": "name: probe",
            "date_from": "2026-01-01", "date_to": "2026-01-02",
            "generator_association": {"strategy_id": 1, "generator_run_id": "gen"},
        })
    print("TERMINAL_PROBE", repr(raw), expired, response.status_code,
          response.text, "spawns", spawn.call_count,
          "unchanged", hashes(tmp_path) == before)
    assert response.status_code == 409
    assert response.json() == {"detail":
        f"Replay deduplication unavailable: record {old}: {reason}"}
    assert hashes(tmp_path) == before
    assert spawn.call_count == 1
    assert r._RUNS == {}
