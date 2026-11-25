"""Shared SQLite write transactions preserve independent coroutine work."""
import asyncio
import sqlite3
import threading

import aiosqlite
import pytest

from backend.storage.database import Database


def test_database_method_serializes_and_rolls_back_failure(tmp_path):
    async def scenario():
        path = str(tmp_path / 'methods.db')
        db = Database(path)
        await db.connect()
        try:
            async with db.write_transaction() as conn:
                await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 1)")
                task = asyncio.create_task(db.insert_metrics('5m', {'timestamp': 2}))
                with pytest.raises(RuntimeError, match='write from a child task'):
                    await asyncio.wait_for(task, timeout=2)
            async with aiosqlite.connect(path) as other:
                async with other.execute('SELECT timestamp FROM metrics_history ORDER BY timestamp') as cur:
                    assert await cur.fetchall() == [(1,)]
            with pytest.raises(sqlite3.IntegrityError):
                await db.insert_aggressive_orders([
                    {'timestamp': 1, 'price': 1, 'quantity': 1, 'side': 'buy', 'category': 'a'},
                    {'timestamp': None, 'price': 1, 'quantity': 1, 'side': 'buy', 'category': 'a'},
                ])
            assert not db._conn.in_transaction
            async with aiosqlite.connect(path) as other:
                async with other.execute('SELECT count(*) FROM aggressive_orders') as cur:
                    assert await cur.fetchone() == (0,)
        finally:
            await db.close()
    asyncio.run(scenario())


def test_read_then_write_waits_for_foreign_writer(tmp_path):
    async def scenario():
        path = str(tmp_path / 'contention.db')
        db = Database(path)
        await db.connect()
        try:
            async with aiosqlite.connect(path) as other:
                await other.execute('BEGIN IMMEDIATE')
                await other.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 1)")

                async def write():
                    async with db.write_transaction() as conn:
                        async with conn.execute('SELECT count(*) FROM metrics_history') as cur:
                            await cur.fetchone()
                        await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 2)")

                task = asyncio.create_task(write())
                await asyncio.sleep(0.5)
                try:
                    assert not task.done()
                finally:
                    await other.commit()
                await task
                async with other.execute('SELECT timestamp FROM metrics_history ORDER BY timestamp') as cur:
                    assert await cur.fetchall() == [(1,), (2,)]
        finally:
            await db.close()
    asyncio.run(scenario())


