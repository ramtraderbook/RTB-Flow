"""Independent regression probes for the LLM factory default-model resolution."""
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.llm import factory
from backend.llm.catalog import get_provider_info
from backend.llm.exceptions import LLMConfigError

PROVIDERS = ("openai", "anthropic", "opencode_zen")


def settings(provider, global_model):
    return SimpleNamespace(
        llm_default_provider=provider,
        llm_default_model=global_model,
        anthropic_api_key="fake-a",
        opencode_zen_api_key="fake-z",
        openai_api_key="fake-o",
        opencode_zen_base_url="",
        openai_base_url="",
    )


def resolve(entry, provider, cfg, model=None):
    with patch.dict(
        sys.modules, {"backend.config": SimpleNamespace(settings=cfg)}
    ):
        if entry == "create":
            return factory._create_provider(provider, cfg, model=model)
        return factory.get_provider(provider, model=model)


@pytest.fixture(autouse=True)
def isolated_cache():
    factory.clear_cache()
    yield
    factory.clear_cache()


@pytest.mark.parametrize("entry", ("create", "get"))
@pytest.mark.parametrize("provider", PROVIDERS)
@pytest.mark.parametrize(
    "global_model",
    (
        None,
        "",
        "claude-sonnet-4-5",
        "gpt-6-luna",
        "not-in-any-catalog",
    ),
)
def test_default_membership(entry, provider, global_model):
    info = get_provider_info(provider)
    expected = (
        global_model if global_model in info.models else info.default_model
    )
    result = resolve(entry, provider, settings(provider, global_model))
    assert result.default_model == expected


@pytest.mark.parametrize("entry", ("create", "get"))
@pytest.mark.parametrize("provider", PROVIDERS)
def test_explicit_wins(entry, provider):
    explicit = (
        "gpt-6-luna" if provider == "openai" else "claude-opus-4-5"
    )
    result = resolve(
        entry, provider, settings(provider, "wrong-global"), explicit
    )
    assert result.default_model == explicit


@pytest.mark.parametrize("entry", ("create", "get"))
def test_unknown_provider(entry):
    before = dict(factory._provider_cache)
    with pytest.raises(LLMConfigError) as error:
        resolve(
            entry,
            "unknown-verifier",
            settings("openai", "claude-sonnet-4-5"),
        )
    assert str(error.value) == (
        "Proveedor LLM desconocido: 'unknown-verifier'. "
        "Proveedores soportados: anthropic, opencode_zen, openai"
    )
    assert factory._provider_cache == before


@pytest.mark.parametrize("provider", PROVIDERS)
def test_resolved_cache_key(provider):
    cfg = settings(provider, "claude-sonnet-4-5")
    a = resolve("get", provider, cfg)
    b = resolve("get", provider, cfg, a.default_model)
    assert a is b

    other = "gpt-6-luna" if provider == "openai" else "claude-opus-4-5"
    c = resolve("get", provider, cfg, other)
    assert c is not a

    cfg.llm_default_model = other
    assert resolve("get", provider, cfg) is c


@pytest.mark.parametrize("provider", PROVIDERS)
def test_provider_omitted_and_force_new(provider):
    cfg = settings(provider, "claude-sonnet-4-5")
    with patch.dict(
        sys.modules, {"backend.config": SimpleNamespace(settings=cfg)}
    ):
        a = factory.get_provider()
        assert a.provider_name == provider
        assert a.default_model == (
            "gpt-6.1-sol"
            if provider == "openai"
            else "claude-sonnet-4-5"
        )
        assert factory.get_provider() is a
        assert factory.get_provider(force_new=True) is not a
