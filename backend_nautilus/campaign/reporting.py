"""Read path fail-closed + reporte de run (design.md D-1/D-3/D-7; spec
`campaign-gate-contract` "Refusal To Render When A Persisted Aggregate
Disagrees With The Recorded Verdict"; spec `strategy-authoring-frontend`
"Section 4 (Sizing) Maps Onto The Existing Convergence Model; fixed_cash_risk
Is Not Modeled").

Este modulo NUNCA muta estado -- ni una sola sentencia de escritura en todo
el archivo (design.md, tabla de modulos: "reporting.py: read path
fail-closed + reporte de run"). NUNCA lee reloj ni fuente aleatoria (spec
`campaign-state-machine` "No Clock, No Random Source Inside The Module",
cubierto por el mismo escaneo estructural `rglob` de
`test_campaign_states.py` que recorre TODO `campaign/`) -- no hay ningun
timestamp que calcular aca, solo columnas ya persistidas.

**El mecanismo fail-closed central (las dos primeras funciones privadas mas
abajo)**: para un candidato terminado, la fila persistida en
`campaign_gate_results`/`campaign_transitions` es el UNICO registro
sobreviviente de lo que el pipeline decidio -- no existe una segunda fuente
independiente contra la que volver a verificar. Por eso este modulo, en vez
de simplemente re-mostrar el `verdict` almacenado, RE-DERIVA
deterministicamente ese mismo veredicto desde el agregado per-item que el
gate que lo produjo ya guardo en `details_json` (el MISMO calculo que ese
gate corrio para decidir su propio veredicto, nunca una logica nueva) y
compara ambos. Si discrepan, el reporte se REHUSA a renderizar ese panel
(`ReportIntegrityError`) en vez de elegir una de las dos fuentes en
silencio. Esto se define SOLO para los `gate_id` cuya forma de `details`
permite una reconstruccion determinista y auto-contenida (ver
`_recompute_verdict`) -- para el resto (`static_validation`, `smoke`), este
modulo NUNCA inventa un chequeo que no puede probar contra el codigo real
del gate que escribio esa evidencia: el veredicto almacenado se muestra tal
cual, sin re-derivacion.

Una segunda forma de discrepancia, estructural en vez de aritmetica: un
estado ACTUAL persistido de un candidato que es gate-owned (pertenece a
`contracts.GATE_TARGETS.values()`) pero sin ninguna fila de
`campaign_transitions` hacia el con un `gate_result_id` linkeado -- un
estado gate-owned nunca deberia poder existir sin evidencia trazable
(design.md D-3, el backstop de lectura documentado alli). Tambien se rehusa
con `ReportIntegrityError`.

**Malformado NUNCA es sinonimo de "no recomputable" (Finding C, judgment
day round de fix -- WARNING)**: para los `gate_id` recomputables, una forma
de `details` que no encaja con el contrato del gate que la produjo es
evidencia CORRUPTA -- se rehusa igual que una discrepancia de valor, nunca
se saltea el chequeo en silencio. `_NOT_RECOMPUTABLE_BY_DESIGN`
(`static_validation`/`smoke`) es la UNICA excepcion legitima, y aun asi
`smoke` tiene un chequeo de dominio aparte e incondicional
(`_check_smoke_verdict_domain`, Finding D): su `verdict` persistido solo
puede ser `PASS`/`ENGINE_ERROR` por construccion del gate que lo produce,
asi que una fila `FAIL`/`INCONCLUSIVE` es una contradiccion CHEQUEABLE
aunque el gate no sea recomputable en el sentido aritmetico. Cada
`StagePanel` expone `integrity_checked` (Finding E, ambos judges) para que
un consumidor de `/report` distinga "re-derivado y verificado" de
"mostrado tal cual, en confianza" sin tener que leer este codigo fuente.

**Un stage sin fila NUNCA se inventa ni se defaultea** -- se reporta
explicitamente `present=False` ("ABSENT"), nunca se completa con un
`verdict` fabricado ni se omite en silencio del reporte.

REGLA DE IMPORTS (design.md, tabla de capas): `contracts`, `errors`, `store`
-- utiliza predicados puros y content-bind de `campaign.gates`, sin invocar
`Gate.evaluate()`; revalida bytes de artefactos ligados. NUNCA importa
`campaign.driver` ni el motor de replay.
"""

from __future__ import annotations

import json
import hashlib
import math
import re
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from backend_nautilus.campaign.contracts import GATE_TARGETS, Verdict
from backend_nautilus.campaign.errors import (
    CampaignNotFound,
    CandidateNotFound,
    ContentMismatchError,
    ReportIntegrityError,
)
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.gates.backtest_gates import _is_integer_count, _replay_evidence, _replay_verdict
from backend_nautilus.campaign.verdicts import worst_verdict
from backend_nautilus.campaign.gates.base import assert_content_bound
from backend_nautilus.campaign.gates.analysis_gates import _wfo_concentration
from backend_nautilus.campaign.maker_replay import (
    MAKER_SHORTLIST_REASON, cribado_activity_count, is_maker_screening, maker_metrics,
)
from backend_nautilus.campaign.oat_policy import OAT_SKIPPED_DSR, oat_summary, oat_verdict


def _plain(value):
    """Unfreeze MappingProxyType/tuple payloads back to dict/list for comparison."""
    if isinstance(value, Mapping):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value

# Literales del estado OOS expuesto por el reporte de run -- NUNCA las
# fechas `oos_from`/`oos_to` en si (Finding A, judgment day round de fix --
# BLOCKER/CRITICAL). Derivados del mismo predicado `(revealed, consumed)`
# que `store.get_oos_status` ya calcula sin persistir un flag (spec
# `campaign-oos-onelook`, "'OOS Closed' Is Derived From Row Existence And
# Verdict"). `reveal_oos_window` sigue siendo el UNICO camino a las fechas.
_OOS_STATUS_RESERVED = "reserved"
_OOS_STATUS_REVEALED = "revealed"
_OOS_STATUS_CONSUMED = "consumed"


def _oos_status_literal(revealed: bool, consumed: bool) -> str:
    """Traduce el predicado `(revealed, consumed)` de `store.get_oos_status`
    a UNO de los tres literales de estado de arriba -- nunca las fechas."""
    if not revealed:
        return _OOS_STATUS_RESERVED
    if not consumed:
        return _OOS_STATUS_REVEALED
    return _OOS_STATUS_CONSUMED


# Claves reservadas de la ventana OOS -- su presencia en CUALQUIER `details`
# persistido (de CUALQUIER gate_id, no solo `oos`) es evidencia CORRUPTA
# (Finding A, judgment day round 2 de fix -- BLOCKER: round 1 solo dejo de
# proyectar las fechas en las superficies de alcance general, pero
# `OosGate.evaluate()` seguia estampandolas verbatim en `details`, y este
# modulo las copiaba tal cual a `StagePanel.details`/`RunReport.
# in_sample_metrics` -- el MISMO defecto, un nivel mas abajo). La correccion
# en la fuente (`backend_nautilus/campaign/gates/backtest_gates.py::
# OosGate.evaluate`, que ya NO estampa estas claves) es la PRIMERA capa;
# este chequeo es la SEGUNDA -- defensa en profundidad: cualquiera de las
# dos sola es un refactor de distancia de reabrir el leak, ninguna confia en
# que la otra siga vigente para siempre.
_RESERVED_WINDOW_KEYS: frozenset[str] = frozenset({"oos_from", "oos_to"})


