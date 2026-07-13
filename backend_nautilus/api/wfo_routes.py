"""Endpoints API para el feed WFO (Familia B, Paso 6B).

Routes:
- POST /api/robustness/wfo/run
      body: {strategy, from, to, k_folds?, is_days?, oos_days?, purge_days?,
             embargo_days?, capital?, leverage?, fees_pct?, slippage_pct?,
             optimize?, n_trials?, fitness_metric?, min_trades?, seed?}
      `strategy`/`from`/`to` son REQUERIDOS -> ausencia = HTTP 422 (validacion
      pydantic). Lanza scripts/run_wfo_nautilus.py como subprocess via el
      helper compartido `_subprocess_job.JobManager`, retorna
      {job_id, status: "running"}.

- GET  /api/robustness/wfo/status/{job_id}
      {job_id, status: running|done|error, returncode?, error?}

- GET  /api/robustness/wfo/result/{job_id}
      wfo.json parseado (schema familia_b_wfo/4). 404 si el job es
      desconocido o aun no termino.

Notas de implementacion:
- Este router es un wrapper delgado sobre `_subprocess_job.JobManager` (ver
  ese modulo para el detalle de la hardening compartida: watcher async,
  pruning con borrado de archivos huerfanos, single-flight guard por feed).
- FIDELITY (inviolable, CLAUDE.md "Cribado NUNCA para PnL/WR"): este router
  NUNCA agrega un flag de cache. El WFO valida PnL de estrategias -> debe
  correr como Replay Nautilus fresco (`nautilus_trade_fill`). No existe
  ningun flag `--use-nautilus-cache` en el cmd construido aca; el propio CLI
  (`run_wfo_nautilus.py`) tampoco lo expone.
"""
from __future__ import annotations

import math
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend_nautilus.api._subprocess_job import PROJECT_ROOT, JobManager

router = APIRouter(prefix="/api/robustness/wfo")

_CLI_SCRIPT = PROJECT_ROOT / "scripts" / "run_wfo_nautilus.py"
_RESULTS_ROOT = PROJECT_ROOT / "results"
_LOGS_DIR = PROJECT_ROOT / "logs"

_manager = JobManager(
    job_id_prefix="wfo",
    results_root=_RESULTS_ROOT,
    logs_dir=_LOGS_DIR,
    scratch_dirname="_wfo_jobs",
    jobs_max_keep=30,
)