@pytest.mark.asyncio
async def test_begin_retries_transient_reader_first_lock(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'reader.db'))
    await db.connect()
    try:
        conn = db._conn
        original = conn.execute
        async with original('SELECT 1 UNION ALL SELECT 2') as reader:
            assert tuple(await reader.fetchone()) == (1,)
            attempts = 0

            async def execute(sql, *args):
                nonlocal attempts
                if sql == 'BEGIN IMMEDIATE':
                    attempts += 1
                    if attempts == 1:
                        await reader.close()
                        error = sqlite3.OperationalError('database is locked')
                        error.sqlite_errorcode = sqlite3.SQLITE_BUSY_SNAPSHOT
                        raise error
                return await original(sql, *args)

            with monkeypatch.context() as patch:
                patch.setattr(conn, 'execute', execute)
                async with db.write_transaction() as tx:
                    await tx.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 42)")
            assert attempts == 2
        async with conn.execute('SELECT timestamp FROM metrics_history') as cur:
            assert [tuple(row) for row in await cur.fetchall()] == [(42,)]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_begin_retries_real_wal_reader_snapshot(tmp_path, monkeypatch):
    path = str(tmp_path / 'snapshot.db')
    db = Database(path)
    await db.connect()
    try:
        async with db.write_transaction() as tx:
            await tx.execute('CREATE TABLE snapshot_probe (n INTEGER PRIMARY KEY)')
            await tx.execute('INSERT INTO snapshot_probe VALUES (1), (2), (3)')
        conn = db._conn
        original = conn.execute
        async with original('SELECT n FROM snapshot_probe ORDER BY n') as reader:
            assert (await reader.fetchone())[0] == 1
            async with aiosqlite.connect(path) as other:
                await other.execute('INSERT INTO snapshot_probe VALUES (4)')
                await other.commit()
            errors = []

            async def execute(sql, *args):
                try:
                    return await original(sql, *args)
                except sqlite3.OperationalError as exc:
                    if sql == 'BEGIN IMMEDIATE':
                        errors.append(exc.sqlite_errorcode)
                        await reader.fetchall()
                    raise

            with monkeypatch.context() as patch:
                patch.setattr(conn, 'execute', execute)
                async with db.write_transaction() as tx:
                    await tx.execute('INSERT INTO snapshot_probe VALUES (5)')
            assert errors == [sqlite3.SQLITE_BUSY_SNAPSHOT]
        async with original('SELECT n FROM snapshot_probe ORDER BY n') as rows:
            assert [row[0] for row in await rows.fetchall()] == [1, 2, 3, 4, 5]
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_begin_retries_immediate_busy_from_reader_first_conflict(tmp_path, monkeypatch):
    # An open read on this connection makes SQLite skip the busy handler: plain
    # SQLITE_BUSY comes back at once while another writer briefly holds the lock.
    db = Database(str(tmp_path / 'fast-busy.db'))
    await db.connect()
    try:
        conn = db._conn
        original = conn.execute
        attempts = 0

        async def execute(sql, *args):
            nonlocal attempts
            if sql == 'BEGIN IMMEDIATE':
                attempts += 1
                if attempts == 1:
                    error = sqlite3.OperationalError('database is locked')
                    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                    raise error
            return await original(sql, *args)

        with monkeypatch.context() as patch:
            patch.setattr(conn, 'execute', execute)
            async with db.write_transaction() as tx:
                await tx.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 43)")
        assert attempts == 2
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_begin_retry_is_not_suppressed_by_time_spent_queued(tmp_path, monkeypatch):
    # The BUSY itself is immediate; the time before it was spent waiting in the
    # worker queue, which must not count as the busy handler having waited.
    from backend.storage import database
    monkeypatch.setattr(database, '_BUSY_HANDLER_WAITED_S', 0.5)
    db = Database(str(tmp_path / 'queued-busy.db'))
    await db.connect()
    try:
        conn = db._conn
        original = conn.execute
        attempts = 0

        async def execute(sql, *args):
            nonlocal attempts
            if sql == 'BEGIN IMMEDIATE':
                attempts += 1
                if attempts == 1:
                    await asyncio.sleep(0.2)  # queued behind other work, then BUSY at once
                    error = sqlite3.OperationalError('database is locked')
                    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                    raise error
            return await original(sql, *args)

        with monkeypatch.context() as patch:
            patch.setattr(conn, 'execute', execute)
            async with db.write_transaction() as tx:
                await tx.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 44)")
        assert attempts == 2
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_immediate_sqlite_busy_after_a_long_queue_still_retries(monkeypatch):
    from types import SimpleNamespace
    from backend.storage import database

    now = 0.0
    attempts = 0

    async def execute(sql):
        nonlocal now, attempts
        assert sql == "BEGIN IMMEDIATE"
        attempts += 1
        if attempts == 1:
            now = 10.1  # queued behind other work; SQLite itself answered at once
            error = sqlite3.OperationalError("database is locked")
            error.sqlite_errorcode = sqlite3.SQLITE_BUSY
            error.rtb_sqlite_seconds = 0.0
            raise error

    monkeypatch.setattr(database, "time", SimpleNamespace(monotonic=lambda: now))
    await database._begin_immediate(SimpleNamespace(execute=execute, in_transaction=False))
    assert attempts == 2


