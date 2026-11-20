"""WFO / SENSITIVITY / SCENARIOS / LATENCY gates (design.md D-5; spec
`campaign-gate-contract`).

Tres mecanismos DISTINTOS, cada uno el mas fiel disponible para su artefacto:

- **WFO**: `wfo.json` (`WfoReport`, schema `familia_b_wfo/4`) -- SIN
  mecanismo de discovery/frescura pre-existente en el repo (a diferencia de
  scenarios/latency). `wfo_json_path` es SIEMPRE explicito del caller (mismo
  criterio que `backtest_gates.py` -- no se inventa un heuristico de
  "freshest" no verificado contra codigo real).
- **SENSITIVITY**: `robustness.json` -- SIN campo de veredicto propio
  (exploration.md § A: "NINGUNO"). Este gate DEFINE la logica de umbral
  (`SensitivityThresholds`, fail-closed cuando no configurado -- spec
  "Sensitivity Threshold Configuration Is Explicit, Fail-Closed When
  Unset"). `robustness.json` NO tiene mecanismo de discovery propio tampoco
  -- `robustness_json_path` explicito del caller. **Phase 7 (calibracion
  del seam)**: DSR es el UNICO criterio de gating, alineado con `DSR_MIN`
  de `frontend/src/utils/robustnessVerdict.ts` (0.6, la politica que el
  owner ya calibro y shippeo para el mismo proposito) -- bootstrap CI,
  Monte Carlo p-value y PBO se degradaron a diagnosticos-solo-lectura (ver
  docstring de `SensitivityGate` para el porque de cada uno). Toma un
  `CampaignStore` (Finding A, judgment day round 1 de fix) para validar
  `robustness.json["run"]["date_from"/"date_to"]` contra la reserva OOS
  via `store.assert_window_is_in_sample`, mismo guard que `WfoGate` ya
  aplica a `wfo.json`.
- **SCENARIOS**: reusa `backend_nautilus.live.robustness_gate.
  check_robustness_receipt` DIRECTO -- NUNCA una copia (design.md D-5:
  "la exact semantics de check_robustness_receipt, reused rather than
  re-implemented"). Ese modulo YA implementa glob + meta-match + content-bind
  + frescura para `scenarios.json`.
- **LATENCY**: `scripts/run_live_nautilus.py::_check_latency_receipt` vive
  DENTRO de un script que en otras rutas de codigo importa `nautilus_trader`
  -- importarlo directo violaria la regla de imports de `gates/*` (nunca
  `nautilus_trader`). Por eso este gate es un ESPEJO deliberado (design.md
  D-5: "el espejo del latency receipt"), reusando el MISMO helper de parseo
  de timestamp ya extraido a `robustness_gate.py`
  (`_parse_receipt_generated_at`) para que la logica de frescura sea
  IDENTICA, no una reimplementacion divergente (el content-bind y el sha256
  del artefacto reusan los helpers propios de `gates.base`, mismo algoritmo
  -- sha256 sobre bytes leidos -- que `robustness_gate.py::_sha256_file`).
  Riesgo documentado: si `_check_latency_receipt` cambia en el futuro
  (nuevos campos, nueva politica de mtime-fallback), este espejo puede
  driftear -- no hay un test cruzado que lo detecte automaticamente en este
  slice. Deliberadamente NO lee `LATENCY_RECEIPT_MAX_AGE_DAYS`/
  `LATENCY_RECEIPT_REQUIRE_GENERATED_AT` desde el entorno (a diferencia del
  original) -- `max_age_days` es un parametro explicito del constructor y
  `generated_at` es SIEMPRE obligatorio (nunca cae a mtime), manteniendo
  este gate mas estricto que el original, nunca mas laxo.

Contenido/frescura para WFO/SENSITIVITY: AMBOS artefactos estampan
`strategy_yaml_sha256` top-level hoy (verificado por grep), pero por dos
mecanismos DISTINTOS. `wfo.json` (desde la Fase 4/Driver, `scripts/
run_wfo_nautilus.py::main`) hashea directo el YAML resuelto de
`--strategies-dir` al momento de carga -- mismo mecanismo que
`scenarios.json`'s `meta.strategy_yaml_sha256`. `robustness.json` (gap-fix
posterior a Phase 7, `scripts/run_robustness.py::
_strategy_yaml_sha256_from_metrics`) NO hashea un YAML propio -- esta CLI
solo toma `--input <results dir>`, sin `--strategy`/`--strategies-dir` --
en cambio PROPAGA el hash que el backtest fuente ya estampo en su propio
`metrics.json` al cargar la estrategia (`run_backtest_nautilus.py::
_save_outputs`), que es mas fiel que re-hashear un YAML que pudo cambiar
en disco desde entonces. Un artefacto viejo (`wfo.json` pre-Fase-4,
`robustness.json` pre-este-fix, o cuyo `metrics.json` fuente carece del
campo -- p.ej. tambien pre-Fase-4) sigue estampando `None`/ausente --
`assert_content_bound` lo rehusa con `ContentMismatchError`, el
comportamiento fail-closed INTENCIONAL para un artefacto sin bindear,
misma limitacion conocida que `backtest_gates.py` documenta para
CRIBADO/REPLAY/OOS contra artefactos que predatan su propio stamp.
SCENARIOS y LATENCY siguen su propio mecanismo: sus CLIs
(`run_scenarios_nautilus.py`, `latency_stress_sweep.py`) estampan
`meta.strategy_yaml_sha256` (verificado por grep).

REGLA DE IMPORTS: `contracts`, `errors`, `gates.base`, `store` (mismo
precedente documentado en `backtest_gates.py`),
`backend_nautilus.live.robustness_gate` (stdlib-only) -- NUNCA
`backend_nautilus/backtest/`, `indicators/`, `signals/`, `nautilus_trader`,
ni `scripts/run_live_nautilus.py` (importaria `nautilus_trader`
transitivamente en otras rutas de ese script).

Este modulo no lee reloj ni fuente aleatoria: `ctx.now_ms` es SIEMPRE
provisto por el caller y convertido a epoch-segundos SOLO al cruzar hacia
`check_robustness_receipt` (que vive fuera de `campaign/` y ya acepta un
`now: float` inyectable) -- nunca se llama `time.time()` dentro de este
paquete."""

