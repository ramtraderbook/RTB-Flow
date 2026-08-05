"""Determinismo de `machine.py`: la MISMA secuencia scriptada de llamadas
con los MISMOS `ts_ms` produce un `campaign_transitions` (+ `campaign_gate_
results`, + el `yaml_sha256` estampado por `mint()`) idéntico campo-por-campo
entre dos corridas independientes -- incluida una comparación de texto CRUDO
(sin parsear) para `details_json` y para el propio `yaml_sha256`, que esas sí
son byte-a-byte -- mismo espiritu que `backend/tests/test_backtest_
determinism.py` (CLAUDE.md § Fidelity), generalizado a la capa de gobierno de
campañas (spec `campaign-state-machine` "No Clock, No Random Source Inside
The Module": "Identical inputs produce identical persisted timestamps").

Correccion de judgment day round 1, Finding F: la secuencia scriptada antes
terminaba en un rechazo manual SIN llegar a llamar `mint()` -- el hash
`yaml_sha256` que `mint()` estampa (design.md D-3/D-7) no tenia NINGUNA
cobertura de determinismo. Ahora la secuencia sigue hasta `SEMANTIC_VERIFIED`,
simula el checkpoint de aprobacion del owner (una fila `owner_approval_ts_ms`
escrita directo por SQL crudo -- este checkpoint todavia no tiene un
entrypoint dedicado en `machine.py`/`store.py`, ver docstring de
`mint()`/`OwnerApprovalMissing`), llama `mint()` de verdad, y RECIEN despues
ejercita el rechazo manual universal (`MINTED -> CANDIDATE_REJECTED`, arista
legal para todo estado no-terminal) -- cubriendo asi los DOS targets del
entrypoint generico Y el entrypoint dedicado de minting en la misma
secuencia."""

from __future__ import annotations

import hashlib
import json
import sqlite3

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


def _seed_candidate(db_path: str, campaign_id: str, candidate_id: str) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "created_at_ms, updated_at_ms) VALUES (?, ?, 'IDEA', 0, 0)",
        (candidate_id, campaign_id),
    )
    con.commit()
    con.close()


def _run_scripted_sequence(db_path: str) -> None:
    """Secuencia FIJA: `transition` (generico, IDEA->GENERATED) ->
    `apply_gate_result` PASS (fusionado, static_validation) -> `apply_gate_
    result` INCONCLUSIVE (evidencia sin transicion, smoke) -> `apply_gate_
    result` PASS (smoke) -> `apply_gate_result` PASS (semantic_verification)
    -> checkpoint de aprobacion del owner (SQL crudo directo, ver docstring
    de modulo) -> `mint()` (entrypoint dedicado, estampa `yaml_sha256`) ->
    `transition` (generico, rechazo universal MINTED->CANDIDATE_REJECTED).
    Cada `ts_ms`/`produced_at_ms` es un LITERAL hardcodeado -- ninguno se lee
    de un reloj."""
    store = CampaignStore(db_path)
    store.ensure_schema()
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1")

    machine.transition(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=CampaignState.IDEA, to_state=CampaignState.GENERATED,
        ts_ms=1000, actor="owner", reason="authored",
    )
    machine.apply_gate_result(
        store,
        GateResult(
            gate_id="static_validation", campaign_id="camp1",
            candidate_id="cand1", verdict=Verdict.PASS,
            artifact_path="results/run1/static.json",
            artifact_sha256="deadbeef",
            details={"rules_checked": ["R01", "R02"], "passed": True},
            produced_at_ms=2000,
        ),
        ts_ms=2100,
    )
    machine.apply_gate_result(
        store,
        GateResult(
            gate_id="smoke", campaign_id="camp1", candidate_id="cand1",
            verdict=Verdict.INCONCLUSIVE, artifact_path=None,
            artifact_sha256=None, details={"reason": "subprocess timeout"},
            produced_at_ms=3000,
        ),
        ts_ms=3100,
    )
    machine.apply_gate_result(
        store,
        GateResult(
            gate_id="smoke", campaign_id="camp1", candidate_id="cand1",
            verdict=Verdict.PASS, artifact_path="results/run1/smoke.json",
            artifact_sha256="cafef00d",
            details={"total_evaluations": 5}, produced_at_ms=4000,
        ),
        ts_ms=4100,
    )
    machine.apply_gate_result(
        store,
        GateResult(
            gate_id="semantic_verification", campaign_id="camp1",
            candidate_id="cand1", verdict=Verdict.PASS,
            artifact_path="results/run1/semantic.json",
            artifact_sha256="ba5eba11",
            details={"checks": ["intent_match"], "passed": True},
            produced_at_ms=5000,
        ),
        ts_ms=5100,
    )
    # Checkpoint de aprobacion del owner: `mint()` exige `owner_approval_
    # ts_ms` Y `approved_params_sha256` persistidos (G5, `OwnerApprovalMissing`
    # + `ApprovedParametersStale`, Finding A judgment day round 1). Existe un
    # entrypoint dedicado para setearlo (`authoring.approve_parameters()`,
    # slice P2) -- este test lo escribe directo por SQL con LITERALES
    # hardcodeados a proposito, para ejercitar el determinismo del propio
    # `mint()` sin acoplarse a ese entrypoint.
    con = sqlite3.connect(db_path)
    con.execute(
        "UPDATE campaign_candidates SET owner_approval_ts_ms = ?, "
        "approved_params_sha256 = ? WHERE candidate_id = 'cand1'",
        (5500, "deterministic_params_hash"),
    )
    con.commit()
    con.close()
    machine.mint(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=CampaignState.SEMANTIC_VERIFIED,
        yaml_bytes=b"strategy: v1 fake",
        params_sha256="deterministic_params_hash",
        ts_ms=6000, actor="owner",
    )
    machine.transition(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=CampaignState.MINTED,
        to_state=CampaignState.CANDIDATE_REJECTED,
        ts_ms=7000, actor="owner", reason="deprioritized",
    )
    store.close()


