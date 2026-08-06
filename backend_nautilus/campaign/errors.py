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


class InvalidMinTradesError(CampaignError):
    """`StrategyBrief.min_trades` (Task 9.1, `campaign-governance-layer`)
    fue declarado (no-`None`) pero no es un entero positivo -- rehusado
    ANTES de que la fila se persista (mismo criterio de `validate()` que
    `InvalidWindowsError`/`UnsupportedSymbolError`: fail-closed, nunca un
    default silencioso, nunca un `TypeError`/`ValueError` crudo de
    stdlib). Distinto de `MissingBriefSectionError`: `min_trades` NO
    pertenece a las 8 secciones requeridas del brief (`_REQUIRED_SECTIONS`)
    -- `None` es una omision VALIDA ("el owner no declaro un minimo"); esta
    excepcion cubre solo el caso en que SI se declaro pero con un valor mal
    formado (cero, negativo, `bool`, o cualquier tipo no-`int`)."""


class CorruptCampaignBriefError(CampaignError):
    """`CampaignDriver._resolve_min_trades()` (Task 9.1,
    `campaign-governance-layer`; judgment-day round 1, GRUPO F -- CRITICAL)
    could not read `campaigns.brief_json` back at all -- campaign row
    missing, `brief_json` not valid JSON, its root not an object, or a
    PRESENT `min_trades` value that is not a positive `int` (`authoring.
    StrategyBrief.validate()` already guarantees a valid positive int at
    WRITE time via `InvalidMinTradesError`, so a malformed value surviving
    to a READ is evidence of corruption/tampering, not a legitimate
    absence). Distinct from a legitimate `None` result: `min_trades`
    genuinely ABSENT (key missing or explicitly `None`) in an otherwise
    well-formed, parseable brief means "the owner declared no minimum" --
    that case still resolves to `None`, unchanged, never raises this.
    Before this fix, ALL of the above collapsed to the same silent `None`
    fail-soft, which silently DISABLED the owner's declared minimum on
    ANY corruption -- converting a fail-closed owner control into
    fail-open exactly under the conditions the rest of this package
    treats as `CorruptPersistedState`."""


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


# ----------------------------------------------------------------------
# Extensiones Fase 3 (design.md D-4/D-5, `campaign/gates/*`, `store.py` OOS
# methods) -- taxonomia de los gates de solo-lectura y del mecanismo OOS de
# una sola mirada (spec `campaign-gate-contract` / `campaign-oos-onelook`).
# Todas heredan de `CampaignError` (o de `PreconditionFailed` cuando
# representan una precondicion del target, mismo criterio que G5 en
# Fase 1), mismo contrato que el resto de la taxonomia.
# ----------------------------------------------------------------------


class ContentMismatchError(CampaignError):
    """Un artefacto downstream de `MINTED` no esta content-bindeado contra el
    `yaml_sha256` minteado del candidato (spec `campaign-gate-contract`,
    "Content-Binding Via strategy_yaml_sha256"): el artefacto no trae el
    campo `strategy_yaml_sha256` en absoluto, o lo trae con un valor
    distinto del hash minteado. Se rehusa el artefacto ENTERO -- nunca se
    asume matching por ausencia del campo (spec, escenario "Artifact with
    no embedded hash is refused, not assumed matching"). Distinto de
    `Verdict.ENGINE_ERROR` (que SI es un veredicto valido sobre el
    candidato): este error significa que el artefacto ni siquiera puede
    atribuirse con confianza al candidato que se esta evaluando, asi que
    ninguna transicion (ni siquiera un rechazo) debe dispararse a partir de
    el -- el caller debe tratarlo como una falla de invocacion del gate, no
    como resultado del candidato."""


class WindowOverlapsReservedOos(CampaignError):
    """La ventana de backtest de un artefacto in-sample (SMOKE/CRIBADO/
    REPLAY/WFO/SENSITIVITY/SCENARIOS) se solapa con la ventana OOS
    congelada de la campana (spec `campaign-oos-onelook`, "In-Sample Stages Are
    Structurally Unable To Read The OOS Window", escenario "An in-sample
    gate's artifact overlapping the OOS window is refused"). Se levanta
    ANTES de aceptar el veredicto del artefacto -- ningun gate in-sample
    puede beneficiarse de datos que tecnicamente pertenecen a la reserva
    out-of-sample, aunque el artefacto en si sea valido y este bien
    content-bindeado."""