@pytest.mark.asyncio
async def test_worker_errors_carry_the_time_spent_inside_sqlite(tmp_path):
    db = Database(str(tmp_path / "timed.db"))
    await db.connect()
    try:
        async with db.write_transaction():  # installs the worker hook, as every write path does
            pass
        with pytest.raises(sqlite3.OperationalError) as info:
            await db._conn.execute("SELECT * FROM no_such_table")
        assert 0 <= info.value.rtb_sqlite_seconds < 1
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_short_busy_timeout_full_wait_is_not_repeated(tmp_path):
    path = str(tmp_path / 'short-timeout.db')
    db = Database(path)
    await db.connect()
    try:
        conn = db._conn
        await conn.execute('PRAGMA busy_timeout = 100')
        original = conn.execute
        attempts = 0

        async def counting(sql, *args):
            nonlocal attempts
            if sql == 'BEGIN IMMEDIATE':
                attempts += 1
            return await original(sql, *args)

        conn.execute = counting
        async with aiosqlite.connect(path) as other:
            await other.execute('BEGIN IMMEDIATE')
            try:
                with pytest.raises(sqlite3.OperationalError, match='database is locked'):
                    async with db.write_transaction():
                        pytest.fail('body must not run')
            finally:
                await other.rollback()
        assert attempts == 1
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_zero_busy_timeout_still_retries_an_immediate_busy(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'zero-timeout.db'))
    await db.connect()
    try:
        conn = db._conn
        await conn.execute('PRAGMA busy_timeout = 0')
        original = conn.execute
        attempts = 0

        async def execute(sql, *args):
            nonlocal attempts
            if sql == 'BEGIN IMMEDIATE':
                attempts += 1
                if attempts == 1:
                    error = sqlite3.OperationalError('database is locked')
                    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                    error.rtb_sqlite_seconds = 0.0
                    raise error
            return await original(sql, *args)

        with monkeypatch.context() as patch:
            patch.setattr(conn, 'execute', execute)
            async with db.write_transaction() as tx:
                await tx.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 45)")
        assert attempts == 2
    finally:
        await db.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("code, dict_rows, expected_reads", [
    (sqlite3.SQLITE_BUSY_SNAPSHOT, False, 0),
    (sqlite3.SQLITE_BUSY, True, 1),
])
async def test_busy_timeout_lookup_does_not_block_retry(tmp_path, monkeypatch, code, dict_rows, expected_reads):
    db = Database(str(tmp_path / "busy-lookup.db"))
    await db.connect()
    try:
        conn = db._conn
        if dict_rows:
            conn.row_factory = lambda cur, row: dict(zip((col[0] for col in cur.description), row))
        original = conn.execute
        attempts = reads = 0

        async def execute(sql, *args):
            nonlocal attempts, reads
            if sql == "BEGIN IMMEDIATE":
                attempts += 1
                if attempts == 1:
                    exc = sqlite3.OperationalError("database is locked")
                    exc.sqlite_errorcode = code
                    exc.rtb_sqlite_seconds = 0.0
                    raise exc
            elif sql == "PRAGMA busy_timeout":
                reads += 1
            return await original(sql, *args)

        monkeypatch.setattr(conn, "execute", execute)
        async with db.write_transaction() as tx:
            await tx.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 46)")
        assert (attempts, reads) == (2, expected_reads)
        async with original("SELECT COUNT(*) AS n FROM metrics_history") as cur:
            row = await cur.fetchone()
        assert (row["n"] if dict_rows else row[0]) == 1
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_begin_does_not_retry_after_busy_timeout_from_another_writer(tmp_path, monkeypatch):
    db = Database(str(tmp_path / 'foreign.db'))
    await db.connect()
    try:
        conn = db._conn
        original = conn.execute
        attempts = 0

        async def execute(sql, *args):
            nonlocal attempts
            if sql == 'BEGIN IMMEDIATE':
                attempts += 1
                await asyncio.sleep(0.05)  # the busy handler waited for the other writer
                error = sqlite3.OperationalError('database is locked')
                error.sqlite_errorcode = sqlite3.SQLITE_BUSY
                raise error
            return await original(sql, *args)

        from backend.storage import database
        monkeypatch.setattr(database, '_BUSY_HANDLER_WAITED_S', 0.01)
        with monkeypatch.context() as patch:
            patch.setattr(conn, 'execute', execute)
            with pytest.raises(sqlite3.OperationalError, match='database is locked'):
                async with db.write_transaction():
                    pytest.fail('body must not run')
        assert attempts == 1
    finally:
        await db.close()


