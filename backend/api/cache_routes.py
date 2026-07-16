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


def _nautilus_cache_dir() -> Path:
    """Directorio del cache Nautilus (canónico). Env-overridable."""
    return Path(os.environ.get(
        "NAUTILUS_CACHE_DIR",
        "data/nautilus_indicator_cache/btcusdt_precise",
    ))


# Log de-dup para el escaneo rico del cache Nautilus — evita floodear WARNING
# en un endpoint polleado cada 2-8s cuando el dir queda persistentemente roto.
_last_scan_warning: str | None = None


def _log_scan_warning_once(msg: str) -> None:
    global _last_scan_warning
    if msg != _last_scan_warning:
        logger.warning("nautilus cache rich scan failed: %s", msg)
        _last_scan_warning = msg


def _classify_nautilus_cache(cache_dir: Path, symbol: str):
    """Resuelve el contexto de cache Nautilus ACTUAL y clasifica cada archivo
    presente en ``cache_dir`` en (valid_dates, stale_dates) — ambos ``set[str]``.

    Clasifica CADA artefacto por su NOMBRE DE ARCHIVO únicamente — nunca
    gzip+unpickle-ea el contenido. Este endpoint se pollea cada 2-8s y
    comparte el event loop con el WS de live: unpicklear cada artefacto en
    cada request (lo que hacía el helper de integridad de ``CacheStorage``,
    y lo que sigue haciendo ``check_nautilus_cache_coverage`` vía
    ``storage.load()`` por-fecha — correcto para el preflight del generator,
    inaceptable acá) es inaceptable en este endpoint.

    El nombre de archivo tiene el formato exacto de ``CacheKey.file_name()``:
    ``{date}__{SYMBOL}__{code_hash}__{actor_plan_hash}__{mode}__{engine_order_hash}.pkl.gz``.

    VALID = el archivo matchea el contexto de cache ACTUAL en TODOS sus
    componentes (symbol, code_hash, actor_plan_hash, execution_mode,
    engine_order_hash) — el mismo contexto que resuelve
    ``check_nautilus_cache_coverage`` (misma llamada a
    ``resolve_nautilus_cache_context`` con los mismos defaults: actor_plan
    default, execution_mode="compat_fixed_slippage", imbalance deshabilitado),
    para que el set VALID quede en lockstep con el rango cubierto por esa
    función. STALE = archivo presente para esa fecha pero con ``code_hash``
    distinto (dispara ``code_hash_warning`` — cache construido con otro
    código). Un archivo cuyo ``code_hash`` matchea pero difiere en
    actor_plan_hash/execution_mode/engine_order_hash es un contexto de build
    distinto (no "código viejo") — queda excluido de ambas listas.
    Nombres que no parsean (artefactos corruptos/garbage) también quedan
    excluidos de ambas listas.

    Única fuente de verdad para el contexto + clasificación de esta ruta:
    tanto los campos "rich" (legacy-shaped) como uncovered_dates/build_command
    se derivan de UNA sola llamada a esta función por request (evita resolver
    el contexto dos veces).

    Puede lanzar ``ImportError`` (contrato Nautilus ausente) u ``OSError``
    (``cache_dir`` roto/no accesible durante el glob) — el caller decide cómo
    degradar la respuesta.
    """
    from backend_nautilus.backtest.cache import resolve_nautilus_cache_context

    context = resolve_nautilus_cache_context(
        symbol=symbol,
        execution_mode="compat_fixed_slippage",
    )

    valid: set[str] = set()
    stale: set[str] = set()
    if cache_dir.is_dir():
        for f in cache_dir.glob("*.pkl.gz"):
            name = f.name[: -len(".pkl.gz")]
            parts = name.split("__")
            if len(parts) != 6:
                continue  # nombre no parsea (garbage/corrupto) — excluido de ambas
            date, f_symbol, code_hash, actor_plan_hash, mode, engine_order_hash = parts
            try:
                datetime.strptime(date, "%Y-%m-%d")
            except ValueError:
                continue  # primer segmento no es fecha real (garbage) — excluido de ambas
            if f_symbol != context.symbol:
                continue  # otro symbol — no aplica a este contexto
            if (
                code_hash == context.code_hash
                and actor_plan_hash == context.actor_plan_hash
                and mode == context.execution_mode
                and engine_order_hash == context.engine_order_hash
            ):
                valid.add(date)
            elif code_hash != context.code_hash:
                stale.add(date)
            # else: code_hash matchea pero otro componente difiere → contexto
            # de build distinto, NO "código viejo" — no cuenta como stale.
    return context, valid, stale


