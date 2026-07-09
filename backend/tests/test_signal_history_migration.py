"""Regresión para el bug de pérdida de señales: una signal_history creada por
un build viejo no tenía la columna convergence_score, y CREATE TABLE IF NOT
EXISTS no la agrega → los INSERT fallaban ("no column named convergence_score")
y las señales se perdían. La migración de _reconcile_columns() debe repararla.
"""
import asyncio
import sqlite3
from types import SimpleNamespace

from backend.storage.database import Database, SIGNAL_HISTORY_ADDED_COLUMNS

# Esquema "legacy": solo las columnas NOT NULL originales, sin las agregadas.
LEGACY_SIGNAL_HISTORY = """
CREATE TABLE signal_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp INTEGER NOT NULL,
    strategy_name TEXT NOT NULL,
    signal_type TEXT NOT NULL
);
"""


def _columns(db_file: str) -> set[str]:
    con = sqlite3.connect(db_file)
    try:
        return {r[1] for r in con.execute("PRAGMA table_info(signal_history)")}
    finally:
        con.close()


def _make_legacy_db(db_file: str) -> None:
    con = sqlite3.connect(db_file)
    con.executescript(LEGACY_SIGNAL_HISTORY)
    con.commit()
    con.close()


def test_migration_adds_missing_columns_to_legacy_table(tmp_path):
    db_file = str(tmp_path / "legacy.db")
    _make_legacy_db(db_file)
    assert "convergence_score" not in _columns(db_file)  # precondición: bug

    async def run():
        db = Database(db_file)
        await db.connect()
        await db.close()

    asyncio.run(run())

    cols = _columns(db_file)
    for col in SIGNAL_HISTORY_ADDED_COLUMNS:
        assert col in cols, f"la migración no agregó la columna {col}"


def test_insert_with_convergence_score_succeeds_after_migration(tmp_path):
    db_file = str(tmp_path / "legacy2.db")
    _make_legacy_db(db_file)

    async def run():
        db = Database(db_file)
        await db.connect()
        # El INSERT exacto que antes tiraba "no column named convergence_score".
        await db._conn.execute(
            "INSERT INTO signal_history "
            "(timestamp, strategy_name, signal_type, convergence_score, market_mode) "
            "VALUES (?, ?, ?, ?, ?)",
            (1, "s", "LONG", 5, "RANGE"),
        )
        await db._conn.commit()
        async with db._conn.execute(
            "SELECT convergence_score FROM signal_history"
        ) as cur:
            rows = await cur.fetchall()
        await db.close()
        return rows

    assert asyncio.run(run()) == [(5,)]


def test_migration_idempotent_and_fresh_db_ok(tmp_path):
    db_file = str(tmp_path / "fresh.db")

    async def run():
        db = Database(db_file)
        await db.connect()   # fresh: CREATE ya trae todas las columnas
        await db.close()
        db2 = Database(db_file)
        await db2.connect()  # segundo connect: no debe romper ni duplicar
        await db2.close()

    asyncio.run(run())
    assert "convergence_score" in _columns(db_file)


def test_migrated_legacy_matches_fresh_schema(tmp_path):
    """Drift guard: a migrated legacy DB must end up with the SAME signal_history
    columns as a fresh DB built from the current CREATE. If someone adds a column
    to CREATE_SIGNAL_HISTORY but forgets SIGNAL_HISTORY_ADDED_COLUMNS, the two
    diverge and this fails — catching a silent regression of the exact bug."""
    legacy = str(tmp_path / "legacy.db")
    _make_legacy_db(legacy)
    fresh = str(tmp_path / "fresh.db")

    async def run():
        for f in (legacy, fresh):
            db = Database(f)
            await db.connect()
            await db.close()

    asyncio.run(run())
    assert _columns(legacy) == _columns(fresh)


def test_insert_signal_real_path_after_migration(tmp_path):
    """Exercises the REAL production write path (Database.insert_signal) — the
    method that raised 'no column named convergence_score' — against a migrated
    legacy DB, not a hand-written INSERT."""
    db_file = str(tmp_path / "legacy3.db")
    _make_legacy_db(db_file)
    sig = SimpleNamespace(
        timestamp=1700000000,
        strategy_name="test_strat",
        type=SimpleNamespace(value="LONG"),
        convergence_score=7,
        market_mode="RANGE",
        entry_price=100.0,
        stop_loss=95.0,
        take_profit=110.0,
        position_size_pct=1.5,
        risk_reward=2.0,
        evaluation=SimpleNamespace(required_met=["a"], optional_met=["b"], reason="ok"),
    )

    async def run():
        db = Database(db_file)
        await db.connect()
        await db.insert_signal(sig)  # real path; used to raise pre-migration
        await db._conn.commit()
        async with db._conn.execute(
            "SELECT convergence_score, market_mode FROM signal_history"
        ) as cur:
            rows = await cur.fetchall()
        await db.close()
        return rows

    assert asyncio.run(run()) == [(7, "RANGE")]
