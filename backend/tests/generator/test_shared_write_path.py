"""T4: every GeneratorStorage write on the Lab's shared connection goes through
Database.write_transaction, so concurrent coroutines never interleave on it and a
failed or cancelled write never leaves it inside a transaction.
"""
import ast
import asyncio
import inspect
from pathlib import Path

import pytest
import pytest_asyncio

from backend.generator import storage as storage_module
from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database

ROOT = Path(__file__).resolve().parents[3]


@pytest_asyncio.fixture
async def storage(tmp_path):
    db = Database(str(tmp_path / "shared.db"))
    await db.connect()
    value = GeneratorStorage(db)
    await value.initialize()
    # Fill every NOT NULL column without a default so the fixture follows the schema.
    async with db._conn.execute("PRAGMA table_info(generator_runs)") as cur:
        columns = await cur.fetchall()
    values = {"run_id": "r1", "run_type": "llm", "status": "running"}
    for _, name, kind, notnull, default, _pk in columns:
        if notnull and default is None and name not in values:
            values[name] = 0 if "INT" in (kind or "").upper() or "REAL" in (kind or "").upper() else "x"
    names = ", ".join(values)
    await db._conn.execute(f"INSERT INTO generator_runs ({names}) VALUES ({', '.join('?' * len(values))})", tuple(values.values()))
    await db._conn.commit()
    yield value
    await db.close()


@pytest.mark.asyncio
async def test_shared_write_waits_for_the_current_write_unit(storage):
    db = storage._db
    entered = asyncio.Event()
    release = asyncio.Event()

    async def holder():
        async with db.write_transaction() as conn:
            await conn.execute("UPDATE generator_runs SET status='holder' WHERE run_id='r1'")
            entered.set()
            await release.wait()

    task = asyncio.create_task(holder())
    await entered.wait()
    stop = asyncio.create_task(storage.request_llm_stop("r1"))
    await asyncio.sleep(0.2)
    assert not stop.done()  # it must wait for the holder instead of joining its transaction
    release.set()
    await task
    assert await stop is True
    async with db._conn.execute("SELECT status, stop_requested FROM generator_runs WHERE run_id='r1'") as cur:
        assert tuple(await cur.fetchone()) == ("holder", 1)
    assert db._conn.in_transaction is False


@pytest.mark.asyncio
async def test_cancelled_shared_write_leaves_no_open_transaction(storage):
    db = storage._db
    entered = asyncio.Event()
    release = asyncio.Event()

    async def holder():
        async with db.write_transaction():
            entered.set()
            await release.wait()

    task = asyncio.create_task(holder())
    await entered.wait()
    stop = asyncio.create_task(storage.request_llm_stop("r1"))
    await asyncio.sleep(0.1)
    stop.cancel()
    release.set()
    await task
    with pytest.raises(asyncio.CancelledError):
        await stop
    assert db._conn.in_transaction is False
    assert await storage.request_llm_stop("r1") is True


def _shared_writers():
    """Methods of GeneratorStorage that commit or roll back the shared connection."""
    tree = ast.parse((ROOT / "backend/generator/storage.py").read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "GeneratorStorage")
    found = {}
    for fn in cls.body:
        if not isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        dedicated = {t.id for node in ast.walk(fn) if isinstance(node, ast.Assign)
                     for t in node.targets if isinstance(t, ast.Name)
                     and isinstance(node.value, ast.Await) and "aiosqlite.connect" in ast.unparse(node.value)}
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("commit", "rollback"):
                owner = ast.unparse(node.func.value)
                if owner not in dedicated and owner != "tx":  # tx = dedicated aiosqlite connection
                    found[fn.name] = [ast.unparse(d) for d in fn.decorator_list]
    return found


STARTUP_ONLY = {"initialize"}  # runs at startup before the connection is shared


def test_every_shared_writer_is_serialized():
    missing = sorted(name for name, decorators in _shared_writers().items()
                     if name not in STARTUP_ONLY and not name.startswith("_migrate_to_v")
                     and "shared_write" not in decorators)
    assert missing == []
