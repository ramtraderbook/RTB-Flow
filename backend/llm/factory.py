"""Factory de proveedores LLM — RTB-Flow v1.0."""

from __future__ import annotations

from typing import Any

from backend.llm.base import LLMProvider
from backend.llm.exceptions import LLMConfigError
from backend.utils.logger import get_logger

logger = get_logger(__name__)

# Cache de instancias por (provider, model) — evita retornar la instancia
# de un modelo diferente cuando se solicita el mismo proveedor con otro modelo.
_provider_cache: dict[tuple[str, str], LLMProvider] = {}


def get_provider(
    provider_name: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    force_new: bool = False,
    **_: Any,
) -> LLMProvider:
    """Retorna una instancia del proveedor solicitado (con cache).

    Lee la configuracion de settings automaticamente.
    Las API keys nunca se loguean.

    Args:
        provider_name: 'anthropic' | 'opencode_zen' | 'openai'.
              Si None, usa LLM_DEFAULT_PROVIDER de settings.
        model: Modelo opcional para override del default del provider.
              La clave de cache es (provider, model_resuelto) para evitar que
              dos llamadas con distinto modelo compartan la misma instancia.
        api_key: API key opcional. Si None, usa settings.
        force_new: Si True, ignora el cache y crea una instancia nueva.

    Returns:
        Instancia del proveedor solicitado.

    Raises:
        LLMConfigError: Si el proveedor no existe o la API key no esta configurada.
    """
    from backend.config import settings
    from backend.llm.catalog import get_provider_info as catalog_provider_info

    resolved = (provider_name or settings.llm_default_provider).lower().strip()

    # Resolver el modelo efectivo ANTES de consultar el cache para que
    # (provider, "claude-sonnet-4-6") y (provider, None→"claude-sonnet-4-6")
    # compartan la misma entrada.
    effective_model: str = model or _default_model_for(resolved, settings)

    cache_key = (resolved, effective_model)

    if not force_new and cache_key in _provider_cache:
        return _provider_cache[cache_key]

    provider = _create_provider(resolved, settings, api_key=api_key, model=effective_model or None)
    _provider_cache[cache_key] = provider
    logger.info("Proveedor LLM inicializado: %s model=%s", resolved, effective_model)
    return provider


def _default_model_for(name: str, settings: Any) -> str:
    """Modelo a usar cuando el caller no indica uno.

    ``LLM_DEFAULT_MODEL`` es global: solo se aplica si el provider lo ofrece.
    Si pertenece a otro provider (p. ej. un modelo Claude con provider openai)
    manda el default del catalogo de ese provider.
    """
    from backend.llm.catalog import get_provider_info as catalog_provider_info

    configured = settings.llm_default_model or ""
    try:
        pinfo = catalog_provider_info(name)
    except Exception:
        return configured
    if configured in pinfo.models:
        return configured
    return pinfo.default_model


def _create_provider(name: str, settings: Any, *, api_key: str | None = None, model: str | None = None) -> LLMProvider:
    """Crea una nueva instancia del proveedor sin cache."""
    from backend.llm.catalog import get_provider_info as catalog_provider_info, list_providers as catalog_list

    supported = catalog_list()
    if name not in supported:
        raise LLMConfigError(
            f"Proveedor LLM desconocido: '{name}'. "
            f"Proveedores soportados: {', '.join(supported)}"
        )

    pinfo = catalog_provider_info(name)
    default_model = model or _default_model_for(name, settings)

    if name == "anthropic":
        from backend.llm.anthropic_provider import AnthropicProvider
        return AnthropicProvider(
            api_key=api_key or settings.anthropic_api_key,
            default_model=default_model,
        )

    if name == "openai":
        from backend.llm.openai_provider import OpenAIProvider
        return OpenAIProvider(
            api_key=api_key or getattr(settings, "openai_api_key", ""),
            default_model=default_model,
            base_url=getattr(settings, "openai_base_url", "") or None,
        )

    # name == "opencode_zen"
    from backend.llm.opencode_zen_provider import OpenCodeZenProvider
    return OpenCodeZenProvider(
        api_key=api_key or settings.opencode_zen_api_key,
        default_model=default_model,
        base_url=getattr(settings, "opencode_zen_base_url", "") or "https://opencode.ai/zen/v1",
    )


def list_providers() -> list[str]:
    """Lista de proveedores LLM soportados (leidos del catalog)."""
    from backend.llm.catalog import list_providers as catalog_list
    return catalog_list()


def list_available_providers() -> list[dict[str, Any]]:
    """Lista providers con estado de configuracion y defaults."""
    return get_provider_info()


def list_available_models(provider_name: str | None = None) -> list[dict[str, Any]]:
    """Lista modelos disponibles, opcionalmente filtrado por provider.

    Args:
        provider_name: Nombre del proveedor ('anthropic'|'opencode_zen') o None para todos.

    Returns:
        Lista de dicts con provider, model, family, costs y context_window.
    """
    from backend.llm.catalog import list_models, list_providers as catalog_list

    providers_to_list = [provider_name.lower().strip()] if provider_name else catalog_list()

    result: list[dict[str, Any]] = []
    for pname in providers_to_list:
        try:
            models = list_models(pname, include_deprecated=True)
        except Exception:
            continue
        for m in models:
            result.append({
                "provider": pname,
                "model": m.id,
                "family": getattr(m, "family", None),
                "input_cost": m.input_price_per_1m,
                "output_cost": m.output_price_per_1m,
                "context_window": getattr(m, "context_window", None),
                "deprecated": getattr(m, "deprecated", False),
            })
    return result


def get_provider_info() -> list[dict[str, Any]]:
    """Retorna info de cada proveedor: nombre, modelos, si esta configurado.

    No expone ni loguea API keys.
    """
    from backend.config import settings
    from backend.llm.catalog import list_providers as catalog_list, get_provider_info as cpinfo

    result: list[dict[str, Any]] = []
    for name in catalog_list():
        pinfo = cpinfo(name)

        if name == "anthropic":
            key_val = settings.anthropic_api_key or ""
        elif name == "openai":
            key_val = getattr(settings, "openai_api_key", "") or ""
        else:  # opencode_zen
            key_val = getattr(settings, "opencode_zen_api_key", "") or ""

        # Solo listar modelos no deprecated
        active_models = [
            mid for mid, minfo in pinfo.models.items()
            if not getattr(minfo, "deprecated", False)
        ]

        result.append({
            "provider": name,
            "configured": bool(key_val),
            "name": name,
            "default_model": pinfo.default_model,
            "models": active_models,
        })

    return result


def clear_cache() -> None:
    """Limpia el cache de instancias (util para tests o recarga de config)."""
    _provider_cache.clear()
    logger.debug("Cache de proveedores LLM limpiado.")
