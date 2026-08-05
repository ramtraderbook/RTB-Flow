"""Fault-injection: una falla entre el UPDATE de estado y el INSERT del log
(o, para los entrypoints fusionados, entre CUALQUIER paso intermedio) revierte
TODO -- nunca sobrevive uno sin el otro (design.md D-2/D-3; spec
`campaign-state-machine` "`transition_log` Write Is Atomic With The State
Update" + `campaign-gate-writeonce` "A failed evidence write leaves the
state unmoved").

Cada test hace DOS aserciones complementarias, ninguna suficiente por si
sola (correccion de judgment day round 1, Finding A -- la version anterior
de este docstring afirmaba algo que las aserciones de entonces no probaban):

1. Una lectura desde una conexion FRESCA (`sqlite3.connect(db_path)`,
   independiente de `store._conn`) confirma que el estado on-disk
   COMMITEADO no cambio y que no quedaron filas de log/evidencia. Bajo
   WAL/`isolation_level=None`, esta lectura por si sola es CIEGA a si el
   `ROLLBACK` corrio o no: una transaccion `BEGIN IMMEDIATE` abierta pero
   nunca commiteada en `store._conn` es invisible para CUALQUIER otra
   conexion, exista o no el `ROLLBACK` -- borrar el `ROLLBACK` del bloque
   `except BaseException` de `store.py` dejaria pasar esta primera
   aserción en los cinco tests igual, mientras el write-lock queda
   retenido para siempre y la conexion del store queda envenenada.
2. Una operacion SUBSIGUIENTE sobre la MISMA instancia de `store` (mismo
   `store._conn`, sin reabrir) debe seguir funcionando. Esta es la
   aserción que SI distingue "revirtio" de "transaccion abandonada
   silenciosamente": sin el `ROLLBACK`, el siguiente `BEGIN IMMEDIATE`
   sobre esa conexion fallaria con `sqlite3.OperationalError("cannot
   start a transaction within a transaction")` -- mismo bug, mismo patron
   de aserción, que
   `test_campaign_store_cas.py::test_integrity_error_after_update_rolls_
   back_and_store_remains_usable` ya cubre para el CAS generico
   (`compare_and_swap_transition`); este archivo generaliza esa misma
   aserción a los tres entrypoints restantes que comparten la misma forma
   transaccional (`apply_gate_evidence_and_transition`, `mint_candidate`,
   y desde la correccion de judgment day round 2 Finding A tambien
   `record_gate_evidence_only`, cuyo unico test previo -- `test_campaign_
   store_cas.py::test_record_gate_evidence_only_store_busy_error_on_lock_
   timeout` -- bloquea el write-lock ANTES de `BEGIN IMMEDIATE` y por eso
   nunca ejercita el `ROLLBACK` del cuerpo transaccional)."""

from __future__ import annotations

import hashlib
import sqlite3

import pytest

from backend_nautilus.campaign import machine
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore


def _seed_campaign(db_path: str, campaign_id: str) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaigns (campaign_id, created_at_ms, symbol, "
        "brief_json, is_from, is_to, oos_from, oos_to) VALUES "
        "(?, 0, 'BTCUSDT', '{}', '2026-01-01', '2026-04-30', "
        "'2026-05-01', '2026-05-31')",
        (campaign_id,),
    )
    con.commit()
    con.close()


def _seed_candidate(
    db_path: str, campaign_id: str, candidate_id: str, state: str,
    owner_approval_ts_ms: int | None = None,
    approved_params_sha256: str | None = None,
) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "owner_approval_ts_ms, approved_params_sha256, created_at_ms, "
        "updated_at_ms) VALUES (?, ?, ?, ?, ?, 0, 0)",
        (candidate_id, campaign_id, state, owner_approval_ts_ms, approved_params_sha256),
    )
    con.commit()
    con.close()


def _make_store(tmp_path, name: str) -> tuple[str, CampaignStore]:
    db_path = str(tmp_path / name)
    store = CampaignStore(db_path)
    store.ensure_schema()
    return db_path, store