def _contains_reserved_window_key(value: Any) -> bool:
    """Escaneo recursivo (mappings + listas/tuplas anidadas) por cualquiera
    de `_RESERVED_WINDOW_KEYS` como CLAVE de un mapping en cualquier nivel
    -- no solo el nivel superior de `details` (ej. `approved_for_paper`
    anida sub-bloques `scenarios`/`latency`; un gate futuro con forma
    anidada similar no debe poder colar la ventana un nivel mas adentro)."""
    if isinstance(value, Mapping):
        if _RESERVED_WINDOW_KEYS & value.keys():
            return True
        return any(_contains_reserved_window_key(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_reserved_window_key(v) for v in value)
    return False


def _reject_reserved_window_leak(
    *, candidate_id: str, gate_id: str, details: Mapping[str, Any]
) -> None:
    """Rehusa (nunca stripea en silencio -- ver comentario de
    `_RESERVED_WINDOW_KEYS`) cualquier `details` que contenga una clave
    reservada de la ventana OOS. Se RECHAZA en vez de limpiarse porque
    silenciar la corrupcion es exactamente el patron que el resto de este
    modulo ya se niega a hacer (ver docstring de modulo, "Malformado NUNCA
    es sinonimo de 'no recomputable'" -- una forma inesperada es evidencia
    CORRUPTA a auditar, nunca datos a sanitizar y servir de todas formas)."""
    if _contains_reserved_window_key(details):
        raise ReportIntegrityError(
            f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
            f"details_json persistido contiene clave(s) reservada(s) de la "
            f"ventana OOS ({sorted(_RESERVED_WINDOW_KEYS)!r}) -- rehusado, "
            f"evidencia corrupta (la ventana OOS reservada nunca debe "
            f"aparecer en `details` de ningun gate, ver "
            f"`OosGate.evaluate`)"
        )


# Constante literal -- NUNCA un `0` fabricado (spec `strategy-authoring-
# frontend`, "Section 4 (Sizing) Maps Onto The Existing Convergence Model;
# fixed_cash_risk Is Not Modeled", escenario "Cash-risk skip counter reports
# not_modeled"). El motor de senales SIEMPRE sizea por convergencia/percent-
# of-capital (design.md, decision del owner ya cerrada) -- un modo
# `fixed_cash_risk` de la seccion (4) del brief se persiste verbatim
# (`authoring.py`) pero NUNCA se traduce a comportamiento del motor, asi que
# NO existe ningun contador real de "entradas saltadas por riesgo-en-cash
# insatisfacible" que este modulo pueda leer -- reportar `0` seria mentir
# ("no se salteo nada") en vez de "esa regla nunca corrio".
_UNSATISFIABLE_RISK_SKIPS_LITERAL = "not_modeled"

# Orden canonico de stages del reporte de estado -- los 14 `gate_id`
# declarados en `contracts.GATE_TARGETS` (mismo orden de insercion que ese
# dict, que ya sigue el orden de la cadena de 17 estados). Este modulo NO
# importa `campaign.states` (regla de imports: `contracts`, `errors`,
# `store` unicamente) -- iterar `GATE_TARGETS.keys()` alcanza para el orden
# de presentacion sin necesitar el enum `CampaignState`.
_STAGE_ORDER: tuple[str, ...] = tuple(GATE_TARGETS.keys())

# Estados gate-owned (spec campaign-gate-writeonce, "Exhaustive And
# Non-Overlapping State Ownership Map") -- el backstop de `ReportIntegrityError`
# de abajo aplica SOLO a estos (`IDEA`/`GENERATED`/`CANDIDATE_REJECTED`
# nunca exigen un `gate_result_id` linkeado; `MINTED` tampoco -- su
# evidencia es el checkpoint de aprobacion + el hash del YAML, no un
# `GateResult`, ver `machine.mint()`).
_GATE_OWNED_STATES: frozenset[str] = frozenset(GATE_TARGETS.values())


# `gate_id`s cuyo veredicto NO esta estructuralmente atado a un unico campo
# de `details` de forma verificable -- ver el comentario dedicado al final
# de `_recompute_verdict`. Distinto de "evidencia malformada" (Finding C,
# judgment day round de fix -- WARNING): estos dos NUNCA se recomputan, sin
# importar la forma de `details`, mientras que cualquier OTRO `gate_id`
# recomputable cuya forma de `details` no encaje con el contrato del gate
# que la produjo es evidencia CORRUPTA, y se rehusa (`ReportIntegrityError`),
# nunca se saltea el chequeo en silencio.
_NOT_RECOMPUTABLE_BY_DESIGN: frozenset[str] = frozenset({"static_validation", "smoke"})

# SmokeGate (backtest_gates.SmokeGate) solo puede producir PASS o
# ENGINE_ERROR, nunca FAIL/INCONCLUSIVE -- por construccion de su propio
# codigo (ver comentario en `_recompute_verdict`). Una fila persistida con
# CUALQUIER otro verdict es una contradiccion CHEQUEABLE (Finding D, judgment
# day round de fix -- WARNING), no un caso "no recomputable": se rehusa via
# `_check_smoke_verdict_domain`, no via el mecanismo generico de recompute
# (que no aplica a `smoke` por diseño).
_SMOKE_VALID_VERDICTS: frozenset[str] = frozenset({Verdict.PASS.value, Verdict.ENGINE_ERROR.value})


def _parse_details_json(*, candidate_id: str, gate_id: str, details_json: str) -> Mapping[str, Any]:
    """Parsea `campaign_gate_results.details_json` fail-closed hacia la
    taxonomia del paquete (Finding B, judgment day round de fix -- CRITICAL:
    antes, un `json.JSONDecodeError` crudo escapaba de `json.loads` sin
    envolver -- `campaign_routes.py` solo atrapa `CampaignNotFound`/
    `CandidateNotFound`/`ReportIntegrityError`, asi que una fila con
    `details_json` corrupto surgia como un HTTP 500 sin manejar en vez de la
    refusal documentada. Mismo patron ya establecido en este paquete
    (`authoring.py::_canonicalize_params_json`, `gates/base.py::
    read_json_artifact`): evidencia corrupta ES una falla de integridad --
    `ReportIntegrityError` es la clase natural, no una excepcion nueva.

    Round 2, Finding B (CRITICAL, fix incompleto en round 1): un
    `details_json` que es JSON VALIDO pero NO un objeto (`null`, `[]`, `42`,
    `"x"`) pasaba `json.loads` sin levantar, y `_recompute_verdict` llamaba
    `.get(...)`/`in` sobre un `None`/lista/escalar mas abajo -- `AttributeError`/
    `TypeError` crudos, NINGUNO de los dos en el catch-set de
    `campaign_routes.py` (`CampaignNotFound`/`CandidateNotFound`/
    `ReportIntegrityError`), asi que emergian como HTTP 500 sin manejar en
    vez del 409 documentado. Por eso esta funcion exige explicitamente que
    la raiz parseada sea un mapping -- cualquier otra forma es la MISMA
    clase de evidencia corrupta que un JSON invalido, nunca un caso
    distinto."""
    try:
        parsed = json.loads(details_json)
    except json.JSONDecodeError as exc:
        raise ReportIntegrityError(
            f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
            f"details_json persistido no es JSON valido ({exc}) -- "
            f"rehusado, evidencia corrupta"
        ) from exc
    if not isinstance(parsed, Mapping):
        raise ReportIntegrityError(
            f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
            f"details_json persistido parsea a {type(parsed).__name__} en "
            f"vez de un objeto JSON -- rehusado, evidencia corrupta (todo "
            f"gate de este paquete estampa un mapping como `details`)"
        )
    return parsed


def _check_smoke_verdict_domain(*, candidate_id: str, stored_verdict: str) -> None:
    """Rehusa un `campaign_gate_results` de `smoke` cuyo `verdict` cae fuera
    del dominio provable de `SmokeGate` (Finding D, judgment day round de
    fix -- WARNING: una fila forjada con `verdict='FAIL'`/`'INCONCLUSIVE'`
    es imposible por construccion del gate que la habria producido, y antes
    renderizaba sin refusal alguna)."""
    if stored_verdict not in _SMOKE_VALID_VERDICTS:
        raise ReportIntegrityError(
            f"candidate_id={candidate_id!r} gate_id='smoke': el veredicto "
            f"persistido ({stored_verdict!r}) esta fuera del dominio "
            f"provable de SmokeGate (solo PASS/ENGINE_ERROR por "
            f"construccion de ese gate) -- rehusado, es una contradiccion "
            f"chequeable, no evidencia ambigua"
        )


def _recompute_verdict(
    gate_id: str, details: Mapping[str, Any], *, candidate_id: str
) -> Optional[Verdict]:
    """Re-deriva el veredicto de un gate EXCLUSIVAMENTE desde el agregado
    per-item que ese MISMO gate ya persistio en `details` -- el identico
    calculo que el gate corrio para producir su propio `Verdict`, nunca una
    logica nueva inventada por este modulo (ver docstring de modulo).

    Devuelve `None` UNICAMENTE cuando `gate_id` pertenece a
    `_NOT_RECOMPUTABLE_BY_DESIGN` (`static_validation`/`smoke`) -- ver el
    comentario dedicado al final de esta funcion. Para CUALQUIER OTRO
    `gate_id` (los nueve recomputables), una forma de `details` que no
    encaje con el contrato de ESE gate levanta `ReportIntegrityError`
    directamente (Finding C, judgment day round de fix -- WARNING): antes,
    esa misma forma malformada devolvia `None` y el caller SALTEABA el
    chequeo de integridad por completo -- exactamente la clase de
    manipulacion (editar `details_json` fuera de banda) que este mecanismo
    existe para atrapar, evadida con solo romper la FORMA en vez de un
    VALOR. Esta funcion ya NO distingue "no puedo reconstruir" de "no debo
    reconstruir por diseno" -- solo lo segundo devuelve `None`."""
    if gate_id == "semantic_verification":
        # SemanticVerificationGate.evaluate(): `verdict = PASS if
        # all_matched else FAIL`, donde `all_matched` se acumula
        # exactamente como `all(c["matched"] for c in comparisons)`.
        examples = details.get("examples")
        if not isinstance(examples, (list, tuple)) or not examples:
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                f"'examples' ausente, vacio, o de tipo incorrecto en la "
                f"evidencia persistida -- rehusado, SemanticVerificationGate "
                f"siempre estampa una lista no vacia"
            )
        all_matched = all(
            isinstance(item, Mapping) and item.get("matched") is True
            for item in examples
        )
        return Verdict.PASS if all_matched else Verdict.FAIL

    if gate_id == "cribado":
        # CribadoGate.evaluate(): `verdict = PASS if (result_class ==
        # SCREENING and signals_present) else FAIL`. Ambas claves SIEMPRE
        # estampadas por ese gate (Finding C, judgment day round 2 de fix --
        # WARNING: round 1 corrigio `semantic_verification`/`wfo`/
        # `sensitivity`/`scenarios`/`latency`/`approved_for_paper` pero
        # dejo esta rama y la de `replay`/`oos` sin tocar -- una clave
        # ausente o de tipo incorrecto degradaba en silencio via `.get(...)
        # -> None/False -> FAIL`, y si el `verdict` almacenado TAMBIEN era
        # `FAIL`, el panel salia con `integrity_checked=True` para evidencia
        # que jamas fue re-verificada de verdad -- solo la corrupcion
        # stored-PASS quedaba atrapada antes. Forma incorrecta ahora rehusa,
        # igual que el resto de las ramas recomputables).
        if "result_class" not in details or "signals_present" not in details:
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                f"'result_class'/'signals_present' ausente en la evidencia "
                f"persistida -- rehusado, CribadoGate siempre estampa "
                f"ambas claves"
            )
        signals_present = details.get("signals_present")
        if not isinstance(signals_present, bool):
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                f"'signals_present' no es un booleano -- rehusado, "
                f"CribadoGate siempre la estampa como tal"
            )
        result_class = details.get("result_class")
        if result_class == "SCREENING" and signals_present is True:
            return Verdict.PASS
        return Verdict.FAIL

    if gate_id in ('replay', 'wfo') and details.get('exit_models') is not None:
        models = details['exit_models']
        if not isinstance(models, Mapping) or set(models) != {'native', 'legacy'}:
            raise ReportIntegrityError('invalid dual model evidence')
        rule = details.get('dual_verdict_rule')
        if rule not in (None, 'severity-v1'):
            raise ReportIntegrityError('unknown dual verdict rule')
        if rule == 'severity-v1':
            from backend_nautilus.campaign.stage_runs import verify_dual_pair
            try:
                verify_dual_pair(gate_id, dict(models))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                return Verdict.ENGINE_ERROR
        verdicts = []
        for name in ('native', 'legacy'):
            model = models[name]
            if not isinstance(model, Mapping):
                raise ReportIntegrityError('invalid dual model')
            if model.get('verdict') == Verdict.ENGINE_ERROR.value:
                if not isinstance(model.get('reason'), str) or not model['reason'].strip():
                    raise ReportIntegrityError('dual engine error lacks reason')
                verdict = Verdict.ENGINE_ERROR
            else:
                verdict = _recompute_verdict(gate_id, model, candidate_id=candidate_id)
            if model.get('verdict') != verdict.value:
                raise ReportIntegrityError('dual model verdict disagrees')
            verdicts.append(verdict)
        return (worst_verdict(verdicts) if rule == 'severity-v1' else
                next((v for v in verdicts if v is not Verdict.PASS), Verdict.PASS))

    if gate_id in ("replay", "oos"):
        # ReplayGate/OosGate.evaluate(): `verdict = PASS if result_class ==
        # VALIDATED else FAIL`. La clave SIEMPRE esta estampada por ambos
        # gates (mismo razonamiento del Finding C que en la rama `cribado`
        # de arriba -- ausencia total de la clave ahora rehusa en vez de
        # degradar en silencio a FAIL).
        if "result_class" not in details:
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                f"'result_class' ausente en la evidencia persistida -- "
                f"rehusado, ReplayGate/OosGate siempre la estampan"
            )
        # Rows predating the cause-aware gate lack its reason field.
        if 'reason' not in details:
            verdict = Verdict.PASS if details['result_class'] == 'VALIDATED' else Verdict.FAIL
        else:
            verdict, _ = _replay_verdict(details)
        if gate_id == 'oos' and 'oos_policy' in details:
            from backend_nautilus.campaign.oos_policy import floor_verdict, validate_policy
            try:
                policy = validate_policy(dict(details['oos_policy']))
                metrics = details['oos_metrics']
                if not isinstance(metrics, Mapping):
                    raise ValueError('invalid oos metrics')
                if verdict is Verdict.PASS:
                    verdict, _ = floor_verdict(policy, metrics)
            except (TypeError, ValueError, KeyError) as exc:
                raise ReportIntegrityError('invalid oos policy evidence') from exc
        minimum = details.get('min_trades_check')
        if verdict is Verdict.PASS and isinstance(minimum, Mapping) and minimum.get('below_min') is True:
            return Verdict.FAIL
        return verdict

    if gate_id == "wfo":
        # WfoGate.evaluate(): PASS si wfo_verdict=="PASS"; WARNING mapea a
        # PASS SOLO con accept_warning_opt_in (estampado en la MISMA fila);
        # FAIL mapea a FAIL. Cualquier otro valor de wfo_verdict nunca
        # llega a producir un GateResult (ese caso retorna ENGINE_ERROR
        # antes) -- si igual aparece aca en una fila persistida, es
        # evidencia corrupta, no un caso legitimo sin recompute posible.
        wfo_verdict = details.get("wfo_verdict")
        if wfo_verdict not in ("PASS", "WARNING", "FAIL"):
            raise ReportIntegrityError(f"invalid wfo_verdict={wfo_verdict!r}")
        threshold = details.get("max_fold_profit_share")
        if threshold is not None:
            if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not 0 < threshold <= 1:
                raise ReportIntegrityError("invalid WFO concentration threshold")
            try:
                share = _wfo_concentration(details.get('folds'), details.get('max_profitable_fold_share'),
                                           has_reported='max_profitable_fold_share' in details)
            except ValueError as exc:
                raise ReportIntegrityError(str(exc)) from exc
            if wfo_verdict != "FAIL":
                if share is None:
                    return Verdict.INCONCLUSIVE
                if share > threshold:
                    return Verdict.FAIL
        if wfo_verdict == "PASS":
            return Verdict.PASS
        if wfo_verdict == "WARNING":
            return Verdict.PASS if details.get("accept_warning_opt_in") else Verdict.INCONCLUSIVE
        if wfo_verdict == "FAIL":
            return Verdict.FAIL
        raise ReportIntegrityError(
            f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
            f"wfo_verdict={wfo_verdict!r} no es PASS/WARNING/FAIL -- "
            f"rehusado, WfoGate nunca persiste ningun otro valor"
        )

    if gate_id == "sensitivity":
        # SensitivityGate.evaluate() (Phase 7, calibracion del seam): DSR es
        # el UNICO criterio de gating -- el veredicto se re-deriva
        # EXCLUSIVAMENTE de `details["criteria"]["dsr"]["status"]`, mismo
        # agregado que el gate ya computo y persistio. Los otros tres
        # criterios (`bootstrap_pnl_ci_low`/`mc_p_value`/`pbo`) son
        # DIAGNOSTICOS -- `SensitivityGate` SIEMPRE los estampa con
        # `status="DIAGNOSTIC"` (nunca PASS/FAIL/INCONCLUSIVE), asi que
        # cualquier otro valor en esas tres claves es evidencia corrupta
        # (edicion fuera de banda intentando hacer pasar un diagnostico
        # como si hubiera gateado), no un caso legitimo.
        #
        # Compatibilidad (Finding D, judgment day round 1 de fix --
        # WARNING): este contrato es un CAMBIO DE FORMA respecto del
        # esquema pre-Phase-7 de cuatro criterios (donde
        # `bootstrap_pnl_ci_low`/`mc_p_value`/`pbo` cargaban su PROPIO
        # status PASS/FAIL, no `"DIAGNOSTIC"`), asi que una fila
        # persistida CON esa forma vieja se rehusaria aca. Verificado:
        # las tablas de la capa de campana (`store.py::ensure_schema`)
        # se crearon INTEGRAMENTE dentro de este mismo cambio
        # (`campaign-governance-layer`), que nunca se desplego a
        # produccion, y ningun `*.db` de este repositorio contiene una
        # tabla `campaign_gate_results` -- no puede existir ninguna fila
        # `sensitivity` pre-Phase-7 persistida en ningun lado. Es una
        # ruptura de compatibilidad SIN datos posiblemente afectados, no
        # un defecto -- pero se declara aca en vez de asumirse (ver
        # `openspec/changes/campaign-governance-layer/specs/
        # campaign-gate-contract/spec.md`, nota bajo "Refusal To Render
        # When A Persisted Aggregate Disagrees With The Recorded
        # Verdict").
        criteria = details.get("criteria")
        if not isinstance(criteria, Mapping) or not criteria:
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                f"'criteria' ausente, vacio, o de tipo incorrecto -- "
                f"rehusado, SensitivityGate siempre estampa un mapping no "
                f"vacio"
            )
        dsr_entry = criteria.get("dsr")
        if not isinstance(dsr_entry, Mapping):
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                f"'criteria[\"dsr\"]' ausente o no es un mapping -- "
                f"rehusado, SensitivityGate siempre lo estampa (es el "
                f"UNICO criterio de gating desde Phase 7)"
            )
        for diagnostic_key in ("bootstrap_pnl_ci_low", "mc_p_value", "pbo"):
            diagnostic_entry = criteria.get(diagnostic_key)
            if diagnostic_entry is None:
                continue
            if not isinstance(diagnostic_entry, Mapping):
                raise ReportIntegrityError(
                    f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                    f"'criteria[{diagnostic_key!r}]' presente pero no es un "
                    f"mapping -- rehusado, evidencia corrupta"
                )
            if diagnostic_entry.get("status") != "DIAGNOSTIC":
                raise ReportIntegrityError(
                    f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                    f"'criteria[{diagnostic_key!r}][\"status\"]' "
                    f"({diagnostic_entry.get('status')!r}) no es "
                    f"'DIAGNOSTIC' -- rehusado, SensitivityGate nunca deja "
                    f"que este criterio gatee desde Phase 7"
                )
        dsr_status = dsr_entry.get("status")
        if dsr_status != "PASS" and "oat" in details and (
                not isinstance(details["oat"], Mapping) or dict(details["oat"]) != OAT_SKIPPED_DSR):
            raise ReportIntegrityError("OAT evidence present although DSR did not pass")
        if dsr_status != "PASS" and details.get("reason") == "oat_not_robust":
            raise ReportIntegrityError("oat_not_robust without a passing DSR")
        if dsr_status == "PASS":
            if "oat" in details:
                oat = details["oat"]
                if not isinstance(oat, Mapping) or dict(oat) == OAT_SKIPPED_DSR:
                    raise ReportIntegrityError("malformed OAT details")
                data = _verify_artifact_hash(candidate_id=candidate_id, gate_id="sensitivity:oat", row= {
                    "artifact_path": oat.get("artifact_path"), "artifact_sha256": oat.get("artifact_sha256")})
                try:
                    artifact = json.loads(data)
                    if not isinstance(artifact, Mapping):
                        raise ValueError("not an object")
                    declaration = artifact.get("declaration")
                    if declaration is not None and not isinstance(declaration, dict):
                        raise ValueError("malformed OAT declaration")
                    verdict = oat_verdict(artifact.get("evaluation"), artifact.get("threshold"), declaration)
                    if (verdict not in (Verdict.PASS, Verdict.FAIL)
                            or oat.get("verdict") != verdict.value
                            or oat.get("threshold") != artifact.get("threshold")
                            or (details.get("reason") == "oat_not_robust") != (verdict == Verdict.FAIL)):
                        raise ValueError("OAT verdict or threshold disagrees")
                    stored = {key: value for key, value in _plain(oat).items()
                              if key not in ("artifact_path", "artifact_sha256")}
                    if stored != oat_summary(artifact.get("evaluation"), artifact.get("threshold"), verdict, declaration,
                                             receipts=artifact.get('points', ())):
                        raise ValueError("OAT summary differs from the hashed evaluation")
                    return verdict
                except (ValueError, UnicodeError, TypeError) as exc:
                    raise ReportIntegrityError("invalid OAT artifact or inconsistent verdict") from exc
            if details.get("reason") == "oat_not_robust":
                raise ReportIntegrityError("OAT failure missing evidence")
            return Verdict.PASS
        if dsr_status == "FAIL":
            return Verdict.FAIL
        if dsr_status == "INCONCLUSIVE":
            return Verdict.INCONCLUSIVE
        raise ReportIntegrityError(
            f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
            f"'criteria[\"dsr\"][\"status\"]' ({dsr_status!r}) no es "
            f"PASS/FAIL/INCONCLUSIVE -- rehusado, SensitivityGate nunca "
            f"persiste ningun otro valor para 'dsr'"
        )

    if gate_id == "scenarios":
        # ScenariosGate.evaluate(): la rama PASS estampa `details` SIN la
        # clave `bound_fresh_verdicts` (solo `{"accept_caution_opt_in":
        # ...}`); las ramas FAIL/INCONCLUSIVE siempre la incluyen --
        # `Verdict.FAIL if exc.bound_fresh_verdicts else Verdict.INCONCLUSIVE`.
        if "bound_fresh_verdicts" not in details:
            return Verdict.PASS
        bound = details.get("bound_fresh_verdicts")
        if not isinstance(bound, (list, tuple)):
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                f"'bound_fresh_verdicts' presente pero no es una lista -- "
                f"rehusado, ScenariosGate siempre la estampa como tal "
                f"cuando la incluye"
            )
        return Verdict.FAIL if len(bound) > 0 else Verdict.INCONCLUSIVE

    if gate_id == "latency":
        # LatencyGate.evaluate(): la rama PASS estampa `details` SIN la
        # clave `any_bound_fresh_but_failing` (solo `{"age_days": ...}`);
        # las ramas FAIL/INCONCLUSIVE siempre la incluyen -- `Verdict.FAIL
        # if any_bound_fresh_but_failing else Verdict.INCONCLUSIVE`.
        if "any_bound_fresh_but_failing" not in details:
            return Verdict.PASS
        flag = details.get("any_bound_fresh_but_failing")
        if not isinstance(flag, bool):
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                f"'any_bound_fresh_but_failing' presente pero no es un "
                f"booleano -- rehusado, LatencyGate siempre la estampa "
                f"como tal cuando la incluye"
            )
        return Verdict.FAIL if flag else Verdict.INCONCLUSIVE

    if gate_id == "approved_for_paper":
        # ApprovedForPaperGate.evaluate(): `verdict = _worse(scenarios_
        # result.verdict, latency_result.verdict)` sobre el orden de
        # severidad (FAIL > ENGINE_ERROR > INCONCLUSIVE > PASS), y AMBOS
        # sub-veredictos quedan estampados verbatim en `details`.
        scenarios_block = details.get("scenarios")
        latency_block = details.get("latency")
        if not isinstance(scenarios_block, Mapping) or not isinstance(latency_block, Mapping):
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r} gate_id={gate_id!r}: "
                f"'scenarios'/'latency' ausentes o de tipo incorrecto -- "
                f"rehusado, ApprovedForPaperGate siempre estampa ambos "
                f"sub-bloques como mappings"
            )
        try:
            scenarios_verdict = Verdict(scenarios_block.get("verdict"))
            latency_verdict = Verdict(latency_block.get("verdict"))
        except ValueError as exc:
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r} gate_id={gate_id!r}: el "
                f"'verdict' de 'scenarios'/'latency' no es un miembro "
                f"valido de Verdict -- rehusado, evidencia corrupta"
            ) from exc
        severity_order = (Verdict.FAIL, Verdict.ENGINE_ERROR, Verdict.INCONCLUSIVE, Verdict.PASS)
        if severity_order.index(scenarios_verdict) <= severity_order.index(latency_verdict):
            return scenarios_verdict
        return latency_verdict

    if gate_id == "paper":
        comparisons = details.get("comparisons", [])
        if not isinstance(comparisons, list):
            raise ReportIntegrityError("paper evidence comparisons are malformed")
        if not comparisons:
            reason = details.get("reason")
            live_count = details.get("live_trade_count")
            replay_count = details.get("replay_trade_count")
            if (reason != "trade_count_mismatch"
                    or type(live_count) is not int or live_count < 0
                    or type(replay_count) is not int or replay_count < 0
                    or live_count == replay_count):
                raise ReportIntegrityError("paper rejection evidence is malformed")
            return Verdict.FAIL
        if "reason" in details:
            raise ReportIntegrityError("paper comparison evidence has an unexpected reason")
        if not all(isinstance(item, Mapping) and isinstance(item.get("matched"), bool)
                   for item in comparisons):
            raise ReportIntegrityError("paper evidence comparison is malformed")
        return Verdict.PASS if all(item["matched"] for item in comparisons) else Verdict.FAIL

    if gate_id == "testnet":
        sessions = details.get("session_ids")
        minimum = details.get("min_sessions")
        max_age_days = details.get("max_age_days")
        if (not isinstance(sessions, list) or not all(isinstance(item, str) for item in sessions)
                or not isinstance(minimum, int) or minimum < 1
                or not isinstance(max_age_days, int) or max_age_days < 0):
            raise ReportIntegrityError("testnet evidence details are malformed")
        return Verdict.PASS if len(set(sessions)) >= minimum else Verdict.INCONCLUSIVE

    if gate_id == "approved_for_real":
        links = details.get("evidence_links")
        if not isinstance(links, Mapping):
            raise ReportIntegrityError("approved_for_real evidence links are malformed")
        valid = all(isinstance(links.get(key), Mapping) and isinstance(links[key].get("id"), int)
                    and isinstance(links[key].get("sha256"), str)
                    and links[key].get("verdict") == Verdict.PASS.value
                    for key in ("replay", "paper", "testnet"))
        return Verdict.PASS if valid else Verdict.INCONCLUSIVE

    # `static_validation` (authoring.StaticValidationGate): el veredicto
    # ahi es `PASS if outcome.is_valid else FAIL`, un booleano DISTINTO del
    # contenido de `details["errors"]` -- nada en ese gate garantiza
    # estructuralmente que `is_valid == (not errors)` (un validador
    # inyectado podria, en teoria, reportar una lista de warnings junto a
    # `is_valid=True`), asi que "recomputar desde len(errors)" seria
    # inventar un invariante no prometido por el codigo real. `smoke`
    # (backtest_gates.SmokeGate): solo produce PASS o ENGINE_ERROR, nunca
    # FAIL -- una fila persistida con verdict!=ENGINE_ERROR es
    # trivialmente PASS por construccion, sin nada que "recomputar" contra
    # un agregado per-item (el dominio SI se chequea, via
    # `_check_smoke_verdict_domain`, pero eso es un chequeo distinto del
    # recompute generico de esta funcion). Ninguno de los dos define un
    # recompute aca -- el veredicto almacenado se muestra tal cual, sin
    # re-derivacion (nunca se inventa un chequeo que este modulo no puede
    # probar).
    assert gate_id in _NOT_RECOMPUTABLE_BY_DESIGN, (
        f"gate_id={gate_id!r} no tiene rama de recompute NI esta declarado "
        f"en _NOT_RECOMPUTABLE_BY_DESIGN -- bug de este modulo, nunca un "
        f"caso de evidencia de usuario"
    )
    return None


