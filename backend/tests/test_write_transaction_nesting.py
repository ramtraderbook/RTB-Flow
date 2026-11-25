"""T5 (S4): nested units, child tasks, shared lock per connection, Data-style load."""
import asyncio
import sqlite3
import time

import aiosqlite
import pytest
import pytest_asyncio

from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database


def _metric(ts):
    return {"timestamp": ts, "delta": 1.0}


async def _count(path, ts=None):
    async with aiosqlite.connect(path) as other:
        if ts is None:
            q, args = "SELECT COUNT(*) FROM metrics_history", ()
        else:
            q, args = "SELECT COUNT(*) FROM metrics_history WHERE timestamp=?", (ts,)
        async with other.execute(q, args) as cur:
            return (await cur.fetchone())[0]


async def _stop_flag(path, run_id="r1"):
    async with aiosqlite.connect(path) as other:
        async with other.execute("SELECT stop_requested FROM generator_runs WHERE run_id=?", (run_id,)) as cur:
            return (await cur.fetchone())[0]


@pytest_asyncio.fixture
async def env(tmp_path):
    path = str(tmp_path / "nest.db")
    db = Database(path)
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()
    async with db._conn.execute("PRAGMA table_info(generator_runs)") as cur:
        columns = await cur.fetchall()
    values = {"run_id": "r1", "run_type": "llm", "status": "running"}
    for _, name, kind, notnull, default, _pk in columns:
        if notnull and default is None and name not in values:
            values[name] = 0 if any(t in (kind or "").upper() for t in ("INT", "REAL")) else "x"
    await db._conn.execute(
        f"INSERT INTO generator_runs ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()))
    await db._conn.commit()
    yield path, db, storage
    await db.close()


@pytest.mark.asyncio
async def test_failed_outer_unit_rolls_back_a_nested_generator_write(env):
    path, db, storage = env
    with pytest.raises(ValueError):
        async with db.write_transaction():
            await db.insert_metrics("5m", _metric(1))
            assert await storage.request_llm_stop("r1") is True
            raise ValueError("outer fails after the nested write")
    assert await _count(path, 1) == 0
    assert await _stop_flag(path) == 0  # the nested write must not have committed the outer unit
    assert db._conn.in_transaction is False


@pytest.mark.asyncio
async def test_a_failed_nested_write_rolls_back_only_itself(env):
    path, db, storage = env

    async def bad_nested():
        async with db.write_transaction() as conn:
            await conn.execute("UPDATE generator_runs SET stop_requested=1 WHERE run_id='r1'")
            raise RuntimeError("inner fails")

    async with db.write_transaction():
        await db.insert_metrics("5m", _metric(2))
        with pytest.raises(RuntimeError):
            await bad_nested()
        await db.insert_metrics("5m", _metric(3))
    assert await _count(path, 2) == 1 and await _count(path, 3) == 1
    assert await _stop_flag(path) == 0
    assert db._conn.in_transaction is False


@pytest.mark.asyncio
async def test_sqlite_transaction_rollback_aborts_outer_unit(env):
    path, db, _storage = env
    with pytest.raises(RuntimeError, match="write unit aborted"):
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            with pytest.raises(sqlite3.IntegrityError):
                async with db.write_transaction() as nested:
                    await nested.execute("INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)")
            await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 3)")
    assert await _count(path) == 0
    assert db._conn.in_transaction is False


@pytest.mark.asyncio
async def test_aborted_unit_rejects_later_nested_entry(env):
    path, db, _storage = env
    with pytest.raises(RuntimeError, match="write unit aborted"):
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            with pytest.raises(sqlite3.IntegrityError):
                async with db.write_transaction() as nested:
                    await nested.execute("INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)")
            with pytest.raises(RuntimeError, match="write unit aborted"):
                async with db.write_transaction():
                    pytest.fail("aborted unit accepted a nested write")
    assert await _count(path) == 0


@pytest.mark.asyncio
async def test_swallowed_abort_cannot_autocommit_cte(env):
    path, db, _storage = env
    with pytest.raises(RuntimeError, match="write unit aborted"):
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            async with db.write_transaction():
                with pytest.raises(sqlite3.IntegrityError):
                    await conn.execute("INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)")
                await conn.execute("WITH n AS (SELECT 3) INSERT INTO metrics_history (timeframe, timestamp) SELECT '5m', * FROM n")
    assert await _count(path) == 0
    async with db.write_transaction():
        await db.insert_metrics("5m", _metric(4))
    assert await _count(path, 4) == 1


