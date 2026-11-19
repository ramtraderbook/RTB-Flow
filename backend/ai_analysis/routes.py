"""Endpoints FastAPI del Módulo AI Analysis."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.ai_analysis.claude_client import (
    AnalysisConfigError,
    AnalysisConnectionError,
    AnalysisError,
    AnalysisInProgressError,
    AnalysisRateLimitError,
    AnalysisTimeoutError,
    AI_ANALYSIS_MODELS,
    get_default_model_id,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/analysis", tags=["AI Analysis"])
snapshot_router = APIRouter(prefix="/api/analysis", tags=["AI Analysis"])

class DataInputsUnavailable(HTTPException):
    """Lab-only failure when the Data market snapshot cannot be obtained."""

    def __init__(self):
        super().__init__(status_code=503, detail="Data market inputs unavailable",
                         headers={"Cache-Control": "no-store"})


# Referencia al módulo IA (inyectada desde main.py)
_ai_module: Any = None


def set_ai_module(module: Any) -> None:
    """Inyecta la referencia al AIAnalysisModule."""
    global _ai_module
    _ai_module = module


def _ai_available() -> bool:
    if not _ai_module:
        return False
    check = getattr(_ai_module, "has_llm_credentials", None)
    return check() if callable(check) else True


# ── Schemas ────────────────────────────────────────────────────────────────

class GenerateRequest(BaseModel):
    user_context: str = Field(default="", max_length=2000)
    model: str | None = Field(
        default=None,
        description="Model ID del catálogo AI. Si None usa AI_ANALYSIS_DEFAULT_MODEL de .env.",
    )
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Temperatura 0.0-1.0. Si None usa temp_recommended del modelo seleccionado.",
    )
    use_memory: bool = Field(
        default=True,
        description="Si True, incluye el resumen del análisis anterior en el prompt.",
    )


# ── Endpoints ──────────────────────────────────────────────────────────────

@router.get("/models")
async def get_models() -> dict:
    """Retorna el catálogo de modelos disponibles para el módulo AI.

    Incluye id, label, familia, costos, context_window, temperatura recomendada
    y nota de temperatura para mostrar en la UI.
    """
    default_id = get_default_model_id()
    # Enriquecer con supports_temperature (fuente de verdad: catalog.yaml) para
    # que la UI pueda gatear el slider de temperatura: los modelos de razonamiento
    # la descartan y mostrar el control sería engañoso.
    from backend.llm.catalog import get_model_info
    enriched = []
    for m in AI_ANALYSIS_MODELS:
        supports_temp = True
        try:
            supports_temp = get_model_info("opencode_zen", m["id"]).supports_temperature
        except Exception:
            supports_temp = True
        enriched.append({**m, "supports_temperature": supports_temp})
    return {
        "default": default_id,
        "models": enriched,
    }


@router.post("/generate")
async def generate_analysis(body: GenerateRequest | None = None) -> dict:
    """Genera un análisis completo llamando al LLM (OpenCode Zen).

    Puede tardar 25-60s dependiendo del modelo. Acepta modelo y temperatura opcionales.
    Retorna 429 si se llama antes de que expire el throttle (default 60s).
    """
    if not _ai_module:
        raise HTTPException(status_code=503, detail="Módulo AI no inicializado")

    if _ai_module.is_analysis_in_progress():
        raise HTTPException(
            status_code=409,
            detail="Análisis ya en progreso. Espere que termine antes de solicitar otro.",
        )

    # Backend-side throttle: reject if called too soon after last analysis
    throttle_remaining = _ai_module.get_throttle_remaining()
    if throttle_remaining > 0:
        raise HTTPException(
            status_code=429,
            detail=f"Throttle activo. Espera {int(throttle_remaining)}s antes de generar otro análisis.",
            headers={"Retry-After": str(int(throttle_remaining))},
        )

    user_context = (body.user_context if body else "") or ""
    model = (body.model if body else None) or None
    temperature = (body.temperature if body else None)
    use_memory = body.use_memory if body is not None else True

    try:
        result = await _ai_module.generate_analysis(
            user_context=user_context,
            model=model,
            temperature=temperature,
            use_memory=use_memory,
        )
        return result
    except DataInputsUnavailable:
        raise
    except ValueError as exc:
        from backend.config import settings
        if not settings.ai_analysis_zen_api_key and str(exc).startswith(
            "AI_ANALYSIS_ZEN_API_KEY no encontrada en las variables de entorno."
        ):
            raise HTTPException(status_code=503, detail="Módulo AI no inicializado") from exc
        logger.error("Error inesperado en generate_analysis: %s", exc)
        raise HTTPException(status_code=500, detail=f"Error interno: {exc}") from exc
    except AnalysisInProgressError as exc:
        logger.warning("AnalysisInProgressError: %s", exc)
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except AnalysisConfigError as exc:
        logger.error("AnalysisConfigError: %s", exc)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AnalysisRateLimitError as exc:
        logger.error("AnalysisRateLimitError: %s", exc)
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except AnalysisTimeoutError as exc:
        logger.error("AnalysisTimeoutError: %s", exc)
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except AnalysisConnectionError as exc:
        logger.error("AnalysisConnectionError: %s", exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except AnalysisError as exc:
        logger.error("AnalysisError en generate_analysis: %s", exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except Exception as exc:
        logger.error("Error inesperado en generate_analysis: %s", exc)
        raise HTTPException(status_code=500, detail=f"Error interno: {exc}") from exc


@router.get("/last")
async def get_last_analysis() -> dict:
    """Retorna el último análisis generado (sin llamar al LLM)."""
    if not _ai_available():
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
    if not _ai_available():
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
    confidence_metadata, llm_usage y generated_at. El snapshot de indicadores
    se omite para reducir el tamaño de la respuesta.
    """
    if not _ai_available():
        raise HTTPException(status_code=503, detail="Módulo AI no inicializado")

    return _ai_module.get_analysis_history()