from __future__ import annotations

import hashlib
import json

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.errors import ContentMismatchError, ThresholdsNotConfigured
from backend_nautilus.campaign.gates.base import (
    GateContext,
    assert_content_bound,
    engine_error_result,
    read_json_artifact,
    sha256_file,
)
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.live.robustness_gate import (
    RobustnessReceiptRejected,
    _parse_receipt_generated_at,
    check_robustness_receipt,
)

# ---------------------------------------------------------------------
# WFO_PASSED
# ---------------------------------------------------------------------


def _wfo_concentration(folds, reported, *, has_reported):
    """Recompute concentration from OOS total PnL and validate any reported share."""
    if not isinstance(folds, (list, tuple)):
        raise ValueError("invalid WFO folds")
    profits = []
    for fold in folds:
        try:
            value = fold['oos_metrics']['total_pnl']
        except (KeyError, TypeError):
            raise ValueError("missing WFO OOS profit") from None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("invalid WFO OOS profit")
        if math.isfinite(value) and value > 0:
            profits.append(float(value))
    total = sum(profits)
    share = max(profits) / total if profits else None
    if has_reported:
        if share is None:
            valid = reported is None
        else:
            valid = (not isinstance(reported, bool) and isinstance(reported, (int, float))
                     and math.isfinite(reported) and abs(reported - share) <= 1e-9)
        if not valid:
            raise ValueError("WFO concentration disagrees with folds")
    return share


class WfoGate:
    """`WFO_PASSED` (spec "WFO_PASSED"): `PASS` requiere `wfo.json["verdict"]
    == "PASS"`. `"WARNING"` es `PASS` SOLO con opt-in explicito de la
    campana (`accept_warning=True`, espejo del mecanismo de opt-in
    `CAUTION` de scenarios) -- sin opt-in, `WARNING` mapea a
    `INCONCLUSIVE`. `"FAIL"` mapea a `FAIL`."""

    gate_id = "wfo"

    def __init__(self, store: CampaignStore, *, accept_warning: bool, max_fold_profit_share: float | None = None) -> None:
        if max_fold_profit_share is not None and (isinstance(max_fold_profit_share, bool) or not isinstance(max_fold_profit_share, (int, float)) or not 0 < max_fold_profit_share <= 1):
            raise ValueError('max_fold_profit_share must be in (0, 1]')
        self._store = store
        self._accept_warning = accept_warning
        self._max_fold_profit_share = max_fold_profit_share

    def evaluate(self, ctx: GateContext, *, wfo_json_path: str) -> GateResult:
        path = Path(wfo_json_path)
        payload = read_json_artifact(path)
        digest = sha256_file(path) if payload is not None else None
        if payload is None:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=None,
                reason="wfo.json ausente, no legible, o no es JSON valido",
            )

        # Content-bind INCONDICIONAL (Finding D, judgment day round de fix --
        # CRITICAL): WFO es downstream de MINTED -- un `ctx.minted_yaml_
        # sha256 is None` se trata IGUAL que un hash ausente en el artefacto
        # (contrato documentado en `gates.base.GateContext`), NUNCA como "sin
        # chequeo". El `if ... is not None:` que envolvia esta llamada antes
        # desactivaba el content-bind ENTERO cuando el hash minteado no
        # estaba disponible.
        assert_content_bound(
            artifact_path=str(path),
            stored_hash=payload.get("strategy_yaml_sha256"),
            expected_yaml_sha256=ctx.minted_yaml_sha256,
        )

        run = payload.get("run")
        run_strategy = run.get("strategy") if isinstance(run, dict) else None
        if run_strategy != ctx.strategy_name:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=(
                    f"wfo.json run.strategy={run_strategy!r} no coincide con "
                    f"strategy_name={ctx.strategy_name!r} esperado"
                ),
            )

        # Guard estructural: la ventana TOTAL del run, y CADA fold (IS y OOS
        # internos de purged-folds), deben quedar dentro de la IS congelada
        # de la campana (spec, escenario "Every WFO/robustness/scenario
        # fold stays within the IS window").
        self._store.assert_window_is_in_sample(
            campaign_id=ctx.campaign_id,
            window_from=run.get("date_from"),
            window_to=run.get("date_to"),
        )
        folds = payload.get("folds")
        if isinstance(folds, list):
            for fold_idx, fold in enumerate(folds):
                # Finding D (judgment day round 2 de fix -- WARNING): un
                # fold mal formado (no-dict) o una ventana mal formada
                # (no-lista de 2 elementos) se REHUSA con ENGINE_ERROR --
                # antes se SALTEABA en silencio (`continue`), asimetrico con
                # la convencion fail-closed del resto del paquete: un
                # `wfo.json` con folds de forma invalida bypaseaba el guard
                # per-fold mientras su veredicto seguia consumiendose.
                if not isinstance(fold, dict):
                    return engine_error_result(
                        gate_id=self.gate_id,
                        ctx=ctx,
                        artifact_path=str(path),
                        artifact_sha256=digest,
                        reason=f"wfo.json folds[{fold_idx}] no es un objeto: {fold!r}",
                    )
                for window_key in ("is_window", "oos_window"):
                    window = fold.get(window_key)
                    if not (isinstance(window, list) and len(window) == 2):
                        return engine_error_result(
                            gate_id=self.gate_id,
                            ctx=ctx,
                            artifact_path=str(path),
                            artifact_sha256=digest,
                            reason=(
                                f"wfo.json folds[{fold_idx}][{window_key!r}] mal "
                                f"formado (esperada lista de 2 elementos): {window!r}"
                            ),
                        )
                    self._store.assert_window_is_in_sample(
                        campaign_id=ctx.campaign_id,
                        window_from=window[0],
                        window_to=window[1],
                    )

        verdict_raw = payload.get("verdict")
        if verdict_raw == "PASS":
            verdict = Verdict.PASS
        elif verdict_raw == "WARNING":
            verdict = Verdict.PASS if self._accept_warning else Verdict.INCONCLUSIVE
        elif verdict_raw == "FAIL":
            verdict = Verdict.FAIL
        else:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=digest,
                reason=f"wfo.json verdict={verdict_raw!r} no reconocido",
            )

        concentration = payload.get("fold_profit_concentration")
        share = concentration.get("max_profitable_fold_share") if isinstance(concentration, dict) else None
        if self._max_fold_profit_share is not None:
            try:
                if concentration is not None and not isinstance(concentration, dict):
                    raise ValueError("invalid WFO concentration")
                share = _wfo_concentration(
                    payload.get('folds'), share,
                    has_reported=isinstance(concentration, dict) and 'max_profitable_fold_share' in concentration,
                )
            except ValueError as exc:
                return engine_error_result(gate_id=self.gate_id, ctx=ctx, artifact_path=str(path),
                                           artifact_sha256=digest, reason=str(exc))
            if verdict != Verdict.FAIL:
                if share is None:
                    verdict = Verdict.INCONCLUSIVE
                elif share > self._max_fold_profit_share:
                    verdict = Verdict.FAIL

        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=verdict,
            artifact_path=str(path),
            artifact_sha256=digest,
            details={
                "max_profitable_fold_share": share,
                "folds": ([{"oos_metrics": {"total_pnl": fold["oos_metrics"]["total_pnl"]}}
                           for fold in payload["folds"]]
                          if self._max_fold_profit_share is not None else None),
                "max_fold_profit_share": self._max_fold_profit_share,
                "wfo_verdict": verdict_raw,
                "accept_warning_opt_in": self._accept_warning,
                "oos_profitable_count": payload.get("oos_profitable_count"),
                "median_decay_pct": payload.get("median_decay_pct"),
                "dsr": payload.get("dsr"),
            },
            produced_at_ms=ctx.now_ms,
        )


