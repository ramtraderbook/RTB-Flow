"""Front-end de authoring: brief del owner -> campana -> YAML minteable
(design.md D-7; spec `strategy-authoring-frontend`).

Cubre el tramo `IDEA -> GENERATED -> STATIC_VALIDATED -> SEMANTIC_VERIFIED`
del sub-chain (spec, Purpose): el contrato de entrada de 8 secciones
(`StrategyBrief`), la creacion de campana con echo de ventanas congeladas
(`create_campaign`), el checkpoint de aprobacion pre-`MINTED`
(`approve_parameters`), y los dos gates de solo-lectura que preceden a
`MINTED` -- `StaticValidationGate` (reusa R01-R08+RA01 EXISTENTE) y
`SemanticVerificationGate` (contrato NUEVO `acceptance_examples.json`).

**Seam de inversion de dependencias (design.md D-1 vs. la necesidad de
reusar `backend/signals/semantic_validator.py`, spec "STATIC_VALIDATED
reuses the existing validator")**: `backend_nautilus/campaign/` tiene
PROHIBIDO importar nada de `backend/` -- invariante explicito del docstring
de modulo de `store.py` y de design.md D-1 ("nada existente importa la
capa... el corazon corre identico bajo ambos venvs"), independiente de si
`.venv-nautilus` resulta tener HOY las dependencias transitivas necesarias.
(Verificacion empirica de este slice: `.venv-nautilus` SI tiene `pandas`/
`pyyaml` instalados -- transitivos de `nautilus_trader` -- asi que
`import backend.signals.semantic_validator` no falla hoy por esa razon
puntual; la regla se sostiene igual porque es un invariante arquitectonico
del repo, no una prediccion de fallo de import: un futuro recorte de
dependencias de `.venv-nautilus`, o que `backend/signals/engine.py` sume un
import genuinamente backend-only en el futuro, romperia esta capa en
silencio si `campaign/` dependiera de esa suerte transitiva.) Este modulo
NUNCA importa `backend/`: `StaticValidationGate` recibe el validador como
un CALLABLE inyectado (`StaticValidatorProtocol`) que devuelve un tipo local
(`StaticValidationOutcome`), sin filtrar ningun tipo de `backend/` hacia
adentro de la capa. El adaptador CONCRETO que si importa
`backend.signals.semantic_validator` vive FUERA de este paquete, en
`backend/signals/campaign_static_validation_adapter.py` (composition root)
-- el UNICO modulo que importa ambos lados. Los tests de este slice inyectan
un fake que satisface el mismo Protocol.

REGLA DE IMPORTS (design.md, tabla de capas, con la correccion de arriba):
SOLO `contracts`, `errors`, `states`, `store` -- nunca `backend/` en
ninguna forma, ni siquiera para tipos.

Este modulo no lee reloj ni fuente aleatoria: `ts_ms`/`produced_at_ms`
SIEMPRE los provee el caller, igual que `machine.py` (spec
`campaign-state-machine` "No Clock, No Random Source").
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.errors import (
    AcceptanceExamplesContentMismatch,
    AcceptanceExamplesInvalid,
    AcceptanceExamplesNotFound,
    ApprovalNotAllowedInState,
    CampaignNotFound,
    CandidateNotFound,
    CorruptPersistedState,
    InvalidApprovedParametersError,
    InvalidBriefSectionTypeError,
    InvalidMinTradesError,
    InvalidWindowsError,
    MissingBriefSectionError,
    ReproductionOutcomeMismatch,
    UnsupportedDirectionsError,
    UnsupportedSymbolError,
)
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore

# Spec "Symbol Validates Fail-Closed Against The Supported Set": hoy solo
# BTCUSDT (CLAUDE.md "Limitaciones Conocidas" -- multi-symbol no
# implementado, cache de Cribado es BTCUSDT-only). Multi-symbol es un
# no-goal explicito de este slice.
SUPPORTED_SYMBOLS: frozenset[str] = frozenset({"BTCUSDT"})

# Spec (2) "trade directions (long/short/both)" -- Finding G, judgment day
# round 1 (SUGGESTION): `directions` antes solo se chequeaba por presencia,
# nunca contra este conjunto -- `directions="sideways"` se aceptaba en
# silencio. Validado fail-closed, mismo patron que `SUPPORTED_SYMBOLS`.
_VALID_DIRECTIONS: frozenset[str] = frozenset({"long", "short", "both"})

# Fechas ISO "YYYY-MM-DD" -- validadas por formato con regex (stdlib `re`,
# no bandeado) y comparadas LEXICOGRAFICAMENTE como str (un ISO date
# zero-padded ordena igual como texto que como fecha). Deliberado: este
# paquete prohibe importar `datetime` en cualquier modulo (spec "No Clock,
# No Random Source Inside The Module", escaneo estructural `rglob` de
# `test_campaign_states.py` que cubre TODO archivo de `campaign/`), asi que
# ni siquiera el parseo de fechas puede pasar por ese modulo.
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Ventanas de ejemplo (`acceptance_examples.json`, `window.from`/`window.to`)
# son datetimes ISO completos, no solo fechas -- mismo principio "no
# datetime import", validadas con regex + aritmetica entera. Los grupos
# 4/5/6 (hora/minuto/segundo) se capturan explicitamente (Finding C,
# judgment day round 2: antes el regex aceptaba CUALQUIER par de digitos
# ahi -- `T99:99:99` pasaba el formato aunque no exista como hora del dia --
# para que `_validate_example_window_bound` pueda range-checkearlos con la
# misma aritmetica entera que ya usa para el calendario).
_EXAMPLE_WINDOW_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})Z?$"
)

# Dias por mes (Feb en su piso no-bisiesto, 28) -- indexado 0=enero..11=diciembre.
_DAYS_IN_MONTH: tuple[int, ...] = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def _is_leap_year(year: int) -> bool:
    """Regla gregoriana estandar de ano bisiesto, aritmetica entera pura
    (sin `datetime`, spec "No Clock, No Random Source Inside The Module")."""
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def _is_valid_calendar_date(year: int, month: int, day: int) -> bool:
    """Valida limites de mes/dia -- incluida la regla de ano bisiesto para
    febrero -- sin importar `datetime` (Finding E, judgment day round 1:
    `_DATE_RE` antes solo validaba el FORMATO, asi que `2026-04-31`,
    `2026-13-01` y `2026-00-00` pasaban y se congelaban en la fila de la
    campana; un consumidor downstream que parsee con semantica de rollover
    convertiria `2026-04-31` en `2026-05-01`, tocando el dia reservado
    out-of-sample -- defeat silencioso de la disciplina de un solo vistazo)."""
    if not (1 <= month <= 12):
        return False
    max_day = _DAYS_IN_MONTH[month - 1]
    if month == 2 and _is_leap_year(year):
        max_day = 29
    return 1 <= day <= max_day


def _validate_windows(is_from: str, is_to: str, oos_from: str, oos_to: str) -> None:
    """IS y OOS deben estar bien formadas, ser fechas calendario validas
    (Finding E), no vacias/invertidas, y el OOS debe quedar ESTRICTAMENTE
    reservado (posterior, sin solape) respecto de IS -- owner decision
    "IS/OOS windows... FROZEN at campaign creation"; design.md D-4 (el gate
    OOS depende de que la ventana jamas se haya tocado durante el desarrollo
    in-sample)."""
    for label, value in (
        ("is_from", is_from), ("is_to", is_to),
        ("oos_from", oos_from), ("oos_to", oos_to),
    ):
        if not isinstance(value, str) or not _DATE_RE.match(value):
            raise InvalidWindowsError(
                f"{label}={value!r} no tiene el formato YYYY-MM-DD esperado"
            )
        year, month, day = int(value[0:4]), int(value[5:7]), int(value[8:10])
        if not _is_valid_calendar_date(year, month, day):
            raise InvalidWindowsError(
                f"{label}={value!r} no es una fecha calendario valida "
                f"(mes/dia fuera de rango, o 29-feb en un ano no bisiesto)"
            )
    if is_from >= is_to:
        raise InvalidWindowsError(
            f"ventana in-sample invertida o vacia: is_from={is_from!r} >= is_to={is_to!r}"
        )
    if oos_from >= oos_to:
        raise InvalidWindowsError(
            f"ventana out-of-sample invertida o vacia: oos_from={oos_from!r} "
            f">= oos_to={oos_to!r}"
        )
    if oos_from <= is_to:
        raise InvalidWindowsError(
            f"OOS no esta estrictamente reservado despues de IS (se superpone "
            f"o la precede): is=[{is_from},{is_to}] oos=[{oos_from},{oos_to}]"
        )


def _validate_example_window_bound(
    path: str, example_id: str, field: str, value: str
) -> None:
    """Formato ISO + fecha calendario valida + hora del dia valida para
    `window.from`/`window.to` de un `AcceptanceExample` (Finding J, judgment
    day round 1: antes solo se verificaba `isinstance(str)`, sin formato ni
    orden -- a diferencia de las ventanas IS/OOS del brief, que ya exigian
    ambas cosas). Reusa `_is_valid_calendar_date` (Finding E) sobre la
    porcion `YYYY-MM-DD` del datetime.

    **Finding C (WARNING, judgment day round 2)**: el regex antes solo
    exigia DOS DIGITOS en cada componente de hora, sin range-checkearlos --
    `'2026-02-01T99:99:99'` pasaba el formato y se aceptaba como evidencia
    valida aunque no exista como hora del dia. Range-check con la misma
    aritmetica entera (HH 0-23, MM/SS 0-59)."""
    match = _EXAMPLE_WINDOW_RE.match(value)
    if not match:
        raise AcceptanceExamplesInvalid(
            f"{path!r}: examples ({example_id!r}) window.{field}={value!r} "
            f"no tiene el formato ISO 'YYYY-MM-DDTHH:MM:SS[Z]' esperado"
        )
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if not _is_valid_calendar_date(year, month, day):
        raise AcceptanceExamplesInvalid(
            f"{path!r}: examples ({example_id!r}) window.{field}={value!r} "
            f"no es una fecha calendario valida"
        )
    hour, minute, second = int(match.group(4)), int(match.group(5)), int(match.group(6))
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        raise AcceptanceExamplesInvalid(
            f"{path!r}: examples ({example_id!r}) window.{field}={value!r} "
            f"tiene una hora fuera de rango (HH 00-23, MM/SS 00-59)"
        )


# ---------------------------------------------------------------------
# StrategyBrief -- contrato de entrada de 8 secciones (spec "StrategyBrief
# Eight-Section Input Contract").
# ---------------------------------------------------------------------

# (nombre_de_atributo, etiqueta_legible_para_el_error) -- cubre las 8
# secciones del brief (las secciones 1 y 6 se representan con mas de un
# atributo cada una). El orden es el orden de la spec.
_REQUIRED_SECTIONS: tuple[tuple[str, str], ...] = (
    ("symbol", "(1) mercado: symbol"),
    ("timeframe", "(1) mercado: timeframe"),
    ("directions", "(2) direcciones de trade (long/short/both)"),
    ("reference_capital", "(3) capital de referencia"),
    ("sizing", "(4) sizing"),
    ("execution", "(5) parametros de ejecucion"),
    ("is_from", "(6) ventana in-sample: desde"),
    ("is_to", "(6) ventana in-sample: hasta"),
    ("oos_from", "(6) ventana out-of-sample reservada: desde"),
    ("oos_to", "(6) ventana out-of-sample reservada: hasta"),
    ("parameters", "(7) parametros de estrategia (puede ser un vacio explicito)"),
    ("logic", "(8) logica de trading en lenguaje natural"),
)


@dataclass(frozen=True)
class StrategyBrief:
    """Espejo stdlib-only de las 8 secciones del brief del owner (design.md
    D-7; spec "StrategyBrief Eight-Section Input Contract").

    Cada campo nace `None` por defecto -- eso representa una seccion
    OMITIDA, distinta de una seccion (7) explicitamente vacia (`{}`), que es
    valida (spec: "section 7 may be an explicit empty value, which is
    valid"). `validate()` (llamado por `create_campaign()`, nunca implicito
    en la construccion) es el UNICO lugar que decide "falta esta seccion" --
    nunca un default silencioso reemplaza la ausencia.

    `sizing` MUST persistirse verbatim (incluido un modo `fixed_cash_risk`
    no modelado, owner decision) -- este modulo NO interpreta ni valida su
    contenido interno mas alla de exigir que la seccion este presente; el
    mapeo al modelo de sizing existente (`position_size.base_pct`/
    `per_extra_optional`/`max_pct`) ocurre en la autoria de la YAML por el
    asistente (D-7 paso 2), fuera del alcance de este modulo.

    `min_trades` (Task 9.1, `campaign-governance-layer`): numero MINIMO de
    trades que el owner declara como umbral de significancia estadistica
    para un run promovible -- distinto de las 12 secciones/atributos
    originales de este dataclass (`_REQUIRED_SECTIONS`, verificado por
    `rg`), NUNCA required por si mismo (nace `None`, "el owner no declaro un
    minimo" es una omision valida, a diferencia de una seccion core faltante
    -- este campo NO se agrega a `_REQUIRED_SECTIONS`, asi que no rompe el
    contrato literal de la spec "StrategyBrief Eight-Section Input Contract"
    ["exactly these eight sections"]). Cuando SI se declara (no-`None`),
    `validate()` lo exige entero positivo -- fail-closed, mismo criterio que
    el resto de este metodo, nunca un default silencioso ni un `TypeError`
    crudo. Se persiste verbatim en `brief_json` (ver `to_dict()`/
    `to_json()`) y se hace CUMPLIR en `REPLAY_PASSED`
    (`campaign/gates/backtest_gates.py::ReplayGate`, via
    `CampaignDriver._resolve_min_trades`) -- ver el docstring de ese gate
    para la decision de "enforce donde es conocible" vs. "solo persistir".
    """

    symbol: str | None = None
    timeframe: str | None = None
    directions: str | None = None
    reference_capital: float | None = None
    sizing: Mapping[str, Any] | None = None
    execution: Mapping[str, Any] | None = None
    is_from: str | None = None
    is_to: str | None = None
    oos_from: str | None = None
    oos_to: str | None = None
    parameters: Mapping[str, Any] | None = None
    logic: str | None = None
    min_trades: int | None = None
    wfo_policy: Mapping[str, Any] | None = None

    def validate(self) -> None:
        """Fail-closed (spec, owner decisions): seccion faltante ->
        `MissingBriefSectionError`; symbol no soportado (o de tipo
        incorrecto) -> `UnsupportedSymbolError`; directions no soportadas
        (o de tipo incorrecto) -> `UnsupportedDirectionsError`; sizing/
        execution/parameters mal tipados (no-mapping) ->
        `InvalidBriefSectionTypeError`; ventanas mal formadas/invertidas/
        superpuestas/no-calendario -> `InvalidWindowsError`; `min_trades`
        declarado (no-`None`) pero no entero positivo ->
        `InvalidMinTradesError` (Task 9.1). Ningun caso cae en un default
        silencioso ni en un `TypeError`/`ValueError` crudo de stdlib
        (Finding G, judgment day round 1: antes `validate()` solo
        chequeaba `is None` para sizing/execution/parameters y solo
        membresia de frozenset para symbol -- un `symbol` no hasheable, o un
        `sizing`/`execution`/`parameters` mal tipado, pasaban `validate()` y
        crasheaban despues con un error crudo en vez de un miembro de la
        taxonomia)."""
        missing = [
            label for attr, label in _REQUIRED_SECTIONS
            if getattr(self, attr) is None
        ]
        if missing:
            raise MissingBriefSectionError(
                f"StrategyBrief omite seccion(es) requerida(s), sin default "
                f"silencioso: {missing}"
            )
        if self.min_trades is not None and (
            isinstance(self.min_trades, bool)
            or not isinstance(self.min_trades, int)
            or self.min_trades <= 0
        ):
            raise InvalidMinTradesError(
                f"min_trades={self.min_trades!r} declarado pero no es un "
                f"entero positivo -- rehusado, nunca se sustituye en "
                f"silencio ni se trata como 'sin minimo'"
            )
        if not isinstance(self.symbol, str) or self.symbol not in SUPPORTED_SYMBOLS:
            raise UnsupportedSymbolError(
                f"symbol={self.symbol!r} no esta soportado (unico soportado "
                f"hoy: {sorted(SUPPORTED_SYMBOLS)}) -- rehusado, nunca se "
                f"sustituye en silencio"
            )
        if not isinstance(self.directions, str) or self.directions not in _VALID_DIRECTIONS:
            raise UnsupportedDirectionsError(
                f"directions={self.directions!r} no es una direccion valida "
                f"(validas: {sorted(_VALID_DIRECTIONS)}) -- rehusado, nunca "
                f"se sustituye en silencio"
            )
        for attr, label in (
            ("sizing", "(4) sizing"),
            ("execution", "(5) parametros de ejecucion"),
            ("parameters", "(7) parametros de estrategia"),
        ):
            value = getattr(self, attr)
            if not isinstance(value, Mapping):
                raise InvalidBriefSectionTypeError(
                    f"seccion {label} debe ser un mapping (dict-like); "
                    f"recibido tipo {type(value).__name__}"
                )
            # Finding H (SUGGESTION, judgment day round 2): `isinstance
            # (Mapping)` sola no garantiza que la seccion sea persistible --
            # `to_dict()`/`to_json()` (y, para (7) no vacia, `create_campaign
            # ()` linea ~416) terminan en `json.dumps(..., sort_keys=True)`,
            # que crashea con un `TypeError` crudo de stdlib ante claves no-
            # str comparables entre si (`sort_keys` no puede ordenar `int`
            # vs `str`) o valores no serializables (ej. un `set`). Se
            # replica aca EXACTAMENTE la misma llamada (`sort_keys=True`)
            # para atrapar el mismo fallo en `validate()`, antes de que
            # cualquier fila se persista, y reportarlo con la taxonomia del
            # modulo en vez de dejarlo escapar crudo.
            try:
                json.dumps(value, sort_keys=True)
            except TypeError as exc:
                raise InvalidBriefSectionTypeError(
                    f"seccion {label} debe ser JSON-serializable (claves "
                    f"str, valores serializables); {exc}"
                ) from exc
        _validate_windows(self.is_from, self.is_to, self.oos_from, self.oos_to)

    def to_dict(self) -> dict[str, Any]:
        """Forma plana JSON-serializable, persistida en
        `campaigns.brief_json` (design.md D-6)."""
        result = {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "directions": self.directions,
            "reference_capital": self.reference_capital,
            "sizing": dict(self.sizing) if self.sizing is not None else None,
            "execution": dict(self.execution) if self.execution is not None else None,
            "is_from": self.is_from,
            "is_to": self.is_to,
            "oos_from": self.oos_from,
            "oos_to": self.oos_to,
            "parameters": dict(self.parameters) if self.parameters is not None else None,
            "logic": self.logic,
            "min_trades": self.min_trades,
        }
        if self.wfo_policy is not None:
            result['wfo_policy'] = dict(self.wfo_policy)
        return result

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True)


@dataclass(frozen=True)
class CampaignEcho:
    """Confirmacion devuelta por `create_campaign()` -- AMBAS ventanas
    congeladas (owner decision: "create_campaign() MUST echo BOTH windows
    back")."""

    campaign_id: str
    candidate_id: str
    is_from: str
    is_to: str
    oos_from: str
    oos_to: str


# Estados donde el checkpoint de aprobacion tiene sentido: cualquiera ANTES
# de `MINTED` en la cadena (Finding B, judgment day round 1 -- CRITICAL).
# Ni `MINTED` ni ningun estado posterior (el YAML ya esta congelado) ni
# ningun estado terminal (`CANDIDATE_REJECTED`/`APPROVED_FOR_REAL`) esta en
# este conjunto -- `approve_parameters()` rehusa fuera de el.
_APPROVAL_ALLOWED_STATES: frozenset[str] = frozenset(
    {
        CampaignState.IDEA.value,
        CampaignState.GENERATED.value,
        CampaignState.STATIC_VALIDATED.value,
        CampaignState.SMOKE_PASSED.value,
        CampaignState.SEMANTIC_VERIFIED.value,
    }
)


def _resolve_persisted_state(raw_state: str) -> CampaignState:
    """Convierte el TEXT crudo de `campaign_candidates.state` a
    `CampaignState`, envolviendo cualquier valor fuera del enum de 18
    miembros en la MISMA taxonomia de errores que usa `machine.
    _resolve_persisted_state()` para la identica condicion (Finding G,
    judgment day round 2 -- SUGGESTION: antes, `approve_parameters()` leia
    `candidate_row["state"]` como string crudo y lo comparaba directo contra
    `_APPROVAL_ALLOWED_STATES`; una fila corrupta -- un valor que no
    pertenece al enum de 18 miembros -- reportaba `ApprovalNotAllowedInState`
    en vez de `CorruptPersistedState`, inconsistente con `machine.py` para
    la MISMA condicion de corrupcion). No se importa `machine.py` (regla de
    imports de este modulo: solo `contracts`/`errors`/`states`/`store`) --
    se duplica la logica minima porque ambos modulos comparten la MISMA
    taxonomia de `errors.py`, nunca codigo entre si."""
    try:
        return CampaignState(raw_state)
    except ValueError as exc:
        raise CorruptPersistedState(
            f"state={raw_state!r} persistido en campaign_candidates no es "
            f"un CampaignState valido (enum de 18 miembros)"
        ) from exc


def _canonicalize_params_json(params_json: str) -> str:
    """Parsea `params_json` y lo re-serializa canonicamente (`sort_keys=
    True`), la MISMA forma que `create_campaign()` ya produce para la
    seccion (7) del brief (`json.dumps(dict(brief.parameters),
    sort_keys=True)`) -- Finding F, judgment day round 1: antes,
    `approve_parameters()` aceptaba `params_json` como un string arbitrario,
    nunca parseado ni validado como JSON, y lo estampaba verbatim como
    evidencia de checkpoint. Rehusa (`InvalidApprovedParametersError`) si no
    parsea, o si la raiz no es un objeto JSON (`dict`) -- un espacio de
    parametros SIEMPRE es un mapping de nombre->rango, nunca una lista o un
    escalar suelto."""
    from backend_nautilus.campaign.oos_policy import parse_params
    try:
        parsed = parse_params(params_json)
    except (ValueError, TypeError) as exc:
        raise InvalidApprovedParametersError(
            f"params_json no es JSON valido: {exc}"
        ) from exc
    if not isinstance(parsed, dict):
        raise InvalidApprovedParametersError(
            f"params_json debe serializar un objeto JSON (dict); recibido "
            f"{type(parsed).__name__}"
        )
    if 'campaign_oos_policy' in parsed:
        from backend_nautilus.campaign.oos_policy import validate_policy
        try:
            validate_policy(parsed['campaign_oos_policy'])
        except (ValueError, TypeError) as exc:
            raise InvalidApprovedParametersError(str(exc)) from exc
    if "monte_carlo" in parsed:
        from backend_nautilus.campaign.optimization_policy import validate_monte_carlo
        try:
            validate_monte_carlo(parsed['monte_carlo'])
        except (ValueError, TypeError) as exc:
            raise InvalidApprovedParametersError(f'invalid monte_carlo declaration: {exc}') from exc
    if "true_wfo" in parsed:
        from backend_nautilus.campaign.optimization_policy import validate_true_wfo
        try:
            validate_true_wfo(parsed['true_wfo'], parsed.get('optimization'))
        except (ValueError, TypeError) as exc:
            raise InvalidApprovedParametersError(f'invalid true_wfo declaration: {exc}') from exc
    if "optimization" in parsed:
        from backend_nautilus.campaign.optimization_policy import validate_declaration
        try:
            declaration = validate_declaration(parsed['optimization'], for_approval=True)
            if any(name.split('.')[0] == 'parameters' for name in declaration['parameters']):
                raise ValueError('optimization cannot change top-level parameters')
        except (ValueError, TypeError) as exc:
            raise InvalidApprovedParametersError(f'invalid optimization declaration: {exc}') from exc
    if "oat" in parsed:
        oat = parsed["oat"]
        def finite_number(value):
            return type(value) in (int, float) and math.isfinite(value)
        valid = (isinstance(oat, dict) and set(oat) <= {"parameters", "max_points", "criterion", "min_profitable_fraction", "min_median_retention"}
                 and isinstance(oat.get("parameters"), dict) and bool(oat["parameters"])
                 and type(oat.get("max_points", 50)) is int and oat.get("max_points", 50) > 0)
        if valid:
            criterion = oat.get('criterion', 'retention-v1')
            valid = (criterion in ('retention-v1', 'distribution-v1')
                     and (criterion == 'distribution-v1' or not ({'min_profitable_fraction', 'min_median_retention'} & set(oat)))
                     and all(finite_number(oat[key]) and 0 <= oat[key] <= 1
                             for key in ('min_profitable_fraction', 'min_median_retention') if key in oat))
        if valid:
            for name, spec in oat["parameters"].items():
                if (not isinstance(name, str) or not name or any(not part for part in name.split('.'))
                        or not isinstance(spec, dict) or not {"step", "n_steps"} <= set(spec)
                        or not set(spec) <= {"step", "n_steps", "min", "max"}
                        or not finite_number(spec["step"]) or spec["step"] <= 0
                        or type(spec["n_steps"]) is not int or spec["n_steps"] < 1
                        or any(key in spec and not finite_number(spec[key]) for key in ("min", "max"))
                        or ("min" in spec and "max" in spec and spec["min"] > spec["max"])):
                    valid = False
                    break
        if not valid:
            raise InvalidApprovedParametersError("invalid oat declaration")
    return json.dumps(parsed, sort_keys=True)


def compute_params_sha256(params_json: str) -> str:
    """Hash de contenido de un espacio de parametros ya serializado a JSON,
    canonicalizado primero (parseado y re-serializado con `sort_keys=True`,
    para que dos representaciones textuales equivalentes -- distinto
    espaciado, distinto orden de claves -- produzcan el MISMO hash). Es la
    UNICA rutina de hashing de parametros de esta capa: `approve_parameters
    ()` la usa internamente para estampar `approved_params_sha256`, y
    cualquier caller que vaya a invocar `machine.mint()` DEBE usarla sobre
    el espacio de parametros REALMENTE embebido en el YAML que esta por
    congelar -- para que la comparacion de `mint()` (Finding A, judgment
    day round 1 -- CRITICAL) sea significativa: `mint()` nunca acepta
    `params_json` crudo, solo el hash ya calculado, para mantenerse
    stdlib-minimo y sin logica de parseo de JSON en `machine.py` (regla de
    imports: `machine.py` no importa `authoring.py`)."""
    canonical = _canonicalize_params_json(params_json)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def create_campaign(
    store: CampaignStore,
    brief: StrategyBrief,
    *,
    campaign_id: str,
    candidate_id: str,
    ts_ms: int,
    binding: tuple[str, str, str, bytes, str] | None = None,
    wfo_recommendation: Mapping[str, Any] | None = None,
) -> CampaignEcho:
    """`authoring.create_campaign()` (design.md D-7 paso 1). `campaign_id`/
    `candidate_id`/`ts_ms` son SIEMPRE del caller -- este modulo no genera
    IDs ni lee reloj (mismo invariante que `machine.py`).

    `brief.validate()` corre ANTES de cualquier escritura: un brief
    invalido nunca deja una fila persistida, ni siquiera parcial (spec "it
    is refused before any row is persisted").

    Si la seccion (7) llego con parametros EXPLICITOS (no vacia), el owner
    ya aprobo ese espacio al escribirlo en el brief -- se estampa
    `owner_approval_ts_ms=ts_ms` Y `approved_params_sha256` (Finding A,
    judgment day round 1) en el MISMO INSERT (spec "Non-empty section 7
    skips the inference checkpoint"). Si llego vacia (`{}`), el candidato
    nace SIN aprobacion: el checkpoint de `approve_parameters()` sigue
    pendiente y `machine.mint()` lo rehusa (G5 `OwnerApprovalMissing`,
    Fase 1) hasta que se registre.
    """
    brief.validate()
    if brief.wfo_policy is not None:
        from backend_nautilus.campaign.wfo_tf_policy import validate_pinned_policy
        validate_pinned_policy(brief.wfo_policy, wfo_recommendation)

    params_json: str | None = None
    owner_approval_ts_ms: int | None = None
    approved_params_sha256: str | None = None
    if brief.parameters:  # dict no vacio == el owner ya los proveyo directo
        from backend_nautilus.campaign.oos_policy import require_policy
        try:
            require_policy(dict(brief.parameters))
        except ValueError as exc:
            raise InvalidApprovedParametersError(str(exc)) from exc
        params_json = json.dumps(dict(brief.parameters), sort_keys=True)
        owner_approval_ts_ms = ts_ms
        approved_params_sha256 = compute_params_sha256(params_json)

    store.create_campaign(
        campaign_id=campaign_id,
        candidate_id=candidate_id,
        created_at_ms=ts_ms,
        symbol=brief.symbol,  # type: ignore[arg-type]  # validate() ya lo garantizo str
        brief_json=brief.to_json(),
        is_from=brief.is_from,  # type: ignore[arg-type]
        is_to=brief.is_to,  # type: ignore[arg-type]
        oos_from=brief.oos_from,  # type: ignore[arg-type]
        oos_to=brief.oos_to,  # type: ignore[arg-type]
        params_json=params_json,
        owner_approval_ts_ms=owner_approval_ts_ms,
        approved_params_sha256=approved_params_sha256,
        **({'binding': binding} if binding is not None else {}),
    )
    return CampaignEcho(
        campaign_id=campaign_id,
        candidate_id=candidate_id,
        is_from=brief.is_from,  # type: ignore[arg-type]
        is_to=brief.is_to,  # type: ignore[arg-type]
        oos_from=brief.oos_from,  # type: ignore[arg-type]
        oos_to=brief.oos_to,  # type: ignore[arg-type]
    )


def approve_parameters(
    store: CampaignStore,
    *,
    campaign_id: str,
    candidate_id: str,
    params_json: str,
    ts_ms: int,
) -> None:
    """Checkpoint del owner sobre el espacio de parametros INFERIDO por el
    asistente cuando la seccion (7) del brief llego vacia (design.md D-7
    paso 6; spec "Owner Checkpoint On The Inferred Parameter Space Before
    MINTED"). Guards de identidad (G1/G2, mismo orden que `machine.py`)
    corren ANTES de escribir -- reusa `store.get_campaign`/`get_candidate`
    de solo-lectura, sin duplicar logica de guard.

    Fixes de judgment day round 1 aplicados aca:

    - **Finding B (CRITICAL)**: el candidato debe estar en un estado donde
      aprobar tenga sentido (`_APPROVAL_ALLOWED_STATES`, cualquiera ANTES de
      `MINTED`) -- `MINTED` y los estados terminales rehusan
      (`ApprovalNotAllowedInState`) ANTES de escribir nada. El estado leido
      aca se reenvia a `store.approve_parameters()` como predicado CAS
      (`expected_state`), asi que una carrera de estado entre esta lectura y
      el UPDATE se detecta como `StaleStateError`, nunca como un overwrite
      silencioso.
    - **Finding F**: `params_json` se parsea y re-canonicaliza
      (`_canonicalize_params_json`) antes de persistir -- nunca se estampa
      un string arbitrario verbatim como evidencia de checkpoint.
    - **Finding A (CRITICAL)**: se calcula `approved_params_sha256`
      (`compute_params_sha256`) sobre el contenido canonico y se persiste
      junto con `owner_approval_ts_ms` -- esto es lo que ata la aprobacion a
      la propuesta especifica que aprueba. `machine.mint()` (G5) compara
      este hash contra el espacio de parametros que el caller declara estar
      minteando; una aprobacion valida para V1 NO satisface un mint de V2
      (spec "Approval bound to a stale proposal does not unblock a changed
      one").

    NO reimplementa la precondicion `OwnerApprovalMissing` de
    `machine.mint()` (Fase 1, guard G5) -- se limita a estampar el
    checkpoint completo (timestamp + contenido + hash), que es exactamente
    lo que ese guard (extendido, Finding A) ya verifica.

    **Limitacion explicita, NO resuelta en este slice** (nota de judge A,
    judgment day round 1): esta funcion no recibe ningun parametro de
    actor/autenticacion, asi que la capa NO puede distinguir a el owner
    real de cualquier otro caller automatizado que invoque esta API --
    autenticacion/autorizacion queda deliberadamente fuera de alcance
    (ver Finding A del round 1: "out of scope; document the limitation").
    """
    if store.get_campaign(campaign_id) is None:
        raise CampaignNotFound(f"campaign_id={campaign_id!r} no existe")
    candidate_row = store.get_candidate(candidate_id)
    if candidate_row is None or candidate_row["campaign_id"] != campaign_id:
        raise CandidateNotFound(
            f"candidate_id={candidate_id!r} no existe bajo "
            f"campaign_id={campaign_id!r}"
        )
    current_state = _resolve_persisted_state(candidate_row["state"])
    if current_state.value not in _APPROVAL_ALLOWED_STATES:
        raise ApprovalNotAllowedInState(
            f"candidate_id={candidate_id!r} esta en state={current_state.value!r}; "
            f"la aprobacion solo tiene sentido antes de MINTED (estados "
            f"permitidos: {sorted(_APPROVAL_ALLOWED_STATES)}) -- rehusada, "
            f"ninguna fila mutada"
        )
    canonical_params_json = _canonicalize_params_json(params_json)
    parsed = json.loads(canonical_params_json)
    from backend_nautilus.campaign.oos_policy import require_policy
    try:
        require_policy(parsed)
    except ValueError as exc:
        raise InvalidApprovedParametersError(str(exc)) from exc
    if 'true_wfo' in parsed:
        # The library link supplies the immutable, hash-verified strategy bytes.
        # An unlinked authoring candidate has no trustworthy YAML and cannot opt in.
        try:
            from backend_nautilus.campaign import library
            from backend_nautilus.campaign.optimization_policy import validate_true_wfo
            links = [link for link in library.list_strategy_links(store)
                     if link['campaign_id'] == campaign_id and link['candidate_id'] == candidate_id]
            if len(links) != 1:
                raise ValueError('verified candidate YAML unavailable')
            config = library.get_strategy_config(store, links[0]['config_id'])
            version = store.get_strategy_version(config['version_id'])
            document = library.yaml.safe_load(version['yaml_bytes'])
            if not isinstance(document, dict):
                raise ValueError('invalid candidate YAML')
            from backend_nautilus.signals.strategy_loader import reject_duplicate_evaluation_keys
            reject_duplicate_evaluation_keys(
                version['yaml_bytes'], document, source=str(strategy_id),
            )
            validate_true_wfo(parsed['true_wfo'], parsed.get('optimization'), document)
        except (AttributeError, KeyError, TypeError, ValueError, library.yaml.YAMLError) as exc:
            raise InvalidApprovedParametersError(f'invalid true_wfo candidate YAML: {exc}') from exc
    # JD-A-108: the pre-mint optimization only runs in IDEA/GENERATED, so a new or
    # changed `optimization` declaration is refused once static validation started.
    full_row = store.get_candidate_full(candidate_id)
    previous = full_row["params_json"] if full_row is not None else None
    previous_opt = json.loads(previous).get("optimization") if previous else None
    new_opt = json.loads(canonical_params_json).get("optimization")
    if (new_opt is not None or previous_opt is not None) and new_opt != previous_opt \
            and current_state.value not in ("IDEA", "GENERATED"):
        raise ApprovalNotAllowedInState(
            f"candidate_id={candidate_id!r} esta en state={current_state.value!r}; "
            "la declaracion 'optimization' solo puede aprobarse o cambiarse en IDEA/GENERATED"
        )
    approved_params_sha256 = hashlib.sha256(
        canonical_params_json.encode("utf-8")
    ).hexdigest()
    store.approve_parameters(
        campaign_id=campaign_id,
        candidate_id=candidate_id,
        params_json=canonical_params_json,
        approved_params_sha256=approved_params_sha256,
        expected_state=current_state.value,
        ts_ms=ts_ms,
    )


# ---------------------------------------------------------------------
# StaticValidationGate -- reusa backend/signals/semantic_validator.py via
# inversion de dependencias (docstring de modulo, seam).
# ---------------------------------------------------------------------


@dataclass(frozen=True)
class StaticValidationOutcome:
    """Tipo de retorno LOCAL (stdlib-only) del validador inyectado -- nunca
    el `SemanticValidationResult` de `backend/signals/semantic_validator.py`
    directamente (ese tipo NUNCA cruza hacia `campaign/`). El adaptador de
    composition root (`backend/signals/campaign_static_validation_adapter.py`)
    es responsable de convertir uno en el otro."""

    is_valid: bool
    errors: tuple[str, ...] = ()


class StaticValidatorProtocol(Protocol):
    """Forma que debe cumplir el validador inyectado en
    `StaticValidationGate`. El adaptador de composition root construye una
    instancia que satisface este Protocol envolviendo el validador
    R01-R08+RA01 EXISTENTE; los tests de este slice inyectan un fake."""

    def __call__(self, yaml_dict: dict) -> StaticValidationOutcome: ...


class StaticValidationGate:
    """Gate de solo-lectura para `STATIC_VALIDATED` (design.md D-5/D-7 paso
    3; spec "STATIC_VALIDATED -- Reuses The Existing R01-R08+RA01
    Validator"). NO reimplementa ni forkea el validador -- delega
    ENTERAMENTE al callable inyectado."""

    gate_id = "static_validation"

    def __init__(self, validator: StaticValidatorProtocol) -> None:
        self._validator = validator

    def evaluate(
        self,
        *,
        campaign_id: str,
        candidate_id: str,
        yaml_dict: dict,
        produced_at_ms: int,
    ) -> GateResult:
        outcome = self._validator(yaml_dict)
        verdict = Verdict.PASS if outcome.is_valid else Verdict.FAIL
        return GateResult(
            gate_id=self.gate_id,
            campaign_id=campaign_id,
            candidate_id=candidate_id,
            verdict=verdict,
            artifact_path=None,
            artifact_sha256=None,
            details={"errors": list(outcome.errors)},
            produced_at_ms=produced_at_ms,
        )


# ---------------------------------------------------------------------
# SEMANTIC_VERIFIED -- contrato NUEVO `acceptance_examples.json` (spec
# "SEMANTIC_VERIFIED -- New Acceptance-Example Contract", design.md D-7
# paso 5). Sin precedente en el repo: este modulo DEFINE el schema, el
# content-bind, y la regla pass/fail.
# ---------------------------------------------------------------------

_VALID_EXPECTATIONS: frozenset[str] = frozenset({"signal_emitted", "no_signal"})
_ACCEPTANCE_EXAMPLES_SCHEMA_VERSION = 1

# Direcciones validas de una senal reproducida (Finding B, judgment day
# round 2). `side` describe la direccion CONCRETA que el motor emitio para
# UN ejemplo -- a diferencia de `StrategyBrief.directions`
# (`_VALID_DIRECTIONS`), que declara que direcciones la estrategia PUEDE
# operar en general y admite `"both"`, un ejemplo individual siempre
# resuelve a una direccion unica cuando emite senal.
_VALID_SIDES: frozenset[str] = frozenset({"long", "short"})


def _validate_example_side(path: str, example_id: str, side: Any) -> None:
    """`side` (Finding B, judgment day round 2): si esta presente, debe ser
    un `str` perteneciente a `_VALID_SIDES` -- antes se leia con `item.get
    ("side")` y se almacenaba verbatim, asi que un `side=123` o
    `side="LONG"` (mayusculas, o cualquier valor fuera del dominio) cargaba
    sin error y despues NUNCA podia matchear en `SemanticVerificationGate`,
    produciendo un FAIL silencioso y permanente sin diagnostico de que el
    archivo de ejemplos esta malformado."""
    if side is not None and (not isinstance(side, str) or side not in _VALID_SIDES):
        raise AcceptanceExamplesInvalid(
            f"{path!r}: examples ({example_id!r}) side={side!r} no es una "
            f"direccion valida (validas: {sorted(_VALID_SIDES)}) -- "
            f"rehusado, nunca se compara contra un valor malformado"
        )


def _validate_example_count_bound(
    path: str, example_id: str, field: str, value: Any
) -> None:
    """`count_min`/`count_max` (Finding B, judgment day round 2): si estan
    presentes, deben ser `int` no negativos -- `bool` se rechaza
    explicitamente pese a ser subclase de `int` en Python (un booleano
    JSON `true`/`false` no es un conteo). Antes se leian con `item.get(...)`
    y se almacenaban verbatim, asi que `count_min="3"` (string JSON) cargaba
    sin error y crasheaba mas tarde con un `TypeError` crudo de stdlib en
    `SemanticVerificationGate.evaluate()` (`outcome.count >=
    example.count_min`)."""
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, int) or value < 0
    ):
        raise AcceptanceExamplesInvalid(
            f"{path!r}: examples ({example_id!r}) {field}={value!r} debe "
            f"ser un entero no negativo"
        )


