"""Unchanged shared consumers: compare CONTRACT stdout at both immutable commits."""
import asyncio
import json
import pytest
from fastapi import Response
from test_jd_recovery_contract import classic, launches, hashes
from backend.tests.generator.test_classic_run_recovery import mock_launch_dependencies
from backend.api import generator_routes as gen
from backend_nautilus.api import backtest_routes as r


@pytest.mark.asyncio
async def test_shared_consumers(classic, launches, tmp_path, monkeypatch):
    client, storage, _ = classic
    _, spawn = launches
    monkeypatch.setattr(r.time, "time", lambda: 1000.0)
    monkeypatch.setattr(r, "_validate_yaml_content_static", lambda _: {"valid": True, "strategy_name": "Valid_Name-1"})
    body = r.RunBody(yaml_content="name: Valid_Name-1", date_from="2026-01-01", date_to="2026-01-02")
    started = await r.run_backtest(body, Response())
    rid = started["run_id"]
    run = r._RUNS[rid]
    assert run.out_dir.name == f"nautilus_{rid}_valid_name-1"
    assert (run.out_dir / "Valid_Name-1.yaml").read_text() == body.yaml_content
    status = await r.get_run_status(rid, Response())
    assert status["input_availability"]["oi"]["status"] == "unknown"
    run.status = "done"
    before = hashes(tmp_path)
    deleted = await r.delete_run(rid)
    assert deleted == {"deleted": rid}
    assert hashes(tmp_path) == before
    def normalized(obj):
        out = dict(obj)
        out["run_id"] = "RUN"
        if "out_dir" in out:
            out["out_dir"] = run.out_dir.name.replace(rid, "RUN")
        return out
    contract = dict(launch=normalized(started), status=normalized(status),
        artifact="Valid_Name-1.yaml", replay_delete={"deleted": "RUN"})
    await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id='llm_probe'")
    await storage._db._conn.commit()
    mock_launch_dependencies(monkeypatch, tmp_path)
    contract["starts"] = []
    for endpoint, body in [("run", {}), ("run-manual", {"yaml_content": "name: example"})]:
        response = await client.post(endpoint, json=body)
        assert response.status_code == 200
        data = response.json()
        data["run_id"] = "GEN"
        contract["starts"].append([endpoint, response.status_code, data])
        if gen._current_task is not None:
            await gen._current_task
        # The synthetic process does not perform the real worker's terminal write.
        await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id=?", (response.json()['run_id'],))
        await storage._db._conn.commit()
    deleted = await client.delete("runs/llm_probe")
    missing = await client.delete("llm/runs/llm_probe")
    assert deleted.status_code == 200
    assert missing.status_code == 404
    contract["generator_delete"] = [deleted.status_code, deleted.json(), missing.status_code, missing.json()]
    print("CONTRACT=" + json.dumps(contract, sort_keys=True))
