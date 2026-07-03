"""G11 (R4-6): pinea el contrato de lazy-import de `backend.recorder`.

`DepthRecorder` requiere `aiosqlite`, que NO está instalado en
`.venv-nautilus` (el motor Nautilus no usa SQLite). Un import eager de
`DepthRecorder` en `backend/recorder/__init__.py` rompía la colección de
tests bajo ese venv aunque el submódulo importado no necesitara
`aiosqlite`. El fix diferisce el import via `__getattr__` (PEP 562) hasta
el primer uso real. Este test pinea el contrato para que una futura
"limpieza" no reintroduzca el import eager sin darse cuenta."""
from __future__ import annotations

import pytest


def test_import_backend_recorder_package_succeeds_without_eager_dependency() -> None:
    """`import backend.recorder` no debe ejecutar el import de
    `DepthRecorder` (y por lo tanto no debe requerir `aiosqlite`) en tiempo
    de import del paquete -- solo al acceder al atributo."""
    import importlib
    import sys

    # Aislar de cualquier import previo en el mismo proceso de test.
    for mod_name in list(sys.modules):
        if mod_name == "backend.recorder" or mod_name.startswith("backend.recorder."):
            del sys.modules[mod_name]

    module = importlib.import_module("backend.recorder")
    assert module is not None
    assert "backend.recorder.depth_recorder" not in sys.modules, (
        "el import del paquete NO debe forzar el import eager de depth_recorder "
        "(y de su dependencia aiosqlite)"
    )


def test_depth_recorder_is_lazily_importable_via_getattr() -> None:
    """`backend.recorder.DepthRecorder` debe resolver correctamente al
    acceder al atributo (lazy import PEP 562), sin necesidad de un import
    directo del submódulo."""
    import backend.recorder as recorder_pkg

    depth_recorder_cls = recorder_pkg.DepthRecorder

    from backend.recorder.depth_recorder import DepthRecorder as direct_import

    assert depth_recorder_cls is direct_import


def test_unknown_attribute_on_recorder_package_raises_attribute_error() -> None:
    """Un atributo desconocido en `backend.recorder` debe lanzar
    `AttributeError` (comportamiento normal de módulo) -- NO debe devolver
    `None` ni un valor stale silenciosamente."""
    import backend.recorder as recorder_pkg

    with pytest.raises(AttributeError, match="totally_unknown_attribute"):
        recorder_pkg.totally_unknown_attribute
