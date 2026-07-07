"""Tests para la selección del Módulo 3.3 'technical' en el CLI del LLM Generator.

change: module-33-technical-audit-hardening — la superficie de entrega real
(CLI `--modules`) debe aceptar `technical`, no solo la validación/bridge internos.
"""
from __future__ import annotations

import os
import sys

import pytest

# El script está en scripts/ y no es un paquete instalado; agregamos la raíz
# del proyecto Y scripts/ al path para importar _resolve_modules / ALLOWED_MODULES.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "scripts"))

from llm_generator import ALLOWED_MODULES, _resolve_modules  # noqa: E402


def test_technical_esta_en_allowed_modules() -> None:
    assert "technical" in ALLOWED_MODULES


def test_resolve_modules_acepta_technical_solo() -> None:
    assert _resolve_modules("technical") == ["technical"]


def test_resolve_modules_acepta_technical_combinado() -> None:
    assert _resolve_modules("general,orderflow,technical") == [
        "general",
        "orderflow",
        "technical",
    ]


def test_resolve_modules_all_incluye_technical() -> None:
    assert "technical" in _resolve_modules("all")


def test_resolve_modules_rechaza_modulo_invalido() -> None:
    import argparse

    with pytest.raises(argparse.ArgumentTypeError):
        _resolve_modules("bogus_module")
