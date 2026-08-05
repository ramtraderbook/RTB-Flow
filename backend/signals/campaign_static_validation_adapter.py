"""Composition-root adapter: capa de gobierno de campanas <-> el validador
R01-R08+RA01 EXISTENTE (`backend/signals/semantic_validator.py`).

Por que existe este modulo (design.md D-1 vs. spec `strategy-authoring-frontend`
"STATIC_VALIDATED reuses the existing validator")
--------------------------------------------------------------------------
`backend_nautilus/campaign/` tiene prohibido importar CUALQUIER cosa de
`backend/` -- invariante explicito del docstring de modulo de
`backend_nautilus/campaign/store.py` y de design.md D-1 ("nada existente
importa la capa... el corazon corre identico bajo ambos venvs"). El texto
original de design.md D-1 listaba a `authoring.py` como capaz de importar
`backend/signals/semantic_validator.py` por ser "standalone, stdlib+yaml".
`import backend.signals.semantic_validator` ejecuta PRIMERO
`backend/signals/__init__.py`, que hace `from backend.signals.engine import
SignalEngine`; verificamos empiricamente en este slice que, HOY,
`.venv-nautilus` ya tiene `pandas`/`pyyaml` instalados (transitivos de
`nautilus_trader`) y ese import NO falla por dependencias faltantes -- asi
que la prediccion original de "rompe la importabilidad bajo ese venv" no es
reproducible tal cual hoy. Igual se mantiene la inversion de dependencias
porque la regla de `campaign/` es un invariante ARQUITECTONICO del repo
(D-1), no una apuesta a que la suerte transitiva de dependencias de
`.venv-nautilus` se sostenga para siempre: un recorte futuro de esas
dependencias, o que `backend/signals/engine.py` sume un import
genuinamente backend-only, romperia la capa en silencio si dependiera de
esa casualidad. La instruccion de ejecucion de este slice fue explicita en
exigir la inversion de todos modos, y es la decision mas robusta a largo
plazo.

La resolucion es INVERSION DE DEPENDENCIAS: `campaign/authoring.py` define
un Protocol (`StaticValidatorProtocol`) y un tipo de resultado LOCAL, stdlib
-only (`StaticValidationOutcome`) -- nunca importa nada de `backend/`. Este
modulo es el UNICO punto del repo que importa AMBOS lados (el precedente
inverso ya existe: `backend/api/generator_routes.py` importa
`backend_nautilus/live/robustness_gate.py`) y vive DELIBERADAMENTE fuera de
`backend_nautilus/campaign/` -- es el composition root, corre bajo el
runtime LEGACY (donde `backend/signals/engine.py` si es importable), nunca
bajo `.venv-nautilus`.
"""

from __future__ import annotations

from backend.signals.semantic_validator import validate_strategy_semantics
from backend_nautilus.campaign.authoring import StaticValidationOutcome


def validate_static(yaml_dict: dict, *, catalog_path: str | None = None) -> StaticValidationOutcome:
    """Adaptador `StaticValidatorProtocol` (`campaign/authoring.py`): corre
    el validador semantico R01-R08+RA01 EXISTENTE (sin re-implementarlo ni
    forkearlo) y traduce su `SemanticValidationResult` al tipo local
    `StaticValidationOutcome` que la capa de campanas entiende.

    `catalog_path` se reenvia tal cual a `validate_strategy_semantics` (por
    defecto usa `backend/llm/semantic_catalog.yaml`, ver ese modulo) --
    permite a un caller de test apuntar a un catalogo alternativo sin tocar
    este adaptador.
    """
    result = validate_strategy_semantics(yaml_dict, catalog_path=catalog_path)
    errors = tuple(str(issue) for issue in result.errors)
    return StaticValidationOutcome(is_valid=result.is_valid, errors=errors)
