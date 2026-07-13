"""Endpoints API para el feed de Scenario stress (Paso 6C).

Routes:
- POST /api/robustness/scenarios/run
      body: {strategy, from, to, capital?, leverage?, fees_pct?,
             slippage_pct?, fee_multiplier?, slippage_multiplier?}
      `strategy`/`from`/`to` son REQUERIDOS -> ausencia = HTTP 422
      (validacion pydantic). Lanza scripts/run_scenarios_nautilus.py como
      subprocess via el helper compartido `_subprocess_job.JobManager`,
      retorna {job_id, status: "running"}.

- GET  /api/robustness/scenarios/status/{job_id}
      {job_id, status: running|done|error, returncode?, error?}

- GET  /api/robustness/scenarios/result/{job_id}
      scenarios.json parseado (schema scenarios/2, incluye promotion_gate).
      404 si el job es desconocido o aun no termino.

Notas de implementacion:
- Este router es un wrapper delgado sobre `_subprocess_job.JobManager` (ver
  ese modulo para el detalle de la hardening compartida: watcher async,
  pruning con borrado de archivos huerfanos, single-flight guard por feed).
- FIDELITY (inviolable, CLAUDE.md "Cribado NUNCA para PnL/WR"): este router
  NUNCA agrega un flag de cache. Los scenarios validan PnL de estrategias
  bajo stress -> deben correr como Replay Nautilus fresco
  (`nautilus_trade_fill`). No existe ningun flag `--use-nautilus-cache` en
  el cmd construido aca; el propio CLI (`run_scenarios_nautilus.py`) tampoco
  lo expone.
- `promotion_gate` se sirve tal cual viene del reporte -- este router no lo
  interpreta ni lo usa para bloquear nada (advisory-only, ver design.md
  decision D).
"""
from __future__ import annotations

import math

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend_nautilus.api._subprocess_job import PROJECT_ROOT, JobManager

router = APIRouter(prefix="/api/robustness/scenarios")

_CLI_SCRIPT = PROJECT_ROOT / "scripts" / "run_scenarios_nautilus.py"
_RESULTS_ROOT = PROJECT_ROOT / "results"
_LOGS_DIR = PROJECT_ROOT / "logs"

_manager = JobManager(
    job_id_prefix="scen",
    results_root=_RESULTS_ROOT,
    logs_dir=_LOGS_DIR,
    scratch_dirname="_scenarios_jobs",
    jobs_max_keep=30,
)


class RunBody(BaseModel):
    """Mirrors `scripts/run_scenarios_nautilus.py`'s argparse surface
    (verified against its `_parse_args`, not guessed). `strategy`/`from`/`to`
    are required, matching the CLI's `required=True` args."""

    model_config = ConfigDict(populate_by_name=True)

    # `strategy` is forwarded verbatim into a `--strategy <value>` CLI arg
    # that the underlying script joins into a filesystem path with no
    # traversal check of its own. Constrain it here at the API boundary to
    # a safe filename-charset so a body like
    # `{"strategy": "../../../../etc/whatever"}` is rejected with 422 before
    # it ever reaches the subprocess (security hardening, judgment-day
    # finding, unauthenticated HTTP surface — backend binds 0.0.0.0).
    strategy: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    date_from: str = Field(alias="from")
    date_to: str = Field(alias="to")
    capital: float = Field(default=500.0, gt=0)
    leverage: int = Field(default=5, gt=0)
    slippage_pct: float = Field(default=0.01, ge=0)
    fees_pct: float = Field(default=0.055, ge=0)
    fee_multiplier: float = Field(default=2.0, gt=0)
    slippage_multiplier: float = Field(default=5.0, gt=0)

    # L-inf-api: `Field(ge=0)`/`Field(gt=0)` alone let `+inf` through the
    # schema (satisfies both bounds under IEEE-754; `NaN` satisfies neither
    # bound comparison but pydantic's numeric constraints don't reject it
    # either). `run_scenarios_nautilus.py` has NO equivalent isfinite guard
    # of its own (unlike `run_wfo_nautilus.py`/`run_backtest_nautilus.py`),
    # so this API-boundary validator is the ONLY finite-value guard in this
    # path -- reject here (422) rather than letting Infinity/NaN reach the
    # subprocess and corrupt a scenario's PnL math.
    @field_validator("slippage_pct", "fees_pct", "fee_multiplier", "slippage_multiplier")
    @classmethod
    def _validate_finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("must be a finite number (not NaN or inf)")
        return v


def _build_cmd_args(body: RunBody) -> list[str]:
    """Builds the `run_scenarios_nautilus.py` argv EXCLUDING `--output`/
    `--yes` (added by `JobManager.spawn`). NO cache flag exists here or
    anywhere in this module -- see the module-level fidelity note."""
    return [
        "--strategy", body.strategy,
        "--from", body.date_from,
        "--to", body.date_to,
        "--capital", str(body.capital),
        "--leverage", str(body.leverage),
        "--slippage-pct", str(body.slippage_pct),
        "--fees-pct", str(body.fees_pct),
        "--fee-multiplier", str(body.fee_multiplier),
        "--slippage-multiplier", str(body.slippage_multiplier),
    ]


@router.post("/run")
async def run_scenarios(body: RunBody) -> dict:
    """Lanza un run de Scenario stress (Paso 6C) como subprocess.

    Ejecuta `scripts/run_scenarios_nautilus.py` via el JobManager
    compartido. Retorna inmediatamente con job_id y status="running". Poll
    a /status/{job_id} para el resultado final.
    """
    cmd_args = _build_cmd_args(body)
    job = await _manager.spawn(
        cli_script=_CLI_SCRIPT,
        cmd_args=cmd_args,
        output_filename_prefix="scenarios",
        log_label="scenarios",
        metadata={
            "strategy": body.strategy,
            "from": body.date_from,
            "to": body.date_to,
        },
    )
    return {"job_id": job.job_id, "status": job.status}


@router.get("/status/{job_id}")
async def get_scenarios_status(job_id: str) -> dict:
    """Consulta el estado de un job de scenarios."""
    return _manager.get_status(job_id)


@router.get("/result/{job_id}")
async def get_scenarios_result(job_id: str) -> dict:
    """Retorna el scenarios.json parseado (schema scenarios/2, incluye
    promotion_gate) para un job terminado. 404 si el job es desconocido,
    sigue corriendo, o fallo sin haber producido nunca un archivo de
    salida."""
    return _manager.get_result(job_id)


@router.post("/cancel/{job_id}")
async def cancel_scenarios(job_id: str) -> dict:
    """Cancela un job de scenarios en curso (termina el subprocess -> estado
    `cancelled`). Idempotente sobre un job ya terminal; 404 si es desconocido."""
    return _manager.cancel(job_id)


@router.get("/jobs")
async def list_scenarios_jobs() -> list[dict]:
    """Lista los jobs de scenarios conocidos EN MEMORIA, mas reciente primero
    (habilita reattach/historial en la UI). Un reinicio del backend los pierde."""
    return _manager.list_jobs()
