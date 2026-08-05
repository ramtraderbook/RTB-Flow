"""Tests de `machine.py` -- rechazo universal alcanzable desde cualquier
estado no-terminal, por AMBOS entrypoints legitimos, y ambos terminales
rehusan toda transicion saliente (design.md D-2; spec `campaign-state-
machine` "Every Non-Terminal State Can Reach CANDIDATE_REJECTED" +
"Both Terminal States Have An Empty Outbound Set").

Nota de alcance (tasks.md 1.11): la propiedad puramente estructural de la
tabla frozen ("cada estado no-terminal tiene la arista universal") ya la
cubre `test_campaign_states.py::test_every_non_terminal_state_can_reach_candidate_rejected`
en PR1a. Este archivo prueba el COMPORTAMIENTO end-to-end via `machine.py`:
la escritura realmente sucede (o realmente se rehusa) para cada estado."""

from __future__ import annotations

import sqlite3

import pytest

from backend_nautilus.campaign import machine
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.errors import IllegalTransition
from backend_nautilus.campaign.states import (
    NON_TERMINAL_STATES,
    TERMINAL_STATES,
    CampaignState,
)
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


def _seed_candidate(db_path: str, campaign_id: str, candidate_id: str, state: str) -> None:
    con = sqlite3.connect(db_path)
    con.execute(
        "INSERT INTO campaign_candidates (candidate_id, campaign_id, state, "
        "created_at_ms, updated_at_ms) VALUES (?, ?, ?, 0, 0)",
        (candidate_id, campaign_id, state),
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


@pytest.mark.parametrize("state", sorted(NON_TERMINAL_STATES))
def test_manual_rejection_reaches_candidate_rejected_from_every_non_terminal_state(
    tmp_path, state,
):
    """Camino generico (`transition()`, manual/owner-initiated, sin
    evidencia de gate) -- spec "Rejection reachable from the very first
    state" generalizada a los 16 estados."""
    db_path, store = _make_store(tmp_path, f"manual_{state.value}.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", state.value)

    machine.transition(
        store, campaign_id="camp1", candidate_id="cand1",
        from_state=state, to_state=CampaignState.CANDIDATE_REJECTED,
        ts_ms=1, actor="owner", reason="manual reject",
    )
    store.close()
    assert _row_state(db_path, "cand1") == "CANDIDATE_REJECTED"


@pytest.mark.parametrize("state", sorted(NON_TERMINAL_STATES))
def test_gate_fail_reaches_candidate_rejected_from_every_non_terminal_state(
    tmp_path, state,
):
    """Camino gate-initiated (`apply_gate_result()` con `verdict=FAIL`) --
    spec "Rejection reachable from a late-stage state via a gate FAIL"
    generalizada a los 16 estados. El estado `GENERATED` en particular
    prueba que un gate PUEDE rechazar aun cuando ese target no es
    gate-owned para el camino GENERICO (la ruta de evidencia es distinta)."""
    db_path, store = _make_store(tmp_path, f"gate_{state.value}.db")
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", state.value)

    gate_result = GateResult(
        gate_id="smoke", campaign_id="camp1", candidate_id="cand1",
        verdict=Verdict.FAIL, artifact_path="results/run/metrics.json",
        artifact_sha256="abc123", details={"reason": "failed"},
        produced_at_ms=1000,
    )
    machine.apply_gate_result(store, gate_result, ts_ms=1)
    store.close()

    con = sqlite3.connect(db_path)
    row_state = con.execute(
        "SELECT state FROM campaign_candidates WHERE candidate_id='cand1'"
    ).fetchone()[0]
    gate_result_id = con.execute(
        "SELECT gate_result_id FROM campaign_transitions"
    ).fetchone()[0]
    con.close()
    assert row_state == "CANDIDATE_REJECTED"
    assert gate_result_id is not None  # evidencia SIEMPRE linkeada via gate


@pytest.mark.parametrize("terminal_state", sorted(TERMINAL_STATES))
@pytest.mark.parametrize(
    "target",
    [s for s in CampaignState],
)
def test_terminal_states_refuse_every_outbound_transition(
    tmp_path, terminal_state, target,
):
    db_path, store = _make_store(
        tmp_path, f"terminal_{terminal_state.value}_{target.value}.db"
    )
    _seed_campaign(db_path, "camp1")
    _seed_candidate(db_path, "camp1", "cand1", terminal_state.value)

    with pytest.raises(IllegalTransition):
        machine.transition(
            store, campaign_id="camp1", candidate_id="cand1",
            from_state=terminal_state, to_state=target,
            ts_ms=1, actor="owner",
        )
    store.close()
    assert _row_state(db_path, "cand1") == terminal_state.value