# ---------------------------------------------------------------------
# SENSITIVITY_PASSED -- fail-closed seam (spec, requerimiento dedicado).
# ---------------------------------------------------------------------


# DSR es el UNICO criterio de gating de `SENSITIVITY_PASSED` (Phase 7,
# calibracion del seam). Valor ALINEADO con `DSR_MIN` de
# `frontend/src/utils/robustnessVerdict.ts` -- NO es un numero inventado
# para este gate: el owner ya calibro y shippeo ese umbral para el mismo
# proposito (veredicto de robustez Familia A) en el Paso 6 Robustness UI, y
# ese modulo documenta la evidencia empirica de por que 0.6 es el punto de
# corte (`H4 (HIGH, fix R2, root fix)` en su docstring). Este gate reusa
# ESE valor en vez de inventar uno nuevo, y lo mantiene sincronizado via
# `backend_nautilus/tests/test_campaign_sensitivity_dsr_threshold.py`, que
# parsea el fuente TypeScript y compara byte a byte con esta constante --
# si algun dia divergen, ese test falla (nunca un drift silencioso entre
# las dos superficies).
DSR_MIN = 0.6


@dataclass(frozen=True)
class SensitivityThresholds:
    """Configuracion EXPLICITA del UNICO criterio de gating de
    `SENSITIVITY_PASSED` (spec "Sensitivity Threshold Configuration Is
    Explicit, Fail-Closed When Unset", actualizada en Phase 7 -- calibracion
    del seam). SIN default -- construirla exige que el caller declare
    `dsr_min` explicitamente (tipicamente `SensitivityThresholds(dsr_min=
    DSR_MIN)`, reusando la constante de este modulo), aunque el TIPO
    permite `None` para representar "sin configurar" (spec, escenario
    "Missing threshold configuration refuses to render a verdict" --
    `dsr_min=None` sigue siendo detectable y rehusado por `SensitivityGate`,
    nunca un default silencioso que deje pasar un gate no configurado).

    Phase 7 (calibracion, launch prompt "THE DECISION IS ALREADY MADE BY
    THE PROJECT"): DSR es ahora el UNICO criterio de gating -- bootstrap CI,
    Monte Carlo p-value y PBO se degradaron de "criterio" a "diagnostico"
    (ver docstring de `SensitivityGate` mas abajo para el porque de cada
    uno, citando el modulo `stats/*` que lo prueba). Este dataclass YA NO
    trae `bootstrap_pnl_ci_low_min`/`mc_p_value_max`/`pbo_max` -- esos tres
    nunca tuvieron un umbral calibrado (el proposal los dejaba abiertos) y
    ahora nunca lo necesitan, porque no gatean."""

    dsr_min: float | None


def _thresholds_incomplete(t: "SensitivityThresholds") -> bool:
    return t.dsr_min is None


