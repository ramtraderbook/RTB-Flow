"""Contratos stdlib-only del gate uniforme (design.md D-5, "shape only" --
el protocolo `Gate` completo y los modulos `gates/*` llegan en una fase
posterior; este slice solo fija la FORMA de la evidencia que un gate produce).

REGLA DE IMPORTS (design.md, tabla de capas): `contracts.py` es stdlib-only,
igual que `schema.py` y `states.py`. Deliberadamente NO importa
`campaign.states` -- `GATE_TARGETS` mapea `gate_id -> nombre de estado
destino` como `str`, no contra `CampaignState`, para preservar esa frontera.
`machine.py` (fuera del alcance de este slice) es responsable de resolver
esos strings contra `CampaignState` al consumir el mapa.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Any


def _freeze(value: Any) -> Any:
    """Congela `value` recursivamente, depth-first: mappings -> `MappingProxyType`
    (recursando sobre cada valor primero), listas/tuplas -> `tuple` (recursando
    sobre cada elemento), y cualquier otro tipo (str/int/float/bool/None/etc.)
    se devuelve tal cual -- ya inmutable. Ningun objeto mutable sobrevive en
    ningun nivel de la estructura resultante."""
    if isinstance(value, dict):
        return MappingProxyType({k: _freeze(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(v) for v in value)
    return value


def _unfreeze(value: Any) -> Any:
    """Inverso de `_freeze`: desenvuelve `MappingProxyType` a `dict` y `tuple`
    a `list`, recursivamente, produciendo una estructura 100% stdlib JSON-
    serializable (`dict`/`list`/str/int/float/bool/None)."""
    if isinstance(value, MappingProxyType):
        return {k: _unfreeze(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [_unfreeze(v) for v in value]
    return value


class Verdict(str, Enum):
    """Veredicto uniforme que devuelve `Gate.evaluate()` (design.md D-5).

    `INCONCLUSIVE`/`ENGINE_ERROR` nunca rechazan ni avanzan un candidato --
    solo `PASS`/`FAIL` mutan estado (ver D-3, mapeo de veredicto en
    `apply_gate_result`, fuera del alcance de este slice).
    """

    PASS = "PASS"
    FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"
    ENGINE_ERROR = "ENGINE_ERROR"


@dataclass(frozen=True)
class GateResult:
    """Evidencia inmutable producida por un gate de solo-lectura (design.md D-5).

    `details` guarda los agregados EXACTOS de los que se derivo el veredicto
    -- nunca un resumen re-derivable de otra fuente (esto es lo que
    `reporting.py`, fuera de alcance, re-verifica contra `details_json` antes
    de confiar en un `verdict` almacenado).

    `frozen=True` solo impide reasignar un atributo (`result.details = ...`);
    sin `__post_init__` un `dict` mutable adentro seguiria permitiendo
    `result.details['x'] = 999` despues de construido, violando la
    inmutabilidad de la evidencia. Por eso `__post_init__` normaliza el
    payload con `_freeze()` -- inmutabilidad PROFUNDA (recursiva, depth-first):
    todo `dict` anidado se vuelve `MappingProxyType` y toda `list`/`tuple`
    anidada se vuelve `tuple`, en TODOS los niveles de la estructura, no solo
    el superior.

    `MappingProxyType`/`tuple` NO son JSON-serializables (`json.dumps` los
    rechaza) -- `details_json TEXT NOT NULL` (`schema.py`) exige un `dict`/
    `list` plano. `to_plain_dict()` es la UNICA via soportada para volver a
    esa forma: desenvuelve `details` recursivamente a stdlib puro, listo para
    `json.dumps(...)`.
    """

    gate_id: str
    campaign_id: str
    candidate_id: str
    verdict: Verdict
    artifact_path: str | None
    artifact_sha256: str | None
    details: dict
    produced_at_ms: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "details", _freeze(dict(self.details)))

    def to_plain_dict(self) -> dict:
        """Devuelve `details` como `dict` plano JSON-serializable (stdlib
        puro: `dict`/`list`/str/int/float/bool/None), desenvolviendo
        recursivamente los `MappingProxyType`/`tuple` de la congelacion
        profunda. Es la via soportada para poblar `details_json` (`schema.py`,
        `campaign_gate_results.details_json TEXT NOT NULL`)."""
        return _unfreeze(self.details)


# Mapa estatico gate_id -> nombre del estado destino (str deliberado, ver
# docstring de modulo). Cubre los 14 estados gate-owned de la cadena de 17:
# se excluyen IDEA/GENERATED (genericos, dueños de `transition()`) y MINTED
# (entrypoint propio `mint()` -- ver D-3). `machine.apply_gate_result()`
# (fuera del alcance de este slice) usa esta tabla para resolver el CAS
# destino de cada gate.
GATE_TARGETS: MappingProxyType[str, str] = MappingProxyType(
    {
        "static_validation": "STATIC_VALIDATED",
        "smoke": "SMOKE_PASSED",
        "semantic_verification": "SEMANTIC_VERIFIED",
        "cribado": "CRIBADO_PASSED",
        "replay": "REPLAY_PASSED",
        "wfo": "WFO_PASSED",
        "true_wfo": "TRUE_WFO_PASSED",
        "sensitivity": "SENSITIVITY_PASSED",
        "monte_carlo": "MONTE_CARLO_PASSED",
        "scenarios": "SCENARIOS_PASSED",
        "latency": "LATENCY_PASSED",
        "oos": "OOS_PASSED",
        "approved_for_paper": "APPROVED_FOR_PAPER",
        "paper": "PAPER_PASSED",
        "testnet": "TESTNET_PASSED",
        "approved_for_real": "APPROVED_FOR_REAL",
    }
)
