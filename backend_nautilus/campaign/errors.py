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
    `OosAlreadySpentError`, `ApprovedParametersStale`."""


class OwnerApprovalMissing(PreconditionFailed):
    """`mint()` requiere `owner_approval_ts_ms` persistido; ausente ⇒ este error."""


class ApprovedParametersStale(PreconditionFailed):
    """`mint()` (G5) rehusa: el hash del espacio de parametros aprobado
    (`approved_params_sha256`, estampado por `approve_parameters()`) no
    coincide con el hash del espacio de parametros que el caller declara
    estar minteando (Finding A, judgment day round 1 -- CRITICAL: el
    checkpoint del owner era "presence-only" y nunca se ataba al contenido
    de la propuesta que aprobaba). Es la defensa estructural contra ese
    defecto: una aprobacion valida en el momento en que se otorgo puede
    quedar STALE si el espacio de parametros se revisa despues (V1
    aprobado, V2 minteado) -- `mint()` nunca lee `params_json` a ciegas,
    siempre compara contenido contra contenido antes de congelar el YAML."""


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


# ----------------------------------------------------------------------
# Extensiones Fase 2 (design.md D-7, `campaign/authoring.py`) -- taxonomia
# del front-end de authoring: `StrategyBrief.validate()` y el contrato
# NUEVO `acceptance_examples.json` (spec `strategy-authoring-frontend`).
# Todas heredan de `CampaignError`, mismo contrato que G1..G6 de arriba.
# ----------------------------------------------------------------------


class MissingBriefSectionError(CampaignError):
    """`StrategyBrief` omite una o mas de sus 8 secciones requeridas (spec
    "A brief missing any of the eight sections MUST be refused at IDEA
    creation -- no partial campaign is created"). Nunca se completa la
    seccion faltante con un default silencioso."""


class UnsupportedSymbolError(CampaignError):
    """`StrategyBrief.symbol` no pertenece a `authoring.SUPPORTED_SYMBOLS`
    (hoy: solo `BTCUSDT`, spec "Symbol Validates Fail-Closed Against The
    Supported Set"). Nunca hay fallback silencioso a un simbolo soportado.
    Tambien cubre un `symbol` de tipo incorrecto (no-`str`, incluido un
    valor no hasheable como una lista) -- se verifica `isinstance(str)`
    ANTES del chequeo de membresia contra el frozenset soportado, para
    nunca dejar escapar un `TypeError` crudo de stdlib (Finding G,
    judgment day round 1)."""


class UnsupportedDirectionsError(CampaignError):
    """`StrategyBrief.directions` no pertenece al conjunto valido
    (`long`/`short`/`both`) -- espejo de `UnsupportedSymbolError` para la
    seccion (2) del brief (Finding G, judgment day round 1: antes solo se
    verificaba presencia, `directions="sideways"` se aceptaba en
    silencio). Tambien cubre un `directions` de tipo incorrecto (no-`str`)."""


class InvalidBriefSectionTypeError(CampaignError):
    """Una seccion del brief que debe ser un mapping (`sizing`/`execution`/
    `parameters`, secciones (4)/(5)/(7)) llego con un tipo incorrecto (p.ej.
    una lista) -- `validate()` antes solo verificaba `is None`, dejando que
    un valor mal tipado pero no-`None` pasara y crasheara mas tarde con un
    `TypeError`/`ValueError` crudo de stdlib en `to_dict()`/`dict(...)`
    (Finding G, judgment day round 1)."""


class InvalidWindowsError(CampaignError):
    """Las ventanas IS/OOS de `StrategyBrief` estan mal formadas, invertidas,
    vacias, o se superponen (spec "in-sample and out-of-sample backtest
    windows"; owner decision: OOS debe quedar estrictamente reservada,
    posterior a IS, sin solape)."""


class AcceptanceExamplesNotFound(CampaignError):
    """El archivo `acceptance_examples.json` no existe en la ruta esperada
    (spec `SEMANTIC_VERIFIED`: sin ejemplos no hay verificacion posible --
    nunca se asume "cero ejemplos = aprobado")."""


class AcceptanceExamplesInvalid(CampaignError):
    """`acceptance_examples.json` existe pero no es JSON valido, no respeta
    el schema (`schema_version`/`meta`/`examples`), tiene cero ejemplos, o
    algun ejemplo omite su `expectation` declarada (spec "An example with no
    declared expectation is invalid -- it refuses to run rather than
    treating the missing field as 'no signal expected'")."""


class AcceptanceExamplesContentMismatch(CampaignError):
    """`meta.strategy_yaml_sha256` de `acceptance_examples.json` no coincide
    con el hash del YAML esperado (mismo mecanismo de content-bind que
    `scenarios.json`'s `meta.strategy_yaml_sha256` / `robustness_gate.py`,
    design.md D-5) -- el archivo de ejemplos quedo desincronizado del YAML
    que dice acompanar, y se rehusa en vez de verificar contra el YAML
    equivocado."""


class InvalidApprovedParametersError(CampaignError):
    """`approve_parameters()` recibio un `params_json` que no parsea como
    JSON, o cuya raiz no es un objeto (`dict`) -- nunca se estampa como
    evidencia de aprobacion verbatim (Finding F, judgment day round 1): a
    diferencia de `create_campaign()` (que serializa el `Mapping` de la
    seccion (7) el mismo, siempre bien formado), el checkpoint de
    aprobacion antes aceptaba CUALQUIER string sin parsearlo ni validarlo,
    persistiendo potencialmente basura como si fuera el espacio de
    parametros que el owner aprobo."""


class ReproductionOutcomeMismatch(CampaignError):
    """`SemanticVerificationGate.evaluate()` invoco `reproduce(example)` y el
    `ReproducedOutcome.example_id` devuelto NO coincide con el `example_id`
    del `AcceptanceExample` que se le paso -- un runner con bug que devuelve
    el resultado de OTRO ejemplo pasaria desapercibido si esto no se
    verifica (Finding J, judgment day round 1). Se levanta de inmediato,
    nunca se registra como un mismatch semantico normal."""


class ApprovalNotAllowedInState(CampaignError):
    """El checkpoint de aprobacion (`approve_parameters()`) se invoco sobre
    un candidato cuyo estado actual vuelve la aprobacion sin sentido -- en
    `MINTED` o cualquier estado posterior (el YAML ya esta congelado, nada
    que este checkpoint pueda todavia gatear) o en un estado terminal
    (`CANDIDATE_REJECTED`/`APPROVED_FOR_REAL`, sin arista de salida). Se
    rehusa ANTES de escribir nada -- ninguna fila se muta (Finding B,
    judgment day round 1 -- CRITICAL: antes, el UPDATE de aprobacion no
    tenia predicado de estado y era replayable/retroactivamente mutable en
    CUALQUIER estado, incluidos terminales, destruyendo la aprobacion
    previa sin dejar historial y sin fila de `campaign_transitions`)."""
