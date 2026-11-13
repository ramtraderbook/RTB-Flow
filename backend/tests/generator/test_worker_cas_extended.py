"""S1/S7(2): preserve worker failure ownership and message boundaries."""
import hashlib
import inspect

import aiosqlite
import pytest

from backend.generator.worker import _mark_run_failed


@pytest.mark.asyncio
@pytest.mark.parametrize("nonce", [None, "owner", "replacement"])
@pytest.mark.parametrize("caller", [None, "owner", "replacement"])
@pytest.mark.parametrize("handshake", [None, 0, 1])
@pytest.mark.parametrize("status", [
    "in_progress", "running", "completed", "stopped", "error", "failed", "interrupted",
])
async def test_failure_cas_matrix(tmp_path, nonce, caller, handshake, status):
    path = tmp_path / "worker.sqlite"
    async with aiosqlite.connect(path) as conn:
        await conn.execute("""CREATE TABLE generator_runs (
            run_id TEXT PRIMARY KEY, worker_nonce TEXT, worker_handshake INTEGER,
            status TEXT, error_message TEXT, completed_at TEXT, updated_at TEXT)""")
        original = ("run", nonce, handshake, status, "original", "old-end", "old-update")
        await conn.execute("INSERT INTO generator_runs VALUES (?,?,?,?,?,?,?)", original)
        await conn.commit()
        before = hashlib.sha256(path.read_bytes()).digest()
        message = "failure:" + "x" * 2000
        if caller is None:
            await _mark_run_failed(conn, "run", message)
        else:
            await _mark_run_failed(conn, "run", message, worker_nonce=caller)
        async with conn.execute("SELECT * FROM generator_runs") as cursor:
            after = await cursor.fetchone()
        changed = (
            nonce is None and caller is None and handshake in (None, 0)
        ) or (
            caller is not None and caller == nonce and status in ("in_progress", "running")
        )
        if changed:
            assert after[:3] == original[:3]
            assert after[3:5] == ("error", message[:2000])
            assert after[5] == after[6] and after[5] != "old-end"
        else:
            assert after == original
            assert hashlib.sha256(path.read_bytes()).digest() == before


def test_nonce_is_keyword_only():
    signature = inspect.signature(_mark_run_failed)
    signature.bind(None, "run", "failure")
    signature.bind(None, "run", "failure", worker_nonce="owner")
    with pytest.raises(TypeError):
        signature.bind(None, "run", "failure", "owner")
