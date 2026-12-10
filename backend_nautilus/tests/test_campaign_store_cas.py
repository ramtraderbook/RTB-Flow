"""Tests de `backend_nautilus/campaign/store.py` -- el primitivo CAS (design.md
D-2/D-6; spec `campaign-persistence` "CAS Correctness Holds Across Both
Access Paths" + `campaign-state-machine` "Compare-And-Swap Write Is Atomic
With The Update")."""

from __future__ import annotations

import sqlite3
import threading

import pytest

from backend_nautilus.campaign.errors import StaleStateError, StoreBusyError
from backend_nautilus.campaign.store import CampaignStore


def _seed_campaign_and_candidate(
    db_path: str, campaign_id: str, candidate_id: str, state: str
) -> None:
    con = sqlite3.connect(db_path)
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


def _make_store(tmp_path, name: str, **kwargs) -> tuple[str, CampaignStore]:
    db_path = str(tmp_path / name)
    store = CampaignStore(db_path, **kwargs)
    store.ensure_schema()
    return db_path, store


@pytest.mark.parametrize('link', ['changed', 'missing', 'matching'])
def test_gate_transition_checks_config_link_atomically(tmp_path, link):
    db_path, store = _make_store(tmp_path, 'link.db')
    _seed_campaign_and_candidate(db_path, 'camp1', 'cand1', 'IDEA')
    if link != 'missing':
        store._attach_link('new' if link == 'changed' else 'old', 'camp1', 'cand1')
    before = [tuple(row) for table in ('campaign_candidates', 'campaign_gate_results', 'campaign_transitions', 'campaign_strategy_links')
              for row in store._conn.execute(f'SELECT * FROM {table}')]
    args = dict(campaign_id='camp1', candidate_id='cand1', gate_id='optimization', verdict='FAIL',
                artifact_path=None, artifact_sha256=None, details_json='{}', produced_at_ms=1,
                from_state='IDEA', to_state='CANDIDATE_REJECTED', ts_ms=1, actor='test', expected_config_id='old')
    if link != 'matching':
        with pytest.raises(StaleStateError):
            store.apply_gate_evidence_and_transition(**args)
        after = [tuple(row) for table in ('campaign_candidates', 'campaign_gate_results', 'campaign_transitions', 'campaign_strategy_links')
                 for row in store._conn.execute(f'SELECT * FROM {table}')]
        assert after == before
    else:
        store.apply_gate_evidence_and_transition(**args)
        assert store.get_candidate('cand1')['state'] == 'CANDIDATE_REJECTED'
        assert len(store.list_gate_results('cand1')) == 1
        assert store._conn.execute('SELECT count(*) FROM campaign_transitions').fetchone()[0] == 1
    store.close()


def test_dispatch_output_hashes_are_additive_and_write_once(tmp_path):
    db_path, store = _make_store(tmp_path, 'dispatch.db')
    _seed_campaign_and_candidate(db_path, 'camp1', 'cand1', 'IDEA')
    ident = store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'replay', '{}', 'selection', 1)
    before = dict(store.list_dispatches('camp1')[0])
    assert store.get_dispatch_output_hashes(ident) is None
    hashes = {'metrics': 'a' * 64, 'trades': 'b' * 64}
    store.record_dispatch_output_hashes(ident, hashes)
    assert store.get_dispatch_output_hashes(ident) == hashes
    assert dict(store.list_dispatches('camp1')[0]) == before
    with pytest.raises(ValueError):
        store.record_dispatch_output_hashes(ident, {'metrics': 'c' * 64, 'trades': 'b' * 64})
    assert store.get_dispatch_output_hashes(ident) == hashes
    store.close()


@pytest.mark.parametrize('bad', ['{', 'null', '[]', '{}',
    '{"metrics":"2026-05-01"}', '{"metrics":"' + 'a' * 64 + '","oos_to":"2026-05-31"}',
    '{"metrics":"' + 'g' * 64 + '"}', '{"metrics":42}'])
def test_dispatch_output_reader_rejects_malformed_stored_seal(tmp_path, bad):
    db_path, store = _make_store(tmp_path, 'malformed.db')
    _seed_campaign_and_candidate(db_path, 'camp1', 'cand1', 'IDEA')
    ident = store.record_dispatch_started('camp1', 'cand1', 'true_wfo', 'cribado', '{}', 'selection', 1)
    store.record_dispatch_output_hashes(ident, {'metrics': 'a' * 64})
    store._conn.execute('UPDATE campaign_dispatch_ledger SET output_hashes_json=? WHERE dispatch_id=?', (bad, ident))
    with pytest.raises(ValueError):
        store.get_dispatch_output_hashes(ident)
    store.close()