@pytest.mark.asyncio
async def test_child_task_cannot_write_after_abort(env):
    path, db, _storage = env

    async def child(conn):
        await conn.execute("WITH n AS (SELECT 3) INSERT INTO metrics_history (timeframe, timestamp) SELECT '5m', * FROM n")

    with pytest.raises(RuntimeError, match="write unit aborted"):
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            with pytest.raises(sqlite3.IntegrityError):
                await conn.execute("INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)")
            with pytest.raises(RuntimeError, match="write unit aborted"):
                await asyncio.gather(child(conn))
    assert await _count(path) == 0
    assert db._conn.in_transaction is False


@pytest.mark.asyncio
async def test_child_task_outliving_an_aborted_unit_cannot_write(env):
    path, db, _storage = env
    go = asyncio.Event()

    async def late_child(conn):
        await go.wait()
        await conn.execute("WITH n AS (SELECT 7) INSERT INTO metrics_history (timeframe, timestamp) SELECT '5m', * FROM n")

    with pytest.raises(RuntimeError, match="write unit aborted"):
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            late = asyncio.create_task(late_child(conn))
            with pytest.raises(sqlite3.IntegrityError):
                await conn.execute("INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)")
    go.set()
    with pytest.raises(RuntimeError, match="write unit aborted"):
        await late
    assert await _count(path) == 0


@pytest.mark.asyncio
async def test_child_released_while_abort_is_still_queued_cannot_write(env):
    import threading
    path, db, _storage = env
    release = threading.Event()
    gate = asyncio.Event()
    await db._conn.create_function("block_worker", 0, lambda: int(release.wait(5)))
    asyncio.get_running_loop().call_later(0.3, release.set)

    async def child(conn):
        await gate.wait()
        await conn.execute("WITH n AS (SELECT 7) INSERT INTO metrics_history (timeframe, timestamp) SELECT '5m', * FROM n")

    with pytest.raises(RuntimeError, match="write unit aborted"):
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            blocker = asyncio.ensure_future(conn.execute("SELECT block_worker()"))
            await asyncio.sleep(0.05)
            late = asyncio.create_task(child(conn))
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(conn.execute(
                    "INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)"), timeout=0.05)
            gate.set()
    await blocker
    with pytest.raises(RuntimeError, match="write unit aborted"):
        await late
    assert await _count(path) == 0


@pytest.mark.asyncio
async def test_child_outliving_a_failed_unit_cannot_write(env):
    path, db, _storage = env
    go = asyncio.Event()

    async def late_child(conn):
        await go.wait()
        await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 8)")

    with pytest.raises(ValueError, match="body failed"):
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 1)")
            late = asyncio.create_task(late_child(conn))
            raise ValueError("body failed")
    go.set()
    with pytest.raises(RuntimeError, match="write unit aborted"):
        await late
    assert await _count(path) == 0


@pytest.mark.asyncio
async def test_late_child_cannot_open_new_unit_after_sqlite_abort(env):
    path, db, _ = env
    go = asyncio.Event()

    async def child():
        await go.wait()
        await db.insert_metrics("5m", _metric(8))

    with pytest.raises(RuntimeError, match="write unit aborted"):
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            late = asyncio.create_task(child())
            with pytest.raises(sqlite3.IntegrityError):
                await conn.execute("INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)")
    go.set()
    (result,) = await asyncio.gather(late, return_exceptions=True)
    assert await _count(path) == 0
    assert isinstance(result, RuntimeError) and "write unit aborted" in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("followup", [
    "INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 8)",
    "WITH n AS (SELECT 8) INSERT INTO metrics_history (timeframe, timestamp) SELECT '5m', * FROM n",
], ids=["implicit-transaction", "cte-autocommit"])
async def test_children_released_at_exit_cannot_hide_or_escape_rollback(env, followup):
    path, db, _ = env
    go = asyncio.Event()

    async def submit(conn, sql, ready):
        ready.set()
        await go.wait()
        await conn.execute(sql)

    error = None
    try:
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            abort_ready, write_ready = asyncio.Event(), asyncio.Event()
            aborter = asyncio.create_task(submit(
                conn, "INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)", abort_ready))
            await abort_ready.wait()
            writer = asyncio.create_task(submit(conn, followup, write_ready))
            await write_ready.wait()
            go.set()
    except RuntimeError as exc:
        error = exc
    await asyncio.gather(aborter, writer, return_exceptions=True)
    if error is None:
        assert await _count(path, 1) == 1
    else:
        assert "write unit aborted" in str(error)
        assert await _count(path) == 0


@pytest.mark.asyncio
async def test_late_child_can_write_when_commit_won_cancellation(env, monkeypatch):
    from backend.storage import database

    path, db, _ = env
    committed, finish, go = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = database._commit_unless_aborted

    async def pause_after_commit(*args):
        await original(*args)
        committed.set()
        await finish.wait()

    async def late_writer():
        await go.wait()
        await db.insert_metrics("5m", _metric(8))

    monkeypatch.setattr(database, "_commit_unless_aborted", pause_after_commit)
    children = []

    async def owner():
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 1)")
            children.append(asyncio.create_task(late_writer()))

    task = asyncio.create_task(owner())
    await asyncio.wait_for(committed.wait(), timeout=5)
    task.cancel()
    finish.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await _count(path, 1) == 1
    go.set()
    await asyncio.wait_for(children[0], timeout=5)
    assert await _count(path, 8) == 1


