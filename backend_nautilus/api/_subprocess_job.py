"""Shared hardened subprocess-worker helper for the WFO and Scenario robustness
routers (`wfo_routes.py`, `scenarios_routes.py`).

Factors the job-store + async watcher + pruning that the Familia A router
(`robustness_routes.py`) earned across judgment-day rounds 1-3, so the two
new feeds do not hand-copy (and re-drift) the same hardening:

- A background-watcher `asyncio.Task` kept in a strong-referenced set until
  it completes, so it cannot be garbage-collected mid-flight (GROUP I2,
  judgment-day round 3 — the event loop alone only holds a weak reference).
- Job eviction (`prune_jobs`) that also deletes the evicted job's orphaned
  output/log files on disk (GROUP H1, judgment-day round 3).
- Per-job output filenames under a scratch directory derived from the
  results root AT CALL TIME (not at import time), so tests that monkeypatch
  the results root see it honored (FIX 5, judgment-day round 2 re-judge).
- A per-manager single-flight guard: `spawn()` rejects a new run with HTTP
  409 while a prior job for that same feed is still `running` (judgment-day
  finding — unbounded concurrent heavyweight replay subprocesses is a DoS
  vector, and the UI's `disabled={isRunning}` falsely implied one-at-a-time
  was already enforced server-side).

Each feed (WFO, Scenarios) owns its OWN `JobManager` instance with a
distinct `job_id_prefix` and `scratch_dirname` — the in-memory job dict,
background-task set, and disk scratch directory are never shared across
feeds, so a WFO job can never collide with a Scenario job.

Familia A (`robustness_routes.py`) is intentionally NOT refactored onto this
helper (out of scope, design.md decision B) — its own copy stays frozen so
its regression surface is zero.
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

from fastapi import HTTPException

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent.parent  # RTB-Flow-v1.0/

# Nautilus venv Python — mirrors backtest_routes.py's / robustness_routes.py's
# resolution order exactly.
_NAUTILUS_PYTHON_WIN = str(PROJECT_ROOT / ".venv-nautilus" / "Scripts" / "python.exe")
_NAUTILUS_PYTHON_UNIX = str(PROJECT_ROOT / ".venv-nautilus" / "bin" / "python")


def resolve_nautilus_python() -> str:
    """Returns the Nautilus venv Python path, falling back to the current
    interpreter. Resolution order: RTB_NAUTILUS_PYTHON env override ->
    .venv-nautilus at the project root (Windows, then POSIX) -> current
    interpreter. Identical order to `robustness_routes.py::_resolve_nautilus_python`.
    """
    override = os.environ.get("RTB_NAUTILUS_PYTHON")
    if override and os.path.exists(override):
        return override
    if os.path.exists(_NAUTILUS_PYTHON_WIN):
        return _NAUTILUS_PYTHON_WIN
    if os.path.exists(_NAUTILUS_PYTHON_UNIX):
        return _NAUTILUS_PYTHON_UNIX
    return sys.executable


class Job:
    """Lifecycle: running -> done | error. One instance per launched subprocess."""

    def __init__(self, job_id: str):
        self.job_id = job_id
        self.status = "running"
        self.returncode: Optional[int] = None
        self.error: Optional[str] = None
        self.started_at: float = 0.0
        self.finished_at: float = 0.0
        self.output_path: Optional[Path] = None
        self.log_path: Optional[Path] = None
        self.proc: Optional[subprocess.Popen] = None

    def to_status_dict(self) -> dict:
        out: dict = {"job_id": self.job_id, "status": self.status}
        if self.returncode is not None:
            out["returncode"] = self.returncode
        if self.error is not None:
            out["error"] = self.error
        return out


class JobManager:
    """Generic hardened subprocess-worker job store, one instance per feed."""

    def __init__(
        self,
        *,
        job_id_prefix: str,
        results_root: Path,
        logs_dir: Path,
        scratch_dirname: str,
        jobs_max_keep: int = 30,
    ):
        self.job_id_prefix = job_id_prefix
        self.results_root = results_root
        self.logs_dir = logs_dir
        self.scratch_dirname = scratch_dirname
        self.jobs_max_keep = jobs_max_keep

        self.jobs: dict[str, Job] = {}
        # GROUP I2 (judgment-day round 3, inherited from robustness_routes.py):
        # asyncio.create_task(...) is only weakly referenced by the event
        # loop — keep every in-flight watcher task referenced here until it
        # completes (discarded via its own done-callback).
        self._background_tasks: set[asyncio.Task] = set()

    def new_job_id(self) -> str:
        return f"{self.job_id_prefix}_{int(time.time())}_{uuid.uuid4().hex[:6]}"

    def prune_jobs(self) -> None:
        if len(self.jobs) <= self.jobs_max_keep:
            return
        terminal = [j for j in self.jobs.values() if j.status in ("done", "error")]
        terminal.sort(key=lambda j: j.started_at)
        excess = len(self.jobs) - self.jobs_max_keep
        for j in terminal[:excess]:
            self.jobs.pop(j.job_id, None)
            # GROUP H1 (judgment-day round 3): evicting a job from the
            # in-memory dict must not leave its output/log files on disk
            # forever — best-effort delete, a missing/locked file must not
            # crash pruning.
            for path in (j.output_path, j.log_path):
                if path is None:
                    continue
                try:
                    Path(path).unlink(missing_ok=True)
                except OSError:
                    pass

    def scratch_dir(self) -> Path:
        """Derived at call time (not construction time) so it always tracks
        the CURRENT `results_root` value — tests monkeypatch `results_root`
        after the manager is constructed (mirrors FIX 5, judgment-day round
        2 re-judge, from `robustness_routes.py`)."""
        d = Path(self.results_root) / self.scratch_dirname
        d.mkdir(parents=True, exist_ok=True)
        return d

    async def spawn(
        self,
        *,
        cli_script: Path,
        cmd_args: list[str],
        output_filename_prefix: str,
        log_label: str,
    ) -> Job:
        """Launch `cli_script` as a subprocess with `cmd_args` plus a per-job
        `--output <scratch>/<output_filename_prefix>_<job_id>.json` and
        `--yes` (non-interactive) appended. Returns the `Job` immediately
        (status='running'); a background asyncio task watches the process
        and flips status to done/error on exit.

        FIDELITY GUARD (inviolable — CLAUDE.md "Cribado NUNCA para PnL/WR"):
        this command must NEVER carry a Cribado cache flag. WFO/Scenario
        reports validate strategy PnL and MUST come from a fresh Replay
        Nautilus (nautilus_trade_fill). Enforced defensively here via a
        runtime `raise` (in addition to the endpoint tests) so a future
        `cmd_args` change cannot silently reopen the hole.

        SINGLE-FLIGHT GUARD (judgment-day finding, DoS hardening): each
        heavyweight replay subprocess is expensive (full Nautilus replay).
        Without a limit, an unbounded number of concurrent jobs could be
        launched per feed. Reject with HTTP 409 while any job on THIS
        manager is still `running` -- minimal, per-feed, no auth/global
        scope added (out of scope for this fix).
        """
        if any(j.status == "running" for j in self.jobs.values()):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"A {self.job_id_prefix} job is already running -- "
                    "wait for it to finish (or poll /status) before "
                    "starting another one"
                ),
            )

        job_id = self.new_job_id()
        job = Job(job_id)
        self.jobs[job_id] = job
        self.prune_jobs()

        job.output_path = self.scratch_dir() / f"{output_filename_prefix}_{job_id}.json"
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        job.log_path = self.logs_dir / f"{log_label}_{job_id}.log"

        nautilus_python = resolve_nautilus_python()
        cmd = [
            nautilus_python,
            str(cli_script),
            *cmd_args,
            "--output", str(job.output_path),
            "--yes",
        ]

        # NOTE: intentionally a runtime `if`/`raise`, NOT `assert` -- `assert`
        # statements are stripped when Python runs under `-O` (optimized
        # mode), which would silently defeat this guard's stated purpose of
        # protecting against a future refactor (judgment-day finding).
        if "--use-nautilus-cache" in cmd:
            raise RuntimeError(
                "Cribado cache flag must never reach the WFO/Scenario feeds "
                "(CLAUDE.md: Cribado NUNCA para PnL/WR)"
            )

        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

        fh = open(job.log_path, "w", encoding="utf-8", buffering=1)
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(PROJECT_ROOT),
                stdout=fh,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0),
            )
        except Exception as exc:
            # Mirrors D2 (judgment-day round 2): `_watch`'s `finally` is the
            # ONLY place that used to close `fh`, but `_watch` is scheduled
            # AFTER a successful Popen — a Popen failure leaked the handle.
            # Close it here, on the failure path itself, before re-raising.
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

        watch_task = asyncio.create_task(_watch(), name=f"{log_label}-watch-{job_id}")
        self._background_tasks.add(watch_task)
        watch_task.add_done_callback(self._background_tasks.discard)

        logger.info("%s job %s started: pid=%s", log_label, job_id, proc.pid)
        return job

    def get_status(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
        return job.to_status_dict()

    def get_result(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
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