def test_ensure_schema_creates_the_five_tables(tmp_path):
    db_path, store = _make_store(tmp_path, "fresh.db")
    con = sqlite3.connect(db_path)
    names = {
        r[0]
        for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    con.close()
    store.close()
    for table in (
        "campaigns", "campaign_candidates", "campaign_transitions",
        "campaign_gate_results", "campaign_oos_looks",
    ):
        assert table in names


def test_ensure_schema_is_idempotent(tmp_path):
    db_path, store = _make_store(tmp_path, "idempotent.db")
    store.ensure_schema()  # segunda vez -- no debe fallar ni duplicar
    con = sqlite3.connect(db_path)
    count = con.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
        "AND name='campaign_candidates'"
    ).fetchone()[0]
    con.close()
    store.close()
    assert count == 1


def test_successful_cas_updates_state_and_appends_log_row(tmp_path):
    db_path, store = _make_store(tmp_path, "success.db")
    _seed_campaign_and_candidate(db_path, "camp1", "cand1", "IDEA")

    store.compare_and_swap_transition(
        campaign_id="camp1", candidate_id="cand1",
        from_state="IDEA", to_state="GENERATED",
        ts_ms=1000, actor="owner", reason="promoted",
    )
    store.close()

    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    log_row = con.execute(
        "SELECT campaign_id, candidate_id, from_state, to_state, ts_ms, actor, reason "
        "FROM campaign_transitions"
    ).fetchall()
    con.close()

    assert state == "GENERATED"
    assert log_row == [("camp1", "cand1", "IDEA", "GENERATED", 1000, "owner", "promoted")]


def test_cas_with_stale_snapshot_raises_and_leaves_row_unmodified(tmp_path):
    db_path, store = _make_store(tmp_path, "stale.db")
    _seed_campaign_and_candidate(db_path, "camp1", "cand1", "IDEA")

    store.compare_and_swap_transition(
        campaign_id="camp1", candidate_id="cand1",
        from_state="IDEA", to_state="GENERATED",
        ts_ms=1000, actor="owner",
    )
    with pytest.raises(StaleStateError):
        # Snapshot obsoleto: el candidato ya avanzo a GENERATED.
        store.compare_and_swap_transition(
            campaign_id="camp1", candidate_id="cand1",
            from_state="IDEA", to_state="GENERATED",
            ts_ms=2000, actor="owner",
        )
    store.close()

    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    log_count = con.execute("SELECT COUNT(*) FROM campaign_transitions").fetchone()[0]
    con.close()

    assert state == "GENERATED"  # sin overwrite del ganador previo
    assert log_count == 1  # el intento perdedor no dejo fila parcial


def test_cas_with_wrong_campaign_id_raises_stale(tmp_path):
    db_path, store = _make_store(tmp_path, "wrong_campaign.db")
    _seed_campaign_and_candidate(db_path, "camp1", "cand1", "IDEA")

    with pytest.raises(StaleStateError):
        store.compare_and_swap_transition(
            campaign_id="camp2",  # candidato pertenece a camp1, no camp2
            candidate_id="cand1",
            from_state="IDEA", to_state="GENERATED",
            ts_ms=1000, actor="owner",
        )
    store.close()


def test_concurrent_threads_race_cas_exactly_one_winner(tmp_path):
    """Race genuina con dos hilos de SO reales contra el mismo archivo -- bajo
    WAL, el segundo escritor espera el write-lock y, al proceder, su CAS ve el
    estado ya commiteado por el primero: exactamente un ganador, nunca dos, y
    nunca cero (spec "Two concurrent writers, one wins")."""
    db_path, setup_store = _make_store(tmp_path, "race_concurrent.db")
    _seed_campaign_and_candidate(db_path, "camp1", "cand1", "IDEA")
    setup_store.close()

    results: dict[str, str] = {}
    barrier = threading.Barrier(2)

    def attempt(name: str) -> None:
        # Cada hilo abre su PROPIA conexion (sqlite3 no es thread-safe sobre
        # una conexion compartida) -- mismo modelo que dos procesos/runtimes
        # distintos escribiendo la misma DB, que es el escenario real que
        # este primitivo CAS existe para resolver.
        store = CampaignStore(db_path, busy_timeout_ms=5000)
        barrier.wait()
        try:
            store.compare_and_swap_transition(
                campaign_id="camp1", candidate_id="cand1",
                from_state="IDEA", to_state="GENERATED",
                ts_ms=42, actor="owner",
            )
            results[name] = "ok"
        except StaleStateError:
            results[name] = "stale"
        finally:
            store.close()

    t1 = threading.Thread(target=attempt, args=("a",))
    t2 = threading.Thread(target=attempt, args=("b",))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert sorted(results.values()) == ["ok", "stale"]

    con = sqlite3.connect(db_path)
    log_count = con.execute("SELECT COUNT(*) FROM campaign_transitions").fetchone()[0]
    con.close()
    assert log_count == 1  # sin escritura parcial de ninguno de los dos hilos