def _verify_versioned_model_verdicts(gate_id: str, models: Mapping[str, Any], *, candidate_id: str) -> None:
    """Bind each non-error model verdict to its hashed producer output."""
    def same_json(left, right):
        return json.dumps(_plain(left), sort_keys=True, allow_nan=False) == json.dumps(_plain(right), sort_keys=True, allow_nan=False)

    for name in ('native', 'legacy'):
        model = models[name]
        if model.get('verdict') == Verdict.ENGINE_ERROR.value:
            continue  # Execution errors can occur outside the artifact classifier.
        raw = _verify_artifact_hash(candidate_id=candidate_id, gate_id=f'{gate_id}:{name}', row=model)
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError('artifact is not an object')
            if gate_id == 'replay':
                evidence = _replay_evidence(payload)
                if any(key not in model or not same_json(model[key], value) for key, value in evidence.items()):
                    raise ValueError('replay classifier evidence differs')
                verdict, _ = _replay_verdict(evidence)
                minimum = model.get('min_trades_check')
                if minimum is not None:
                    count = payload.get('total_trades')
                    threshold = minimum.get('min_trades')
                    if (not _is_integer_count(count) or not _is_integer_count(threshold) or threshold <= 0
                            or type(minimum.get('total_trades')) is not int
                            or minimum.get('total_trades') != count or minimum.get('below_min') is not (count < threshold)):
                        raise ValueError('minimum trade evidence differs')
                    if verdict is Verdict.PASS and count < threshold:
                        verdict = Verdict.FAIL
            else:
                if model.get('wfo_verdict') != payload.get('verdict'):
                    raise ValueError('WFO verdict evidence differs')
                derived = dict(model)
                derived['wfo_verdict'] = payload.get('verdict')
                if model.get('max_fold_profit_share') is not None:
                    derived['folds'] = [{'oos_metrics': {'total_pnl': fold['oos_metrics']['total_pnl']}}
                                        for fold in payload['folds']]
                    concentration = payload.get('fold_profit_concentration')
                    derived['max_profitable_fold_share'] = _wfo_concentration(
                        payload.get('folds'), concentration.get('max_profitable_fold_share') if isinstance(concentration, dict) else None,
                        has_reported=isinstance(concentration, dict) and 'max_profitable_fold_share' in concentration)
                    if (not same_json(model.get('folds'), derived['folds'])
                            or not same_json(model.get('max_profitable_fold_share'), derived['max_profitable_fold_share'])):
                        raise ValueError('WFO concentration evidence differs')
                verdict = _recompute_verdict('wfo', derived, candidate_id=candidate_id)
            if model.get('verdict') != verdict.value:
                raise ValueError('model verdict differs from artifact')
        except (ValueError, TypeError, KeyError, AttributeError) as exc:
            raise ReportIntegrityError(f'{gate_id} {name} model evidence disagrees') from exc


def _verify_artifact_hash(*, candidate_id: str, gate_id: str, row: Mapping[str, Any]) -> bytes:
    """Refuse a persisted artifact result when its exact file bytes changed."""
    path = row["artifact_path"]
    expected_hash = row["artifact_sha256"]
    if not isinstance(path, str) or not path or not isinstance(expected_hash, str) or not expected_hash:
        raise ReportIntegrityError(
            f"candidate_id={candidate_id!r} gate_id={gate_id!r}: artifact path/hash missing"
        )
    try:
        data = Path(path).read_bytes()
        actual_hash = hashlib.sha256(data).hexdigest()
    except (OSError, ValueError) as exc:
        raise ReportIntegrityError(
            f"candidate_id={candidate_id!r} gate_id={gate_id!r}: artifact is unreadable"
        ) from exc
    if actual_hash != expected_hash:
        raise ReportIntegrityError(
            f"candidate_id={candidate_id!r} gate_id={gate_id!r}: artifact hash changed"
        )
    return data