@pytest.mark.asyncio
async def test_nested_rollback_keeps_the_original_error(env):
    import threading
    path, db, _storage = env
    release = threading.Event()
    await db._conn.create_function("block_worker", 0, lambda: int(release.wait(5)))
    asyncio.get_running_loop().call_later(0.3, release.set)
    with pytest.raises(asyncio.TimeoutError):
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            async with db.write_transaction() as nested:
                blocker = asyncio.ensure_future(nested.execute("SELECT block_worker()"))
                await asyncio.sleep(0.05)
                await asyncio.wait_for(nested.execute(
                    "INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)"), timeout=0.05)
    await blocker
    assert await _count(path) == 0
    assert db._conn.in_transaction is False


@pytest.mark.asyncio
async def test_cancellation_during_commit_cleanup_stays_a_cancellation(env):
    import threading
    path, db, _storage = env
    release = threading.Event()
    await db._conn.create_function("block_worker", 0, lambda: int(release.wait(5)))
    entered = asyncio.Event()

    async def owner():
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            blocker = asyncio.ensure_future(conn.execute("SELECT block_worker()"))
            await asyncio.sleep(0.05)
            aborter = asyncio.ensure_future(conn.execute(
                "INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)"))
            await asyncio.sleep(0)
            entered.set()
        await asyncio.gather(blocker, aborter, return_exceptions=True)

    task = asyncio.create_task(owner())
    await entered.wait()
    await asyncio.sleep(0.05)  # the owner is now waiting on the queued commit
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await _count(path) == 0
    assert db._conn.in_transaction is False


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["execute", "execute_insert", "execute_fetchall"])
async def test_child_of_failed_savepoint_cannot_write_into_outer(env, method):
    path, db, _storage = env
    go = asyncio.Event()

    async def child(conn):
        await go.wait()
        await getattr(conn, method)("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 9)")

    async with db.write_transaction() as conn:
        await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 1)")
        try:
            async with db.write_transaction() as nested:
                late = asyncio.create_task(child(nested))
                raise ValueError("nested fails")
        except ValueError:
            pass
        go.set()
        with pytest.raises(RuntimeError, match="savepoint"):
            await late
    assert await _count(path, 1) == 1
    assert await _count(path, 9) == 0


@pytest.mark.asyncio
async def test_child_under_another_connections_scope_still_sees_the_failed_savepoint(env, tmp_path):
    path, db, _storage = env
    other = Database(str(tmp_path / "other.db"))
    await other.connect()
    go = asyncio.Event()

    async def child(conn):
        await go.wait()
        await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 9)")

    try:
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 1)")
            try:
                async with db.write_transaction():
                    async with other.write_transaction():
                        async with other.write_transaction():
                            late = asyncio.create_task(child(conn))
                    raise ValueError("nested fails")
            except ValueError:
                pass
            go.set()
            with pytest.raises(RuntimeError, match="savepoint"):
                await late
    finally:
        await other.close()
    assert await _count(path, 1) == 1
    assert await _count(path, 9) == 0


@pytest.mark.asyncio
async def test_child_can_close_a_cursor_opened_inside_a_failed_savepoint(env):
    path, db, _storage = env
    go = asyncio.Event()
    opened = asyncio.Event()

    async def child(conn):
        cursor = await conn.execute("SELECT 1")
        opened.set()
        await go.wait()
        await cursor.close()

    async with db.write_transaction() as conn:
        await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 1)")
        try:
            async with db.write_transaction() as nested:
                late = asyncio.create_task(child(nested))
                await opened.wait()
                raise ValueError("nested fails")
        except ValueError:
            pass
        go.set()
        await late
    assert await _count(path, 1) == 1


@pytest.mark.asyncio
async def test_inner_unit_of_another_connection_does_not_hide_this_units_abort(env, tmp_path):
    path, db, _storage = env
    other = Database(str(tmp_path / "other-unit.db"))
    await other.connect()
    try:
        with pytest.raises(RuntimeError, match="write unit aborted"):
            async with db.write_transaction() as conn:
                await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
                async with other.write_transaction():
                    with pytest.raises(sqlite3.IntegrityError):
                        await conn.execute("INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)")
                    with pytest.raises(RuntimeError, match="write unit aborted"):
                        await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 3)")
    finally:
        await other.close()
    assert await _count(path) == 0