@dataclass(frozen=True)
class AcceptanceExample:
    """Un ejemplo individual: un punto de referencia historico (ventana) +
    el resultado de evaluacion esperado (spec: "(a) a concrete historical
    reference point ... and (b) the expected evaluation outcome")."""

    example_id: str
    description: str
    window_from: str
    window_to: str
    expectation: str  # "signal_emitted" | "no_signal"
    side: str | None = None
    count_min: int | None = None
    count_max: int | None = None


@dataclass(frozen=True)
class AcceptanceExamplesFile:
    """Contenido validado de `acceptance_examples.json`, ya content-bindeado
    contra el YAML esperado (`strategy_yaml_sha256`, mismo campo/mecanismo
    que `scenarios.json`'s `meta.strategy_yaml_sha256`, design.md D-5)."""

    schema_version: int
    strategy_yaml_sha256: str
    generated_at: str
    examples: tuple[AcceptanceExample, ...]


class _ReadBytesProtocol(Protocol):
    def __call__(self, path: str) -> bytes: ...


def load_acceptance_examples(
    path: str,
    *,
    expected_yaml_sha256: str,
    read_bytes: _ReadBytesProtocol,
) -> AcceptanceExamplesFile:
    """Carga + valida `acceptance_examples.json`, fail-closed en cada paso
    (spec "Keep it FAIL-CLOSED: a missing, unparseable or hash-mismatched
    examples file REFUSES, never passes"):

    - archivo ausente -> `AcceptanceExamplesNotFound`
    - JSON invalido / raiz no es objeto / falta `meta`/`schema_version`/
      `examples` / cero ejemplos / un ejemplo sin `expectation` valida ->
      `AcceptanceExamplesInvalid` (spec: "it refuses to run rather than
      treating the missing field as 'no signal expected'")
    - `meta.strategy_yaml_sha256` no coincide con `expected_yaml_sha256` ->
      `AcceptanceExamplesContentMismatch`

    `read_bytes` es un callable inyectado `(path) -> bytes` -- este modulo
    NO hace I/O de archivos por su cuenta (mismo principio que `machine.mint
    ()`, que recibe `yaml_bytes` ya leidos por el caller); permite testear
    sin depender del filesystem real y mantiene la regla de imports (ni
    siquiera `pathlib`/`io` quedan implicitos en el contrato publico).
    """
    try:
        raw_bytes = read_bytes(path)
    except FileNotFoundError as exc:
        raise AcceptanceExamplesNotFound(
            f"no existe acceptance_examples.json en {path!r}"
        ) from exc
    if raw_bytes is None:
        raise AcceptanceExamplesNotFound(
            f"no existe acceptance_examples.json en {path!r}"
        )

    try:
        payload = json.loads(raw_bytes)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AcceptanceExamplesInvalid(
            f"{path!r} no es JSON valido: {exc}"
        ) from exc

    if not isinstance(payload, dict):
        raise AcceptanceExamplesInvalid(f"{path!r}: la raiz debe ser un objeto JSON")

    schema_version = payload.get("schema_version")
    if schema_version != _ACCEPTANCE_EXAMPLES_SCHEMA_VERSION:
        raise AcceptanceExamplesInvalid(
            f"{path!r}: schema_version={schema_version!r} no soportado "
            f"(esperado {_ACCEPTANCE_EXAMPLES_SCHEMA_VERSION})"
        )

    meta = payload.get("meta")
    if not isinstance(meta, dict):
        raise AcceptanceExamplesInvalid(f"{path!r}: falta el bloque 'meta'")

    stored_hash = meta.get("strategy_yaml_sha256")
    if not isinstance(stored_hash, str) or not stored_hash:
        raise AcceptanceExamplesInvalid(
            f"{path!r}: meta.strategy_yaml_sha256 ausente"
        )
    if stored_hash != expected_yaml_sha256:
        raise AcceptanceExamplesContentMismatch(
            f"{path!r}: meta.strategy_yaml_sha256={stored_hash!r} no "
            f"coincide con el YAML esperado ({expected_yaml_sha256!r}) -- "
            f"el archivo de ejemplos quedo desincronizado"
        )

    generated_at = meta.get("generated_at")
    if not isinstance(generated_at, str) or not generated_at:
        raise AcceptanceExamplesInvalid(f"{path!r}: meta.generated_at ausente")

    raw_examples = payload.get("examples")
    if not isinstance(raw_examples, list) or not raw_examples:
        raise AcceptanceExamplesInvalid(
            f"{path!r}: 'examples' vacio o ausente -- se requiere al menos "
            f"uno (spec: sin ejemplos no hay verificacion)"
        )

    parsed: list[AcceptanceExample] = []
    seen_example_ids: set[str] = set()
    for index, item in enumerate(raw_examples):
        if not isinstance(item, dict):
            raise AcceptanceExamplesInvalid(f"{path!r}: examples[{index}] no es un objeto")

        example_id = item.get("example_id")
        if not isinstance(example_id, str) or not example_id:
            raise AcceptanceExamplesInvalid(
                f"{path!r}: examples[{index}] sin example_id"
            )
        if example_id in seen_example_ids:
            # Finding J, judgment day round 1: un `example_id` duplicado
            # deja ambigua la evidencia de que ejemplo especifico
            # mismatcheo -- se rehusa en vez de permitir dos entradas
            # indistinguibles bajo el mismo id.
            raise AcceptanceExamplesInvalid(
                f"{path!r}: examples[{index}] repite example_id={example_id!r} "
                f"ya visto -- cada ejemplo debe tener un id unico"
            )
        seen_example_ids.add(example_id)

        window = item.get("window")
        if (
            not isinstance(window, dict)
            or not isinstance(window.get("from"), str)
            or not isinstance(window.get("to"), str)
        ):
            raise AcceptanceExamplesInvalid(
                f"{path!r}: examples[{index}] ({example_id!r}) sin "
                f"window.from/window.to validos"
            )
        # Finding J, judgment day round 1: antes solo se verificaba
        # `isinstance(str)` -- sin formato ni orden, a diferencia de las
        # ventanas IS/OOS del brief. Aplica la misma validacion de fecha
        # calendario de Finding E, mas orden estricto from < to.
        _validate_example_window_bound(path, example_id, "from", window["from"])
        _validate_example_window_bound(path, example_id, "to", window["to"])
        if window["from"] >= window["to"]:
            raise AcceptanceExamplesInvalid(
                f"{path!r}: examples[{index}] ({example_id!r}) window "
                f"invertida o vacia: from={window['from']!r} >= "
                f"to={window['to']!r}"
            )

        expectation = item.get("expectation")
        if expectation not in _VALID_EXPECTATIONS:
            # Spec, escenario dedicado: un ejemplo SIN expectation declarada
            # se rehusa -- nunca se asume "no_signal" por default.
            raise AcceptanceExamplesInvalid(
                f"{path!r}: examples[{index}] ({example_id!r}) expectation="
                f"{expectation!r} ausente o invalida (validas: "
                f"{sorted(_VALID_EXPECTATIONS)})"
            )

        side = item.get("side")
        _validate_example_side(path, example_id, side)
        if expectation == "signal_emitted" and side is None:
            # Finding A (WARNING, judgment day round 2 -- FIX FIRST): la
            # spec define el outcome esperado como "(signal direction, or
            # explicit no-signal)" -- para `signal_emitted` la direccion ES
            # PARTE del outcome, no un campo opcional. Antes, `side` solo se
            # enforzaba en `SemanticVerificationGate.evaluate()` cuando
            # `example.side is not None`, asi que un ejemplo positivo que
            # OMITE `side` pasaba la verificacion semantica incluso si el
            # motor emitio la direccion opuesta -- exactamente el defeat que
            # Finding C de judgment day round 1 cerro para ejemplos que SI
            # declaraban `side`, reapareciendo en silencio para los que no.
            # Se rehusa ACA, en LOAD TIME, para que el gate nunca pueda
            # recibir un ejemplo positivo sin direccion.
            raise AcceptanceExamplesInvalid(
                f"{path!r}: examples[{index}] ({example_id!r}) declara "
                f"expectation='signal_emitted' pero omite 'side' -- un "
                f"ejemplo positivo SIEMPRE debe declarar la direccion "
                f"esperada (validas: {sorted(_VALID_SIDES)}), nunca se "
                f"asume que la direccion no importa"
            )

        count_min = item.get("count_min")
        count_max = item.get("count_max")
        _validate_example_count_bound(path, example_id, "count_min", count_min)
        _validate_example_count_bound(path, example_id, "count_max", count_max)
        if count_min is not None and count_max is not None and count_min > count_max:
            raise AcceptanceExamplesInvalid(
                f"{path!r}: examples[{index}] ({example_id!r}) count_min="
                f"{count_min!r} > count_max={count_max!r} -- rango de "
                f"conteo invertido/vacio"
            )

        parsed.append(
            AcceptanceExample(
                example_id=example_id,
                description=str(item.get("description", "")),
                window_from=window["from"],
                window_to=window["to"],
                expectation=expectation,
                side=side,
                count_min=count_min,
                count_max=count_max,
            )
        )

    return AcceptanceExamplesFile(
        schema_version=schema_version,
        strategy_yaml_sha256=stored_hash,
        generated_at=generated_at,
        examples=tuple(parsed),
    )