def _dump_transitions(db_path: str) -> list[tuple]:
    con = sqlite3.connect(db_path)
    rows = con.execute(
        "SELECT campaign_id, candidate_id, from_state, to_state, ts_ms, "
        "actor, reason, gate_result_id FROM campaign_transitions ORDER BY id"
    ).fetchall()
    con.close()
    return rows


def _dump_gate_results(db_path: str) -> list[tuple]:
    con = sqlite3.connect(db_path)
    rows = con.execute(
        "SELECT campaign_id, candidate_id, gate_id, verdict, artifact_path, "
        "artifact_sha256, details_json, produced_at_ms FROM "
        "campaign_gate_results ORDER BY id"
    ).fetchall()
    con.close()
    return rows


def _dump_candidate_yaml_sha256(db_path: str, candidate_id: str) -> str | None:
    """El `yaml_sha256` que `mint()` estampa vive en `campaign_candidates`,
    NO en `campaign_transitions`/`campaign_gate_results` -- ninguno de los
    dos dumps de arriba lo cubre, por eso necesita su propio dump (Finding
    F)."""
    con = sqlite3.connect(db_path)
    row = con.execute(
        "SELECT yaml_sha256 FROM campaign_candidates WHERE candidate_id = ?",
        (candidate_id,),
    ).fetchone()
    con.close()
    return row[0] if row else None


def test_identical_scripted_sequence_produces_byte_identical_transition_log(tmp_path):
    db_path_a = str(tmp_path / "run_a.db")
    db_path_b = str(tmp_path / "run_b.db")

    _run_scripted_sequence(db_path_a)
    _run_scripted_sequence(db_path_b)

    transitions_a = _dump_transitions(db_path_a)
    transitions_b = _dump_transitions(db_path_b)
    assert transitions_a == transitions_b
    # 1 transition() [IDEA->GENERATED] + 3 apply_gate_result(PASS)
    # [static_validation, smoke, semantic_verification] + 1 mint()
    # + 1 transition() [MINTED->CANDIDATE_REJECTED] = 6 filas de log; el
    # apply_gate_result(INCONCLUSIVE) NO agrega fila de log (D-3).
    assert len(transitions_a) == 6

    # `gate_result_id` es un AUTOINCREMENT -- distinto entre corridas solo si
    # el conteo de filas previas difiere; con secuencias identicas debe
    # coincidir tambien numericamente, no solo en forma.
    gate_ids_a = [row[-1] for row in transitions_a if row[-1] is not None]
    gate_ids_b = [row[-1] for row in transitions_b if row[-1] is not None]
    assert gate_ids_a == gate_ids_b


def test_identical_scripted_sequence_produces_byte_identical_gate_evidence(tmp_path):
    db_path_a = str(tmp_path / "run_a.db")
    db_path_b = str(tmp_path / "run_b.db")

    _run_scripted_sequence(db_path_a)
    _run_scripted_sequence(db_path_b)

    evidence_a = _dump_gate_results(db_path_a)
    evidence_b = _dump_gate_results(db_path_b)
    assert evidence_a == evidence_b
    # static_validation PASS + smoke INCONCLUSIVE + smoke PASS +
    # semantic_verification PASS; `mint()` NO produce fila de evidencia (no
    # es una evaluacion, D-3).
    assert len(evidence_a) == 4

    # `details_json` debe serializar identico byte a byte -- confirma que
    # `GateResult.to_plain_dict()` + `json.dumps` no introducen no-determinismo
    # (ej. orden de claves de un set, o un float con reproducibilidad fragil).
    details_a = [json.loads(row[6]) for row in evidence_a]
    details_b = [json.loads(row[6]) for row in evidence_b]
    assert details_a == details_b
    assert evidence_a[0][6] == evidence_b[0][6]  # comparacion de STRING cruda, no solo parseada


def test_identical_scripted_sequence_produces_byte_identical_yaml_sha256_stamp(tmp_path):
    """El `yaml_sha256` que `mint()` estampa en `campaign_candidates` (Finding
    F) -- la secuencia scriptada antes nunca llamaba `mint()`, asi que este
    valor no tenia NINGUNA cobertura de determinismo."""
    db_path_a = str(tmp_path / "run_a_sha.db")
    db_path_b = str(tmp_path / "run_b_sha.db")

    _run_scripted_sequence(db_path_a)
    _run_scripted_sequence(db_path_b)

    sha_a = _dump_candidate_yaml_sha256(db_path_a, "cand1")
    sha_b = _dump_candidate_yaml_sha256(db_path_b, "cand1")
    assert sha_a is not None
    assert sha_a == sha_b  # comparacion de STRING cruda -- byte a byte
    assert sha_a == hashlib.sha256(b"strategy: v1 fake").hexdigest()
