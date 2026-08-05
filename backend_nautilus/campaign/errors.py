"""Taxonomia de errores de la capa de gobierno de campanas (design.md D-2,
guards G1..G6 + G-transporte del store) y spec `campaign-persistence`/
`campaign-oos-onelook`.

SOLO stdlib. Cada guard de `machine.py` (fuera del alcance de este slice)
levanta EXACTAMENTE una de estas clases, en el orden fijo G1->G6 documentado
en design.md D-2; ningun guard mas tardio puede enmascarar a uno anterior
levantando la clase equivocada.
"""

from __future__ import annotations


class CampaignError(Exception):
    """Base comun de todo error de dominio de la capa de gobierno de campanas."""


class CampaignNotFound(CampaignError):
    """G1 -- el `campaign_id` de la solicitud no refiere a una fila persistida."""


class CandidateNotFound(CampaignError):
    """G2 -- el `candidate_id` no existe, o existe bajo OTRA campana.

    Un mismatch cross-campana se trata SIEMPRE como "no existe tal candidato
    bajo esta campana", nunca como una escritura obsoleta (`StaleStateError`)
    -- identidad se verifica antes que el CAS (spec "Cross-campaign candidate
    mismatch is CandidateNotFound, never a stale-write").
    """


class IllegalTransition(CampaignError):
    """G3 -- `(from_state, to_state)` no es una arista declarada en la tabla
    frozen (`campaign.states.TRANSITIONS`). Tambien cubre el intento de
    transicionar desde un estado terminal (ninguno tiene aristas salientes)."""


class UnrecognizedVerdict(CampaignError):
    """Guard de entrada de `apply_gate_result` (Finding C, judgment day round
    2), anterior a G1..G6: `GateResult.verdict` no tiene validacion en
    runtime mas alla del type hint (un `dataclass` no la aplica), y el
    dispatch por verdict de `apply_gate_result` antes caia por default en la
    rama PASS -- avanzando el estado -- para CUALQUIER valor no reconocido.
    Esta clase fuerza el default fail-closed correcto: un verdict que no sea
    exactamente un miembro de `Verdict` (`PASS`/`FAIL`/`INCONCLUSIVE`/
    `ENGINE_ERROR`) se rehusa incondicionalmente, sin persistir evidencia ni
    tocar el estado del candidato."""


class GateOwnershipError(CampaignError):
    """G4 -- el entrypoint generico `transition()` fue invocado hacia un
    `to_state` gate-owned (todo estado salvo `GENERATED`/`CANDIDATE_REJECTED`
    para ese entrypoint). Se levanta incondicionalmente, sin importar si las
    precondiciones del target o el snapshot CAS serian validos."""


class PreconditionFailed(CampaignError):
    """G5 -- base de las precondiciones especificas del target mas alla de
    la legalidad de la arista. Subclases: `OwnerApprovalMissing`,
    `OosAlreadySpentError`."""


class OwnerApprovalMissing(PreconditionFailed):
    """`mint()` requiere `owner_approval_ts_ms` persistido; ausente ⇒ este error."""


class OosAlreadySpentError(PreconditionFailed):
    """El presupuesto OOS de la campana (uno por `campaign_id`, nunca por
    candidato) ya fue revelado/consumido por otro candidato (spec
    `campaign-oos-onelook`)."""


class StaleStateError(CampaignError):
    """G6 -- el UPDATE condicional (CAS) no matcheo ninguna fila
    (`rowcount != 1`): el snapshot del caller ya no coincide con el estado
    on-disk. La fila queda sin modificar (design.md D-2)."""


class CorruptPersistedState(CampaignError):
    """El valor TEXT persistido en `campaign_candidates.state` no pertenece
    al enum de 18 miembros de `CampaignState` -- fila corrupta, o escrita por
    fuera del contrato de esta capa. `machine.py` envuelve `CampaignState(...)`
    con este error en vez de dejar escapar el `ValueError` crudo de `Enum()`
    (taxonomia de errores del modulo, judgment day round 1 Finding E)."""


class StoreBusyError(CampaignError):
    """El write-lock de sqlite3 no se pudo adquirir dentro del
    `busy_timeout` configurado (>= 10000ms por defecto, design.md D-6):
    lock/busy contention genuina y transitoria, reconocida por el mensaje de
    `sqlite3.OperationalError` (`store._is_busy_error`). Cualquier OTRO
    `sqlite3.OperationalError` (schema sin inicializar, filesystem read-only,
    disco corrupto, DB malformada -- fallos PERMANENTES) se propaga crudo
    fuera de `store.py` sin envolver: el caller debe manejar
    `sqlite3.OperationalError` cruda ademas de `StoreBusyError`."""