class RunBody(BaseModel):
    """Mirrors `scripts/run_wfo_nautilus.py`'s argparse surface (verified
    against its `_parse_args`, not guessed). `strategy`/`from`/`to` are
    required, matching the CLI's `required=True` args -- absence is a
    honesty guard, same shape as Familia A's `n_trials`."""

    model_config = ConfigDict(populate_by_name=True)

    # `strategy` is forwarded verbatim into a `--strategy <value>` CLI arg
    # that the underlying script joins into a filesystem path
    # (`scripts/run_wfo_nautilus.py`: `os.path.join(strategies_dir, f"{strategy}.yaml")`)
    # with no traversal check of its own. Constrain it here at the API
    # boundary to a safe filename-charset so a body like
    # `{"strategy": "../../../../etc/whatever"}` is rejected with 422 before
    # it ever reaches the subprocess (security hardening, judgment-day
    # finding, unauthenticated HTTP surface — backend binds 0.0.0.0).
    strategy: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    date_from: str = Field(alias="from")
    date_to: str = Field(alias="to")
    k_folds: int = 3
    is_days: int = 10
    oos_days: int = 5
    purge_days: int = 1
    embargo_days: int = 1
    capital: float = Field(default=500.0, gt=0)
    leverage: int = Field(default=5, gt=0)
    slippage_pct: float = Field(default=0.01, ge=0)
    fees_pct: float = Field(default=0.055, ge=0)
    optimize: bool = False
    n_trials: int = Field(default=30, gt=0)
    # Literal mirrors the CLI's `choices=[...]` — an unknown metric is rejected
    # with 422 at the boundary instead of reaching the subprocess and failing
    # argparse with an opaque exit-2 job error.
    fitness_metric: Literal["sharpe_ratio", "profit_factor", "calmar_ratio"] = "sharpe_ratio"
    min_trades: int = Field(default=5, ge=1)
    seed: int = 42

    # L-inf-api: `Field(ge=0)` alone lets `+inf`/`NaN` through the schema
    # (both satisfy `ge=0` under IEEE-754). Defense-in-depth at the API
    # boundary -- the subprocess (`run_wfo_nautilus.py::_validate_slippage_pct`)
    # already re-validates with the same `math.isfinite` guard, but a
    # malformed body should be rejected here (422) rather than reaching the
    # subprocess at all.
    @field_validator("slippage_pct", "fees_pct")
    @classmethod
    def _validate_finite_nonneg_pct(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("must be a finite number (not NaN or inf)")
        if v < 0:
            raise ValueError("must be >= 0")
        return v


def _build_cmd_args(body: RunBody) -> list[str]:
    """Builds the `run_wfo_nautilus.py` argv EXCLUDING `--output`/`--yes`
    (added by `JobManager.spawn`). NO cache flag exists here or anywhere in
    this module -- see the module-level fidelity note."""
    args = [
        "--strategy", body.strategy,
        "--from", body.date_from,
        "--to", body.date_to,
        "--k-folds", str(body.k_folds),
        "--is-days", str(body.is_days),
        "--oos-days", str(body.oos_days),
        "--purge-days", str(body.purge_days),
        "--embargo-days", str(body.embargo_days),
        "--capital", str(body.capital),
        "--leverage", str(body.leverage),
        "--slippage-pct", str(body.slippage_pct),
        "--fees-pct", str(body.fees_pct),
        "--seed", str(body.seed),
    ]
    if body.optimize:
        args.extend([
            "--optimize",
            "--n-trials", str(body.n_trials),
            "--fitness-metric", body.fitness_metric,
            "--min-trades", str(body.min_trades),
        ])
    return args


@router.post("/run")
async def run_wfo(body: RunBody) -> dict:
    """Lanza un run WFO (Familia B) como subprocess.

    Ejecuta `scripts/run_wfo_nautilus.py` via el JobManager compartido.
    Retorna inmediatamente con job_id y status="running". Poll a
    /status/{job_id} para el resultado final.
    """
    cmd_args = _build_cmd_args(body)
    job = await _manager.spawn(
        cli_script=_CLI_SCRIPT,
        cmd_args=cmd_args,
        output_filename_prefix="wfo",
        log_label="wfo",
        metadata={
            "strategy": body.strategy,
            "from": body.date_from,
            "to": body.date_to,
            "optimize": body.optimize,
        },
    )
    return {"job_id": job.job_id, "status": job.status}


@router.get("/status/{job_id}")
async def get_wfo_status(job_id: str) -> dict:
    """Consulta el estado de un job WFO."""
    return _manager.get_status(job_id)


@router.get("/result/{job_id}")
async def get_wfo_result(job_id: str) -> dict:
    """Retorna el wfo.json parseado (schema familia_b_wfo/4) para un job
    terminado. 404 si el job es desconocido, sigue corriendo, o fallo sin
    haber producido nunca un archivo de salida."""
    return _manager.get_result(job_id)


@router.post("/cancel/{job_id}")
async def cancel_wfo(job_id: str) -> dict:
    """Cancela un job WFO en curso (termina el subprocess -> estado `cancelled`).
    Idempotente sobre un job ya terminal; 404 si el job es desconocido."""
    return _manager.cancel(job_id)


@router.get("/jobs")
async def list_wfo_jobs() -> list[dict]:
    """Lista los jobs WFO conocidos EN MEMORIA, mas reciente primero (habilita
    reattach/historial en la UI). Un reinicio del backend los pierde."""
    return _manager.list_jobs()
