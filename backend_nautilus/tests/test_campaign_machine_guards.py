"""Tests de `backend_nautilus/campaign/machine.py` -- orden de guards G1..G6
(design.md D-2/D-3; spec `campaign-state-machine` "Ordered Fail-Closed
Guards Shared By Every Entrypoint" + `campaign-gate-writeonce` "No Public
Call Signature Can Reach A Gate-Owned State Without Evidence")."""

from __future__ import annotations

import sqlite3

import pytest

from backend_nautilus.campaign import machine
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.errors import (
    ApprovedParametersStale,
    CampaignNotFound,
    CandidateNotFound,
    CorruptPersistedState,
    GateOwnershipError,
    IllegalTransition,
    OwnerApprovalMissing,
    StaleStateError,
    UnrecognizedVerdict,
)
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
    db_path: str,
    campaign_id: str,
    candidate_id: str,
    state: str,
    *,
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


def _row_state(db_path: str, candidate_id: str) -> str:
    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id = ?",
        (candidate_id,),
    ).fetchone()[0]
    con.close()
    return state


# ---------------------------------------------------------------------
# G1 / G2 -- identidad
# ---------------------------------------------------------------------


def test_unknown_campaign_wins_over_unknown_candidate(tmp_path):
    db_path, store = _make_store(tmp_path, "g1_wins.db")
    with pytest.raises(CampaignNotFound):
        machine.transition(
            store, campaign_id="ghost_camp", candidate_id="ghost_cand",
            from_state=CampaignState.IDEA, to_state=CampaignState.GENERATED,
            ts_ms=1, actor="owner",
        )
    store.close()


def test_unknown_candidate_under_known_campaign_raises_candidate_not_found(tmp_path):
    db_path, store = _make_store(tmp_path, "g2_unknown.db")
    _seed_campaign(db_path, "camp1")
    with pytest.raises(CandidateNotFound):
        machine.transition(
            store, campaign_id="camp1", candidate_id="ghost_cand",
            from_state=CampaignState.IDEA, to_state=CampaignState.GENERATED,
            ts_ms=1, actor="owner",
        )
    store.close()


def test_cross_campaign_mismatch_is_candidate_not_found_never_stale(tmp_path):
    db_path, store = _make_store(tmp_path, "g2_cross.db")
    _seed_campaign(db_path, "camp_a")
    _seed_campaign(db_path, "camp_b")
    _seed_candidate(db_path, "camp_b", "cand1", "IDEA")
    with pytest.raises(CandidateNotFound):
        machine.transition(
            store, campaign_id="camp_a", candidate_id="cand1",
            from_state=CampaignState.IDEA, to_state=CampaignState.GENERATED,
            ts_ms=1, actor="owner",
        )
    store.close()


# ---------------------------------------------------------------------
# G3 -- arista legal (y su precedencia sobre G4)
# ---------------------------------------------------------------------


