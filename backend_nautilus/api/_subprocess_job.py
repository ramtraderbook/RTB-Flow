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
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import HTTPException

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).parent.parent.parent  # RTB-Flow-v1.0/

# Estados terminales del ciclo de vida de un job. `cancelled` es un estado
# terminal NUEVO (distinto de `done`/`error`): lo produce una cancelacion
# explicita del operador via `JobManager.cancel`.
TERMINAL_STATUSES = ("done", "error", "cancelled")


def _utc_iso() -> str:
    """Timestamp UTC ISO-8601 (con microsegundos) para created_at/ended_at."""
    return datetime.now(timezone.utc).isoformat()

# Nautilus venv Python — mirrors backtest_routes.py's / robustness_routes.py's
# resolution order exactly.
_NAUTILUS_PYTHON_WIN = str(PROJECT_ROOT / ".venv-nautilus" / "Scripts" / "python.exe")
_NAUTILUS_PYTHON_UNIX = str(PROJECT_ROOT / ".venv-nautilus" / "bin" / "python")


def output_suffix_argv(output_path) -> list[str]:
    """Argv suffix `JobManager.spawn()` ALWAYS appends after the caller's
    `cmd_args`: `--output <path> --yes`. Extracted into this small, shared
    helper (judgment-day round 2, GRUPO B SUGGESTION -- judge A) so `spawn()`
    and `test_campaign_driver_argv_contract.py` build the EXACT same suffix
    from the SAME source instead of the test hand-coding a copy that could
    silently drift if `spawn()`'s construction ever changes (the exact
    failure mode the test exists to catch). `output_path` accepts a `Path`
    or `str` -- always stringified here, mirroring `spawn()`'s own
    `str(job.output_path)`."""
    return ["--output", str(output_path), "--yes"]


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
    """Lifecycle: running -> done | error | cancelled. One instance per launched
    subprocess. `metadata` lleva los campos user-facing (strategy/from/to, ...)
    que el router quiera exponer en `GET /jobs` para el reattach/historial."""

    def __init__(self, job_id: str, metadata: Optional[dict] = None):
        self.job_id = job_id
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
        # Set por `cancel()` ANTES de terminar el proceso, para que el watcher
        # marque el estado final como `cancelled` en vez de `error` (el rc de
        # un proceso terminado seria no-cero).
        self.cancelled: bool = False
        self.metadata: dict = dict(metadata or {})

    def to_status_dict(self) -> dict:
        out: dict = {"job_id": self.job_id, "status": self.status}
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
        }
        if self.returncode is not None:
            out["returncode"] = self.returncode
        if self.error is not None:
            out["error"] = self.error
        out.update(self.metadata)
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
        process_factory=None,
    ):
        self.job_id_prefix = job_id_prefix
        self.results_root = results_root
        self.logs_dir = logs_dir
        self.scratch_dirname = scratch_dirname
        self.jobs_max_keep = jobs_max_keep
        self.process_factory = process_factory
        self._containment_failed = False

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
        terminal = [j for j in self.jobs.values() if j.status in TERMINAL_STATUSES]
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
        metadata: Optional[dict] = None,
        allow_cache_flag: bool = False,
    ) -> Job:
        """Launch `cli_script` as a subprocess with `cmd_args` plus a per-job
        `--output <scratch>/<output_filename_prefix>_<job_id>.json` and
        `--yes` (non-interactive) appended. Returns the `Job` immediately
        (status='running'); a background asyncio task watches the process
        and flips status to done/error on exit.

        FIDELITY GUARD (inviolable — CLAUDE.md "Cribado NUNCA para PnL/WR"):
        this command must NEVER carry a Cribado cache flag, UNLESS the
        caller explicitly opts in via `allow_cache_flag=True`. WFO/Scenario
        reports validate strategy PnL and MUST come from a fresh Replay
        Nautilus (nautilus_trade_fill) — the WFO/Scenarios routers
        (`wfo_routes.py`/`scenarios_routes.py`) never pass this kwarg, so
        their behavior is UNCHANGED (default `False`, identical to before
        this parameter existed). The one legitimate caller of
        `allow_cache_flag=True` is `backend_nautilus/campaign/driver.py`'s
        CRIBADO stage (`campaign-governance-layer` design.md D-8: "hereda
        anti-cache guard ... aplica a todo gate != CRIBADO; CRIBADO ignora
        PnL por construcción") — Cribado's entire purpose is a cache-mode
        screening run, so it is the one stage structurally ALLOWED a cache
        flag; every other stage (REPLAY/OOS/WFO/...) never sets this kwarg
        and stays covered by the unconditional runtime `raise` below.
        Enforced defensively here via a runtime `raise` (in addition to the
        endpoint tests) so a future `cmd_args` change cannot silently reopen
        the hole for a non-opted-in caller.

        SINGLE-FLIGHT GUARD (judgment-day finding, DoS hardening): each
        heavyweight replay subprocess is expensive (full Nautilus replay).
        Without a limit, an unbounded number of concurrent jobs could be
        launched per feed. Reject with HTTP 409 while any job on THIS
        manager is still `running` -- minimal, per-feed, no auth/global
        scope added (out of scope for this fix).
        """
        if self._containment_failed:
            raise HTTPException(status_code=409, detail="Prior subprocess cleanup unconfirmed")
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
        job = Job(job_id, metadata=metadata)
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
            *output_suffix_argv(job.output_path),
        ]

        # NOTE: intentionally a runtime `if`/`raise`, NOT `assert` -- `assert`
        # statements are stripped when Python runs under `-O` (optimized
        # mode), which would silently defeat this guard's stated purpose of
        # protecting against a future refactor (judgment-day finding).
        if "--use-nautilus-cache" in cmd and not allow_cache_flag:
            raise RuntimeError(
                "Cribado cache flag must never reach the WFO/Scenario feeds "
                "(CLAUDE.md: Cribado NUNCA para PnL/WR)"
            )

        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

        fh = open(job.log_path, "w", encoding="utf-8", buffering=1)
        try:
            factory = subprocess.Popen if self.process_factory is None else self.process_factory
            proc = factory(
                cmd,
                cwd=str(PROJECT_ROOT),
                stdout=fh,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=(subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0),
            )
        except Exception as exc:
            if self.process_factory is not None:
                self._containment_failed = True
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
                # Una cancelacion explicita gana sobre el rc: un proceso
                # terminado por `cancel()` sale no-cero, pero ese no-cero NO es
                # un `error` legitimo — es el estado terminal `cancelled`.
                if self.process_factory is not None and job.status == "error":
                    pass  # A concurrent cancellation could not confirm cleanup.
                elif job.cancelled:
                    job.status = "cancelled"
                elif rc == 0:
                    job.status = "done"
                elif job.output_path is not None and job.output_path.exists():
                    # A non-zero rc from a verdict CLI (WFO: WARNING=4 / FAIL=1;
                    # Scenarios: REJECT=1 / INCONCLUSIVE=3 / CAUTION=4) that STILL
                    # wrote its report is a COMPLETED analysis with a non-PASS
                    # verdict — NOT a job failure. The verdict lives in the report
                    # JSON, so surface the job as `done` and let /result + the UI
                    # render the folds/scenarios instead of a bare "error". A real
                    # abort (subprocess/fidelity/env failure — the CLIs' distinct
                    # exit 5) fails BEFORE the report write, so output_path stays
                    # absent and falls through to "error" below.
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
                if self.process_factory is not None:
                    # Only TimeoutExpired from the bounded contract confirms
                    # cleanup; all other wait failures may leave ownership unknown.
                    if not isinstance(exc, subprocess.TimeoutExpired):
                        self._containment_failed = True
                    job.status = "error"
                    # str(TimeoutExpired) repeats the whole command line, which can carry a
                    # reserved window as --from/--to; persist only the budget that expired.
                    job.error = (f"Subprocess timed out after {exc.timeout:g} seconds"
                                 if isinstance(exc, subprocess.TimeoutExpired) else str(exc))
                else:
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

    def cancel(self, job_id: str) -> dict:
        """Cancela un job en curso: termina el subprocess y lo marca `cancelled`.

        - Job inexistente -> 404.
        - Job ya terminal (done/error/cancelled) -> idempotente: devuelve su
          estado sin error (cancelar dos veces no rompe).
        - Job `running` -> marca `cancelled` ANTES de `terminate()` (asi el
          watcher no lo confunde con `error`), termina el proceso, limpia el
          artefacto de salida parcial y devuelve el estado.
        """
        job = self.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
        if job.status in TERMINAL_STATUSES:
            return job.to_status_dict()

        if self.process_factory is not None:
            # The opt-in process contract confirms tree cleanup or raises.
            # Do not publish cancellation, release single-flight, or delete an
            # output while cleanup is uncertain.
            job.cancelled = True
            try:
                if job.proc is None:
                    raise RuntimeError("process unavailable for cleanup")
                job.proc.terminate()
            except Exception as exc:
                self._containment_failed = True
                job.status = "error"
                job.error = f"Subprocess cleanup unconfirmed: {exc}"
                job.finished_at = time.time()
                job.ended_at = _utc_iso()
                return job.to_status_dict()
            job.status = "cancelled"
            job.finished_at = time.time()
            job.ended_at = _utc_iso()
            if job.output_path is not None:
                try:
                    Path(job.output_path).unlink(missing_ok=True)
                except OSError:
                    pass
            return job.to_status_dict()

        # Marcar ANTES de terminar: el watcher lee este flag al desbloquearse
        # `proc.wait()` y conserva `cancelled` en vez de derivar `error` del rc.
        job.cancelled = True
        proc = job.proc
        if proc is not None:
            # Windows: `terminate()` == TerminateProcess (inmediato). Desbloquea
            # el `proc.wait()` del watcher, que corre su done-callback y se
            # descarta de `_background_tasks` (no queda colgado ni huerfano).
            try:
                proc.terminate()
            except Exception:
                pass
        job.status = "cancelled"
        job.finished_at = time.time()
        if job.ended_at is None:
            job.ended_at = _utc_iso()

        # Limpieza best-effort del JSON de salida parcial (el CLI lo escribe al
        # final, asi que en una cancelacion mid-run normalmente ni existe). El
        # log se conserva para debug; el pruning lo borra al evictar el job.
        if job.output_path is not None:
            try:
                Path(job.output_path).unlink(missing_ok=True)
            except OSError:
                pass

        logger.info("%s job %s cancelled by operator", self.job_id_prefix, job_id)
        return job.to_status_dict()

    def list_jobs(self) -> list[dict]:
        """Lista los jobs conocidos EN MEMORIA del store, mas reciente primero.

        Refleja honestamente solo lo que el store sabe (un reinicio del backend
        pierde estos jobs — NO hay persistencia). Ordenado por `created_at`
        descendente."""
        jobs = sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)
        return [j.to_list_dict() for j in jobs]