@dataclass(frozen=True)
class ReproducedOutcome:
    """Resultado real, producido por el motor, de reproducir un
    `AcceptanceExample` (spec: "running the strategy through the SAME
    engine used by SMOKE_PASSED against every example").

    `side`/`count` (Finding C, judgment day round 1 -- CRITICAL): el runner
    DEBE poder reportar la direccion de la senal emitida y cuantas veces se
    emitio, para que `SemanticVerificationGate` pueda comparar contra
    `AcceptanceExample.side`/`count_min`/`count_max` -- antes este tipo solo
    tenia `actual` (el binario `signal_emitted`/`no_signal`), asi que esos
    tres campos del ejemplo se parseaban y nunca se volvian a leer: un
    ejemplo que declaraba `side="long"` pasaba igual con una senal SHORT
    emitida por el motor."""

    example_id: str
    actual: str  # "signal_emitted" | "no_signal"
    side: str | None = None
    count: int | None = None


class ReproductionRunnerProtocol(Protocol):
    """Callable inyectado que reproduce UN ejemplo contra el motor real y
    devuelve el resultado observado. La invocacion real del motor
    (`run_backtest_nautilus.py` via el driver, Fase 3/4) queda fuera del
    alcance de este slice -- los tests inyectan un fake."""

    def __call__(self, example: AcceptanceExample) -> ReproducedOutcome: ...