def test_integrity_error_after_update_rolls_back_and_store_remains_usable(tmp_path):
    """`IntegrityError` es SIBLING de `OperationalError` (no subclase) -- ANTES
    de este fix se propagaba crudo dejando el `BEGIN IMMEDIATE` sin
    `ROLLBACK`: el UPDATE quedaba aplicado-pero-no-commiteado y la MISMA
    conexion quedaba con una transaccion abierta para siempre (spec
    campaign-state-machine "Interrupted write leaves neither state nor log
    changed"). `actor=None` viola el NOT NULL de `campaign_transitions.actor`
    DESPUES de que el UPDATE ya corrio -- fuerza exactamente el fallo
    post-UPDATE que el bug dejaba sin revertir."""
    db_path, store = _make_store(tmp_path, "integrity_error.db")
    _seed_campaign_and_candidate(db_path, "camp1", "cand1", "IDEA")

    with pytest.raises(sqlite3.IntegrityError):
        store.compare_and_swap_transition(
            campaign_id="camp1", candidate_id="cand1",
            from_state="IDEA", to_state="GENERATED",
            ts_ms=1000, actor=None,  # type: ignore[arg-type]
        )

    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    log_count = con.execute("SELECT COUNT(*) FROM campaign_transitions").fetchone()[0]
    con.close()
    assert state == "IDEA"  # el UPDATE aplicado-pero-no-commiteado se revirtio
    assert log_count == 0  # sin fila parcial del INSERT que fallo

    # La asercion que hubiera atrapado el bug real: la MISMA conexion/store
    # debe seguir sirviendo CAS despues del error. Antes del fix, la
    # transaccion quedaba abierta y este intento fallaba con
    # `OperationalError("cannot start a transaction within a transaction")`,
    # mal-tipado permanentemente como `StoreBusyError`.
    store.compare_and_swap_transition(
        campaign_id="camp1", candidate_id="cand1",
        from_state="IDEA", to_state="GENERATED",
        ts_ms=2000, actor="owner",
    )
    store.close()

    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    con.close()
    assert state == "GENERATED"


def test_missing_table_operational_error_is_not_mapped_to_store_busy(tmp_path):
    """`StoreBusyError` (errors.py:67-70) documenta estrictamente "busy_timeout
    expirado". Un `OperationalError` de schema nunca inicializado
    ("no such table") es PERMANENTE, no transitorio -- no debe mapearse a
    `StoreBusyError`, o un driver con politica de retry-on-busy reintentaria
    para siempre un error que ningun reintento puede resolver."""
    db_path = str(tmp_path / "no_schema.db")
    store = CampaignStore(db_path)  # sin ensure_schema(): las tablas no existen
    try:
        with pytest.raises(sqlite3.OperationalError) as exc_info:
            store.compare_and_swap_transition(
                campaign_id="camp1", candidate_id="cand1",
                from_state="IDEA", to_state="GENERATED",
                ts_ms=1, actor="owner",
            )
        assert "no such table" in str(exc_info.value).lower()
        assert not isinstance(exc_info.value, StoreBusyError)
    finally:
        store.close()


