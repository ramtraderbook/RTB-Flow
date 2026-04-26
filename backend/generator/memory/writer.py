"""MemoryWriter — escribe entradas validadas al archivo de memoria.

Reglas (memoria Nivel 1):
  1. Append-only. Nunca update, nunca delete.
  2. Solo se llama cuando una iteración pasó fitness gates.
  3. Cada entrada debe tener TODOS los campos requeridos.
  4. El LLM nunca llama a este módulo. Solo el orquestador (iterator).
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

# Path por defecto del archivo de memoria
_DEFAULT_MEMORY_PATH = (
    Path(__file__).resolve().parent / "winning_strategies.yaml"
)


@dataclass
class MemoryEntry:
    """Una entrada de memoria = 1 backtest que pasó fitness gates."""

    # Identidad
    id: str                          # estable: f"{strategy_name}_{run_id}_{iteration}"
    strategy_name: str
    direction: str                   # "LONG" | "SHORT"

    # Patrón
    pattern: str                     # "mono_trigger" | "convergence_2" | "convergence_3+"
    primary_trigger: str             # nombre del indicador principal

    # Geometría de exits
    geometry: dict[str, Any]

    # Validación (datos del backtest)
    validation: dict[str, Any]

    # Metadatos
    validated_at: str                # ISO 8601 UTC
    run_id: str
    full_yaml: str                   # YAML completo para reproducir

    # Optional
    tags: list[str] = field(default_factory=list)


class MemoryWriter:
    """Escritor append-only del archivo de memoria.

    Uso:
        writer = MemoryWriter()
        writer.append(MemoryEntry(...))
    """

    REQUIRED_VALIDATION_KEYS = {
        "period_from", "period_to", "backtest_mode",
        "pf", "win_rate", "total_trades",
    }
    REQUIRED_GEOMETRY_KEYS = {
        "sl_pct", "max_hold_seconds",
    }

    def __init__(self, memory_path: Path | str | None = None) -> None:
        self.memory_path = Path(memory_path) if memory_path else _DEFAULT_MEMORY_PATH
        self.memory_path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, entry: MemoryEntry) -> None:
        """Apenddea la entrada al archivo. Valida campos antes.

        Raises:
            ValueError: si la entrada está incompleta.
        """
        self._validate_entry(entry)

        # Cargar archivo actual (o crear estructura vacía)
        data = self._load_or_init()

        # Append
        entry_dict = asdict(entry)
        data["entries"].append(entry_dict)
        data["last_updated"] = datetime.now(timezone.utc).isoformat()

        # Escribir atómicamente
        self._write_atomic(data)

        logger.info(
            "[MemoryWriter] Appended entry id=%s strategy=%s pf=%.2f",
            entry.id, entry.strategy_name, entry.validation.get("pf", 0.0),
        )

    def _validate_entry(self, entry: MemoryEntry) -> None:
        if not entry.id:
            raise ValueError("MemoryEntry.id requerido")
        if not entry.strategy_name:
            raise ValueError("MemoryEntry.strategy_name requerido")
        if entry.direction not in ("LONG", "SHORT"):
            raise ValueError(f"direction inválido: {entry.direction}")
        if not entry.full_yaml:
            raise ValueError("MemoryEntry.full_yaml requerido (para reproducibilidad)")

        missing_geo = self.REQUIRED_GEOMETRY_KEYS - set(entry.geometry.keys())
        if missing_geo:
            raise ValueError(f"geometry incompleta — faltan: {sorted(missing_geo)}")

        missing_val = self.REQUIRED_VALIDATION_KEYS - set(entry.validation.keys())
        if missing_val:
            raise ValueError(f"validation incompleta — faltan: {sorted(missing_val)}")

        pf = entry.validation.get("pf")
        if pf is None or pf <= 0:
            raise ValueError(f"validation.pf debe ser > 0 (recibido: {pf})")

    def _load_or_init(self) -> dict:
        if not self.memory_path.exists():
            return {"version": 1, "entries": [], "last_updated": None}
        try:
            with open(self.memory_path, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            if not isinstance(data, dict) or "entries" not in data:
                # Archivo corrupto/vacío → reinicializar (no destruimos nada porque no había)
                logger.warning(
                    "[MemoryWriter] %s sin estructura válida — reinicializando",
                    self.memory_path,
                )
                return {"version": 1, "entries": [], "last_updated": None}
            if not isinstance(data["entries"], list):
                data["entries"] = []
            return data
        except Exception as exc:
            logger.error(
                "[MemoryWriter] Error leyendo %s: %s — abortando append por seguridad",
                self.memory_path, exc,
            )
            raise

    def _write_atomic(self, data: dict) -> None:
        """Escribe a archivo temporal y renombra para evitar corrupción parcial."""
        tmp_path = self.memory_path.with_suffix(self.memory_path.suffix + ".tmp")
        with open(tmp_path, "w", encoding="utf-8") as f:
            yaml.safe_dump(
                data, f,
                allow_unicode=True,
                sort_keys=False,
                default_flow_style=False,
            )
        # En Windows os.replace es atómico
        os.replace(tmp_path, self.memory_path)


def derive_pattern(yaml_dict: dict) -> str:
    """Determina el patrón de la estrategia a partir de su YAML."""
    req = yaml_dict.get("required_conditions") or []
    n = len(req) if isinstance(req, list) else 0
    if n == 1:
        return "mono_trigger"
    if n == 2:
        return "convergence_2"
    return "convergence_3+"


def derive_primary_trigger(yaml_dict: dict) -> str:
    """Devuelve el nombre del primer indicador en required_conditions."""
    req = yaml_dict.get("required_conditions") or []
    if isinstance(req, list) and req:
        first = req[0]
        if isinstance(first, dict):
            return first.get("indicator", "unknown")
    return "unknown"


def derive_geometry(yaml_dict: dict) -> dict[str, Any]:
    """Extrae la geometría de exits del YAML para almacenar en memoria."""
    geo: dict[str, Any] = {}
    ec = yaml_dict.get("exit_config") or {}

    # stop_loss: top-level o anidado
    sl = yaml_dict.get("stop_loss") or ec.get("stop_loss") or {}
    if isinstance(sl, dict):
        geo["sl_pct"] = sl.get("value")
        geo["sl_type"] = sl.get("type")

    # take_profit: top-level (RR ratio) o exit_config.tp1_rr
    tp = yaml_dict.get("take_profit")
    if isinstance(tp, dict) and tp.get("type") == "rr_ratio":
        geo["tp_rr"] = tp.get("value")
    elif ec.get("tp1_rr") is not None:
        geo["tp_rr"] = ec.get("tp1_rr")

    geo["tp1_close_pct"] = ec.get("tp1_close_pct", 50)
    geo["max_hold_seconds"] = ec.get("max_hold_seconds", 0)
    trailing = ec.get("trailing") or {}
    geo["trailing_enabled"] = bool(trailing.get("enabled", False))
    geo["context_invalidation"] = bool(ec.get("context_invalidation", True))

    return geo
