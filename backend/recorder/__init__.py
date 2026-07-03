"""Recorder — grabación periódica de datos de mercado para análisis histórico."""
from __future__ import annotations

from typing import Any

__all__ = ["DepthRecorder"]


def __getattr__(name: str) -> Any:
    """Lazy import (PEP 562) — `DepthRecorder` needs `aiosqlite`, que NO está
    instalado en `.venv-nautilus` (motor Nautilus no usa SQLite). Un import
    eager acá rompía la COLECCIÓN de `backend/tests/test_depth_l2_raw_recorder.py`
    bajo ese venv (el submódulo `depth_l2_raw_recorder` NO necesita
    aiosqlite, pero ejecutar `backend/recorder/__init__.py` al importarlo sí
    lo forzaba). Import diferido hasta el primer uso real (G11)."""
    if name == "DepthRecorder":
        from backend.recorder.depth_recorder import DepthRecorder

        return DepthRecorder
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
