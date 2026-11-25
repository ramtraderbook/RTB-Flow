"""T4: every GeneratorStorage write on the Lab's shared connection goes through
Database.write_transaction, so concurrent coroutines never interleave on it and a
failed or cancelled write never leaves it inside a transaction.
"""
import ast
import re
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


DML = ("INSERT", "UPDATE", "DELETE", "REPLACE")


def _writes_shared(fn):
    """True if the function executes DML on a connection that is not a dedicated `tx`."""
    assignments = {}
    for node in ast.walk(fn):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        for target in targets:
            if isinstance(target, ast.Name) and node.value is not None:
                assignments.setdefault(target.id, []).append(node.value)

    def fragments(node, seen=frozenset()):
        if isinstance(node, ast.Name) and node.id in assignments and node.id not in seen:
            return [text for value in assignments[node.id] for text in fragments(value, seen | {node.id})]
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return [left + right for left in fragments(node.left, seen) for right in fragments(node.right, seen)]
        return [node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ast.unparse(node)]

    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("execute", "executemany"):
            owner = ast.unparse(node.func.value)
            if owner == "tx":
                continue
            sql = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == 'sql'), None)
            if sql is not None and any(re.search(r"\b" + k + r"\b", text.upper()) for text in fragments(sql) for k in DML):
                return True
    return False


@pytest.mark.parametrize(('sql', 'expected'), [
    ('WITH ids AS (SELECT 1) INSERT INTO items SELECT * FROM ids', True),
    ('SELECT * FROM items', False),
])
@pytest.mark.parametrize('argument', ['query', 'sql=query'])
def test_shared_writer_guard_resolves_local_sql(sql, expected, argument):
    source = chr(10).join(['async def save(conn):', f'    query = {sql!r}', f'    await conn.execute({argument})'])
    fn = ast.parse(source).body[0]
    assert _writes_shared(fn) is expected


def _class(path, name):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    return next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == name)


def test_every_generator_shared_writer_is_serialized():
    cls = _class("backend/generator/storage.py", "GeneratorStorage")
    methods = {f.name: f for f in cls.body if isinstance(f, (ast.AsyncFunctionDef, ast.FunctionDef))}
    decorated = {n for n, f in methods.items() if "shared_write" in [ast.unparse(d) for d in f.decorator_list]}
    callers = {n: {c.func.attr for c in ast.walk(f) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                   and ast.unparse(c.func.value) == "self"} for n, f in methods.items()}
    missing = []
    for name, fn in methods.items():
        if name in decorated or name == "initialize" or name.startswith("_migrate_to_v") or not _writes_shared(fn):
            continue
        uses_dedicated = "aiosqlite.connect" in ast.unparse(fn)
        if uses_dedicated:
            continue
        # A private helper is fine only if every caller is a decorated method.
        users = {n for n, called in callers.items() if name in called}
        if name.startswith("_") and users and users <= decorated:
            continue
        missing.append(name)
    assert missing == []


def test_every_database_writer_uses_write_transaction():
    cls = _class("backend/storage/database.py", "Database")
    missing = [f.name for f in cls.body if isinstance(f, ast.AsyncFunctionDef)
               and f.name not in ("connect", "connect_existing", "_create_tables", "_reconcile_columns")
               and _writes_shared(f) and "write_transaction" not in ast.unparse(f)]
    assert missing == []


def test_no_shared_commit_or_rollback_outside_the_helper():
    for path, name in (("backend/generator/storage.py", "GeneratorStorage"), ("backend/storage/database.py", "Database")):
        cls = _class(path, name)
        for fn in cls.body:
            if not isinstance(fn, (ast.AsyncFunctionDef, ast.FunctionDef)) or fn.name in (
                    "initialize", "connect", "connect_existing", "_create_tables", "_reconcile_columns", "write_transaction"):
                continue
            if fn.name.startswith("_migrate_to_v"):
                continue
            calls = [ast.unparse(n) for n in ast.walk(fn) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                     and n.func.attr in ("commit", "rollback") and ast.unparse(n.func.value) != "tx"]
            assert calls == [], f"{path}:{fn.name} manages the shared transaction itself: {calls}"


@pytest.mark.asyncio
async def test_worker_direct_write_waits_for_an_open_unit_on_its_connection(storage):
    # backend/generator/worker.py writes on the same connection it wraps in Database
    # objects; its direct writes must take the same per-connection turn.
    from backend.generator import worker
    db = storage._db
    inside = asyncio.Event()
    release = asyncio.Event()

    async def holder():
        async with db.write_transaction() as conn:
            await conn.execute("UPDATE generator_runs SET error_message='holder' WHERE run_id='r1'")
            inside.set()
            await release.wait()

    h = asyncio.create_task(holder())
    await inside.wait()
    failed = asyncio.create_task(worker._mark_run_failed(db._conn, "r1", "boom"))
    await asyncio.sleep(0.2)
    assert not failed.done()
    release.set()
    await asyncio.gather(h, failed)
    assert db._conn.in_transaction is False


def test_worker_has_no_direct_shared_commit():
    source = (ROOT / "backend/generator/worker.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    commits = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
               and n.func.attr == "commit" and ast.unparse(n.func.value) == "conn"]
    assert commits == []