def _diagnostic_entry(value: Any, *, reason: str) -> dict[str, Any]:
    """Entrada de `details["criteria"]` para un criterio DEGRADADO a
    diagnostico (Phase 7) -- nunca participa de `any_failed`/
    `any_inconclusive`. `status` es SIEMPRE el literal `"DIAGNOSTIC"`
    (nunca PASS/FAIL/INCONCLUSIVE) para que `reporting.py::_recompute_
    verdict` pueda distinguir estructuralmente "esto no gatea" de "esto
    gateo y esta es su conclusion", sin tener que leer `reason`."""

    return {"status": "DIAGNOSTIC", "value": value, "reason": reason}


_BOOTSTRAP_NOT_GATING_REASON = (
    "bootstrap CI is anti-conservative: i.i.d. resampling destroys serial "
    "autocorrelation, so the interval is narrower than reality (see "
    "stats/bootstrap.py G3) -- diagnostic only, never a gate input"
)
_MC_NOT_GATING_REASON = (
    "Monte Carlo p_value permutes trade ORDER, not values; Sharpe is "
    "order-invariant, so the headline figure is about max-drawdown path "
    "shape, not about whether an edge exists (see stats/montecarlo.py) -- "
    "diagnostic only, never a gate input"
)
_PBO_NOT_GATING_REASON = (
    "PBO here is a single_config_diagnostic (IS/OOS Sharpe degradation "
    "proxy over ONE strategy), not Bailey CSCV PBO -- proven empirically to "
    "swing 0->1 purely by changing which anchor block is used, std~0.16-0.34 "
    "depending on the sub-sampling scheme (see stats/pbo.py); a trustworthy "
    "PBO needs the optimizer's multi-config trial matrix (Familia B / "
    "Bailey CSCV) -- diagnostic only, never a gate input"
)


