"""API endpoints for Familia A robustness analysis (A8).

Routes:
- POST /api/robustness/run
      body: {source_dir, n_trials, seed?, n_resamples?, n_permutations?, capital?}
      `n_trials` is REQUIRED (mirrors the CLI honesty guard — no default anywhere
      in the chain, proposal §4a). Absence -> HTTP 422 (pydantic validation).
      Launches scripts/run_robustness.py as a subprocess, returns
      {job_id, status: "running"}.

- GET  /api/robustness/status/{job_id}
      {job_id, status: running|done|error, returncode?, error?}

- GET  /api/robustness/result/{job_id}
      parsed robustness.json. 404 if the job is unknown or not yet done.

Implementation notes:
- Mirrors `backend_nautilus/api/backtest_routes.py`'s subprocess-worker pattern
  EXACTLY (same in-memory job store shape, same win32 CREATE_NEW_PROCESS_GROUP
  flag, same async watcher via asyncio.to_thread(proc.wait)). Do not invent a
  second job-store implementation.
- This route is intentionally frozen/contract-only — the consuming frontend is
  deferred per proposal §3 (do NOT build UI here).
- Subprocess wraps scripts/run_robustness.py using the Nautilus venv Python
  (same resolution order as backtest_routes.py: RTB_NAUTILUS_PYTHON env
  override -> in-root .venv-nautilus -> current interpreter).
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
from pydantic import BaseModel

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

_JOBS_MAX_KEEP = 30


def _resolve_nautilus_python() -> str:
    """Return path to Nautilus venv Python, fallback to current interpreter.

    Resolution order: RTB_NAUTILUS_PYTHON env override -> in-root
    .venv-nautilus (Windows then POSIX) -> current interpreter. Identical
    resolution order to `backtest_routes.py::_resolve_nautilus_python`.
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
    """Lifecycle: running -> done | error. Mirrors _BacktestRun's shape."""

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


def _prune_jobs() -> None:
    if len(_JOBS) <= _JOBS_MAX_KEEP:
        return
    terminal = [j for j in _JOBS.values() if j.status in ("done", "error")]
    terminal.sort(key=lambda j: j.started_at)
    excess = len(_JOBS) - _JOBS_MAX_KEEP
    for j in terminal[:excess]:
        _JOBS.pop(j.job_id, None)


# ── Endpoints ────────────────────────────────────────────────────────────────

class RunBody(BaseModel):
    source_dir: str
    n_trials: int  # REQUIRED — no default. Absence -> HTTP 422 (honesty guard).
    seed: int = 42
    n_resamples: int = 10_000
    n_permutations: int = 10_000
    capital: Optional[float] = None


@router.post("/run")
async def run_robustness(body: RunBody) -> dict:
    """Launch a Familia A robustness analysis as a subprocess.

    Shells out to `scripts/run_robustness.py`, mirroring
    `backtest_routes.py::run_backtest`'s subprocess-worker pattern exactly
    (same job-store shape, same win32 CREATE_NEW_PROCESS_GROUP flag, same
    async watcher). Returns immediately with job_id and status="running".
    Poll /status/{job_id} for completion.
    """
    if not body.source_dir or not body.source_dir.strip():
        raise HTTPException(status_code=400, detail="source_dir must not be empty")

    source_dir = body.source_dir.strip()
    if not os.path.isdir(source_dir):
        raise HTTPException(
            status_code=400, detail=f"source_dir '{source_dir}' does not exist"
        )

    job_id = f"rob_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    job = _RobustnessJob(
        job_id=job_id,
        source_dir=source_dir,
        n_trials=body.n_trials,
        seed=body.seed,
        n_resamples=body.n_resamples,
        n_permutations=body.n_permutations,
        capital=body.capital,
    )
    _JOBS[job_id] = job
    _prune_jobs()

    job.output_path = Path(source_dir) / "robustness.json"

    _LOGS_DIR.mkdir(exist_ok=True)
    job.log_path = _LOGS_DIR / f"robustness_{job_id}.log"

    nautilus_python = _resolve_nautilus_python()
    cmd = [
        nautilus_python,
        str(_CLI_SCRIPT),
        "--input", source_dir,
        "--n-trials", str(body.n_trials),
        "--seed", str(body.seed),
        "--n-resamples", str(body.n_resamples),
        "--n-permutations", str(body.n_permutations),
        "--output", str(job.output_path),
    ]
    if body.capital is not None:
        cmd.extend(["--capital", str(body.capital)])
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

    try:
        fh = open(job.log_path, "w", encoding="utf-8", buffering=1)
        proc = subprocess.Popen(
            cmd,
            cwd=str(_PROJECT_ROOT),
            stdout=fh,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0),
        )
    except Exception as exc:
        job.status = "error"
        job.error = f"Failed to launch subprocess: {exc}"
        job.finished_at = time.time()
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

    asyncio.create_task(_watch(), name=f"robustness-watch-{job_id}")

    logger.info(
        "Robustness job %s started: source_dir=%s n_trials=%s pid=%s",
        job_id, source_dir, body.n_trials, proc.pid,
    )

    return {"job_id": job_id, "status": job.status}


@router.get("/status/{job_id}")
async def get_job_status(job_id: str) -> dict:
    """Poll status for a robustness job."""
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return job.to_status_dict()


@router.get("/result/{job_id}")
async def get_job_result(job_id: str) -> dict:
    """Return the parsed robustness.json for a done job.

    404 if the job is unknown, still running, or errored without ever
    producing an output file.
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