@router.get("/history/{index}")
async def get_history_item(index: int) -> dict:
    """Retorna un análisis específico del historial por índice (0 = más reciente).

    Incluye el análisis completo con snapshot y dom_analysis.
    """
    if not _ai_available():
        raise HTTPException(status_code=503, detail="Módulo AI no inicializado")

    history = _ai_module.get_analysis_history()
    if not history:
        raise HTTPException(status_code=404, detail="No hay análisis en el historial.")

    if index < 0 or index >= len(history):
        raise HTTPException(
            status_code=404,
            detail=f"Índice {index} fuera de rango. Historial tiene {len(history)} entradas.",
        )

    item = _ai_module.get_full_history_item(index)
    if item is None:
        raise HTTPException(
            status_code=404,
            detail=f"Índice {index} fuera de rango. Historial tiene {len(history)} entradas.",
        )
    return item


@router.post("/reset")
async def reset_analysis() -> dict:
    """Resetea el flag in_progress si un análisis quedó trabado.

    Usar cuando la UI muestra 'Análisis en progreso' pero no hay respuesta.
    """
    if not _ai_available():
        raise HTTPException(status_code=503, detail="Módulo AI no inicializado")

    was_in_progress = _ai_module.is_analysis_in_progress()
    _ai_module.reset_in_progress()
    return {"reset": True, "was_in_progress": was_in_progress}


# Reuse the existing handlers while excluding the Data-owned snapshot endpoint.
lab_router = APIRouter()
lab_router.routes.extend(router.routes)


@router.get("/snapshot")
@snapshot_router.get("/snapshot")
async def get_snapshot(include_persistence: bool = False) -> dict:
    """Retorna solo el snapshot de datos del mercado (sin llamar al LLM).

    Útil para debug y verificar qué indicadores están disponibles.

    Args:
        include_persistence: agrega el bloque de muros persistentes (lo que
            realmente recibe el modelo). **Off por default**: dispara una
            agregación SQLite sobre toda la ventana y este endpoint no tiene
            throttle, a diferencia de `/generate`.
    """
    if not _ai_module:
        raise HTTPException(status_code=503, detail="Módulo AI no inicializado")

    try:
        return await _ai_module.get_snapshot_only(include_persistence=include_persistence)
    except Exception as exc:
        logger.error("Error obteniendo snapshot: %s", exc)
        raise HTTPException(status_code=500, detail=f"Error obteniendo snapshot: {exc}") from exc
