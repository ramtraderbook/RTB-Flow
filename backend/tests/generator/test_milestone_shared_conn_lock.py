"""Live 2026-11-24: milestone recovery failed with `database is locked` every second for 5 h.

Milestone writes must not disturb unrelated shared transactions, even under
contention or cancellation. Persistent lock reporting is diagnostic only; the
original incident's lock holder remains unproven.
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
    storage = object.__new__(GeneratorStorage)
    storage._db = types.SimpleNamespace(_conn=shared, _path=path)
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
def test_failed_shared_write_does_not_poison_the_connection(tmp_path, name, monkeypatch):
    monkeypatch.setattr('backend.generator.storage.DEDICATED_BUSY_TIMEOUT_S', 0.1)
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


def test_dedicated_writer_is_not_blocked_after_a_failed_shared_claim(tmp_path, monkeypatch):
    monkeypatch.setattr('backend.generator.storage.DEDICATED_BUSY_TIMEOUT_S', 0.1)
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


def test_cancelled_claim_preserves_pending_shared_write(tmp_path, monkeypatch):
    async def scenario():
        shared, other, storage = await _setup(tmp_path)
        monkeypatch.setattr('backend.generator.storage.DEDICATED_BUSY_TIMEOUT_S', 0.1)
        try:
            await shared.execute("UPDATE generator_milestones SET terminal_reason='stop' WHERE run_id='r'")
            task = asyncio.create_task(GeneratorStorage.claim_milestone(storage, 'r', 'owner', lease_seconds=30))
            await asyncio.sleep(0.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await shared.commit()
            async with other.execute("SELECT terminal_reason FROM generator_milestones WHERE run_id='r'") as cursor:
                assert (await cursor.fetchone())[0] == 'stop'
        finally:
            await other.close()
            await shared.close()
    asyncio.run(scenario())


def test_cancelled_queued_claim_releases_dedicated_lock(tmp_path, monkeypatch):
    import threading
    async def scenario():
        shared, other, storage = await _setup(tmp_path)
        real_connect = aiosqlite.connect
        entered, release = threading.Event(), threading.Event()
        async def blocked_connect(*args, **kwargs):
            conn = await real_connect(*args, **kwargs)
            def barrier():
                entered.set()
                release.wait(5)
            asyncio.create_task(conn._execute(barrier))
            while not entered.is_set():
                await asyncio.sleep(0.001)
            return conn
        monkeypatch.setattr(aiosqlite, 'connect', blocked_connect)
        try:
            task = asyncio.create_task(GeneratorStorage.claim_milestone(storage, 'r', 'owner', lease_seconds=30))
            for _ in range(200):
                if entered.is_set():
                    break
                await asyncio.sleep(0.001)
            assert entered.is_set(), 'claim did not open a dedicated connection'
            await asyncio.sleep(0.01)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            await other.execute('BEGIN IMMEDIATE')
            await other.rollback()
        finally:
            release.set()
            await other.close()
            await shared.close()
    asyncio.run(scenario())


def test_persistent_lock_diagnostic_preserves_pending_write(tmp_path, monkeypatch):
    async def scenario():
        shared, other, storage = await _setup(tmp_path)
        routes, _, clock = _recovery_env(monkeypatch, sqlite3.OperationalError('database is locked'))
        routes._storage._db._conn = shared
        try:
            await routes.run_milestone_recovery_pass()
            clock['now'] += routes.MILESTONE_LOCK_HEAL_AFTER_S + 1
            await shared.execute("UPDATE generator_milestones SET terminal_reason='stop' WHERE run_id='r'")
            with _Capture(routes.logger) as caught:
                await routes.run_milestone_recovery_pass()
            assert any(r.levelname == 'CRITICAL' for r in caught.records)
            await shared.commit()
            async with other.execute("SELECT terminal_reason FROM generator_milestones WHERE run_id='r'") as cursor:
                assert (await cursor.fetchone())[0] == 'stop'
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


def test_persistent_lock_does_not_release_a_shared_transaction(monkeypatch):
    routes, conn, clock = _recovery_env(monkeypatch, sqlite3.OperationalError("database is locked"))
    asyncio.run(routes.run_milestone_recovery_pass())
    clock["now"] += routes.MILESTONE_LOCK_HEAL_AFTER_S - 1
    asyncio.run(routes.run_milestone_recovery_pass())
    assert conn.rollbacks == 0  # contention shorter than the threshold is left alone
    clock["now"] += 2
    with _Capture(routes.logger) as caught:
        asyncio.run(routes.run_milestone_recovery_pass())
    assert conn.rollbacks == 0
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


@pytest.mark.parametrize("error", [ValueError("boom"), ValueError("database is locked")])
def test_other_errors_never_touch_the_shared_connection(monkeypatch, error):
    routes, conn, clock = _recovery_env(monkeypatch, error)
    asyncio.run(routes.run_milestone_recovery_pass())
    clock["now"] += routes.MILESTONE_LOCK_HEAL_AFTER_S + 1
    asyncio.run(routes.run_milestone_recovery_pass())
    assert conn.rollbacks == 0 and routes._milestone_lock_since == {}


def test_non_lock_operational_error_resets_the_lock_timer(monkeypatch):
    # "no such column: blocked" contains "locked" but is not lock contention.
    routes, conn, clock = _recovery_env(monkeypatch, sqlite3.OperationalError("no such column: blocked"))
    routes._milestone_lock_since["stuck"] = clock["now"]
    asyncio.run(routes.run_milestone_recovery_pass())
    assert routes._milestone_lock_since == {}
