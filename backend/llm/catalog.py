"""
Loader unico del catalogo de modelos LLM — RTB-Flow v1.0.

Carga backend/llm/catalog.yaml una vez al iniciar el proceso, valida estructura,
y expone helpers para consultar providers, modelos, pricing y endpoints.

Todos los providers concretos leen de aca. NUNCA hardcodear modelos o precios
en los archivos de providers, factory o cost_tracker.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from backend.llm.exceptions import LLMConfigError

_CATALOG_PATH = Path(__file__).parent / "catalog.yaml"


@dataclass(frozen=True)
class ModelInfo:
    id: str
    family: str          # "claude" | "gpt" | "gemini" | "oss"
    context_window: int
    input_price_per_1m: float
    output_price_per_1m: float
    capabilities: tuple[str, ...] = field(default_factory=tuple)
    notes: str = ""
    deprecated: bool = False
    # Algunos modelos de razonamiento (Zen: claude-sonnet-5/opus-4-8, gpt-5.6-*)
    # RECHAZAN el campo `temperature` con HTTP 400 "Upstream request failed".
    # Verificado empíricamente 2026-07-17. Cuando es False, el provider omite
    # temperature del body. Default True (comportamiento histórico).
    supports_temperature: bool = True
    # None means no documented maximum tier; base prices remain unchanged.
    pricing_max: tuple[float, float] | None = None
    tier_pricing_known: bool = False


@dataclass(frozen=True)
class ProviderInfo:
    name: str            # "anthropic" | "opencode_zen"
    display_name: str
    base_url: str
    api_key_env: str     # nombre de la var de entorno, ej: "ANTHROPIC_API_KEY"
    auth_type: str       # "bearer" | "x-api-key"
    default_model: str
    endpoints: dict[str, str]     # {family -> path}, solo aplica a zen
    models: dict[str, ModelInfo]  # model_id -> ModelInfo
    notes: str = ""


@lru_cache(maxsize=1)
def load_catalog() -> dict[str, ProviderInfo]:
    """Carga y valida el catalogo desde catalog.yaml. Cache por proceso."""
    if not _CATALOG_PATH.exists():
        raise LLMConfigError(f"Catalog file not found: {_CATALOG_PATH}")

    with open(_CATALOG_PATH, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    if not raw or "providers" not in raw:
        raise LLMConfigError("catalog.yaml missing 'providers' root key")

    providers: dict[str, ProviderInfo] = {}

    for p_name, p_data in raw["providers"].items():
        # Validar campos requeridos
        required_fields = ["display_name", "base_url", "api_key_env", "auth_type", "default_model", "models"]
        for field_name in required_fields:
            if field_name not in p_data:
                raise LLMConfigError(f"provider '{p_name}' missing field '{field_name}'")

        # Parsear modelos
        models: dict[str, ModelInfo] = {}
        for m in p_data["models"]:
            caps = m.get("capabilities", [])
            model = ModelInfo(
                id=m["id"],
                family=m["family"],
                context_window=int(m["context_window"]),
                input_price_per_1m=float(m["input_price_per_1m"]),
                output_price_per_1m=float(m["output_price_per_1m"]),
                capabilities=tuple(caps) if caps else (),
                notes=str(m.get("notes", "")),
                deprecated=bool(m.get("deprecated", False)),
                supports_temperature=bool(m.get("supports_temperature", True)),
                pricing_max=(
                    (float(m["pricing_max"]["input_price_per_1m"]),
                     float(m["pricing_max"]["output_price_per_1m"]))
                    if "pricing_max" in m else None
                ),
                tier_pricing_known="pricing_max" in m,
            )
            models[model.id] = model

        # Validar que default_model exista
        if p_data["default_model"] not in models:
            raise LLMConfigError(
                f"provider '{p_name}' default_model '{p_data['default_model']}' not in models list"
            )

        providers[p_name] = ProviderInfo(
            name=p_name,
            display_name=p_data["display_name"],
            base_url=p_data["base_url"],
            api_key_env=p_data["api_key_env"],
            auth_type=p_data["auth_type"],
            default_model=p_data["default_model"],
            endpoints=dict(p_data.get("endpoints", {})),
            models=models,
            notes=str(p_data.get("notes", "")),
        )

    return providers


def get_provider_info(provider_name: str) -> ProviderInfo:
    """Retorna el ProviderInfo del catalogo para el provider dado."""
    catalog = load_catalog()
    if provider_name not in catalog:
        raise LLMConfigError(
            f"Unknown provider: {provider_name}. Available: {list(catalog.keys())}"
        )
    return catalog[provider_name]


def get_model_info(provider_name: str, model_id: str) -> ModelInfo:
    """Retorna el ModelInfo de un modelo especifico dentro de un provider."""
    provider = get_provider_info(provider_name)
    if model_id not in provider.models:
        available = [m for m, info in provider.models.items() if not info.deprecated]
        raise LLMConfigError(
            f"Model '{model_id}' not found in provider '{provider_name}'. Available: {available}"
        )
    return provider.models[model_id]


def list_providers() -> list[str]:
    """Lista los nombres de todos los providers en el catalogo."""
    return list(load_catalog().keys())


def list_models(provider_name: str, include_deprecated: bool = False) -> list[ModelInfo]:
    """Lista los modelos de un provider, excluyendo deprecated por defecto."""
    provider = get_provider_info(provider_name)
    models = list(provider.models.values())
    if not include_deprecated:
        models = [m for m in models if not m.deprecated]
    return models


def get_endpoint_for_model(provider_name: str, model_id: str) -> str:
    """Retorna el endpoint completo (base_url + path) para un modelo especifico.

    Para opencode_zen, rutea segun la familia del modelo.
    Para anthropic, retorna el base_url (la SDK maneja el path internamente).
    """
    provider = get_provider_info(provider_name)
    model = get_model_info(provider_name, model_id)

    if not provider.endpoints:
        # Provider sin endpoints multiples (ej: anthropic usa SDK)
        return provider.base_url

    path = provider.endpoints.get(model.family)
    if not path:
        raise LLMConfigError(
            f"Provider '{provider_name}' has no endpoint for family '{model.family}'"
        )

    # Sustituir {model_id} si aplica (ej: gemini -> /models/gemini-3-flash)
    path = path.replace("{model_id}", model_id)
    return f"{provider.base_url.rstrip('/')}{path}"


def reload_catalog() -> None:
    """Fuerza recarga del catalogo. Usar solo en tests o tras edicion manual."""
    load_catalog.cache_clear()