def _verify_activity_artifact(*, candidate_id: str, gate_id: str, row: Mapping[str, Any], details: Mapping[str, Any], minted_yaml_sha256: str | None) -> None:
    data = _verify_artifact_hash(candidate_id=candidate_id, gate_id=gate_id, row=row)
    try:
        payload = json.loads(data.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReportIntegrityError(f"candidate_id={candidate_id!r} gate_id={gate_id!r}: invalid metrics artifact") from exc
    maker = gate_id == 'cribado' and is_maker_screening(payload)
    count = cribado_activity_count(payload) if maker else (payload.get('total_trades') if isinstance(payload, Mapping) else None)
    if not _is_integer_count(count):
        field = 'entry_times' if maker else 'total_trades'
        raise ReportIntegrityError(f"candidate_id={candidate_id!r} gate_id={gate_id!r}: invalid {field}")
    if gate_id == 'cribado' and (maker != ('execution_ignored' in details) or maker != ('signal_count' in details)
            or maker and (details['execution_ignored'] != 'maker' or type(details['signal_count']) is not int
                          or details['signal_count'] != count or 'total_trades' in details)):
        raise ReportIntegrityError('Cribado maker activity disagrees with artifact')
    if gate_id == "smoke" and (count < 0 or not _is_integer_count(details.get("total_trades")) or details["total_trades"] != count):
        raise ReportIntegrityError("smoke total_trades disagrees with artifact")
    if gate_id == "cribado":
        try:
            assert_content_bound(artifact_path=row["artifact_path"], stored_hash=payload.get("strategy_yaml_sha256"), expected_yaml_sha256=minted_yaml_sha256)
        except ContentMismatchError as exc:
            raise ReportIntegrityError("cribado artifact content binding disagrees") from exc
        if details.get("result_class") != payload.get("result_class") or details.get("signals_present") != (count >= 1):
            raise ReportIntegrityError("cribado details disagree with artifact")


def _verify_artifact_refs(*, candidate_id: str, gate_id: str, refs: Mapping[str, Any], required: tuple[str, ...]) -> None:
    for name in required:
        ref = refs.get(name)
        if not isinstance(ref, Mapping):
            raise ReportIntegrityError(f"candidate_id={candidate_id!r} gate_id={gate_id!r}: {name} ref missing")
        _verify_artifact_hash(candidate_id=candidate_id, gate_id=f"{gate_id}:{name}", row={
            "artifact_path": ref.get("path"), "artifact_sha256": ref.get("sha256"),
        })


def _verify_testnet_snapshots(
    *, campaign_id: str, candidate_id: str, minted_yaml_sha256: Any, details: Mapping[str, Any]
) -> None:
    policy = details.get("policy")
    sessions = details.get("accepted_sessions")
    if (not isinstance(policy, Mapping) or policy.get("min_sessions") != details.get("min_sessions")
            or policy.get("max_age_days") != details.get("max_age_days")
            or not isinstance(policy.get("now_ms"), int) or not isinstance(sessions, list)
            or not isinstance(details.get("sessions_root"), str)):
        raise ReportIntegrityError("testnet policy or accepted sessions are malformed")
    root = Path(details["sessions_root"]).resolve()
    seen: set[str] = set()
    seen_paths: set[str] = set()
    seen_hashes: set[str] = set()
    for session in sessions:
        if not isinstance(session, Mapping) or not isinstance(session.get("session_id"), str):
            raise ReportIntegrityError("testnet accepted session is malformed")
        if session["session_id"] in seen:
            raise ReportIntegrityError("testnet accepted sessions are not distinct")
        seen.add(session["session_id"])
        if (session.get("campaign_id") != campaign_id or session.get("candidate_id") != candidate_id
                or session.get("strategy_yaml_sha256") != minted_yaml_sha256):
            raise ReportIntegrityError("testnet accepted session provenance disagrees")
        path = Path(session.get("snapshot_path", "")).resolve()
        if root not in path.parents or path.name != "snapshot.json":
            raise ReportIntegrityError("testnet accepted snapshot escapes sessions root")
        _verify_artifact_hash(candidate_id=candidate_id, gate_id="testnet:snapshot", row={
            "artifact_path": session.get("snapshot_path"), "artifact_sha256": session.get("snapshot_sha256"),
        })
        try:
            snapshot = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ReportIntegrityError("testnet accepted snapshot is unreadable") from exc
        snapshot_hash = session.get("snapshot_sha256")
        if str(path) in seen_paths or snapshot_hash in seen_hashes:
            raise ReportIntegrityError("testnet accepted snapshots are not distinct")
        seen_paths.add(str(path))
        seen_hashes.add(snapshot_hash)
        if (not isinstance(snapshot, Mapping) or snapshot.get("session_id") != session["session_id"]
                or any(snapshot.get(key) != session.get(key) for key in (
                    "campaign_id", "candidate_id", "strategy", "strategy_yaml_sha256"
                ))):
            raise ReportIntegrityError("testnet accepted snapshot provenance disagrees")
    claimed_sessions = details.get("session_ids")
    minimum = details.get("min_sessions")
    if set(claimed_sessions) != seen:
        raise ReportIntegrityError("testnet claimed and accepted session IDs disagree")
    if len(seen) < minimum:
        raise ReportIntegrityError("testnet accepted sessions do not satisfy min_sessions")


def _verify_approval_links(*, candidate_id: str, details: Mapping[str, Any], rows_by_id: Mapping[int, Any]) -> None:
    """Resolve APPROVED_FOR_REAL links exactly; latest evidence is never a substitute."""
    links = details.get("evidence_links")
    if not isinstance(links, Mapping):
        raise ReportIntegrityError("approved_for_real evidence links are malformed")
    for gate_id in ("replay", "paper", "testnet"):
        link = links.get(gate_id)
        if not isinstance(link, Mapping) or not isinstance(link.get("id"), int):
            raise ReportIntegrityError(f"approved_for_real {gate_id} link is malformed")
        row = rows_by_id.get(link["id"])
        if (row is None or row["gate_id"] != gate_id or row["verdict"] != Verdict.PASS.value
                or row["artifact_sha256"] != link.get("sha256")
                or link.get("verdict") != Verdict.PASS.value):
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r}: approved_for_real {gate_id} link disagrees"
            )


@dataclass(frozen=True)
class StagePanel:
    """Evidencia (o su ausencia) de UN `gate_id` para un candidato --
    unidad de presentacion del reporte de estado fail-closed.

    `integrity_checked` (Finding E, judgment day round de fix, AMBOS
    judges -- WARNING) hace explicito lo que antes solo vivia en comentarios
    de codigo: `True` cuando el `verdict` mostrado fue RE-DERIVADO desde el
    agregado per-item de `details` y coincidio (`_recompute_verdict`
    devolvio un `Verdict` y matcheo); `False` cuando se muestra el
    `verdict` almacenado TAL CUAL, sin re-derivacion -- porque el `gate_id`
    no es recomputable por diseno (`static_validation`/`smoke`), porque la
    fila es `ENGINE_ERROR` (nunca se recomputa un crash), o porque no hay
    evidencia (`present=False`). Un consumidor de `/report` ya no necesita
    inferir la cobertura de integridad leyendo el codigo fuente de este
    modulo."""

    gate_id: str
    present: bool
    verdict: Optional[str]
    gate_result_id: Optional[int]
    artifact_path: Optional[str]
    artifact_sha256: Optional[str]
    produced_at_ms: Optional[int]
    linked_to_transition: bool
    details: Optional[Mapping[str, Any]]
    integrity_checked: bool
    mc_stress: Optional[Mapping[str, Any]] = None


@dataclass(frozen=True)
class CandidateStatusReport:
    """Reporte de estado fail-closed de UN candidato: su estado actual
    persistido + un `StagePanel` por cada `gate_id` conocido, en el orden
    canonico de la escalera (`_STAGE_ORDER`)."""

    campaign_id: str
    candidate_id: str
    current_state: str
    stages: tuple[StagePanel, ...]
    wfo_policy: Optional[Mapping[str, Any]] = None
    observability: Optional[Mapping[str, Any]] = None


@dataclass(frozen=True)
class RunReport:
    """Reporte de un run autoria-hasta-backtest (design.md D-7, ultimo
    parrafo): campaign_id + la ventana in-sample congelada, EL ESTADO
    (nunca las fechas) de la ventana OOS reservada, metricas IS del ultimo
    SMOKE persistido (nunca PnL/WR -- ese gate las omite por contrato, este
    modulo solo refleja lo que ya esta persistido, jamas completa un campo
    faltante), el contador de skips de cash-risk (SIEMPRE la constante
    literal `not_modeled`), los parametros inferidos pendientes/aprobados, y
    el `candidate_id`/`yaml_sha256` minteado (este ultimo `None` si el
    candidato todavia no llego a `MINTED` -- nunca se fabrica un hash antes
    de que exista).

    `oos_status` es UNO de `"reserved"`/`"revealed"`/`"consumed"`
    (`_oos_status_literal`, derivado de `store.get_oos_status` -- el mismo
    predicado `(revealed, consumed)` que ya nunca persiste un flag). Este
    reporte NUNCA incluye `oos_from`/`oos_to` (Finding A, judgment day round
    de fix -- BLOCKER/CRITICAL: una superficie de lectura de alcance general
    servia las fechas reservadas por HTTP sin ningun reveal registrado,
    derrotando la garantia de la spec `campaign-oos-onelook` de que
    `reveal_oos_window` es el UNICO accessor capaz de devolverlas). El echo
    de creacion (`authoring.create_campaign` -> `CampaignEcho`) es DISTINTO y
    permanece sin cambios -- ese echo le confirma al owner las fechas que EL
    MISMO declaro en su brief, nunca una superficie de lectura general."""

    campaign_id: str
    candidate_id: str
    is_from: str
    is_to: str
    oos_status: str
    in_sample_metrics: Optional[Mapping[str, Any]]
    unsatisfiable_risk_skips: str
    inferred_parameters_json: Optional[str]
    inferred_parameters_approved: bool
    owner_approval_ts_ms: Optional[int]
    minted_yaml_sha256: Optional[str]
    search_cost: Mapping[str, Any]
    monte_carlo: Optional[Mapping[str, Any]] = None
    wfo_policy: Optional[Mapping[str, Any]] = None
    observability: Optional[Mapping[str, Any]] = None


def _dossier_context(store, campaign_id, now_ms):
    from backend_nautilus.campaign.stage_runs import campaign_wfo_seal
    from backend_nautilus.campaign.watchdog import evaluate

    try:
        policy, digest = campaign_wfo_seal(store._conn, campaign_id)
        if digest is None:
            public_policy = {'status': 'unsealed_legacy'}
        elif policy is None:
            public_policy = {'status': 'sealed_no_policy', 'seal_sha256': digest}
        else:
            keys = ('version', 'timeframe', 'mode', 'n_folds', 'is_days', 'oos_days',
                    'purge', 'embargo', 'usable_from', 'usable_to', 'fallback',
                    'reason', 'override_reason')
            public_policy = {key: policy[key] for key in keys if key in policy}
            public_policy['seal_sha256'] = digest
        has_events = store._has_events_table()
        observability = {'events': store.list_events(campaign_id) if has_events else []}
        if now_ms is None:
            observability['alerts'] = None
        else:
            observability['alerts'] = evaluate(store, now_ms=now_ms, heartbeat_ms=None,
                                                budgets={}, campaign_id=campaign_id, record=False)
        if not has_events:
            observability['events_table'] = 'absent (database predates campaign events)'
        from backend_nautilus.campaign.public_redaction import redact_reserved
        reserved = store._conn.execute(
            'SELECT oos_from, oos_to FROM campaigns WHERE campaign_id=?', (campaign_id,)
        ).fetchone()
        return (redact_reserved(public_policy, reserved['oos_from'], reserved['oos_to']),
                redact_reserved(observability, reserved['oos_from'], reserved['oos_to']))
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ReportIntegrityError('campaign dossier integrity check failed') from exc


def _approved_parameters(candidate_row: Mapping[str, Any]) -> tuple[bool, Any]:
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.errors import InvalidApprovedParametersError
    params = candidate_row['params_json']
    digest = candidate_row['approved_params_sha256']
    timestamp = candidate_row['owner_approval_ts_ms']
    if type(timestamp) is not int or timestamp < 0 or not isinstance(params, str) or digest is None:
        return False, params
    try:
        return compute_params_sha256(params) == digest, params
    except (InvalidApprovedParametersError, ValueError, TypeError, OverflowError, RecursionError):
        return False, None


def _guard_identity_read_only(
    store: CampaignStore, campaign_id: str, candidate_id: str
):
    """Espejo de solo-lectura de `machine._guard_identity`/`driver.advance`'s
    identity guard (mismo orden G1 antes que G2, mismo criterio "cross-
    campaign mismatch is CandidateNotFound, never a stale-write") -- este
    modulo NO importa `machine.py` (regla de imports: `contracts`, `errors`,
    `store` unicamente) asi que duplica la logica minima, no el codigo, del
    mismo patron ya aplicado en `authoring.py`/`driver.py` para la identica
    condicion."""
    if store.get_campaign(campaign_id) is None:
        raise CampaignNotFound(f"campaign_id={campaign_id!r} no existe")
    candidate_row = store.get_candidate_full(candidate_id)
    if candidate_row is None or candidate_row["campaign_id"] != campaign_id:
        raise CandidateNotFound(
            f"candidate_id={candidate_id!r} no existe bajo "
            f"campaign_id={campaign_id!r}"
        )
    return candidate_row


_PUBLIC_REASON = {(gate, verdict): 'Motivo registrado no público (ver logs)'
                  for gate in (*_STAGE_ORDER, 'optimization')
                  for verdict in ('PASS', 'FAIL', 'INCONCLUSIVE', 'ENGINE_ERROR')}
# Explicit strategy YAML axes; arbitrary dotted paths in authoring are not public.
_PUBLIC_PARAMETER_AXES = frozenset({'cooldown_seconds', 'stop_loss', 'stop_loss.value',
    'take_profit', 'take_profit.value', 'take_profit_2', 'take_profit_2.value'})


def _public_parameter_axis(name):
    return isinstance(name, str) and (name in _PUBLIC_PARAMETER_AXES or re.fullmatch(
        r'(?:required_conditions|optional_conditions)\.[0-9]+\.value', name) is not None)


def public_parameters_json(raw):
    """Project the approved-parameter schema without reflecting arbitrary names."""
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None

    def number(value):
        try:
            return type(value) in (int, float) and math.isfinite(value)
        except OverflowError:
            return False

    result = {}
    threshold = data.get('threshold')
    if number(threshold):
        result['threshold'] = threshold
    elif isinstance(threshold, dict):
        fields = {key: threshold[key] for key in ('min', 'max', 'step')
                  if key in threshold and number(threshold[key])}
        if fields:
            result['threshold'] = fields
    for section in ('optimization', 'oat'):
        source = data.get(section)
        if not isinstance(source, dict):
            continue
        projected = {}
        axes = source.get('parameters')
        if isinstance(axes, dict):
            safe_axes = {}
            for name, spec in axes.items():
                if _public_parameter_axis(name) and isinstance(spec, dict):
                    fields = {key: spec[key] for key in ('step', 'n_steps', 'min', 'max')
                              if key in spec and number(spec[key])}
                    if fields:
                        safe_axes[name] = fields
            if safe_axes:
                projected['parameters'] = safe_axes
        for key in (('max_points', 'shortlist_k', 'min_trades') if section == 'optimization'
                    else ('max_points', 'min_profitable_fraction', 'min_median_retention')):
            if key in source and number(source[key]):
                projected[key] = source[key]
        if section == 'oat' and source.get('criterion') in ('retention-v1', 'distribution-v1'):
            projected['criterion'] = source['criterion']
        if projected:
            result[section] = projected
    return json.dumps(result, sort_keys=True) if result or not data else None


