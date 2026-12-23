"""Driver de composicion (design.md D-8; spec `campaign-gate-contract` +
`campaign-oos-onelook`): lleva UN candidato de campana YA MINTEADO a traves
de la escalera de evaluacion post-MINTED (`CRIBADO_PASSED` -> `REPLAY_PASSED`
-> `WFO_PASSED` -> `SENSITIVITY_PASSED` -> `SCENARIOS_PASSED` ->
`LATENCY_PASSED` -> `OOS_PASSED` -> `APPROVED_FOR_PAPER`) hasta un outcome
terminal, COMPONIENDO lo que ya existe (Fases 1-3) -- nunca reimplementa
persistencia, guards ni logica de gate.

`CampaignDriver` es la UNICA pieza de este paquete autorizada a:
- spawnear subprocesos reales (via `JobManager`/`resolve_nautilus_python`,
  `backend_nautilus/api/_subprocess_job.py`, FUERA de `campaign/`) -- ningun
  otro modulo de `campaign/` lo hace, y este modulo NUNCA implementa un
  segundo job-store (el store en memoria de `JobManager` es explicitamente
  volatil -- se pierde en un restart -- que es precisamente por que este
  driver persiste TODO outcome real en las tablas de campana antes de
  devolver el control).
- importar `yaml` (parsea la YAML que esta por mintear, para el cierre
  PARCIAL del gap D-8 de `params_sha256` -- ver `mint_candidate()`).

ALCANCE EXPLICITO DE ESTE SLICE (documentado, no oculto):
- `advance()`/`resume()` operan SOLO desde `MINTED` en adelante. El tramo
  pre-MINTED (`IDEA`->`GENERATED`->`STATIC_VALIDATED`->`SMOKE_PASSED`->
  `SEMANTIC_VERIFIED`->`MINTED`) mezcla gates de Fase 2
  (`authoring.StaticValidationGate`/`SemanticVerificationGate`, firma
  distinta al Protocol `Gate` de `gates/base.py`) con el `SmokeGate` de
  Fase 3 -- orquestar ESE tramo es responsabilidad de un caller de mas alto
  nivel (un futuro front-end/CLI de autoria), no de este driver. Este modulo
  SI expone `mint_candidate()` (el ultimo paso del tramo pre-MINTED) porque
  ese es exactamente el punto donde el gap D-8 solo puede cerrarse aca.
- `advance()`/`resume()` despachan los gates paper, testnet y
  approved_for_real como evaluacion de evidencia existente solamente;
  nunca lanzan sesiones ni arman mainnet. Los gates tienen evaluacion implementada:
  `PaperParityGate` devuelve `PASS`/`FAIL`/`INCONCLUSIVE` segun paridad;
  `TestnetEvidenceGate` devuelve `PASS`/`INCONCLUSIVE` con politica
  explicita (`min_sessions`, `max_age_days`) y referencias de sesiones
  ligadas al candidato/YAML. Solo la ausencia de politica dispara
  `GateContractNotDefined`; no es un rechazo permanente. El despacho
  del stage testnet pasa `StageInputs.candidate_evidence_path`,
  `sessions_root`, `testnet_min_sessions` y `testnet_max_age_days` al gate;
  eso no lanza sesiones ni habilita mainnet.
- Spawning REAL de subprocess esta implementado para los CLIs VERIFICADOS
  linea-por-linea: `scripts/run_backtest_nautilus.py` (SMOKE queda fuera del
  alcance de `advance()`, pero CRIBADO/REPLAY/OOS comparten el mismo CLI),
  `scripts/run_wfo_nautilus.py`, y -- desde Phase 8 de este cambio
  (`campaign-governance-layer`) -- `scripts/run_robustness.py`
  (`SENSITIVITY_PASSED`, ver `_spawn_robustness` mas abajo).
  CORRECCION (judgment-day round 1, GRUPO A): la afirmacion original de
  "VERIFICADOS linea-por-linea" era falsa para `run_backtest_nautilus.py` --
  `JobManager.spawn()` (`_subprocess_job.py`) le agrega `--yes` a TODO
  comando spawneado, pero ese CLI no definia esa flag, asi que argparse
  abortaba con exit 2 ANTES de ejecutar nada: CRIBADO/REPLAY/OOS nunca
  pudieron avanzar por el path real de spawn, solo via `StageInputs`
  provistos por el caller. Corregido agregando `--yes`/`-y` (no-op, mismo
  patron que `run_wfo_nautilus.py`/`run_scenarios_nautilus.py`) a
  `scripts/run_backtest_nautilus.py::_parse_args`. El contrato de argv esta
  ahora pineado por un test dedicado
  (`backend_nautilus/tests/test_campaign_driver_argv_contract.py`) que
  importa el parser REAL de cada CLI (`_parse_args`) y confirma que acepta
  el argv exacto que `_spawn_backtest`/`_spawn_wfo` construyen, sin correr
  ningun subprocess -- los 51 tests de driver pre-existentes NUNCA lo
  hubieran detectado porque todos sustituyen `_FakeJobManager`, que fabrica
  el artefacto sin pasar por un parser real.
  `SENSITIVITY_PASSED` (`scripts/run_robustness.py`) era el UNICO stage
  post-MINTED sin spawn real hasta Phase 8 de este cambio
  (`campaign-governance-layer`): `advance()` exigia que el caller proveyera
  `StageInputs.robustness_json_path` de una corrida ya hecha fuera de banda,
  o rehusaba con `EngineSpawnNotImplementedError`. Phase 8 cierra ese hueco
  -- `scripts/run_robustness.py::_parse_args` gano el mismo `--yes`/`-y`
  no-op (este CLI tampoco tiene prompt interactivo, igual que
  `run_backtest_nautilus.py`), pineado por el MISMO test de contrato de argv
  (`test_campaign_driver_argv_contract.py`, extendido con una clase
  dedicada para `_spawn_robustness`). El insumo del analisis (`--input
  <results dir>`) SIEMPRE viene de la corrida REPLAY (la fiel
  `nautilus_trade_fill`, CLAUDE.md "Cribado NUNCA para PnL/WR") -- NUNCA de
  Cribado: `_resolve_replay_results_dir` toma `StageInputs.replay_
  results_dir` si el caller lo proveyo, o reconstruye el directorio desde
  la fila PASS ya persistida de `campaign_gate_results` para
  `gate_id="replay"` de ESTE candidato (`Path(artifact_path).parent`, ya
  que `ReplayGate.evaluate` siempre estampa `artifact_path=str(<results_
  dir>/metrics.json)`); si ninguna de las dos fuentes existe, rehusa
  fail-loud con `SensitivityReplayResultsDirUnavailableError` en vez de
  adivinar o caer silenciosamente al directorio de otro stage. `--n-trials`
  es obligatorio cuando corre DSR. Si el caller omite el valor, se usa
  `max(2, ledger trials)`; un override menor que el ledger o que 2 se
  rehusa antes de spawnear. Un caller que
  provea `StageInputs.robustness_json_path` explicito sigue evitando el
  spawn por completo (comportamiento sin cambio).
  `SCENARIOS_PASSED`/`LATENCY_PASSED`/`APPROVED_FOR_PAPER` NUNCA spawnean --
  esos tres gates de Fase 3 ya estan disenados para escanear `results_root`
  por un receipt YA PRODUCIDO (mismo patron que
  `robustness_gate.py::check_robustness_receipt`), consistente con como se
  shippearon en Fase 3.
- `min_trades` (Task 9.1, `campaign-governance-layer`): el owner declara un
  numero minimo de trades en `StrategyBrief.min_trades`
  (`campaign/authoring.py`), persistido verbatim en `campaigns.brief_json`.
  `_resolve_min_trades()` lo lee de vuelta (`store.get_campaign_full`) y lo
  pasa UNICAMENTE al stage REPLAY (`_evaluate_stage`, `gate_id ==
  "replay"`) como `ReplayGate.evaluate(..., min_trades=...)` -- el UNICO
  stage donde `total_trades` es un campo REAL y ya presente en
  `metrics.json`. CRIBADO nunca lo recibe (su conteo/PnL/WR es explicitamente
  NO confiable, CLAUDE.md "Cribado NUNCA para PnL/WR"). Correccion
  (judgment-day round 2, GRUPO B -- WARNING, docstring desactualizado):
  esta seccion decia que `_resolve_min_trades()` es "fail-SOFT a `None` en
  cualquier lectura fallida" -- eso dejo de ser cierto desde el Fix F de
  judgment-day round 1 (GRUPO F, ver el docstring propio del metodo mas
  abajo): hoy `None` significa UNICAMENTE "el owner no declaro un minimo"
  (`min_trades` ausente o `None` explicito en un `brief_json` bien
  formado). Cualquier otra falla de lectura (fila de campana ausente,
  `brief_json` no parseable, raiz no-objeto, o un `min_trades` presente
  pero mal tipado/no-positivo) levanta `CorruptCampaignBriefError`
  fail-LOUD -- nunca colapsa a `None`.

ANTI-`--use-nautilus-cache` (CLAUDE.md "Cribado NUNCA para PnL/WR" + spec
`campaign-gate-contract` "Exit Code Alone Is Never Trusted"): el flag de
cache SOLO puede llegar al cmd del CLI de backtest cuando `gate_id ==
"cribado"` -- ese booleano se DERIVA internamente de `gate_id`
(`_spawn_backtest`), nunca es un parametro que un caller externo de este
modulo pueda controlar. Ademas de esa derivacion estructural, un guard puro
y testeable de forma aislada (`_assert_no_cache_flag_for_stage`) revisa el
`cmd_args` ya construido ANTES de spawnear (defensa en profundidad), y la
implementacion real de spawn reusa el guard runtime YA EXISTENTE de
`JobManager.spawn()` (extendido en este slice con `allow_cache_flag: bool =
False`, default identico al comportamiento previo para los feeds WFO/
Scenarios -- ver `_subprocess_job.py`).

No lee reloj ni fuente aleatoria (spec `campaign-state-machine` "No Clock,
No Random Source Inside The Module", escaneo estructural `rglob` de
`test_campaign_states.py` que cubre TODO archivo bajo `campaign/`, incluido
este): `now_ms` es SIEMPRE del caller, igual que en `machine.py`/`store.py`.
El polling de un job en curso usa `asyncio.sleep` (nunca `time.sleep`) --
`asyncio` no esta en la lista de modulos prohibidos (`time`/`datetime`/
`random`) y no lee ningun reloj de pared para una decision de dominio o un
valor persistido, solo cede el event loop entre chequeos de
`job.status`.

REGLA DE IMPORTS (extension deliberada sobre design.md D-1 para este modulo,
UNICO en `campaign/` con este privilegio -- es el composition root, D-8):
`yaml`, `backend_nautilus.api._subprocess_job` (`JobManager`,
`resolve_nautilus_python`, `PROJECT_ROOT`, `TERMINAL_STATUSES`), `fastapi.
HTTPException` (SOLO para capturar -- nunca levantar -- lo que `JobManager.
spawn()` ya puede lanzar; ver GRUPO C, judgment-day round 1, y los docstrings
de `_spawn_backtest`/`_spawn_wfo` mas abajo), ademas de lo que ya usa el
resto del paquete (`contracts`, `errors`, `states`, `store`, `machine`,
`gates.*`, `authoring`). NUNCA `backend/`, `backend_nautilus/backtest/`,
`indicators/`, `signals/`, `nautilus_trader`.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Callable, Optional

import yaml
from fastapi import HTTPException

from backend_nautilus.api import _subprocess_job
from backend_nautilus.api._subprocess_job import (
    PROJECT_ROOT,
    TERMINAL_STATUSES,
    JobManager,
)
from backend_nautilus.campaign import authoring
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.verdicts import worst_verdict
from backend_nautilus.campaign.errors import (
    CacheFlagRefusedError,
    CampaignNotFound,
    CandidateAlreadyTerminalError,
    CandidateNotFound,
    CandidateNotMintedError,
    CorruptCampaignBriefError,
    CorruptPersistedState,
    MintedYamlParametersNotJsonSerializableError,
    MintedYamlParamsMismatchError,
    MintedYamlUnparseableError,
    SensitivityReplayResultsDirUnavailableError,
    UnknownStageError,
)
from backend_nautilus.campaign.gates.analysis_gates import (
    ScenariosGate,
    SensitivityGate,
    SensitivityThresholds,
    LatencyGate,
    WfoGate,
)
from backend_nautilus.campaign.gates.backtest_gates import (
    CribadoGate,
    OosGate,
    ReplayGate,
)
from backend_nautilus.campaign.gates.base import GateContext, engine_error_result
from backend_nautilus.campaign.gates.live_gates import (
    ApprovedForPaperGate,
    ApprovedForRealGate,
    PaperParityGate,
    TestnetEvidenceGate,
)
from backend_nautilus.campaign.machine import apply_gate_result, mint, SnapshotVerificationError
from backend_nautilus.campaign.maker_replay import is_maker_screening, maker_metrics, maker_replay_argv_for_strategy
from backend_nautilus.campaign.oat_policy import OAT_SKIPPED_DSR, oat_binding, replay_identity, verify_oat_artifact


def _load_strategy_dict(data):
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    return parse_strategy_dict(data)
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.funnel import FunnelNotReady, FunnelStore
from backend_nautilus.campaign.stage_runs import (StageRunStore, dual_replay_evidence_ref, verified_dual_replay,
    dual_wfo_evidence_ref, verified_dual_wfo, wfo_exit_model_matches)
from backend_nautilus.campaign.search_cost import IDENTITY_VERSION as SEARCH_IDENTITY_VERSION, SearchCostStore, execution_config_from_metrics, dispatch_trial_identity
from backend_nautilus.campaign.process_identity import ProbeError, SystemProcessProbe

SPAWNING_GATES = frozenset({"cribado", "replay", "oos", "wfo", "sensitivity"})

# Only inputs consumed by each gate participate in its durable plan binding.
_STAGE_INPUT_FIELDS = {
    "cribado": ("cribado_results_dir",),
    "replay": ("replay_results_dir",),
    "oos": ("oos_results_dir",),
    "wfo": ("wfo_json_path", "accept_wfo_warning", "wfo_max_fold_profit_share"),
    "sensitivity": ("robustness_json_path", "replay_results_dir", "sensitivity_n_trials", "sensitivity_thresholds"),
}


class SensitivityTrialCountTooLow(ValueError):
    """Caller trial count is below the conservative campaign ledger."""


class StageRunBusy(RuntimeError):
    def __init__(self, reason, run):
        super().__init__(reason)
        self.reason = reason
        self.run = run or {}

_BACKTEST_CLI = PROJECT_ROOT / "scripts" / "run_backtest_nautilus.py"

# `run_wfo_nautilus.py` exposes no maker-fee flag; its fold replays use the
# `run_backtest_nautilus.py` default (pinned by a contract test).
_WFO_FOLD_MAKER_FEES_PCT = 0.02
_CANONICAL_REPLAY_MODE = "nautilus_trade_fill"


class _BriefExecutionError(ValueError):
    """The brief declares execution economics that cannot be honored."""


def _finite_number(value, field: str, *, positive: bool) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise _BriefExecutionError(f"{field}={value!r} must be a finite number")
    if (value <= 0) if positive else (value < 0):
        bound = "> 0" if positive else ">= 0"
        raise _BriefExecutionError(f"{field}={value!r} must be {bound}")
    return float(value)


def brief_execution_argv(brief, *, stage: str) -> list[str]:
    """Translate the brief's declared economics into CLI flags for `stage`.

    Only declared fields are forwarded; an absent field keeps the CLI
    default. Accepts `reference_capital` and the legacy `execution.capital`
    (both declared must agree), `leverage`, `fees_pct`, `maker_fees_pct`,
    `slippage_pct` and `execution_mode`/`mode` (must be the canonical Replay
    mode; Cribado always screens in compat). Raises `_BriefExecutionError`
    on anything invalid or unforwardable, before any process is spawned.
    """
    if not isinstance(brief, dict):
        raise _BriefExecutionError("brief root must be an object")
    if "execution" in brief and brief["execution"] is None:
        raise _BriefExecutionError("execution is declared as null")
    execution = brief.get("execution", {})
    if not isinstance(execution, dict):
        raise _BriefExecutionError("brief execution must be a mapping")
    argv: list[str] = []
    # A declared key with an explicit null is invalid, never "use the default".
    for label, mapping, key in (("reference_capital", brief, "reference_capital"),
                                *((f"execution.{k}", execution, k) for k in (
                                    "capital", "leverage", "fees_pct", "maker_fees_pct",
                                    "slippage_pct", "execution_mode", "mode"))):
        if key in mapping and mapping[key] is None:
            raise _BriefExecutionError(f"{label} is declared as null")
    capitals = {}
    for label, mapping, key in (("reference_capital", brief, "reference_capital"),
                                ("execution.capital", execution, "capital")):
        if key in mapping:
            capitals[label] = _finite_number(mapping[key], label, positive=True)
    if len(set(capitals.values())) > 1:
        raise _BriefExecutionError(f"conflicting capital declarations: {capitals}")
    if capitals:
        argv += ["--capital", repr(next(iter(capitals.values())))]
    if "leverage" in execution:
        leverage = execution["leverage"]
        if isinstance(leverage, bool) or not isinstance(leverage, int) or leverage < 1:
            raise _BriefExecutionError(f"leverage={leverage!r} must be an integer >= 1")
        argv += ["--leverage", str(leverage)]
    for field, flag in (("fees_pct", "--fees-pct"), ("slippage_pct", "--slippage-pct")):
        if field in execution:
            argv += [flag, repr(_finite_number(execution[field], field, positive=False))]
    if "maker_fees_pct" in execution:
        maker = _finite_number(execution["maker_fees_pct"], "maker_fees_pct", positive=False)
        if stage == "wfo":
            if maker != _WFO_FOLD_MAKER_FEES_PCT:
                raise _BriefExecutionError(
                    f"maker_fees_pct={maker!r} cannot be forwarded to WFO (no CLI flag; "
                    f"fold replays use {_WFO_FOLD_MAKER_FEES_PCT})")
        elif stage != _CRIBADO_GATE_ID:
            # The Cribado cache evaluator builds its own config without a maker
            # fee, so maker fills there use the default 0.02%. The Cribado gate
            # does not judge PnL; pre-mint optimization uses Cribado PnL only to
            # shortlist points, and a fresh Replay (which gets this fee) decides.
            argv += ["--maker-fees-pct", repr(maker)]
    modes = []
    for key in ("execution_mode", "mode"):
        if key in execution:
            if not isinstance(execution[key], str):
                raise _BriefExecutionError(f"execution.{key}={execution[key]!r} must be a string")
            modes.append(execution[key])
    if any(mode != _CANONICAL_REPLAY_MODE for mode in modes):
        raise _BriefExecutionError(
            f"execution_mode={modes} must be {_CANONICAL_REPLAY_MODE!r}")
    return argv
_WFO_CLI = PROJECT_ROOT / "scripts" / "run_wfo_nautilus.py"
_ROBUSTNESS_CLI = PROJECT_ROOT / "scripts" / "run_robustness.py"
_SENSITIVITY_WRAPPER_CLI = PROJECT_ROOT / "scripts" / "run_campaign_sensitivity.py"

# gate_id del UNICO stage estructuralmente autorizado a pedir
# `--use-nautilus-cache` (CLAUDE.md "Cribado NUNCA para PnL/WR").
_CRIBADO_GATE_ID = "cribado"

# Cadena post-MINTED hasta APPROVED_FOR_REAL: paper, testnet y
# approved_for_real evaluan evidencia existente, sin lanzar sesiones ni armar
# mainnet. Mapea el estado ACTUAL al gate_id del PROXIMO stage.
_NEXT_GATE_ID: dict[CampaignState, str] = {
    CampaignState.MINTED: "cribado",
    CampaignState.CRIBADO_PASSED: "replay",
    CampaignState.REPLAY_PASSED: "wfo",
    CampaignState.WFO_PASSED: "sensitivity",
    CampaignState.TRUE_WFO_PASSED: "sensitivity",
    CampaignState.SENSITIVITY_PASSED: "scenarios",
    CampaignState.MONTE_CARLO_PASSED: "scenarios",
    CampaignState.SCENARIOS_PASSED: "latency",
    CampaignState.LATENCY_PASSED: "oos",
    CampaignState.OOS_PASSED: "approved_for_paper",
    CampaignState.APPROVED_FOR_PAPER: "paper",
    CampaignState.PAPER_PASSED: "testnet",
    CampaignState.TESTNET_PASSED: "approved_for_real",
}

# Estados pre-MINTED -- fuera del alcance de `advance()`/`resume()` (ver
# "Alcance explicito" en el docstring de modulo).
_PRE_MINTED_STATES: frozenset[CampaignState] = frozenset(
    {
        CampaignState.IDEA,
        CampaignState.GENERATED,
        CampaignState.STATIC_VALIDATED,
        CampaignState.SMOKE_PASSED,
        CampaignState.SEMANTIC_VERIFIED,
    }
)

# Unicos dos veredictos que legitimamente CONSUMEN la mirada OOS (espejo
# EXACTO de `store._OOS_CONSUMING_VERDICTS` -- este modulo SI importa
# `contracts.Verdict`, a diferencia de `store.py`, asi que compara contra el
# enum, no contra el literal str).
_OOS_CONSUMING_VERDICTS: frozenset[Verdict] = frozenset({Verdict.PASS, Verdict.FAIL})


def _assert_no_cache_flag_for_stage(gate_id: str, cmd_args: list[str]) -> None:
    """Guard estructural PURO (defensa en profundidad, ver
    `CacheFlagRefusedError` en `errors.py`): cualquier `cmd_args` que
    contenga `--use-nautilus-cache` para un `gate_id` distinto de CRIBADO se
    rehusa ANTES de spawnear. Funcion de modulo, sin estado ni I/O --
    testeable de forma aislada sin levantar un subprocess real ni un
    `CampaignDriver`."""
    if gate_id != _CRIBADO_GATE_ID and "--use-nautilus-cache" in cmd_args:
        raise CacheFlagRefusedError(
            f"gate_id={gate_id!r}: --use-nautilus-cache nunca puede alcanzar "
            f"un stage distinto de CRIBADO (CLAUDE.md 'Cribado NUNCA para "
            f"PnL/WR') -- rehusado antes de spawnear, ningun subprocess se "
            f"lanzo"
        )


def _resolve_persisted_state(raw_state: str) -> CampaignState:
    """Espejo EXACTO de `machine._resolve_persisted_state`/
    `authoring._resolve_persisted_state` (misma taxonomia de errores para la
    identica condicion de corrupcion -- no se importa ninguno de esos dos
    modulos solo por esta funcion, mismo criterio documentado en
    `authoring.py`: se duplica la logica minima porque ambos comparten la
    MISMA taxonomia de `errors.py`, nunca codigo entre si)."""
    try:
        return CampaignState(raw_state)
    except ValueError as exc:
        raise CorruptPersistedState(
            f"state={raw_state!r} persistido en campaign_candidates no es "
            f"un CampaignState valido (enum de 18 miembros)"
        ) from exc


def _next_gate_id(state: CampaignState) -> str:
    """Resuelve el gate_id del PROXIMO stage a correr desde `state`, o
    rehusa con el error mas especifico posible (terminal / pre-MINTED /
    fuera del limite implementado de la escalera)."""
    if state in _NEXT_GATE_ID:
        return _NEXT_GATE_ID[state]
    if state in (CampaignState.CANDIDATE_REJECTED, CampaignState.APPROVED_FOR_REAL):
        raise CandidateAlreadyTerminalError(
            f"candidato ya en estado terminal {state.value!r} -- no hay "
            f"ningun stage siguiente que este driver pueda correr"
        )
    if state in _PRE_MINTED_STATES:
        raise CandidateNotMintedError(
            f"candidato en estado {state.value!r}, anterior a MINTED -- "
            f"fuera del alcance de este driver en este slice (ver docstring "
            f"de modulo, 'Alcance explicito')"
        )
    raise UnknownStageError(
        f"estado {state.value!r} no tiene un stage siguiente declarado en "
        f"este driver (paper, testnet y approved_for_real solo evaluan "
        f"evidencia; no lanzan sesiones ni arman mainnet)"
    )


@dataclass(frozen=True)
class StageInputs:
    """Insumos EXTRA, por-stage, que un caller puede proveer a `advance()`
    (todos opcionales -- cuando faltan, el driver intenta el camino real de
    spawn si esta implementado para ese stage, o rehusa fail-loud si no).

    - `cribado_results_dir` / `replay_results_dir` / `oos_results_dir`:
      CRIBADO / REPLAY / OOS respectivamente -- cada uno su PROPIO campo,
      directorio de una corrida YA HECHA de `run_backtest_nautilus.py`
      (CRIBADO/REPLAY sobre la ventana IS; OOS sobre la ventana revelada por
      `store.reveal_oos_window()`). `None` ⇒ el driver spawnea una corrida
      fresca (real, `run_backtest_nautilus.py` verificado en este slice).
      CORRECCION (judgment-day round 1, GRUPO B -- WARNING): antes CRIBADO y
      REPLAY compartian un UNICO campo `results_dir`. Un caller loopeando
      `advance()` con la MISMA instancia de `StageInputs` (el uso natural)
      alimentaba el MISMO artefacto a ambos gates, cuyas condiciones de PASS
      son MUTUAMENTE EXCLUYENTES (`CribadoGate` exige `result_class ==
      "SCREENING"`, `ReplayGate` exige `"VALIDATED"`) -- un Replay fresco
      (VALIDATED, la evidencia mas fuerte posible) evaluado por el gate de
      CRIBADO producia `Verdict.FAIL` -> `CANDIDATE_REJECTED`, TERMINAL, por
      pura plomeria de invocacion. Separar el campo hace que ese mismatch de
      artefacto sea estructuralmente imposible: cada stage SOLO puede leer
      el campo que le corresponde.
    - `wfo_json_path`: WFO -- `None` ⇒ el driver spawnea
      `run_wfo_nautilus.py` (real, verificado en este slice).
    - `robustness_json_path`: SENSITIVITY -- `None` ⇒ el driver (Phase 8)
      spawnea `run_robustness.py` (real, verificado esa fase) sobre el
      directorio de resultados REPLAY (ver `replay_results_dir` arriba /
      `sensitivity_n_trials` abajo, y `_resolve_replay_results_dir`);
      provisto explicitamente, el driver evita el spawn por completo (mismo
      comportamiento que `wfo_json_path`/los `*_results_dir` de arriba).
    - `sensitivity_n_trials`: `None` deriva el conteo del ledger con piso 2;
      un override debe alcanzar el ledger y el piso 2. El reporte, incluido
      uno provisto o recuperado, debe reflejar al menos el conteo resuelto.
    - `sensitivity_thresholds`: `SensitivityThresholds` -- ausente/incompleta
      ⇒ `ThresholdsNotConfigured` (el propio gate se rehusa, comportamiento
      YA shippeado en Fase 3, sin cambio aca).
    - `results_root`/`latency_results_root`: SCENARIOS/LATENCY/
      APPROVED_FOR_PAPER -- directorios que esos gates YA escanean por su
      cuenta (default identico al de los propios gates: "results"/
      "results/latency_stress").
    - `accept_wfo_warning`/`accept_scenarios_caution`: opt-ins explicitos,
      espejo de los parametros ya existentes de `WfoGate`/`ScenariosGate`.
    """

    cribado_results_dir: Optional[str] = None
    replay_results_dir: Optional[str] = None
    oos_results_dir: Optional[str] = None
    wfo_json_path: Optional[str] = None
    robustness_json_path: Optional[str] = None
    sensitivity_n_trials: Optional[int] = None
    sensitivity_thresholds: Optional[SensitivityThresholds] = None
    oat_min_robust_fraction: float = 0.5
    results_root: str = "results"
    latency_results_root: str = "results/latency_stress"
    accept_wfo_warning: bool = False
    wfo_max_fold_profit_share: Optional[float] = None
    # Timeout tuning only (never a verdict input); None keeps run_wfo_nautilus defaults.
    wfo_seconds_per_day: Optional[float] = None
    wfo_fixed_overhead_s: Optional[float] = None
    accept_scenarios_caution: bool = False
    candidate_evidence_path: Optional[str] = None
    sessions_root: Optional[str] = None
    testnet_min_sessions: Optional[int] = None
    testnet_max_age_days: Optional[int] = None
    paper_session_snapshot_path: Optional[str] = None
    paper_replay_results_dir: Optional[str] = None
    wfo_workers: Optional[int] = None

    def __post_init__(self) -> None:
        if self.wfo_json_path is not None and self.wfo_workers is not None:
            raise ValueError('wfo_json_path cannot be combined with wfo_workers')
        if self.wfo_workers is not None and (type(self.wfo_workers) is not int or self.wfo_workers < 1):
            raise ValueError('wfo_workers must be a positive integer')


class CampaignDriver:
    """Compone `JobManager` + los gates de Fase 3 + `machine.apply_gate_
    result()`/`machine.mint()` para llevar UN candidato (`campaign_id` +
    `candidate_id`, fijos para la vida de esta instancia -- "drives ONE
    candidate") a traves de la escalera post-MINTED.

    `store` es SIEMPRE inyectado por el caller (mismo patron que
    `authoring.py`/`gates/*.py` -- ningun modulo de `campaign/` abre su
    propia conexion). `job_manager` es opcional -- por default este driver
    crea su PROPIA instancia de `JobManager` con `job_id_prefix="campaign"`
    (design.md D-8: "instancia propia [de JobManager] prefix 'campaign'"),
    nunca comparte la de los routers WFO/Scenarios (`wfo_routes.py`/
    `scenarios_routes.py`, que tienen sus propias instancias privadas de
    modulo) -- un job de campana jamas puede colisionar con uno de esos
    feeds. Los tests inyectan un `JobManager` real apuntando a un
    `results_root`/`logs_dir` temporales, o un fake que satisface el mismo
    `spawn()`/`get_status` shape para probar la orquestacion sin
    subprocesos reales.

    ADVERTENCIA DOCUMENTADA, NO CORREGIDA (judgment-day round 1, GRUPO C --
    WARNING): el guard single-flight 409 de `JobManager.spawn()` solo ve los
    jobs de SU PROPIA instancia (`self.jobs`, `_subprocess_job.py`). Como
    cada `CampaignDriver` crea su PROPIO `JobManager` por default (parrafo
    anterior), dos instancias DISTINTAS de `CampaignDriver` sobre el MISMO
    candidato -- p.ej. dos procesos/requests concurrentes reanudando el
    mismo `candidate_id` -- pueden cada una lanzar su propio Replay Nautilus
    pesado SIMULTANEAMENTE; el 409 nunca dispara porque ninguna de las dos
    ve el job de la otra. La UNICA arbitracion real en ese escenario es el
    CAS de estado (`apply_gate_evidence_and_transition`, `StaleStateError`)
    DESPUES de que ambos subprocesos ya terminaron -- caro pero seguro (uno
    de los dos CAS falla y no corrompe estado). No hay un lock cross-proceso
    sobre `candidate_id` en este slice; si esto se vuelve un problema real
    de recursos, la solucion es un lock (DB advisory lock o similar) keyed
    por `candidate_id`, fuera del alcance de esta correccion.
    """

    def __init__(
        self,
        store: CampaignStore,
        *,
        campaign_id: str,
        candidate_id: str,
        strategy_name: str,
        strategies_dir: str,
        results_root: str = "results",
        logs_dir: str = "logs",
        job_manager: Optional[JobManager] = None,
        stage_runs: StageRunStore | None = None,
        owner_id: str | None = None,
        stage_lease_ms: int = 60_000,
        stage_deadline_ms: int | None = None,
        run_timeout_s: float | None = None,
        clock: Callable[[], int] | None = None,
        defer_job_cleanup: bool = False,
    ) -> None:
        self._store = store
        # A frozen caller timestamp is conservative: expiry alone never permits
        # recovery; StageRunStore requires proof of owner and child identities.
        self._call_now_ms = 0
        self._search_cost = SearchCostStore(store._db_path)
        self._clock = clock or (lambda: self._call_now_ms)
        self._stage_runs = stage_runs or StageRunStore(store._db_path, self._clock, SystemProcessProbe())
        self._owner_id = owner_id or f"driver:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._stage_lease_ms = stage_lease_ms
        self._stage_deadline_ms = stage_deadline_ms
        self._run_timeout_s = run_timeout_s
        self._active_run = None
        self._job_started = False
        self._active_job = None
        self._pending_dispatch = None
        self._completed_dispatches = []
        self._defer_job_cleanup = defer_job_cleanup
        self._campaign_id = campaign_id
        self._candidate_id = candidate_id
        self._strategy_name = strategy_name
        self._strategies_dir = strategies_dir
        self._results_root = results_root
        self._jobs = job_manager or JobManager(
            job_id_prefix="campaign",
            results_root=Path(results_root),
            logs_dir=Path(logs_dir),
            scratch_dirname="_campaign_jobs",
        )

    # ------------------------------------------------------------------
    # MINTED closure (params_sha256 end-to-end binding gap, design.md D-8)
    # ------------------------------------------------------------------

    def mint_candidate(
        self,
        *,
        from_state: CampaignState,
        yaml_bytes: bytes,
        params_json: str,
        ts_ms: int,
        actor: str,
        reason: Optional[str] = None,
    ) -> str:
        """Cierre PARCIAL, documentado explicitamente (no oculto), del gap
        D-8: a diferencia de `machine.mint()` (que acepta un `params_sha256`
        YA CALCULADO y confia en que el caller lo derivo honestamente desde
        el YAML real), este wrapper NUNCA acepta un hash pre-calculado --
        SIEMPRE lo calcula el mismo, desde `params_json`, via
        `authoring.compute_params_sha256()` (la MISMA rutina que
        `approve_parameters()` ya usa para estampar `approved_params_sha256`
        -- nunca un esquema de hashing nuevo). Un caller de ESTE metodo ya
        no puede hacer el forgery mas directo
        (`mint(params_sha256=candidate_row["approved_params_sha256"])`,
        echoing el valor guardado sin haberlo derivado de nada) porque esa
        firma ya no existe aca -- tiene que proveer el CONTENIDO
        (`params_json`), y el driver computa el hash.

        CIERRE PARCIAL, no total -- limitacion real, documentada en voz alta
        (ver tambien el docstring de modulo y el reporte de esta fase): esta
        rutina TODAVIA no puede probar de forma general que `params_json`
        fue honestamente DERIVADO de `yaml_bytes`. Las YAML de estrategia
        reales de este repo (verificado por grep sobre
        `backend/signals/strategies/*.yaml`, cero matches de una clave
        `parameters:` de nivel superior) NO traen una seccion extraible que
        permita reconstruir el espacio de parametros DESDE la YAML misma --
        el mapeo brief-seccion-7 -> campos concretos de la YAML lo hace el
        asistente de autoria (design.md D-7 paso 2, "fuera del alcance de
        este modulo"), y ese mapeo no es invertible sin inventar una
        convencion no verificada contra codigo real (prohibido por el launch
        prompt). Cuando `yaml_bytes` SI trae una seccion `parameters:` de
        nivel superior (formato futuro-compatible, o un fixture de test), se
        aplica un chequeo estructural ADICIONAL de defensa en profundidad:
        esa seccion, canonicalizada, debe ser byte-igual al `params_json`
        provisto -- una discrepancia se rehusa con
        `MintedYamlParamsMismatchError` ANTES de tocar `machine.mint()`. Sin
        esa seccion (el 100% de las YAML reales hoy), este chequeo extra es
        un no-op y el gap residual queda exactamente como se documenta
        arriba: cerrarlo por completo requiere que el pipeline de
        autoria/LLM Generator empiece a embeber el espacio de parametros
        dentro de la YAML concreta, lo cual esta fuera de alcance de este
        slice.

        Devuelve el `yaml_sha256` recien estampado (mismo contrato que
        `machine.mint()`)."""
        try:
            yaml_dict = yaml.safe_load(yaml_bytes)
            from backend_nautilus.signals.strategy_loader import reject_duplicate_evaluation_keys
            reject_duplicate_evaluation_keys(
                yaml_bytes, yaml_dict, source=str(self._candidate_id),
            )
        except yaml.YAMLError as exc:
            raise MintedYamlUnparseableError(
                f"candidate_id={self._candidate_id!r}: yaml_bytes no parsea "
                f"como YAML valido -- rehusado antes de tocar machine.mint(): "
                f"{exc}"
            ) from exc
        except ValueError as exc:
            raise MintedYamlUnparseableError(
                f"candidate_id={self._candidate_id!r}: yaml_bytes invalido "
                f"(evaluation) -- rehusado antes de tocar machine.mint(): "
                f"{exc}"
            ) from exc

        # `compute_params_sha256` valida/canonicaliza `params_json` (rehusa
        # con `InvalidApprovedParametersError` si no es JSON valido / no es
        # un objeto) ANTES de que este metodo intente parsearlo de nuevo mas
        # abajo -- deja propagar esa excepcion tal cual, misma taxonomia que
        # `authoring.approve_parameters()` ya usa para la identica condicion.
        params_sha256 = authoring.compute_params_sha256(params_json)

        if isinstance(yaml_dict, dict) and isinstance(yaml_dict.get("parameters"), dict):
            # GRUPO G fix (judgment-day round 1, SUGGESTION): `yaml.safe_load`
            # produces native Python types for YAML-native values that have
            # no JSON equivalent (e.g. `datetime.date` for an unquoted date
            # like `2026-01-01`, or a dict with mixed-type keys) -- `json.
            # dumps` raises a raw `TypeError` for those, which used to escape
            # this method unwrapped, violating the module's documented
            # guarantee that every guard here raises EXACTLY a
            # `CampaignError` subclass. Wrapped into the same taxonomy as the
            # rest of this defense-in-depth check.
            try:
                from backend_nautilus.campaign.oos_policy import strategy_parameters, validate_strategy_parameters
                validate_strategy_parameters(yaml_dict["parameters"])
                embedded_canonical = json.dumps(yaml_dict["parameters"], sort_keys=True)
                claimed_canonical = json.dumps(strategy_parameters(json.loads(params_json)), sort_keys=True)
            except TypeError as exc:
                raise MintedYamlParametersNotJsonSerializableError(
                    f"candidate_id={self._candidate_id!r}: la seccion "
                    f"'parameters:' embebida en la YAML (o el params_json "
                    f"provisto) contiene un valor no serializable a JSON "
                    f"(ej. una fecha YAML sin comillas -> datetime.date, o "
                    f"claves de tipo mixto) -- rehusado antes de tocar "
                    f"machine.mint(): {exc}"
                ) from exc
            if embedded_canonical != claimed_canonical:
                raise MintedYamlParamsMismatchError(
                    f"candidate_id={self._candidate_id!r}: la seccion "
                    f"'parameters:' embebida en la YAML no coincide con el "
                    f"params_json provisto -- rehusado antes de tocar "
                    f"machine.mint()"
                )

        return mint(
            self._store,
            campaign_id=self._campaign_id,
            candidate_id=self._candidate_id,
            from_state=from_state,
            yaml_bytes=yaml_bytes,
            params_sha256=params_sha256,
            ts_ms=ts_ms,
            actor=actor,
            reason=reason,
        )

    # ------------------------------------------------------------------
    # Post-MINTED ladder
    # ------------------------------------------------------------------

    async def resume(
        self,
        *,
        now_ms: int,
        actor: str = "driver",
        stage_inputs: Optional[StageInputs] = None,
        poll_interval_s: float = 2.0,
        allow_approved_for_real: bool = False,
    ) -> GateResult:
        """Alias semantico de `advance()` para el caso "un proceso previo se
        cayo/reinicio a mitad de campana" (design.md D-8: "estado persistido
        autoritativo; jobs perdidos se relanzan EXCEPTO OOS"). NO existe
        ningun estado interno propio del driver que restaurar -- toda la
        verdad vive PERSISTIDA (`campaign_candidates.state` +
        `campaign_oos_looks`), asi que "resumir" es literalmente "leer el
        estado persistido y correr el siguiente stage", exactamente lo que
        `advance()` ya hace. Este alias existe para que el CALLER pueda
        expresar la intencion ("estoy reanudando despues de un crash") sin
        que el driver necesite ningun checkpoint propio -- la persistencia
        YA ES el checkpoint: `apply_gate_evidence_and_transition`/
        `mint_candidate` (Fase 1) son transacciones atomicas, y
        `reveal_oos_window`/`bind_oos_verdict` (Fase 3) son idempotentes/
        one-shot por construccion. Llamar `resume()` dos veces seguidas
        sobre el mismo candidato es, por diseno, identico a llamar
        `advance()` dos veces seguidas."""
        return await self.advance(
            now_ms=now_ms,
            actor=actor,
            stage_inputs=stage_inputs,
            poll_interval_s=poll_interval_s,
            allow_approved_for_real=allow_approved_for_real,
        )

    async def advance(
        self,
        *,
        now_ms: int,
        actor: str = "driver",
        stage_inputs: Optional[StageInputs] = None,
        poll_interval_s: float = 2.0,
        allow_approved_for_real: bool = False,
    ) -> GateResult:
        """Corre EXACTAMENTE el siguiente stage del candidato persistido y
        aplica su resultado via `machine.apply_gate_result()` -- la UNICA
        via de escritura de ESTADO que este metodo usa (nunca `store.*`
        directo para mover `campaign_candidates.state`; design.md D-3: "the
        driver must NEVER call store write methods directly to move state,
        because the fused entrypoint is what guarantees evidence and
        transition land in one transaction"). La UNICA excepcion es el
        mecanismo OOS (`reveal_oos_window`/`bind_oos_verdict`,
        `campaign_oos_looks`) -- una tabla ORTOGONAL al CAS de estado del
        candidato (spec `campaign-oos-onelook`: el presupuesto OOS nunca fue
        modelado como un estado en la tabla frozen), asi que llamarla
        directamente NO viola la regla de arriba.

        Orden OOS (bind DESPUES de apply, nunca antes -- decision explicita,
        ver docstring de `_bind_oos_verdict_if_consuming` mas abajo) evita
        que un crash a mitad de camino deje al candidato PERMANENTEMENTE
        atascado (la alternativa -- bind primero -- podria dejar la mirada
        consumida sin que el candidato jamas transicione, y una reanudacion
        posterior rehusaria con `OosAlreadySpentError` al intentar revelar
        de nuevo, sin salida).

        Devuelve el `GateResult` aplicado (PASS/FAIL/INCONCLUSIVE/
        ENGINE_ERROR) -- el caller decide si seguir llamando
        `advance()`/`resume()`."""
        self._call_now_ms = now_ms
        stage_inputs = stage_inputs or StageInputs()
        # G1 antes que G2 (mismo orden que `machine._guard_identity`, spec
        # "Unknown campaign wins over an unknown candidate"): razonar sobre
        # un candidato para una campana fantasma no tiene sentido.
        if self._store.get_campaign(self._campaign_id) is None:
            raise CampaignNotFound(f"campaign_id={self._campaign_id!r} no existe")
        candidate_row = self._store.get_candidate(self._candidate_id)
        if candidate_row is None or candidate_row["campaign_id"] != self._campaign_id:
            # Mismatch cross-campana tratado SIEMPRE como "no existe tal
            # candidato bajo esta campana" (spec "Cross-campaign candidate
            # mismatch is CandidateNotFound, never a stale-write") -- mismo
            # criterio que `machine._guard_identity`.
            raise CandidateNotFound(
                f"candidate_id={self._candidate_id!r} no existe bajo "
                f"campaign_id={self._campaign_id!r}"
            )
        # Repair the apply/bind crash window before selecting any subsequent gate.
        look = self._store._conn.execute(
            'SELECT candidate_id, verdict FROM campaign_oos_looks WHERE campaign_id=?',
            (self._campaign_id,),
        ).fetchone()
        if look and look['candidate_id'] == self._candidate_id and look['verdict'] is None:
            rows = [row for row in self._store.list_gate_results(self._candidate_id)
                    if row['gate_id'] == 'oos' and row['verdict'] in ('PASS', 'FAIL')]
            if rows:
                row = rows[-1]
                self._store.bind_oos_verdict(campaign_id=self._campaign_id,
                    candidate_id=self._candidate_id, verdict=row['verdict'], gate_result_id=row['id'])
        current_state = _resolve_persisted_state(candidate_row["state"])
        gate_id = _next_gate_id(current_state)
        if current_state in (CampaignState.SENSITIVITY_PASSED, CampaignState.MONTE_CARLO_PASSED):
            from backend_nautilus.campaign.monte_carlo import approved_parameters, verify_committed_pass
            try:
                params = approved_parameters(self._store, self._campaign_id, self._candidate_id)
                if current_state is CampaignState.MONTE_CARLO_PASSED:
                    verify_committed_pass(self._store, self._campaign_id, self._candidate_id)
                elif 'monte_carlo' in params:
                    gate_id = 'monte_carlo'
            except Exception as exc:
                result = GateResult(gate_id='monte_carlo', campaign_id=self._campaign_id,
                                    candidate_id=self._candidate_id, verdict=Verdict.ENGINE_ERROR,
                                    artifact_path=None, artifact_sha256=None,
                                    details={'reason': f'monte carlo admission failed: {exc}'}, produced_at_ms=now_ms)
                apply_gate_result(self._store, result, ts_ms=now_ms)
                return result
        if current_state.value == 'REPLAY_PASSED' and not verified_dual_replay(
                self._store, self._campaign_id, self._candidate_id):
            self._stage_runs.recover_committed(self._campaign_id, self._candidate_id, 'replay')
        if current_state.value == 'WFO_PASSED' and not verified_dual_wfo(
                self._store, self._campaign_id, self._candidate_id):
            self._stage_runs.recover_committed(self._campaign_id, self._candidate_id, 'wfo')
        if gate_id not in ('cribado', 'replay') and not verified_dual_replay(
                self._store, self._campaign_id, self._candidate_id):
            raise StageRunBusy('dual_replay_required', None)
        if gate_id not in ('cribado', 'replay', 'wfo') and not verified_dual_wfo(
                self._store, self._campaign_id, self._candidate_id):
            raise StageRunBusy('dual_wfo_required', None)
        if gate_id == 'approved_for_real' and not allow_approved_for_real:
            raise StageRunBusy('owner_opt_in_required', None)

        funnel, decisive_marker = self._funnel_admission(gate_id, stage_inputs, now_ms)

        ctx_base = dict(
            campaign_id=self._campaign_id,
            candidate_id=self._candidate_id,
            strategy_name=self._strategy_name,
            results_root=self._results_root,
            now_ms=now_ms,
            minted_yaml_sha256=candidate_row["yaml_sha256"],
        )
        ctx = GateContext(**ctx_base)

        # A previous interrupted advance leaves its durable rows outcome-less.
        self._completed_dispatches = []
        self._sensitivity_recovered = False
        self._recovered_wfo = None
        if gate_id in SPAWNING_GATES or gate_id == 'monte_carlo':
            plan = {"gate_id": gate_id, "minted_yaml_sha256": candidate_row["yaml_sha256"],
                    "stage_inputs": {key: asdict(stage_inputs)[key] for key in _STAGE_INPUT_FIELDS.get(gate_id, ())}}
            if gate_id == 'wfo':
                from backend_nautilus.campaign.stage_runs import campaign_wfo_seal
                _, seal_sha256 = campaign_wfo_seal(self._store._conn, self._campaign_id)
                if seal_sha256 is not None:
                    plan['wfo_policy_seal_sha256'] = seal_sha256
            if gate_id == 'monte_carlo':
                plan['approved_params_sha256'] = self._store.get_candidate_full(self._candidate_id)['approved_params_sha256']
            if gate_id == 'sensitivity':
                ledger_count = self._search_cost.count_trials(self._campaign_id)
                override = stage_inputs.sensitivity_n_trials
                if override is not None and (isinstance(override, bool) or not isinstance(override, int) or override < max(2, ledger_count)):
                    raise SensitivityTrialCountTooLow(f'override={override!r} ledger={ledger_count} (minimum={max(2, ledger_count)})')
                plan['resolved_n_trials'] = override if override is not None else max(2, ledger_count)
                self._resolved_sensitivity_trials = plan['resolved_n_trials']
                # L9(8): OAT inputs enter the digest only when OAT is declared, so an
                # undeclared plan digest stays identical to pre-OAT runs (recoverable).
                try:
                    declared = self._approved_oat_declaration()
                except (ValueError, TypeError):
                    declared = None
                if declared is not None:
                    plan['oat'] = {'declaration': declared,
                                   'oat_min_robust_fraction': stage_inputs.oat_min_robust_fraction}
            digest = hashlib.sha256(json.dumps(plan, sort_keys=True, separators=(",", ":"), default=repr).encode()).hexdigest()
            claim = self._stage_runs.claim(self._campaign_id, self._candidate_id, gate_id, digest,
                                           candidate_row["yaml_sha256"], self._owner_id,
                                           self._stage_lease_ms, self._stage_deadline_ms,
                                           expected_state=current_state.value)
            if not claim.acquired:
                raise StageRunBusy(claim.reason, claim.run)
            self._active_run = claim.run
            if gate_id in ('replay', 'oos'):
                try:
                    funnel, decisive_marker = self._funnel_admission(gate_id, stage_inputs, now_ms)
                except BaseException:
                    self._stage_runs.release(claim.run['run_id'], self._owner_id)
                    self._active_run = None
                    raise
            if claim.reason == 'recovered_dual_wfo':
                self._recovered_wfo = json.loads(claim.run['output_ref'].split(':', 1)[1])
            if claim.reason == 'recovered_output':
                self._sensitivity_recovered = gate_id == 'sensitivity'
                field = {'cribado': 'cribado_results_dir', 'replay': 'replay_results_dir',
                         'oos': 'oos_results_dir', 'wfo': 'wfo_json_path',
                         'sensitivity': 'robustness_json_path'}[gate_id]
                recovered = {field: claim.run['output_ref']}
                if gate_id == 'wfo':
                    recovered['wfo_workers'] = None
                stage_inputs = replace(stage_inputs, **recovered)
        try:
            if gate_id == "oos":
                gate_result = await self._run_oos_gate(
                    ctx, candidate_row["yaml_sha256"], now_ms, stage_inputs, poll_interval_s
                )
            else:
                gate_result = await self._evaluate_stage(gate_id, ctx, stage_inputs, poll_interval_s)
            if gate_id in ('cribado', 'replay') and gate_result.verdict != Verdict.ENGINE_ERROR:
                data = {}
                try:
                    with open(gate_result.artifact_path, 'rb') as handle:
                        artifact = handle.read()
                    if hashlib.sha256(artifact).hexdigest() != gate_result.artifact_sha256:
                        raise ValueError('artifact changed after verdict')
                    payload = json.loads(artifact)
                    if funnel is not None and gate_id == 'replay' and payload.get('execution_mode') != 'nautilus_trade_fill':
                        raise ValueError('funnel replay requires execution_mode nautilus_trade_fill')
                    if funnel is not None and gate_id == 'cribado' and not is_maker_screening(payload):
                        gate_result = replace(gate_result, details={**gate_result.to_plain_dict(),
                            'total_trades': payload.get('total_trades')})
                    config = execution_config_from_metrics(payload)
                    fields = ('capital', 'leverage', 'slippage_pct', 'fees_pct')
                    data = {'identity_version': SEARCH_IDENTITY_VERSION,
                            'yaml_sha256': candidate_row['yaml_sha256'],
                            'execution_config': config,
                            'window_from': payload.get('date_from'), 'window_to': payload.get('date_to'),
                            'config_complete': all(key in config and config[key] is not None for key in fields)}
                except (OSError, TypeError, ValueError, AttributeError) as exc:
                    gate_result = engine_error_result(gate_id=gate_id, ctx=ctx,
                        artifact_path=gate_result.artifact_path, artifact_sha256=None,
                        reason=f'cannot bind search cost to artifact: {exc}')
                gate_result = replace(gate_result, details={**gate_result.to_plain_dict(), 'search_cost': data})
            if decisive_marker is not None:
                gate_result = replace(gate_result, details={**gate_result.to_plain_dict(),
                                                             'funnel_decisive': decisive_marker})
            if gate_id == 'monte_carlo' and gate_result.verdict == Verdict.INCONCLUSIVE:
                from backend_nautilus.campaign.monte_carlo import input_snapshot, _hash
                try:
                    evidence = gate_result.to_plain_dict()['monte_carlo_evidence']
                    snapshot = input_snapshot(self._store, self._campaign_id, self._candidate_id, evidence)
                    gate_result = replace(gate_result, artifact_sha256=_hash({'evidence': evidence, 'snapshot': snapshot}),
                                          details={**gate_result.to_plain_dict(), 'monte_carlo_snapshot': snapshot})
                except (ValueError, TypeError, KeyError, OSError, AttributeError) as exc:
                    gate_result = replace(gate_result, verdict=Verdict.ENGINE_ERROR,
                                          details={'reason': f'monte carlo snapshot failed: {exc}'})
            if self._active_run and gate_id in ('replay', 'wfo'):
                gate_result = replace(gate_result, details={**gate_result.to_plain_dict(),
                                                             'stage_run_id': self._active_run['run_id']})
            before_commit = None
            atomic_dual = (self._active_run and gate_id in ('replay', 'wfo')
                           and gate_result.verdict in (Verdict.PASS, Verdict.FAIL))
            if atomic_dual:
                models = gate_result.to_plain_dict()['exit_models']
                def before_commit(conn, result_id):
                    from backend_nautilus.campaign.stage_runs import verify_dual_pair
                    try:
                        verify_dual_pair(gate_id, models)
                    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                        raise SnapshotVerificationError(f'{gate_id} snapshot verification failed: {exc}') from exc
                    self._stage_runs._owned(conn, self._active_run['run_id'], self._owner_id)
                    seal = (dual_replay_evidence_ref if gate_id == 'replay' else dual_wfo_evidence_ref)(result_id, models)
                    conn.execute("UPDATE campaign_stage_runs SET status='COMPLETE', completed_at_ms=?, evidence_ref=? WHERE run_id=?",
                                 (self._clock(), seal, self._active_run['run_id']))
            if self._active_run and gate_id == 'monte_carlo' and gate_result.verdict in (Verdict.PASS, Verdict.FAIL):
                def before_commit(conn, result_id):
                    self._stage_runs._owned(conn, self._active_run['run_id'], self._owner_id)
            gate_result_id = apply_gate_result(self._store, gate_result, ts_ms=now_ms, before_commit=before_commit)
            stored_result = self._store._conn.execute(
                'SELECT verdict, details_json FROM campaign_gate_results WHERE id=?', (gate_result_id,)).fetchone()
            # The evidence transaction has committed. A crash before these updates
            # leaves outcome-less dispatches, which search accounting still counts.
            for dispatch_id in self._completed_dispatches:
                self._store.record_dispatch_outcome(dispatch_id, stored_result['verdict'], self._clock())
            self._completed_dispatches = []
            if stored_result['verdict'] != gate_result.verdict.value:
                gate_result = replace(gate_result, verdict=Verdict(stored_result['verdict']),
                                      details=json.loads(stored_result['details_json']))
            if atomic_dual and gate_result.verdict in (Verdict.PASS, Verdict.FAIL):
                self._active_run = None
            if self._active_run and gate_id == 'replay' and gate_result.verdict in (Verdict.PASS, Verdict.FAIL):
                evidence_ref = dual_replay_evidence_ref(gate_result_id, gate_result.to_plain_dict()['exit_models'])
                self._stage_runs.complete(self._active_run['run_id'], self._owner_id, evidence_ref=evidence_ref)
                self._active_run = None
            if funnel is not None and gate_id == 'cribado':
                try:
                    funnel.freeze(self._campaign_id, now_ms)
                except FunnelNotReady:
                    pass
            elif funnel is not None and gate_id == 'replay' and gate_result.verdict in (Verdict.PASS, Verdict.FAIL):
                funnel.record_attempt(self._campaign_id, gate_result_id, now_ms)
            if gate_id in ('cribado', 'replay'):
                self._search_cost.record_attempt(self._campaign_id)
            self._bind_oos_verdict_if_consuming(gate_id, gate_result, gate_result_id)
            if self._active_run:
                if gate_result.verdict in (Verdict.PASS, Verdict.FAIL):
                    evidence_ref = str(gate_result_id)
                    if gate_id == 'replay':
                        evidence_ref = dual_replay_evidence_ref(gate_result_id, gate_result.to_plain_dict()['exit_models'])
                    elif gate_id == 'wfo':
                        evidence_ref = dual_wfo_evidence_ref(gate_result_id, gate_result.to_plain_dict()['exit_models'])
                    self._stage_runs.complete(self._active_run["run_id"], self._owner_id, evidence_ref=evidence_ref)
                else:
                    self._fail_run_if_safe()
            return gate_result
        except BaseException:
            if self._active_run:
                if self._active_job is not None and self._job_started:
                    if not self._defer_job_cleanup and self._active_job.status != 'done':
                        self._cancel_active_job()
                else:
                    self._fail_run_if_safe()
            raise
        finally:
            self._active_run = None
            self._active_job = None
            self._job_started = False

    def _funnel_admission(self, gate_id, stage_inputs, now_ms):
        # No tables are created for campaigns that never opted in.
        conn = self._store._conn
        table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='campaign_funnels'").fetchone()
        has_funnel = table and conn.execute('SELECT 1 FROM campaign_funnels WHERE campaign_id=?', (self._campaign_id,)).fetchone()
        funnel = FunnelStore(self._store._db_path) if has_funnel else None
        if funnel is None and gate_id == 'replay':
            count = conn.execute('SELECT COUNT(*) FROM campaign_candidates WHERE campaign_id=?', (self._campaign_id,)).fetchone()[0]
            if count > 1:
                raise StageRunBusy('funnel_required', None)
        marker = None
        if funnel is not None and gate_id == 'replay' and stage_inputs.replay_results_dir is not None:
            raise StageRunBusy('funnel_requires_fresh_replay', None)
        if funnel is not None and gate_id in ('replay', 'oos'):
            funnel.reconcile(self._campaign_id, now_ms)
        if funnel is not None and gate_id == 'replay':
            state = funnel.status(self._campaign_id)
            status = state['funnel']['status']
            if status == 'OPEN':
                raise StageRunBusy('funnel_not_frozen', None)
            if status in ('WINNER', 'NONE_PASS'):
                raise StageRunBusy('funnel_closed', None)
            if self._candidate_id not in {member['candidate_id'] for member in state['members']}:
                raise StageRunBusy('not_shortlisted', None)
            current = funnel.next_decisive(self._campaign_id)
            if current is None or current['candidate_id'] != self._candidate_id:
                raise StageRunBusy('funnel_out_of_order', None)
            marker = {'position': current['position'],
                      'frozen_after_gate_id': funnel._boundary(conn, self._campaign_id, current['position'])}
        if funnel is not None and gate_id == 'oos' and not funnel.is_oos_eligible(self._campaign_id, self._candidate_id):
            raise StageRunBusy('funnel_not_winner', None)
        return funnel, marker

    def _cancel_active_job(self):
        try:
            result = self._jobs.cancel(self._active_job.job_id)
            confirmed = (result.get('status') == 'cancelled'
                         and getattr(self._jobs, 'confirms_tree_cleanup', False) is True
                         and not getattr(self._jobs, '_containment_failed', False))
        except Exception:
            confirmed = False
        if confirmed:
            self._stage_runs.fail(self._active_run['run_id'], self._owner_id)
        else:
            self._stage_runs.mark_cleanup_unconfirmed(self._active_run['run_id'], self._owner_id)

    def _fail_run_if_safe(self):
        try:
            if getattr(self._jobs, '_containment_failed', False):
                self._stage_runs.mark_cleanup_unconfirmed(self._active_run['run_id'], self._owner_id)
                return
            row = next(r for r in self._stage_runs.list_runs(self._candidate_id)
                       if r['run_id'] == self._active_run['run_id'])
            if row['child_pid'] is None:
                safe = not self._job_started
            else:
                safe = self._stage_runs._observed(row['child_pid'], row['child_created_at']) == 'gone'
            if safe:
                self._stage_runs.fail(row['run_id'], self._owner_id)
        except Exception:
            # Uncertain identity or persistence leaves ownership intact.
            pass

    def _bind_oos_verdict_if_consuming(
        self, gate_id: str, gate_result: GateResult, gate_result_id: int
    ) -> None:
        """Consume el presupuesto OOS DESPUES de que `apply_gate_result()`
        ya persistio evidencia + (si aplica) transicion de estado -- nunca
        antes (ver docstring de `advance()` para la justificacion de este
        orden). Solo `PASS`/`FAIL` consumen (mismo criterio que
        `store._OOS_CONSUMING_VERDICTS`); `INCONCLUSIVE`/`ENGINE_ERROR`
        dejan el `verdict` en `NULL` -- la mirada sigue revelada pero no
        consumida, exactamente lo que la spec exige para un retry
        legitimo."""
        if gate_id != "oos":
            return
        if gate_result.verdict not in _OOS_CONSUMING_VERDICTS:
            return
        self._store.bind_oos_verdict(
            campaign_id=self._campaign_id,
            candidate_id=self._candidate_id,
            verdict=gate_result.verdict.value,
            gate_result_id=gate_result_id,
        )

    # ------------------------------------------------------------------
    # Per-stage evaluation (pure GateResult production -- no persistence)
    # ------------------------------------------------------------------

    async def _evaluate_stage(
        self, gate_id: str, ctx: GateContext, stage_inputs: StageInputs, poll_interval_s: float
    ) -> GateResult:
        if gate_id == _CRIBADO_GATE_ID:
            return await self._evaluate_backtest_family(
                CribadoGate(self._store), gate_id, ctx, stage_inputs.cribado_results_dir,
                stage_inputs, poll_interval_s,
            )
        if gate_id == "replay":
            # Task 9.1 (`campaign-governance-layer`): SOLO REPLAY_PASSED
            # hace cumplir `min_trades` -- CribadoGate no acepta ese kwarg
            # (su PnL/WR/conteo de trades es explicitamente NO confiable,
            # CLAUDE.md "Cribado NUNCA para PnL/WR"), asi que este parametro
            # extra se pasa UNICAMENTE por este call site.
            gate = ReplayGate(self._store)
            kwargs = {"min_trades": self._resolve_min_trades()}
            native = await self._evaluate_backtest_family(
                gate, gate_id, ctx, stage_inputs.replay_results_dir,
                stage_inputs, poll_interval_s, extra_evaluate_kwargs=kwargs,
                expected_exit_model='native_bracket',
            )
            if self._active_run and stage_inputs.replay_results_dir is None:
                self._stage_runs.prepare_next_child(self._active_run['run_id'], self._owner_id)
                self._active_job = None
                self._job_started = False
            legacy = await self._evaluate_backtest_family(
                gate, gate_id, ctx, None, stage_inputs, poll_interval_s,
                extra_evaluate_kwargs=kwargs, expected_exit_model='bar_close_heuristic',
                legacy_bar_exits=True,
            )
            models = {}
            for name, result in (('native', native), ('legacy', legacy)):
                models[name] = {**result.to_plain_dict(), 'verdict': result.verdict.value,
                                'artifact_path': result.artifact_path,
                                'artifact_sha256': result.artifact_sha256}
            from backend_nautilus.campaign.stage_runs import verify_dual_pair
            try:
                verify_dual_pair(gate_id, models)
                worst = worst_verdict((native.verdict, legacy.verdict))
                failed = next(((name, result) for name, result in (('native', native), ('legacy', legacy))
                               if result.verdict == worst and worst != Verdict.PASS), None)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                name = 'legacy' if str(exc).startswith('legacy exit model failed:') else 'pair'
                failed = next(((name, result) for name, result in (('native', native), ('legacy', legacy))
                               if result.verdict == Verdict.ENGINE_ERROR), None)
                if failed is None:
                    failed = (name, engine_error_result(gate_id=gate_id, ctx=ctx,
                        artifact_path=None, artifact_sha256=None, reason=str(exc)))
            details = {**native.to_plain_dict(), 'exit_models': models, 'dual_verdict_rule': 'severity-v1'}
            if failed:
                details['reason'] = f'{failed[0]} exit model failed: {failed[1].details.get("reason", failed[1].verdict.value)}'
            return replace(native, verdict=failed[1].verdict if failed else Verdict.PASS, details=details)
        if gate_id == "wfo":
            from backend_nautilus.campaign.stage_runs import _campaign_wfo_binding, attach_wfo_policy_binding
            binding = (_campaign_wfo_binding(self._store._conn, ctx.campaign_id, ctx.candidate_id)
                       if self._store is not None else None)
            recovered = getattr(self, '_recovered_wfo', None)
            native_inputs = replace(stage_inputs, wfo_json_path=recovered['native']['artifact_path'], wfo_workers=None) if recovered else stage_inputs
            native = await self._evaluate_wfo(ctx, native_inputs, poll_interval_s)
            if recovered:
                native = replace(native, details={**native.to_plain_dict(), 'source_path': recovered['native']['source_path']})
            if self._active_run and not recovered and stage_inputs.wfo_json_path is None:
                self._stage_runs.prepare_next_child(self._active_run['run_id'], self._owner_id)
                self._active_job = None
                self._job_started = False
            legacy_inputs = replace(stage_inputs, wfo_json_path=recovered['legacy']['artifact_path'], wfo_workers=None) if recovered else replace(stage_inputs, wfo_json_path=None)
            legacy = await self._evaluate_wfo(ctx, legacy_inputs, poll_interval_s, legacy_bar_exits=True)
            if recovered:
                legacy = replace(legacy, details={**legacy.to_plain_dict(), 'source_path': recovered['legacy']['source_path']})
            if self._active_run and not recovered and all(result.artifact_path and result.artifact_sha256 and result.details.get('source_path') for result in (native, legacy)):
                from backend_nautilus.campaign.stage_runs import _verified_wfo_recovery
                refs = {name: {'artifact_path': result.artifact_path, 'artifact_sha256': result.artifact_sha256,
                               'source_path': result.details['source_path']}
                        for name, result in (('native', native), ('legacy', legacy))}
                refs = attach_wfo_policy_binding(refs, binding)
                ref = 'dual-wfo-recovery-v1:' + json.dumps(refs, sort_keys=True, separators=(',', ':'))
                if _verified_wfo_recovery(ref, self._active_run['input_sha256'], binding):
                    self._stage_runs.set_dual_wfo_output(self._active_run['run_id'], self._owner_id, refs)
            models = {name: {**result.to_plain_dict(), 'verdict': result.verdict.value,
                             'artifact_path': result.artifact_path, 'artifact_sha256': result.artifact_sha256}
                      for name, result in (('native', native), ('legacy', legacy))}
            models = attach_wfo_policy_binding(models, binding)
            from backend_nautilus.campaign.stage_runs import verify_dual_pair, _verified_wfo_recovery
            try:
                verify_dual_pair(gate_id, models)
                if binding is not None:
                    ref = 'dual-wfo-recovery-v1:' + json.dumps(models, sort_keys=True, separators=(',', ':'))
                    if not _verified_wfo_recovery(ref, ctx.minted_yaml_sha256, binding):
                        raise ValueError('WFO policy binding or bounds mismatch')
                worst = worst_verdict((native.verdict, legacy.verdict))
                failed = next(((name, result) for name, result in (('native', native), ('legacy', legacy))
                               if result.verdict == worst and worst != Verdict.PASS), None)
            except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
                failed = next(((name, result) for name, result in (('native', native), ('legacy', legacy))
                               if result.verdict == Verdict.ENGINE_ERROR), None)
                if failed is None:
                    failed = ('pair', engine_error_result(gate_id=gate_id, ctx=ctx,
                        artifact_path=None, artifact_sha256=None, reason=str(exc)))
            details = {**native.to_plain_dict(), 'exit_models': models, 'dual_verdict_rule': 'severity-v1'}
            if failed:
                details['reason'] = f'{failed[0]} exit model failed: {failed[1].details.get("reason", failed[1].verdict.value)}'
            return replace(native, verdict=failed[1].verdict if failed else Verdict.PASS, details=details)
        if gate_id == "monte_carlo":
            from backend_nautilus.campaign.monte_carlo import evaluate_candidate
            try:
                evidence = evaluate_candidate(self._store, self._campaign_id, self._candidate_id)
                verdict = Verdict(evidence['verdict'])
                details = {'monte_carlo_evidence': evidence}
            except Exception as exc:
                verdict = Verdict.ENGINE_ERROR
                details = {'reason': f'monte carlo evaluation failed: {exc}'}
            return GateResult(gate_id='monte_carlo', campaign_id=self._campaign_id,
                              candidate_id=self._candidate_id, verdict=verdict,
                              artifact_path=None, artifact_sha256=None, details=details,
                              produced_at_ms=ctx.now_ms)
        if gate_id == "sensitivity":
            return await self._evaluate_sensitivity(ctx, stage_inputs, poll_interval_s)
        if gate_id == "scenarios":
            return self._evaluate_scenarios(ctx, stage_inputs)
        if gate_id == "latency":
            return self._evaluate_latency(ctx, stage_inputs)
        if gate_id == "approved_for_paper":
            return self._evaluate_approved_for_paper(ctx, stage_inputs)
        if gate_id in ("paper", "testnet"):
            from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected, _json_file
            evidence = EvidenceIngestStore(self._store._db_path)
            testnet_gate = (TestnetEvidenceGate(min_sessions=stage_inputs.testnet_min_sessions,
                                                max_age_days=stage_inputs.testnet_max_age_days)
                            if gate_id == 'testnet' else None)

            def verify_inputs():
                if gate_id == "paper":
                    snapshot, replay, verified = evidence.verified_paper_inputs(ctx.campaign_id, ctx.candidate_id, include_bytes=True)
                    if (os.path.normcase(os.path.abspath(snapshot)) != os.path.normcase(os.path.abspath(stage_inputs.paper_session_snapshot_path or ""))
                            or os.path.normcase(os.path.abspath(replay)) != os.path.normcase(os.path.abspath(stage_inputs.paper_replay_results_dir or ""))):
                        raise EvidenceRejected('paper inputs do not match ingested evidence')
                    return verified
                if not stage_inputs.candidate_evidence_path or not stage_inputs.sessions_root:
                    raise EvidenceRejected('testnet evidence missing')
                raw, manifest = _json_file(stage_inputs.candidate_evidence_path, dict)
                refs = manifest.get('sessions')
                if not isinstance(refs, list):
                    raise EvidenceRejected('invalid testnet evidence')
                root = Path(stage_inputs.sessions_root).resolve()
                snapshots = {}
                for ref in refs:
                    if not isinstance(ref, dict) or not isinstance(ref.get('snapshot_path'), str):
                        raise EvidenceRejected('invalid testnet evidence reference')
                    path = (root / ref['snapshot_path']).resolve()
                    if root not in path.parents:
                        raise EvidenceRejected('snapshot outside evidence root')
                    snapshot_raw = evidence.verify_stored_snapshot(ctx.campaign_id, ctx.candidate_id, 'testnet', path,
                                                                   expected_sha256=ref.get('snapshot_sha256'))
                    snapshot = json.loads(snapshot_raw)
                    if any(snapshot.get(k) != v or ref.get(k) != v for k, v in {
                        'campaign_id': ctx.campaign_id, 'candidate_id': ctx.candidate_id,
                        'strategy': ctx.strategy_name, 'strategy_yaml_sha256': ctx.minted_yaml_sha256,
                    }.items()) or snapshot.get('session_id') != ref.get('session_id'):
                        raise EvidenceRejected('snapshot identity mismatch')
                    snapshots[str(path)] = snapshot_raw
                return raw, snapshots

            try:
                verified = verify_inputs()
                if gate_id == "paper":
                    return PaperParityGate().evaluate(ctx, session_snapshot_path=stage_inputs.paper_session_snapshot_path,
                                                      replay_results_dir=stage_inputs.paper_replay_results_dir,
                                                      verified_bytes=verified)
                manifest, snapshots = verified
                return testnet_gate.evaluate(ctx, evidence_path=stage_inputs.candidate_evidence_path,
                                             sessions_root=stage_inputs.sessions_root,
                                             verified_manifest=manifest, verified_snapshots=snapshots)
            except (EvidenceRejected, OSError, ValueError, TypeError, KeyError) as exc:
                return GateResult(gate_id, ctx.campaign_id, ctx.candidate_id, Verdict.INCONCLUSIVE,
                                  None, None, {'reason': f'unverified evidence: {exc}'}, ctx.now_ms)
        if gate_id == "approved_for_real":
            links = self._approval_evidence_links()
            error = self._verify_approval_artifacts()
            if error:
                return GateResult(gate_id, ctx.campaign_id, ctx.candidate_id,
                                  Verdict.INCONCLUSIVE, None, None,
                                  {'evidence_links': links, 'reason': error}, ctx.now_ms)
            return ApprovedForRealGate().evaluate(ctx, evidence_links=links)
        raise UnknownStageError(
            f"gate_id={gate_id!r} sin handler declarado en driver.py"
        )

    def _snapshot_artifact(self, source: str) -> tuple[str, bytes]:
        """Bind evaluation and persisted evidence to one read of the source."""
        artifact = Path(source).read_bytes()
        digest = hashlib.sha256(artifact).hexdigest()
        directory = Path(self._results_root) / '.campaign_snapshots'
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / (digest + '.json')
        temporary = directory / (uuid.uuid4().hex + '.tmp')
        try:
            with open(temporary, 'xb') as handle:
                handle.write(artifact)
            try:
                os.link(temporary, target)
            except FileExistsError:
                pass
            if target.read_bytes() != artifact:
                raise ValueError('content-addressed snapshot mismatch')
        finally:
            temporary.unlink(missing_ok=True)
        return str(target), artifact

    async def _finish_dispatch_evaluation(self, fn, *args, **kwargs):
        try:
            result = await fn(*args, **kwargs)
        except BaseException:
            # Without committed gate evidence the started row stays outcome-less.
            self._pending_dispatch = None
            raise
        if getattr(self, '_pending_dispatch', None) is not None:
            self._completed_dispatches.append(self._pending_dispatch)
            self._pending_dispatch = None
        return result

    async def _evaluate_backtest_family(self, *args, **kwargs):
        return await self._finish_dispatch_evaluation(self._evaluate_backtest_family_impl, *args, **kwargs)

    async def _evaluate_backtest_family_impl(
        self,
        gate,
        gate_id: str,
        ctx: GateContext,
        results_dir: Optional[str],
        stage_inputs: StageInputs,
        poll_interval_s: float,
        *,
        extra_evaluate_kwargs: Optional[dict] = None,
        expected_exit_model: Optional[str] = None,
        legacy_bar_exits: bool = False,
    ) -> GateResult:
        if results_dir is None:
            is_from, is_to = self._store.get_in_sample_window(self._campaign_id)
            results_dir, spawn_error = await self._spawn_backtest(
                gate_id=gate_id, date_from=is_from, date_to=is_to,
                poll_interval_s=poll_interval_s,
                **({'legacy_bar_exits': True} if legacy_bar_exits else {}),
            )
            if results_dir is None:
                logging.getLogger(__name__).warning('%s child failed: %s', gate_id, spawn_error)
                return engine_error_result(
                    gate_id=gate_id, ctx=ctx, artifact_path=None,
                    artifact_sha256=None, reason='Backtest run failed',
                )
        try:
            snapshot, artifact = self._snapshot_artifact(str(Path(results_dir) / 'metrics.json'))
        except (OSError, ValueError) as exc:
            return engine_error_result(gate_id=gate_id, ctx=ctx, artifact_path=None,
                                       artifact_sha256=None, reason=f'metrics snapshot failed: {exc}')
        if expected_exit_model is not None:
            try:
                actual_model = json.loads(artifact).get('exit_model')
            except (ValueError, AttributeError):
                actual_model = None
            if actual_model != expected_exit_model:
                return engine_error_result(gate_id=gate_id, ctx=ctx, artifact_path=snapshot,
                    artifact_sha256=hashlib.sha256(artifact).hexdigest(),
                    reason=f'expected exit_model {expected_exit_model!r}, got {actual_model!r}')
        result = gate.evaluate(ctx, results_dir=results_dir, metrics_path=snapshot,
                               artifact_bytes=artifact, **(extra_evaluate_kwargs or {}))
        details = {**result.to_plain_dict(), 'source_results_dir': str(results_dir)}
        if gate_id == 'replay' and result.verdict is not Verdict.ENGINE_ERROR:
            details.update(maker_metrics(json.loads(artifact)))
        if gate_id in {'replay', 'oos'}:
            companions = {}
            for name in ('equity', 'trades'):
                try:
                    path, data = self._snapshot_artifact(str(Path(results_dir) / f'{name}.json'))
                except (OSError, ValueError) as exc:
                    if expected_exit_model is not None:
                        return engine_error_result(gate_id=gate_id, ctx=ctx, artifact_path=snapshot,
                            artifact_sha256=result.artifact_sha256,
                            reason=f'{expected_exit_model} {name} snapshot failed: {exc}')
                    continue
                companions[name] = {'path': path, 'sha256': hashlib.sha256(data).hexdigest()}
                if expected_exit_model is not None:
                    from backend_nautilus.campaign.performance import _check_sealed_ref
                    try:
                        payload = json.loads(artifact)
                        if 'companion_sha256' not in payload:
                            raise ValueError('producer companion seals missing')
                        _check_sealed_ref(payload, name, companions[name])
                    except Exception as exc:
                        return engine_error_result(gate_id=gate_id, ctx=ctx, artifact_path=snapshot,
                            artifact_sha256=result.artifact_sha256,
                            reason=f'{expected_exit_model} {name} companion mismatch: {exc}')
            details['companion_artifacts'] = companions
            details['companion_binding'] = {'candidate_id': ctx.candidate_id, 'gate_id': gate_id,
                                            'metrics_sha256': result.artifact_sha256,
                                            'digests': {name: ref['sha256'] for name, ref in companions.items()}}
        return replace(result, details=details)

    def _resolve_min_trades(self) -> Optional[int]:
        """Task 9.1 (`campaign-governance-layer`): resuelve el `min_trades`
        que el owner declaro en `StrategyBrief` (seccion 6,
        `campaign/authoring.py`) -- persistido verbatim en
        `campaigns.brief_json` (`store.get_campaign_full`, ver docstring de
        ese metodo: NUNCA proyecta `oos_from`/`oos_to`, pero SI `brief_json`
        completo) -- para que `ReplayGate` (`campaign/gates/
        backtest_gates.py`) lo haga cumplir contra `metrics.json["total_
        trades"]`.

        Fail-SOFT a `None` SOLO en el unico caso legitimamente ambiguo: un
        `brief_json` bien formado (JSON valido, raiz objeto) donde
        `min_trades` esta genuinamente AUSENTE (clave faltante o `None`
        explicito) -- "el owner no declaro un minimo", exactamente lo que
        `authoring.StrategyBrief.validate()` permite persistir. Ese caso
        sigue siendo un NO-OP total (comportamiento identico al gate
        pre-Task-9.1).

        Fail-LOUD (`CorruptCampaignBriefError`, judgment-day round 1, GRUPO
        F -- CRITICAL fix) en CUALQUIER otra condicion de lectura fallida:
        fila de campana ausente, `brief_json` no parseable, raiz no-objeto,
        o un `min_trades` PRESENTE pero mal tipado/no-positivo. Antes, las
        CUATRO condiciones de arriba colapsaban al mismo `None` fail-soft
        que "sin minimo declarado" -- indistinguibles para el caller, asi
        que un `brief_json` corrupto/tamperado DESACTIVABA en silencio el
        control del owner (fail-open exactamente donde el resto del paquete
        exige fail-closed, `errors.CorruptPersistedState`'s mismo criterio
        para `campaign_candidates.state`). `authoring.StrategyBrief.
        validate()` YA garantiza un `min_trades` entero positivo al
        PERSISTIR (`errors.InvalidMinTradesError`) -- un valor invalido
        sobreviviendo hasta esta lectura es evidencia de corrupcion, nunca
        de una ausencia legitima."""
        campaign_row = self._store.get_campaign_full(self._campaign_id)
        if campaign_row is None:
            raise CorruptCampaignBriefError(
                f"campaign_id={self._campaign_id!r}: fila de campana ausente "
                f"al resolver min_trades -- no se puede distinguir 'sin "
                f"minimo declarado' de 'brief ilegible'"
            )
        try:
            brief = json.loads(campaign_row["brief_json"])
        except (json.JSONDecodeError, TypeError) as exc:
            raise CorruptCampaignBriefError(
                f"campaign_id={self._campaign_id!r}: brief_json no es JSON "
                f"valido ({exc}) -- rehusado, nunca se asume 'sin minimo "
                f"declarado'"
            ) from exc
        if not isinstance(brief, dict):
            raise CorruptCampaignBriefError(
                f"campaign_id={self._campaign_id!r}: brief_json raiz no es "
                f"un objeto ({type(brief).__name__}) -- rehusado"
            )
        if "min_trades" not in brief or brief.get("min_trades") is None:
            return None
        min_trades = brief.get("min_trades")
        if isinstance(min_trades, bool) or not isinstance(min_trades, int) or min_trades <= 0:
            raise CorruptCampaignBriefError(
                f"campaign_id={self._campaign_id!r}: brief_json min_trades="
                f"{min_trades!r} presente pero mal tipado/invalido -- "
                f"authoring.StrategyBrief.validate() ya garantiza un int "
                f"positivo al persistir, asi que esto es evidencia de "
                f"corrupcion, nunca de 'sin minimo declarado'"
            )
        return min_trades

    async def _run_oos_gate(self, *args, **kwargs):
        return await self._finish_dispatch_evaluation(self._run_oos_gate_impl, *args, **kwargs)

    async def _run_oos_gate_impl(
        self,
        ctx: GateContext,
        minted_yaml_sha256: Optional[str],
        now_ms: int,
        stage_inputs: StageInputs,
        poll_interval_s: float,
    ) -> GateResult:
        gate = OosGate(self._store)
        if minted_yaml_sha256 is None:
            return engine_error_result(
                gate_id=gate.gate_id, ctx=ctx, artifact_path=None,
                artifact_sha256=None,
                reason=(
                    "candidato sin yaml_sha256 minteado -- OOS_PASSED es "
                    "downstream de MINTED"
                ),
            )
        from backend_nautilus.campaign.oos_policy import resolve_policy
        try:
            oos_policy = resolve_policy(self._store, self._campaign_id, self._candidate_id)
        except (ValueError, TypeError) as exc:
            return engine_error_result(gate_id=gate.gate_id, ctx=ctx, artifact_path=None,
                                       artifact_sha256=None, reason=f'invalid oos policy: {exc}')
        # `reveal_oos_window()` ES el acto de revelar (side-effect insert, o
        # retry legitimo del MISMO candidato+hash -- spec
        # `campaign-oos-onelook`). Propaga `OosAlreadySpentError`/
        # `OosRevealNotEligibleError`/`CampaignNotFound`/`CandidateNotFound`
        # tal cual -- son refusals de USO del mecanismo OOS, no un veredicto
        # de gate, y `advance()` no las convierte en `ENGINE_ERROR`.
        oos_from, oos_to = self._store.reveal_oos_window(
            campaign_id=self._campaign_id,
            candidate_id=self._candidate_id,
            yaml_sha256=minted_yaml_sha256,
            ts_ms=now_ms,
        )
        results_dir = stage_inputs.oos_results_dir
        if results_dir is None:
            results_dir, spawn_error = await self._spawn_backtest(
                gate_id="oos", date_from=oos_from, date_to=oos_to,
                poll_interval_s=poll_interval_s,
            )
            if results_dir is None:
                logging.getLogger(__name__).warning('OOS child failed: %s', spawn_error)
                return engine_error_result(
                    gate_id=gate.gate_id, ctx=ctx, artifact_path=None,
                    artifact_sha256=None, reason='OOS run failed',
                )
        result = gate.evaluate(
            ctx, results_dir=results_dir,
            expected_oos_from=oos_from, expected_oos_to=oos_to, oos_policy=oos_policy,
        )
        if result.artifact_sha256 is None:
            return engine_error_result(gate_id=gate.gate_id, ctx=ctx, artifact_path=None,
                                       artifact_sha256=None, reason='OOS metrics snapshot unavailable')
        try:
            snapshot, artifact = self._snapshot_artifact(str(Path(results_dir) / 'metrics.json'))
            if hashlib.sha256(artifact).hexdigest() != result.artifact_sha256:
                raise ValueError('metrics changed after evaluation')
        except (OSError, ValueError):
            return engine_error_result(gate_id=gate.gate_id, ctx=ctx, artifact_path=None,
                                       artifact_sha256=None, reason='OOS metrics snapshot unavailable')
        companions = {}
        for name in ('equity', 'trades'):
            try:
                path, data = self._snapshot_artifact(str(Path(results_dir) / f'{name}.json'))
            except (OSError, ValueError):
                continue
            companions[name] = {'path': path, 'sha256': hashlib.sha256(data).hexdigest()}
        diagnostics = (maker_metrics(json.loads(artifact)) if result.verdict is not Verdict.ENGINE_ERROR else {})
        return replace(result, artifact_path=snapshot, details={**result.to_plain_dict(), **diagnostics,
                       'companion_artifacts': companions,
                       'companion_binding': {'candidate_id': ctx.candidate_id, 'gate_id': gate.gate_id,
                                             'metrics_sha256': result.artifact_sha256,
                                             'digests': {name: ref['sha256'] for name, ref in companions.items()}}})

    async def _evaluate_wfo(self, *args, **kwargs):
        return await self._finish_dispatch_evaluation(self._evaluate_wfo_impl, *args, **kwargs)

    async def _evaluate_wfo_impl(
        self, ctx: GateContext, stage_inputs: StageInputs, poll_interval_s: float,
        legacy_bar_exits: bool = False,
    ) -> GateResult:
        gate = WfoGate(self._store, accept_warning=stage_inputs.accept_wfo_warning,
                       max_fold_profit_share=stage_inputs.wfo_max_fold_profit_share)
        wfo_json_path = stage_inputs.wfo_json_path
        if wfo_json_path is None:
            is_from, is_to = self._store.get_in_sample_window(self._campaign_id)
            wfo_json_path, spawn_error = await self._spawn_wfo(
                date_from=is_from, date_to=is_to, poll_interval_s=poll_interval_s,
                seconds_per_day=stage_inputs.wfo_seconds_per_day,
                fixed_overhead_s=stage_inputs.wfo_fixed_overhead_s,
                workers=stage_inputs.wfo_workers, legacy_bar_exits=legacy_bar_exits,
            )
            if wfo_json_path is None:
                logging.getLogger(__name__).warning('WFO child failed: %s', spawn_error)
                return engine_error_result(
                    gate_id=gate.gate_id, ctx=ctx, artifact_path=None,
                    artifact_sha256=None, reason='WFO run failed',
                )
        source_path = str(Path(wfo_json_path).resolve())
        try:
            snapshot, raw = self._snapshot_artifact(wfo_json_path)
            payload = json.loads(raw)
            expected = 'bar_close_heuristic' if legacy_bar_exits else 'native_bracket'
            if not wfo_exit_model_matches(payload, expected):
                raise ValueError(f'fold exit_model does not match {expected}')
        except (OSError, ValueError, TypeError) as exc:
            return engine_error_result(gate_id=gate.gate_id, ctx=ctx, artifact_path=None,
                                       artifact_sha256=None, reason=f'WFO read-back failed: {exc}')
        result = gate.evaluate(ctx, wfo_json_path=snapshot)
        return replace(result, details={**result.to_plain_dict(), 'source_path': source_path})

    async def _evaluate_sensitivity(self, *args, **kwargs):
        return await self._finish_dispatch_evaluation(self._evaluate_sensitivity_impl, *args, **kwargs)

    async def _evaluate_sensitivity_impl(
        self, ctx: GateContext, stage_inputs: StageInputs, poll_interval_s: float
    ) -> GateResult:
        """Phase 8 (`campaign-governance-layer`): a diferencia del resto de
        `_evaluate_*`, esta version SI puede spawnear un subprocess real
        (`_spawn_robustness`, ver su docstring) -- cierra el ultimo hueco de
        la escalera post-MINTED sin spawn (ver docstring de modulo,
        'Alcance explicito'). `robustness_json_path` provisto por el caller
        sigue evitando el spawn por completo (comportamiento sin cambio)."""
        gate = SensitivityGate(self._store, stage_inputs.sensitivity_thresholds)
        robustness_json_path = stage_inputs.robustness_json_path
        try:
            oat_declaration = self._approved_oat_declaration()
        except (ValueError, TypeError) as exc:
            return engine_error_result(gate_id=gate.gate_id, ctx=ctx, artifact_path=None,
                                       artifact_sha256=None,
                                       reason=f'sensitivity cannot pass without verified OAT: {exc}')
        if (oat_declaration is not None and robustness_json_path is not None
                and not self._sensitivity_recovered):
            return engine_error_result(
                gate_id=gate.gate_id, ctx=ctx, artifact_path=None, artifact_sha256=None,
                reason=('sensitivity cannot pass without verified OAT: OAT is declared, so the '
                        'robustness artifact must come from the campaign sensitivity child'))
        if robustness_json_path is None:
            # Ambos refusals de USO se evaluan ANTES de tocar el store para
            # resolver el directorio de resultados o de spawnear nada --
            # mismo criterio que el resto de la taxonomia Fase 4/8
            # (`CacheFlagRefusedError`, `CandidateNotMintedError`, ...):
            # errores de invocacion del driver son excepciones, nunca un
            # `GateResult` `ENGINE_ERROR` (ese contrato queda reservado para
            # un fallo GENUINO del subprocess/artefacto ya en curso).
            override = stage_inputs.sensitivity_n_trials
            n_trials = self._resolved_sensitivity_trials
            replay_results_dir = self._resolve_replay_results_dir(stage_inputs)
            robustness_json_path, spawn_error = await self._spawn_robustness(
                results_dir=replay_results_dir,
                n_trials=n_trials,
                trial_definition=('campaign search-cost ledger' if override is None
                                  else 'operator override (>= campaign search-cost ledger)'),
                poll_interval_s=poll_interval_s,
                oat_declaration=oat_declaration,
                stage_inputs=stage_inputs,
            )
            if robustness_json_path is None:
                logging.getLogger(__name__).warning('Sensitivity child failed: %s', spawn_error)
                return engine_error_result(
                    gate_id=gate.gate_id, ctx=ctx, artifact_path=None,
                    artifact_sha256=None, reason='Sensitivity run failed',
                )
        produced_robustness_path = robustness_json_path
        try:
            robustness_json_path, artifact = self._snapshot_artifact(robustness_json_path)
        except (OSError, ValueError) as exc:
            return engine_error_result(gate_id=gate.gate_id, ctx=ctx, artifact_path=None,
                                       artifact_sha256=None, reason=f'robustness snapshot failed: {exc}')
        # Bind to the claimed plan and also fail closed if the ledger grew.
        ledger_count = self._search_cost.count_trials(ctx.campaign_id)
        resolved = self._resolved_sensitivity_trials
        resolved_source = 'override' if stage_inputs.sensitivity_n_trials is not None else 'ledger'
        source = ('recovered' if self._sensitivity_recovered else
                  'supplied' if stage_inputs.robustness_json_path is not None else
                  'ledger' if override is None else 'override')
        echoed = None
        try:
            echoed = json.loads(artifact)['overfit_stats']['n_trials']
            if isinstance(echoed, bool) or not isinstance(echoed, int) or echoed < max(resolved, ledger_count):
                raise ValueError(f'n_trials={echoed!r}, resolved_n_trials={resolved}, ledger={ledger_count}')
        except (OSError, ValueError, TypeError, KeyError) as exc:
            error = engine_error_result(gate_id=gate.gate_id, ctx=ctx,
                artifact_path=str(robustness_json_path), artifact_sha256=None,
                reason=f'robustness n_trials missing or below resolved plan/current ledger: {exc}')
            return replace(error, details={**error.to_plain_dict(), 'n_trials': echoed,
                'n_trials_source': source, 'ledger_n_trials': ledger_count,
                'resolved_n_trials': resolved, 'resolved_n_trials_source': resolved_source})
        result = gate.evaluate(ctx, robustness_json_path=robustness_json_path, artifact_bytes=artifact)
        oat_details = None
        if oat_declaration is not None and result.verdict != Verdict.PASS:
            # L9(7): declared but never run because DSR did not pass.
            oat_details = dict(OAT_SKIPPED_DSR)
        if result.verdict == Verdict.PASS and oat_declaration is not None:
            def oat_error(reason):
                return engine_error_result(gate_id=gate.gate_id, ctx=ctx,
                    artifact_path=str(robustness_json_path), artifact_sha256=None,
                    reason=f'OAT evidence inconclusive: {reason}')
            try:
                yaml_bytes = self._candidate_yaml_path().read_bytes()
                work_dir = self._oat_work_dir(oat_declaration, stage_inputs.oat_min_robust_fraction,
                                              yaml_bytes)
            except (OSError, ValueError, TypeError) as exc:
                return oat_error(f'candidate YAML/plan unavailable: {exc}')
            if hashlib.sha256(yaml_bytes).hexdigest() != ctx.minted_yaml_sha256:
                return oat_error('candidate YAML differs from the minted YAML')
            oat_path = work_dir / 'oat.json'
            try:
                oat_bytes = oat_path.read_bytes()
                is_from, is_to = self._store.get_in_sample_window(self._campaign_id)
                oat_verdict_value, oat_summary, oat_reason = verify_oat_artifact(
                    oat_path, yaml_bytes, oat_declaration,
                    stage_inputs.oat_min_robust_fraction, _load_strategy_dict,
                    is_window=(is_from, is_to),
                    robustness_sha256=hashlib.sha256(artifact).hexdigest(),
                    expected_replay_identity=replay_identity(is_from, is_to))
                reread = oat_path.read_bytes()
            except (OSError, ValueError, TypeError) as exc:
                return oat_error(f'oat artifact unreadable: {exc}')
            if oat_summary is not None:
                if hashlib.sha256(reread).hexdigest() != hashlib.sha256(oat_bytes).hexdigest():
                    oat_verdict_value, oat_reason = Verdict.INCONCLUSIVE, 'oat artifact changed during evaluation'
                oat_summary = {**oat_summary, 'artifact_path': str(oat_path),
                               'artifact_sha256': hashlib.sha256(oat_bytes).hexdigest()}
            if oat_verdict_value == Verdict.INCONCLUSIVE:
                return oat_error(oat_reason)
            oat_details = oat_summary
            if oat_verdict_value == Verdict.FAIL:
                result = replace(result, verdict=Verdict.FAIL,
                                 details={**result.to_plain_dict(), 'reason': 'oat_not_robust'})
        if result.artifact_sha256 != hashlib.sha256(artifact).hexdigest():
            return engine_error_result(gate_id=gate.gate_id, ctx=ctx,
                artifact_path=str(robustness_json_path), artifact_sha256=None,
                reason='robustness artifact changed during evaluation')
        details = {**result.to_plain_dict(), 'n_trials': echoed,
            'n_trials_source': source, 'ledger_n_trials': ledger_count,
            'resolved_n_trials': resolved, 'resolved_n_trials_source': resolved_source}
        if oat_details is not None:
            details['oat'] = oat_details
        return replace(result, details=details)

    def _approved_oat_declaration(self) -> Optional[dict]:
        """Return the owner-approved OAT declaration, or None when OAT is not declared.

        Raises ValueError when OAT is declared but the approval binding is broken."""
        candidate = self._store.get_candidate_full(self._candidate_id)
        raw_params = candidate['params_json'] if candidate else None
        params = json.loads(raw_params) if raw_params is not None else {}
        if not isinstance(params, dict):
            raise ValueError('parameters are not an object')
        approved_sha = candidate['approved_params_sha256'] if candidate else None
        if approved_sha is not None:
            # JD-A-001: whenever an approval exists, the stored parameters must be the
            # approved ones before "OAT not declared" can be concluded.
            if (raw_params is None or candidate['owner_approval_ts_ms'] is None or
                    authoring.compute_params_sha256(raw_params) != approved_sha):
                raise ValueError('OAT approval binding invalid')
        elif 'oat' in params:
            raise ValueError('OAT approval binding invalid')
        if 'oat' not in params:
            return None
        declaration = params['oat']
        if not isinstance(declaration, dict) or not isinstance(declaration.get('parameters'), dict):
            raise ValueError('OAT declaration malformed')
        return declaration

    def _candidate_yaml_path(self) -> Path:
        return Path(self._strategies_dir) / f'{self._strategy_name}.yaml'

    def _oat_work_dir(self, declaration: dict, threshold: float, yaml_bytes: Optional[bytes] = None) -> Path:
        """L9(2): deterministic OAT work dir, independent of the job output name, so
        retries and recovered runs resume the same per-point progress."""
        if yaml_bytes is None:
            yaml_bytes = self._candidate_yaml_path().read_bytes()
        is_from, is_to = self._store.get_in_sample_window(self._campaign_id)
        binding = oat_binding(yaml_bytes, declaration, is_from, is_to, _load_strategy_dict)
        root = (Path(self._results_root) / '_campaign_oat').resolve()
        # Hash opaque IDs rather than interpreting them as path components.
        campaign = hashlib.sha256(self._campaign_id.encode('utf-8')).hexdigest()
        candidate = hashlib.sha256(self._candidate_id.encode('utf-8')).hexdigest()
        work = (root / campaign / candidate / binding[:32]).resolve()
        if not work.is_relative_to(root):
            raise ValueError('OAT work directory escapes results root')
        return work

    def _resolve_replay_results_dir(self, stage_inputs: StageInputs) -> str:
        """Resuelve el directorio de resultados que `_spawn_robustness`
        debe analizar -- SIEMPRE la corrida REPLAY (la fiel `nautilus_
        trade_fill`), NUNCA Cribado (CLAUDE.md 'Cribado NUNCA para PnL/WR').

        Orden de resolucion (documentado, sin adivinar):
        1. `stage_inputs.replay_results_dir`, si el caller lo proveyo
           explicitamente en ESTA llamada a `advance()`.
        2. La fila PASS ya persistida en `campaign_gate_results` para
           `gate_id='replay'` de este candidato (`store.list_gate_results`,
           la MISMA fuente de verdad que `reporting.py` usa para el
           historial de evidencia) -- se toma la ULTIMA (mas reciente) fila
           que matchea `gate_id == 'replay'` y `verdict == 'PASS'`, y se
           reconstruye el directorio desde su `artifact_path`
           (`Path(artifact_path).parent`, ya que `ReplayGate.evaluate`
           SIEMPRE estampa `artifact_path=str(<results_dir>/metrics.json)`
           -- ver `backtest_gates.py::ReplayGate.evaluate`). Solo puede
           existir UNA fila PASS de `gate_id='replay'` en el flujo normal
           (una vez REPLAY_PASSED, `_next_gate_id` ya no vuelve a mapear a
           `'replay'` para este candidato), pero se toma la ultima por si
           acaso, nunca la primera.

        Si NINGUNA de las dos fuentes existe, rehusa fail-loud con
        `SensitivityReplayResultsDirUnavailableError` en vez de adivinar un
        directorio o caer silenciosamente al de otro stage (ej. CRIBADO,
        cuyo `result_class` es estructuralmente distinto -- `SCREENING`, no
        `VALIDATED` -- y cuyo PnL/WR CLAUDE.md prohibe usar)."""
        if stage_inputs.replay_results_dir is not None:
            return stage_inputs.replay_results_dir
        for row in reversed(self._store.list_gate_results(self._candidate_id)):
            if (
                row["gate_id"] == "replay"
                and row["verdict"] == Verdict.PASS.value
                and row["artifact_path"]
            ):
                details = json.loads(row['details_json'])
                return details.get('source_results_dir') or str(Path(row["artifact_path"]).parent)
        raise SensitivityReplayResultsDirUnavailableError(
            f"campaign_id={self._campaign_id!r} candidate_id="
            f"{self._candidate_id!r}: SENSITIVITY_PASSED esta por spawnear "
            f"scripts/run_robustness.py pero no hay directorio de "
            f"resultados REPLAY disponible -- ni StageInputs.replay_"
            f"results_dir fue provisto, ni existe una fila PASS persistida "
            f"de gate_id='replay' en campaign_gate_results para este "
            f"candidato"
        )

    def _evaluate_scenarios(self, ctx: GateContext, stage_inputs: StageInputs) -> GateResult:
        gate = ScenariosGate(self._store, accept_caution=stage_inputs.accept_scenarios_caution)
        return gate.evaluate(ctx, results_root=stage_inputs.results_root)

    def _evaluate_latency(self, ctx: GateContext, stage_inputs: StageInputs) -> GateResult:
        gate = LatencyGate()
        return gate.evaluate(ctx, results_root=stage_inputs.latency_results_root)

    def _evaluate_approved_for_paper(self, ctx: GateContext, stage_inputs: StageInputs) -> GateResult:
        scenarios_gate = ScenariosGate(
            self._store, accept_caution=stage_inputs.accept_scenarios_caution
        )
        latency_gate = LatencyGate()
        gate = ApprovedForPaperGate(scenarios_gate=scenarios_gate, latency_gate=latency_gate)
        return gate.evaluate(
            ctx,
            scenarios_results_root=stage_inputs.results_root,
            latency_results_root=stage_inputs.latency_results_root,
        )

    def _verify_approval_artifacts(self) -> str | None:
        """Reopen the exact prerequisite artifacts and their referenced files."""
        def verify(path, digest):
            if not isinstance(path, str) or not path or not isinstance(digest, str) or not digest:
                raise ValueError('missing artifact path or hash')
            if hashlib.sha256(Path(path).read_bytes()).hexdigest() != digest:
                raise ValueError(f'artifact hash mismatch: {path}')

        try:
            from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
            evidence_store = EvidenceIngestStore(self._store._db_path)
            rows = self._store.list_gate_results(self._candidate_id)
            for gate in ('replay', 'paper', 'testnet'):
                row = next(r for r in rows if r['gate_id'] == gate and r['verdict'] == 'PASS')
                verify(row['artifact_path'], row['artifact_sha256'])
                details = json.loads(row['details_json'])
                if gate == 'paper':
                    refs = details['artifact_refs']
                    for name in ('metrics', 'trades', 'snapshot'):
                        verify(refs[name]['path'], refs[name]['sha256'])
                    evidence_store.verify_stored_snapshot(self._campaign_id, self._candidate_id, 'paper', refs['snapshot']['path'], expected_sha256=refs['snapshot']['sha256'])
                if gate == 'testnet':
                    sessions = details['accepted_sessions']
                    policy = details.get('policy')
                    minimum, age = details.get('min_sessions'), details.get('max_age_days')
                    if (not isinstance(policy, dict) or type(minimum) is not int or minimum < 1
                            or type(age) is not int or age < 0 or type(policy.get('now_ms')) is not int
                            or policy.get('min_sessions') != minimum or policy.get('max_age_days') != age):
                        raise ValueError('invalid testnet policy')
                    if not isinstance(sessions, list):
                        raise ValueError('missing accepted testnet sessions')
                    root = Path(details['sessions_root']).resolve()
                    def signed(path, digest):
                        """Verified snapshot bytes, or None for an excluded legacy session."""
                        try:
                            return evidence_store.verify_stored_snapshot(self._campaign_id, self._candidate_id, 'testnet', path, expected_sha256=digest)
                        except EvidenceRejected as exc:
                            if exc.reason != 'unsigned_legacy':
                                raise
                            logging.getLogger(__name__).warning('Excluded testnet session %s: unsigned_legacy', path)
                            return None
                    # JD-A-301: the threshold is counted over the HASH-BOUND evidence manifest;
                    # the gate details may only name sessions that the manifest contains.
                    # Single read: the manifest counted is exactly the hash-bound one.
                    manifest_raw = Path(row['artifact_path']).read_bytes()
                    if hashlib.sha256(manifest_raw).hexdigest() != row['artifact_sha256']:
                        raise ValueError('testnet evidence manifest changed')
                    evidence = json.loads(manifest_raw)
                    manifest = {}
                    for entry in evidence['sessions']:
                        path = (root / entry['snapshot_path']).resolve()
                        if root not in path.parents:
                            raise ValueError('testnet snapshot escapes sessions root')
                        manifest[str(path)] = entry['snapshot_sha256']
                    for session in sessions:
                        path = Path(session['snapshot_path']).resolve()
                        if manifest.get(str(path)) != session['snapshot_sha256']:
                            raise ValueError('accepted testnet session is not in the evidence manifest')
                    accepted, paths, hashes = set(), set(), set()
                    for path_text, digest in manifest.items():
                        path = Path(path_text)
                        raw = signed(path, digest)
                        if raw is None:
                            continue
                        snapshot = json.loads(raw)
                        session_id = snapshot.get('session_id')
                        session = {'snapshot_sha256': digest}
                        if (not isinstance(session_id, str) or snapshot.get('session_id') != session_id
                                or session_id in accepted or str(path) in paths or session['snapshot_sha256'] in hashes):
                            raise ValueError('invalid or duplicate testnet session')
                        paths.add(str(path))
                        hashes.add(session['snapshot_sha256'])
                        try:
                            recent = 0 <= policy['now_ms'] - int(snapshot['heartbeat_ts']) <= age * 86400000
                        except (KeyError, TypeError, ValueError):
                            recent = False
                        if recent:
                            accepted.add(session_id)
                    if len(accepted) < minimum:
                        raise ValueError('testnet signed session threshold not met')
        except (OSError, ValueError, KeyError, TypeError, StopIteration) as exc:
            return f'approval evidence unavailable or invalid: {exc}'
        return None

    def _approval_evidence_links(self) -> dict[str, dict[str, int | str]]:
        """Return exactly one PASS row with a concrete hash for each prerequisite."""
        links: dict[str, dict[str, int | str]] = {}
        gate_results = self._store.list_gate_results(self._candidate_id)
        for gate_id in ("replay", "paper", "testnet"):
            rows = [
                row
                for row in gate_results
                if row["gate_id"] == gate_id
                and row["verdict"] == Verdict.PASS.value
                and isinstance(row["artifact_sha256"], str)
                and row["artifact_sha256"]
            ]
            if len(rows) != 1:
                raise UnknownStageError(
                    f"approved_for_real requires exactly one hashed PASS {gate_id!r} evidence row"
                )
            row = rows[0]
            links[gate_id] = {
                "id": row["id"],
                "sha256": row["artifact_sha256"],
                "verdict": row["verdict"],
            }
        return links

    # ------------------------------------------------------------------
    # Real engine spawn (verified CLIs only -- run_backtest_nautilus.py /
    # run_wfo_nautilus.py). Reuses JobManager/resolve_nautilus_python
    # EXCLUSIVELY -- never a second job-store mechanism.
    # ------------------------------------------------------------------

    async def _await_job(self, job, *, poll_interval_s: float) -> None:
        """Espera (polling) a que `job` alcance un estado terminal
        (`_subprocess_job.TERMINAL_STATUSES`). `asyncio.sleep`, nunca
        `time.sleep` -- ver docstring de modulo, "No lee reloj..."."""
        run = self._active_run
        self._active_job = job
        self._job_started = getattr(job, 'proc', None) is not None
        output = getattr(job, 'output_path', None)
        if run and output is not None:
            self._stage_runs.set_output(run['run_id'], self._owner_id, self._job_output(job))
        last_heartbeat = self._stage_runs.clock() if run else None
        pid = getattr(getattr(job, "proc", None), "pid", None)
        if run and isinstance(pid, int) and not isinstance(pid, bool):
            try:
                identity = self._stage_runs.probe.identity(pid)
                if identity.alive and identity.created_at is not None:
                    self._stage_runs.mark_spawned(run["run_id"], self._owner_id, pid, identity.created_at)
            except ProbeError:
                pass
        while job.status not in TERMINAL_STATUSES:
            if run and run['deadline_at_ms'] is not None and self._stage_runs.clock() >= run['deadline_at_ms']:
                raise StageRunBusy('deadline_exceeded', run)
            if run and self._stage_runs.clock() - last_heartbeat >= self._stage_lease_ms / 3:
                self._stage_runs.heartbeat(run["run_id"], self._owner_id, self._stage_lease_ms)
                last_heartbeat = self._stage_runs.clock()
            await asyncio.sleep(poll_interval_s)

    def _job_output(self, job):
        output = Path(job.output_path)
        if not output.is_absolute() and isinstance(self._jobs, JobManager):
            output = _subprocess_job.PROJECT_ROOT / output
        return str(output)

    def _brief_execution_argv(self, *, stage: str) -> list[str]:
        """Read the persisted brief and translate its declared economics."""
        campaign_row = self._store.get_campaign_full(self._campaign_id)
        if campaign_row is None:
            raise _BriefExecutionError(f"campaign_id={self._campaign_id!r}: campaign row missing")
        try:
            brief = json.loads(campaign_row["brief_json"])
        except (json.JSONDecodeError, TypeError) as exc:
            raise _BriefExecutionError(f"brief_json is not valid JSON ({exc})") from exc
        return brief_execution_argv(brief, stage=stage)

    def _finish_dispatch(self, outcome):
        if getattr(self, '_pending_dispatch', None) is not None:
            self._store.record_dispatch_outcome(self._pending_dispatch, outcome, self._clock())
            self._pending_dispatch = None

    async def _ledger_spawn(self, stage, dispatch_type, date_from, date_to, **kwargs):
        if self._campaign_id is None and self._candidate_id is None:
            return await self._jobs.spawn(**kwargs)
        if self._store is None or self._campaign_id is None or self._candidate_id is None:
            raise ValueError('dispatch ledger campaign/candidate context unavailable')
        candidate = self._store.get_candidate(self._candidate_id)
        campaign = self._store.get_campaign_full(self._campaign_id)
        if candidate is None or campaign is None or candidate['campaign_id'] != self._campaign_id:
            raise ValueError('dispatch ledger campaign/candidate context unavailable')
        identity = dispatch_trial_identity(candidate['yaml_sha256'], date_from, date_to,
                                           json.loads(campaign['brief_json']))
        if stage == 'oos':
            identity = hashlib.sha256(identity.encode('utf-8')).hexdigest()
        self._pending_dispatch = self._store.record_dispatch_started(
            self._campaign_id, self._candidate_id, stage, dispatch_type, identity,
            'selection' if stage in ('cribado', 'replay') else 'validation', self._clock())
        try:
            return await self._jobs.spawn(**kwargs)
        except (HTTPException, OSError):
            self._finish_dispatch('not_started')
            raise

    async def _spawn_backtest(
        self, *, gate_id: str, date_from: str, date_to: str, poll_interval_s: float,
        legacy_bar_exits: bool = False,
    ):
        """Spawnea `run_backtest_nautilus.py` (Replay Nautilus por default;
        `--use-nautilus-cache` SOLO cuando `gate_id == 'cribado'`) sobre
        `[date_from, date_to]`, espera su finalizacion, y devuelve
        `(results_dir, error)`. `error` es `None` en exito; en fallo, un
        string legible -- NUNCA levanta por un fallo de subprocess/job (el
        caller lo convierte en un `GateResult` `ENGINE_ERROR` via
        `engine_error_result`, nunca en una excepcion, spec
        `campaign-gate-contract` "ENGINE_ERROR es un veredicto valido").
        CORRECCION (judgment-day round 1, GRUPO C -- WARNING): esta promesa
        era FALSA antes de este fix -- `JobManager.spawn()` (`_subprocess_
        job.py`) levanta `fastapi.HTTPException` cruda para el 409
        single-flight (otro job del MISMO `JobManager` sigue `running`) y
        para el 500 de un `Popen` fallido, y ninguno de los dos se
        capturaba: la excepcion HTTP-flavored escapaba de este metodo (y por
        lo tanto de `advance()`/`resume()`, un contexto no-HTTP) SIN dejar
        evidencia persistida. Ahora ambos casos se capturan aca y se
        convierten al MISMO contrato de retorno `(None, error)`.

        CORRECCION (judgment-day round 2, GRUPO A -- WARNING, ambos jueces):
        la promesa seguia siendo PARCIALMENTE falsa incluso despues del fix
        de arriba -- `JobManager.spawn()` tambien puede levantar un `OSError`
        crudo ANTES de llegar al `Popen` (que es lo unico que su propio
        `try` envuelve): `scratch_dir()`'s `mkdir` (disco lleno, permiso
        denegado, `results_root` invalido), `logs_dir.mkdir`, y
        `open(job.log_path, "w")` (`_subprocess_job.py`, preambulo de I/O de
        `spawn()`) quedan FUERA de ese `try` y por lo tanto fuera del catch
        `HTTPException` de arriba. Ahora tambien se captura `OSError` aca y
        se convierte al MISMO contrato de retorno -- deliberadamente NO
        `Exception` desnuda: solo lo que el preambulo de I/O de `spawn()`
        puede realisticamente levantar, para no enmascarar errores de
        programacion genuinos del driver mismo.

        NOTA (reuso deliberado, no una segunda convencion): `JobManager.
        spawn()` siempre agrega `--output <scratch>/<prefix>_<job_id>.json`
        al cmd -- pensado originalmente para CLIs que escriben UN archivo en
        esa ruta exacta (WFO/Scenarios). `run_backtest_nautilus.py --output`
        en cambio espera un DIRECTORIO (`_make_output_dir`,
        `os.makedirs(out_dir, exist_ok=True)` sin importar la extension del
        nombre) -- pasar `job.output_path` (con sufijo `.json` por
        convencion de `JobManager`) igual FUNCIONA: se crea un directorio con
        ese nombre y `metrics.json`/`trades.json`/etc terminan DENTRO. Es un
        reuso verificado del contrato de argv existente (`--output <path>
        --yes`), no un segundo mecanismo de spawn -- la diferencia semantica
        (archivo vs. directorio) queda documentada aca, no oculta.
        """
        cmd_args = [
            "--strategy", self._strategy_name,
            "--strategies-dir", self._strategies_dir,
            "--from", date_from,
            "--to", date_to,
        ]
        try:
            cmd_args += self._brief_execution_argv(stage=gate_id)
        except _BriefExecutionError as exc:
            return None, f"brief execution cannot be honored for {gate_id}: {exc}"
        if gate_id == _CRIBADO_GATE_ID:
            # `--use-nautilus-cache` EXIGE `--execution-mode compat_fixed_slippage`:
            # el screening por cache no soporta `nautilus_trade_fill` (el default
            # del CLI) y aborta con "Nautilus-native cache screening supports only
            # --execution-mode compat_fixed_slippage". Omitir el modo hacia que
            # TODO spawn de Cribado muriera -- detectado corriendo una campana
            # real, no por los tests (el contrato de argv verifica que el argv
            # PARSEE, no que la COMBINACION sea valida en runtime). CLAUDE.md
            # "Terminologia canonica de backtesting" ya declara el par:
            # Cribado = `--use-nautilus-cache` (+compat).
            cmd_args.extend(
                ["--use-nautilus-cache", "--execution-mode", "compat_fixed_slippage"]
            )
        else:
            try:
                cmd_args += maker_replay_argv_for_strategy(self._strategies_dir, self._strategy_name)
            except OSError as exc:
                return None, f"cannot read strategy execution for {gate_id}: {exc}"
        if legacy_bar_exits:
            if gate_id != 'replay':
                raise ValueError('legacy exit model is only supported for replay')
            cmd_args.append('--legacy-bar-exits')
        _assert_no_cache_flag_for_stage(gate_id, cmd_args)

        try:
            job = await self._ledger_spawn(gate_id, 'legacy' if legacy_bar_exits else 'native', date_from, date_to,
                cli_script=_BACKTEST_CLI,
                cmd_args=cmd_args,
                output_filename_prefix="backtest",
                log_label=f"campaign-{gate_id}",
                metadata={
                    "strategy": self._strategy_name,
                    "gate_id": gate_id,
                    "from": date_from,
                    "to": date_to,
                },
                allow_cache_flag=(gate_id == _CRIBADO_GATE_ID),
            )
        except HTTPException as exc:
            # GRUPO C (judgment-day round 1, WARNING): `JobManager.spawn()`
            # levanta `HTTPException` cruda para dos condiciones -- 409
            # single-flight (otro job de ESTE mismo JobManager sigue
            # `running`) y 500 (el propio `Popen` fallo al lanzar el
            # subprocess). El docstring de este metodo promete "NUNCA levanta
            # por un fallo de subprocess/job" -- antes de este fix esa
            # promesa era falsa: ninguno de los dos casos se capturaba, asi
            # que una excepcion HTTP-flavored escapaba de un contexto no-HTTP
            # (`advance()`/`resume()`) SIN dejar una fila de evidencia
            # persistida (a diferencia del path documentado de ENGINE_ERROR).
            # Convertida aca al MISMO contrato de retorno `(None, error)` que
            # cualquier otro fallo de spawn -- el caller la vuelve
            # `ENGINE_ERROR` via `engine_error_result`, CON evidencia.
            return None, f"JobManager.spawn() raised HTTPException({exc.status_code}): {exc.detail}"
        except OSError as exc:
            # GRUPO A (judgment-day round 2, WARNING): `spawn()`'s I/O
            # preambulo (`scratch_dir().mkdir`, `logs_dir.mkdir`, `open(log_
            # path, "w")`) corre ANTES de su `try` de `Popen` -- un fallo de
            # filesystem ahi (disco lleno, permiso denegado, `results_root`
            # invalido) levanta `OSError` crudo, sin pasar por el catch
            # `HTTPException` de arriba. Mismo contrato de retorno.
            return None, f"JobManager.spawn() raised OSError from its I/O preamble: {exc}"
        await self._await_job(job, poll_interval_s=poll_interval_s)
        if job.status != "done":
            return None, (job.error or f"job status={job.status!r}")
        return self._job_output(job), None

    async def _spawn_wfo(self, *, date_from: str, date_to: str, poll_interval_s: float,
                         seconds_per_day: Optional[float] = None,
                         fixed_overhead_s: Optional[float] = None,
                         workers: Optional[int] = None, legacy_bar_exits: bool = False):
        """Spawnea `run_wfo_nautilus.py` sobre `[date_from, date_to]`
        (NUNCA un flag de cache -- `run_wfo_nautilus.py` no expone ninguno,
        ver `wfo_routes.py`'s propia nota de fidelidad), espera su
        finalizacion, y devuelve `(wfo_json_path, error)`. Mismo contrato de
        retorno que `_spawn_backtest`."""
        if workers is not None and (type(workers) is not int or workers < 1):
            raise ValueError('wfo_workers must be a positive integer')
        cmd_args = [
            "--strategy", self._strategy_name,
            "--strategies-dir", self._strategies_dir,
            "--from", date_from,
            "--to", date_to,
        ]
        try:
            cmd_args += self._brief_execution_argv(stage="wfo")
            from backend_nautilus.campaign.stage_runs import campaign_wfo_seal
            policy, _ = campaign_wfo_seal(self._store._conn, self._campaign_id)
            if policy is not None:
                date_from, date_to = policy['usable_from'], policy['usable_to']
                self._store.assert_window_is_in_sample(campaign_id=self._campaign_id,
                                                       window_from=date_from, window_to=date_to)
                cmd_args[5], cmd_args[7] = date_from, date_to
                for option, field in (('--k-folds', 'n_folds'), ('--is-days', 'is_days'),
                                      ('--oos-days', 'oos_days'), ('--purge-days', 'purge'),
                                      ('--embargo-days', 'embargo')):
                    if type(policy[field]) is not int:
                        raise ValueError(f'invalid pinned WFO {field}')
                    cmd_args += [option, str(policy[field])]
        except (_BriefExecutionError, ValueError, TypeError, KeyError) as exc:
            return None, f"brief execution cannot be honored for wfo: {exc}"
        if seconds_per_day is not None:
            cmd_args += ["--seconds-per-day", repr(float(seconds_per_day))]
        if fixed_overhead_s is not None:
            cmd_args += ["--fixed-overhead-s", repr(float(fixed_overhead_s))]
        if workers is not None:
            cmd_args += ["--workers", str(workers)]
        if legacy_bar_exits:
            cmd_args.append('--legacy-bar-exits')
        _assert_no_cache_flag_for_stage("wfo", cmd_args)
        try:
            job = await self._ledger_spawn('wfo', 'legacy' if legacy_bar_exits else 'native', date_from, date_to,
                cli_script=_WFO_CLI,
                cmd_args=cmd_args,
                output_filename_prefix="wfo",
                log_label="campaign-wfo",
                metadata={"strategy": self._strategy_name, "from": date_from, "to": date_to},
            )
        except HTTPException as exc:
            # GRUPO C -- ver el mismo catch en `_spawn_backtest` arriba
            # (409 single-flight / 500 Popen failure), identico contrato.
            return None, f"JobManager.spawn() raised HTTPException({exc.status_code}): {exc.detail}"
        except OSError as exc:
            # GRUPO A (judgment-day round 2, WARNING) -- ver el mismo catch
            # en `_spawn_backtest` arriba (fallo de filesystem en el
            # preambulo de I/O de `spawn()`, antes de `Popen`), identico
            # contrato.
            return None, f"JobManager.spawn() raised OSError from its I/O preamble: {exc}"
        await self._await_job(job, poll_interval_s=poll_interval_s)
        if job.status != "done":
            return None, (job.error or f"job status={job.status!r}")
        return self._job_output(job), None

    async def _spawn_robustness(self, *, results_dir: str, n_trials: int, poll_interval_s: float,
                                trial_definition: str = 'campaign search-cost ledger',
                                oat_declaration: Optional[dict] = None,
                                stage_inputs: Optional[StageInputs] = None):
        """Phase 8 (`campaign-governance-layer`): spawnea `scripts/
        run_robustness.py --input <results_dir> --n-trials <n_trials>`
        (NUNCA un flag de cache -- ese CLI no expone ninguno, y de todas
        formas `results_dir` ya fue resuelto por `_resolve_replay_
        results_dir` para SIEMPRE apuntar a la corrida REPLAY, nunca
        Cribado), espera su finalizacion, y devuelve `(robustness_json_path,
        error)`. Mismo contrato de retorno que `_spawn_backtest`/
        `_spawn_wfo` -- `error` es `None` en exito; en fallo, un string
        legible, NUNCA levanta por un fallo de subprocess/job (el caller lo
        convierte en `ENGINE_ERROR` via `engine_error_result`).

        A diferencia de `_spawn_backtest` (donde `--output` de `run_
        backtest_nautilus.py` espera un DIRECTORIO), `run_robustness.py
        --output` espera un ARCHIVO -- `report_dict` se serializa
        directamente a esa ruta exacta (`main()`, `json.dump(report_dict,
        fh, ...)`). El sufijo `--output <scratch>/robustness_<job_id>.json
        --yes` que `JobManager.spawn()` agrega (`output_suffix_argv`)
        coincide EXACTAMENTE con ese contrato sin ningun ajuste especial --
        mismo caso simple que `_spawn_wfo` (`wfo.json`), no el caso
        directorio de `_spawn_backtest`.

        `--n-trials` viaja siempre explicito, derivado del ledger o de un
        override validado por `_evaluate_sensitivity`."""
        # `--n-trials` queda ultimo: los consumidores existentes leen su valor al final del argv.
        cmd_args = ["--input", results_dir, "--trial-definition", trial_definition,
                    "--n-trials", str(n_trials)]
        cli_script = _ROBUSTNESS_CLI
        if oat_declaration is not None:
            # L7: one sensitivity child. The wrapper runs this exact robustness argv,
            # then the OAT replays over the frozen IS window (never OOS).
            is_from, is_to = self._store.get_in_sample_window(self._campaign_id)
            thresholds = stage_inputs.sensitivity_thresholds if stage_inputs else None
            dsr_min = getattr(thresholds, 'dsr_min', None)
            if dsr_min is None:
                return None, 'OAT declared but sensitivity dsr_min is not configured'
            cli_script = _SENSITIVITY_WRAPPER_CLI
            try:
                work_dir = self._oat_work_dir(oat_declaration, stage_inputs.oat_min_robust_fraction)
            except (OSError, ValueError, TypeError) as exc:
                return None, f'OAT plan cannot be built: {exc}'
            cmd_args = ["--candidate-yaml", str(self._candidate_yaml_path()),
                        "--oat-json", json.dumps(oat_declaration, sort_keys=True, separators=(',', ':')),
                        "--out-dir", str(work_dir),
                        "--is-from", is_from, "--is-to", is_to,
                        "--dsr-min", repr(float(dsr_min)),
                        "--oat-min-robust-fraction", repr(float(stage_inputs.oat_min_robust_fraction)),
                        *cmd_args]
        _assert_no_cache_flag_for_stage("sensitivity", cmd_args)
        try:
            date_from, date_to = self._store.get_in_sample_window(self._campaign_id)
            job = await self._ledger_spawn('sensitivity', 'oat' if oat_declaration is not None else 'robustness', date_from, date_to,
                cli_script=cli_script,
                cmd_args=cmd_args,
                output_filename_prefix="robustness",
                log_label="campaign-sensitivity",
                metadata={
                    "strategy": self._strategy_name,
                    "input": results_dir,
                    "n_trials": n_trials,
                },
            )
        except HTTPException as exc:
            # GRUPO C -- ver el mismo catch en `_spawn_backtest` arriba
            # (409 single-flight / 500 Popen failure), identico contrato.
            return None, f"JobManager.spawn() raised HTTPException({exc.status_code}): {exc.detail}"
        except OSError as exc:
            # GRUPO A (judgment-day round 2, WARNING) -- ver el mismo catch
            # en `_spawn_backtest` arriba (fallo de filesystem en el
            # preambulo de I/O de `spawn()`, antes de `Popen`), identico
            # contrato.
            return None, f"JobManager.spawn() raised OSError from its I/O preamble: {exc}"
        await self._await_job(job, poll_interval_s=poll_interval_s)
        if job.status != "done":
            return None, (job.error or f"job status={job.status!r}")
        return self._job_output(job), None