class ThresholdsNotConfigured(CampaignError):
    """El gate `SENSITIVITY_PASSED` no tiene un `SensitivityThresholds`
    completo configurado (spec `campaign-gate-contract`, "Sensitivity
    Threshold Configuration Is Explicit, Fail-Closed When Unset"):
    `robustness.json` no trae un campo de veredicto propio -- ESTE gate
    DEFINE la logica de veredicto sobre el umbral que el owner configure, y
    se rehusa incondicionalmente (nunca asume un umbral implicito, nunca
    interpreta "sin umbral" como "aprobado") cuando la configuracion esta
    ausente o `dsr_min` es `None`. Phase 7 (calibracion del seam): DSR es
    el UNICO criterio de gating (bootstrap CI / Monte Carlo p-value / PBO
    se degradaron a diagnosticos-solo-lectura, nunca requieren umbral --
    ver `analysis_gates.py::SensitivityGate`)."""


class GateContractNotDefined(CampaignError):
    """`PAPER_PASSED`/`TESTNET_PASSED` (spec `campaign-gate-contract`,
    "PAPER_PASSED And TESTNET_PASSED Artifact Contracts Are Declared
    Conservatively, Not Invented"): el contrato exacto de que artefacto
    consumir, y con que forma exacta de campos, no fue auditado a la misma
    profundidad que backtest/WFO/scenarios/latency en este slice -- el gate
    existe (satisface el Protocol `Gate`) pero se rehusa incondicionalmente
    en vez de inventar una forma de artefacto no verificada contra codigo
    real. Item abierto explicito, no un placeholder silencioso (design.md
    Open Questions)."""


class OosNotRevealedError(PreconditionFailed):
    """Se intento bindear un veredicto OOS (`store.bind_oos_verdict`) para
    una campana cuyo presupuesto OOS todavia no fue revelado -- no existe
    fila en `campaign_oos_looks` para ese `campaign_id` (spec
    `campaign-oos-onelook`, "'OOS Closed' Is Derived From Row Existence And
    Verdict"). Distinto de `OosAlreadySpentError` (que exige que la fila
    exista Y ya este consumida, o pertenezca a otro candidato) -- este error
    es un uso invalido del entrypoint de bind ANTES del reveal correspondiente,
    nunca un intento de doble-mirada."""


class OosRevealNotEligibleError(PreconditionFailed):
    """`store.reveal_oos_window()` (Finding J, judgment day round de fix --
    WARNING) rehusa ANTES de tocar `campaign_oos_looks` cuando el candidato
    no cumple NINGUNA de estas dos precondiciones:

    - El candidato debe estar en un estado MINTED-o-posterior -- un
      candidato `GENERATED` (o `CANDIDATE_REJECTED` sin haber llegado nunca
      a `MINTED`) no tiene un YAML congelado todavia y no deberia poder
      quemar la unica mirada OOS de la campana con un backtest que ni
      siquiera corre sobre contenido estable.
    - El `yaml_sha256` que el caller declara estar revelando DEBE coincidir
      con el `yaml_sha256` realmente minteado y persistido del candidato --
      un primer reveal grabado con un hash INCORRECTO dejaria el retry
      legitimo de `ENGINE_ERROR` (que compara identidad+hash contra la fila
      ya persistida) rehusado para siempre."""


# ----------------------------------------------------------------------
# Extensiones Fase 4 (design.md D-8, `campaign/driver.py`) -- taxonomia de
# los refusals propios del driver de composicion: SIEMPRE errores de USO
# (invocar el driver fuera de su alcance declarado, o con un flag de cache
# estructuralmente prohibido) evaluados ANTES de intentar cualquier gate,
# nunca un veredicto de evaluacion -- un fallo de subprocess/artefacto real
# sigue modelandose como `Verdict.ENGINE_ERROR` (un `GateResult` valido, ver
# `campaign-gate-contract`), NUNCA como una excepcion de esta seccion. Todas
# heredan de `CampaignError`, mismo contrato que el resto de la taxonomia.
# ----------------------------------------------------------------------


class DriverError(CampaignError):
    """Base comun de los refusals propios de `driver.py` -- nunca un guard
    G1-G6 (esos siguen siendo exclusivamente de `machine.py`)."""


class CandidateNotMintedError(DriverError):
    """`CampaignDriver.advance()`/`resume()` se invoco sobre un candidato
    cuyo estado persistido es anterior a `MINTED` -- fuera del alcance
    declarado de este driver en este slice (el tramo pre-MINTED mezcla
    gates de Fase 2 con firma distinta al Protocol `Gate` y el `SmokeGate`
    de Fase 3; orquestarlo es responsabilidad de un caller de mas alto
    nivel, ver el docstring de modulo de `driver.py`)."""