def _nautilus_rich_fields(
    cache_dir: Path,
    symbol: str,
    valid_dates: list[str],
    stale_dates: list[str],
    rich_scan_error: str | None,
) -> dict:
    """Campos ricos (forma legacy) calculados contra el cache NAUTILUS.

    ``valid_dates``/``stale_dates``/``rich_scan_error`` vienen YA resueltos por
    el caller (una sola llamada a ``_classify_nautilus_cache`` por request —
    esta función no vuelve a resolver el contexto ni a re-escanear el dir para
    esa parte). Acá solo se agregan tamaño en disco y el lado ``data_*``
    (aggTrades en disco).

    Degrada con gracia: si el escaneo de ``data/`` falla, ``data_days_list``
    vuelve vacío (con ``rich_scan_error`` seteado para que el frontend
    distinga "escaneo falló" de "cache genuinamente vacío"). Corre ANTES de
    los try/except de la ruta — cualquier excepción acá debe quedar
    contenida, nunca propagar a un 500.
    """
    try:
        data_avail = _data_days_for(symbol)
    except Exception as exc:
        # data/ es gitignored y puede vivir en un volumen removible/red —
        # Path.glob() es un generador lazy que puede lanzar OSError/
        # PermissionError a mitad de iteración. Contener acá, nunca dejar
        # que se propague a un 500 del endpoint polleado.
        data_avail = set()
        if rich_scan_error is None:
            rich_scan_error = str(exc)
        _log_scan_warning_once(f"data days scan failed: {exc}")
    data_sorted = sorted(data_avail)

    total_size = 0
    if cache_dir.is_dir():
        try:
            for f in cache_dir.glob("*.pkl.gz"):
                try:
                    total_size += f.stat().st_size
                except OSError:
                    pass
        except OSError as exc:
            if rich_scan_error is None:
                rich_scan_error = str(exc)
            _log_scan_warning_once(str(exc))

    missing = sorted(data_avail - set(valid_dates))
    return {
        "cached_days": len(valid_dates),
        "cached_first_day": valid_dates[0] if valid_dates else None,
        "cached_last_day": valid_dates[-1] if valid_dates else None,
        "cached_days_list": valid_dates,
        "total_size_mb": round(total_size / (1024 * 1024), 2),
        "data_days": len(data_avail),
        "data_first_day": data_sorted[0] if data_sorted else None,
        "data_last_day": data_sorted[-1] if data_sorted else None,
        "data_days_list": data_sorted,
        "missing_days": len(missing),
        "missing_examples": missing[:10],
        "code_hash_warning": bool(stale_dates),
        "rich_scan_error": rich_scan_error,
    }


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
# /nautilus-status derives its actionable coverage report from a cheap
# filename-based classification (_classify_nautilus_cache) instead of
# check_nautilus_cache_coverage — see that route's docstring for why.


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
    warmup_days: int = 60
    """ADR-0012: default bumped 14 -> 60 to rescue atr/rsi/dmi_1D, sma_1D_50,
    ema_1D_20/keltner_1D_*, changepoint_*_4h, ema_4h_50, ema_1h_200, adx_4h,
    macd*_4h from the convergence gate. Does NOT rescue the 1D-masked keys
    (ema_1D_200/ema_1D_50, macd*_1D, adx_1D, changepoint_*_1D, ema_4h_200) —
    see docs/ADR/ADR-0012-highTF-cache-convergence-mask.md. Validation cap
    stays 90 (below)."""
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

    Enriches the response with the legacy-shaped rich coverage fields
    (cached_days_list, total_size_mb, data_days_list, missing_days,
    code_hash_warning, …) computed against the NAUTILUS cache dir, AND derives
    uncovered_dates/build_command/has_full_coverage from the SAME
    filename-based classification (``_classify_nautilus_cache``) — so the
    single UI panel can render the full manager view pointed at the canonical
    cache, resolving the cache context exactly ONCE per request.

    Deliberately does NOT call ``check_nautilus_cache_coverage`` (which does a
    ``storage.load()`` — full gzip+pickle.load — per covered day). That cost
    is acceptable for the generator's one-shot dispatch preflight but not for
    this endpoint, which is polled every 2-8s and shares the event loop with
    the live trading WS. Tradeoff: this status view counts a present-but-
    CORRUPT correctly-named file as covered (filename match only, no content
    read) — an acceptable approximation for a status/poll view. The real
    build/eval gate (generator preflight, ``check_nautilus_cache_coverage`` /
    ``storage.load()``) still reads content and remains the source of truth
    for correctness.

    Safe to call from system Python (classification does not require
    nautilus_trader at runtime).

    B4 (cribado-r3-residual-seams): every response branch carries
    ``"coverage_method": "filename_estimate"`` — an explicit honesty label
    (no behavior/perf change) so a caller can never mistake this
    filename-only classification for the content-verified coverage that
    ``check_nautilus_cache_coverage`` provides.
    """
    cache_dir = _nautilus_cache_dir()

    # If no explicit range, use broad defaults (UI will typically pass the Generator range)
    df = date_from or "2026-01-01"
    dt = date_to or "2026-06-30"

    try:
        context, valid_dates, stale_dates = _classify_nautilus_cache(cache_dir, symbol)
    except ImportError as exc:
        rich = _nautilus_rich_fields(cache_dir, symbol, [], [], None)
        return {
            "symbol": symbol,
            "cache_dir": str(cache_dir),
            "error": f"Nautilus cache contract unavailable: {exc}",
            "nautilus_available": False,
            "uncovered_dates": [],
            "build_command": "",
            "has_full_coverage": False,
            "coverage_method": "filename_estimate",
            **rich,
        }
    except Exception as exc:
        # cache_dir.glob() over a bad/unwritable/removed NAUTILUS_CACHE_DIR
        # can raise OSError/PermissionError mid-iteration. This is a 2-8s-
        # polled endpoint: never let it 500, always return the same degraded
        # shape so the frontend can render a clear error state.
        _log_scan_warning_once(f"coverage classify failed: {exc}")
        rich = _nautilus_rich_fields(cache_dir, symbol, [], [], str(exc))
        return {
            "symbol": symbol,
            "cache_dir": str(cache_dir),
            "error": str(exc),
            "nautilus_available": True,
            "uncovered_dates": [],
            "build_command": "",
            "has_full_coverage": False,
            "coverage_method": "filename_estimate",
            **rich,
        }

    valid_dates_sorted = sorted(valid_dates)
    stale_dates_sorted = sorted(stale_dates)
    rich = _nautilus_rich_fields(cache_dir, symbol, valid_dates_sorted, stale_dates_sorted, None)

    try:
        all_dates = _daterange_days(df, dt)
    except ValueError as exc:
        return {
            "symbol": symbol,
            "cache_dir": str(cache_dir),
            "error": f"Invalid date range: date_from={df} date_to={dt} ({exc})",
            "nautilus_available": True,
            "uncovered_dates": [],
            "build_command": "",
            "has_full_coverage": False,
            "coverage_method": "filename_estimate",
            **rich,
        }

    # uncovered_dates: cada fecha calendario en [df, dt] que NO está en el set
    # VALID derivado por nombre de archivo arriba — mirrors
    # CacheCoverageReport.uncovered_dates en backend_nautilus/backtest/cache.py
    # (check_nautilus_cache_coverage), pero sin el storage.load() por-fecha.
    uncovered_dates = [d for d in all_dates if d not in valid_dates]
    has_full_coverage = len(uncovered_dates) == 0

    # build_command: mirrors CacheCoverageReport.build_command in
    # backend_nautilus/backtest/cache.py — keep in sync. No imbalance-warmup
    # flag: this status route never enables it (imbalance_warmup_enabled is
    # always False here, same as the classification context above).
    if uncovered_dates:
        build_command = (
            f"python scripts/build_cache_nautilus.py "
            f"--from {uncovered_dates[0]} --to {uncovered_dates[-1]}"
        )
    else:
        build_command = f"python scripts/build_cache_nautilus.py --from {df} --to {dt}"

    return {
        "symbol": symbol,
        "cache_dir": str(cache_dir),
        "date_from": df,
        "date_to": dt,
        "uncovered_dates": uncovered_dates,
        "build_command": build_command,
        "has_full_coverage": has_full_coverage,
        "resolved_context": {
            "symbol": context.symbol,
            "code_hash": context.code_hash,
            "actor_plan_hash": context.actor_plan_hash,
            "execution_mode": context.execution_mode,
        },
        "nautilus_available": True,
        "coverage_method": "filename_estimate",
        **rich,
    }