def test_write_transaction_rolls_back_failed_unit_and_allows_next_writer(tmp_path):
    async def scenario():
        path = str(tmp_path / 'writes.db')
        db = Database(path)
        await db.connect()
        try:
            async with db.write_transaction() as conn:
                await conn.execute('CREATE TABLE test_writes (id INTEGER PRIMARY KEY)')
                await conn.execute('INSERT INTO test_writes VALUES (1)')
            with pytest.raises(sqlite3.IntegrityError):
                async with db.write_transaction() as conn:
                    await conn.execute('INSERT INTO test_writes VALUES (2)')
                    await conn.execute('INSERT INTO test_writes VALUES (1)')
            assert not db._conn.in_transaction
            async with db.write_transaction() as conn:
                await conn.execute('INSERT INTO test_writes VALUES (3)')
            async with aiosqlite.connect(path) as other:
                async with other.execute('SELECT id FROM test_writes ORDER BY id') as cursor:
                    assert await cursor.fetchall() == [(1,), (3,)]
        finally:
            await db.close()
    asyncio.run(scenario())


def test_serialization_and_nested_transactions(tmp_path):
    async def scenario():
        db = Database(str(tmp_path / 'serial.db'))
        await db.connect()
        try:
            async with db.write_transaction() as conn:
                await conn.execute('CREATE TABLE writes (value TEXT)')
            entered = asyncio.Event()
            release = asyncio.Event()
            async def writer(name):
                async with db.write_transaction() as conn:
                    await conn.execute('INSERT INTO writes VALUES (?)', (name + '1',))
                    if name == 'a':
                        entered.set()
                        await release.wait()
                    async with db.write_transaction() as nested:
                        assert nested is conn
                        await nested.execute('INSERT INTO writes VALUES (?)', (name + '2',))
            first = asyncio.create_task(writer('a'))
            await entered.wait()
            second = asyncio.create_task(writer('b'))
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(first, second)
            with pytest.raises(ValueError):
                async with db.write_transaction() as conn:
                    await conn.execute("INSERT INTO writes VALUES ('bad1')")
                    async with db.write_transaction() as nested:
                        await nested.execute("INSERT INTO writes VALUES ('bad2')")
                        raise ValueError('failure')
            assert not db._conn.in_transaction
            async with db._conn.execute('SELECT value FROM writes ORDER BY rowid') as cur:
                assert await cur.fetchall() == [('a1',), ('a2',), ('b1',), ('b2',)]
        finally:
            await db.close()
    asyncio.run(scenario())


def test_cancelled_queued_insert_is_rolled_back(tmp_path):
    async def scenario():
        path = str(tmp_path / 'queued-cancel.db')
        db = Database(path)
        await db.connect()
        started = threading.Event()
        release = threading.Event()

        def block_worker():
            started.set()
            if not release.wait(10):
                raise RuntimeError('worker was not released')
            return 1

        try:
            await db._conn.create_function('block_worker', 0, block_worker)
            blocker = asyncio.create_task(db._conn.execute('SELECT block_worker()'))
            assert await asyncio.to_thread(started.wait, 5)
            writer = asyncio.create_task(db.insert_metrics('5m', {'timestamp': 123}))
            await asyncio.sleep(0)  # INSERT is queued behind the SELECT.
            assert db._write_lock.locked()
            writer.cancel()
            await asyncio.sleep(0)
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await writer
            await blocker
            assert not db._write_lock.locked()
            # Drain the worker even if the writer released its lock too early.
            await db._conn.execute('SELECT 1')
            assert not db._conn.in_transaction
            async with aiosqlite.connect(path) as other:
                await other.execute('BEGIN IMMEDIATE')
                await other.rollback()
            await db.insert_metrics('5m', {'timestamp': 456})
            async with aiosqlite.connect(path) as other:
                async with other.execute('SELECT timestamp FROM metrics_history') as cur:
                    assert await cur.fetchall() == [(456,)]
        finally:
            release.set()
            await db.close()
    asyncio.run(scenario())


