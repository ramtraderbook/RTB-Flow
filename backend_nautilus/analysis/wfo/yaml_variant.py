"""Temp-YAML writer (Familia B): materializa un variant de estrategia con
params de un trial en un directorio temporal que `strategy_loader` sabe leer.

Stdlib + `pyyaml` unicamente — CERO import de `optuna` (ver spec's Module
Isolation: solo `optimizer.py` puede importar optuna). Determinista: misma
`base_dict` + mismos `params` -> archivo byte-identico.
"""

from __future__ import annotations

import copy
import os
import re

import yaml

_ARRAY_INDEX_RE = re.compile(r"^(\w+)\[(\d+)\]$")


def _set_by_path(d: dict, field_path: str, value) -> None:
    """Muta `d` in-place en la ruta `field_path` (dot-separated, con soporte
    `name[i]` para indices de lista). Maneja rutas como
    `required_conditions[0].value`, `exit_config.trailing.pct`,
    `optional_conditions.min_required`."""
    segments = field_path.split(".")
    node = d
    for segment in segments[:-1]:
        match = _ARRAY_INDEX_RE.match(segment)
        if match:
            name, idx = match.group(1), int(match.group(2))
            node = node[name][idx]
        else:
            node = node[segment]

    last = segments[-1]
    match = _ARRAY_INDEX_RE.match(last)
    if match:
        name, idx = match.group(1), int(match.group(2))
        node[name][idx] = value
    else:
        node[last] = value


def write_variant(
    base_dict: dict,
    params: dict[str, float | int],
    tmp_dir: str,
    strategy_basename: str,
) -> str:
    """Escribe una variante de `base_dict` con `params` aplicados en
    `<tmp_dir>/<strategy_basename>.yaml` (mismo basename que la estrategia
    base, para que `--strategies-dir <tmp_dir>` la resuelva via
    `_find_strategy_file`/`load_strategies`). Retorna el path escrito."""
    mutated = copy.deepcopy(base_dict)
    for field_path, value in params.items():
        _set_by_path(mutated, field_path, value)

    os.makedirs(tmp_dir, exist_ok=True)
    out_path = os.path.join(tmp_dir, f"{strategy_basename}.yaml")
    with open(out_path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(mutated, fh, sort_keys=True)

    return out_path
