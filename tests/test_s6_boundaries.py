"""S6 boundary probes using only synthetic isolated records."""
import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
import pytest
from fastapi import FastAPI, Response
from httpx import ASGITransport, AsyncClient
from test_jd_recovery_contract import classic, launches, hashes
from backend.generator import run_recovery
from backend_nautilus.api import backtest_routes as r, replay_tracking as t, replay_input_evidence as e


@pytest.mark.parametrize("value,valid", [(None, False), (True, False), ("bad", False), (float("nan"), False), (float("inf"), False), (0.0, True), ("1.25", True)])
def test_payload_boundaries(tmp_path, value, valid):
    # S6(c)(d): non-null finite numeric payloads in both feeds; missing second day.
    import pyarrow as pa
    import pyarrow.parquet as pq
    for folder, fields in [("oi_history", {"sum_open_interest": [value]}), ("liquidations", {"price": [value], "quantity": [1.0], "side": ["BUY"]})]:
        root = tmp_path / "btcusdt" / folder
        root.mkdir(parents=True)
        pq.write_table(pa.table({"timestamp": [1767225600000], **fields}), root / "2026-01-01.parquet")
    before = hashes(tmp_path)
    result = e.inspect_inputs(tmp_path, "2026-01-01", "2026-01-02")
    for feed in ("oi", "force_order"):
        assert result[feed]["status"] == ("partial" if valid else "unusable")
        day = result[feed]["days"]["2026-01-01"]
        assert day["status"] == ("verified" if valid else "unreadable")
        if not valid:
            assert day["reason"] == "invalid_payload"
            assert result[feed]["dates_covered"] == []
    assert hashes(tmp_path) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [("capital", 501), ("date_to", "2026-01-03"), ("yaml_content", "name: other"), ("max_ticks", 1)])
async def test_rejection_preserves_bytes(launches, tmp_path, field, value):
    # S1-S4: rejected launch creates neither artifacts nor workers.
    _, spawn = launches
    body = dict(yaml_content="name: probe", date_from="2026-01-01", date_to="2026-01-02", generator_association={"strategy_id": 1, "generator_run_id": "gen"})
    body[field] = value
    before = hashes(tmp_path)
    app = FastAPI()
    app.include_router(r.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        response = await c.post("/api/nautilus/backtest/run", json=body)
    assert response.status_code == 409
    assert response.json() == {"detail": "generator replay context mismatch"}
    assert hashes(tmp_path) == before
    assert r._RUNS == {}
    spawn.assert_not_called()


@pytest.mark.asyncio
async def test_cleanup_cas_preserves_replacement(classic, monkeypatch):
    # S6(h)(i): terminal cleanup loses CAS to a new reservation.
    _, storage, spawn = classic
    old, new = "a" * 32, "b" * 32
    await storage.record_worker_launch("llm_probe", old)
    await storage._db._conn.execute("UPDATE generator_runs SET status='completed' WHERE run_id='llm_probe'")
    await storage._db._conn.commit()
    original = storage.clear_terminal_worker_lease
    async def replaced(rid, nonce):
        await storage._db._conn.execute("UPDATE generator_runs SET status='in_progress',worker_nonce=?,worker_handshake=1 WHERE run_id=?", (new, rid))
        await storage._db._conn.commit()
        return await original(rid, nonce)
    monkeypatch.setattr(run_recovery, "remove_dead_lease", lambda *a: True)
    monkeypatch.setattr(storage, "clear_terminal_worker_lease", replaced)
    await run_recovery.cleanup_terminal_lease(storage, "llm_probe", old)
    row = await storage.get_run_detail("llm_probe")
    assert (row["status"], row["worker_nonce"], row["worker_handshake"]) == ("in_progress", new, 1)
    spawn.assert_not_called()


def test_concurrent_identical_receipts_and_named_conflict(tmp_path):
    # S6(f): many terminal callbacks, one immutable receipt, ignored abandoned temp.
    root, output = tmp_path / "tracking", tmp_path / "out"
    output.mkdir()
    t.create(root, "naut_probe", {}, output, "probe")
    (root / "naut_probe" / ".terminal.abandoned.tmp").write_text("{")
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: t.finish(root, "naut_probe", "error"), range(32)))
    before = hashes(tmp_path)
    with pytest.raises(t.TrackingError, match="^conflicting terminal receipt$"):
        t.finish(root, "naut_probe", "cancelled")
    assert hashes(tmp_path) == before
    assert t.load(root, "naut_probe")["status"] == "error"