class SensitivityGate:
    """`SENSITIVITY_PASSED` (spec, requerimiento dedicado): `robustness.json`
    NO trae un campo de veredicto propio (exploration.md § A) -- este gate
    DEFINE la logica de veredicto sobre el umbral configurado
    (`SensitivityThresholds.dsr_min`), evaluado contra la estadistica YA
    calculada por Familia A (`overfit_stats.dsr`).

    Phase 7 (calibracion del seam, launch prompt "THE DECISION IS ALREADY
    MADE BY THE PROJECT" -- alinear con la politica YA shippeada, no
    inventar una nueva): DSR es el UNICO criterio de gating, mismo criterio
    y misma direccion de comparacion que `frontend/src/utils/
    robustnessVerdict.ts::verdict()` (`PASS` sii `dsr > DSR_MIN`,
    ESTRICTAMENTE mayor -- el propio umbral NO pasa, mismo limite que la UI
    documenta). Los otros tres campos que `robustness.json` expone
    (`bootstrap.pnl_ci_low`, `montecarlo.p_value`, `overfit_stats.pbo`) se
    siguen registrando en `details["criteria"]` como evidencia (el reporte y
    la UI ya los muestran), pero como DIAGNOSTICOS -- nunca deciden
    PASS/FAIL/INCONCLUSIVE:

    - **PBO** (`overfit_stats.pbo`): `pbo_status="single_config_diagnostic"`
      (ver `stats/pbo.py`) -- NO es la probabilidad Bailey CSCV completa,
      es un proxy de degradacion IS->OOS de UNA sola configuracion, probado
      empiricamente en el modulo a oscilar 0->1 solo por cambiar el bloque
      ancla del sub-muestreo. Un PBO confiable necesita la matriz de
      trials del optimizador (Familia B), que este seam no tiene. Esta fue
      la razon RAIZ (H4) por la que el frontend ya la saco del veredicto.
    - **Bootstrap CI** (`bootstrap.pnl_ci_low`): resampling i.i.d. destruye
      la autocorrelacion serial de los trades -- el intervalo resultante es
      ANTI-CONSERVADOR (mas angosto que la incertidumbre real), documentado
      en `stats/bootstrap.py` G3.
    - **Monte Carlo p-value** (`montecarlo.p_value`): permuta el ORDEN de
      los trades, no sus valores -- el Sharpe es invariante al orden, asi
      que el p-value headline mide la forma del path de max-drawdown, no
      si existe un edge real (`stats/montecarlo.py`).

    Umbral ausente o incompleto (`dsr_min is None`) -> `ThresholdsNot
    Configured` (spec, escenario "Missing threshold configuration refuses
    to render a verdict") -- el gate se rehusa ANTES de leer el artefacto,
    igual que antes de Phase 7. `robustness.json` estampa `strategy_
    yaml_sha256` desde el gap-fix posterior a Phase 7 (`scripts/
    run_robustness.py::_strategy_yaml_sha256_from_metrics`, propaga el hash
    del `metrics.json` fuente -- ver docstring de modulo); un artefacto
    generado ANTES de ese fix, o cuyo `metrics.json` fuente carece del
    campo, sigue sin el hash -- mismo fail-closed seam que WFO/
    backtest_gates.py para gates downstream de MINTED contra artefactos
    viejos (documentado en el docstring de modulo).

    Guard de ventana (Finding A, judgment day round 1 de fix -- WARNING):
    este gate toma un `CampaignStore` y valida `robustness.json["run"]
    ["date_from"/"date_to"]` contra la reserva OOS de la campana via
    `store.assert_window_is_in_sample`, ANTES de derivar cualquier
    veredicto -- mismo guard que `WfoGate` ya aplica a `wfo.json`. Antes de
    este fix, `SensitivityGate` no tomaba store y nunca llamaba ese guard:
    un `robustness.json` calculado sobre un backtest que solapaba la
    ventana OOS reservada podia rendir un PASS con datos reservados,
    derrotando la disciplina de una sola mirada -- inalcanzable hasta el
    gap-fix de `strategy_yaml_sha256` en `scripts/run_robustness.py`
    (antes de ese fix, el content-bind ya rehusaba TODO `robustness.json`
    real), y activado por ese mismo fix.

    DSR ausente/`None`/NaN/no-numerico (p.ej. `n_trades < 3`, ver
    `stats/dsr.py`'s honest floor) -> `INCONCLUSIVE`, NUNCA `FAIL` -- un
    candidato cuyo DSR es incomputable no se rechaza terminalmente, mismo
    tratamiento que `robustnessVerdict.ts`'s `INSUFFICIENT` y la regla
    propia de la capa de campana de que INCONCLUSIVE nunca causa una
    transicion."""

    gate_id = "sensitivity"

    def __init__(
        self, store: CampaignStore, thresholds: SensitivityThresholds | None
    ) -> None:
        self._store = store
        self._thresholds = thresholds

    def evaluate(self, ctx: GateContext, *, robustness_json_path: str, artifact_bytes: bytes | None = None) -> GateResult:
        if self._thresholds is None or _thresholds_incomplete(self._thresholds):
            raise ThresholdsNotConfigured(
                f"campaign_id={ctx.campaign_id!r}: SensitivityThresholds "
                f"ausente o incompleta -- SENSITIVITY_PASSED se rehusa a "
                f"renderizar un veredicto (spec 'fail-closed when unset')"
            )
        t = self._thresholds

        path = Path(robustness_json_path)
        if artifact_bytes is None:
            payload = read_json_artifact(path)
            digest = sha256_file(path) if payload is not None else None
        else:
            try:
                payload = json.loads(artifact_bytes)
                if not isinstance(payload, dict):
                    payload = None
            except (ValueError, UnicodeError):
                payload = None
            digest = hashlib.sha256(artifact_bytes).hexdigest() if payload is not None else None
        if payload is None:
            return engine_error_result(
                gate_id=self.gate_id,
                ctx=ctx,
                artifact_path=str(path),
                artifact_sha256=None,
                reason="robustness.json ausente, no legible, o no es JSON valido",
            )

        # Content-bind INCONDICIONAL (Finding D) -- ver docstring de
        # `WfoGate.evaluate` arriba, mismo razonamiento.
        assert_content_bound(
            artifact_path=str(path),
            stored_hash=payload.get("strategy_yaml_sha256"),
            expected_yaml_sha256=ctx.minted_yaml_sha256,
        )

        # Guard de ventana (Finding A, judgment day round 1 de fix --
        # WARNING): `robustness.json["run"]` (`RunIdentity`, via
        # `dataclasses.asdict(report)` en `scripts/run_robustness.py`)
        # declara `date_from`/`date_to` -- la ventana de backtest que el
        # artefacto en verdad corrio. Antes de derivar CUALQUIER veredicto,
        # este gate la valida contra la reserva OOS congelada de la
        # campana, mismo guard que `WfoGate.evaluate` ya aplica a
        # `wfo.json` (spec `campaign-oos-onelook`, escenario "Every
        # WFO/robustness/scenario fold stays within the IS window"). Un
        # `run` ausente/mal formado se rehusa fail-closed via
        # `assert_window_is_in_sample` (que no asume "sin overlap" ante una
        # ventana no legible).
        run = payload.get("run")
        if not isinstance(run, dict) or any(run.get(key) != value for key, value in {
            "execution_mode": "nautilus_trade_fill",
            "validation_status": "VALIDATED",
            "strategy": ctx.strategy_name,
        }.items()):
            return engine_error_result(
                gate_id=self.gate_id, ctx=ctx, artifact_path=str(path),
                artifact_sha256=digest, reason="robustness run is not a validated candidate Replay",
            )
        run_from = run.get("date_from") if isinstance(run, dict) else None
        run_to = run.get("date_to") if isinstance(run, dict) else None
        self._store.assert_window_is_in_sample(
            campaign_id=ctx.campaign_id,
            window_from=run_from,
            window_to=run_to,
        )

        criteria: dict[str, Any] = {}

        overfit = payload.get("overfit_stats")
        dsr = overfit.get("dsr") if isinstance(overfit, dict) else None
        # Finding G (judgment day round 1 de fix -- SUGGESTION): `bool` es
        # subclase de `int` en Python, asi que `isinstance(True, (int,
        # float))` es `True` -- un `dsr` JSON `true`/`false` (nunca
        # producido por `OverfitStats.dsr: float | None`, pero el contrato
        # de este gate documenta "no-numerico -> INCONCLUSIVE" en terminos
        # literales) gateaba como numerico (`True > 0.6` -> PASS) en vez de
        # rehusarse. `bool` se excluye explicitamente para que el contrato
        # sea literal, aunque sea inalcanzable con artefactos genuinos.
        dsr_numeric = (
            isinstance(dsr, (int, float))
            and not isinstance(dsr, bool)
            and not (isinstance(dsr, float) and math.isnan(dsr))
        )
        if not dsr_numeric:
            criteria["dsr"] = {"status": "INCONCLUSIVE", "value": dsr}
            verdict = Verdict.INCONCLUSIVE
        else:
            # Misma direccion de comparacion y mismo umbral que
            # `robustnessVerdict.ts::verdict()`: PASS sii `dsr > dsr_min`
            # (ESTRICTAMENTE mayor -- el propio umbral cae en REJECT).
            passed = dsr > t.dsr_min
            criteria["dsr"] = {
                "status": "PASS" if passed else "FAIL",
                "value": dsr,
                "bound": t.dsr_min,
            }
            verdict = Verdict.PASS if passed else Verdict.FAIL

        # Diagnosticos (Phase 7) -- se registran siempre que el artefacto
        # los traiga, pero NUNCA participan del veredicto de arriba.
        bootstrap = payload.get("bootstrap")
        pnl_ci_low = bootstrap.get("pnl_ci_low") if isinstance(bootstrap, dict) else None
        criteria["bootstrap_pnl_ci_low"] = _diagnostic_entry(
            pnl_ci_low, reason=_BOOTSTRAP_NOT_GATING_REASON
        )

        montecarlo = payload.get("montecarlo")
        p_value = montecarlo.get("p_value") if isinstance(montecarlo, dict) else None
        criteria["mc_p_value"] = _diagnostic_entry(p_value, reason=_MC_NOT_GATING_REASON)

        pbo = overfit.get("pbo") if isinstance(overfit, dict) else None
        criteria["pbo"] = _diagnostic_entry(pbo, reason=_PBO_NOT_GATING_REASON)

        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=verdict,
            artifact_path=str(path),
            artifact_sha256=digest,
            details={"criteria": criteria},
            produced_at_ms=ctx.now_ms,
        )


