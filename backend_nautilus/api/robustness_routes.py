"""Endpoints API para el análisis de robustez de Familia A (A8).

Routes:
- POST /api/robustness/run
      body: {source_dir, analyses?, n_trials?, seed?, n_resamples?, n_permutations?, capital?}
      `analyses` selects a subset of the five Familia A analyses (bootstrap,
      montecarlo, dsr, pbo, whatif); omitted -> all five (backward-compat).
      `n_trials` is REQUIRED only when `dsr` is among the selected analyses
      (reflects the CLI's honesty guard — no default anywhere in the chain,
      proposal §4a). Missing when required -> HTTP 422 (pydantic validation).
      Launches scripts/run_robustness.py as a subprocess, returns
      {job_id, status: "running"}.

- GET  /api/robustness/status/{job_id}
      {job_id, status: running|done|error|cancelled, returncode?, error?}

- GET  /api/robustness/result/{job_id}
      Parsed robustness.json. 404 if the job is unknown or not yet finished.

- POST /api/robustness/cancel/{job_id}
      Terminates a running job and marks it `cancelled` (idempotent on an
      already-terminal job). Returns the job's status dict.

- GET  /api/robustness/jobs
      In-memory job history, most-recent-first (subject to `_JOBS_MAX_KEEP`
      pruning).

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
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, model_validator

from backend_nautilus.analysis.runner import ALL_ANALYSES

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/robustness")

# Estado terminal `cancelled` (NUEVO, distinto de done/error) via POST /cancel.
_TERMINAL_STATUSES = ("done", "error", "cancelled")


def _utc_iso() -> str:
    """Timestamp UTC ISO-8601 (con microsegundos) para created_at/ended_at."""
    return datetime.now(timezone.utc).isoformat()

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
        n_trials: Optional[int],
        seed: int,
        n_resamples: int,
        n_permutations: int,
        capital: Optional[float],
        analyses: Optional[list[str]] = None,
    ):
        self.job_id = job_id
        self.source_dir = source_dir
        self.n_trials = n_trials
        self.seed = seed
        self.n_resamples = n_resamples
        self.n_permutations = n_permutations
        self.capital = capital
        self.analyses = analyses

        self.status = "running"
        self.returncode: Optional[int] = None
        self.error: Optional[str] = None
        self.started_at: float = 0.0
        self.finished_at: float = 0.0
        # ISO-8601 UTC — created_at al construir, ended_at al llegar a terminal.
        self.created_at: str = _utc_iso()
        self.ended_at: Optional[str] = None
        self.output_path: Optional[Path] = None
        self.log_path: Optional[Path] = None
        self.proc: Optional[subprocess.Popen] = None
        # Set por cancel() antes de terminar el proceso: el watcher conserva
        # `cancelled` en vez de derivar `error` del rc no-cero.
        self.cancelled: bool = False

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

    def to_list_dict(self) -> dict:
        """Vista para `GET /jobs`: estado + timestamps + metadata conocida."""
        out: dict = {
            "job_id": self.job_id,
            "status": self.status,
            "created_at": self.created_at,
            "ended_at": self.ended_at,
            "source_dir": self.source_dir,
            "n_trials": self.n_trials,
            "analyses": self.analyses,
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
    terminal = [j for j in _JOBS.values() if j.status in _TERMINAL_STATUSES]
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
    # CONDITIONALLY required (no longer an unconditional Field(ge=2)): it is the
    # DSR deflation input. A silent default would inflate the Deflated Sharpe
    # Ratio to ~1.0 ("no overfitting") — the worst lie this module could tell
    # (see stats/dsr.py §"REGLA DE ORO"). The rule is NOT relaxed, only made
    # conditional to DSR actually running — enforced in the model_validator
    # below. A present-but-<2 value is ALWAYS an error (degenerate DSR).
    n_trials: Optional[int] = None
    # None (field omitted) = all five analyses (backward-compat for old clients).
    # A subset of {bootstrap,montecarlo,dsr,pbo,whatif}; empty list / unknown
    # name -> 422 (validated below, never left to explode the subprocess).
    analyses: Optional[list[str]] = None
    seed: int = 42
    # GROUP E2 (judgment-day round 3): n_resamples/n_permutations = 0 used
    # to reach `np.percentile` on an empty distribution downstream
    # (IndexError) instead of being rejected here.
    n_resamples: int = Field(default=10_000, ge=1)
    n_permutations: int = Field(default=10_000, ge=1)
    capital: Optional[float] = None

    @model_validator(mode="after")
    def _validate_analyses_and_n_trials(self) -> "RunBody":
        """Valida la seleccion de analisis y la regla condicional de n_trials.

        Espeja la validacion autoritativa de `runner._normalize_analyses` +
        la regla de oro del DSR, pero en el borde HTTP (422) para no dejar que
        el subprocess explote con un error opaco.
        """
        # Seleccion efectiva: None -> los cinco (incluye DSR).
        if self.analyses is None:
            selected = set(ALL_ANALYSES)
        else:
            selected = set(self.analyses)
            if not selected:
                raise ValueError(
                    "analyses selection is empty — pick at least one of "
                    f"{sorted(ALL_ANALYSES)} or omit the field for all five."
                )
            unknown = selected - set(ALL_ANALYSES)
            if unknown:
                raise ValueError(
                    f"unknown analyses {sorted(unknown)} — valid names are "
                    f"{sorted(ALL_ANALYSES)}."
                )

        # n_trials < 2 -> SIEMPRE error (DSR degenerado, ver stats/dsr.py).
        if self.n_trials is not None and self.n_trials < 2:
            raise ValueError(
                f"n_trials must be >= 2 (got {self.n_trials}) — n_trials<2 makes "
                "the Deflated Sharpe Ratio degenerate/undefined (see stats/dsr.py)."
            )

        # DSR en la seleccion efectiva -> n_trials es REQUERIDO.
        if "dsr" in selected and self.n_trials is None:
            raise ValueError(
                "n_trials is required when 'dsr' is selected (the default "
                "selection includes it) — omitting it dishonestly inflates the "
                "Deflated Sharpe Ratio (see stats/dsr.py)."
            )
        return self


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
        analyses=body.analyses,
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
        "--seed", str(body.seed),
        "--n-resamples", str(body.n_resamples),
        "--n-permutations", str(body.n_permutations),
        "--output", str(job.output_path),
    ]
    # --n-trials solo cuando esta presente: es opcional en el body (requerido
    # solo si DSR corre, ya validado). Omitirlo deja que el CLI aplique su
    # propia regla condicional (default None, ignorado si DSR no esta).
    if body.n_trials is not None:
        cmd.extend(["--n-trials", str(body.n_trials)])
    # --analyses solo cuando el cliente pidio un subconjunto explicito; None
    # (omitido) preserva el default del CLI = los cinco.
    if body.analyses is not None:
        cmd.extend(["--analyses", ",".join(body.analyses)])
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
            # Una cancelacion explicita gana sobre el rc no-cero del proceso
            # terminado — es el estado terminal `cancelled`, no `error`.
            if job.cancelled:
                job.status = "cancelled"
            elif rc == 0:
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
            job.status = "cancelled" if job.cancelled else "error"
            if not job.cancelled:
                job.error = str(exc)
            job.finished_at = time.time()
        finally:
            if job.ended_at is None:
                job.ended_at = _utc_iso()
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


@router.post("/cancel/{job_id}")
async def cancel_job(job_id: str) -> dict:
    """Cancela un job de robustez en curso: termina el subprocess y lo marca
    `cancelled`.

    - Job inexistente -> 404.
    - Job ya terminal (done/error/cancelled) -> idempotente: devuelve su estado
      sin error.
    - Job `running` -> marca `cancelled` ANTES de `terminate()` (para que el
      watcher no lo confunda con `error`), termina el proceso y limpia el JSON
      de salida parcial.
    """
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    if job.status in _TERMINAL_STATUSES:
        return job.to_status_dict()

    # Marcar ANTES de terminar: el watcher lee este flag al desbloquearse
    # `proc.wait()` y conserva `cancelled` en vez de derivar `error` del rc.
    job.cancelled = True
    if job.proc is not None:
        # Windows: terminate() == TerminateProcess (inmediato). Desbloquea el
        # `proc.wait()` del watcher, que corre su done-callback y se descarta
        # de `_BACKGROUND_TASKS` (no queda huerfano ni colgado).
        try:
            job.proc.terminate()
        except Exception:
            pass
    job.status = "cancelled"
    job.finished_at = time.time()
    if job.ended_at is None:
        job.ended_at = _utc_iso()

    # Limpieza best-effort del JSON de salida parcial (el CLI lo escribe al
    # final; en una cancelacion mid-run normalmente ni existe). El log se
    # conserva para debug; el pruning lo borra al evictar el job.
    if job.output_path is not None:
        try:
            Path(job.output_path).unlink(missing_ok=True)
        except OSError:
            pass

    logger.info("Robustness job %s cancelled by operator", job_id)
    return job.to_status_dict()


@router.get("/jobs")
async def list_jobs() -> list[dict]:
    """Lista los jobs de robustez conocidos EN MEMORIA del store, mas reciente
    primero (habilita reattach/historial en la UI). Un reinicio del backend los
    pierde — refleja honestamente solo lo que el store sabe, sin persistencia."""
    jobs = sorted(_JOBS.values(), key=lambda j: j.created_at, reverse=True)
    return [j.to_list_dict() for j in jobs]
