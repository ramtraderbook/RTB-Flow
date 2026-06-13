"""API endpoints para el Indicator Stream Cache.

Endpoints:
- GET  /api/cache/status?symbol=btcusdt&mode=precise
       → cobertura actual del cache (días presentes, gaps, tamaño)
- POST /api/cache/build
       body: {date_from, date_to, symbol?, mode?}
       → dispara build incremental en subprocess, devuelve job_id
- GET  /api/cache/jobs
       → lista de jobs (active + recent)
- GET  /api/cache/jobs/{job_id}
       → status del job (running, completed, failed) + progreso + log tail
- POST /api/cache/jobs/{job_id}/cancel
       → mata el subprocess del job

El build NUNCA bloquea el event loop del backend — corre como subprocess
separado (mismo patrón que worker_manual). Esto permite que el supervisor
siga sirviendo el WS de live, frontend, etc. mientras el cache se construye.
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/cache")


# ─── Job manager (in-memory) ──────────────────────────────────────────────

class _CacheJob:
    """Estado de un build job. Lifecycle: queued → running → completed/failed/cancelled."""

    def __init__(
        self,
        job_id: str,
        date_from: str,
        date_to: str,
        symbol: str,
        mode: str,
        workers: int = 1,
        chunk_days: int = 30,
        warmup_days: int = 14,
    ):
        self.job_id = job_id
        self.date_from = date_from
        self.date_to = date_to
        self.symbol = symbol
        self.mode = mode
        self.workers = workers
        self.chunk_days = chunk_days
        self.warmup_days = warmup_days
        self.status = "queued"
        self.proc: subprocess.Popen | None = None
        self.log_path: Path | None = None
        self.started_at: float = 0.0
        self.finished_at: float = 0.0
        self.return_code: int | None = None
        self.error: str | None = None

    def to_dict(self) -> dict:
        elapsed = None
        if self.started_at > 0:
            end = self.finished_at if self.finished_at > 0 else time.time()
            elapsed = round(end - self.started_at, 1)
        return {
            "job_id": self.job_id,
            "status": self.status,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "symbol": self.symbol,
            "mode": self.mode,
            "workers": self.workers,
            "chunk_days": self.chunk_days,
            "warmup_days": self.warmup_days,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_seconds": elapsed,
            "return_code": self.return_code,
            "error": self.error,
            "log_path": str(self.log_path) if self.log_path else None,
        }


# Diccionario global (proceso del backend) — jobs activos + últimos N completados.
_JOBS: dict[str, _CacheJob] = {}
_JOBS_MAX_KEEP = 20


def _prune_jobs() -> None:
    """Mantiene a lo sumo _JOBS_MAX_KEEP jobs (los más recientes)."""
    if len(_JOBS) <= _JOBS_MAX_KEEP:
        return
    # Ordenar por started_at ascendente, eliminar los más viejos completados.
    completed = [
        j for j in _JOBS.values()
        if j.status in ("completed", "failed", "cancelled")
    ]
    completed.sort(key=lambda j: j.started_at)
    excess = len(_JOBS) - _JOBS_MAX_KEEP
    for j in completed[:excess]:
        _JOBS.pop(j.job_id, None)


# ─── Helpers de cobertura ─────────────────────────────────────────────────

def _cache_dir_for(symbol: str, mode: str) -> Path:
    return Path("data") / "indicator_cache" / f"{symbol.lower()}_{mode}"


def _data_days_for(symbol: str) -> set[str]:
    """Días con aggTrades parquet disponibles."""
    agg = Path("data") / symbol.lower() / "aggTrades"
    if not agg.is_dir():
        return set()
    return {f.stem for f in agg.glob("*.parquet")}


def _cached_days_for(symbol: str, mode: str) -> set[str]:
    """Días con cache .pkl.gz construido."""
    cache_dir = _cache_dir_for(symbol, mode)
    if not cache_dir.is_dir():
        return set()
    return {f.name.replace(".pkl.gz", "") for f in cache_dir.glob("*.pkl.gz")}


def _daterange_days(date_from: str, date_to: str) -> list[str]:
    """Lista YYYY-MM-DD inclusiva entre dos fechas."""
    d = datetime.strptime(date_from, "%Y-%m-%d")
    end = datetime.strptime(date_to, "%Y-%m-%d")
    days = []
    while d <= end:
        days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)
    return days


# ─── Endpoints ────────────────────────────────────────────────────────────

@router.get("/status")
async def cache_status(symbol: str = "btcusdt", mode: str = "precise") -> dict:
    """Cobertura actual del cache para (symbol, mode).

    Returns:
        {
          "symbol": str, "mode": str, "cache_dir": str,
          "cached_days": int, "cached_first_day": str|None,
          "cached_last_day": str|None, "total_size_mb": float,
          "data_days": int, "data_first_day": str|None,
          "data_last_day": str|None,
          "missing_days": int,     # días con data pero sin cache
          "missing_examples": [str], # primeros 10 días faltantes
          "code_hash_warning": bool,
        }
    """
    cache_dir = _cache_dir_for(symbol, mode)
    cached = _cached_days_for(symbol, mode)
    data_avail = _data_days_for(symbol)
    missing = sorted(data_avail - cached)

    total_size = 0
    if cache_dir.is_dir():
        for f in cache_dir.glob("*.pkl.gz"):
            try:
                total_size += f.stat().st_size
            except OSError:
                pass

    # Code-hash check: leer el primer archivo y comparar
    code_hash_warning = False
    if cached:
        try:
            import gzip, pickle, subprocess as _sp
            current_sha = "unknown"
            try:
                current_sha = _sp.check_output(
                    ["git", "rev-parse", "--short", "HEAD"],
                    stderr=_sp.DEVNULL, timeout=2,
                ).decode().strip()
            except Exception:
                pass
            sample = sorted(cache_dir.glob("*.pkl.gz"))[0]
            with gzip.open(sample, "rb") as fh:
                payload = pickle.load(fh)
            cached_sha = payload["metadata"].get("code_hash", "unknown")
            if current_sha not in ("unknown", cached_sha) and cached_sha != "unknown":
                code_hash_warning = True
        except Exception as exc:
            logger.debug("code_hash check failed: %s", exc)

    cached_sorted = sorted(cached)
    data_sorted = sorted(data_avail)
    return {
        "symbol": symbol,
        "mode": mode,
        "cache_dir": str(cache_dir),
        "cached_days": len(cached),
        "cached_first_day": cached_sorted[0] if cached_sorted else None,
        "cached_last_day": cached_sorted[-1] if cached_sorted else None,
        # Lista completa de días cacheados — usada por el UI para calcular
        # gaps dentro de un rango específico sin re-fetch. Liviana (strings
        # YYYY-MM-DD, ~11 bytes c/u → 11KB para 1000 días).
        "cached_days_list": cached_sorted,
        "total_size_mb": round(total_size / (1024 * 1024), 2),
        "data_days": len(data_avail),
        "data_first_day": data_sorted[0] if data_sorted else None,
        "data_last_day": data_sorted[-1] if data_sorted else None,
        # Lista completa de días con data — UI calcula "qué falta en mi rango"
        # cruzando data_days_list contra cached_days_list.
        "data_days_list": data_sorted,
        "missing_days": len(missing),
        "missing_examples": missing[:10],
        "code_hash_warning": code_hash_warning,
    }


class BuildBody(BaseModel):
    date_from: str
    date_to: str
    symbol: str = "btcusdt"
    mode: str = "precise"
    workers: int = 8
    """Cantidad de workers paralelos. Cada worker procesa UN chunk continuo.
    Default 8. Speedup ~Nx cuando hay >= N chunks a buildear."""
    chunk_days: int = 30
    """Tamaño de cada chunk en días. Dentro del chunk el replay es continuo
    (indicators acumulan history cross-day). Default 30. Más chico = más
    paralelismo, más overhead. Más grande = menos overhead, menos paralelismo."""
    warmup_days: int = 14
    """Días previos a cada chunk que se replayan SIN escribir al cache
    (solo calientan indicators tipo volume_15m_percentile, vwap_weekly).
    Default 14. 0 = sin warmup (indicators cross-day pueden venir None
    en los primeros días del chunk)."""


@router.post("/build")
async def cache_build(body: BuildBody) -> dict:
    """Dispara build incremental del cache como subprocess.

    El backend no se bloquea. Retorna job_id para polling de progreso.
    """
    # Validar fechas
    try:
        datetime.strptime(body.date_from, "%Y-%m-%d")
        datetime.strptime(body.date_to, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="date_from/date_to deben ser YYYY-MM-DD")

    if body.date_from > body.date_to:
        raise HTTPException(status_code=400, detail="date_from > date_to")

    if body.mode != "precise":
        raise HTTPException(status_code=400, detail="Solo modo 'precise' soportado por el cache MVP")

    if body.workers < 1 or body.workers > 32:
        raise HTTPException(status_code=400, detail="workers debe estar entre 1 y 32")
    if body.chunk_days < 1 or body.chunk_days > 365:
        raise HTTPException(status_code=400, detail="chunk_days debe estar entre 1 y 365")
    if body.warmup_days < 0 or body.warmup_days > 90:
        raise HTTPException(status_code=400, detail="warmup_days debe estar entre 0 y 90")

    # Crear job
    job_id = f"cache_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    job = _CacheJob(
        job_id, body.date_from, body.date_to, body.symbol, body.mode,
        body.workers, body.chunk_days, body.warmup_days,
    )
    _JOBS[job_id] = job
    _prune_jobs()

    # Log file
    logs_dir = Path("logs")
    logs_dir.mkdir(exist_ok=True)
    job.log_path = logs_dir / f"cache_build_{job_id}.log"

    # Subprocess: scripts/build_cache_incremental.py
    cmd = [
        sys.executable,
        "scripts/build_cache_incremental.py",
        "--from", body.date_from,
        "--to", body.date_to,
        "--symbol", body.symbol,
        "--mode", body.mode,
        "--workers", str(body.workers),
        "--chunk-days", str(body.chunk_days),
        "--warmup-days", str(body.warmup_days),
    ]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

    try:
        fh = open(job.log_path, "w", encoding="utf-8", buffering=1)
        proc = subprocess.Popen(
            cmd, cwd=os.getcwd(),
            stdout=fh, stderr=subprocess.STDOUT, env=env,
        )
        # NO cerramos fh aquí — el subprocess lo necesita abierto.
    except Exception as exc:
        job.status = "failed"
        job.error = f"Failed to launch subprocess: {exc}"
        job.finished_at = time.time()
        raise HTTPException(status_code=500, detail=str(exc))

    job.proc = proc
    job.started_at = time.time()
    job.status = "running"

    # Watcher async: espera al subprocess y actualiza el estado
    async def _watch() -> None:
        try:
            rc = await asyncio.to_thread(proc.wait)
            job.return_code = rc
            job.finished_at = time.time()
            if job.status == "cancelled":
                pass  # ya fue marcado
            elif rc == 0:
                job.status = "completed"
            else:
                job.status = "failed"
                job.error = f"Subprocess exited with code {rc}"
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
            job.finished_at = time.time()
        finally:
            try:
                fh.close()
            except Exception:
                pass

    asyncio.create_task(_watch(), name=f"cache-watch-{job_id}")

    logger.info(
        "Cache build job %s started: %s → %s (%s %s, pid=%s)",
        job_id, body.date_from, body.date_to, body.symbol, body.mode, proc.pid,
    )

    return job.to_dict()


@router.get("/jobs")
async def list_jobs() -> list[dict]:
    """Lista jobs (activos + recientes), orden cronológico descendente."""
    jobs = sorted(_JOBS.values(), key=lambda j: j.started_at or 0, reverse=True)
    return [j.to_dict() for j in jobs]


@router.get("/jobs/{job_id}")
async def get_job(job_id: str) -> dict:
    """Status del job + últimas líneas del log."""
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' no encontrado")
    out = job.to_dict()
    # Adjuntar tail del log para visualización inmediata
    if job.log_path and job.log_path.exists():
        try:
            with open(job.log_path, "r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
            out["log_tail"] = "".join(lines[-40:])  # últimas 40 líneas
        except Exception as exc:
            out["log_tail"] = f"[error reading log: {exc}]"
    else:
        out["log_tail"] = ""
    return out


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: str) -> dict:
    """Mata el subprocess del job si todavía corre."""
    job = _JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' no encontrado")
    if job.proc is None or job.status not in ("running", "queued"):
        return {"status": "already_terminal", "job_status": job.status}
    try:
        if job.proc.poll() is None:
            job.proc.terminate()
            job.status = "cancelled"
            logger.info("Cache build job %s cancelled (SIGTERM)", job_id)
    except Exception as exc:
        logger.warning("Error cancelando job %s: %s", job_id, exc)
        raise HTTPException(status_code=500, detail=str(exc))
    return job.to_dict()


# ── B3 PR2: Nautilus-native cache build endpoint + coverage status ────────────
# Reuses the existing _CacheJob / jobs machinery (shared with legacy /build).
# Triggers scripts/build_cache_nautilus.py under the isolated .venv-nautilus Python.
# Accepts workers in body (UI parity + future script extension) but current build
# script runs chunks serially (no --workers flag). Idempotent fills gaps.
# Leverages existing check_nautilus_cache_coverage for /nautilus-status actionable report.


def _get_nautilus_venv_python() -> str:
    """Resolve .venv-nautilus Python. Same contract as generator_routes (no sys.executable fallback)."""
    import backend.config as _cfg
    venv_path: str = _cfg.NAUTILUS_VENV_PATH or os.environ.get("NAUTILUS_VENV_PATH", "")
    if not venv_path:
        raise HTTPException(
            status_code=400,
            detail=(
                "Nautilus engine unavailable: NAUTILUS_VENV_PATH is not configured. "
                "Set NAUTILUS_VENV_PATH in .env pointing to the .venv-nautilus python executable."
            ),
        )
    if not os.path.isfile(venv_path):
        raise HTTPException(
            status_code=400,
            detail=f"Nautilus engine unavailable: NAUTILUS_VENV_PATH executable not found: {venv_path}",
        )
    return venv_path


class NautilusBuildBody(BaseModel):
    """Body for Nautilus cache build (subset of legacy + same chunk/warmup semantics)."""
    date_from: str
    date_to: str
    symbol: str = "btcusdt"
    chunk_days: int = 30
    warmup_days: int = 14
    workers: int = 1  # accepted for UI + future; current script is single-process chunk loop


@router.post("/build-nautilus")
async def cache_build_nautilus(body: NautilusBuildBody) -> dict:
    """Dispara build del Nautilus-native indicator cache (SCREENING use only).

    Usa venv-nautilus + scripts/build_cache_nautilus.py .
    No bloquea backend. Retorna job (reutiliza /jobs polling + log tail).
    """
    # Validaciones (paridad con legacy build)
    try:
        datetime.strptime(body.date_from, "%Y-%m-%d")
        datetime.strptime(body.date_to, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(status_code=400, detail="date_from/date_to deben ser YYYY-MM-DD")

    if body.date_from > body.date_to:
        raise HTTPException(status_code=400, detail="date_from > date_to")

    if body.chunk_days < 1 or body.chunk_days > 365:
        raise HTTPException(status_code=400, detail="chunk_days debe estar entre 1 y 365")
    if body.warmup_days < 0 or body.warmup_days > 90:
        raise HTTPException(status_code=400, detail="warmup_days debe estar entre 0 y 90")
    if body.workers < 1 or body.workers > 32:
        raise HTTPException(status_code=400, detail="workers debe estar entre 1 y 32")

    job_id = f"nautilus_cache_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    # Reutilizamos _CacheJob; marcamos mode para distinguir en UI/jobs
    job = _CacheJob(
        job_id, body.date_from, body.date_to, body.symbol, "nautilus",
        body.workers, body.chunk_days, body.warmup_days,
    )
    _JOBS[job_id] = job
    _prune_jobs()

    logs_dir = Path("logs")
    logs_dir.mkdir(exist_ok=True)
    job.log_path = logs_dir / f"nautilus_cache_build_{job_id}.log"

    venv_python = _get_nautilus_venv_python()

    cmd = [
        venv_python,
        "scripts/build_cache_nautilus.py",
        "--from", body.date_from,
        "--to", body.date_to,
        "--symbol", body.symbol,
        "--chunk-days", str(body.chunk_days),
        "--warmup-days", str(body.warmup_days),
        # workers not passed (script does not accept; runs chunk loop internally)
    ]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}

    try:
        fh = open(job.log_path, "w", encoding="utf-8", buffering=1)
        proc = subprocess.Popen(
            cmd, cwd=os.getcwd(),
            stdout=fh, stderr=subprocess.STDOUT, env=env,
        )
    except Exception as exc:
        job.status = "failed"
        job.error = f"Failed to launch Nautilus cache build: {exc}"
        job.finished_at = time.time()
        raise HTTPException(status_code=500, detail=str(exc))

    job.proc = proc
    job.started_at = time.time()
    job.status = "running"

    async def _watch() -> None:
        try:
            rc = await asyncio.to_thread(proc.wait)
            job.return_code = rc
            job.finished_at = time.time()
            if job.status == "cancelled":
                pass
            elif rc == 0:
                job.status = "completed"
            else:
                job.status = "failed"
                job.error = f"Subprocess exited with code {rc}"
        except Exception as exc:
            job.status = "failed"
            job.error = str(exc)
            job.finished_at = time.time()
        finally:
            try:
                fh.close()
            except Exception:
                pass

    asyncio.create_task(_watch(), name=f"nautilus-cache-watch-{job_id}")

    logger.info(
        "Nautilus cache build job %s started: %s → %s (pid=%s, venv=%s)",
        job_id, body.date_from, body.date_to, proc.pid, venv_python,
    )

    d = job.to_dict()
    # Surface that this is nautilus build (for UI discrimination)
    d["build_type"] = "nautilus"
    return d


@router.get("/nautilus-status")
async def nautilus_cache_status(
    symbol: str = "btcusdt",
    date_from: str | None = None,
    date_to: str | None = None,
) -> dict:
    """Actionable Nautilus cache coverage status.

    Leverages the PR1 check_nautilus_cache_coverage helper.
    Returns uncovered_dates + exact build_command for the UI "Nautilus Cache Build" panel.
    Safe to call from system Python (check does not require nautilus_trader at runtime).
    """
    try:
        from backend_nautilus.backtest.cache import (
            check_nautilus_cache_coverage,
            CacheContractError,
        )
        from pathlib import Path as _P
    except Exception as exc:
        return {
            "error": f"Nautilus cache contract unavailable: {exc}",
            "nautilus_available": False,
            "uncovered_dates": [],
            "build_command": "",
            "has_full_coverage": False,
        }

    cache_dir = _P(os.environ.get(
        "NAUTILUS_CACHE_DIR",
        "data/nautilus_indicator_cache/btcusdt_precise",
    ))

    # If no explicit range, use broad defaults (UI will typically pass the Generator range)
    df = date_from or "2026-01-01"
    dt = date_to or "2026-06-30"

    try:
        report = check_nautilus_cache_coverage(
            date_from=df,
            date_to=dt,
            symbol=symbol,
            cache_dir=cache_dir,
        )
    except CacheContractError as exc:
        return {
            "error": str(exc),
            "nautilus_available": True,
            "uncovered_dates": [],
            "build_command": "",
            "has_full_coverage": False,
        }

    return {
        "symbol": symbol,
        "cache_dir": str(cache_dir),
        "date_from": df,
        "date_to": dt,
        "uncovered_dates": report.uncovered_dates,
        "build_command": report.build_command,
        "has_full_coverage": len(report.uncovered_dates) == 0,
        "resolved_context": {
            "symbol": report.resolved_context.symbol,
            "code_hash": report.resolved_context.code_hash,
            "actor_plan_hash": report.resolved_context.actor_plan_hash,
            "execution_mode": report.resolved_context.execution_mode,
        },
        "nautilus_available": True,
    }
