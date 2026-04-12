"""Endpoints FastAPI del Módulo AI Analysis."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.ai_analysis.claude_client import AnalysisError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/analysis", tags=["AI Analysis"])

# Referencia al módulo IA (inyectada desde main.py)
_ai_module: Any = None


def set_ai_module(module: Any) -> None:
    """Inyecta la referencia al AIAnalysisModule."""
    global _ai_module
    _ai_module = module


# ── Schemas ────────────────────────────────────────────────────────────────

class GenerateRequest(BaseModel):
    user_context: str = ""


# ── Endpoints ──────────────────────────────────────────────────────────────

@router.post("/generate")
async def generate_analysis(body: GenerateRequest | None = None) -> dict:
    """Genera un análisis completo llamando a Claude.

    Puede tardar 25-45 segundos. Retorna el análisis parseado completo.
    """
    if not _ai_module:
        raise HTTPException(status_code=503, detail="Módulo AI no inicializado")

    if _ai_module.is_analysis_in_progress():
        raise HTTPException(
            status_code=409,
            detail="Análisis ya en progreso. Espere que termine antes de solicitar otro.",
        )

    user_context = (body.user_context if body else "") or ""

    try:
        result = await _ai_module.generate_analysis(user_context=user_context)
        return result
    except AnalysisError as exc:
        logger.error("AnalysisError en generate_analysis: %s", exc)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Error inesperado en generate_analysis: %s", exc)
        raise HTTPException(status_code=500, detail=f"Error interno: {exc}") from exc


@router.get("/last")
async def get_last_analysis() -> dict:
    """Retorna el último análisis generado (sin llamar a Claude)."""
    if not _ai_module:
        raise HTTPException(status_code=503, detail="Módulo AI no inicializado")

    last = _ai_module.get_last_analysis()
    if not last:
        raise HTTPException(
            status_code=404,
            detail="No hay análisis previo. Genera uno primero con POST /api/analysis/generate.",
        )
    return last


@router.get("/status")
async def get_status() -> dict:
    """Retorna el estado del módulo AI (si hay análisis en progreso, etc.)."""
    if not _ai_module:
        return {"in_progress": False, "has_previous": False, "generated_at": None}

    last = _ai_module.get_last_analysis()
    return {
        "in_progress": _ai_module.is_analysis_in_progress(),
        "has_previous": last is not None,
        "generated_at": last.get("generated_at") if last else None,
    }


@router.get("/history")
async def get_history() -> list:
    """Retorna el historial de los últimos análisis generados (máx 10).

    Cada entrada incluye sections, tweets, executive, evidence_blocks,
    confidence_metadata y generated_at. El snapshot de indicadores se omite
    para reducir el tamaño de la respuesta.
    """
    if not _ai_module:
        raise HTTPException(status_code=503, detail="Módulo AI no inicializado")

    return _ai_module.get_analysis_history()


@router.get("/history/{index}")
async def get_history_item(index: int) -> dict:
    """Retorna un análisis específico del historial por índice (0 = más reciente).

    Incluye el análisis completo con snapshot y dom_analysis.
    """
    if not _ai_module:
        raise HTTPException(status_code=503, detail="Módulo AI no inicializado")

    history = _ai_module.get_analysis_history()
    if not history:
        raise HTTPException(status_code=404, detail="No hay análisis en el historial.")

    if index < 0 or index >= len(history):
        raise HTTPException(
            status_code=404,
            detail=f"Índice {index} fuera de rango. Historial tiene {len(history)} entradas.",
        )

    # Para el item individual, retornamos el análisis completo (con snapshot)
    item = _ai_module.get_full_history_item(index)
    if item is None:
        raise HTTPException(
            status_code=404,
            detail=f"Índice {index} fuera de rango. Historial tiene {len(history)} entradas.",
        )
    return item


@router.get("/snapshot")
async def get_snapshot() -> dict:
    """Retorna solo el snapshot de datos del mercado (sin llamar a Claude).

    Útil para debug y verificar qué indicadores están disponibles.
    """
    if not _ai_module:
        raise HTTPException(status_code=503, detail="Módulo AI no inicializado")

    try:
        return _ai_module.get_snapshot_only()
    except Exception as exc:
        logger.error("Error obteniendo snapshot: %s", exc)
        raise HTTPException(status_code=500, detail=f"Error obteniendo snapshot: {exc}") from exc
