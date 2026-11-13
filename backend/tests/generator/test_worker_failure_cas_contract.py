import hashlib

import aiosqlite
import pytest

from backend.generator.worker import _mark_run_failed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "nonce,handshake,status,caller,changes",
    [
        (None, 0, "in_progress", None, True),
        (None, 1, "in_progress", None, False),
        ("owner", 0, "in_progress", None, False),
        ("owner", 1, "in_progress", "owner", True),
        ("owner", 1, "running", "owner", True),
        ("owner", 1, "in_progress", "other", False),
        ("owner", 1, "completed", "owner", False),
    ],
)
async def test_failure_write_preserves_ownership(
    tmp_path, nonce, handshake, status, caller, changes
):
    path = tmp_path / "worker.sqlite"
    async with aiosqlite.connect(path) as conn:
        await conn.execute(
            """CREATE TABLE generator_runs (
                run_id TEXT PRIMARY KEY, worker_nonce TEXT,
                worker_handshake INTEGER, status TEXT,
                error_message TEXT, completed_at TEXT, updated_at TEXT
            )"""
        )
        await conn.execute(
            "INSERT INTO generator_runs VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("run", nonce, handshake, status, "original", None, None),
        )
        await conn.commit()
        before = hashlib.sha256(path.read_bytes()).digest()

        await _mark_run_failed(
            conn, "run", "failure", worker_nonce=caller
        )

        async with conn.execute(
            "SELECT status, error_message FROM generator_runs"
        ) as cursor:
            assert await cursor.fetchone() == (
                ("error", "failure") if changes
                else (status, "original")
            )
        if not changes:
            assert hashlib.sha256(path.read_bytes()).digest() == before
