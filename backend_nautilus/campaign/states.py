"""Tabla frozen de estados del ciclo de vida candidato->campana (design.md D-2/D-3;
spec `campaign-state-machine` "Frozen State Table Is The Sole Source Of Truth").

Este modulo es la UNICA fuente de verdad sobre que transiciones son legales.
Ningun otro modulo de la capa (incluido `machine.py`, fuera del alcance de
este slice) puede decidir la legalidad de una arista por su cuenta -- todos
consultan `TRANSITIONS`, el mismo objeto.

SOLO stdlib -- design.md D-1, tabla de imports ("contracts.py, schema.py |
stdlib"). `states.py` reemplaza el bloque "States" que el arbol de modulos de
design.md originalmente listaba dentro de `contracts.py`; se extrajo a su
propio archivo (ver tasks.md 1.2) pero conserva la misma restriccion: nada
fuera de la biblioteca estandar.

No hay lectura de reloj ni de fuente aleatoria en este modulo (spec "No
Clock, No Random Source Inside The Module") -- la tabla es pura data
construida una unica vez al importar.
"""

from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType


class CampaignState(StrEnum):
    """Los 17 estados de la cadena lineal + el unico estado absorbente
    `CANDIDATE_REJECTED` = 18 estados en total (spec "Full state set matches
    the frozen 18")."""

    IDEA = "IDEA"
    GENERATED = "GENERATED"
    STATIC_VALIDATED = "STATIC_VALIDATED"
    SMOKE_PASSED = "SMOKE_PASSED"
    SEMANTIC_VERIFIED = "SEMANTIC_VERIFIED"
    MINTED = "MINTED"
    CRIBADO_PASSED = "CRIBADO_PASSED"
    REPLAY_PASSED = "REPLAY_PASSED"
    WFO_PASSED = "WFO_PASSED"
    TRUE_WFO_PASSED = "TRUE_WFO_PASSED"
    SENSITIVITY_PASSED = "SENSITIVITY_PASSED"
    MONTE_CARLO_PASSED = "MONTE_CARLO_PASSED"
    SCENARIOS_PASSED = "SCENARIOS_PASSED"
    LATENCY_PASSED = "LATENCY_PASSED"
    OOS_PASSED = "OOS_PASSED"
    APPROVED_FOR_PAPER = "APPROVED_FOR_PAPER"
    PAPER_PASSED = "PAPER_PASSED"
    TESTNET_PASSED = "TESTNET_PASSED"
    APPROVED_FOR_REAL = "APPROVED_FOR_REAL"
    CANDIDATE_REJECTED = "CANDIDATE_REJECTED"


# La cadena lineal de 17 estados, en el orden declarado por la spec. 16
# aristas consecutivas (IDEA->GENERATED, GENERATED->STATIC_VALIDATED, ...,
# TESTNET_PASSED->APPROVED_FOR_REAL).
_CHAIN: tuple[CampaignState, ...] = (
    CampaignState.IDEA,
    CampaignState.GENERATED,
    CampaignState.STATIC_VALIDATED,
    CampaignState.SMOKE_PASSED,
    CampaignState.SEMANTIC_VERIFIED,
    CampaignState.MINTED,
    CampaignState.CRIBADO_PASSED,
    CampaignState.REPLAY_PASSED,
    CampaignState.WFO_PASSED,
    CampaignState.SENSITIVITY_PASSED,
    CampaignState.SCENARIOS_PASSED,
    CampaignState.LATENCY_PASSED,
    CampaignState.OOS_PASSED,
    CampaignState.APPROVED_FOR_PAPER,
    CampaignState.PAPER_PASSED,
    CampaignState.TESTNET_PASSED,
    CampaignState.APPROVED_FOR_REAL,
)

# Ambos estados terminales: ninguno MAY be el `from_state` de ninguna arista
# (spec "Both Terminal States Have An Empty Outbound Set").
TERMINAL_STATES: frozenset[CampaignState] = frozenset(
    {CampaignState.APPROVED_FOR_REAL, CampaignState.CANDIDATE_REJECTED}
)

# Los 16 estados restantes -- cada uno gana la arista universal de rechazo
# (spec "Every Non-Terminal State Can Reach CANDIDATE_REJECTED").
NON_TERMINAL_STATES: frozenset[CampaignState] = frozenset(
    state for state in CampaignState if state not in TERMINAL_STATES
)


def _build_transitions() -> MappingProxyType[CampaignState, frozenset[CampaignState]]:
    """Construye la tabla de transiciones legales: 16 aristas de cadena + 16
    de rechazo universal = 32 aristas totales (spec "Table is the only
    transition authority"). Se ejecuta una unica vez al importar el modulo.

    El resultado se envuelve en `MappingProxyType` sobre un dict cuyos
    valores son `frozenset` -- ninguna escritura posterior puede reemplazar
    una entrada (`MappingProxyType` rechaza `__setitem__`) ni mutar un valor
    (`frozenset` no expone metodos mutadores). `test_campaign_states.py`
    verifica ambas propiedades.
    """
    edges: dict[CampaignState, set[CampaignState]] = {
        state: set() for state in CampaignState
    }
    for source, target in zip(_CHAIN, _CHAIN[1:]):
        edges[source].add(target)
    edges[CampaignState.WFO_PASSED].add(CampaignState.TRUE_WFO_PASSED)
    edges[CampaignState.TRUE_WFO_PASSED].add(CampaignState.SENSITIVITY_PASSED)
    edges[CampaignState.SENSITIVITY_PASSED].add(CampaignState.MONTE_CARLO_PASSED)
    edges[CampaignState.MONTE_CARLO_PASSED].add(CampaignState.SCENARIOS_PASSED)
    for state in NON_TERMINAL_STATES:
        edges[state].add(CampaignState.CANDIDATE_REJECTED)
    return MappingProxyType(
        {state: frozenset(targets) for state, targets in edges.items()}
    )


TRANSITIONS: MappingProxyType[CampaignState, frozenset[CampaignState]] = _build_transitions()
