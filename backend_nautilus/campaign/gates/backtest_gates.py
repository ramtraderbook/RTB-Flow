"""SMOKE / CRIBADO / REPLAY / OOS gates (design.md D-5/D-7; spec
`campaign-gate-contract` + `campaign-oos-onelook`).

Los cuatro parsean `metrics.json`, tal como lo escribe
`scripts/run_backtest_nautilus.py::_save_outputs` (exploration.md § A) --
NUNCA confian en el exit code del CLI (`run_backtest_nautilus.py::main()`
siempre sale 0 salvo errores de pre-flight, exploration.md § B): el
resultado se deriva EXCLUSIVAMENTE de `metrics.json["result_class"]`
(`VALIDATED|SCREENING|EXPERIMENTAL|COMPAT|BLOCKED`, `_classify_result` en
ese script).

**Discovery -- desviacion deliberada del glob generico (nota honesta)**:
`base.py` documenta el mecanismo de discovery espejo de
`robustness_gate.py::check_robustness_receipt` (glob + match exacto de un
campo de identidad). Ese mecanismo funciona para `scenarios.json`/
`wfo.json`/el receipt de latencia porque cada uno trae un campo de
identidad suficiente (`meta.strategy`, `run.strategy`) para distinguir el
artefacto correcto entre varios candidatos. `metrics.json`, en cambio, tiene
la MISMA forma para una corrida SMOKE, CRIBADO, REPLAY u OOS -- las cuatro
escriben a `results/nautilus_<ts>_<strategy>/metrics.json` con el mismo
esquema; lo unico que las distingue es la VENTANA de fechas pedida
(`date_from`/`date_to`) y `execution_mode`/`result_class`, ninguno de los
cuales alcanza para reconstruir con confianza "cual corrida fue la
intencionada para ESTE gate" sin conocer de antemano que ventana se pidio.
Por eso estos cuatro gates reciben `results_dir` EXPLICITO del caller (el
driver de Fase 4, que acaba de spawnear el CLI y sabe exactamente que
directorio escribio) en vez de auto-descubrirlo por glob -- inventar un
heuristico de matching por ventana seria fabricar una regla no verificable
contra el codigo real (regla dura del launch prompt: "Do NOT invent
artifact shapes you cannot verify against real code").

**Content-bind -- YA NO es una limitacion conocida (CORREGIDO, judgment-day
round 1, GRUPO F -- SUGGESTION)**: la spec ("Content-Binding Via
strategy_yaml_sha256") exige que todo gate downstream de `MINTED`
(CRIBADO/REPLAY/OOS -- SMOKE es PRE-MINTED, exento) verifique
`strategy_yaml_sha256` contra el hash minteado INCONDICIONALMENTE (Finding D,
judgment day round de fix -- CRITICAL: la version anterior envolvia la
llamada en `if ctx.minted_yaml_sha256 is not None:`, desactivando el chequeo
ENTERO -- y por lo tanto dejando pasar PASS un artefacto de cualquier
estrategia -- cuando el hash minteado no estaba disponible), y que un
artefacto SIN ese campo se rehuse con `ContentMismatchError` en vez de
asumirse matching (spec, escenario "Artifact with no embedded hash is
refused, not assumed matching"). Esta seccion decia hasta este fix que
`metrics.json`, tal como lo escribia `run_backtest_nautilus.py`, NUNCA
estampaba ese campo -- afirmacion que Task 4.0 (`campaign-governance-layer`,
MISMO branch que este slice) ya habia falsificado: `_save_outputs()` en
`scripts/run_backtest_nautilus.py` estampa `metrics.json["strategy_yaml_
sha256"]` desde ese task en adelante (ahora ademas hasheado en
strategy-LOAD-time, no al final del run -- ver GRUPO E, judgment-day round
1, TOCTOU fix). CRIBADO/REPLAY/OOS ya NO estan "practicamente inertes": un
artefacto real producido HOY trae el campo y pasa content-bind
normalmente. Extender ese script tampoco esta "fuera del alcance" -- YA se
extendio, en el mismo branch, sin tocar `campaign/gates/` (los gates
siguen "solo LEEN artefactos", regla intacta).

REGLA DE IMPORTS: `contracts`, `errors`, `gates.base`, `store` (extension
necesaria sobre la tabla de design.md -- `assert_window_is_in_sample` y el
mecanismo OOS solo viven en `CampaignStore`, `machine.py` no los expone;
mismo precedente que la extension de Fase 1 a `store.py` documentada en
`tasks.md` 1.7) -- NUNCA `backend_nautilus/backtest/`, `indicators/`,
`signals/`, `nautilus_trader`.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.errors import InvalidMinTradesError
from backend_nautilus.campaign.gates.base import (
    GateContext,
    assert_content_bound,
    engine_error_result,
    read_json_artifact,
    sha256_file,
)
from backend_nautilus.campaign.store import CampaignStore

RESULT_CLASS_SCREENING = "SCREENING"
RESULT_CLASS_VALIDATED = "VALIDATED"
_POLICY_UNSPECIFIED = object()


def _is_integer_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _replay_verdict(metrics: Any) -> tuple[Verdict, str]:
    if metrics.get('result_class') == RESULT_CLASS_VALIDATED:
        status_present = metrics.get('gate_status_present', metrics.get('gate_status') is not None)
        if (metrics.get('validation_status') == 'WARNING'
                or metrics.get('is_promotable') is False
                or (status_present and metrics.get('gate_status') != 'passed')):
            return Verdict.INCONCLUSIVE, 'contradictory classification'
        return Verdict.PASS, 'validated replay'
    if metrics.get('validation_status') == 'WARNING':
        return Verdict.FAIL, 'strategy validation WARNING: approximated indicators'
    if metrics.get('is_promotable') is False:
        return Verdict.FAIL, 'strategy is not promotable'
    status = metrics.get('gate_status')
    if status != 'passed':
        return Verdict.INCONCLUSIVE, f'fidelity gate {status or "unknown"} in this checkout; run scripts/run_fidelity_gates.py'
    if metrics.get('historical_feed_coverage_validation_status') == 'WARNING' and metrics.get('validation_status') == 'VALIDATED':
        return Verdict.INCONCLUSIVE, 'historical feed coverage WARNING'
    if metrics.get('days_missing'):
        return Verdict.INCONCLUSIVE, 'replay has missing data days'
    ticks = metrics.get('max_ticks')
    if isinstance(ticks, (int, float)) and not isinstance(ticks, bool) and ticks > 0:
        return Verdict.INCONCLUSIVE, 'replay truncated by max_ticks'
    return Verdict.INCONCLUSIVE, 'unknown non-validated result'


def _replay_evidence(payload: dict[str, Any]) -> dict[str, Any]:
    # Do not persist missing-day dates: OOS details must not expose the window.
    return {'result_class': payload.get('result_class'),
            'gate_status': payload.get('gate_status'),
            'gate_status_present': 'gate_status' in payload,
            'validation_status': payload.get('validation_status'),
            'historical_feed_coverage_validation_status': payload.get('historical_feed_coverage_validation_status'),
            'days_missing': bool(payload.get('days_missing')),
            'max_ticks': payload.get('max_ticks'), 'is_promotable': payload.get('is_promotable')}


class BoundedReplayWitnessGate:
    """Imports an already verified bounded Fresh witness without replaying it."""

    gate_id = "replay"

    def evaluate(self, ctx: GateContext, *, artifact_dir: str, expected_receipt: dict[str, Any]) -> GateResult:
        path = Path(artifact_dir)
        accepted = expected_receipt.get("accepted") is True
        valid = accepted and expected_receipt.get("result_class") == "VALIDATED"
        valid = valid and expected_receipt.get("purpose") == "BOUNDED_EXECUTABILITY_FIDELITY"
        return GateResult(
            gate_id=self.gate_id, campaign_id=ctx.campaign_id, candidate_id=ctx.candidate_id,
            verdict=Verdict.PASS if valid and path.is_dir() else Verdict.ENGINE_ERROR,
            artifact_path=str(path), artifact_sha256=expected_receipt.get("receipt_sha256"),
            details={"fresh_generation_id": expected_receipt.get("generation_id")}, produced_at_ms=ctx.now_ms,
        )


def _read_metrics(results_dir: str, metrics_path: str | None = None, artifact_bytes: bytes | None = None) -> tuple[Path, dict[str, Any] | None, str | None]:
    """Lee `metrics.json` desde `results_dir` -- `results_dir` es SIEMPRE
    explicito del caller (ver docstring de modulo, "Discovery")."""
    path = Path(metrics_path) if metrics_path is not None else Path(results_dir) / "metrics.json"
    if artifact_bytes is not None:
        try:
            payload = json.loads(artifact_bytes)
            if not isinstance(payload, dict):
                payload = None
        except (ValueError, UnicodeError):
            payload = None
        digest = hashlib.sha256(artifact_bytes).hexdigest() if payload is not None else None
    else:
        payload = read_json_artifact(path)
        digest = sha256_file(path) if payload is not None else None
    return path, payload, digest


class SmokeGate:
    """`SMOKE_PASSED` (design.md D-7 paso 4): replay corto dentro de IS.
    PRE-`MINTED` en la cadena (`STATIC_VALIDATED -> SMOKE_PASSED ->
    SEMANTIC_VERIFIED -> MINTED`) -- `ctx.minted_yaml_sha256` todavia no
    existe (se estampa recien en `machine.mint()`), asi que este gate NUNCA
    hace content-bind (spec "Content-Binding Via strategy_yaml_sha256"
    aplica solo a gates downstream de MINTED).

    Verifica "carga OK" + evidencia de al menos una evaluacion. Nota
    honesta sobre `total_evaluations` (design.md D-7 paso 4): ese campo NO
    existe en `metrics.json` tal como lo escribe HOY `run_backtest_
    nautilus.py` (verificado por grep -- cero matches). El proxy REAL mas
    cercano disponible es `total_trades` (echoed en el reporte humano, linea
    "Total trades:" de `_build_report_text`) -- se usa aca en su lugar,
    documentado como sustitucion deliberada, no como el campo original de
    design.md. `details` OMITE deliberadamente cualquier campo de PnL/WR
    (el no-claim de performance es estructural, spec/design.md D-7 paso 4).

    Semantica de veredicto (Finding E, judgment day round 1 de fix --
    CRITICAL): SMOKE prueba que la estrategia CARGA y SE EVALUA, no que
    haya operado. Antes, `total_trades == 0` mapeaba a `Verdict.FAIL` --
    terminal, `CANDIDATE_REJECTED` en `machine.apply_gate_result` -- matando
    PERMANENTEMENTE una estrategia conservadora que simplemente no opero en
    la ventana corta de smoke (rutina, no evidencia de fallo). Ausencia de
    evaluacion (cero trades) ahora es `ENGINE_ERROR` (no transiciona, no
    consume presupuesto -- exactamente lo que la spec exige para evidencia
    insuficiente). Ademas, `gate_status`/`validation_status` ausentes AMBOS
    ya NO se asumen "cargo bien" (`None != "failed"` y `None != "WARNING"`
    eran ambos `True` -- asuncion-por-ausencia contraria a la convencion
    fail-closed del paquete): sin esos campos el gate no puede PROBAR que
    cargo, asi que rehusa con `ENGINE_ERROR`.

    Correccion de premisa falsa (Finding B, judgment day round 2 de fix --
    CRITICAL): la ronda 1 arriba todavia trataba `gate_status == "failed"`
    como "evidencia EXPLICITA de que la carga fallo" y lo mapeaba a
    `Verdict.FAIL` terminal. Eso es FALSO: `gate_status` NO es una senal
    per-candidato -- es el resumen REPO-WIDE de fidelity-gates CI
    (`scripts/run_backtest_nautilus.py::get_gate_status()`, que lee
    `FIDELITY_GATES_SUMMARY`, valores `passed`/`failed`/`untested`),
    estampado IGUAL sin importar si ESTA estrategia particular cargo o no.
    Un candidato smokeado mientras el resumen de CI del repo dice `failed`
    (por CUALQUIER otro motivo, no relacionado a este candidato) quedaba
    rechazado PERMANENTEMENTE con evidencia que no dice nada sobre el.
    `metrics.json`, tal como lo escribe HOY `run_backtest_nautilus.py`, NO
    trae ningun campo per-strategy de estado de carga (verificado -- no
    existe sustituto) -- la premisa de "SMOKE puede probar carga via
    gate_status" es estructuralmente inverificable contra el artefacto
    real. Ahora SMOKE NUNCA deriva `Verdict.PASS`/`Verdict.FAIL` del VALOR
    de `gate_status`: se sigue exigiendo su presencia (fail-closed,
    `ENGINE_ERROR` si falta -- insuficiencia de evidencia sobre el
    candidato, nunca un veredicto sobre el) y se sigue registrando en
    `details` para auditoria, pero su valor jamas decide el resultado. La
    UNICA evidencia legitima de "cargo y se evaluo" sigue siendo
    `total_trades >= 1` (el proxy documentado arriba).

    `validation_status` (Finding H, judgment day round 2 de fix --
    WARNING, documentacion sin cambio de comportamiento): `validation_
    status == "WARNING"` (mapeo de indicador aproximado, `plan.validation_
    status` en `run_backtest_nautilus.py` -- este SI es un campo
    genuinamente per-candidato, a diferencia de `gate_status`) ya NO se
    trata como fallo de carga -- la ronda 1 de fix lo movio de terminal
    `FAIL` a `PASS`. Esto es MAS PERMISIVO que el comportamiento anterior a
    esa ronda, deliberadamente: un run WARNING SI cargo y SI se evaluo
    (`total_trades >= 1` sigue siendo la evidencia), la aproximacion de
    indicadores es una cuestion de FIDELIDAD de resultado, no de si la
    estrategia pudo evaluarse -- y `_classify_result` (run_backtest_
    nautilus.py) YA demueve cualquier run WARNING a `EXPERIMENTAL` rio
    abajo, asi que `ReplayGate`/`CribadoGate` (que exigen `VALIDATED`/
    `SCREENING`) lo siguen rehusando en su propia etapa. La permisividad
    NUNCA es silenciosa: `validation_status` se estampa siempre en
    `GateResult.details` (tanto en el PASS de carga como en cualquier otro
    veredicto de este gate), asi que la democion downstream es visible
    para cualquier auditor que lea el `GateResult` de SMOKE directamente,
    no solo el de REPLAY/CRIBADO."""

    gate_id = "smoke"

    def __init__(self, store: CampaignStore) -> None:
        self._store = store

    def evaluate(self, ctx: GateContext, *, results_dir: str) -> GateResult:
        path, payload, digest = _read_metrics(results_dir)
        if payload is None:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=None,
                reason="metrics.json ausente, no legible, o no es JSON valido",
            )

        # Validacion de forma ANTES de delegar al store (Finding G, judgment
        # day round 2 de fix -- SUGGESTION): `date_from`/`date_to`
        # ausentes/`None`/mal tipados son un artefacto MALFORMADO -- misma
        # categoria que `total_trades`/`gate_status` mal tipados mas abajo,
        # asi que deben rehusarse con `ENGINE_ERROR` (taxonomia consistente
        # con el resto de este mismo gate). Antes, un `date_from`/`date_to`
        # ausente escapaba `evaluate()` como `WindowOverlapsReservedOos`
        # (el guard fail-closed de `assert_window_is_in_sample` para
        # fechas no-legibles) -- fail-closed igual, pero taxonomicamente
        # enganoso: no es evidencia de solape con la reserva OOS, es
        # evidencia de que el artefacto esta incompleto.
        date_from = payload.get("date_from")
        date_to = payload.get("date_to")
        if (
            not isinstance(date_from, str)
            or not date_from
            or not isinstance(date_to, str)
            or not date_to
        ):
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=(
                    f"metrics.json date_from/date_to ausente o mal tipado "
                    f"(date_from={date_from!r}, date_to={date_to!r})"
                ),
            )

        # Guard estructural de la reserva OOS -- SMOKE esta en la lista de
        # gates in-sample que deben validarlo (spec campaign-oos-onelook).
        self._store.assert_window_is_in_sample(
            campaign_id=ctx.campaign_id,
            window_from=date_from,
            window_to=date_to,
        )

        # Identidad cruzada (Finding H, judgment day round de fix --
        # CRITICAL): `results_dir` es CALLER-suplied, no verificado -- sin
        # este chequeo, un `results_dir` de OTRA estrategia pasaria SMOKE
        # (que ademas es PRE-MINTED, asi que ni siquiera tiene content-bind
        # como red de seguridad).
        artifact_strategy = payload.get("strategy")
        if artifact_strategy != ctx.strategy_name:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=(
                    f"metrics.json strategy={artifact_strategy!r} no "
                    f"coincide con strategy_name={ctx.strategy_name!r} "
                    f"esperado"
                ),
            )

        total_trades = payload.get("total_trades")
        gate_status = payload.get("gate_status")
        validation_status = payload.get("validation_status")

        if not _is_integer_count(total_trades) or total_trades < 0:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=f"total_trades ausente o mal tipado: {total_trades!r}",
            )

        if gate_status is None or validation_status is None:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=(
                    "gate_status/validation_status ausente en metrics.json "
                    "-- fail-closed, no se puede probar que la estrategia "
                    "cargo sin evidencia explicita"
                ),
            )

        # Finding B (judgment day round 2 de fix -- CRITICAL): `gate_status`
        # NUNCA decide el veredicto -- es el resumen REPO-WIDE de
        # fidelity-gates CI, no una senal per-candidato (ver docstring de
        # clase). Antes, `gate_status == "failed"` mapeaba a `Verdict.FAIL`
        # terminal -- rechazando PERMANENTEMENTE un candidato con evidencia
        # que no dice nada sobre el (el resumen de CI del repo puede leer
        # "failed" por motivos enteramente ajenos a esta estrategia). Se
        # sigue exigiendo la PRESENCIA de `gate_status` arriba (fail-closed,
        # `ENGINE_ERROR` si falta) y se sigue registrando su VALOR en
        # `details` para auditoria -- pero ese valor ya NUNCA produce
        # `Verdict.PASS`/`Verdict.FAIL`.
        has_evaluation_evidence = total_trades >= 1
        if not has_evaluation_evidence:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=(
                    "zero trades en la ventana smoke -- no es evidencia de "
                    "fallo (estrategias conservadoras rutinariamente no "
                    "operan en ventanas cortas); ENGINE_ERROR, nunca FAIL"
                ),
            )

        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=Verdict.PASS,
            artifact_path=str(path),
            artifact_sha256=digest,
            details={
                "total_trades": total_trades,
                "gate_status": gate_status,
                "validation_status": validation_status,
                "loaded_ok": True,
                "has_evaluation_evidence": has_evaluation_evidence,
            },
            produced_at_ms=ctx.now_ms,
        )


class CribadoGate:
    """`CRIBADO_PASSED` (spec "CRIBADO_PASSED"): SOLO responde "¿genera
    senales?" -- `PASS` requiere `result_class == "SCREENING"` MAS
    evidencia de que al menos una senal se genero. El `GateResult.details`
    NUNCA incluye PnL/WR como insumo de pass/fail (regla del repo,
    CLAUDE.md: "Cribado (cache) NUNCA para PnL/WR" -- spec, escenario
    "Cribado gate never reads PnL/WR")."""

    gate_id = "cribado"

    def __init__(self, store: CampaignStore) -> None:
        self._store = store

    def evaluate(self, ctx: GateContext, *, results_dir: str, metrics_path: str | None = None, artifact_bytes: bytes | None = None) -> GateResult:
        path, payload, digest = _read_metrics(results_dir, metrics_path, artifact_bytes)
        if payload is None:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=None,
                reason="metrics.json ausente, no legible, o no es JSON valido",
            )

        # Content-bind INCONDICIONAL (Finding D, judgment day round de fix --
        # CRITICAL): CRIBADO es downstream de MINTED -- un `ctx.minted_
        # yaml_sha256 is None` se trata IGUAL que un hash ausente en el
        # artefacto (contrato documentado en `gates.base.GateContext`), NUNCA
        # como "sin chequeo". El `if ... is not None:` que envolvia esta
        # llamada antes desactivaba el content-bind ENTERO cuando el hash
        # minteado no estaba disponible, dejando pasar PASS un artefacto de
        # CUALQUIER estrategia.
        assert_content_bound(
            artifact_path=str(path),
            stored_hash=payload.get("strategy_yaml_sha256"),
            expected_yaml_sha256=ctx.minted_yaml_sha256,
        )

        # Identidad cruzada (Finding H): `results_dir` es CALLER-suplied, no
        # verificado por si solo -- mismo patron que `WfoGate`.
        artifact_strategy = payload.get("strategy")
        if artifact_strategy != ctx.strategy_name:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=(
                    f"metrics.json strategy={artifact_strategy!r} no "
                    f"coincide con strategy_name={ctx.strategy_name!r} "
                    f"esperado"
                ),
            )

        self._store.assert_window_is_in_sample(
            campaign_id=ctx.campaign_id,
            window_from=payload.get("date_from"),
            window_to=payload.get("date_to"),
        )

        from backend_nautilus.campaign.maker_replay import cribado_activity_count, is_maker_screening

        result_class = payload.get("result_class")
        maker = is_maker_screening(payload)
        activity = cribado_activity_count(payload)
        if not _is_integer_count(activity):
            return engine_error_result(
                gate_id=self.gate_id, ctx=ctx, artifact_path=str(path),
                artifact_sha256=digest,
                reason=("entry_times ausente o mal tipado para Cribado maker" if maker else
                        f"total_trades ausente o mal tipado: {activity!r}"),
            )
        signals_present = activity >= 1
        verdict = (
            Verdict.PASS
            if (result_class == RESULT_CLASS_SCREENING and signals_present)
            else Verdict.FAIL
        )
        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=verdict,
            artifact_path=str(path),
            artifact_sha256=digest,
            details={
                # DELIBERADAMENTE sin PnL/WR -- ver docstring de clase.
                "result_class": result_class,
                "signals_present": signals_present,
                **({'execution_ignored': 'maker', 'signal_count': activity} if maker else {}),
            },
            produced_at_ms=ctx.now_ms,
        )


class ReplayGate:
    """`REPLAY_PASSED` (spec "REPLAY_PASSED"): `PASS` requiere
    `result_class == "VALIDATED"` de una corrida Replay Nautilus
    (`nautilus_trade_fill`, sin flags de cache) sobre la ventana IS
    congelada -- `_classify_result` en `run_backtest_nautilus.py` YA
    excluye estructuralmente cualquier corrida con cache (`used_cache=True`
    siempre produce `SCREENING`, nunca `VALIDATED`), asi que un
    `result_class == "VALIDATED"` implica por construccion que no se uso
    cache; este gate no necesita re-chequear `execution_mode` por separado.

    `min_trades` (Task 9.1, `campaign-governance-layer`): el owner declara
    un numero MINIMO de trades en `StrategyBrief.min_trades`
    (`campaign/authoring.py`) -- section 6 del brief. `total_trades` es un
    campo REAL y ya presente en `metrics.json`
    (`scripts/run_backtest_nautilus.py`, el mismo que `SmokeGate` ya lee
    como su proxy de "cargo y se evaluo"), asi que este umbral se puede
    ENFORCEAR aca sin inventar ningun campo/artefacto nuevo: un run que
    produjo MENOS trades que el minimo declarado no es un resultado
    promovible, aunque su `result_class` sea `VALIDATED`. `min_trades=None`
    significa UNICAMENTE "el owner no declaro un minimo" -- es un NO-OP
    total: comportamiento IDENTICO al gate pre-Task-9.1 para todo caller
    existente que no pase este parametro. Correccion (judgment-day round 2,
    GRUPO B -- WARNING, docstring desactualizado): esta linea decia que
    `None` tambien podia significar "el driver no pudo resolverlo" via un
    fail-soft de `CampaignDriver._resolve_min_trades`; eso dejo de ser
    alcanzable desde el Fix F de judgment-day round 1 (GRUPO F) --
    `_resolve_min_trades()` ahora levanta `CorruptCampaignBriefError`
    fail-LOUD ante cualquier lectura fallida que no sea "sin minimo
    declarado" (ver el docstring propio de ese metodo en `driver.py`), asi
    que un `min_trades` corrupto/tamperado nunca llega aca como `None`.

    **Validacion del propio kwarg (Finding G, judgment day round 1 --
    SUGGESTION)**: este gate ya validaba el campo `total_trades` DENTRO del
    artefacto (`bool` correctamente excluido), pero nunca su PROPIO
    argumento `min_trades` -- un caller directo pasando `True` (que Python
    trata como `1` bajo `isinstance(..., int)`), un `int` negativo, o un
    `float`, producia una comparacion sin sentido en vez de una refusal de
    taxonomia clara. `min_trades` es un kwarg de una API PUBLICA de este
    paquete (`Gate.evaluate`), no un campo de artefacto leido de disco --
    mismo criterio que una ronda anterior ya establecio para `dsr_min`
    (`SensitivityThresholds`, `analysis_gates.py`): un valor mal tipado
    pasado por el CALLER es un error de USO, no evidencia insuficiente
    sobre el candidato, asi que se rehusa con `InvalidMinTradesError`
    (reusa la MISMA excepcion que `authoring.StrategyBrief.validate()` ya
    usa para la identica forma de valor invalido -- nunca una segunda
    taxonomia para el mismo problema) ANTES de leer cualquier artefacto."""

    gate_id = "replay"

    def __init__(self, store: CampaignStore) -> None:
        self._store = store

    def evaluate(
        self, ctx: GateContext, *, results_dir: str, min_trades: int | None = None, metrics_path: str | None = None, artifact_bytes: bytes | None = None,
    ) -> GateResult:
        if min_trades is not None and (
            isinstance(min_trades, bool)
            or not isinstance(min_trades, int)
            or min_trades <= 0
        ):
            raise InvalidMinTradesError(
                f"gate_id={self.gate_id!r}: min_trades={min_trades!r} "
                f"invalido -- debe ser un int positivo o None ('sin minimo "
                f"declarado'), nunca bool/negativo/no-entero"
            )
        path, payload, digest = _read_metrics(results_dir, metrics_path, artifact_bytes)
        if payload is None:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=None,
                reason="metrics.json ausente, no legible, o no es JSON valido",
            )

        # Content-bind INCONDICIONAL (Finding D) -- ver docstring de
        # `CribadoGate.evaluate` arriba, mismo razonamiento.
        assert_content_bound(
            artifact_path=str(path),
            stored_hash=payload.get("strategy_yaml_sha256"),
            expected_yaml_sha256=ctx.minted_yaml_sha256,
        )

        # Identidad cruzada (Finding H).
        artifact_strategy = payload.get("strategy")
        if artifact_strategy != ctx.strategy_name:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=(
                    f"metrics.json strategy={artifact_strategy!r} no "
                    f"coincide con strategy_name={ctx.strategy_name!r} "
                    f"esperado"
                ),
            )

        self._store.assert_window_is_in_sample(
            campaign_id=ctx.campaign_id,
            window_from=payload.get("date_from"),
            window_to=payload.get("date_to"),
        )

        result_class = payload.get("result_class")
        total_trades = payload.get("total_trades")
        evidence = _replay_evidence(payload)
        verdict, reason = _replay_verdict(evidence)

        min_trades_check: dict[str, Any] | None = None
        if min_trades is not None:
            # `min_trades` SOLO puede downgradear un PASS a FAIL -- nunca
            # promueve un `result_class` que ya fallo por su cuenta, y nunca
            # inventa un tercer veredicto. Espejo del criterio ya
            # establecido para `total_trades` en `SmokeGate.evaluate`
            # (campo mal tipado/ausente == evidencia insuficiente, no un
            # veredicto sobre el candidato): si el owner declaro un minimo
            # pero `total_trades` no es un entero valido, este gate se
            # rehusa con `ENGINE_ERROR` en vez de comparar contra basura.
            if not _is_integer_count(total_trades):
                return engine_error_result(
                    gate_id=self.gate_id,
                    ctx=ctx,
                    artifact_path=str(path),
                    artifact_sha256=digest,
                    reason=(
                        f"min_trades={min_trades!r} configurado pero "
                        f"total_trades={total_trades!r} ausente o mal "
                        f"tipado en metrics.json -- no se puede verificar "
                        f"el minimo declarado"
                    ),
                )
            below_min = total_trades < min_trades
            min_trades_check = {
                "min_trades": min_trades,
                "total_trades": total_trades,
                "below_min": below_min,
            }
            if below_min and verdict is Verdict.PASS:
                verdict = Verdict.FAIL
                reason = 'minimum trade count not reached'

        details: dict[str, Any] = {
            **evidence, 'reason': reason,
            "result_class": result_class,
            "execution_mode": payload.get("execution_mode"),
            "total_trades": total_trades,
        }
        if min_trades_check is not None:
            details["min_trades_check"] = min_trades_check

        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=verdict,
            artifact_path=str(path),
            artifact_sha256=digest,
            details=details,
            produced_at_ms=ctx.now_ms,
        )


class OosGate:
    """`OOS_PASSED` (spec "OOS_PASSED" + `campaign-oos-onelook`): `PASS`
    requiere `result_class == "VALIDATED"` de una corrida Replay Nautilus
    sobre la ventana OOS CONGELADA -- la UNICA forma de conocer esa ventana
    es `store.reveal_oos_window()` (el reveal ES la unica mirada, D-4).
    Este gate es el UNICO gate de backtest exento del guard
    `assert_window_is_in_sample` -- por diseño, corre DENTRO de la reserva.

    `evaluate()` NO revela por su cuenta: recibe `oos_from`/`oos_to` ya
    revelados por el caller (el driver, que llama `reveal_oos_window()`
    ANTES de spawnear el CLI de backtest) -- este gate solo verifica que el
    artefacto RESULTANTE efectivamente corrio sobre esa ventana exacta
    (nunca confia en que el caller "hizo lo correcto" sin evidencia)."""

    gate_id = "oos"

    def __init__(self, store: CampaignStore) -> None:
        self._store = store

    def evaluate(
        self,
        ctx: GateContext,
        *,
        results_dir: str,
        expected_oos_from: str,
        expected_oos_to: str,
        oos_policy: dict[str, Any] | None | object = _POLICY_UNSPECIFIED,
    ) -> GateResult:
        path, payload, digest = _read_metrics(results_dir)
        if payload is None:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=None,
                reason="metrics.json ausente, no legible, o no es JSON valido",
            )

        # Content-bind INCONDICIONAL (Finding D) -- ver docstring de
        # `CribadoGate.evaluate` arriba, mismo razonamiento.
        assert_content_bound(
            artifact_path=str(path),
            stored_hash=payload.get("strategy_yaml_sha256"),
            expected_yaml_sha256=ctx.minted_yaml_sha256,
        )

        # Identidad cruzada (Finding H).
        artifact_strategy = payload.get("strategy")
        if artifact_strategy != ctx.strategy_name:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=(
                    f"metrics.json strategy={artifact_strategy!r} no "
                    f"coincide con strategy_name={ctx.strategy_name!r} "
                    f"esperado"
                ),
            )

        date_from, date_to = payload.get("date_from"), payload.get("date_to")
        # A pre-roll replay reports its processing window in date_from, but
        # does not evaluate entries throughout that window. It is not OOS
        # full-window evidence, even if the processing dates happen to match.
        window_matches = (date_from == expected_oos_from and date_to == expected_oos_to
                          and not any(key in payload for key in ('signal_start', 'preroll_from', 'preroll_days')))
        if not window_matches:
            # El artefacto no corrio sobre la ventana OOS revelada -- nunca
            # se acepta como evidencia OOS (podria ser un artefacto viejo,
            # de otra ventana, o un error de invocacion del driver). El
            # `reason` NUNCA interpola las fechas en si (Finding A, judgment
            # day round 2 de fix -- BLOCKER: la ventana revelada llegaba
            # verbatim hasta cualquier caller de `/report` via
            # `details_json`, incluso en este caso ENGINE_ERROR donde el
            # look esta revelado-pero-no-consumido) -- solo el HECHO de que
            # no coincidio.
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=(
                    "artifact date_from/date_to no coincide con la ventana "
                    "OOS revelada (window_matched=False)"
                ),
            )

        from backend_nautilus.campaign.oos_policy import resolve_policy
        try:
            resolved_policy = resolve_policy(self._store, ctx.campaign_id, ctx.candidate_id)
            if oos_policy is not _POLICY_UNSPECIFIED and resolved_policy != oos_policy:
                raise ValueError('oos policy changed after reveal')
            oos_policy = resolved_policy
        except (ValueError, TypeError) as exc:
            return engine_error_result(gate_id=self.gate_id, ctx=ctx, artifact_path=str(path), artifact_sha256=digest, reason=str(exc))
        result_class = payload.get("result_class")
        evidence = _replay_evidence(payload)
        verdict, reason = _replay_verdict(evidence)
        policy_details = {}
        if oos_policy is not None:
            from backend_nautilus.campaign.oos_policy import floor_verdict, validate_policy
            try:
                policy = validate_policy(oos_policy)
            except ValueError as exc:
                return engine_error_result(gate_id=self.gate_id, ctx=ctx, artifact_path=str(path), artifact_sha256=digest, reason=str(exc))
            policy_details = {'oos_policy': policy, 'oos_metrics': {
                'total_trades': payload.get('total_trades'),
                'total_pnl_haircut': payload.get('total_pnl_haircut')}}
            if verdict is Verdict.PASS:
                verdict, reason = floor_verdict(policy, payload)
        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=verdict,
            artifact_path=str(path),
            artifact_sha256=digest,
            details={
                **policy_details,
                # NUNCA `oos_from`/`oos_to` (Finding A, judgment day round 2
                # de fix -- BLOCKER): este gate no necesita las fechas en su
                # evidencia para que `reporting.py` las re-derive -- solo lo
                # que VERIFICO (`window_matched`, siempre `True` aca: la
                # rama de arriba ya retorno para `False`). La ventana en si
                # solo vive en `campaign_oos_looks`, detras de
                # `reveal_oos_window`.
                **evidence, 'reason': reason,
                "result_class": result_class,
                "window_matched": True,
            },
            produced_at_ms=ctx.now_ms,
        )