_OOS_ENUMS = {
    'result_class': {'VALIDATED', 'SCREENING', 'EXPERIMENTAL', 'COMPAT', 'BLOCKED'},
    'gate_status': {'passed', 'failed', 'untested'},
    'validation_status': {'VALIDATED', 'WARNING'},
    'historical_feed_coverage_validation_status': {'VALIDATED', 'WARNING'},
}


_PUBLIC_NUMERIC_FIELDS = frozenset('version signal_count min_total_pnl_haircut_exclusive total_pnl_haircut total_trades min_trades max_ticks age_days live_trade_count replay_trade_count trade_count bar_window_tolerance n_trials value bound threshold robust_fraction n_neighbours n_robust n_invalid offset trades pnl max_profitable_fold_share max_fold_profit_share oos_profitable_count median_decay_pct dsr total_pnl discarded_by_prefilter not_shortlisted dispatch_count objective min_profitable_fraction min_median_retention profitable_fraction median_pnl p25_pnl id index bar_diff min_sessions max_age_days now_ms'.split())
_PUBLIC_BOOLEAN_FIELDS = frozenset('loaded_ok has_evaluation_evidence signals_present gate_status_present days_missing is_promotable window_matched below_min live_content_bound matched robust accept_warning_opt_in accept_caution_opt_in any_bound_fresh_but_failing'.split())
_PUBLIC_OBJECT_FIELDS = frozenset('oos_policy criteria dsr pbo bootstrap montecarlo bootstrap_pnl_ci_low mc_p_value oat min_trades_check scenarios latency details winner oos_metrics evidence_links replay paper testnet policy artifact_refs metrics trades snapshot'.split())
_PUBLIC_LIST_FIELDS = frozenset('points comparisons folds shortlist bound_fresh_verdicts'.split())
_SCENARIO_RECEIPT_VERDICTS = frozenset(('ROBUST', 'CAUTION', 'REJECT', 'INCONCLUSIVE'))
_PUBLIC_ENUM_FIELDS = {**_OOS_ENUMS,
    'best_verdict': _SCENARIO_RECEIPT_VERDICTS,
    'verdict': {'PASS', 'FAIL', 'INCONCLUSIVE', 'ENGINE_ERROR', 'WARNING'},
    'wfo_verdict': {'PASS', 'FAIL', 'WARNING', 'INCONCLUSIVE'},
    'status': {'PASS', 'FAIL', 'INCONCLUSIVE', 'DIAGNOSTIC', 'VALID', 'INVALID', 'skipped'},
    'criterion': {'retention-v1', 'distribution-v1'},
    'execution_mode': {'nautilus_trade_fill', 'compat_fixed_slippage', 'nautilus_l2_fill'},
    'live_direction': {'LONG', 'SHORT', 'long', 'short'},
    'replay_direction': {'LONG', 'SHORT', 'long', 'short'},
    'live_exit_reason': {'stop_loss', 'trailing_stop', 'take_profit_1', 'take_profit_2', 'context_invalidation', 'liquidation', 'end_of_data', 'END_OF_DATA', 'max_hold_time', 'exit_condition', 'tape_exhaustion', 'condition_exit', 'exit_on_exhaustion'},
    'replay_exit_reason': {'stop_loss', 'trailing_stop', 'take_profit_1', 'take_profit_2', 'context_invalidation', 'liquidation', 'end_of_data', 'END_OF_DATA', 'max_hold_time', 'exit_condition', 'tape_exhaustion', 'condition_exit', 'exit_on_exhaustion'},
}
_PUBLIC_DIGEST_FIELDS = frozenset(('sha256', 'yaml_sha256', 'base_config_id', 'promoted_config_id'))
_PUBLIC_REPLAY_FIELDS = frozenset('result_class gate_status gate_status_present validation_status historical_feed_coverage_validation_status days_missing max_ticks is_promotable total_trades companion_artifacts'.split())
_PUBLIC_GATE_FIELDS = {
    'smoke': frozenset('total_trades gate_status validation_status loaded_ok has_evaluation_evidence'.split()),
    'cribado': frozenset(('result_class', 'signals_present', 'execution_ignored', 'signal_count')),
    'replay': _PUBLIC_REPLAY_FIELDS | {'execution_mode', 'min_trades_check'},
    'oos': _PUBLIC_REPLAY_FIELDS | {'window_matched', 'oos_policy', 'oos_metrics'},
    'wfo': frozenset('max_profitable_fold_share max_fold_profit_share folds wfo_verdict accept_warning_opt_in oos_profitable_count median_decay_pct dsr'.split()),
    'sensitivity': frozenset(('criteria', 'oat', 'n_trials')),
    'scenarios': frozenset(('accept_caution_opt_in', 'bound_fresh_verdicts', 'best_verdict')),
    'latency': frozenset(('age_days', 'any_bound_fresh_but_failing')),
    'paper': frozenset('live_trade_count replay_trade_count trade_count bar_window_tolerance comparisons live_content_bound artifact_refs'.split()),
    'testnet': frozenset(('min_sessions', 'max_age_days', 'policy')),
    'approved_for_real': frozenset(('evidence_links',)),
    'approved_for_paper': frozenset(('scenarios', 'latency')),
    'optimization': frozenset('verdict shortlist shortlist_reason winner discarded_by_prefilter not_shortlisted dispatch_count base_config_id promoted_config_id'.split()),
}
_PUBLIC_CHILD_FIELDS = {
    'criteria': frozenset(('dsr', 'pbo', 'bootstrap', 'montecarlo', 'bootstrap_pnl_ci_low', 'mc_p_value')),
    'bootstrap_pnl_ci_low': frozenset(('status', 'value', 'bound', 'reason')),
    'mc_p_value': frozenset(('status', 'value', 'bound', 'reason')),
    'dsr': frozenset(('status', 'value', 'bound', 'reason')),
    'pbo': frozenset(('status', 'value', 'bound', 'reason')),
    'bootstrap': frozenset(('status', 'value', 'bound', 'reason')),
    'montecarlo': frozenset(('status', 'value', 'bound', 'reason')),
    'oat': frozenset('status reason verdict threshold robust_fraction n_neighbours n_robust n_invalid points criterion min_profitable_fraction min_median_retention profitable_fraction median_pnl p25_pnl'.split()),
    'points': frozenset('point_id parameter value offset trades pnl robust status'.split()),
    'comparisons': frozenset('index bar_diff matched live_direction replay_direction live_exit_reason replay_exit_reason'.split()),
    'policy': frozenset(('min_sessions', 'max_age_days', 'now_ms')),
    'evidence_links': frozenset(('replay', 'paper', 'testnet')),
    'replay': frozenset(('id', 'sha256', 'verdict')),
    'paper': frozenset(('id', 'sha256', 'verdict')),
    'testnet': frozenset(('id', 'sha256', 'verdict')),
    'artifact_refs': frozenset(('metrics', 'trades', 'snapshot')),
    'metrics': frozenset(('sha256',)), 'trades': frozenset(('sha256',)), 'snapshot': frozenset(('sha256',)),
    'folds': frozenset(('oos_metrics',)),
    'oos_metrics': frozenset(('total_pnl', 'total_trades', 'total_pnl_haircut')),
    'oos_policy': frozenset(('version', 'min_trades', 'min_total_pnl_haircut_exclusive')),
    'min_trades_check': frozenset(('min_trades', 'total_trades', 'below_min')),
    'winner': frozenset(('point_id', 'objective', 'yaml_sha256')),
    'scenarios': frozenset(('verdict', 'details')),
    'latency': frozenset(('verdict', 'details')),
    'details': frozenset(('reason', 'accept_caution_opt_in', 'any_bound_fresh_but_failing', 'age_days', 'best_verdict', 'bound_fresh_verdicts')),
}


def _public_details(details, gate_id, verdict):
    """Typed public projection; the original evidence remains the verification input."""
    def project(value, *, context=None):
        if not isinstance(value, Mapping):
            return {}
        result = {}
        allowed = (_PUBLIC_GATE_FIELDS.get(gate_id, frozenset()) | {'reason'}
                   if context is None else _PUBLIC_CHILD_FIELDS.get(context, frozenset()))
        for key, item in value.items():
            if key not in allowed:
                continue
            if key == 'reason':
                known_codes = {'sensitivity': {'dsr_failed', 'oat_not_robust'}, 'paper': {'trade_count_mismatch'}}
                result[key] = (item if isinstance(item, str) and item in known_codes.get(gate_id, set())
                               else _PUBLIC_REASON.get((gate_id, verdict), 'Motivo registrado no público (ver logs)'))
            elif key == 'shortlist_reason' and item == MAKER_SHORTLIST_REASON:
                result[key] = item
            elif key == 'execution_ignored' and item == 'maker':
                result[key] = item
            elif key == 'companion_artifacts':
                result[key] = {name: {'available': True, 'sha256': ref['sha256']}
                               for name, ref in item.items() if name in ('equity', 'trades') and isinstance(ref, Mapping) and isinstance(ref.get('sha256'), str) and re.fullmatch(r'[0-9a-f]{64}', ref['sha256'])} if isinstance(item, Mapping) else {}
            elif key in _PUBLIC_NUMERIC_FIELDS and type(item) in (int, float):
                try:
                    if math.isfinite(item):
                        result[key] = item
                except OverflowError:
                    pass
            elif key in _PUBLIC_BOOLEAN_FIELDS and type(item) is bool:
                result[key] = item
            elif key in _PUBLIC_ENUM_FIELDS and isinstance(item, str) and item in _PUBLIC_ENUM_FIELDS[key]:
                result[key] = item
            elif key in _PUBLIC_DIGEST_FIELDS and isinstance(item, str) and re.fullmatch(r'[0-9a-f]{64}', item):
                result[key] = item
            elif key == 'point_id' and isinstance(item, str) and re.fullmatch(r'p[0-9]{4,}', item):
                result[key] = item
            elif key == 'parameter' and _public_parameter_axis(item):
                result[key] = item
            elif key in _PUBLIC_OBJECT_FIELDS and isinstance(item, Mapping):
                result[key] = project(item, context=key)
            elif key in _PUBLIC_LIST_FIELDS and isinstance(item, (list, tuple)):
                values = []
                for entry in item:
                    if isinstance(entry, Mapping) and key in ('points', 'comparisons', 'folds'):
                        values.append(project(entry, context=key))
                    elif isinstance(entry, str) and ((key == 'shortlist' and re.fullmatch(r'p[0-9]{4,}', entry))
                            or (key == 'bound_fresh_verdicts' and entry in _SCENARIO_RECEIPT_VERDICTS)):
                        values.append(entry)
                result[key] = values
        if gate_id == 'sensitivity' and context == 'points':
            result.update(maker_metrics(value))
        return result

    result = project(details)
    if gate_id == 'static_validation' and isinstance(details.get('errors'), list):
        errors = details['errors']
        result['error_count'] = len(errors)
        codes = {f'R{n:02}' for n in range(1, 9)} | {'RA01'}
        # Canonical SemanticIssue text is "[ERROR][R01] ..."; older rows use "R01: ...".
        result['error_codes'] = sorted({code for error in errors if isinstance(error, str)
                                        for match in [re.match(r'^(?:\[[A-Z]+\])?\[(R0[1-8]|RA01)\]|^(R0[1-8]|RA01)(?=\b|:)', error)]
                                        if match for code in [match.group(1) or match.group(2)] if code in codes})
    if gate_id == 'semantic_verification' and isinstance(details.get('examples'), list):
        examples = details['examples']
        result['example_count'] = len(examples)
        result['matched_count'] = sum(1 for example in examples if isinstance(example, Mapping) and example.get('matched') is True)
    if gate_id == 'testnet' and isinstance(details.get('session_ids'), list):
        result['session_count'] = len(details['session_ids'])
    return result


