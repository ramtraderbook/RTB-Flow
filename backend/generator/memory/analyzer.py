"""MemoryAnalyzer — calcula lecciones agregadas a partir de la memoria histórica.

Memoria Nivel 2: no expone thresholds exactos ni recomienda copiar períodos
puntuales. Todo patrón requiere ``min_samples`` antes de reportarse. La sección
generada se inyecta en el prompt como guía probabilística, NO como receta.

Anti-overfit por diseño:
- min_samples >= 2 para reportar cualquier patrón positivo.
- min_samples >= 3 para reportar fallos negativos.
- No se reportan thresholds exactos de valores de indicadores.
- No se cruzan near-misses con winners para producir "síntesis" numéricas.
- Evidencia clasificada como BAJA / MEDIA / ALTA para que el LLM calibre
  cuánto peso darle.
"""
from __future__ import annotations

import logging
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml

logger = logging.getLogger(__name__)

# ── Constantes de evidencia ───────────────────────────────────────────────────

_MIN_SAMPLES_WINNER = 2   # mínimo de winners para reportar patrón positivo
_MIN_SAMPLES_FAIL = 3     # mínimo de near-misses para reportar patrón negativo
_MIN_SAMPLES_HIGH = 5     # evidencia ALTA: 5+ muestras consistentes

# ── Rutas por defecto ─────────────────────────────────────────────────────────

_DEFAULT_RUNTIME_MEMORY_DIR = Path(__file__).resolve().parents[3] / "data" / "generator_memory"
_DEFAULT_MEMORY_PATH = _DEFAULT_RUNTIME_MEMORY_DIR / "winning_strategies.yaml"
_DEFAULT_NEARMISS_PATH = _DEFAULT_RUNTIME_MEMORY_DIR / "near_misses.yaml"


def _evidence_label(n: int) -> str:
    """Devuelve etiqueta de nivel de evidencia."""
    if n >= _MIN_SAMPLES_HIGH:
        return "ALTA"
    if n >= _MIN_SAMPLES_WINNER:
        return "MEDIA"
    return "BAJA"