# ---------------------------------------------------------------------
# SCENARIOS_PASSED -- reusa check_robustness_receipt DIRECTO.
# ---------------------------------------------------------------------

# Mismo default que `robustness_gate._ROBUSTNESS_RECEIPT_MAX_AGE_DAYS_DEFAULT`
# (privado en ese modulo) -- ver docstring de `ScenariosGate` (Finding F).
_SCENARIOS_RECEIPT_MAX_AGE_DAYS_DEFAULT = 30.0


class ScenariosGate:
    """`SCENARIOS_PASSED` (spec "SCENARIOS_PASSED"): invoca DIRECTO
    `backend_nautilus.live.robustness_gate.check_robustness_receipt` --
    "la exact semantics de `check_robustness_receipt`, reused rather than
    re-implemented" (design.md D-5). `PASS` si `check_robustness_receipt`
    no levanta; `FAIL` si levanta `RobustnessReceiptRejected` Y al menos un
    candidato meta-matcheado/content-bindeado/fresco fallo la POLITICA de
    veredicto (`bound_fresh_verdicts` no vacio -- evidencia CURRENTE de que
    ESTE YAML fallo Fase C); `INCONCLUSIVE` si no hay evidencia fresca en
    absoluto (ausencia/staleness/hash-mismatch -- nunca se interpreta como
    FAIL, seria penalizar al candidato por no haber corrido scenarios
    todavia).

    Guard de ventana (Finding G, judgment day round de fix -- CRITICAL):
    `check_robustness_receipt` NUNCA expone la ventana (`run.date_from`/
    `run.date_to`) del receipt que termina aceptando -- por eso, ANTES de
    delegarle la decision, este gate escanea DIRECTAMENTE cualquier
    `scenarios.json` meta-matcheado (y content-bindeado, si `ctx.minted_
    yaml_sha256` esta seteado) bajo `results_root` y valida su ventana
    contra la reserva OOS via `store.assert_window_is_in_sample` -- mismo
    guard que `WfoGate` ya aplica a `wfo.json`. Se aplica a TODO candidato
    relevante encontrado, no solo al que eventualmente decida el veredicto
    (`check_robustness_receipt` no revela cual fue el ganador), asi el
    guard nunca puede beneficiarse de un artefacto con ventana overlapping
    OOS aunque otro candidato mas nuevo termine ganando el veredicto.

    Content-bind INCONDICIONAL (Finding A, judgment day round 2 de fix --
    CRITICAL): SCENARIOS_PASSED es downstream de MINTED -- `ctx.minted_
    yaml_sha256 is None` se trata IGUAL que un hash ausente en el artefacto
    (contrato documentado en `gates.base.GateContext`), NUNCA como "sin
    chequeo". La ronda 1 de fix quito el `if ctx.minted_yaml_sha256 is not
    None:` de los otros cinco gates downstream de MINTED (Cribado/Replay/
    Oos/Wfo/Sensitivity) pero dejo ESTE gate intacto: con `strategy_yaml_
    sha256s=None`, `check_robustness_receipt` desactiva el content-bind
    ENTERO (`yaml_check_requested = False`), asi que cualquier
    `scenarios.json` que matcheara SOLO por `meta.strategy` decidia el
    veredicto sin importar su hash (o su ausencia) -- el hueco llegaba
    hasta `ApprovedForPaperGate`, la frontera de promocion a paper/testnet.
    `evaluate()` ahora rehusa con `ContentMismatchError` ANTES de tocar
    disco cuando `ctx.minted_yaml_sha256 is None`, exactamente el mismo
    tratamiento que un hash faltante.

    `max_age_days` explicito (Finding F, judgment day round 2 de fix --
    SUGGESTION): antes se dejaba en `None`, y `check_robustness_receipt`
    lo resolvia desde la variable de entorno `ROBUSTNESS_RECEIPT_MAX_
    AGE_DAYS` -- un canal de configuracion implicito dentro de la
    evaluacion del gate, que `LatencyGate` deliberadamente evita (ver su
    propio docstring). Ahora es un parametro explicito del constructor
    (con default documentado, mismo valor que el default de
    `robustness_gate.py`), asi que el veredicto del gate no depende del
    entorno ambiente."""

    gate_id = "scenarios"

    def __init__(
        self,
        store: CampaignStore,
        *,
        accept_caution: bool,
        max_age_days: float = _SCENARIOS_RECEIPT_MAX_AGE_DAYS_DEFAULT,
    ) -> None:
        self._store = store
        self._accept_caution = accept_caution
        self._max_age_days = max_age_days

    def _assert_candidate_windows_in_sample(
        self, ctx: GateContext, results_root: str
    ) -> None:
        # PRECONDICION: solo se llama desde `evaluate()` DESPUES del guard
        # de None (Finding A) -- `ctx.minted_yaml_sha256` esta garantizado
        # no-None aca, asi que el content-bind de abajo es INCONDICIONAL.
        root = Path(results_root)
        if not root.is_dir():
            return
        for cand in sorted(root.glob(f"scenarios_{ctx.strategy_name}_*")):
            receipt_path = cand / "scenarios.json"
            payload = read_json_artifact(receipt_path)
            if payload is None:
                continue
            meta = payload.get("meta")
            if not isinstance(meta, dict) or meta.get("strategy") != ctx.strategy_name:
                continue
            try:
                assert_content_bound(
                    artifact_path=str(receipt_path),
                    stored_hash=meta.get("strategy_yaml_sha256"),
                    expected_yaml_sha256=ctx.minted_yaml_sha256,
                )
            except ContentMismatchError:
                # No pertenece (con confianza) a este candidato -- no es
                # evidencia sobre la que este guard deba pronunciarse.
                continue
            run = payload.get("run")
            run_from = run.get("date_from") if isinstance(run, dict) else None
            run_to = run.get("date_to") if isinstance(run, dict) else None
            self._store.assert_window_is_in_sample(
                campaign_id=ctx.campaign_id,
                window_from=run_from,
                window_to=run_to,
            )

    def evaluate(self, ctx: GateContext, *, results_root: str = "results") -> GateResult:
        # Finding A: gate downstream de MINTED invocado con hash minteado
        # ausente se rehusa ANTES de tocar disco -- mismo tratamiento que
        # un hash faltante en el artefacto (nunca "sin chequeo").
        if ctx.minted_yaml_sha256 is None:
            raise ContentMismatchError(
                f"campaign_id={ctx.campaign_id!r}: SCENARIOS_PASSED es "
                f"downstream de MINTED -- ctx.minted_yaml_sha256 ausente se "
                f"trata igual que un hash faltante en el artefacto, nunca "
                f"como 'sin chequeo'"
            )
        self._assert_candidate_windows_in_sample(ctx, results_root)
        now_s = ctx.now_ms / 1000.0
        bound_artifact_path: str | None = None
        bound_artifact_sha256: str | None = None
        root = Path(results_root)
        if root.is_dir():
            for candidate in sorted(root.glob(f"scenarios_{ctx.strategy_name}_*")):
                receipt_path = candidate / "scenarios.json"
                payload = read_json_artifact(receipt_path)
                meta = payload.get("meta") if isinstance(payload, dict) else None
                if isinstance(meta, dict) and meta.get("strategy") == ctx.strategy_name:
                    try:
                        assert_content_bound(
                            artifact_path=str(receipt_path),
                            stored_hash=meta.get("strategy_yaml_sha256"),
                            expected_yaml_sha256=ctx.minted_yaml_sha256,
                        )
                    except ContentMismatchError:
                        continue
                    bound_artifact_path = str(receipt_path)
                    bound_artifact_sha256 = sha256_file(receipt_path)
                    break
        try:
            check_robustness_receipt(
                ctx.strategy_name,
                results_root,
                accept_caution=self._accept_caution,
                max_age_days=self._max_age_days,
                now=now_s,
                lane="campaign",
                strategy_yaml_sha256s=frozenset({ctx.minted_yaml_sha256}),
            )
        except RobustnessReceiptRejected as exc:
            verdict = Verdict.FAIL if exc.bound_fresh_verdicts else Verdict.INCONCLUSIVE
            return GateResult(
                gate_id=self.gate_id,
                campaign_id=ctx.campaign_id,
                candidate_id=ctx.candidate_id,
                verdict=verdict,
                artifact_path=bound_artifact_path,
                artifact_sha256=bound_artifact_sha256,
                details={
                    "best_verdict": exc.best_verdict,
                    "bound_fresh_verdicts": list(exc.bound_fresh_verdicts),
                    "accept_caution_opt_in": self._accept_caution,
                    "message": exc.message,
                },
                produced_at_ms=ctx.now_ms,
            )

        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=Verdict.PASS,
            artifact_path=bound_artifact_path,
            artifact_sha256=bound_artifact_sha256,
            details={"accept_caution_opt_in": self._accept_caution},
            produced_at_ms=ctx.now_ms,
        )