class _BeginImmediateFailsConn:
    """Envoltorio de una conexion sqlite3 real que fuerza un
    `sqlite3.OperationalError` PERMANENTE (no de lock/busy) especificamente en
    `BEGIN IMMEDIATE;`, delegando cualquier otra llamada a la conexion real.
    `sqlite3.Connection` es un tipo nativo -- sus atributos de instancia son
    read-only, asi que no se puede parchear `.execute` in-place; envolver la
    conexion y reasignar `store._conn` es la unica forma de inyectar el fallo
    exactamente en ese call site."""

    def __init__(self, real: sqlite3.Connection) -> None:
        self._real = real

    def execute(self, sql, *args, **kwargs):
        if sql == "BEGIN IMMEDIATE;":
            raise sqlite3.OperationalError("attempt to write a readonly database")
        return self._real.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_begin_immediate_non_busy_operational_error_is_not_mapped_to_store_busy(
    tmp_path,
):
    """Round 1 solo aplico `_is_busy_error()` al `OperationalError` del bloque
    transaccional (UPDATE/INSERT), no al del `BEGIN IMMEDIATE;` -- ese handler
    seguia mapeando CUALQUIER `OperationalError` a `StoreBusyError`
    incondicionalmente. Un filesystem read-only ("attempt to write a readonly
    database"), un disco con fallas ("disk I/O error") o una DB malformada
    ("database disk image is malformed") son fallos PERMANENTES: deben
    propagarse crudos, nunca mapearse al `StoreBusyError` transitorio -- si no,
    un driver con politica de retry-on-busy reintentaria para siempre un error
    que ningun reintento resuelve (`store.py:44-47`)."""
    db_path, store = _make_store(tmp_path, "begin_permanent_error.db")
    _seed_campaign_and_candidate(db_path, "camp1", "cand1", "IDEA")

    store._conn = _BeginImmediateFailsConn(store._conn)

    try:
        with pytest.raises(sqlite3.OperationalError) as exc_info:
            store.compare_and_swap_transition(
                campaign_id="camp1", candidate_id="cand1",
                from_state="IDEA", to_state="GENERATED",
                ts_ms=1, actor="owner",
            )
        assert "readonly database" in str(exc_info.value).lower()
        assert not isinstance(exc_info.value, StoreBusyError)
    finally:
        store.close()


def test_store_busy_error_on_lock_timeout(tmp_path):
    """Un `busy_timeout` corto (testabilidad) expira cuando otra conexion
    sostiene el write-lock indefinidamente -- mapea a `StoreBusyError`, nunca
    un `sqlite3.OperationalError` crudo."""
    db_path, setup_store = _make_store(tmp_path, "busy.db")
    _seed_campaign_and_candidate(db_path, "camp1", "cand1", "IDEA")
    setup_store.close()

    blocker = sqlite3.connect(db_path, timeout=1.0, isolation_level=None)
    blocker.execute("PRAGMA journal_mode=WAL;")
    blocker.execute("BEGIN IMMEDIATE;")
    blocker.execute(
        "UPDATE campaign_candidates SET state='GENERATED' WHERE candidate_id='cand1'"
    )
    # `blocker` sostiene el write-lock sin comitear -- nunca lo suelta hasta
    # el ROLLBACK explicito del finally.

    store = CampaignStore(db_path, busy_timeout_ms=200)
    try:
        with pytest.raises(StoreBusyError):
            store.compare_and_swap_transition(
                campaign_id="camp1", candidate_id="cand1",
                from_state="IDEA", to_state="GENERATED",
                ts_ms=1, actor="owner",
            )
    finally:
        store.close()
        blocker.execute("ROLLBACK;")
        blocker.close()


def test_record_gate_evidence_only_store_busy_error_on_lock_timeout(tmp_path):
    """`record_gate_evidence_only` (Finding B, judgment day round 1): antes de
    este fix era el UNICO write path de campana sin mapeo busy->
    `StoreBusyError` -- un timeout de lock en su INSERT escapaba como
    `sqlite3.OperationalError` crudo. `machine.apply_gate_result` enruta TODO
    verdict `INCONCLUSIVE`/`ENGINE_ERROR` por aca (`machine.py:227-233`); un
    driver siguiendo la politica documentada de retry-on-busy crasheaba en
    vez de reintentar, perdiendo evidencia de auditoria."""
    db_path, setup_store = _make_store(tmp_path, "busy_evidence.db")
    _seed_campaign_and_candidate(db_path, "camp1", "cand1", "GENERATED")
    setup_store.close()

    blocker = sqlite3.connect(db_path, timeout=1.0, isolation_level=None)
    blocker.execute("PRAGMA journal_mode=WAL;")
    blocker.execute("BEGIN IMMEDIATE;")
    blocker.execute(
        "UPDATE campaign_candidates SET state='GENERATED' WHERE candidate_id='cand1'"
    )
    # `blocker` sostiene el write-lock sin comitear -- nunca lo suelta hasta
    # el ROLLBACK explicito del finally.

    store = CampaignStore(db_path, busy_timeout_ms=200)
    try:
        with pytest.raises(StoreBusyError):
            store.record_gate_evidence_only(
                campaign_id="camp1", candidate_id="cand1",
                gate_id="static_validation", verdict="INCONCLUSIVE",
                artifact_path=None, artifact_sha256=None,
                details_json="{}", produced_at_ms=1,
            )
    finally:
        store.close()
        blocker.execute("ROLLBACK;")
        blocker.close()