class MemoryAnalyzer:
    """Analiza la memoria histórica y genera lecciones agregadas para el prompt.

    Uso:
        analyzer = MemoryAnalyzer()
        lessons = analyzer.compute_lessons()
        text = analyzer.render_for_prompt(lessons)
    """

    def __init__(
        self,
        memory_path: Path | str | None = None,
        nearmiss_path: Path | str | None = None,
    ) -> None:
        self.memory_path = Path(memory_path) if memory_path else _DEFAULT_MEMORY_PATH
        self.nearmiss_path = Path(nearmiss_path) if nearmiss_path else _DEFAULT_NEARMISS_PATH

    # ── Carga de datos ────────────────────────────────────────────────────────

    def _load_entries(self, path: Path) -> list[dict]:
        """Carga entradas desde un archivo YAML de memoria."""
        if not path.exists() or path.stat().st_size == 0:
            return []
        try:
            with open(path, encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            entries = data.get("entries") or []
            return [e for e in entries if isinstance(e, dict)]
        except Exception as exc:
            logger.warning("[MemoryAnalyzer] Error leyendo %s: %s", path, exc)
            return []

    def load_winners(self) -> list[dict]:
        """Carga todas las entradas de winners."""
        return self._load_entries(self.memory_path)

    def load_near_misses(self) -> list[dict]:
        """Carga todas las entradas de near-misses."""
        return self._load_entries(self.nearmiss_path)

    def has_data(self) -> bool:
        """True si hay al menos un archivo de memoria con entradas."""
        return bool(self.load_winners() or self.load_near_misses())

    # ── Análisis principal ────────────────────────────────────────────────────

    def compute_lessons(
        self,
        direction: str | None = None,
        archetype: str | None = None,
        evidence_tiers: bool = False,
    ) -> dict[str, Any]:
        """Calcula todas las lecciones agregadas.

        Args:
            direction:  Filtra por LONG | SHORT | None (sin filtro).
            archetype:  Filtra por arquetipo | None (sin filtro).

        Returns:
            Dict con secciones de lecciones: archetypes, families, triggers,
            exits, near_miss_patterns, fast_vs_precise, disclaimers.
        """
        winners = self.load_winners()
        near_misses = self.load_near_misses()

        # Aplicar filtros si corresponde
        if direction:
            winners = [e for e in winners if e.get("direction") == direction]
            near_misses = [e for e in near_misses if e.get("direction") == direction]
        if archetype:
            # Incluir entradas legacy sin archetype como fallback
            winners = [
                e for e in winners
                if e.get("archetype") is None or e.get("archetype") == archetype
            ]
            near_misses = [
                e for e in near_misses
                if e.get("archetype") is None or e.get("archetype") == archetype
            ]

        if evidence_tiers:
            from backend.generator.memory.reader import result_class
            winners = [e for e in winners if result_class(e) != "CAMPAIGN_EVIDENCE"]
            near_misses = [e for e in near_misses if result_class(e) != "CAMPAIGN_EVIDENCE"]
            replay = []
            for entry in winners:
                if result_class(entry) != 'VALIDATED':
                    continue
                validation = dict(entry.get('validation') or {})
                pf = validation.get('pf')
                if isinstance(pf, bool) or not isinstance(pf, (int, float)) or not math.isfinite(pf):
                    validation['pf'] = 0
                replay.append({**entry, 'validation': validation})
            # Compute frequencies from all evidence, but PF solely from Replay.
            semantic_entries = [{**e, 'validation': {}} for e in winners]
            archetypes = self._analyze_archetypes(semantic_entries)
            for item in archetypes:
                values = [float(e['validation']['pf']) for e in replay
                          if (e.get('archetype') or 'legacy') == item['archetype']
                          and (e.get('validation') or {}).get('pf', 0) > 0]
                item['avg_pf'] = round(sum(values) / len(values), 2) if values else None
            return {
                'evidence_tiers': True, 'winner_count': len(winners), 'nearmiss_count': len(near_misses),
                'archetypes': archetypes, 'families': self._analyze_families(winners),
                'triggers': self._analyze_triggers(winners, near_misses),
                'near_miss_patterns': self._analyze_nearmiss_patterns(near_misses),
                'exits': self._analyze_exits(replay),
                'fast_vs_precise': self._analyze_mode_discrepancy(replay),
            }

        return {
            "winner_count": len(winners),
            "nearmiss_count": len(near_misses),
            "archetypes": self._analyze_archetypes(winners),
            "families": self._analyze_families(winners),
            "triggers": self._analyze_triggers(winners, near_misses),
            "exits": self._analyze_exits(winners),
            "near_miss_patterns": self._analyze_nearmiss_patterns(near_misses),
            "fast_vs_precise": self._analyze_mode_discrepancy(winners),
            "disclaimers": [
                "Basado en historia acumulada — NO optimizar para el período actual.",
                "Lecciones son heurísticas, no garantías de rendimiento futuro.",
            ],
        }

    # ── Sub-análisis ──────────────────────────────────────────────────────────

    def _analyze_archetypes(self, winners: list[dict]) -> list[dict]:
        """Identifica arquetipos con más winners robustos."""
        counts: Counter = Counter()
        pf_by_arch: dict[str, list[float]] = defaultdict(list)

        for e in winners:
            arch = e.get("archetype") or "legacy"
            counts[arch] += 1
            val = e.get("validation") or {}
            pf = val.get("pf")
            if pf and pf > 0:
                pf_by_arch[arch].append(float(pf))

        results = []
        for arch, n in counts.most_common():
            if n < _MIN_SAMPLES_WINNER:
                continue
            pf_list = pf_by_arch.get(arch, [])
            avg_pf = sum(pf_list) / len(pf_list) if pf_list else None
            results.append({
                "archetype": arch,
                "winner_count": n,
                "avg_pf": round(avg_pf, 2) if avg_pf else None,
                "evidence": _evidence_label(n),
            })
        return results

    def _analyze_families(self, winners: list[dict]) -> list[dict]:
        """Identifica familias de indicadores con más winners."""
        # La familia se infiere del primary_trigger usando prefijos conocidos
        family_counts: Counter = Counter()
        for e in winners:
            trigger = str(e.get("primary_trigger") or "")
            family = _infer_family(trigger)
            if family:
                family_counts[family] += 1

        results = []
        for fam, n in family_counts.most_common():
            if n < _MIN_SAMPLES_WINNER:
                continue
            results.append({
                "family": fam,
                "winner_count": n,
                "evidence": _evidence_label(n),
            })
        return results

    def _analyze_triggers(
        self, winners: list[dict], near_misses: list[dict]
    ) -> dict[str, Any]:
        """Identifica triggers ganadores frecuentes y triggers que fallan a menudo."""
        win_counts: Counter = Counter()
        for e in winners:
            trigger = str(e.get("primary_trigger") or "unknown")
            win_counts[trigger] += 1

        fail_counts: Counter = Counter()
        fail_reasons: dict[str, list[str]] = defaultdict(list)
        for e in near_misses:
            trigger = str(e.get("primary_trigger") or "unknown")
            fail_counts[trigger] += 1
            failures = e.get("failures") or []
            if isinstance(failures, list):
                for f in failures:
                    if isinstance(f, str):
                        fail_reasons[trigger].append(f)

        top_winners = [
            {
                "trigger": t,
                "winner_count": n,
                "evidence": _evidence_label(n),
            }
            for t, n in win_counts.most_common(5)
            if n >= _MIN_SAMPLES_WINNER
        ]

        top_failures = []
        for trigger, n in fail_counts.most_common(5):
            if n < _MIN_SAMPLES_FAIL:
                continue
            # Solo reportar si no es también un trigger ganador frecuente
            # (un trigger puede fallar por configuración, no por ser malo)
            win_n = win_counts.get(trigger, 0)
            if win_n >= n:
                continue  # más winners que fallos → no reportar como problemático
            reasons = list(set(fail_reasons.get(trigger, [])))[:3]
            top_failures.append({
                "trigger": trigger,
                "fail_count": n,
                "sample_reasons": reasons,
                "evidence": _evidence_label(n),
            })

        return {"frequent_winners": top_winners, "frequent_failures": top_failures}

    def _analyze_exits(self, winners: list[dict]) -> list[dict]:
        """Identifica configuraciones de salida que sobreviven fees."""
        geo_counts: Counter = Counter()
        pf_by_trailing: dict[str, list[float]] = defaultdict(list)
        tp_rr_list: list[float] = []

        for e in winners:
            val = e.get("validation") or {}
            pf = val.get("pf")
            geo = e.get("geometry") or {}

            trailing = "enabled" if geo.get("trailing_enabled") else "disabled"
            geo_counts[trailing] += 1
            if pf and pf > 0:
                pf_by_trailing[trailing].append(float(pf))

            tp_rr = geo.get("tp_rr")
            if tp_rr and isinstance(tp_rr, (int, float)):
                tp_rr_list.append(float(tp_rr))

        results = []
        for mode, n in geo_counts.most_common():
            if n < _MIN_SAMPLES_WINNER:
                continue
            pf_list = pf_by_trailing.get(mode, [])
            avg_pf = sum(pf_list) / len(pf_list) if pf_list else None
            results.append({
                "trailing": mode,
                "winner_count": n,
                "avg_pf": round(avg_pf, 2) if avg_pf else None,
                "evidence": _evidence_label(n),
            })

        if len(tp_rr_list) >= _MIN_SAMPLES_WINNER:
            avg_rr = sum(tp_rr_list) / len(tp_rr_list)
            results.append({
                "insight": "tp_rr_range",
                "note": f"RR promedio de winners: ~{avg_rr:.1f}x (N={len(tp_rr_list)})",
                "evidence": _evidence_label(len(tp_rr_list)),
            })

        return results

    def _analyze_nearmiss_patterns(self, near_misses: list[dict]) -> list[dict]:
        """Identifica patrones recurrentes de fallos en near-misses."""
        if not near_misses:
            return []

        layer_counts: Counter = Counter()
        failure_counts: Counter = Counter()

        for e in near_misses:
            layer = e.get("rejection_layer") or "unknown"
            layer_counts[layer] += 1
            failures = e.get("failures") or []
            if isinstance(failures, list):
                for f in failures:
                    if isinstance(f, str) and len(f) < 80:
                        failure_counts[f] += 1

        results = []
        for layer, n in layer_counts.most_common(3):
            if n < _MIN_SAMPLES_FAIL:
                continue
            results.append({
                "rejection_layer": layer,
                "count": n,
                "evidence": _evidence_label(n),
            })

        # Top failure reasons (cortas y repetidas)
        for reason, n in failure_counts.most_common(4):
            if n < _MIN_SAMPLES_FAIL:
                continue
            results.append({
                "failure_reason": reason,
                "count": n,
                "evidence": _evidence_label(n),
            })

        return results

    def _analyze_mode_discrepancy(self, winners: list[dict]) -> dict[str, Any]:
        """Analiza discrepancias entre modos fast vs precise/full."""
        by_mode: dict[str, list[dict]] = defaultdict(list)
        for e in winners:
            val = e.get("validation") or {}
            mode = val.get("backtest_mode") or "unknown"
            by_mode[mode].append(e)

        fast_n = len(by_mode.get("fast", []))
        precise_n = len(by_mode.get("precise", []) + by_mode.get("full", []))

        if fast_n < _MIN_SAMPLES_WINNER or precise_n < _MIN_SAMPLES_WINNER:
            return {
                "status": "insuficiente_evidencia",
                "note": f"fast={fast_n} winners, precise/full={precise_n} winners. Se necesitan {_MIN_SAMPLES_WINNER}+ de cada modo para comparar.",
            }

        fast_pf = [
            float((e.get("validation") or {}).get("pf", 0))
            for e in by_mode["fast"] if (e.get("validation") or {}).get("pf", 0) > 0
        ]
        precise_pf = [
            float((e.get("validation") or {}).get("pf", 0))
            for e in by_mode.get("precise", []) + by_mode.get("full", [])
            if (e.get("validation") or {}).get("pf", 0) > 0
        ]

        avg_fast = sum(fast_pf) / len(fast_pf) if fast_pf else 0
        avg_precise = sum(precise_pf) / len(precise_pf) if precise_pf else 0

        return {
            "status": "disponible",
            "fast_winners": fast_n,
            "precise_full_winners": precise_n,
            "avg_pf_fast": round(avg_fast, 2),
            "avg_pf_precise_full": round(avg_precise, 2),
            "note": (
                "PF precise/full mayor que fast — ajustar expectativas al usar modo fast."
                if avg_fast > avg_precise * 1.15
                else "PF similar entre modos — buena señal de consistencia."
                if avg_precise > 0
                else "Datos insuficientes para comparar PF entre modos."
            ),
        }

    # ── Render para prompt ────────────────────────────────────────────────────

    def render_for_prompt(
        self,
        lessons: dict[str, Any],
        max_bullets: int = 12,
    ) -> str:
        """Renderiza las lecciones como sección markdown compacta para el prompt.

        Instruye explícitamente al LLM a usar esto como guía probabilística,
        NO como receta exacta ni como optimización al rango actual.
        """
        if not lessons:
            return ""

        if lessons.get('evidence_tiers'):
            lines = ['## Pistas exploratorias y lecciones semánticas',
                     'Frecuencias y rechazos no son evidencia de edge ni robustez.']
            for item in (lessons.get('archetypes') or [])[:max_bullets]:
                lines.append(f"- Arquetipo `{item['archetype']}`: {item['winner_count']} observaciones")
            for item in (lessons.get('families') or [])[:max_bullets]:
                lines.append(f"- Familia `{item['family']}`: {item['winner_count']} observaciones")
            for item in (lessons.get('triggers') or {}).get('frequent_winners', [])[:max_bullets]:
                lines.append(f"- Trigger `{item['trigger']}`: {item['winner_count']} observaciones")
            for item in (lessons.get('near_miss_patterns') or [])[:max_bullets]:
                label = item.get('failure_reason') or item.get('rejection_layer')
                if any(term in str(label).lower() for term in ('pf', 'profit', 'pnl', 'win_rate', 'sharpe', 'drawdown')):
                    continue
                lines.append(f"- Rechazo `{label}`: {item['count']} observaciones")
            return '\n'.join(lines)

        w_count = lessons.get("winner_count", 0)
        nm_count = lessons.get("nearmiss_count", 0)

        if w_count == 0 and nm_count == 0:
            return ""

        lines = [
            "## Aprendizajes agregados de memoria histórica",
            "",
            f"Basado en {w_count} estrategias validadas y {nm_count} near-misses acumulados.",
            "**Uso**: guía probabilística de qué patrones tienen edge histórico.",
            "**NO copiar**: no optimizar al rango actual, no replicar thresholds exactos.",
            "Tomar como heurística causal, ajustar con criterio propio.",
            "",
        ]

        bullet_count = 0

        # Arquetipos ganadores
        archetypes = lessons.get("archetypes") or []
        if archetypes:
            lines.append("**Arquetipos con más edge validado:**")
            for item in archetypes[:3]:
                if bullet_count >= max_bullets:
                    break
                pf_text = f" (PF prom ~{item['avg_pf']})" if item.get("avg_pf") else ""
                lines.append(
                    f"- `{item['archetype']}`: {item['winner_count']} winners{pf_text}"
                    f" — evidencia {item['evidence']}"
                )
                bullet_count += 1
            lines.append("")

        # Familias de indicadores
        families = lessons.get("families") or []
        if families and bullet_count < max_bullets:
            lines.append("**Familias de indicadores con más presencia en winners:**")
            for item in families[:3]:
                if bullet_count >= max_bullets:
                    break
                lines.append(
                    f"- `{item['family']}`: {item['winner_count']} winners"
                    f" — evidencia {item['evidence']}"
                )
                bullet_count += 1
            lines.append("")

        # Triggers frecuentes ganadores
        triggers = lessons.get("triggers") or {}
        freq_winners = triggers.get("frequent_winners") or []
        if freq_winners and bullet_count < max_bullets:
            lines.append("**Triggers con edge medido (primer required_condition):**")
            for item in freq_winners[:3]:
                if bullet_count >= max_bullets:
                    break
                lines.append(
                    f"- `{item['trigger']}`: {item['winner_count']} winners"
                    f" — evidencia {item['evidence']}"
                )
                bullet_count += 1
            lines.append("")

        # Triggers que fallan frecuentemente
        freq_failures = triggers.get("frequent_failures") or []
        if freq_failures and bullet_count < max_bullets:
            lines.append("**Triggers con fallos recurrentes (evitar como trigger principal):**")
            for item in freq_failures[:3]:
                if bullet_count >= max_bullets:
                    break
                reasons = (
                    f" — razones: {', '.join(item['sample_reasons'][:2])}"
                    if item.get("sample_reasons")
                    else ""
                )
                lines.append(
                    f"- `{item['trigger']}`: {item['fail_count']} near-misses{reasons}"
                    f" — evidencia {item['evidence']}"
                )
                bullet_count += 1
            lines.append("")

        # Exits
        exits = lessons.get("exits") or []
        exit_bullets = [e for e in exits if "trailing" in e]
        exit_insights = [e for e in exits if "insight" in e]
        if (exit_bullets or exit_insights) and bullet_count < max_bullets:
            lines.append("**Configuración de salidas en winners:**")
            for item in exit_bullets[:2]:
                if bullet_count >= max_bullets:
                    break
                pf_text = f" (PF prom ~{item['avg_pf']})" if item.get("avg_pf") else ""
                lines.append(
                    f"- trailing {item['trailing']}: {item['winner_count']} winners{pf_text}"
                    f" — evidencia {item['evidence']}"
                )
                bullet_count += 1
            for item in exit_insights[:1]:
                if bullet_count >= max_bullets:
                    break
                lines.append(f"- {item['note']} — evidencia {item['evidence']}")
                bullet_count += 1
            lines.append("")

        # Near-miss patterns
        nearmiss = lessons.get("near_miss_patterns") or []
        if nearmiss and bullet_count < max_bullets:
            lines.append("**Patrones de rechazo frecuentes en near-misses:**")
            for item in nearmiss[:3]:
                if bullet_count >= max_bullets:
                    break
                if "rejection_layer" in item:
                    lines.append(
                        f"- Capa `{item['rejection_layer']}`: {item['count']} rechazos"
                        f" — evidencia {item['evidence']}"
                    )
                elif "failure_reason" in item:
                    lines.append(
                        f"- \"{item['failure_reason']}\": {item['count']} veces"
                        f" — evidencia {item['evidence']}"
                    )
                bullet_count += 1
            lines.append("")

        # Fast vs precise
        fvp = lessons.get("fast_vs_precise") or {}
        if fvp.get("status") == "disponible" and bullet_count < max_bullets:
            lines.append(f"**Fast vs Precise/Full**: {fvp.get('note', '')}")
            lines.append(
                f"  (fast: {fvp['fast_winners']} winners PF~{fvp['avg_pf_fast']},"
                f" precise/full: {fvp['precise_full_winners']} winners PF~{fvp['avg_pf_precise_full']})"
            )
            lines.append("")

        return "\n".join(lines)


# ── Helpers ───────────────────────────────────────────────────────────────────

_FAMILY_PREFIXES: list[tuple[str, str]] = [
    ("delta_accum", "delta"),
    ("delta", "delta"),
    ("cvd", "cvd"),
    ("absorption", "absorption"),
    ("imbalance", "imbalance"),
    ("trapped", "trapped"),
    ("sweep", "sweep"),
    ("vwap", "vwap"),
    ("vpoc", "volume_profile"),
    ("volume_profile", "volume_profile"),
    ("dom_", "depth"),
    ("wall_", "depth"),
    ("pulling", "depth"),
    ("stacking", "depth"),
    ("oi_", "open_interest"),
    ("net_ls", "net_positions"),
    ("price_", "price_levels"),
    ("volume_", "volume_analysis"),
    ("trades_", "trade_activity"),
]


def _infer_family(trigger: str) -> str | None:
    """Infiere la familia de un trigger por su prefijo."""
    t = trigger.lower()
    for prefix, family in _FAMILY_PREFIXES:
        if t.startswith(prefix):
            return family
    return None
