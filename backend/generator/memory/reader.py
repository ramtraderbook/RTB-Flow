"""MemoryReader — lee entradas validadas para inyectar en prompts del LLM.

Usado por PromptBuilder cuando run_config.use_memory=True.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

_DEFAULT_RUNTIME_MEMORY_DIR = Path(__file__).resolve().parents[3] / "data" / "generator_memory"
_DEFAULT_MEMORY_PATH = _DEFAULT_RUNTIME_MEMORY_DIR / "winning_strategies.yaml"


class MemoryReader:
    """Lector read-only del archivo de memoria.

    Uso:
        reader = MemoryReader()
        winners = reader.recent_winners(direction="SHORT", top_n=5)
    """

    def __init__(self, memory_path: Path | str | None = None) -> None:
        self.memory_path = Path(memory_path) if memory_path else _DEFAULT_MEMORY_PATH

    def is_available(self) -> bool:
        return self.memory_path.exists() and self.memory_path.stat().st_size > 0

    def all_entries(self) -> list[dict]:
        if not self.is_available():
            return []
        try:
            with open(self.memory_path, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            entries = data.get("entries") or []
            if not isinstance(entries, list):
                return []
            return entries
        except Exception as exc:
            logger.warning("[MemoryReader] Error leyendo %s: %s", self.memory_path, exc)
            return []

    def recent_winners(
        self,
        direction: str | None = None,
        top_n: int = 5,
        min_pf: float = 1.0,
        min_trades: int = 20,
        archetype: str | None = None,
        dedupe: bool = True,
    ) -> list[dict]:
        """Retorna las top-N entradas ordenadas por PF descendente.

        Args:
            direction:  Filtra por LONG | SHORT | None (sin filtro).
            top_n:      Máximo de entradas a retornar.
            min_pf:     Filtra entradas con pf < min_pf.
            min_trades: Filtra entradas con total_trades < min_trades.
            archetype:  Filtra por arquetipo activo cuando la estrategia ganó.
                        None = sin filtro de arquetipo. Las entradas legacy sin
                        campo `archetype` se incluyen como fallback (no rompen
                        memorias antiguas).
            dedupe:     Si True, dedupe por (primary_trigger, pattern) preservando
                        la entrada con mayor PF. Garantiza diversidad en los ejemplos
                        inyectados al prompt — evita 5 winners casi idénticos.
        """
        entries = self.all_entries()

        # Filtrar
        filtered = []
        for e in entries:
            if not isinstance(e, dict):
                continue
            if direction and e.get("direction") != direction:
                continue
            if archetype:
                _e_arch = e.get("archetype")
                # Entradas legacy sin archetype se incluyen como fallback.
                if _e_arch is not None and _e_arch != archetype:
                    continue
            val = e.get("validation") or {}
            if val.get("pf", 0.0) < min_pf:
                continue
            if val.get("total_trades", 0) < min_trades:
                continue
            filtered.append(e)

        # Ordenar por pf descendente
        filtered.sort(key=lambda e: (e.get("validation") or {}).get("pf", 0.0), reverse=True)

        # Dedupe por (primary_trigger, pattern) preservando mayor PF.
        # Como ya está ordenado por PF desc, el primero que vemos por clave es el mejor.
        if dedupe:
            seen: set[tuple[str, str]] = set()
            deduped: list[dict] = []
            for e in filtered:
                key = (str(e.get("primary_trigger", "")), str(e.get("pattern", "")))
                if key in seen:
                    continue
                seen.add(key)
                deduped.append(e)
            filtered = deduped

        return filtered[:top_n]

    def render_for_prompt(self, entries: list[dict]) -> str:
        """Renderiza las entradas como sección markdown lista para inyectar en prompt."""
        if not entries:
            return ""

        lines = [
            "## Estrategias con edge validado en runs anteriores",
            "",
            "Estas estrategias YA pasaron fitness gates en backtests previos. ",
            "Considéralas como referencia. Podés replicar EXACTAMENTE una de ellas, ",
            "o explorar variantes (mismo trigger con distinta geometría, mismo patrón con otro indicador de la misma familia).",
            "",
            "**NO copies pasivamente**: el período de evaluación de este run puede ser distinto. ",
            "Pero estos triggers/patrones tienen edge medido — preferilos sobre triggers sin historia validada.",
            "",
        ]
        for i, e in enumerate(entries, 1):
            val = e.get("validation") or {}
            geo = e.get("geometry") or {}
            lines.append(f"### Winner #{i}: `{e.get('strategy_name', '?')}`")
            lines.append(f"- **Pattern:** {e.get('pattern', '?')}")
            lines.append(f"- **Direction:** {e.get('direction', '?')}")
            lines.append(f"- **Primary trigger:** `{e.get('primary_trigger', '?')}`")
            lines.append(
                f"- **Geometry:** SL={geo.get('sl_pct')}% | "
                f"TP_RR={geo.get('tp_rr')} | "
                f"max_hold={geo.get('max_hold_seconds')}s | "
                f"tp1_close={geo.get('tp1_close_pct')}% | "
                f"trailing={geo.get('trailing_enabled')} | "
                f"ctx_inval={geo.get('context_invalidation')}"
            )
            lines.append(
                f"- **Validation:** PF={val.get('pf'):.2f} | "
                f"WR={val.get('win_rate'):.1f}% | "
                f"trades={val.get('total_trades')} | "
                f"period={val.get('period_from')} → {val.get('period_to')} | "
                f"mode={val.get('backtest_mode')}"
            )
            lines.append("")

        return "\n".join(lines)