def test_cancellation_with_queued_close_preserves_original(tmp_path):
    async def scenario():
        path = str(tmp_path / 'queued-close.db')
        db = Database(path)
        await db.connect()
        started = threading.Event()
        release = threading.Event()

        def block_worker():
            started.set()
            if not release.wait(10):
                raise RuntimeError('worker was not released')
            return 1

        try:
            await db._conn.create_function('block_worker', 0, block_worker)
            blocker = asyncio.create_task(db._conn.execute('SELECT block_worker()'))
            assert await asyncio.to_thread(started.wait, 5)
            writer = asyncio.create_task(db.insert_metrics('5m', {'timestamp': 123}))
            await asyncio.sleep(0)  # Queue INSERT.
            assert db._write_lock.locked()
            closer = asyncio.create_task(db.close())
            await asyncio.sleep(0)  # Queue close after INSERT.
            writer.cancel('original cancellation')
            await asyncio.sleep(0)  # Begin rollback cleanup after close.
            await asyncio.sleep(0)  # Queue rollback on the worker.
            release.set()
            with pytest.raises(asyncio.CancelledError, match='original cancellation'):
                await writer
            await closer
            await blocker
            assert not db._write_lock.locked()
        finally:
            release.set()
            await db.close()
    asyncio.run(scenario())


def test_cancellation_during_closed_connection_preserves_original(tmp_path):
    async def scenario():
        db = Database(str(tmp_path / 'closed.db'))
        await db.connect()
        entered = asyncio.Event()

        async def writer():
            async with db.write_transaction():
                entered.set()
                await asyncio.Event().wait()

        task = asyncio.create_task(writer())
        await entered.wait()
        await db.close()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not db._write_lock.locked()
    asyncio.run(scenario())


def test_cancellation_inside_and_waiting_for_lock(tmp_path):
    async def scenario():
        path = str(tmp_path / 'cancel.db')
        db = Database(path)
        await db.connect()
        try:
            async with db.write_transaction() as conn:
                await conn.execute('CREATE TABLE writes (value TEXT)')
            entered = asyncio.Event()
            async def holding():
                async with db.write_transaction() as conn:
                    await conn.execute("INSERT INTO writes VALUES ('cancelled')")
                    entered.set()
                    await asyncio.Event().wait()
            owner = asyncio.create_task(holding())
            await entered.wait()
            async def waiting():
                async with db.write_transaction() as conn:
                    await conn.execute("INSERT INTO writes VALUES ('waiting')")
            queued = asyncio.create_task(waiting())
            await asyncio.sleep(0)
            queued.cancel()
            with pytest.raises(asyncio.CancelledError):
                await queued
            owner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await owner
            assert not db._conn.in_transaction
            async with aiosqlite.connect(path) as other:
                await other.execute('BEGIN IMMEDIATE')
                await other.rollback()
            await waiting()
            entered.clear()
            release = asyncio.Event()
            async def committing_owner():
                async with db.write_transaction() as conn:
                    await conn.execute("INSERT INTO writes VALUES ('committed')")
                    entered.set()
                    await release.wait()
            owner = asyncio.create_task(committing_owner())
            await entered.wait()
            queued = asyncio.create_task(waiting())
            await asyncio.sleep(0)
            queued.cancel()
            with pytest.raises(asyncio.CancelledError):
                await queued
            release.set()
            await owner
            assert not db._conn.in_transaction
            async with aiosqlite.connect(path) as other:
                await other.execute('BEGIN IMMEDIATE')
                await other.rollback()
                async with other.execute('SELECT value FROM writes') as cur:
                    assert await cur.fetchall() == [('waiting',), ('committed',)]
        finally:
            await db.close()
    asyncio.run(scenario())