# ---------------------------------------------------------------------
# LATENCY_PASSED -- espejo deliberado de _check_latency_receipt.
# ---------------------------------------------------------------------

_LATENCY_RECEIPT_MAX_AGE_DAYS_DEFAULT = 30.0
_LATENCY_RECEIPT_FUTURE_SKEW_TOLERANCE_S = 60.0


class LatencyGate:
    """`LATENCY_PASSED` (spec "LATENCY_PASSED"): espejo de
    `run_live_nautilus.py::_check_latency_receipt` -- ver docstring de
    modulo para por que es un espejo (mismos helpers reusados de
    `robustness_gate.py`) y no un import directo. `PASS` requiere un
    `summary.json` con `verdict.passes_latency_gate == True`, meta-matcheado
    por `meta.strategy`, content-bindeado por `meta.strategy_yaml_sha256`
    contra `ctx.minted_yaml_sha256`, y fresco (`meta.generated_at` dentro de
    `max_age_days`, sin fallback a mtime -- a diferencia del original, este
    espejo exige `generated_at` SIEMPRE: un `campaign/` no debe confiar en
    mtime, que es touch/copy-renovable). `FAIL` SOLO si se encuentra al
    menos un receipt GENUINAMENTE bindeado (meta-matcheado, content-
    bindeado, fresco) que no pasa la politica de veredicto -- evidencia
    CURRENTE de que este candidato fallo latencia; `INCONCLUSIVE` si ningun
    receipt llega tan lejos (ausencia, hash mismatch, expirado, o
    `generated_at` no parseable son TODOS "no evidencia", nunca "evidencia
    de fallo").

    Orden de chequeos (Finding F, judgment day round de fix -- CRITICAL):
    ANTES, `any_meta_matched` se marcaba con solo el match de nombre, y un
    mismatch de content-bind se tragaba con un `except Exception` desnudo --
    asi que un receipt ganado por OTRO YAML (hash distinto), o uno
    expirado/futuro-fechado/no-parseable, terminaba mapeando a `Verdict.FAIL`
    (rechazo terminal) en vez de `INCONCLUSIVE`. Ahora el orden es
    meta-match -> content-bind -> frescura -> SOLO ENTONCES se lee
    `passes_latency_gate` -- espejo de la politica de `ScenariosGate` en
    este mismo archivo. `ContentMismatchError` se captura especificamente,
    nunca con un `except Exception` generico.

    Content-bind INCONDICIONAL (Finding A, judgment day round 2 de fix --
    CRITICAL): igual que `ScenariosGate` arriba, este gate es downstream de
    MINTED -- `ctx.minted_yaml_sha256 is None` se trataba antes como "sin
    chequeo" (el `if ctx.minted_yaml_sha256 is not None:` que envolvia la
    UNICA llamada a `assert_content_bound`), dejando que CUALQUIER
    `summary.json` meta-matcheado por nombre, sin importar su hash (o su
    ausencia), decidiera el veredicto. `evaluate()` ahora rehusa con
    `ContentMismatchError` ANTES de escanear `results_root` cuando `ctx.
    minted_yaml_sha256 is None` -- mismo tratamiento que un hash faltante en
    el artefacto."""

    gate_id = "latency"

    def __init__(self, *, max_age_days: float = _LATENCY_RECEIPT_MAX_AGE_DAYS_DEFAULT) -> None:
        self._max_age_days = max_age_days

    def evaluate(
        self, ctx: GateContext, *, results_root: str = "results/latency_stress"
    ) -> GateResult:
        # Finding A: gate downstream de MINTED invocado con hash minteado
        # ausente se rehusa ANTES de tocar disco -- mismo tratamiento que
        # un hash faltante en el artefacto (nunca "sin chequeo").
        if ctx.minted_yaml_sha256 is None:
            raise ContentMismatchError(
                f"campaign_id={ctx.campaign_id!r}: LATENCY_PASSED es "
                f"downstream de MINTED -- ctx.minted_yaml_sha256 ausente se "
                f"trata igual que un hash faltante en el artefacto, nunca "
                f"como 'sin chequeo'"
            )
        root = Path(results_root)
        now_s = ctx.now_ms / 1000.0
        max_age_s = self._max_age_days * 86400.0

        # Solo pasa a `True` para un receipt GENUINAMENTE bindeado
        # (meta-match + content-bind + frescura) que aun asi no paso
        # `passes_latency_gate` -- la unica condicion que legitimamente
        # produce `Verdict.FAIL`.
        any_bound_fresh_but_failing = False
        best_reason = "no summary.json found under results_root"
        best_artifact_path: str | None = None
        best_artifact_sha256: str | None = None

        if root.is_dir():
            for cand in sorted(root.glob(f"{ctx.strategy_name}_*")):
                summary_path = cand / "summary.json"
                payload = read_json_artifact(summary_path)
                if payload is None:
                    continue
                meta = payload.get("meta")
                if not isinstance(meta, dict) or meta.get("strategy") != ctx.strategy_name:
                    continue

                try:
                    assert_content_bound(
                        artifact_path=str(summary_path),
                        stored_hash=meta.get("strategy_yaml_sha256"),
                        expected_yaml_sha256=ctx.minted_yaml_sha256,
                    )
                except ContentMismatchError:
                    best_reason = f"{summary_path}: content-bind mismatch"
                    continue

                produced_ts = _parse_receipt_generated_at(meta.get("generated_at"))
                if produced_ts is None:
                    best_reason = f"{summary_path}: no parseable meta.generated_at"
                    continue
                age_s = now_s - produced_ts
                if age_s < -_LATENCY_RECEIPT_FUTURE_SKEW_TOLERANCE_S:
                    best_reason = f"{summary_path}: future-dated receipt"
                    continue
                if age_s > max_age_s:
                    best_reason = f"{summary_path}: expired (age={age_s / 86400.0:.2f}d)"
                    continue

                best_artifact_path = str(summary_path)
                best_artifact_sha256 = sha256_file(summary_path)

                # Genuinamente bindeado y fresco -- recien ACA se lee el
                # veredicto real del receipt (Finding F).
                verdict_block = payload.get("verdict")
                passes = (
                    isinstance(verdict_block, dict)
                    and verdict_block.get("passes_latency_gate") is True
                )
                if passes:
                    digest = sha256_file(summary_path)
                    return GateResult(
                        gate_id=self.gate_id,
                        campaign_id=ctx.campaign_id,
                        candidate_id=ctx.candidate_id,
                        verdict=Verdict.PASS,
                        artifact_path=str(summary_path),
                        artifact_sha256=digest,
                        details={"age_days": age_s / 86400.0},
                        produced_at_ms=ctx.now_ms,
                    )

                any_bound_fresh_but_failing = True
                best_reason = f"{summary_path}: passes_latency_gate is not True"

        verdict = Verdict.FAIL if any_bound_fresh_but_failing else Verdict.INCONCLUSIVE
        return GateResult(
            gate_id=self.gate_id,
            campaign_id=ctx.campaign_id,
            candidate_id=ctx.candidate_id,
            verdict=verdict,
            artifact_path=best_artifact_path,
            artifact_sha256=best_artifact_sha256,
            details={
                "reason": best_reason,
                "any_bound_fresh_but_failing": any_bound_fresh_but_failing,
            },
            produced_at_ms=ctx.now_ms,
        )