class CandidateAlreadyTerminalError(DriverError):
    """El candidato ya esta en un estado terminal (`CANDIDATE_REJECTED` o
    `APPROVED_FOR_REAL`) -- no hay ningun stage siguiente que el driver
    pueda correr."""


class UnknownStageError(DriverError):
    """El estado persistido del candidato no tiene un stage siguiente
    declarado en la cadena que este driver implementa (ej. el candidato ya
    esta en `APPROVED_FOR_PAPER`, mas alla del limite actual de la
    escalera -- `PAPER_PASSED`/`TESTNET_PASSED` se rehusan
    incondicionalmente via `GateContractNotDefined`, design.md Open
    Questions)."""


class CacheFlagRefusedError(DriverError):
    """Guard estructural (CLAUDE.md "Cribado NUNCA para PnL/WR"): se
    intento pedir un flag de cache para un stage distinto de CRIBADO.
    `allow_cache` se computa SIEMPRE internamente en `driver.py`
    (`gate_id == "cribado"`), nunca es un parametro que un caller externo
    pueda controlar -- este error existe como defensa en profundidad
    explicita y verificada por un test dedicado, no como un camino
    alcanzable desde el codigo normal de este modulo."""


class EngineSpawnNotImplementedError(DriverError):
    """Este stage requiere spawnear un CLI cuyo argv NO fue verificado
    linea-por-linea en este slice (ej. `scripts/run_robustness.py` para
    `SENSITIVITY_PASSED`) -- se rehusa fail-loud en vez de inventar un
    cmd-arg no verificado contra codigo real (regla dura del launch
    prompt). El caller puede evitar esto proveyendo el artefacto ya
    producido fuera de banda via `StageInputs`.

    ACTUALIZACION (Phase 8, `campaign-governance-layer`): `scripts/
    run_robustness.py` fue verificado linea-por-linea y ganó un spawn real
    (`CampaignDriver._spawn_robustness`, ver `SensitivityNTrialsNotConfigured`/
    `SensitivityReplayResultsDirUnavailableError` mas abajo) -- `driver.py` ya
    no levanta esta clase para `SENSITIVITY_PASSED`. Se conserva definida
    (nunca se borra taxonomia de errores en silencio) por si un futuro stage
    de la escalera necesita el MISMO refusal fail-loud antes de que su CLI
    sea auditado."""


class MintedYamlUnparseableError(DriverError):
    """`CampaignDriver.mint_candidate()`: `yaml_bytes` no parsea como YAML
    valido -- rehusado ANTES de tocar `machine.mint()` (nunca se intenta
    mintear contenido que ni siquiera es YAML bien formado)."""


class MintedYamlParamsMismatchError(DriverError):
    """`CampaignDriver.mint_candidate()`: la YAML que esta por mintearse
    trae una seccion `parameters:` de nivel superior (formato
    futuro-compatible; el 100% de las YAML reales de este repo, verificado
    por grep, NO la trae hoy) cuyo contenido canonicalizado NO coincide con
    el `params_json` provisto por el caller -- defensa en profundidad del
    cierre PARCIAL del gap D-8 (ver docstring de `mint_candidate()`)."""


class MintedYamlParametersNotJsonSerializableError(DriverError):
    """`CampaignDriver.mint_candidate()`: la seccion `parameters:` embebida
    en la YAML (formato futuro-compatible) parsea como YAML valido pero NO
    es canonicalizable a JSON -- `yaml.safe_load` produce tipos nativos de
    Python (ej. `datetime.date` para una fecha sin comillas como
    `2026-01-01`, o claves de tipo mixto) que `json.dumps` rehusa con un
    `TypeError` crudo. Judgment-day round 1, GRUPO G (SUGGESTION): antes,
    ese `TypeError` escapaba de `mint_candidate()` SIN envolver, violando
    la garantia documentada en el modulo (`errors.py`) de que todo guard de
    este paquete levanta EXACTAMENTE una subclase de `CampaignError` --
    ahora se envuelve en esta excepcion, misma taxonomia que el resto del
    chequeo de defensa-en-profundidad de la seccion `parameters:`."""


# ----------------------------------------------------------------------
# Extensiones Fase 5 (design.md D-1, `campaign/reporting.py`) -- taxonomia
# del read path fail-closed: el reporte se REHUSA a renderizar en vez de
# reconciliar en silencio dos fuentes de verdad persistidas que discrepan.
# Hereda de `CampaignError`, mismo contrato que el resto de la taxonomia.
# ----------------------------------------------------------------------


