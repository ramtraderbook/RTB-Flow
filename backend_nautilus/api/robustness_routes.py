"""Endpoints API para el análisis de robustez de Familia A (A8).

Routes:
- POST /api/robustness/run
      body: {source_dir, n_trials, seed?, n_resamples?, n_permutations?, capital?}
      `n_trials` es REQUERIDO (refleja el honesty guard del CLI — sin default en
      ningún punto de la cadena, proposal §4a). Ausencia -> HTTP 422 (validación
      pydantic). Lanza scripts/run_robustness.py como subprocess, retorna
      {job_id, status: "running"}.

- GET  /api/robustness/status/{job_id}
      {job_id, status: running|done|error, returncode?, error?}

- GET  /api/robustness/result/{job_id}
      robustness.json parseado. 404 si el job es desconocido o aún no terminó.

Notas de implementación:
- Refleja EXACTAMENTE el patrón de subprocess worker de
  `backend_nautilus/api/backtest_routes.py` (mismo shape de job store en
  memoria, mismo flag win32 CREATE_NEW_PROCESS_GROUP, mismo watcher async vía
  asyncio.to_thread(proc.wait)). No inventar una segunda implementación de
  job-store.
- Esta ruta es intencionalmente frozen/contract-only — el frontend consumidor
  queda diferido según proposal §3 (NO construir UI acá).
- El subprocess envuelve scripts/run_robustness.py usando el Python del venv
  Nautilus (mismo orden de resolución que backtest_routes.py:
  override de env RTB_NAUTILUS_PYTHON -> .venv-nautilus en la raíz ->
  intérprete actual).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/robustness")

# ── Constants ────────────────────────────────────────────────────────────────

_PROJECT_ROOT = Path(__file__).parent.parent.parent  # RTB-Flow-v1.0/

# Nautilus venv Python — mirrors backtest_routes.py's resolution exactly. The
# analysis/ package itself is numpy+stdlib only, but scripts/run_robustness.py
# is invoked as a subprocess with whatever interpreter the venv resolves to,
# same as the backtest CLI, for consistency across the two subprocess-worker
# routes.
_NAUTILUS_PYTHON_WIN = str(_PROJECT_ROOT / ".venv-nautilus" / "Scripts" / "python.exe")
_NAUTILUS_PYTHON_UNIX = str(_PROJECT_ROOT / ".venv-nautilus" / "bin" / "python")

_CLI_SCRIPT = _PROJECT_ROOT / "scripts" / "run_robustness.py"
_LOGS_DIR = _PROJECT_ROOT / "logs"

# D1 (judgment-day round 2): `source_dir` must be scoped to the project's
# `results/` root — without this, the endpoint was an arbitrary-directory
# read (any `os.path.isdir`-passing path on the host was accepted).
_RESULTS_ROOT = _PROJECT_ROOT / "results"

_JOBS_MAX_KEEP = 30


def _resolve_nautilus_python() -> str:
    """Retorna el path al Python del venv Nautilus, con fallback al intérprete actual.

    Orden de resolución: override de env RTB_NAUTILUS_PYTHON -> .venv-nautilus
    en la raíz (Windows y luego POSIX) -> intérprete actual. Idéntico al orden
    de resolución de `backtest_routes.py::_resolve_nautilus_python`.
    """
    override = os.environ.get("RTB_NAUTILUS_PYTHON")
    if override and os.path.exists(override):
        return override
    if os.path.exists(_NAUTILUS_PYTHON_WIN):
        return _NAUTILUS_PYTHON_WIN
    if os.path.exists(_NAUTILUS_PYTHON_UNIX):
        return _NAUTILUS_PYTHON_UNIX
    return sys.executable


# ── In-memory job store ─────────────────────────────────────────────────────

class _RobustnessJob:
    """Ciclo de vida: running -> done | error. Refleja el shape de _BacktestRun."""

    def __init__(
        self,
        job_id: str,
        source_dir: str,
        n_trials: int,
        seed: int,
        n_resamples: int,
        n_permutations: int,
        capital: Optional[float],
    ):
        self.job_id = job_id
        self.source_dir = source_dir
        self.n_trials = n_trials
        self.seed = seed
        self.n_resamples = n_resamples
        self.n_permutations = n_permutations
        self.capital = capital

        self.status = "running"
        self.returncode: Optional[int] = None
        self.error: Optional[str] = None
        self.started_at: float = 0.0
        self.finished_at: float = 0.0
        self.output_path: Optional[Path] = None
        self.log_path: Optional[Path] = None
        self.proc: Optional[subprocess.Popen] = None

    def to_status_dict(self) -> dict:
        out = {
            "job_id": self.job_id,
            "status": self.status,
        }
        if self.returncode is not None:
            out["returncode"] = self.returncode
        if self.error is not None:
            out["error"] = self.error
        return out


_JOBS: dict[str, _RobustnessJob] = {}

# GROUP I2 (judgment-day round 3): `asyncio.create_task(...)` returns a Task
# whose ONLY strong reference used to be the local variable of the
# fire-and-forget call site — the event loop only holds a weak reference,
# so the task can be garbage-collected mid-flight (a documented asyncio
# pitfall). Keep every in-flight watcher task referenced here until it
# completes (discarded via its own done-callback).
_BACKGROUND_TASKS: set[asyncio.Task] = set()


def _prune_jobs() -> None:
    if len(_JOBS) <= _JOBS_MAX_KEEP:
        return
    terminal = [j for j in _JOBS.values() if j.status in ("done", "error")]
    terminal.sort(key=lambda j: j.started_at)
    excess = len(_JOBS) - _JOBS_MAX_KEEP
    for j in terminal[:excess]:
        _JOBS.pop(j.job_id, None)
        # GROUP H1 (judgment-day round 3): evicting a job from the in-memory
        # dict used to leave its `robustness_<job_id>.json`/`.log` files on
        # disk forever (orphaned, never cleaned up). Delete them too —
        # best-effort, a missing/locked file must not crash pruning.
        for path in (j.output_path, j.log_path):
            if path is None:
                continue
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass


# ── Endpoints ────────────────────────────────────────────────────────────────

class RunBody(BaseModel):
    source_dir: str
    # REQUIRED — no default. Absence -> HTTP 422 (honesty guard). ge=2 (G7,
    # judgment-day round 1): n_trials<2 saturates DSR to a degenerate value
    # (see stats/dsr.py's n_trials<2 guard) — reject at the boundary.
    n_trials: int = Field(ge=2)
    seed: int = 42
    # GROUP E2 (judgment-day round 3): n_resamples/n_permutations = 0 used
    # to reach `np.percentile` on an empty distribution downstream
    # (IndexError) instead of being rejected here.
    n_resamples: int = Field(default=10_000, ge=1)
    n_permutations: int = Field(default=10_000, ge=1)
    capital: Optional[float] = None


@router.post("/run")
async def run_robustness(body: RunBody) -> dict:
    """Lanza un análisis de robustez de Familia A como subprocess.

    Ejecuta `scripts/run_robustness.py`, reflejando exactamente el patrón de
    subprocess worker de `backtest_routes.py::run_backtest` (mismo shape de
    job-store, mismo flag win32 CREATE_NEW_PROCESS_GROUP, mismo watcher async).
    Retorna inmediatamente con job_id y status="running". Poll a
    /status/{job_id} para el resultado final.
    """
    if not body.source_dir or not body.source_dir.strip():
        raise HTTPException(status_code=400, detail="source_dir must not be empty")

    source_dir = body.source_dir.strip()
    if not os.path.isdir(source_dir):
        raise HTTPException(
            status_code=400, detail=f"source_dir '{source_dir}' does not exist"
        )

    # D1 (judgment-day round 2): reject any source_dir that resolves outside
    # the configured results root (realpath + startswith), never trust a
    # bare `os.path.isdir` check alone.
    resolved_root = os.path.realpath(str(_RESULTS_ROOT))
    resolved_source = os.path.realpath(source_dir)
    if resolved_source != resolved_root and not resolved_source.startswith(resolved_root + os.sep):
        raise HTTPException(
            status_code=400,
            detail=(
                f"source_dir '{source_dir}' is outside the results root "
                f"'{resolved_root}' — refusing to read an arbitrary directory"
            ),
        )

    # FIX 3 (judgment-day round 2 re-judge): the scope check above validated
    # `resolved_source` (the realpath). Using the RAW `source_dir` string from
    # here on would be a TOCTOU gap — a symlink/junction swap between the
    # check and the use could escape the results root. Use the already-
    # resolved, already-validated path for every downstream use (output_path
    # AND the subprocess --input), never the raw request string again.

    job_id = f"rob_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    job = _RobustnessJob(
        job_id=job_id,
        source_dir=resolved_source,
        n_trials=body.n_trials,
        seed=body.seed,
        n_resamples=body.n_resamples,
        n_permutations=body.n_permutations,
        capital=body.capital,
    )
    _JOBS[job_id] = job
    _prune_jobs()

    # D1 (judgment-day round 2): per-job output filename — two runs against
    # the SAME source_dir used to both write/serve the SAME robustness.json,
    # so one job's poll could return the other job's result. A distinct
    # filename per job_id removes the collision entirely (no locking/409
    # needed).
    # FIX 5 (judgment-day round 2 re-judge): write into a dedicated jobs
    # scratch dir (under the configured results root, so it stays consistent
    # with `_RESULTS_ROOT` overrides in tests), not into the audited source
    # results dir — otherwise `results/<strategy>/...` accumulates divergent
    # per-job robustness JSONs forever, with nothing marking which one is
    # "current". Derived at request time (not module load) so it always
    # tracks the current `_RESULTS_ROOT` value.
    jobs_scratch_dir = Path(_RESULTS_ROOT) / "_robustness_jobs"
    jobs_scratch_dir.mkdir(parents=True, exist_ok=True)
    job.output_path = jobs_scratch_dir / f"robustness_{job_id}.json"

    _LOGS_DIR.mkdir(exist_ok=True)
    job.log_path = _LOGS_DIR / f"robustness_{job_id}.log"

    nautilus_python = _resolve_nautilus_python()
    cmd = [
        nautilus_python,
        str(_CLI_SCRIPT),
        "--input", resolved_source,
        "--n-trials", str(body.n_trials),
        "--seed", str(body.seed),
        "--n-resamples", str(body.n_resamples),
        "--n-permutations", str(body.n_permutations),
        "--output", str(job.output_path),
    ]
    if body.capital is not None:
        cmd.extend(["--capital", str(body.capital)])
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

    fh = open(job.log_path, "w", encoding="utf-8", buffering=1)
    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(_PROJECT_ROOT),
            stdout=fh,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0),
        )
    except Exception as exc:
        # D2 (judgment-day round 2): `_watch`'s `finally` is the ONLY place
        # that used to close `fh` — but `_watch` is scheduled AFTER a
        # successful Popen, so a Popen failure leaked the handle. Close it
        # here, on the failure path itself, before re-raising.
        job.status = "error"
        job.error = f"Failed to launch subprocess: {exc}"
        job.finished_at = time.time()
        try:
            fh.close()
        except Exception:
            pass
        raise HTTPException(status_code=500, detail=str(exc))

    job.proc = proc
    job.started_at = time.time()

    async def _watch() -> None:
        try:
            rc = await asyncio.to_thread(proc.wait)
            job.finished_at = time.time()
            job.returncode = rc
            if rc == 0:
                job.status = "done"
            else:
                job.status = "error"
                if job.log_path and job.log_path.exists():
                    try:
                        with open(job.log_path, "r", encoding="utf-8", errors="replace") as lfh:
                            lines = [l.rstrip() for l in lfh.readlines() if l.strip()]
                        last_lines = "\n".join(lines[-5:])
                        job.error = f"Exit code {rc}. Last log:\n{last_lines}"
                    except Exception:
                        job.error = f"Subprocess exited with code {rc}"
                else:
                    job.error = f"Subprocess exited with code {rc}"
        except Exception as exc:
            job.status = "error"
            job.error = str(exc)
            job.finished_at = time.time()
        finally:
            try:
                fh.close()
            except Exception:
                pass

    # GROUP I2 (judgment-day round 3): hold a strong reference until done —
    # see `_BACKGROUND_TASKS` module-level comment.
    watch_task = asyncio.create_task(_watch(), name=f"robustness-watch-{job_id}")
    _BACKGROUND_TASKS.add(watch_task)
    watch_task.add_done_callback(_BACKGROUND_TASKS.discard)

    logger.info(
        "Robustness job %s started: source_dir=%s n_trials=%s pid=%s",
        job_id, source_dir, body.n_trials, proc.pid,
    )

    return {"job_id": job_id, "status": job.status}


@router.get("/status/{job_id}")
async def get_job_status(job_id: str) -> dict:
    """Consulta el estado de un job de robustez."""
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return job.to_status_dict()


@router.get("/result/{job_id}")
async def get_job_result(job_id: str) -> dict:
    """Retorna el robustness.json parseado para un job terminado.

    404 si el job es desconocido, sigue corriendo, o falló sin haber
    producido nunca un archivo de salida.
    """
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    if job.status != "done" or job.output_path is None or not job.output_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Result not ready (status={job.status}). Poll /status first.",
        )
    try:
        with open(job.output_path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to load result: {exc}")
