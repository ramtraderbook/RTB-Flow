"""Live 2026-11-24: milestone recovery failed with `database is locked` every second for 5 h.

Mechanism reproduced here: a shared-connection write (claim_milestone's lease UPDATE)
fails while another connection holds the write lock. Without a rollback the shared
connection stays inside a transaction pinned to an old WAL snapshot; once anyone else
commits, every later write on that connection fails at once (SQLITE_BUSY_SNAPSHOT),
no matter the busy timeout, until the process restarts.
"""
import asyncio
import sqlite3
import types

import aiosqlite
import pytest

from backend.generator.storage import GeneratorStorage

SCHEMA = """CREATE TABLE generator_milestones (
    run_id TEXT PRIMARY KEY, state TEXT, lease_owner TEXT, lease_until TEXT,
    terminal_reason TEXT, state_version INTEGER DEFAULT 0, updated_at TEXT)"""


async def _open(path, busy_ms):
    conn = await aiosqlite.connect(path)
    await conn.execute("PRAGMA journal_mode=WAL;")
    await conn.execute(f"PRAGMA busy_timeout={busy_ms};")
    return conn


async def _setup(tmp_path):
    path = str(tmp_path / "lab.db")
    shared = await _open(path, 100)
    await shared.execute(SCHEMA)
    await shared.execute("INSERT INTO generator_milestones (run_id, state) VALUES ('r', 'GENERATING')")
    await shared.commit()
    other = await _open(path, 100)
    storage = types.SimpleNamespace(_db=types.SimpleNamespace(_conn=shared, _path=path))
    if hasattr(GeneratorStorage, "_shared_write"):
        storage._shared_write = lambda write: GeneratorStorage._shared_write(storage, write)
    return shared, other, storage


async def _contend_then_commit_elsewhere(storage, other, call):
    # Another writer (e.g. the generation worker) holds the write lock: the shared write fails.
    await other.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        await call()
    # The other writer commits; WAL moves past any snapshot the shared connection kept.
    await other.execute("UPDATE generator_milestones SET updated_at='x' WHERE run_id='r'")
    await other.commit()


@pytest.mark.parametrize("name", ["claim", "release", "exhaust"])
def test_failed_shared_write_does_not_poison_the_connection(tmp_path, name):
    async def scenario():
        shared, other, storage = await _setup(tmp_path)
        calls = {
            "claim": lambda: GeneratorStorage.claim_milestone(storage, "r", "owner", lease_seconds=30),
            "release": lambda: GeneratorStorage.release_milestone(storage, "r", "owner"),
            "exhaust": lambda: GeneratorStorage.mark_milestone_exhausted(storage, "r", "empty_shortlist"),
        }
        try:
            await _contend_then_commit_elsewhere(storage, other, calls[name])
            assert shared.in_transaction is False
            # The next attempt must succeed once the contention is gone (it failed forever before).
            await calls[name]()
            assert shared.in_transaction is False
        finally:
            await other.close()
            await shared.close()
    asyncio.run(scenario())


def test_dedicated_writer_is_not_blocked_after_a_failed_shared_claim(tmp_path):
    async def scenario():
        shared, other, storage = await _setup(tmp_path)
        try:
            await _contend_then_commit_elsewhere(
                storage, other, lambda: GeneratorStorage.claim_milestone(storage, "r", "owner", lease_seconds=30))
            # A dedicated BEGIN IMMEDIATE (persist_shortlist-style) must get the write lock.
            await other.execute("BEGIN IMMEDIATE")
            await other.execute("UPDATE generator_milestones SET state='SHORTLISTED' WHERE run_id='r'")
            await other.commit()
        finally:
            await other.close()
            await shared.close()
    asyncio.run(scenario())


class _FakeConn:
    def __init__(self):
        self.in_transaction = True
        self.rollbacks = 0

    async def rollback(self):
        self.rollbacks += 1
        self.in_transaction = False


class _Capture:
    """The project logger does not propagate, so caplog cannot see it: attach directly."""
    def __init__(self, logger):
        import logging
        self.records = []
        outer = self
        class Handler(logging.Handler):
            def emit(self, record):
                outer.records.append(record)
        self.handler, self.logger = Handler(), logger
    def __enter__(self):
        self.logger.addHandler(self.handler); return self
    def __exit__(self, *exc):
        self.logger.removeHandler(self.handler)


def _recovery_env(monkeypatch, error):
    from backend.api import generator_routes
    from backend.generator import milestone_runtime

    conn = _FakeConn()

    class Storage:
        _db = types.SimpleNamespace(_conn=conn)

        async def list_nonterminal_milestones(self):
            return ["stuck"]

    async def advance(coordinator, storage, run_id, owner):
        raise error

    clock = {"now": 1000.0}
    monkeypatch.setattr(generator_routes, "_storage", Storage())
    monkeypatch.setattr(generator_routes, "_milestone_coordinator", types.SimpleNamespace())
    monkeypatch.setattr(milestone_runtime, "advance_owned_milestone", advance)
    monkeypatch.setattr(generator_routes, "_recovery_clock", lambda: clock["now"])
    generator_routes._milestone_lock_since.clear()
    return generator_routes, conn, clock


def test_persistent_lock_releases_a_stuck_shared_transaction(monkeypatch):
    routes, conn, clock = _recovery_env(monkeypatch, sqlite3.OperationalError("database is locked"))
    asyncio.run(routes.run_milestone_recovery_pass())
    clock["now"] += routes.MILESTONE_LOCK_HEAL_AFTER_S - 1
    asyncio.run(routes.run_milestone_recovery_pass())
    assert conn.rollbacks == 0  # contention shorter than the threshold is left alone
    clock["now"] += 2
    with _Capture(routes.logger) as caught:
        asyncio.run(routes.run_milestone_recovery_pass())
    assert conn.rollbacks == 1
    assert any("persistent" in r.getMessage() and "stuck" in r.getMessage() for r in caught.records if r.levelname == "CRITICAL")


def test_persistent_lock_without_a_shared_transaction_only_reports(monkeypatch):
    routes, conn, clock = _recovery_env(monkeypatch, sqlite3.OperationalError("database is locked"))
    conn.in_transaction = False
    asyncio.run(routes.run_milestone_recovery_pass())
    clock["now"] += routes.MILESTONE_LOCK_HEAL_AFTER_S + 1
    with _Capture(routes.logger) as caught:
        asyncio.run(routes.run_milestone_recovery_pass())
    assert conn.rollbacks == 0
    assert [r.levelname for r in caught.records].count("CRITICAL") == 1


def test_other_errors_never_touch_the_shared_connection(monkeypatch):
    routes, conn, clock = _recovery_env(monkeypatch, ValueError("boom"))
    asyncio.run(routes.run_milestone_recovery_pass())
    clock["now"] += routes.MILESTONE_LOCK_HEAL_AFTER_S + 1
    asyncio.run(routes.run_milestone_recovery_pass())
    assert conn.rollbacks == 0 and routes._milestone_lock_since == {}
