"""Shared SQLite write transactions preserve independent coroutine work."""
import asyncio
import sqlite3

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
                await asyncio.sleep(0.05)
                assert not task.done()
            await task
            async with aiosqlite.connect(path) as other:
                async with other.execute('SELECT timestamp FROM metrics_history ORDER BY timestamp') as cur:
                    assert await cur.fetchall() == [(1,), (2,)]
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