def _verified_true_wfo_panel(store, campaign_id, candidate_id, candidate, details, stored_verdict):
    """Rebuild the machine's approved bindings before projecting any fold data."""
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.optimization_policy import validate_true_wfo, validate_declaration, objective
    from backend_nautilus.campaign.true_wfo import folds, verify_stage_evidence, stability, brief_initial_capital, brief_trial_economics, pre_mint_base_yaml
    from backend_nautilus.analysis.optimization_grid import build_grid_plan
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict

    try:
        params_json = candidate['params_json']
        if (candidate['owner_approval_ts_ms'] is None or not candidate['yaml_sha256']
                or compute_params_sha256(params_json) != candidate['approved_params_sha256']):
            raise ValueError('missing or stale approved bindings')
        params = json.loads(params_json)
        declaration = params['true_wfo']
        validate_true_wfo(declaration, params['optimization'])
        config = validate_declaration({**params['optimization'], 'shortlist_k': params['optimization'].get('shortlist_k', 2)})
        version = store.get_strategy_version(candidate['yaml_sha256'])
        source = version['yaml_bytes'] if version is not None else Path(candidate['yaml_path']).read_bytes()
        if hashlib.sha256(source).hexdigest() != candidate['yaml_sha256']:
            raise ValueError('minted YAML mismatch')
        grid_source = pre_mint_base_yaml(store, campaign_id, candidate_id, source, candidate['yaml_sha256'])
        plan, _ = build_grid_plan(grid_source, config['parameters'], config['max_points'], load_strategy=parse_strategy_dict)
        campaign = store.get_campaign_full(campaign_id)
        specs = folds(campaign['is_from'], campaign['is_to'], purge_days=declaration['purge_days'],
                      embargo_days=declaration['embargo_days'])
        expected = {'campaign_id': campaign_id, 'candidate_id': candidate_id,
                    'yaml_sha256': candidate['yaml_sha256'], 'plan_sha256': plan['plan_sha256'],
                    'base_yaml_sha256': hashlib.sha256(grid_source).hexdigest(),
                    'declaration_sha256': compute_params_sha256(json.dumps(declaration)),
                    'grid_points': plan['points'], 'shortlist_k': config['shortlist_k'],
                    'shortlist_policy': config.get('shortlist_policy', 'cribado-rank-v2'),
                    'min_trades': config['min_trades'],
                    'economics': brief_trial_economics(json.loads(campaign['brief_json'])),
                    'fold_windows': [{'train_window': [s.is_from, s.is_to],
                                      'forward_window': [s.oos_from, s.oos_to]} for s in specs]}
        evidence = details['true_wfo_evidence']
        if any(type(fold['holding_bound_days']) is not int or fold['holding_bound_days'] != declaration['holding_bound_days'] for fold in evidence['folds']):
            raise ValueError('holding bound mismatch')
        verified_bytes = {}
        def read_bytes(path):
            if path not in verified_bytes:
                verified_bytes[path] = Path(path).read_bytes()
            return verified_bytes[path]
        ok, verdict, reason = verify_stage_evidence(evidence, expected=expected, read_bytes=read_bytes,
                                                    initial_capital=brief_initial_capital(json.loads(campaign['brief_json'])))
        if not ok or verdict != stored_verdict:
            raise ValueError(reason or 'recorded verdict mismatch')

        projected = []
        winners = []
        points_by_id = {point['point_id']: point for point in plan['points']}
        axes = list(config['parameters'])
        trials = set()
        for index, fold in enumerate(evidence['folds']):
            trials.update(fold['selection_identities'])
            winner = fold['selection']['winner'] if fold['selection'] else None
            item = {'train_window': fold['train_window'], 'forward_window': fold['forward_window'],
                    'selected_point_id': winner['point_id'] if winner else None,
                    'train_objective': winner['objective'] if winner else None,
                    'train_selection_verdict': fold['selection']['verdict'] if fold['selection'] else None,
                    'train': {}, 'forward': {}}
            if fold.get('shortlist_reason') == MAKER_SHORTLIST_REASON:
                item['shortlist_reason'] = MAKER_SHORTLIST_REASON
            if winner:
                point = points_by_id[winner['point_id']]
                winners.append(dict(zip(axes, point['offsets'])))
                for model, run in (('native', fold['train'][winner['point_id']]),
                                   ('legacy', fold.get('legacy_train'))):
                    if run is None:
                        continue
                    metrics = json.loads(verified_bytes[run['metrics']['path']])
                    trades, pnl = metrics.get('total_trades'), metrics.get('total_pnl_haircut')
                    item['train'][model] = {
                        'trades': trades if type(trades) is int and trades >= 0 else None,
                        'pnl_haircut': pnl if type(pnl) in (int, float) and math.isfinite(pnl) else None,
                        'objective': objective(metrics, config['min_trades']),
                        **maker_metrics(metrics),
                    }
                stopped = evidence.get('partial') is True and evidence['stopped_at']['fold'] == index
                for model in (() if stopped else ('native', 'legacy')):
                    run = fold['forward_' + model]
                    sample = run['sample']
                    metrics = json.loads(verified_bytes[run['metrics']['path']])
                    train, forward = sample['train_pct'], sample['forward_pct']
                    pnl = metrics.get('total_pnl_haircut')
                    item['forward'][model] = {'pnl': pnl if type(pnl) in (int, float) and math.isfinite(pnl) else None,
                        'pnl_pct': forward, 'decay': (forward - train) / abs(train) if train > 0 else None,
                        **maker_metrics(metrics)}
            projected.append(item)
        bounds = {axis: (-spec['n_steps'], spec['n_steps']) for axis, spec in config['parameters'].items()}
        diagnostic = stability(winners, bounds) if len(winners) == 3 else None
        result = {'rule': 'true-wfo-v1', 'folds': projected, 'aggregates': dict(evidence.get('aggregates', {})),
                  'verdict': verdict, 'parameter_stability': diagnostic, 'selection_trials': len(trials),
                  'dsr': evidence.get('dsr')}
        if evidence.get('partial') is True:
            result.update(partial=True, stopped_at=evidence['stopped_at'], reason=evidence['reason'])
        return result
    except Exception as exc:
        # The machine treats any binding or verifier failure as a technical error.
        raise ReportIntegrityError('invalid true WFO evidence or bindings') from exc


