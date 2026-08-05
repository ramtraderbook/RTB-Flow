"""Migracion aditiva de las tablas de gobierno de campanas via aiosqlite
(`backend/storage/database.py::_create_tables`) + verificacion cross-runtime
contra el store sincrono `backend_nautilus/campaign/store.py` (design.md D-6;
spec `campaign-persistence`)."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import time

import pytest

from backend.storage.database import Database
from backend_nautilus.campaign.errors import StaleStateError, StoreBusyError
from backend_nautilus.campaign.store import CampaignStore

_CAMPAIGN_TABLES = (
    "campaigns", "campaign_candidates", "campaign_transitions",
    "campaign_gate_results", "campaign_oos_looks",
)


def _table_names(db_file: str) -> set[str]:
    con = sqlite3.connect(db_file)
    try:
        rows = con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        return {r[0] for r in rows}
    finally:
        con.close()


def _seed_campaign_and_candidate(
    db_file: str, campaign_id: str, candidate_id: str, state: str
) -> None:
    con = sqlite3.connect(db_file)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, "
        "brief_json, is_from, is_to, oos_from, oos_to) VALUES "
        "(?, 0, 'BTCUSDT', '{}', '2026-01-01', '2026-04-30', "
        "'2026-05-01', '2026-05-31')",
        (campaign_id,),
    )
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "created_at_ms, updated_at_ms) VALUES (?, ?, ?, 0, 0)",
        (candidate_id, campaign_id, state),
    )
    con.commit()
    con.close()


def test_aiosqlite_creates_all_five_campaign_tables(tmp_path):
    db_file = str(tmp_path / "fresh.db")

    async def run():
        db = Database(db_file)
        await db.connect()
        await db.close()

    asyncio.run(run())
    names = _table_names(db_file)
    for table in _CAMPAIGN_TABLES:
        assert table in names, f"falta la tabla {table}"


def test_schema_creation_is_idempotent_via_aiosqlite(tmp_path):
    db_file = str(tmp_path / "twice.db")

    async def run():
        db = Database(db_file)
        await db.connect()
        await db.close()
        db2 = Database(db_file)
        await db2.connect()  # segunda vez: no debe fallar ni duplicar
        await db2.close()

    asyncio.run(run())
    assert _table_names(db_file) >= set(_CAMPAIGN_TABLES)


def test_pre_existing_tables_are_untouched_by_campaign_wiring(tmp_path):
    """Rollback isolation (spec "No existing table is modified"): las tablas
    pre-existentes (ej. `signal_history`) siguen presentes e intactas."""
    db_file = str(tmp_path / "pre_existing.db")

    async def run():
        db = Database(db_file)
        await db.connect()
        await db.close()

    asyncio.run(run())
    names = _table_names(db_file)
    assert "signal_history" in names
    assert "backtest_runs" in names


def test_row_written_by_sync_sqlite3_is_visible_from_aiosqlite(tmp_path):
    db_file = str(tmp_path / "cross.db")

    async def create_schema():
        db = Database(db_file)
        await db.connect()
        await db.close()

    asyncio.run(create_schema())
    _seed_campaign_and_candidate(db_file, "camp1", "cand1", "IDEA")

    store = CampaignStore(db_file)
    store.compare_and_swap_transition(
        campaign_id="camp1", candidate_id="cand1",
        from_state="IDEA", to_state="GENERATED",
        ts_ms=1234, actor="owner", reason="promoted",
    )
    store.close()

    async def read_back():
        db = Database(db_file)
        await db.connect()
        async with db._conn.execute(
            "SELECT campaign_id, candidate_id, from_state, to_state, ts_ms, "
            "actor, reason FROM campaign_transitions"
        ) as cur:
            rows = await cur.fetchall()
        await db.close()
        return rows

    rows = asyncio.run(read_back())
    assert rows == [
        ("camp1", "cand1", "IDEA", "GENERATED", 1234, "owner", "promoted")
    ]


def test_cross_runtime_cas_race_resolves_to_exactly_one_winner(tmp_path):
    """Un writer aiosqlite (en su propio hilo/event loop) sostiene una
    transaccion CAS EN VUELO (BEGIN IMMEDIATE + UPDATE, sin commitear) mientras
    el writer sqlite3 sincrono intenta la MISMA transicion concurrentemente --
    contencion real cross-runtime sobre el mismo archivo bajo WAL, no una
    secuencia con el primer writer ya cerrado (spec campaign-persistence
    "Cross-runtime race resolves to exactly one winner"). Contraparte
    same-runtime con `threading.Barrier`: test_campaign_store_cas.py::
    test_concurrent_threads_race_cas_exactly_one_winner."""
    db_file = str(tmp_path / "cross_race.db")

    async def create_schema():
        db = Database(db_file)
        await db.connect()
        await db.close()

    asyncio.run(create_schema())
    _seed_campaign_and_candidate(db_file, "camp2", "cand2", "IDEA")

    results: dict[str, object] = {}
    aiosqlite_holding_lock = threading.Event()
    release_aiosqlite = threading.Event()

    def run_aiosqlite_writer() -> None:
        async def _write():
            db = Database(db_file)
            await db.connect()
            await db._conn.execute("BEGIN IMMEDIATE;")
            cur = await db._conn.execute(
                "UPDATE campaign_candidates SET state='GENERATED', updated_at_ms=1 "
                "WHERE candidate_id='cand2' AND campaign_id='camp2' AND state='IDEA'"
            )
            await db._conn.execute(
                "INSERT INTO campaign_transitions (campaign_id, candidate_id, "
                "from_state, to_state, ts_ms, actor) VALUES "
                "('camp2', 'cand2', 'IDEA', 'GENERATED', 1, 'owner')"
            )
            results["aiosqlite_rowcount"] = cur.rowcount
            # Transaccion EN VUELO, sin commitear -- sostiene el write-lock
            # WAL mientras el hilo sincrono intenta competir de verdad, no
            # despues de que este writer ya cerro.
            aiosqlite_holding_lock.set()
            release_aiosqlite.wait(timeout=5)
            await db._conn.commit()
            await db.close()

        asyncio.run(_write())

    aio_thread = threading.Thread(target=run_aiosqlite_writer)
    aio_thread.start()
    assert aiosqlite_holding_lock.wait(timeout=5), "aiosqlite writer nunca tomo el lock"

    def run_sync_writer() -> None:
        store = CampaignStore(db_file, busy_timeout_ms=5000)
        try:
            store.compare_and_swap_transition(
                campaign_id="camp2", candidate_id="cand2",
                from_state="IDEA", to_state="GENERATED",
                ts_ms=2, actor="gate:smoke",
            )
            results["sync_outcome"] = "ok"
        except (StaleStateError, StoreBusyError) as exc:
            results["sync_outcome"] = type(exc)
        finally:
            store.close()

    sync_thread = threading.Thread(target=run_sync_writer)
    sync_thread.start()
    # Margen para que el `BEGIN IMMEDIATE` del hilo sincrono efectivamente
    # bloquee contra el lock sostenido por aiosqlite -- contencion real, no
    # simulada -- antes de soltarlo.
    time.sleep(0.2)
    release_aiosqlite.set()

    aio_thread.join(timeout=10)
    sync_thread.join(timeout=10)
    assert not aio_thread.is_alive(), "aiosqlite writer no termino"
    assert not sync_thread.is_alive(), "sync writer no termino"

    assert results["aiosqlite_rowcount"] == 1
    # Spec `campaign-persistence` "Cross-runtime race resolves to exactly one
    # winner" especifica EXACTAMENTE `StaleStateError` para el perdedor: con
    # `busy_timeout_ms=5000` en el lado sincrono contra un hold de ~0.2s, el
    # escritor sqlite3 espera deterministicamente a que se libere el lock y
    # luego ve la fila ya commiteada por aiosqlite -- nunca deberia agotar su
    # busy_timeout. Aceptar `StoreBusyError` como igualmente valido seria un
    # ensanchamiento defensivo que pasaria en silencio si el comportamiento
    # del lock se degradara (ej. el busy_timeout dejara de aplicarse).
    assert results["sync_outcome"] is StaleStateError, (
        f"esperaba StaleStateError exactamente (spec 'exactly one winner'), "
        f"obtuve {results['sync_outcome']!r}"
    )

    con = sqlite3.connect(db_file)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand2'"
    ).fetchone()[0]
    count = con.execute(
        "SELECT COUNT(*) FROM campaign_transitions WHERE candidate_id='cand2'"
    ).fetchone()[0]
    con.close()
    assert state == "GENERATED"
    assert count == 1  # sin escritura parcial del perdedor
