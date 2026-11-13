"""JD-B-004/S2: scoped malformed-time and valid-selection rechecks."""
import asyncio
import json
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from test_jd_recovery_contract import hashes, launches
from backend_nautilus.api import backtest_routes as replay


def pair(launch, root, first, second):
    old = launch()["run_id"]
    replay._RUNS.clear()
    path = root / "tracking" / old / "launch.json"
    record = json.loads(path.read_text())
    path.write_text(json.dumps({**record, "started_at": first}))
    other = "naut_second"
    directory = root / "tracking" / other
    directory.mkdir()
    (directory / "launch.json").write_text(json.dumps({**record, "run_id": other, "started_at": second}))
    return old, other


@pytest.mark.asyncio
@pytest.mark.parametrize("stamp", ["yesterday", {"bad": 1}, [1], -1, True,
                                  float("nan"), float("inf"), -float("inf")])
async def test_malformed_time_public_named_409(launches, tmp_path, stamp):
    launch, spawn = launches
    old, _ = await asyncio.to_thread(pair, launch, tmp_path, stamp, 1.0)
    before = hashes(tmp_path)
    app = FastAPI()
    app.include_router(replay.router)
    body = {"yaml_content": "name: probe", "date_from": "2026-01-01", "date_to": "2026-01-02",
            "generator_association": {"strategy_id": 1, "generator_run_id": "gen"}}
    async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
        response = await client.post("/api/nautilus/backtest/run", json=body)
    assert response.status_code == 409
    assert response.json() == {"detail": f"Replay deduplication unavailable: record {old}: invalid started_at"}
    assert hashes(tmp_path) == before
    assert replay._RUNS == {}
    assert spawn.call_count == 1


# Pre-existing advisory (present before the JD-B-004 fix): started_at=0 is treated
# as absent and replaced by the run-ID timestamp, so 0 can win over 0.5.
ZERO_TIME_ADVISORY = pytest.mark.xfail(strict=True, reason="pre-existing advisory: started_at=0 treated as absent")


@pytest.mark.parametrize("stamps", [(100.0, 200.0), (300.0, 200.0),
                                    pytest.param((0, 0.5), marks=ZERO_TIME_ADVISORY)])
def test_valid_newest_interruption_and_supersession(launches, tmp_path, stamps):
    from fastapi import HTTPException
    launch, spawn = launches
    old, other = pair(launch, tmp_path, *stamps)
    newest = old if stamps[0] > stamps[1] else other
    before = hashes(tmp_path)
    with pytest.raises(HTTPException) as error:
        launch()
    assert error.value.status_code == 409
    assert error.value.detail == {"code": "interrupted_replay_exists", "run_id": newest,
        "started_at": max(stamps),
        "message": f"Interrupted Replay {newest} may still be running; explicit relaunch required"}
    assert hashes(tmp_path) == before
    assert spawn.call_count == 1
    response = launch(supersede=True)
    assert response["supersedes"] == newest
    assert spawn.call_count == 2
    record = json.loads((tmp_path / "tracking" / response["run_id"] / "launch.json").read_text())
    assert record["supersedes"] == newest
    assert all(hashes(tmp_path)[p] == digest for p, digest in before.items())