def build_candidate_status_report(
    store: CampaignStore, *, campaign_id: str, candidate_id: str, now_ms: Optional[int] = None
) -> CandidateStatusReport:
    """Construye el reporte de estado fail-closed de un candidato.

    Guards de identidad (G1/G2) primero -- razonar sobre stages de un
    candidato fantasma no tiene sentido, mismo orden que el resto del
    paquete. Luego, para cada `gate_id` conocido (`_STAGE_ORDER`):

    - Sin fila en `campaign_gate_results` para ese `gate_id` -> `StagePanel
      (present=False, ...)`, NUNCA inventado ni defaulteado (spec, "A stage
      with no row is REPORTED AS ABSENT and skipped").
    - Con fila(s): se usa la MAS RECIENTE (mayor `id`, tabla append-only --
      reintentos posteriores a un `ENGINE_ERROR`/`INCONCLUSIVE` dejan las
      filas anteriores intactas, ver `campaign-oos-onelook`/design.md D-3).
      Si el veredicto almacenado no es `ENGINE_ERROR`, se re-deriva vía
      `_recompute_verdict`; una discrepancia rehusa el reporte ENTERO con
      `ReportIntegrityError` (nunca renderiza un panel inconsistente).

    Backstop estructural final (design.md D-3): si el `current_state`
    persistido del candidato es gate-owned pero ninguna fila de
    `campaign_transitions` hacia el trae un `gate_result_id` linkeado,
    tambien se rehusa -- un estado gate-owned sin evidencia trazable nunca
    debe poder existir."""
    candidate_row = _guard_identity_read_only(store, campaign_id, candidate_id)
    current_state = candidate_row["state"]

    gate_rows = store.list_gate_results(candidate_id)
    rows_by_id: dict[int, Any] = {row["id"]: row for row in gate_rows}
    transition_rows = store.list_transitions(candidate_id)
    # Linked MC decisions must agree with the transition even if a stored
    # verdict was edited to ENGINE_ERROR to bypass re-derivation.
    for gate_row in gate_rows:
        if gate_row['gate_id'] == 'monte_carlo':
            for transition in transition_rows:
                if transition['gate_result_id'] == gate_row['id']:
                    expected = ('FAIL' if transition['to_state'] == 'CANDIDATE_REJECTED' else
                                'PASS' if transition['to_state'] == GATE_TARGETS['monte_carlo'] else None)
                    if expected is None or gate_row['verdict'] != expected:
                        raise ReportIntegrityError('Monte Carlo verdict disagrees with linked transition')
    # Check every linked dual row, not only the latest row selected for display.
    for gate_row in gate_rows:
        if gate_row['gate_id'] not in ('replay', 'wfo', 'true_wfo'):
            continue
        dual_details = _parse_details_json(candidate_id=candidate_id, gate_id=gate_row['gate_id'],
                                           details_json=gate_row['details_json'])
        if gate_row['gate_id'] != 'true_wfo' and dual_details.get('exit_models') is None:
            continue
        for transition in transition_rows:
            if transition['gate_result_id'] != gate_row['id']:
                continue
            expected = ('FAIL' if transition['to_state'] == 'CANDIDATE_REJECTED' else
                        'PASS' if transition['to_state'] == GATE_TARGETS[gate_row['gate_id']] else None)
            if expected is None or gate_row['verdict'] != expected:
                raise ReportIntegrityError('dual verdict disagrees with linked transition')

    linked_gate_result_ids: set[int] = {
        row["gate_result_id"]
        for row in transition_rows
        if row["gate_result_id"] is not None
    }

    latest_by_gate_id: dict[str, Any] = {}
    for row in gate_rows:
        gate_id = row["gate_id"]
        previous = latest_by_gate_id.get(gate_id)
        if previous is None or row["id"] > previous["id"]:
            latest_by_gate_id[gate_id] = row

    stages: list[StagePanel] = []
    stage_order = (("optimization",) + _STAGE_ORDER if "optimization" in latest_by_gate_id else _STAGE_ORDER)
    for gate_id in stage_order:
        row = latest_by_gate_id.get(gate_id)
        if row is None:
            stages.append(
                StagePanel(
                    gate_id=gate_id,
                    present=False,
                    verdict=None,
                    gate_result_id=None,
                    artifact_path=None,
                    artifact_sha256=None,
                    produced_at_ms=None,
                    linked_to_transition=False,
                    details=None,
                    integrity_checked=False,
                )
            )
            continue

        stored_verdict = row["verdict"]
        details = _parse_details_json(
            candidate_id=candidate_id, gate_id=gate_id, details_json=row["details_json"]
        )
        # Defensa en profundidad (Finding A, judgment day round 2 de fix --
        # BLOCKER): sin importar que gate_id escribio la fila, `details`
        # nunca puede contener la ventana OOS reservada -- ver
        # `_reject_reserved_window_leak`.
        _reject_reserved_window_leak(candidate_id=candidate_id, gate_id=gate_id, details=details)
        if stored_verdict == Verdict.PASS.value and gate_id in {"paper", "testnet"}:
            _verify_artifact_hash(candidate_id=candidate_id, gate_id=gate_id, row=row)
        if stored_verdict == Verdict.PASS.value and gate_id == "paper":
            refs = details.get("artifact_refs")
            if not isinstance(refs, Mapping):
                raise ReportIntegrityError("paper artifact refs are malformed")
            _verify_artifact_refs(candidate_id=candidate_id, gate_id=gate_id, refs=refs,
                                  required=("metrics", "trades", "snapshot"))
            provenance = details.get("snapshot_provenance")
            try:
                metrics = json.loads(Path(refs["metrics"]["path"]).read_text(encoding="utf-8"))
                snapshot = json.loads(Path(refs["snapshot"]["path"]).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError, KeyError) as exc:
                raise ReportIntegrityError("paper metrics or snapshot is unreadable") from exc
            expected = {"campaign_id": campaign_id, "candidate_id": candidate_id,
                        "strategy_yaml_sha256": candidate_row["yaml_sha256"]}
            if (not isinstance(provenance, Mapping) or not isinstance(metrics, Mapping)
                    or not isinstance(snapshot, Mapping)
                    or any(provenance.get(key) != value for key, value in expected.items())
                    or metrics.get("strategy") != provenance.get("strategy")
                    or any(snapshot.get(key) != provenance.get(key) for key in (
                        "campaign_id", "candidate_id", "strategy", "strategy_yaml_sha256"))):
                raise ReportIntegrityError("paper snapshot provenance disagrees")
        if stored_verdict == Verdict.PASS.value and gate_id == "testnet":
            _verify_testnet_snapshots(
                campaign_id=campaign_id, candidate_id=candidate_id,
                minted_yaml_sha256=candidate_row["yaml_sha256"], details=details,
            )
        if stored_verdict == Verdict.PASS.value and gate_id == "approved_for_real":
            _verify_approval_links(
                candidate_id=candidate_id, details=details, rows_by_id=rows_by_id
            )
        if gate_id == "smoke":
            # Finding D: dominio provable de SmokeGate, chequeo distinto e
            # incondicional del recompute generico de abajo (smoke nunca es
            # recomputable por diseno, pero SI es domain-checkable).
            _check_smoke_verdict_domain(candidate_id=candidate_id, stored_verdict=stored_verdict)

        if (gate_id in ('replay', 'wfo') and details.get('dual_verdict_rule') == 'severity-v1'
                and isinstance(details.get('exit_models'), Mapping)):
            from backend_nautilus.campaign.stage_runs import verify_dual_pair
            models = details['exit_models']
            try:
                verify_dual_pair(gate_id, dict(models))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                if stored_verdict != Verdict.ENGINE_ERROR.value:
                    raise ReportIntegrityError('invalid dual model evidence')
            else:
                _verify_versioned_model_verdicts(gate_id, models, candidate_id=candidate_id)

        integrity_checked = False
        true_wfo_public = None
        if gate_id == 'true_wfo' and (stored_verdict in (Verdict.PASS.value, Verdict.FAIL.value)
                                      or stored_verdict == Verdict.INCONCLUSIVE.value and 'true_wfo_evidence' in details):
            if row['artifact_path'] is not None or row['artifact_sha256'] is not None:
                try:
                    artifact = json.loads(_verify_artifact_hash(candidate_id=candidate_id, gate_id=gate_id, row=row))
                    if (json.dumps(artifact, sort_keys=True, allow_nan=False) !=
                            json.dumps(details.get('true_wfo_evidence'), sort_keys=True, allow_nan=False)):
                        raise ValueError('stage artifact differs from recorded evidence')
                except (ValueError, TypeError, UnicodeError) as exc:
                    raise ReportIntegrityError('invalid true WFO stage artifact') from exc
            from backend_nautilus.campaign.contracts import GateResult
            from backend_nautilus.campaign.machine import verify_true_wfo_gate
            try:
                verify_true_wfo_gate(store, GateResult(gate_id=gate_id, campaign_id=campaign_id,
                    candidate_id=candidate_id, verdict=Verdict(stored_verdict), artifact_path=row['artifact_path'],
                    artifact_sha256=row['artifact_sha256'], details=details, produced_at_ms=row['produced_at_ms']))
            except Exception as exc:
                raise ReportIntegrityError('invalid true WFO dispatch evidence') from exc
            true_wfo_public = _verified_true_wfo_panel(store, campaign_id, candidate_id, candidate_row,
                                                       details, stored_verdict)
            integrity_checked = True
        mc_public = None
        if gate_id == 'monte_carlo' and stored_verdict != Verdict.ENGINE_ERROR.value:
            from backend_nautilus.campaign.monte_carlo import evaluate_candidate, input_snapshot, _hash
            from backend_nautilus.analysis.stats.mc_engine import np
            try:
                evidence = details['monte_carlo_evidence']
                versions = {result['config']['numpy_version']
                            for model in evidence['models'].values()
                            for result in (model['stats'], model['iid_comparison'])
                            if 'config' in result}
                if any(not isinstance(version, str) or not version for version in versions) or len(versions) > 1:
                    raise ValueError('invalid NumPy version evidence')
                old_version = next(iter(versions), None)
                skipped = old_version is not None and old_version != np.__version__
                if skipped:
                    snapshot = details['monte_carlo_snapshot']
                    if (snapshot != input_snapshot(store, campaign_id, candidate_id, evidence)
                            or row['artifact_sha256'] != _hash({'evidence': evidence, 'snapshot': snapshot})):
                        raise ValueError('Monte Carlo snapshot disagrees')
                    derived = evidence
                else:
                    derived = evaluate_candidate(store, campaign_id, candidate_id)
                if (derived.get('rule') != 'mc-v1' or derived.get('verdict') == 'ENGINE_ERROR'
                        or derived != evidence or derived.get('verdict') != stored_verdict):
                    raise ValueError('Monte Carlo evidence disagrees')
                config = derived['config']
                models = {}
                for name in ('native', 'legacy'):
                    model = derived['models'][name]
                    stats = model['stats']
                    iid = model['iid_comparison']
                    fields = ('status', 'reason', 'trade_count', 'drawdown_pct', 'profit', 'ruin_probability', 'losing_streak', 'expectancy')
                    public_stats = {key: stats[key] for key in fields if key in stats}
                    if (model['verdict'] == 'INCONCLUSIVE' and 'reason' not in public_stats
                            and stats.get('trade_count', 0) < config['policy']['min_trades']):
                        public_stats['reason'] = 'trade count below minimum'
                    models[name] = {
                        'verdict': model['verdict'],
                        'stats': public_stats,
                        'iid_comparison': {'method': 'iid', 'diagnostic_only': True,
                                           **{key: iid[key] for key in fields if key in iid}},
                        'funding_stress': model['funding_stress'],
                        'unexplained_pnl_residual': model['unexplained_pnl_residual'],
                        **maker_metrics(model),
                    }
                mc_public = {'rule': derived['rule'], 'trade_order': derived['trade_order'],
                             'config_sha256': derived['config_sha256'], 'seed': config['seed'],
                             'n_sims': config['n_sims'], 'method': config['method'],
                             'block_length': config['block_length'],
                             'block_policy': 'fixed-trades-uncalibrated-heuristic',
                             'dropout': config['dropout'], 'policy': config['policy'], 'models': models}
                if skipped:
                    mc_public['rederivation'] = f'skipped (numpy {old_version} → {np.__version__})'
                integrity_checked = not skipped
            except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
                raise ReportIntegrityError('invalid Monte Carlo evidence') from exc
        if (gate_id in ('replay', 'wfo') and details.get('dual_verdict_rule') == 'severity-v1'
                and details.get('exit_models') is not None):
            recomputed = _recompute_verdict(gate_id, details, candidate_id=candidate_id)
            if recomputed.value != stored_verdict:
                raise ReportIntegrityError('dual verdict disagrees with model evidence')
            integrity_checked = True
        if gate_id == "optimization" and stored_verdict in (Verdict.PASS.value, Verdict.FAIL.value):
            from backend_nautilus.campaign.library import get_config_candidate_link, get_strategy_config, list_optimization_promotions
            from backend_nautilus.campaign.optimization_policy import verify_optimization_artifact
            from backend_nautilus.approval.optimization_checkpoint import _load_strategy, _dispatches, plan_digest
            try:
                # JD-A-116: verify exactly the bytes whose hash was checked.
                raw_artifact = _verify_artifact_hash(candidate_id=candidate_id, gate_id=gate_id, row=row)
                artifact = json.loads(raw_artifact)
                config = get_strategy_config(store, details['base_config_id'])
                version = store.get_strategy_version(config['version_id'])
                params = json.loads(candidate_row['params_json'])
                window = tuple(store.get_in_sample_window(campaign_id))
                verdict, summary, reason = verify_optimization_artifact(row['artifact_path'], version['yaml_bytes'], params['optimization'], _load_strategy, window, details['replay_identity'], artifact_bytes=raw_artifact)
                legacy_dispatches = not any(d.get('identity_version') == 2 for d in details['dispatches'])
                dispatches = _dispatches(artifact, window, legacy=legacy_dispatches)
                recorded_dispatches = details['dispatches']
                if not legacy_dispatches:
                    from backend_nautilus.campaign.search_cost import execution_config_from_metrics
                    recorded_dispatches = [
                        {**d, 'execution_config': execution_config_from_metrics(d['execution_config'])}
                        if d.get('identity_version') == 2 else d for d in recorded_dispatches]
                if (reason is not None or verdict.value != stored_verdict or details['verdict'] != stored_verdict
                        or details['summary'] != summary or recorded_dispatches != dispatches
                        or details['plan_sha256'] != artifact['plan_sha256']
                        or details['plan_digest'] not in (plan_digest(artifact['plan_sha256'], window, details['replay_identity']),
                                                          plan_digest(artifact['plan_sha256'], window, details['replay_identity'],
                                                                      details.get('approved_params_sha256')))
                        or details['winner_yaml_sha256'] != (summary.get('winner') or {}).get('yaml_sha256')):
                    raise ValueError('optimization evidence disagrees')
                promotions = list_optimization_promotions(store, candidate_id)
                promoted = details['base_config_id']
                if stored_verdict == Verdict.PASS.value:
                    # JD-A-115: a non-base winner must have been installed: audited promotion
                    # base -> winner and the candidate currently linked to the winner config.
                    # The installed config is DERIVED from the verified winner, never taken
                    # from the stored details (JD-A-115).
                    from backend_nautilus.campaign.library import _config_id
                    base_row = store._get_strategy_config(details['base_config_id'])
                    verified_winner = summary.get('winner') or {}
                    base_is_winner = verified_winner.get('yaml_sha256') == config['version_id']
                    promoted = (details['base_config_id'] if base_is_winner
                                else _config_id(verified_winner['yaml_sha256'], base_row['brief_json']))
                    if details.get('winner_config_id') != promoted:
                        raise ValueError('stored winner configuration disagrees with the verified winner')
                    if not base_is_winner and get_strategy_config(store, promoted)['version_id'] != verified_winner['yaml_sha256']:
                        raise ValueError('installed winner version disagrees with the verified winner')
                    if promoted != details['base_config_id']:
                        if not any(p['previous_config_id'] == details['base_config_id'] and p['config_id'] == promoted
                                   for p in promotions):
                            raise ValueError('optimization winner was never promoted')
                        if get_config_candidate_link(store, promoted, candidate_id) is None:
                            raise ValueError('candidate is not linked to the optimization winner')
                details = {'verdict': verdict.value, 'shortlist': summary['shortlist'], 'winner': summary['winner'],
                           **({'shortlist_reason': summary['shortlist_reason']} if 'shortlist_reason' in summary else {}),
                           'discarded_by_prefilter': sum(p['cribado']['kept'] is False and p['point_id'] not in summary['shortlist'] for p in artifact['points']),
                           'not_shortlisted': sum(p['cribado']['kept'] is True and p['point_id'] not in summary['shortlist'] for p in artifact['points']),
                           'dispatch_count': len(dispatches), 'base_config_id': details['base_config_id'], 'promoted_config_id': promoted}
                integrity_checked = True
            except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
                raise ReportIntegrityError('invalid optimization evidence') from exc
        replay_maker = {}
        if stored_verdict != Verdict.ENGINE_ERROR.value and gate_id == "replay":
            try:
                raw = _verify_artifact_hash(candidate_id=candidate_id, gate_id=gate_id, row=row)
                try:
                    payload = json.loads(raw)
                    if not isinstance(payload, Mapping):
                        raise ValueError('invalid replay artifact')
                    assert_content_bound(artifact_path=row['artifact_path'], stored_hash=payload.get('strategy_yaml_sha256'), expected_yaml_sha256=candidate_row['yaml_sha256'])
                    if diagnostics := maker_metrics(payload):
                        replay_maker['native'] = diagnostics
                    models = details.get('exit_models')
                    versioned = details.get('dual_verdict_rule') == 'severity-v1' and isinstance(models, Mapping)
                    native_details = models.get('native', {}) if versioned else details
                    if native_details.get('verdict') != 'ENGINE_ERROR' and native_details.get('result_class') != payload.get('result_class'):
                        raise ValueError('replay classification differs')
                    for key in ('execution_mode', 'total_trades', 'validation_status', 'is_promotable', 'gate_status'):
                        if key in native_details and native_details[key] != payload.get(key):
                            raise ValueError('replay evidence differs')
                    verdict, _ = _replay_verdict(payload)
                    minimum = native_details.get('min_trades_check')
                    if isinstance(minimum, Mapping):
                        count, threshold = payload.get('total_trades'), minimum.get('min_trades')
                        if (not _is_integer_count(count) or not _is_integer_count(threshold) or threshold <= 0
                                or type(minimum.get('total_trades')) is not int or minimum.get('total_trades') != count
                                or minimum.get('below_min') is not (count < threshold)):
                            raise ValueError('minimum trades differs')
                        if verdict is Verdict.PASS and count < threshold:
                            verdict = Verdict.FAIL
                    models = details.get('exit_models')
                    table = store._conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_stage_runs'").fetchone()
                    seal = None
                    if table:
                        seal = store._conn.execute(
                            "SELECT evidence_ref FROM campaign_stage_runs WHERE candidate_id=? AND stage='replay' AND status='COMPLETE' AND evidence_ref LIKE ?",
                            (candidate_id, f'dual-replay-v1:{row["id"]}:%'),
                        ).fetchone()
                    if seal:
                        from backend_nautilus.campaign.stage_runs import dual_replay_evidence_ref
                        if models is None or seal['evidence_ref'] != dual_replay_evidence_ref(row['id'], models):
                            raise ValueError('dual replay receipt seal differs')
                    elif models is not None and (not versioned or stored_verdict == Verdict.PASS.value):
                        raise ValueError('dual replay receipt lacks independent seal')
                    if models is not None:
                        if not isinstance(models, Mapping) or set(models) != {'native', 'legacy'}:
                            raise ValueError('invalid dual replay evidence')
                        native, legacy = models['native'], models['legacy']
                        if (not isinstance(native, Mapping) or not isinstance(legacy, Mapping)
                                or native.get('artifact_path') != row['artifact_path']
                                or native.get('artifact_sha256') != row['artifact_sha256']
                                or payload.get('exit_model') != 'native_bracket'):
                            raise ValueError('native replay identity differs')
                        legacy_path = legacy['artifact_path']
                        legacy_raw = Path(legacy_path).read_bytes()
                        refs = legacy.get('companion_artifacts', {})
                        binding = legacy.get('companion_binding', {})
                        if (not isinstance(refs, Mapping) or not isinstance(binding, Mapping)
                                or binding.get('metrics_sha256') != legacy.get('artifact_sha256')
                                or binding.get('candidate_id') != candidate_id
                                or binding.get('gate_id') != 'replay'
                                or binding.get('digests') != {name: ref['sha256'] for name, ref in refs.items()}):
                            raise ValueError('legacy companion binding differs')
                        for ref in refs.values():
                            if hashlib.sha256(Path(ref['path']).read_bytes()).hexdigest() != ref['sha256']:
                                raise ValueError('legacy companion digest differs')
                        if hashlib.sha256(legacy_raw).hexdigest() != legacy['artifact_sha256']:
                            raise ValueError('legacy replay digest differs')
                        other = json.loads(legacy_raw)
                        if (not isinstance(other, Mapping) or other.get('exit_model') != 'bar_close_heuristic'
                                or other.get('strategy') != payload.get('strategy')
                                or other.get('date_from') != payload.get('date_from')
                                or other.get('date_to') != payload.get('date_to')
                                or legacy_path == row['artifact_path']):
                            raise ValueError('legacy replay identity differs')
                        assert_content_bound(artifact_path=legacy_path, stored_hash=other.get('strategy_yaml_sha256'), expected_yaml_sha256=candidate_row['yaml_sha256'])
                        if diagnostics := maker_metrics(other):
                            replay_maker['legacy'] = diagnostics
                        if versioned and legacy.get('verdict') != 'ENGINE_ERROR':
                            for key in ('result_class', 'execution_mode', 'total_trades', 'validation_status', 'is_promotable', 'gate_status'):
                                if key in legacy and legacy[key] != other.get(key):
                                    raise ValueError('legacy replay evidence differs')
                        legacy_verdict, _ = _replay_verdict(other)
                        legacy_minimum = legacy.get('min_trades_check')
                        if (versioned and isinstance(minimum, Mapping) and isinstance(legacy_minimum, Mapping)
                                and minimum.get('min_trades') != legacy_minimum.get('min_trades')):
                            raise ValueError('minimum thresholds differ')
                        if isinstance(legacy_minimum if versioned else minimum, Mapping):
                            count = other.get('total_trades')
                            threshold = (legacy_minimum if versioned else minimum).get('min_trades')
                            if (not _is_integer_count(count) or not _is_integer_count(threshold) or threshold <= 0
                                    or not isinstance(legacy_minimum, Mapping)
                                    or legacy_minimum.get('min_trades') != threshold
                                    or type(legacy_minimum.get('total_trades')) is not int
                                    or legacy_minimum.get('total_trades') != count
                                    or legacy_minimum.get('below_min') is not (count < threshold)):
                                raise ValueError('legacy minimum trades differs')
                            if count < threshold and legacy_verdict is Verdict.PASS:
                                legacy_verdict = Verdict.FAIL
                        if stored_verdict == Verdict.PASS.value and (legacy_verdict is not Verdict.PASS or legacy.get('verdict') != 'PASS'):
                            raise ValueError('legacy replay verdict differs')
                    # Only a PASS grants anything. The classifier reads this checkout's
                    # fidelity status, so historical non-PASS verdicts recorded under an
                    # earlier policy stay as stored; an unsupported PASS is refused.
                    if stored_verdict == Verdict.PASS.value and verdict is not Verdict.PASS:
                        raise ValueError('replay verdict differs')
                except (ValueError, TypeError, UnicodeError, ContentMismatchError, OSError, KeyError) as exc:
                    raise ReportIntegrityError('replay artifact evidence disagrees') from exc
            except ReportIntegrityError as exc:
                exc.public_gate_id = gate_id
                raise
        if stored_verdict != Verdict.ENGINE_ERROR.value and gate_id == 'oos':
            try:
                raw_params = candidate_row['params_json']
                params = json.loads(raw_params) if raw_params else {}
                declared = isinstance(params, dict) and 'campaign_oos_policy' in params
                if declared or 'oos_policy' in details:
                    from backend_nautilus.campaign.oos_policy import resolve_policy
                    policy = resolve_policy(store, campaign_id, candidate_id)
                    if policy is None or dict(details['oos_policy']) != policy:
                        raise ValueError('oos approval policy differs')
                    artifact = json.loads(_verify_artifact_hash(candidate_id=candidate_id, gate_id=gate_id, row=row))
                    assert_content_bound(artifact_path=row['artifact_path'], stored_hash=artifact.get('strategy_yaml_sha256'), expected_yaml_sha256=candidate_row['yaml_sha256'])
                    receipt_metrics = details['oos_metrics']
                    for key in ('total_trades', 'total_pnl_haircut'):
                        observed, recorded = artifact.get(key), receipt_metrics.get(key)
                        if type(observed) is not type(recorded) or observed != recorded:
                            raise ValueError('oos metrics differ')
                    evidence = _replay_evidence(artifact)
                    if any(details.get(key) != value for key, value in evidence.items()):
                        raise ValueError('oos classification differs')
                    from backend_nautilus.campaign.oos_policy import floor_verdict
                    derived, _ = _replay_verdict(evidence)
                    if derived is Verdict.PASS:
                        derived, _ = floor_verdict(policy, artifact)
                    if derived.value != stored_verdict:
                        raise ValueError('oos artifact verdict differs')
            except (ValueError, TypeError, KeyError, OSError, ContentMismatchError) as exc:
                raise ReportIntegrityError('oos policy evidence disagrees') from exc
        if stored_verdict != Verdict.ENGINE_ERROR.value and gate_id in {"smoke", "cribado"}:
            try:
                _verify_activity_artifact(candidate_id=candidate_id, gate_id=gate_id, row=row, details=details, minted_yaml_sha256=candidate_row["yaml_sha256"])
            except ReportIntegrityError as exc:
                exc.public_gate_id = gate_id
                raise
        if gate_id == "paper" and stored_verdict == Verdict.INCONCLUSIVE.value:
            reason = details.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                raise ReportIntegrityError("paper inconclusive reason is malformed")
            # A reason alone cannot independently re-derive the verdict.
        elif (stored_verdict != Verdict.ENGINE_ERROR.value and gate_id not in ("optimization", "true_wfo", "monte_carlo")
              and not (gate_id == "replay" and stored_verdict != Verdict.PASS.value
                       and details.get('dual_verdict_rule') != 'severity-v1')):
            # Historical non-PASS replay decisions are not reclassified by today's gate.
            recomputed = _recompute_verdict(gate_id, details, candidate_id=candidate_id)
            if recomputed is not None:
                integrity_checked = True
                if recomputed.value != stored_verdict:
                    exc = ReportIntegrityError(
                        f"candidate_id={candidate_id!r} gate_id={gate_id!r}: el "
                        f"veredicto re-derivado desde la evidencia persistida "
                        f"({recomputed.value!r}) no coincide con el veredicto "
                        f"almacenado ({stored_verdict!r}) -- rehusado, este "
                        f"reporte nunca renderiza un panel inconsistente"
                    )
                    exc.public_gate_id = gate_id
                    raise exc

        mc_stress = None
        if gate_id == "sensitivity" and stored_verdict != Verdict.ENGINE_ERROR.value and (row["artifact_path"] or row["artifact_sha256"]):
            data = _verify_artifact_hash(candidate_id=candidate_id, gate_id=gate_id, row=row)
            try:
                payload = json.loads(data)
                if not isinstance(payload, Mapping):
                    raise ValueError("not an object")
                assert_content_bound(artifact_path=row["artifact_path"], stored_hash=payload.get("strategy_yaml_sha256"), expected_yaml_sha256=candidate_row["yaml_sha256"])
                montecarlo = payload.get("montecarlo")
                stress = montecarlo.get("stress_paths") if isinstance(montecarlo, Mapping) else None
                if isinstance(stress, Mapping):
                    # Only known numeric fields cross the general report boundary.
                    keys = ("n_sims", "risk_of_ruin", "drawdown_p50", "drawdown_p80", "drawdown_p90", "drawdown_p95", "final_profit_p10", "final_profit_p50", "final_profit_p90")
                    mc_stress = {key: stress[key] for key in keys if isinstance(stress.get(key), (int, float)) and not isinstance(stress[key], bool) and math.isfinite(stress[key])}
            except (ValueError, UnicodeError, ContentMismatchError) as exc:
                raise ReportIntegrityError("invalid sensitivity artifact or candidate binding") from exc

        if gate_id == "sensitivity" and "oat" in details and isinstance(details["oat"], Mapping) \
                and dict(details["oat"]) == OAT_SKIPPED_DSR:
            details = {**details, "oat": dict(OAT_SKIPPED_DSR)}
        elif gate_id == "sensitivity" and "oat" in details:
            oat = details["oat"]
            if not isinstance(oat, Mapping) or not isinstance(oat.get("points"), (list, tuple)):
                raise ReportIntegrityError("malformed OAT summary")
            if not all(isinstance(point, Mapping) for point in oat["points"]):
                raise ReportIntegrityError("malformed OAT points")

        public_details = (true_wfo_public if true_wfo_public is not None else
                          {'monte_carlo': mc_public} if mc_public is not None else
                          _public_details(details, gate_id, stored_verdict))
        if replay_maker:
            public_details['maker_by_exit_model'] = replay_maker
        stages.append(
            StagePanel(
                gate_id=gate_id,
                present=True,
                verdict=stored_verdict,
                gate_result_id=row["id"],
                artifact_path=None,
                artifact_sha256=row["artifact_sha256"] if isinstance(row["artifact_sha256"], str) and re.fullmatch(r"[0-9a-f]{64}", row["artifact_sha256"]) else None,
                produced_at_ms=row["produced_at_ms"],
                linked_to_transition=row["id"] in linked_gate_result_ids,
                details=public_details,
                integrity_checked=integrity_checked,
                mc_stress=mc_stress,
            )
        )

    if current_state in _GATE_OWNED_STATES:
        has_linked_transition = any(
            transition_row["to_state"] == current_state
            and transition_row["gate_result_id"] is not None
            for transition_row in transition_rows
        )
        if not has_linked_transition:
            raise ReportIntegrityError(
                f"candidate_id={candidate_id!r}: current_state="
                f"{current_state!r} es un estado gate-owned pero ninguna "
                f"fila de campaign_transitions hacia el trae un "
                f"gate_result_id linkeado -- rehusado, un estado gate-owned "
                f"nunca se renderiza sin evidencia trazable"
            )

    wfo_policy, observability = _dossier_context(store, campaign_id, now_ms)
    return CandidateStatusReport(
        wfo_policy=wfo_policy,
        observability=observability,
        campaign_id=campaign_id,
        candidate_id=candidate_id,
        current_state=current_state,
        stages=tuple(stages),
    )


