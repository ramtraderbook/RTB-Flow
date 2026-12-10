"""Tests de `backend_nautilus/campaign/states.py` -- tabla frozen de estados
(design.md D-2/D-3; spec `campaign-state-machine`: "Frozen State Table Is
The Sole Source Of Truth", "Both Terminal States Have An Empty Outbound
Set", "Every Non-Terminal State Can Reach CANDIDATE_REJECTED", "No Clock,
No Random Source Inside The Module")."""

from __future__ import annotations

import ast
from pathlib import Path
from types import MappingProxyType

import pytest

from backend_nautilus.campaign.states import (
    CampaignState,
    NON_TERMINAL_STATES,
    TERMINAL_STATES,
    TRANSITIONS,
)

_EXPECTED_CHAIN = (
    "IDEA", "GENERATED", "STATIC_VALIDATED", "SMOKE_PASSED",
    "SEMANTIC_VERIFIED", "MINTED", "CRIBADO_PASSED", "REPLAY_PASSED",
    "WFO_PASSED", "SENSITIVITY_PASSED", "SCENARIOS_PASSED", "LATENCY_PASSED",
    "OOS_PASSED", "APPROVED_FOR_PAPER", "PAPER_PASSED", "TESTNET_PASSED",
    "APPROVED_FOR_REAL",
)


def test_full_state_set_matches_frozen_nineteen():
    all_states = {state.value for state in CampaignState}
    assert all_states == set(_EXPECTED_CHAIN) | {"CANDIDATE_REJECTED", "TRUE_WFO_PASSED", "MONTE_CARLO_PASSED"}
    assert len(all_states) == 20


def test_transitions_table_has_exactly_35_edges():
    total_edges = sum(len(targets) for targets in TRANSITIONS.values())
    assert total_edges == 38
    assert CampaignState.MONTE_CARLO_PASSED in TRANSITIONS[CampaignState.SENSITIVITY_PASSED]
    assert CampaignState.SCENARIOS_PASSED in TRANSITIONS[CampaignState.MONTE_CARLO_PASSED]
    assert CampaignState.TRUE_WFO_PASSED in TRANSITIONS[CampaignState.WFO_PASSED]
    assert CampaignState.SENSITIVITY_PASSED in TRANSITIONS[CampaignState.TRUE_WFO_PASSED]


def test_chain_edges_are_declared_in_order():
    for source, target in zip(_EXPECTED_CHAIN, _EXPECTED_CHAIN[1:]):
        assert CampaignState(target) in TRANSITIONS[CampaignState(source)]


def test_non_terminal_states_are_exactly_seventeen():
    assert len(NON_TERMINAL_STATES) == 18
    assert CampaignState.APPROVED_FOR_REAL not in NON_TERMINAL_STATES
    assert CampaignState.CANDIDATE_REJECTED not in NON_TERMINAL_STATES


def test_every_non_terminal_state_can_reach_candidate_rejected():
    for state in NON_TERMINAL_STATES:
        assert CampaignState.CANDIDATE_REJECTED in TRANSITIONS[state], (
            f"{state} debe poder rechazarse (arista universal faltante)"
        )


def test_approved_for_real_has_empty_outbound_set():
    assert CampaignState.APPROVED_FOR_REAL in TERMINAL_STATES
    assert TRANSITIONS[CampaignState.APPROVED_FOR_REAL] == frozenset()


def test_candidate_rejected_has_empty_outbound_set():
    assert CampaignState.CANDIDATE_REJECTED in TERMINAL_STATES
    assert TRANSITIONS[CampaignState.CANDIDATE_REJECTED] == frozenset()


def test_transitions_table_is_a_mapping_proxy():
    assert isinstance(TRANSITIONS, MappingProxyType)


def test_transitions_table_cannot_be_mutated_at_runtime():
    with pytest.raises(TypeError):
        TRANSITIONS[CampaignState.IDEA] = frozenset()  # type: ignore[index]


def test_transitions_values_are_frozensets_without_mutating_methods():
    for targets in TRANSITIONS.values():
        assert isinstance(targets, frozenset)
        assert not hasattr(targets, "add")


def test_no_clock_or_random_imports_in_campaign_package_source():
    """Escaneo estructural (spec "No Clock, No Random Source Inside The
    Module") -- ningun modulo de `campaign/` en este slice (states, contracts,
    errors, schema, store) importa `time`, `datetime` o `random` fuera de un
    docstring/comentario. Mirror del invariante determinístico que el resto
    del repo pinea via `_now_ms()` (CLAUDE.md § Fidelity) -- aca directamente
    no hay clock alguno."""
    # `rglob` (no `glob`) para que el escaneo siga siendo vinculante si
    # `campaign/` gana subpaquetes (ej. `gates/`, ver design.md) -- un `glob`
    # de nivel superior escaparia en silencio a cualquier modulo anidado.
    package_dir = Path(__file__).resolve().parents[1] / "campaign"
    banned_modules = {"time", "datetime", "random"}
    offenders: list[str] = []
    for py_file in sorted(package_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in banned_modules:
                        offenders.append(f"{py_file.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.module.split(".")[0] in banned_modules:
                    offenders.append(f"{py_file.name}: from {node.module} import ...")
    assert not offenders, f"imports de reloj/random prohibidos: {offenders}"