@pytest.mark.asyncio
async def test_failed_release_does_not_commit_nested_insert(env):
    path, db, _storage = env
    try:
        async with db.write_transaction():
            with pytest.raises(sqlite3.OperationalError):
                async with db.write_transaction() as tx:
                    pending = await tx.execute(
                        "INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 91) RETURNING id")
            await pending.close()
    except RuntimeError as exc:
        assert "write unit aborted" in str(exc)
    assert await _count(path, 91) == 0


@pytest.mark.asyncio
async def test_cursor_cleanup_does_not_mask_cancellation_after_sqlite_abort(env):
    path, db, _storage = env

    async def owner():
        async with db.write_transaction() as tx:
            await tx.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 91)")
            async with tx.execute("SELECT 1"):
                with pytest.raises(sqlite3.IntegrityError):
                    await tx.execute(
                        "INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 92)")
                asyncio.current_task().cancel()
                await asyncio.sleep(0)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.create_task(owner())
    assert await _count(path) == 0


@pytest.mark.asyncio
async def test_cancelled_queued_abort_cannot_report_success(env):
    import threading
    path, db, _storage = env
    release = threading.Event()
    await db._conn.create_function("block_worker", 0, lambda: int(release.wait(5)))
    asyncio.get_running_loop().call_later(0.3, release.set)
    with pytest.raises(RuntimeError, match="write unit aborted"):
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 1)")
            blocker = asyncio.ensure_future(conn.execute("SELECT block_worker()"))
            await asyncio.sleep(0.05)  # the blocker occupies the worker first
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(conn.execute(
                    "INSERT OR ROLLBACK INTO metrics_history (id, timeframe, timestamp) VALUES (1, '5m', 2)"), timeout=0.05)
    await blocker
    assert await _count(path) == 0
    assert db._conn.in_transaction is False


@pytest.mark.asyncio
async def test_child_write_is_rejected_without_affecting_parent(env):
    path, db, _storage = env
    async with db.write_transaction():
        await db.insert_metrics("5m", _metric(1))
        with pytest.raises(RuntimeError, match="write from a child task"):
            await asyncio.wait_for(asyncio.create_task(db.insert_metrics("5m", _metric(4))), timeout=2)
        await db.insert_metrics("5m", _metric(3))
    assert await _count(path, 1) == 1
    assert await _count(path, 3) == 1
    assert await _count(path, 4) == 0


@pytest.mark.asyncio
async def test_child_task_that_outlives_its_unit_waits_its_turn(env):
    path, db, _storage = env
    go = asyncio.Event()

    async def late_writer():
        await go.wait()
        await db.insert_metrics("5m", _metric(5))

    async with db.write_transaction():
        late = asyncio.create_task(late_writer())
    holder_in = asyncio.Event()
    holder_out = asyncio.Event()

    async def holder():
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 6)")
            holder_in.set()
            await holder_out.wait()

    h = asyncio.create_task(holder())
    await holder_in.wait()
    go.set()
    await asyncio.sleep(0.2)
    assert not late.done()  # the unit it was born in has ended: it must wait for the lock
    holder_out.set()
    await asyncio.gather(h, late)
    assert await _count(path, 5) == 1 and await _count(path, 6) == 1


@pytest.mark.asyncio
async def test_two_wrappers_of_one_connection_share_the_lock(env):
    path, db, _storage = env
    twin = Database(path)
    twin._conn = db._conn  # backend/generator/worker.py wraps one connection twice
    inside = asyncio.Event()
    release = asyncio.Event()

    async def holder():
        async with db.write_transaction() as conn:
            await conn.execute("INSERT INTO metrics_history (timeframe, timestamp) VALUES ('5m', 7)")
            inside.set()
            await release.wait()

    h = asyncio.create_task(holder())
    await inside.wait()
    other = asyncio.create_task(twin.insert_metrics("5m", _metric(8)))
    await asyncio.sleep(0.2)
    assert not other.done()
    release.set()
    await asyncio.gather(h, other)
    assert await _count(path, 7) == 1 and await _count(path, 8) == 1


@pytest.mark.asyncio
async def test_data_style_load_completes_without_loss(env):
    path, db, _storage = env
    before = await _count(path)
    started = time.monotonic()

    async def writer(base):
        for i in range(50):
            await db.insert_metrics("5m", _metric(10_000 + base * 100 + i))
            await db.insert_liquidations([{"timestamp": 10_000 + base * 100 + i, "side": "SELL", "price": 1.0, "quantity": 0.1, "value_usd": 0.1}])

    await asyncio.wait_for(asyncio.gather(*(writer(b) for b in range(20))), timeout=60)
    elapsed = time.monotonic() - started
    assert await _count(path) - before == 1000
    assert db._conn.in_transaction is False
    assert elapsed < 30, f"2,000 serialized writes took {elapsed:.1f}s"