def build_run_report(
    store: CampaignStore, *, campaign_id: str, candidate_id: str, now_ms: Optional[int] = None
) -> RunReport:
    """Construye el reporte de un run autoria-hasta-backtest (design.md D-7,
    ultimo parrafo): campaign_id + la ventana in-sample congelada, EL ESTADO
    (nunca las fechas, Finding A) de la ventana OOS reservada, metricas IS
    (del ultimo `SMOKE_PASSED`/evidencia `smoke` persistida -- `None` si el
    candidato aun no corrio ese gate, nunca inventado; una fila `smoke`
    forjada fuera del dominio `PASS`/`ENGINE_ERROR` se rehusa, Finding D), el
    contador de cash-risk-skips (siempre `not_modeled`, ver constante de
    modulo), parametros inferidos + estado de aprobacion del owner, y el
    hash del YAML minteado (`None` pre-`MINTED`)."""
    candidate_row = _guard_identity_read_only(store, campaign_id, candidate_id)
    campaign_row = store.get_campaign_full(campaign_id)
    if campaign_row is None:
        # Inalcanzable en la practica (el guard de arriba ya probo que
        # campaign_id existe momentos antes) -- pero este modulo no repite
        # ninguna asuncion sin chequearla: una carrera teorica de borrado
        # entre ambas lecturas se rehusa igual, nunca con un KeyError crudo.
        raise CampaignNotFound(f"campaign_id={campaign_id!r} no existe")

    revealed, consumed = store.get_oos_status(campaign_id)
    oos_status = _oos_status_literal(revealed, consumed)

    gate_rows = store.list_gate_results(candidate_id)
    if any(row['gate_id'] == 'true_wfo' for row in gate_rows):
        build_candidate_status_report(store, campaign_id=campaign_id, candidate_id=candidate_id)
    latest_smoke_row = None
    for row in gate_rows:
        if row["gate_id"] != "smoke":
            continue
        if latest_smoke_row is None or row["id"] > latest_smoke_row["id"]:
            latest_smoke_row = row

    latest_activity = {}
    for row in gate_rows:
        if row["gate_id"] in {"smoke", "cribado"}:
            latest_activity[row["gate_id"]] = row
    for gate_id, row in latest_activity.items():
        if row["verdict"] != Verdict.ENGINE_ERROR.value:
            details = _parse_details_json(candidate_id=candidate_id, gate_id=gate_id, details_json=row["details_json"])
            _verify_activity_artifact(candidate_id=candidate_id, gate_id=gate_id, row=row, details=details, minted_yaml_sha256=candidate_row["yaml_sha256"])

    in_sample_metrics: Optional[Mapping[str, Any]] = None
    if latest_smoke_row is not None:
        _check_smoke_verdict_domain(
            candidate_id=candidate_id, stored_verdict=latest_smoke_row["verdict"]
        )
        if latest_smoke_row["verdict"] != Verdict.ENGINE_ERROR.value:
            # SmokeGate NUNCA estampa PnL/WR en `details` (contrato de ese
            # gate, spec "SMOKE_PASSED -- Short Backtest Proves Loadability,
            # Not Performance") -- este modulo solo refleja lo que ya esta
            # persistido, nunca agrega ni completa un campo. El dominio del
            # `verdict` ya fue validado arriba (Finding D) -- este reporte
            # nunca publica `details_json` de una fila que se rehuso a
            # integrity-checkear.
            in_sample_metrics = _parse_details_json(
                candidate_id=candidate_id,
                gate_id="smoke",
                details_json=latest_smoke_row["details_json"],
            )
            # Defensa en profundidad (Finding A, judgment day round 2 de
            # fix -- BLOCKER): `in_sample_metrics` se sirve verbatim mas
            # abajo -- nunca debe poder colar la ventana OOS reservada,
            # sin importar que escriba `SmokeGate` hoy o en el futuro.
            _reject_reserved_window_leak(
                candidate_id=candidate_id, gate_id="smoke", details=in_sample_metrics
            )
            enums = {'gate_status': {'passed', 'failed', 'untested'},
                     'validation_status': {'VALIDATED', 'WARNING', 'OK'}}
            counts = {'total_trades'}
            flags = {'loaded_ok', 'has_evaluation_evidence'}
            projected = {}
            for key, value in in_sample_metrics.items():
                if key in enums:
                    projected[key] = value if isinstance(value, str) and value in enums[key] else None
                elif key in counts:
                    projected[key] = value if type(value) is int else None
                elif key in flags:
                    projected[key] = value if type(value) is bool else None
            in_sample_metrics = projected

    params_json = candidate_row["params_json"]
    approved_params_sha256 = candidate_row["approved_params_sha256"]
    owner_approval_ts_ms = candidate_row["owner_approval_ts_ms"]
    inferred_parameters_approved, params_json = _approved_parameters(candidate_row)

    from backend_nautilus.campaign.search_cost import projection
    search_cost = projection(store._conn, campaign_id)
    mc_row = next((row for row in gate_rows if row['gate_id'] == 'monte_carlo'), None)
    mc_public = None
    if mc_row is not None:
        status = build_candidate_status_report(store, campaign_id=campaign_id, candidate_id=candidate_id)
        panel = next(stage for stage in status.stages if stage.gate_id == 'monte_carlo')
        mc_public = panel.details.get('monte_carlo') if panel.details else None
    wfo_policy, observability = _dossier_context(store, campaign_id, now_ms)
    return RunReport(
        wfo_policy=wfo_policy,
        observability=observability,
        monte_carlo=mc_public,
        search_cost=search_cost,
        campaign_id=campaign_id,
        candidate_id=candidate_id,
        is_from=campaign_row["is_from"],
        is_to=campaign_row["is_to"],
        oos_status=oos_status,
        in_sample_metrics=in_sample_metrics,
        unsatisfiable_risk_skips=_UNSATISFIABLE_RISK_SKIPS_LITERAL,
        inferred_parameters_json=params_json,
        inferred_parameters_approved=inferred_parameters_approved,
        owner_approval_ts_ms=owner_approval_ts_ms,
        minted_yaml_sha256=candidate_row["yaml_sha256"],
    )