def test_illegal_edge_wins_over_gate_ownership(tmp_path):
    """`IDEA -> SCENARIOS_PASSED` NO es una arista de la tabla frozen Y
    `SCENARIOS_PASSED` es gate-owned -- G3 debe ganarle a G4."""
    db_path, store = _make_store(tmp_path, "g3_wins.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "IDEA")
    with pytest.raises(IllegalTransition):
        machine.transition(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=CampaignState.IDEA, to_state=CampaignState.SCENARIOS_PASSED,
            ts_ms=1, actor="owner",
        )
    store.close()


def test_transition_from_terminal_state_is_illegal_not_a_dedicated_error(tmp_path):
    db_path, store = _make_store(tmp_path, "g3_terminal.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "CANDIDATE_REJECTED")
    with pytest.raises(IllegalTransition):
        machine.transition(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=CampaignState.CANDIDATE_REJECTED,
            to_state=CampaignState.GENERATED,
            ts_ms=1, actor="owner",
        )
    store.close()


# ---------------------------------------------------------------------
# G4 -- ownership, incondicional, sin fuga de precondiciones
# ---------------------------------------------------------------------


def test_gate_owned_target_refuses_generic_entrypoint_even_when_satisfiable(tmp_path):
    """`GENERATED -> STATIC_VALIDATED` ES una arista legal de la cadena real
    Y el snapshot CAS es fresco -- aun asi `transition()` debe rehusarse
    (write-once refusal genuinamente inevitable, no un caso hipotetico)."""
    db_path, store = _make_store(tmp_path, "g4_refuse.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "GENERATED")
    with pytest.raises(GateOwnershipError):
        machine.transition(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=CampaignState.GENERATED,
            to_state=CampaignState.STATIC_VALIDATED,
            ts_ms=1, actor="owner",
        )
    store.close()
    assert _row_state(db_path, "cand1") == "GENERATED"  # sin escritura


def test_ownership_guard_does_not_leak_precondition_outcome(tmp_path):
    """Dos candidatos identicos salvo por si sus precondiciones DOWNSTREAM
    se cumplirian o no -- ambos deben recibir el MISMO `GateOwnershipError`
    via `transition()`, sin importar esa diferencia (spec: "the caller
    learns nothing about whether the target's preconditions would have
    passed")."""
    db_path, store = _make_store(tmp_path, "g4_no_leak.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(
        db_path, "camp1", "cand_with_approval", "SEMANTIC_VERIFIED",
        owner_approval_ts_ms=999,
    )
    _seed_candidate(
        db_path, "camp1", "cand_without_approval", "SEMANTIC_VERIFIED",
        owner_approval_ts_ms=None,
    )

    errors: list[type] = []
    for candidate_id in ("cand_with_approval", "cand_without_approval"):
        try:
            machine.transition(
                store, campaign_id="camp1", candidate_id=candidate_id,
                from_state=CampaignState.SEMANTIC_VERIFIED,
                to_state=CampaignState.MINTED,
                ts_ms=1, actor="owner",
            )
        except Exception as exc:  # noqa: BLE001 -- queremos el tipo exacto
            errors.append(type(exc))

    assert errors == [GateOwnershipError, GateOwnershipError]
    store.close()


# ---------------------------------------------------------------------
# G5 vs G6 -- precondicion gana sobre CAS obsoleto (mint())
# ---------------------------------------------------------------------


def test_mint_precondition_failure_wins_over_stale_snapshot(tmp_path):
    """El candidato YA fue minteado (estado on-disk real = MINTED) -- el
    snapshot `from_state=SEMANTIC_VERIFIED` del caller es obsoleto Y ademas
    no tiene `owner_approval_ts_ms`. G5 debe ganarle a G6: `mint()` levanta
    `OwnerApprovalMissing`, nunca `StaleStateError`."""
    db_path, store = _make_store(tmp_path, "g5_wins.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(
        db_path, "camp1", "cand1", "MINTED", owner_approval_ts_ms=None,
    )
    with pytest.raises(OwnerApprovalMissing):
        machine.mint(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=CampaignState.SEMANTIC_VERIFIED,
            yaml_bytes=b"strategy: fake",
            params_sha256="doesnotmatteryet",
            ts_ms=2, actor="owner",
        )
    store.close()
    assert _row_state(db_path, "cand1") == "MINTED"  # sin cambios


def test_mint_stale_cas_is_the_last_guard_to_fire(tmp_path):
    """Mismo escenario de arriba, pero CON `owner_approval_ts_ms`/
    `approved_params_sha256` presentes Y matcheando el hash que se le pasa a
    `mint()`: ambas mitades de G5 pasan (Finding A) y G6 (CAS) es quien
    finalmente rechaza -- `StaleStateError`, ultimo guard en la cadena."""
    db_path, store = _make_store(tmp_path, "g6_last.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(
        db_path, "camp1", "cand1", "MINTED",
        owner_approval_ts_ms=999, approved_params_sha256="deadbeefparams",
    )
    with pytest.raises(StaleStateError):
        machine.mint(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=CampaignState.SEMANTIC_VERIFIED,
            yaml_bytes=b"strategy: fake",
            params_sha256="deadbeefparams",
            ts_ms=2, actor="owner",
        )
    store.close()
    assert _row_state(db_path, "cand1") == "MINTED"  # sin overwrite


def test_mint_refuses_when_params_hash_does_not_match_approved(tmp_path):
    """Finding A, judgment day round 1 -- CRITICAL: `owner_approval_ts_ms`
    presente Y `approved_params_sha256` presente, pero el `params_sha256`
    que se le pasa a `mint()` NO coincide (la propuesta se reviso despues de
    aprobar) -- `ApprovedParametersStale`, parte de G5, gana sobre G6 igual
    que `OwnerApprovalMissing`."""
    db_path, store = _make_store(tmp_path, "g5b_stale_params.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(
        db_path, "camp1", "cand1", "SEMANTIC_VERIFIED",
        owner_approval_ts_ms=999, approved_params_sha256="approved_v1_hash",
    )
    with pytest.raises(ApprovedParametersStale):
        machine.mint(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=CampaignState.SEMANTIC_VERIFIED,
            yaml_bytes=b"strategy: fake",
            params_sha256="revised_v2_hash",
            ts_ms=2, actor="owner",
        )
    store.close()
    assert _row_state(db_path, "cand1") == "SEMANTIC_VERIFIED"  # sin avance


def test_mint_success_stamps_sha256_and_transitions(tmp_path):
    db_path, store = _make_store(tmp_path, "mint_ok.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(
        db_path, "camp1", "cand1", "SEMANTIC_VERIFIED",
        owner_approval_ts_ms=999, approved_params_sha256="deadbeefparams",
    )
    yaml_sha256 = machine.mint(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=CampaignState.SEMANTIC_VERIFIED,
        yaml_bytes=b"strategy: fake",
        params_sha256="deadbeefparams",
        ts_ms=5, actor="owner",
    )
    store.close()

    import hashlib

    assert yaml_sha256 == hashlib.sha256(b"strategy: fake").hexdigest()
    con = sqlite3.connect(db_path)
    row = con.execute(
        "SELECT state, yaml_sha256 FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()
    con.close()
    assert row == ("MINTED", yaml_sha256)


# ---------------------------------------------------------------------
# `apply_gate_result` -- entrypoint fusionado
# ---------------------------------------------------------------------


def _gate_result(
    *, gate_id: str, campaign_id: str, candidate_id: str, verdict: Verdict,
) -> GateResult:
    return GateResult(
        gate_id=gate_id, campaign_id=campaign_id, candidate_id=candidate_id,
        verdict=verdict, artifact_path="results/run1/metrics.json",
        artifact_sha256="abc123", details={"total_evaluations": 3},
        produced_at_ms=1000,
    )


def test_apply_gate_result_pass_advances_to_declared_target(tmp_path):
    db_path, store = _make_store(tmp_path, "gate_pass.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "GENERATED")
    machine.apply_gate_result(
        store,
        _gate_result(
            gate_id="static_validation", campaign_id="camp1",
            candidate_id="cand1", verdict=Verdict.PASS,
        ),
        ts_ms=10,
    )
    store.close()
    assert _row_state(db_path, "cand1") == "STATIC_VALIDATED"


def test_apply_gate_result_fail_rejects_with_evidence_linked(tmp_path):
    db_path, store = _make_store(tmp_path, "gate_fail.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "WFO_PASSED")
    machine.apply_gate_result(
        store,
        _gate_result(
            gate_id="sensitivity", campaign_id="camp1",
            candidate_id="cand1", verdict=Verdict.FAIL,
        ),
        ts_ms=10,
    )
    store.close()
    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    log_row = con.execute(
        "SELECT actor, gate_result_id FROM campaign_transitions"
    ).fetchone()
    con.close()
    assert state == "CANDIDATE_REJECTED"
    assert log_row[0] == "gate:sensitivity"
    assert log_row[1] is not None  # evidencia linkeada, no un rechazo manual


def test_apply_gate_result_inconclusive_persists_evidence_without_transition(tmp_path):
    db_path, store = _make_store(tmp_path, "gate_inconclusive.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "REPLAY_PASSED")
    machine.apply_gate_result(
        store,
        _gate_result(
            gate_id="wfo", campaign_id="camp1", candidate_id="cand1",
            verdict=Verdict.INCONCLUSIVE,
        ),
        ts_ms=10,
    )
    store.close()
    con = sqlite3.connect(db_path)
    state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    evidence_count = con.execute(
        "SELECT COUNT(*) FROM campaign_gate_results WHERE candidate_id='cand1'"
    ).fetchone()[0]
    log_count = con.execute("SELECT COUNT(*) FROM campaign_transitions").fetchone()[0]
    con.close()
    assert state == "REPLAY_PASSED"  # sin transicion
    assert evidence_count == 1  # pero la evidencia SI se persiste (auditoria)
    assert log_count == 0


def test_apply_gate_result_engine_error_persists_evidence_without_transition(tmp_path):
    db_path, store = _make_store(tmp_path, "gate_engine_error.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "REPLAY_PASSED")
    machine.apply_gate_result(
        store,
        _gate_result(
            gate_id="wfo", campaign_id="camp1", candidate_id="cand1",
            verdict=Verdict.ENGINE_ERROR,
        ),
        ts_ms=10,
    )
    store.close()
    assert _row_state(db_path, "cand1") == "REPLAY_PASSED"


def test_apply_gate_result_pass_returns_genuine_evidence_rowid(tmp_path):
    """Judgment-day round 1, GRUPO D (WARNING): `apply_gate_result` devuelve
    `gate_result_id` desde Fase 4 (`campaign/driver.py`'s OOS linkage), pero
    ningun test pineaba que ese valor de retorno fuera el rowid GENUINO de
    `campaign_gate_results` -- una regresion que hiciera retornar `None` (o
    cualquier otro entero) hubiera pasado toda la suite en silencio. Este
    test lee directamente la fila insertada por sqlite y compara su `id`
    contra el valor devuelto, para el camino que MUTA estado (PASS,
    `apply_gate_evidence_and_transition`)."""
    db_path, store = _make_store(tmp_path, "gate_pass_returns_rowid.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "GENERATED")
    returned_id = machine.apply_gate_result(
        store,
        _gate_result(
            gate_id="static_validation", campaign_id="camp1",
            candidate_id="cand1", verdict=Verdict.PASS,
        ),
        ts_ms=10,
    )
    store.close()
    con = sqlite3.connect(db_path)
    row = con.execute(
        "SELECT id FROM campaign_gate_results WHERE candidate_id='cand1' "
        "AND gate_id='static_validation'"
    ).fetchone()
    con.close()
    assert returned_id is not None
    assert isinstance(returned_id, int)
    assert row is not None
    assert returned_id == row[0]


def test_apply_gate_result_evidence_only_also_returns_genuine_evidence_rowid(tmp_path):
    """Espejo del test anterior para el camino que NO muta estado
    (INCONCLUSIVE/ENGINE_ERROR, `record_gate_evidence_only`) -- el driver
    tambien pasa este valor de retorno a `_bind_oos_verdict_if_consuming`,
    aunque solo PASS/FAIL efectivamente lo usan para bindear (ver
    `_OOS_CONSUMING_VERDICTS`)."""
    db_path, store = _make_store(tmp_path, "gate_inconclusive_returns_rowid.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "REPLAY_PASSED")
    returned_id = machine.apply_gate_result(
        store,
        _gate_result(
            gate_id="wfo", campaign_id="camp1", candidate_id="cand1",
            verdict=Verdict.INCONCLUSIVE,
        ),
        ts_ms=10,
    )
    store.close()
    con = sqlite3.connect(db_path)
    row = con.execute(
        "SELECT id FROM campaign_gate_results WHERE candidate_id='cand1' "
        "AND gate_id='wfo'"
    ).fetchone()
    con.close()
    assert returned_id is not None
    assert row is not None
    assert returned_id == row[0]


def test_apply_gate_result_unknown_gate_id_raises_gate_ownership_error(tmp_path):
    db_path, store = _make_store(tmp_path, "gate_unknown.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "GENERATED")
    with pytest.raises(GateOwnershipError):
        machine.apply_gate_result(
            store,
            _gate_result(
                gate_id="not_a_real_gate", campaign_id="camp1",
                candidate_id="cand1", verdict=Verdict.PASS,
            ),
            ts_ms=10,
        )
    store.close()


def test_apply_gate_result_terminal_state_wins_over_unknown_gate_id(tmp_path):
    """Finding C (judgment day round 1): un candidato YA en un estado
    terminal (`CANDIDATE_REJECTED`) mas un `gate_id` desconocido mas
    `verdict=PASS` es una violacion MULTIPLE -- G3 (arista ilegal desde un
    terminal) debe ganarle a G4 (ownership del gate), igual que en
    `transition()` (`test_illegal_edge_wins_over_gate_ownership` arriba).
    Antes del fix, el orden invertido reportaba `GateOwnershipError` donde
    la spec exige `IllegalTransition`."""
    db_path, store = _make_store(tmp_path, "g3_wins_apply_gate.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "CANDIDATE_REJECTED")
    with pytest.raises(IllegalTransition):
        machine.apply_gate_result(
            store,
            _gate_result(
                gate_id="not_a_real_gate", campaign_id="camp1",
                candidate_id="cand1", verdict=Verdict.PASS,
            ),
            ts_ms=10,
        )
    store.close()
    assert _row_state(db_path, "cand1") == "CANDIDATE_REJECTED"  # sin cambios


def test_apply_gate_result_fail_with_unknown_gate_id_raises_gate_ownership_error(
    tmp_path,
):
    """Finding D (judgment day round 1): antes del fix, `GATE_TARGETS` solo
    se validaba en el camino `PASS` -- un `gate_id` inventado con
    `verdict=FAIL` pasaba todos los guards y comiteaba evidencia + una fila
    de `campaign_transitions` con `actor='gate:<inventado>'`, como si un
    gate declarado hubiera rechazado al candidato."""
    db_path, store = _make_store(tmp_path, "gate_unknown_fail.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "GENERATED")
    with pytest.raises(GateOwnershipError):
        machine.apply_gate_result(
            store,
            _gate_result(
                gate_id="not_a_real_gate", campaign_id="camp1",
                candidate_id="cand1", verdict=Verdict.FAIL,
            ),
            ts_ms=10,
        )
    store.close()
    assert _row_state(db_path, "cand1") == "GENERATED"  # sin rechazo
    con = sqlite3.connect(db_path)
    evidence_count = con.execute(
        "SELECT COUNT(*) FROM campaign_gate_results"
    ).fetchone()[0]
    log_count = con.execute("SELECT COUNT(*) FROM campaign_transitions").fetchone()[0]
    con.close()
    assert evidence_count == 0  # sin evidencia impersonando un gate falso
    assert log_count == 0


def test_apply_gate_result_evidence_only_with_unknown_gate_id_raises(tmp_path):
    """Finding D (judgment day round 1): el camino evidencia-sola
    (`INCONCLUSIVE`/`ENGINE_ERROR`) tampoco validaba `gate_id` antes del fix
    -- persistia una fila de `campaign_gate_results` para una identidad de
    gate que no existe en `GATE_TARGETS`."""
    db_path, store = _make_store(tmp_path, "gate_unknown_evidence.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "GENERATED")
    with pytest.raises(GateOwnershipError):
        machine.apply_gate_result(
            store,
            _gate_result(
                gate_id="not_a_real_gate", campaign_id="camp1",
                candidate_id="cand1", verdict=Verdict.INCONCLUSIVE,
            ),
            ts_ms=10,
        )
    store.close()
    con = sqlite3.connect(db_path)
    evidence_count = con.execute(
        "SELECT COUNT(*) FROM campaign_gate_results"
    ).fetchone()[0]
    con.close()
    assert evidence_count == 0


def test_apply_gate_result_corrupt_persisted_state_raises_taxonomy_error(tmp_path):
    """Finding E (judgment day round 1): un valor TEXT fuera del enum de 18
    miembros en `campaign_candidates.state` (fila corrupta, o escrita por
    fuera del contrato de esta capa) debe reportar `CorruptPersistedState`
    -- un miembro de la taxonomia `CampaignError` -- nunca el `ValueError`
    crudo de `CampaignState(...)`."""
    db_path, store = _make_store(tmp_path, "corrupt_state.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "GENERATED")
    con = sqlite3.connect(db_path)
    con.execute(
        "UPDATE campaign_candidates SET state='NOT_A_REAL_STATE' "
        "WHERE candidate_id='cand1'"
    )
    con.commit()
    con.close()
    with pytest.raises(CorruptPersistedState):
        machine.apply_gate_result(
            store,
            _gate_result(
                gate_id="static_validation", campaign_id="camp1",
                candidate_id="cand1", verdict=Verdict.PASS,
            ),
            ts_ms=10,
        )
    store.close()


def test_apply_gate_result_unrecognized_verdict_is_refused_before_any_write(tmp_path):
    """Finding C (judgment day round 2): `GateResult.verdict` no tiene
    validacion en runtime -- `dataclass(frozen=True)` no aplica el type hint
    `Verdict`, asi que un caller puede construir un `GateResult` con un
    valor arbitrario. ANTES del fix, el dispatch de `apply_gate_result` caia
    por default en la rama PASS para cualquier verdict que no fuera
    `Verdict.FAIL` -- avanzando el estado del candidato ante un valor
    inventado, justo lo opuesto al fail-closed que el resto de la maquina
    garantiza. Debe rehusarse incondicionalmente, sin persistir evidencia ni
    mutar el estado."""
    db_path, store = _make_store(tmp_path, "unrecognized_verdict.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "GENERATED")
    bogus_result = GateResult(
        gate_id="static_validation", campaign_id="camp1", candidate_id="cand1",
        verdict="ALGO_RARO",  # type: ignore[arg-type] -- valor no reconocido, deliberado
        artifact_path=None, artifact_sha256=None,
        details={}, produced_at_ms=1000,
    )
    with pytest.raises(UnrecognizedVerdict):
        machine.apply_gate_result(store, bogus_result, ts_ms=10)
    store.close()

    assert _row_state(db_path, "cand1") == "GENERATED"  # sin avance
    con = sqlite3.connect(db_path)
    evidence_count = con.execute(
        "SELECT COUNT(*) FROM campaign_gate_results"
    ).fetchone()[0]
    log_count = con.execute("SELECT COUNT(*) FROM campaign_transitions").fetchone()[0]
    con.close()
    assert evidence_count == 0  # ninguna evidencia persistida para un verdict falso
    assert log_count == 0


# ---------------------------------------------------------------------
# Camino generico feliz -- sanity de los dos targets permitidos
# ---------------------------------------------------------------------


def test_generic_transition_to_generated_succeeds(tmp_path):
    db_path, store = _make_store(tmp_path, "generic_ok.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "IDEA")
    machine.transition(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=CampaignState.IDEA, to_state=CampaignState.GENERATED,
        ts_ms=1, actor="owner",
    )
    store.close()
    assert _row_state(db_path, "cand1") == "GENERATED"


def test_generic_transition_to_candidate_rejected_succeeds_with_manual_actor(tmp_path):
    db_path, store = _make_store(tmp_path, "generic_reject.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", "IDEA")
    machine.transition(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=CampaignState.IDEA, to_state=CampaignState.CANDIDATE_REJECTED,
        ts_ms=1, actor="owner", reason="no longer relevant",
    )
    store.close()
    con = sqlite3.connect(db_path)
    row = con.execute(
        "SELECT actor, gate_result_id FROM campaign_transitions"
    ).fetchone()
    con.close()
    assert row == ("owner", None)  # sin gate_result_id -- rechazo manual