class SemanticVerificationGate:
    """Gate de solo-lectura para `SEMANTIC_VERIFIED` (design.md D-5/D-7
    paso 5; spec "SEMANTIC_VERIFIED -- New Acceptance-Example Contract").
    Corre `reproduce` contra CADA ejemplo y compara el resultado real con la
    expectativa declarada -- PASS solo si TODOS matchean; si al menos uno no
    matchea, la evidencia registra EXACTAMENTE cual(es) y como (spec "the
    evidence records exactly which example(s) mismatched and how").

    Fixes de judgment day round 1 aplicados aca:

    - **Finding C (CRITICAL)**: la comparacion ahora tambien exige
      `AcceptanceExample.side`/`count_min`/`count_max` cuando estan
      declarados -- antes SOLO se comparaba `actual == expectation` (el
      binario `signal_emitted`/`no_signal`), asi que una senal SHORT
      pasaba un ejemplo que declaraba `side="long"`, y `count_min=3` con 1
      sola emision tambien pasaba.
    - **Finding D (WARNING)**: cero ejemplos rehusa incondicionalmente
      (`AcceptanceExamplesInvalid`), incluso si el caller construye un
      `AcceptanceExamplesFile` directo (bypaseando `load_acceptance_
      examples()`, que es un dataclass publico congelado) -- defensa en
      profundidad, el guard vive en el GATE mismo, no solo en el loader.
    - **Finding J**: `ReproducedOutcome.example_id` debe coincidir con el
      `AcceptanceExample.example_id` que se le paso a `reproduce()` -- un
      runner con bug que devuelve el resultado de otro ejemplo se detecta
      de inmediato (`ReproductionOutcomeMismatch`), en vez de pasar
      desapercibido como un mismatch semantico normal.

    Fix de judgment day round 2 aplicado aca:

    - **Finding A (WARNING)**: `side` antes solo se enforzaba `if example.
      side is not None`, asi que un ejemplo positivo (`expectation=
      'signal_emitted'`) que OMITE `side` pasaba igual sin importar la
      direccion real emitida por el motor -- el mismo defeat que Finding C
      cerro para ejemplos que SI declaraban `side`, reapareciendo en
      silencio para los que no. La correccion principal vive en
      `load_acceptance_examples()` (rehusa en LOAD TIME, `side` pasa a ser
      obligatorio para todo ejemplo `signal_emitted`); este metodo agrega
      el mismo guard como defensa en profundidad, mismo patron que
      Finding D.
    """

    gate_id = "semantic_verification"

    def __init__(self, reproduce: ReproductionRunnerProtocol) -> None:
        self._reproduce = reproduce

    def evaluate(
        self,
        *,
        campaign_id: str,
        candidate_id: str,
        examples: AcceptanceExamplesFile,
        produced_at_ms: int,
    ) -> GateResult:
        if not examples.examples:
            raise AcceptanceExamplesInvalid(
                "SemanticVerificationGate rehusa evaluar cero ejemplos -- "
                "sin ejemplos no hay verificacion posible (defensa en "
                "profundidad: AcceptanceExamplesFile es construible "
                "directamente, sin pasar por load_acceptance_examples())"
            )

        comparisons: list[dict[str, Any]] = []
        all_matched = True
        for example in examples.examples:
            if example.expectation == "signal_emitted" and example.side is None:
                # Finding A (WARNING, judgment day round 2): defensa en
                # profundidad, mismo patron que el guard de cero ejemplos de
                # arriba -- `load_acceptance_examples()` ya rehusa este caso
                # en LOAD TIME, pero `AcceptanceExamplesFile`/`AcceptanceExample`
                # son dataclasses publicos construibles directamente
                # (bypaseando el loader), asi que el gate mismo tambien lo
                # rehusa: un ejemplo positivo sin direccion declarada nunca
                # debe poder "pasar por omision" contra una senal real que SI
                # reporta una direccion.
                raise AcceptanceExamplesInvalid(
                    f"SemanticVerificationGate rehusa el ejemplo "
                    f"{example.example_id!r}: expectation='signal_emitted' "
                    f"sin 'side' declarado -- un ejemplo positivo sin "
                    f"direccion no puede verificar semanticamente la "
                    f"direccion que el motor emite"
                )
            outcome = self._reproduce(example)
            if outcome.example_id != example.example_id:
                raise ReproductionOutcomeMismatch(
                    f"reproduce() devolvio example_id={outcome.example_id!r} "
                    f"para el ejemplo {example.example_id!r} que se le paso "
                    f"-- el runner de reproduccion reporto el resultado de "
                    f"otro ejemplo"
                )

            matched = outcome.actual == example.expectation
            if example.side is not None:
                matched = matched and outcome.side == example.side
            if example.count_min is not None:
                matched = matched and (
                    outcome.count is not None and outcome.count >= example.count_min
                )
            if example.count_max is not None:
                matched = matched and (
                    outcome.count is not None and outcome.count <= example.count_max
                )
            all_matched = all_matched and matched

            comparison: dict[str, Any] = {
                "example_id": example.example_id,
                "expectation": example.expectation,
                "actual": outcome.actual,
                "matched": matched,
            }
            if example.side is not None:
                comparison["side_expected"] = example.side
                comparison["side_actual"] = outcome.side
            if example.count_min is not None or example.count_max is not None:
                comparison["count_expected_min"] = example.count_min
                comparison["count_expected_max"] = example.count_max
                comparison["count_actual"] = outcome.count
            comparisons.append(comparison)

        verdict = Verdict.PASS if all_matched else Verdict.FAIL
        return GateResult(
            gate_id=self.gate_id,
            campaign_id=campaign_id,
            candidate_id=candidate_id,
            verdict=verdict,
            artifact_path=None,
            artifact_sha256=None,
            details={
                "strategy_yaml_sha256": examples.strategy_yaml_sha256,
                "examples": comparisons,
            },
            produced_at_ms=produced_at_ms,
        )
