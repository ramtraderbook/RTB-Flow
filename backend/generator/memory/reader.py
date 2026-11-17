"""MemoryReader — lee entradas validadas para inyectar en prompts del LLM.

Usado por PromptBuilder cuando run_config.use_memory=True.
"""
from __future__ import annotations

import logging
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

import yaml

logger = logging.getLogger(__name__)


def result_class(entry: dict) -> str:
    """Preserve explicit authority; unclassified legacy entries remain unknown."""
    value = entry.get("result_class") or (entry.get("validation") or {}).get("result_class")
    if value == 'VALIDATED':
        ref = (entry.get('validation') or {}).get('replay_receipt_ref')
        return 'VALIDATED' if isinstance(ref, str) and ref.strip() else 'UNKNOWN'
    if value in ("SCREENING", "CAMPAIGN_EVIDENCE"):
        return value
    return "UNKNOWN"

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
        evidence_tier: str | None = None,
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
        if evidence_tier is not None:
            if evidence_tier not in ("EXPLORATION", "REPLAY_CONFIRMED"):
                return []
            allowed = {"SCREENING", "UNKNOWN"} if evidence_tier == "EXPLORATION" else {"VALIDATED"}
            selected = [e for e in entries if isinstance(e, dict) and result_class(e) in allowed
                        and (not direction or e.get("direction") == direction)
                        and (not archetype or e.get("archetype") in (None, archetype))]
            selected.sort(key=lambda e: (str(e.get("strategy_name") or ""), str(e.get("id") or "")))
            if evidence_tier == 'EXPLORATION':
                def date_key(e: dict) -> float:
                    try:
                        date = datetime.fromisoformat(str(e.get('validated_at') or e.get('saved_at') or '').replace('Z', '+00:00'))
                        if date.tzinfo is None:
                            date = date.replace(tzinfo=timezone.utc)
                        return date.timestamp()
                    except (ValueError, OverflowError, OSError):
                        return float('-inf')
                selected.sort(key=date_key, reverse=True)
            if dedupe:
                seen = set()
                unique = []
                for e in selected:
                    key = (str(e.get("primary_trigger", "")), str(e.get("pattern", "")))
                    if key not in seen:
                        seen.add(key)
                        unique.append(e)
                selected = unique
            return selected[:top_n]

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

    def render_for_prompt(self, entries: list[dict], evidence_tier: str | None = None) -> str:
        """Renderiza las entradas como sección markdown lista para inyectar en prompt."""
        if evidence_tier is not None:
            allowed = {"SCREENING", "UNKNOWN"} if evidence_tier == "EXPLORATION" else ({"VALIDATED"} if evidence_tier == "REPLAY_CONFIRMED" else set())
            entries = [e for e in entries if isinstance(e, dict) and result_class(e) in allowed]
            if not entries:
                return ""
            if evidence_tier == "EXPLORATION":
                lines = ["## Pistas exploratorias", "No son evidencia financiera ni edge validado."]
                for e in entries:
                    lines.append(f"- `{e.get('strategy_name', '?')}` [{result_class(e)}]: patrón {e.get('pattern', '?')}, trigger `{e.get('primary_trigger', '?')}`")
                return "\n".join(lines)
            lines = ["## Candidatas de Replay", "Son candidatos de Replay, no evidencia de robustez."]
            for e in entries:
                val = e.get("validation") or {}
                lines.append(f"- `{e.get('strategy_name', '?')}` [VALIDATED]: PF={float(val.get('pf') or 0.0):.2f}")
            return "\n".join(lines)
        if not entries:
            return ""

        def _rc(entry: dict) -> str:
            return (
                entry.get("result_class")
                or (entry.get("validation") or {}).get("result_class")
                or "UNKNOWN"
            )

        # Distinguish the engine that produced each entry's metrics:
        #   SCREENING = Cribado (APPROXIMATE PnL/WR) — never present as validated edge.
        #   UNKNOWN   = legacy entry written before result_class existed; engine
        #               unknown, so neither claim it is approximate NOR validated.
        #   VALIDATED = faithful replay.
        any_screening = any(_rc(e) == "SCREENING" for e in entries)
        any_unknown = any(_rc(e) == "UNKNOWN" for e in entries)

        lines = [
            "## Estrategias que pasaron evaluación en runs anteriores",
            "",
            "Estas estrategias pasaron los fitness gates en backtests previos. ",
            "Considéralas como referencia: podés replicar una o explorar variantes ",
            "(mismo trigger con distinta geometría, mismo patrón con otro indicador de la familia).",
            "",
        ]
        if any_screening:
            lines += [
                "**ATENCIÓN — métricas de SCREENING (Cribado):** las marcadas `[SCREENING]` ",
                "tienen PnL/WR APROXIMADOS (exits al cierre de vela 5m, no tick-by-tick). ",
                "NO son edge validado: son candidatas de screening que deben confirmarse con un ",
                "Replay Nautilus fresco. Usalas como pista de qué triggers/patrones generaron ",
                "señales, NO como prueba de rentabilidad.",
                "",
            ]
        if any_unknown:
            lines += [
                "**Nota:** las marcadas `[UNKNOWN]` son entradas previas a que se registrara el ",
                "motor de evaluación; su fidelidad no está determinada. No asumas que son edge ",
                "validado ni que son aproximadas — usalas solo como referencia de patrón/trigger.",
                "",
            ]
        lines += [
            "**NO copies pasivamente**: el período de evaluación de este run puede ser distinto.",
            "",
        ]
        for i, e in enumerate(entries, 1):
            val = e.get("validation") or {}
            geo = e.get("geometry") or {}
            rc = _rc(e)
            lines.append(f"### #{i}: `{e.get('strategy_name', '?')}` [{rc}]")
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
            metrics_label = {
                "VALIDATED": "Validation",
                "SCREENING": "Screening (Cribado · APROX, no validado)",
            }.get(rc, "Métricas (motor desconocido · fidelidad no determinada)")
            lines.append(
                f"- **{metrics_label}:** PF={float(val.get('pf') or 0.0):.2f} | "
                f"WR={float(val.get('win_rate') or 0.0):.1f}% | "
                f"trades={val.get('total_trades')} | "
                f"period={val.get('period_from')} → {val.get('period_to')} | "
                f"mode={val.get('backtest_mode')}"
            )
            lines.append("")

        return "\n".join(lines)