class ReportIntegrityError(CampaignError):
    """`reporting.py` encontro una discrepancia entre dos piezas de
    evidencia YA PERSISTIDA que deberian coincidir (spec
    `campaign-gate-contract`, "Refusal To Render When A Persisted Aggregate
    Disagrees With The Recorded Verdict"; design.md D-3, backstop de
    `reporting.py`). Cubre dos casos, ambos re-verificados EXCLUSIVAMENTE
    desde columnas ya escritas (`reporting.py` nunca vuelve a ejecutar un
    gate ni relee un artefacto del filesystem):

    - El veredicto re-derivado DETERMINISTICAMENTE desde
      `campaign_gate_results.details_json` de una fila (el mismo agregado
      per-item que el gate que la produjo ya usó para decidir su propio
      veredicto) no coincide con el `verdict` almacenado en ESA MISMA fila.
    - El estado ACTUAL persistido de un candidato es gate-owned
      (pertenece a `contracts.GATE_TARGETS.values()`) pero ninguna fila de
      `campaign_transitions` hacia ese estado trae un `gate_result_id`
      linkeado -- un estado gate-owned nunca deberia existir sin evidencia
      trazable (design.md D-3: "the fused entrypoint is what guarantees
      evidence and transition land in one transaction").

    En AMBOS casos el reporte se rehusa por completo a renderizar ese
    panel/candidato -- nunca elige una de las dos fuentes en silencio,
    nunca reconcilia, nunca degrada a un valor por default."""


# ----------------------------------------------------------------------
# Extensiones Fase 8 (`campaign-governance-layer`, `campaign/driver.py`) --
# taxonomia del cierre del ultimo hueco de spawn post-MINTED:
# `SENSITIVITY_PASSED` (`scripts/run_robustness.py`) gana un spawn real
# (`CampaignDriver._spawn_robustness`), pero SIEMPRE sobre la corrida REPLAY
# (la fiel `nautilus_trade_fill` -- CLAUDE.md "Cribado NUNCA para PnL/WR"),
# nunca sobre Cribado, y NUNCA con un `--n-trials` inventado (`stats/
# dsr.py` documenta que un default silencioso de 1 infla deshonestamente el
# Deflated Sharpe Ratio). Ambas heredan de `DriverError`, mismo contrato de
# refusal-de-uso (evaluado ANTES de intentar cualquier spawn, nunca un
# veredicto de gate) que el resto de la seccion Fase 4.
# ----------------------------------------------------------------------


class SensitivityNTrialsNotConfigured(DriverError):
    """`CampaignDriver.advance()` esta a punto de spawnear `scripts/
    run_robustness.py` para `SENSITIVITY_PASSED` (ningun `StageInputs.
    robustness_json_path` fue provisto por el caller) pero `StageInputs.
    sensitivity_n_trials` es `None` -- se rehusa fail-loud ANTES de construir
    ningun cmd-arg, espejo deliberado de `ThresholdsNotConfigured` (fail-closed
    cuando `SensitivityThresholds` no esta configurado): ninguno de los dos
    seams inventa un valor por default. `--n-trials` es CONDICIONALMENTE
    obligatorio en `run_robustness.py` cuando DSR corre (la seleccion default
    de `--analyses` lo incluye) -- un default silencioso de 1 inflaria
    deshonestamente el Deflated Sharpe Ratio (`stats/dsr.py`), asi que este
    driver nunca inventa uno; el caller debe declarar explicitamente cuantos
    trials/configs se probaron via `StageInputs.sensitivity_n_trials`."""


class SensitivityReplayResultsDirUnavailableError(DriverError):
    """`CampaignDriver.advance()` esta a punto de spawnear `scripts/
    run_robustness.py` para `SENSITIVITY_PASSED` pero no pudo determinar
    sobre que directorio de resultados correr el analisis: ni `StageInputs.
    replay_results_dir` fue provisto por el caller, ni existe una fila PASS
    persistida en `campaign_gate_results` para `gate_id='replay'` de este
    candidato (`_resolve_replay_results_dir`) desde la que reconstruir el
    directorio (`Path(artifact_path).parent`, ya que `ReplayGate.evaluate`
    siempre estampa `artifact_path=str(<results_dir>/metrics.json)`). Se
    rehusa fail-loud en vez de adivinar un directorio o caer silenciosamente
    a otro stage (ej. CRIBADO) -- la analisis de sensibilidad SIEMPRE corre
    sobre la corrida REPLAY (la fiel `nautilus_trade_fill`), nunca sobre
    Cribado (CLAUDE.md "Cribado NUNCA para PnL/WR")."""