class _FailOnSqlSubstringConn:
    """Envoltorio de una conexion sqlite3 real que fuerza un
    `sqlite3.IntegrityError` la PRIMERA vez que una sentencia contiene
    `trigger_substring` -- delega cualquier otra llamada a la conexion real.
    Mismo patron que `_BeginImmediateFailsConn` de
    `test_campaign_store_cas.py` (PR1a), generalizado a un substring
    configurable en vez de un match exacto de `BEGIN IMMEDIATE;`."""

    def __init__(self, real: sqlite3.Connection, trigger_substring: str) -> None:
        self._real = real
        self._trigger = trigger_substring
        self.triggered = False

    def execute(self, sql, *args, **kwargs):
        if not self.triggered and self._trigger in sql:
            self.triggered = True
            raise sqlite3.IntegrityError(
                f"fault injection: {self._trigger!r}"
            )
        return self._real.execute(sql, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._real, name)


def test_generic_transition_fault_before_log_insert_rolls_back_state(tmp_path):
    """Camino generico (`machine.transition()` -> `store.compare_and_swap_
    transition`): falla inyectada en el INSERT del log DESPUES de que el
    UPDATE de estado ya corrio -- ninguno de los dos debe sobrevivir."""
    db_path, store = _make_store(tmp_path, "generic_fault.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "IDEA")

    wrapper = _FailOnSqlSubstringConn(store._conn, "INSERT INTO campaign_transitions")
    store._conn = wrapper

    with pytest.raises(sqlite3.IntegrityError):
        machine.transition(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=CampaignState.IDEA, to_state=CampaignState.GENERATED,
            ts_ms=1, actor="owner",
        )
    assert wrapper.triggered

    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    log_count = con.execute("SELECT COUNT(*) FROM campaign_transitions").fetchone()[0]
    con.close()

    assert state == "IDEA"  # el UPDATE aplicado-pero-no-commiteado se revirtio
    assert log_count == 0

    # Reutilizacion de la MISMA conexion (Finding A): si el `ROLLBACK` fuera
    # removido, este `BEGIN IMMEDIATE` fallaria con
    # `sqlite3.OperationalError("cannot start a transaction within a
    # transaction")` en vez de completar el CAS.
    machine.transition(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=CampaignState.IDEA, to_state=CampaignState.GENERATED,
        ts_ms=999, actor="owner",
    )
    store.close()

    con = sqlite3.connect(db_path)
    state_after_reuse = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    con.close()
    assert state_after_reuse == "GENERATED"


def test_fused_gate_result_fault_before_log_insert_rolls_back_state_and_evidence(
    tmp_path,
):
    """Entrypoint fusionado (`apply_gate_result` -> `store.apply_gate_
    evidence_and_transition`): falla inyectada en el INSERT del log,
    DESPUES de que TANTO la evidencia como el CAS ya corrieron -- las TRES
    escrituras deben revertirse juntas (spec "A failed evidence write
    leaves the state unmoved" -- generalizado: cualquier paso intermedio
    fallido revierte la transaccion entera)."""
    db_path, store = _make_store(tmp_path, "fused_fault.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "GENERATED")

    wrapper = _FailOnSqlSubstringConn(store._conn, "INSERT INTO campaign_transitions")
    store._conn = wrapper

    gate_result = GateResult(
        gate_id="static_validation", campaign_id="camp1", candidate_id="cand1",
        verdict=Verdict.PASS, artifact_path=None, artifact_sha256=None,
        details={"ok": True}, produced_at_ms=1000,
    )
    with pytest.raises(sqlite3.IntegrityError):
        machine.apply_gate_result(store, gate_result, ts_ms=1)
    assert wrapper.triggered

    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    evidence_count = con.execute("SELECT COUNT(*) FROM campaign_gate_results").fetchone()[0]
    log_count = con.execute("SELECT COUNT(*) FROM campaign_transitions").fetchone()[0]
    con.close()

    assert state == "GENERATED"  # ni el CAS ni la evidencia sobrevivieron
    assert evidence_count == 0
    assert log_count == 0

    # Reutilizacion de la MISMA conexion (Finding A): si el `ROLLBACK` de
    # `apply_gate_evidence_and_transition` fuera removido, este segundo
    # intento fallaria con "cannot start a transaction within a
    # transaction" en vez de completar evidencia + CAS + log.
    machine.apply_gate_result(store, gate_result, ts_ms=2)
    store.close()

    con = sqlite3.connect(db_path)
    state_after_reuse = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    evidence_count_after_reuse = con.execute(
        "SELECT COUNT(*) FROM campaign_gate_results"
    ).fetchone()[0]
    log_count_after_reuse = con.execute(
        "SELECT COUNT(*) FROM campaign_transitions"
    ).fetchone()[0]
    con.close()
    assert state_after_reuse == "STATIC_VALIDATED"
    assert evidence_count_after_reuse == 1
    assert log_count_after_reuse == 1


def test_fused_gate_result_fault_between_evidence_and_cas_rolls_back_evidence(tmp_path):
    """Falla inyectada en el CAS UPDATE mismo -- la evidencia recien
    insertada en la MISMA transaccion tambien debe desaparecer."""
    db_path, store = _make_store(tmp_path, "fused_fault_cas.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "GENERATED")

    wrapper = _FailOnSqlSubstringConn(store._conn, "UPDATE campaign_candidates")
    store._conn = wrapper

    gate_result = GateResult(
        gate_id="static_validation", campaign_id="camp1", candidate_id="cand1",
        verdict=Verdict.PASS, artifact_path=None, artifact_sha256=None,
        details={"ok": True}, produced_at_ms=1000,
    )
    with pytest.raises(sqlite3.IntegrityError):
        machine.apply_gate_result(store, gate_result, ts_ms=1)
    assert wrapper.triggered

    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    evidence_count = con.execute("SELECT COUNT(*) FROM campaign_gate_results").fetchone()[0]
    con.close()

    assert state == "GENERATED"
    assert evidence_count == 0  # la evidencia insertada ANTES tambien revirtio

    # Reutilizacion de la MISMA conexion (Finding A): idem los otros tres
    # tests de este archivo -- sin el `ROLLBACK`, esto fallaria con "cannot
    # start a transaction within a transaction".
    machine.apply_gate_result(store, gate_result, ts_ms=2)
    store.close()

    con = sqlite3.connect(db_path)
    state_after_reuse = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    evidence_count_after_reuse = con.execute(
        "SELECT COUNT(*) FROM campaign_gate_results"
    ).fetchone()[0]
    con.close()
    assert state_after_reuse == "STATIC_VALIDATED"
    assert evidence_count_after_reuse == 1


def test_evidence_only_fault_on_insert_rolls_back_evidence_and_store_stays_usable(
    tmp_path,
):
    """`record_gate_evidence_only` (`machine.apply_gate_result` -> verdicts
    `INCONCLUSIVE`/`ENGINE_ERROR`): fault-injection round 2, Finding A --
    round 1's fix B gave este metodo la misma forma `BEGIN IMMEDIATE` /
    `_is_busy_error()` / `ROLLBACK` que los otros tres write paths, pero
    round 1's fix A (aserciones de reutilizacion de la MISMA instancia de
    store) nunca se extendio a este metodo. `test_campaign_store_cas.py::
    test_record_gate_evidence_only_store_busy_error_on_lock_timeout` bloquea
    el write-lock ANTES de que `BEGIN IMMEDIATE` corra -- nunca entra al
    cuerpo transaccional, asi que borrar el `ROLLBACK` de `store.py:310`
    pasaba la suite entera igual. Este test inyecta la falla DENTRO del
    cuerpo (el INSERT del INSERT INTO campaign_gate_results), la unica
    forma de ejercitar ese `ROLLBACK`."""
    db_path, store = _make_store(tmp_path, "evidence_only_fault.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "REPLAY_PASSED")

    wrapper = _FailOnSqlSubstringConn(store._conn, "INSERT INTO campaign_gate_results")
    store._conn = wrapper

    gate_result = GateResult(
        gate_id="wfo", campaign_id="camp1", candidate_id="cand1",
        verdict=Verdict.INCONCLUSIVE, artifact_path=None, artifact_sha256=None,
        details={"reason": "subprocess timed out"}, produced_at_ms=1000,
    )
    with pytest.raises(sqlite3.IntegrityError):
        machine.apply_gate_result(store, gate_result, ts_ms=1)
    assert wrapper.triggered

    # (a) la excepcion propago (el `pytest.raises` de arriba ya lo prueba) y
    # (b) ninguna fila de evidencia sobrevivio.
    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    evidence_count = con.execute(
        "SELECT COUNT(*) FROM campaign_gate_results"
    ).fetchone()[0]
    con.close()

    assert state == "REPLAY_PASSED"  # verdict evidencia-sola nunca transiciona
    assert evidence_count == 0

    # (c) reutilizacion de la MISMA instancia de store -- esta es la
    # aserción que distingue "revirtio" de "transaccion abandonada
    # silenciosamente": si el `ROLLBACK` de `record_gate_evidence_only`
    # fuera removido, este segundo intento fallaria con
    # `sqlite3.OperationalError("cannot start a transaction within a
    # transaction")` en vez de persistir la evidencia.
    machine.apply_gate_result(store, gate_result, ts_ms=2)
    store.close()

    con = sqlite3.connect(db_path)
    state_after_reuse = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    evidence_count_after_reuse = con.execute(
        "SELECT COUNT(*) FROM campaign_gate_results"
    ).fetchone()[0]
    con.close()
    assert state_after_reuse == "REPLAY_PASSED"  # sigue sin transicion
    assert evidence_count_after_reuse == 1  # pero la evidencia SI se persistio


def test_mint_fault_before_log_insert_rolls_back_state_and_hash(tmp_path):
    """`mint()` -> `store.mint_candidate`: falla inyectada en el INSERT del
    log, DESPUES de que el CAS (estado + `yaml_sha256`) ya corrio -- ambos
    deben revertirse."""
    db_path, store = _make_store(tmp_path, "mint_fault.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(
        db_path, "camp1", "cand1", "SEMANTIC_VERIFIED",
        owner_approval_ts_ms=999, approved_params_sha256="paramshash",
    )

    wrapper = _FailOnSqlSubstringConn(store._conn, "INSERT INTO campaign_transitions")
    store._conn = wrapper

    with pytest.raises(sqlite3.IntegrityError):
        machine.mint(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=CampaignState.SEMANTIC_VERIFIED,
            yaml_bytes=b"strategy: fake",
            params_sha256="paramshash",
            ts_ms=1, actor="owner",
        )
    assert wrapper.triggered

    con = sqlite3.connect(db_path)
    row = con.execute(
        "SELECT state, yaml_sha256 FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()
    con.close()

    assert row == ("SEMANTIC_VERIFIED", None)  # ni el estado ni el hash sobrevivieron

    # Reutilizacion de la MISMA conexion (Finding A): si el `ROLLBACK` de
    # `mint_candidate` fuera removido, este segundo `mint()` fallaria con
    # "cannot start a transaction within a transaction" en vez de estampar
    # el hash y transicionar.
    yaml_sha256 = machine.mint(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=CampaignState.SEMANTIC_VERIFIED,
        yaml_bytes=b"strategy: fake",
        params_sha256="paramshash",
        ts_ms=999, actor="owner",
    )
    store.close()

    assert yaml_sha256 == hashlib.sha256(b"strategy: fake").hexdigest()
    con = sqlite3.connect(db_path)
    row_after_reuse = con.execute(
        "SELECT state, yaml_sha256 FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()
    con.close()
    assert row_after_reuse == ("MINTED", yaml_sha256)
