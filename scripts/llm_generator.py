#!/usr/bin/env python3
"""CLI stateless para el generador de estrategias LLM — RTB-Flow v1.0.

Subcomandos:
  start-run  — Crea un LLM run, imprime prompt rico con run_id, catálogo y schema.
  submit     — Toma un YAML (--yaml o stdin), backtestea, evalúa fitness y persiste.
  status     — Muestra el estado de un run por run_id.
  results    — Lista estrategias aprobadas de un run.

Uso típico (workflow LLM):
  # 1. LLM abre un run y recibe el prompt completo:
  python scripts/llm_generator.py start-run \\
      --date-from 2026-01-01 --date-to 2026-03-10 --backtest-mode precise \\
      --modules orderflow general --direction LONG \\
      --min-pf 1.2 --min-trades 20 --min-win-rate 42 \\
      --max-dd 15 --max-stagnation 30

  # Solo el run_id (para scripts):
  RUN_ID=$(python scripts/llm_generator.py start-run ... --quiet)

  # 2. LLM genera una estrategia y la envía:
  python scripts/llm_generator.py submit --run-id $RUN_ID --yaml my_strategy.yaml

  # O desde stdin:
  echo "..." | python scripts/llm_generator.py submit --run-id $RUN_ID

  # 3. Consultar estado:
  python scripts/llm_generator.py status --run-id $RUN_ID

  # 4. Ver resultados:
  python scripts/llm_generator.py results --run-id $RUN_ID

Exit codes:
  0  — OK (en submit: estrategia pasó fitness)
  1  — Error (argumento inválido, DB fallida, YAML malformado, etc.)
  2  — Fitness FAIL (backtest completado pero no pasó los filtros)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import textwrap
import time
from datetime import datetime, timezone
from typing import Any

import yaml

# Forzar UTF-8 en consola Windows — solo cuando se ejecuta como script, no cuando se importa
if __name__ == "__main__" and sys.platform == "win32":
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace", line_buffering=True)
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace", line_buffering=True)

# Añadir raíz del proyecto al path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.backtest.config import BacktestConfig
from backend.backtest.replay import BacktestReplay
from backend.generator.combinator import StrategyCombinator
from backend.generator.fitness import FitnessEvaluator, FitnessFilters
from backend.generator.llm_designer.exit_policy import (
    exit_policy_violations,
    normalize_exit_policy,
)
from backend.generator.llm_designer.indicator_catalog import _MODULE_MODES
from backend.generator.models import LLMRunConfig
from backend.generator.storage import GeneratorStorage
from backend.generator.strategy_intent import STRATEGY_BRIEF_MAX_LENGTH
from backend.storage.database import Database


# ─── Constantes ───────────────────────────────────────────────────────────────

DB_PATH = "rtbflow.db"
RESULTS_DIR = "results/generator"

ALLOWED_TIMEFRAMES = ["5m", "15m", "1h", "4h", "1D"]
ALLOWED_MODULES = ["general", "orderflow", "depth", "technical"]
ALLOWED_SIZING_MODES = ["fixed_usd", "pct_capital", "convergence"]
ALLOWED_POLICY_MODES = ["allow", "deny", "optional"]


# ─── Helpers ──────────────────────────────────────────────────────────────────


def _err(msg: str) -> None:
    """Imprime error en stderr."""
    print(f"ERROR: {msg}", file=sys.stderr)


def _warn(msg: str) -> None:
    """Imprime advertencia en stderr."""
    print(f"WARN: {msg}", file=sys.stderr)


def _calc_period_days(date_from: str, date_to: str) -> int:
    """Calcula duración del período en días."""
    try:
        d0 = datetime.strptime(date_from, "%Y-%m-%d")
        d1 = datetime.strptime(date_to, "%Y-%m-%d")
        return max(1, (d1 - d0).days)
    except ValueError:
        return 69


def _summarize_exit_breakdown(metrics: dict[str, Any], total_trades: int) -> dict[str, Any]:
    """Resume salidas por razón con count y porcentaje."""
    breakdown: dict[str, Any] = {}
    raw = metrics.get("by_exit_reason") or {}
    for reason, info in raw.items():
        if isinstance(info, dict):
            count = int(info.get("count", info.get("trades", 0)) or 0)
        else:
            count = int(info or 0)
        breakdown[reason] = {
            "count": count,
            "pct": round((count / total_trades * 100.0), 2) if total_trades else 0.0,
        }
    return breakdown


def _summarize_trade_distribution(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Construye un resumen compacto de distribución de trades."""
    summary = {
        "long_wins": 0, "long_losses": 0,
        "short_wins": 0, "short_losses": 0,
        "avg_winner": 0.0, "avg_loser": 0.0,
        "best_trade": 0.0, "worst_trade": 0.0,
        "avg_hold_time": 0.0,
    }
    if not trades:
        return summary

    winners: list[float] = []
    losers: list[float] = []
    hold_times: list[float] = []
    pnls: list[float] = []

    for trade in trades:
        pnl = float(trade.get("pnl_net", trade.get("net_pnl", 0.0)) or 0.0)
        direction = str(trade.get("direction", "LONG")).upper()
        duration = float(trade.get("duration_seconds", 0.0) or 0.0)
        hold_times.append(duration)
        pnls.append(pnl)
        if pnl >= 0:
            winners.append(pnl)
            if direction == "SHORT":
                summary["short_wins"] += 1
            else:
                summary["long_wins"] += 1
        else:
            losers.append(pnl)
            if direction == "SHORT":
                summary["short_losses"] += 1
            else:
                summary["long_losses"] += 1

    summary["avg_winner"] = round(sum(winners) / len(winners), 4) if winners else 0.0
    summary["avg_loser"] = round(sum(losers) / len(losers), 4) if losers else 0.0
    summary["best_trade"] = round(max(pnls), 4) if pnls else 0.0
    summary["worst_trade"] = round(min(pnls), 4) if pnls else 0.0
    summary["avg_hold_time"] = round(sum(hold_times) / len(hold_times), 2) if hold_times else 0.0
    return summary


def _summarize_equity_curve(equity_curve: list[dict[str, Any]] | list[float], initial_capital: float) -> dict[str, Any]:
    """Resume curva de equity para persistencia compacta."""
    if not equity_curve:
        return {
            "start": initial_capital,
            "end": initial_capital,
            "peak": initial_capital,
            "valley": initial_capital,
            "peak_trade_num": 0,
            "valley_trade_num": 0,
            "max_dd_usd": 0.0,
            "max_dd_pct": 0.0,
        }

    values: list[float] = []
    for point in equity_curve:
        if isinstance(point, dict):
            values.append(float(point.get("equity", point.get("value", initial_capital)) or initial_capital))
        else:
            values.append(float(point))

    peak = max(values)
    valley = min(values)
    peak_idx = values.index(peak) + 1
    valley_idx = values.index(valley) + 1
    max_dd_usd = max(0.0, peak - valley)
    max_dd_pct = (max_dd_usd / peak * 100.0) if peak else 0.0
    return {
        "start": round(values[0], 4),
        "end": round(values[-1], 4),
        "peak": round(peak, 4),
        "valley": round(valley, 4),
        "peak_trade_num": peak_idx,
        "valley_trade_num": valley_idx,
        "max_dd_usd": round(max_dd_usd, 4),
        "max_dd_pct": round(max_dd_pct, 4),
    }


def _parse_csv(value: str | None, *, default: list[str] | None = None) -> list[str]:
    """Parsea una lista comma-separated ignorando espacios y vacíos."""
    if value is None:
        return list(default or [])
    return [item.strip() for item in value.split(",") if item.strip()]


def _parse_policy_mode(value: str) -> str:
    """Valida modos allow|deny|optional."""
    parsed = value.strip().lower()
    if parsed not in ALLOWED_POLICY_MODES:
        raise argparse.ArgumentTypeError(
            f"valor inválido '{value}' — usa allow, deny u optional"
        )
    return parsed


def _parse_strategy_brief(value: str) -> str:
    """Validate and normalize the operator's natural-language strategy brief."""
    parsed = value.strip()
    if not parsed:
        raise argparse.ArgumentTypeError("strategy brief must contain non-whitespace text")
    if len(parsed) > STRATEGY_BRIEF_MAX_LENGTH:
        raise argparse.ArgumentTypeError(
            f"strategy brief cannot exceed {STRATEGY_BRIEF_MAX_LENGTH} characters"
        )
    return parsed


def _resolve_modules(value: str | None) -> list[str]:
    """Resuelve módulos permitidos soportando alias 'all'."""
    modules = _parse_csv(value, default=["general", "orderflow"])
    if not modules:
        return ["general", "orderflow"]
    if "all" in modules:
        return list(ALLOWED_MODULES)
    invalid = [module for module in modules if module not in ALLOWED_MODULES]
    if invalid:
        raise argparse.ArgumentTypeError(
            f"módulos inválidos: {', '.join(invalid)} — usa general, orderflow, depth, technical o all"
        )
    return modules


def _resolve_timeframes(value: str | None, *, default: list[str]) -> list[str]:
    """Resuelve timeframes comma-separated válidos."""
    timeframes = _parse_csv(value, default=default)
    invalid = [tf for tf in timeframes if tf not in ALLOWED_TIMEFRAMES]
    if invalid:
        raise argparse.ArgumentTypeError(
            f"timeframes inválidos: {', '.join(invalid)} — usa {', '.join(ALLOWED_TIMEFRAMES)}"
        )
    return timeframes


def _expand_family_aliases(families: list[str] | None) -> list[str] | None:
    """Normaliza aliases de familias para el filtro de catálogo."""
    if not families:
        return None
    alias_map = {
        "volume_profile": "vpoc",
        "breakout": "price_levels",
        "imbalance": "dom",
    }
    expanded: list[str] = []
    for family in families:
        normalized = alias_map.get(family, family)
        if normalized not in expanded:
            expanded.append(normalized)
    return expanded


def _get_catalog() -> list[dict[str, Any]]:
    """Retorna el catálogo completo desde StrategyCombinator (fuente única de verdad)."""
    combinator = StrategyCombinator()
    return combinator._catalog


def _filter_catalog(
    catalog: list[dict[str, Any]],
    modules: list[str],
    direction: str,
    backtest_mode: str,
    families: list[str] | None = None,
    excludes: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Filtra el catálogo según módulos, dirección, modo, familias y exclusiones."""
    excludes_set = set(excludes or [])
    families_set = set(families) if families else None
    result = []
    for entry in catalog:
        if entry.get("module") not in modules:
            continue
        avail = entry.get("available_in", [])
        if entry.get("module") == "depth":
            if backtest_mode != "full":
                continue
        elif backtest_mode not in avail:
            continue
        ind_dir = entry.get("direction", "BOTH")
        if ind_dir not in ("BOTH", direction) and direction != "BOTH":
            continue
        if entry.get("name") in excludes_set:
            continue
        if families_set and entry.get("family") not in families_set:
            continue
        result.append(entry)
    return result


def _validate_yaml_structure(yaml_data: dict) -> list[str]:
    """Validaciones estructurales del YAML: campos obligatorios, exit_config, etc.

    Retorna lista de errores fatales.
    """
    errors: list[str] = []

    # Campos obligatorios
    for field in ("name", "direction"):
        if not yaml_data.get(field):
            errors.append(f"Campo obligatorio faltante: '{field}'")

    # Dirección válida
    direction = yaml_data.get("direction", "")
    if direction not in ("LONG", "SHORT", "BOTH"):
        errors.append(f"direction='{direction}' inválido — debe ser LONG, SHORT o BOTH")

    # required_conditions
    req = yaml_data.get("required_conditions") or yaml_data.get("entry_conditions")
    if not req:
        errors.append("'required_conditions' (o 'entry_conditions') faltante o vacío")
    else:
        for i, cond in enumerate(req):
            for f in ("module", "indicator", "operator", "value", "description"):
                if f not in cond:
                    errors.append(f"required_conditions[{i}] falta campo '{f}'")

    # optional_conditions — si existe, verificar estructura
    opt = yaml_data.get("optional_conditions")
    if opt:
        if not isinstance(opt, dict):
            errors.append("'optional_conditions' debe ser un dict")
        else:
            if "min_required" not in opt:
                errors.append("'optional_conditions.min_required' faltante")
            if "conditions" not in opt or not isinstance(opt.get("conditions"), list):
                errors.append("'optional_conditions.conditions' debe ser una lista")

    # stop_loss — si existe
    sl = yaml_data.get("stop_loss")
    if sl:
        if "type" not in sl:
            errors.append("'stop_loss.type' faltante")
        if "value" not in sl:
            errors.append("'stop_loss.value' faltante")

    # exit_config — validaciones estructurales básicas
    ec = yaml_data.get("exit_config")
    if ec:
        if not isinstance(ec, dict):
            errors.append("'exit_config' debe ser un dict")
        else:
            trailing_type = ec.get("trailing_type", "structure")
            if trailing_type not in ("structure", "percentage", "breakeven"):
                errors.append(
                    f"exit_config.trailing_type='{trailing_type}' inválido — "
                    "usa structure | percentage | breakeven"
                )
            tp1_close = ec.get("tp1_close_pct")
            if tp1_close is not None:
                if not isinstance(tp1_close, (int, float)) or not (0 < tp1_close <= 100):
                    errors.append(
                        f"exit_config.tp1_close_pct={tp1_close} inválido — debe ser (0, 100]"
                    )
            max_hold = ec.get("max_hold_seconds")
            if max_hold is not None:
                if not isinstance(max_hold, int) or max_hold < 0:
                    errors.append(
                        f"exit_config.max_hold_seconds={max_hold} inválido — debe ser entero >= 0"
                    )

    # position_size — validación básica
    ps = yaml_data.get("position_size")
    if ps:
        sizing_mode = ps.get("sizing_mode", "convergence")
        if sizing_mode not in ("convergence", "fixed_usd"):
            errors.append(
                f"position_size.sizing_mode='{sizing_mode}' inválido — usa convergence | fixed_usd"
            )

    return errors


def _validate_exit_constraints(yaml_data: dict, run_config: dict) -> list[str]:
    """Valida que el exit_config del YAML respeta los constraints del run.

    Retorna lista de errores fatales (violaciones de constraints definidos en start-run).
    """
    errors: list[str] = []
    ec = yaml_data.get("exit_config") or {}

    # SL types
    sl_types = run_config.get("sl_types")
    if sl_types:
        sl = yaml_data.get("stop_loss", {})
        sl_type = sl.get("type")
        if sl_type and sl_type not in sl_types:
            errors.append(
                f"stop_loss.type='{sl_type}' no permitido — run requiere uno de: {sl_types}"
            )
    # SL range
    sl_range = run_config.get("sl_range")
    if sl_range:
        sl = yaml_data.get("stop_loss", {})
        sl_val = sl.get("value")
        if isinstance(sl_val, (int, float)):
            lo, hi = sl_range
            if not (lo <= sl_val <= hi):
                errors.append(
                    f"stop_loss.value={sl_val} fuera del rango permitido [{lo}, {hi}]"
                )

    # TP types
    tp_types = run_config.get("tp_types")
    if tp_types:
        tp = yaml_data.get("take_profit", {})
        tp_type = tp.get("type")
        if tp_type and tp_type not in tp_types:
            errors.append(
                f"take_profit.type='{tp_type}' no permitido — run requiere uno de: {tp_types}"
            )

    tp1_range = run_config.get("tp1_range")
    if tp1_range:
        tp = yaml_data.get("take_profit", {})
        tp_val = tp.get("value")
        if isinstance(tp_val, (int, float)):
            lo, hi = tp1_range
            if not (lo <= tp_val <= hi):
                errors.append(
                    f"take_profit.value={tp_val} fuera del rango permitido [{lo}, {hi}]"
                )

    tp2 = yaml_data.get("take_profit_2", {})
    tp2_type = tp2.get("type")
    if tp_types and tp2_type and tp2_type not in tp_types:
        errors.append(
            f"take_profit_2.type='{tp2_type}' no permitido — run requiere uno de: {tp_types}"
        )

    tp2_range = run_config.get("tp2_range")
    if tp2_range:
        tp2_val = tp2.get("value")
        if isinstance(tp2_val, (int, float)):
            lo, hi = tp2_range
            if not (lo <= tp2_val <= hi):
                errors.append(
                    f"take_profit_2.value={tp2_val} fuera del rango permitido [{lo}, {hi}]"
                )

    # trailing types
    trailing_types = run_config.get("trailing_types")
    if trailing_types and ec:
        trailing = ec.get("trailing") or {}
        t_type = trailing.get("type") if isinstance(trailing, dict) else ec.get("trailing_type")
        if t_type and t_type not in trailing_types:
            errors.append(
                f"exit_config.trailing_type='{t_type}' no permitido — run requiere uno de: {trailing_types}"
            )

    # max_hold range
    max_hold_range = run_config.get("max_hold_range")
    if max_hold_range and ec:
        max_hold = ec.get("max_hold_seconds")
        if isinstance(max_hold, int):
            lo, hi = max_hold_range
            if not (lo <= max_hold <= hi):
                errors.append(
                    f"exit_config.max_hold_seconds={max_hold} fuera del rango permitido [{lo}, {hi}]"
                )

    # tp1_close range
    tp1_close_range = run_config.get("tp1_close_range")
    if tp1_close_range and ec:
        tp1_close = ec.get("tp1_close_pct")
        if isinstance(tp1_close, (int, float)):
            lo, hi = tp1_close_range
            if not (lo <= tp1_close <= hi):
                errors.append(
                    f"exit_config.tp1_close_pct={tp1_close} fuera del rango permitido [{lo}, {hi}]"
                )

    # context_invalidation / exit_on_exhaustion — política tri-state (allow/optional/
    # deny). Delegado a exit_policy.py (fuente única de verdad, la misma que usa
    # StrategyIterator._enforce_exit_policy en el loop del run). Bug histórico:
    # este bloque leía `ec.get("exit_on_context_invalidation")` — el nombre del
    # campo Python de `ExitConfig` — cuando el YAML crudo usa `context_invalidation`
    # (la key que el LLM/loader realmente lee). `yaml_ctx` daba siempre `None`,
    # así que las dos ramas de abajo nunca disparaban: el validador manual del CLI
    # nunca enforceó nada. `run_config` acá trae los STRINGS de política directos
    # bajo esas mismas keys (`**llm_cfg.exit_constraints` en el caller), que es
    # exactamente el shape que espera `normalize_exit_policy`.
    errors.extend(exit_policy_violations(ec, normalize_exit_policy(run_config)))

    return errors


def _validate_module_operability(yaml_data: dict, backtest_mode: str) -> list[str]:
    """Verifica que todos los módulos usados en yaml_data estén activos en backtest_mode.

    Fuente de verdad: _MODULE_MODES importado de indicator_catalog.
    Retorna lista de errores (vacía si todo OK).
    """
    errors: list[str] = []

    def _check(conditions: list[dict]) -> None:
        for cond in conditions:
            mod = cond.get("module", "")
            if not mod:
                continue
            allowed_modes = _MODULE_MODES.get(mod)
            if allowed_modes is None:
                continue
            if backtest_mode not in allowed_modes:
                errors.append(
                    f"El módulo '{mod}' no está activo en modo backtest "
                    f"'{backtest_mode}' (disponible en: {allowed_modes}). "
                    f"Quitá las condiciones de '{mod}' o cambiá el modo a uno de {allowed_modes}."
                )

    req = yaml_data.get("required_conditions") or yaml_data.get("entry_conditions", [])
    _check(req)
    opt_block = yaml_data.get("optional_conditions")
    if isinstance(opt_block, dict):
        _check(opt_block.get("conditions", []))
    exit_conditions = yaml_data.get("exit_conditions") or []
    _check(exit_conditions)

    return errors


def _apply_position_size_override(yaml_data: dict, run_config: dict) -> dict:
    """Aplica overrides de position_size desde run_config al YAML (siempre).

    El sizing del run siempre tiene precedencia sobre lo que ponga el LLM.
    """
    import copy
    data = copy.deepcopy(yaml_data)

    sizing_mode = run_config.get("sizing_mode")
    if not sizing_mode:
        # Sin sizing_mode en run_config no se altera el YAML
        return data

    ps = data.setdefault("position_size", {})

    if sizing_mode == "fixed_usd":
        ps["sizing_mode"] = "fixed_usd"
        fixed = run_config.get("fixed_usd_amount")
        if fixed is not None:
            ps["fixed_usd_amount"] = fixed
    else:
        # pct_capital se representa internamente como convergence plana
        ps["sizing_mode"] = "convergence"
        base_pct = run_config.get("base_pct")
        per_extra = run_config.get("per_extra_optional")
        max_pct = run_config.get("max_pct")
        if base_pct is not None:
            ps["base_pct"] = base_pct
        if per_extra is not None:
            ps["per_extra_optional"] = per_extra
        if max_pct is not None:
            ps["max_pct"] = max_pct

    return data


# ─── Subcomando: start-run ────────────────────────────────────────────────────


def build_start_run_parser(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    """Registra el subcomando start-run."""
    p = sub.add_parser(
        "start-run",
        help="Crea un nuevo LLM run y retorna el prompt completo (o solo run_id con --quiet)",
        description="""
Crea un run en la DB con la configuración dada, imprime el run_id y un prompt rico
con el catálogo filtrado, YAML schema y submit command para que el LLM pueda generar
estrategias correctamente.
        """,
    )

    # Backtest
    p.add_argument(
        "--strategy-brief",
        required=True,
        type=_parse_strategy_brief,
        help=f"Natural-language strategy objective (1-{STRATEGY_BRIEF_MAX_LENGTH} characters)",
    )
    p.add_argument("--date-from", required=True, help="Inicio del backtest YYYY-MM-DD")
    p.add_argument("--date-to", required=True, help="Fin del backtest YYYY-MM-DD")
    p.add_argument(
        "--backtest-mode", default="fast", choices=["fast", "precise", "full"],
        help="Modo de datos del backtest. Default: fast"
    )
    p.add_argument("--initial-capital", type=float, default=10000.0, help="Capital inicial USD. Default: 10000")
    p.add_argument("--leverage", type=int, default=10, help="Apalancamiento. Default: 10")
    p.add_argument("--max-iterations", type=int, default=25,
                   help="Máximo de iteraciones. Default: 25")

    # Dirección y timeframes
    p.add_argument(
        "--direction", default="BOTH", choices=["LONG", "SHORT", "BOTH"],
        help="Dirección de estrategias. Default: BOTH"
    )
    p.add_argument(
        "--timeframes", default="5m,15m,1h",
        help="Timeframes trigger comma-separated. Default: 5m,15m,1h"
    )
    p.add_argument(
        "--context-timeframes", default="4h,1D",
        help="Timeframes contextuales comma-separated. Default: 4h,1D"
    )

    # Filtros de fitness
    p.add_argument("--min-pf", type=float, default=1.0, help="Profit Factor mínimo. Default: 1.0")
    p.add_argument("--max-dd", type=float, default=20.0, help="Drawdown máx %%. Default: 20.0")
    p.add_argument("--min-trades", type=int, default=100, help="Trades mínimos. Default: 100")
    p.add_argument("--min-win-rate", type=float, default=0.0, help="Win rate mínimo %%. Default: 0.0")
    p.add_argument("--max-consec-loss", type=int, default=20, help="Pérdidas consecutivas máx. Default: 20")
    p.add_argument("--min-avg-pnl", type=float, default=0.0, help="PnL promedio mínimo USDT. Default: 0")
    p.add_argument("--max-stagnation", type=float, default=40.0, help="Estancamiento máx %%. Default: 40")

    # Catálogo / filtros
    p.add_argument(
        "--modules", default="general,orderflow",
        help="Módulos permitidos comma-separated: general,orderflow,depth,all. Default: general,orderflow"
    )
    p.add_argument(
        "--families", default=None,
        help="Familias de indicadores comma-separated. Default: todas las familias del módulo seleccionado"
    )
    p.add_argument(
        "--exclude", default="",
        help="Excluir familias específicas comma-separated (ej: sweep,trapped)"
    )

    # Position sizing override
    p.add_argument(
        "--sizing-mode", default="fixed_usd", choices=ALLOWED_SIZING_MODES,
        help="Modo de sizing fijo del run. Default: fixed_usd"
    )
    p.add_argument("--fixed-usd", type=float, default=None,
                   help="Monto fijo por operación si sizing-mode=fixed_usd. Default: 100")
    p.add_argument("--position-pct", type=float, default=None,
                   help="%% del capital actual por trade si sizing-mode=pct_capital. Default: 5")
    p.add_argument("--base-pct", type=float, default=None,
                   help="Base %% del capital actual si sizing-mode=convergence. Default: 3")
    p.add_argument("--per-extra", type=float, default=None,
                   help="%% adicional por opcional extra si sizing-mode=convergence. Default: 1")
    p.add_argument("--max-pct", type=float, default=None,
                   help="Tope %% máximo si sizing-mode=convergence. Default: 8")

    # Exit constraints (opcionales — delimitan el espacio de búsqueda para el LLM)
    p.add_argument("--sl-types", default="fixed_pct",
                   help="Tipos de SL permitidos comma-separated. Default: fixed_pct")
    p.add_argument("--sl-range", nargs=2, type=float, default=[0.3, 1.5], metavar=("MIN", "MAX"),
                   help="Rango de SL en %% . Default: 0.3 1.5")
    p.add_argument("--tp-types", default="rr_ratio",
                   help="Tipos de TP permitidos comma-separated. Default: rr_ratio")
    p.add_argument("--tp1-range", nargs=2, type=float, default=[2.0, 3.5], metavar=("MIN", "MAX"),
                   help="Rango de TP1 (RR ratio). Default: 2.0 3.5 — mínimo 2.0 por costos 0.13%% RT")
    p.add_argument("--tp2-range", nargs=2, type=float, default=[3.0, 5.0], metavar=("MIN", "MAX"),
                   help="Rango de TP2 (RR ratio). Default: 3.0 5.0")
    p.add_argument("--trailing-types", default="breakeven",
                   help="Tipos de trailing permitidos comma-separated. Default: breakeven (structure cobra fees y destruye edge en scalping)")
    p.add_argument("--max-hold-range", nargs=2, type=int, default=[7200, 28800], metavar=("MIN_S", "MAX_S"),
                   help="Rango de max_hold_seconds. Default: 7200 28800 (2h–8h) — 1800 causa timeouts masivos en scalping")
    p.add_argument("--tp1-close-range", nargs=2, type=float, default=[100.0, 100.0], metavar=("MIN", "MAX"),
                   help="Rango de tp1_close_pct. Default: 100 100 — parciales destruyen edge en scalping (PF 1.20→0.44)")
    p.add_argument("--exit-on-exhaustion", type=_parse_policy_mode, default="deny",
                   help="allow | deny | optional. Default: deny (simplifica runs de scalping)")
    p.add_argument("--context-invalidation", type=_parse_policy_mode, default="deny",
                   help="allow | deny | optional. Default: deny para scalping/intraday (5m/15m/1h) — el trigger define la tesis")

    # Metadata
    p.add_argument("--label", default="", help="Etiqueta libre para identificar el run")
    p.add_argument("--db", default=DB_PATH, help=f"Ruta a la DB SQLite. Default: {DB_PATH}")
    p.add_argument("--quiet", "-q", action="store_true",
                   help="Solo imprimir run_id (sin prompt completo)")


async def cmd_start_run(args: argparse.Namespace) -> int:
    """Ejecuta start-run: crea el run en la DB e imprime el prompt completo."""
    run_id = f"llm_{int(time.time())}"

    modules = _resolve_modules(args.modules)
    trigger_timeframes = _resolve_timeframes(args.timeframes, default=["5m", "15m", "1h"])
    context_timeframes = _resolve_timeframes(args.context_timeframes, default=["4h", "1D"])
    families = _expand_family_aliases(_parse_csv(args.families))
    excludes = _expand_family_aliases(_parse_csv(args.exclude)) or []

    if args.sizing_mode == "fixed_usd":
        base_pct = None
        per_extra = None
        max_pct = None
        fixed_usd_amount = args.fixed_usd if args.fixed_usd is not None else 100.0
    elif args.sizing_mode == "pct_capital":
        pct = args.position_pct if args.position_pct is not None else 5.0
        base_pct = pct
        per_extra = 0.0
        max_pct = pct
        fixed_usd_amount = None
    else:
        base_pct = args.base_pct if args.base_pct is not None else 3.0
        per_extra = args.per_extra if args.per_extra is not None else 1.0
        max_pct = args.max_pct if args.max_pct is not None else 8.0
        fixed_usd_amount = None

    # ── Construir catálogo filtrado (siempre, para snapshot) ──────────────────
    catalog = _get_catalog()
    filtered = _filter_catalog(
        catalog,
        modules=modules,
        direction=args.direction,
        backtest_mode=args.backtest_mode,
        families=families,
        excludes=excludes,
    )
    required_entries = [e for e in filtered if e.get("role") == "required"]
    optional_entries = [e for e in filtered if e.get("role") == "optional"]

    catalog_snapshot: dict[str, Any] = {
        "modules": modules,
        "families_included": families or [],
        "families_excluded": excludes,
        "required_indicators": required_entries,
        "optional_indicators": optional_entries,
    }

    sizing_params: dict[str, Any]
    if args.sizing_mode == "fixed_usd":
        sizing_params = {"fixed_usd": fixed_usd_amount}
    elif args.sizing_mode == "pct_capital":
        sizing_params = {"position_pct": base_pct, "base_pct": base_pct, "per_extra": 0.0, "max_pct": max_pct}
    else:
        sizing_params = {"base_pct": base_pct, "per_extra": per_extra, "max_pct": max_pct}

    exit_constraints = {
        "sl_types": _parse_csv(args.sl_types, default=["fixed_pct"]),
        "sl_range": list(args.sl_range),
        "tp_types": _parse_csv(args.tp_types, default=["rr_ratio"]),
        "tp1_range": list(args.tp1_range),
        "tp2_range": list(args.tp2_range),
        "trailing_types": _parse_csv(args.trailing_types, default=["structure", "breakeven"]),
        "max_hold_range": list(args.max_hold_range),
        "tp1_close_range": list(args.tp1_close_range),
        "exit_on_exhaustion": args.exit_on_exhaustion,
        "context_invalidation": args.context_invalidation,
    }

    fitness_targets = {
        "min_pf": args.min_pf,
        "max_dd": args.max_dd,
        "max_stagnation": args.max_stagnation,
        "min_trades": args.min_trades,
        "max_consec_loss": args.max_consec_loss,
        "min_win_rate": args.min_win_rate,
        "min_avg_pnl": args.min_avg_pnl,
    }

    indicator_filters = {
        "modules": modules,
        "families": families,
        "exclude": excludes,
    }

    # ── Construir LLMRunConfig ────────────────────────────────────────────────
    run_config = LLMRunConfig(
        run_id=run_id,
        strategy_brief=args.strategy_brief,
        date_from=args.date_from,
        date_to=args.date_to,
        backtest_mode=args.backtest_mode,
        initial_capital=args.initial_capital,
        leverage=args.leverage,
        max_iterations=args.max_iterations,
        direction=args.direction,
        trigger_timeframes=trigger_timeframes,
        context_timeframes=context_timeframes,
        sizing_mode=args.sizing_mode,
        sizing_params=sizing_params,
        exit_constraints=exit_constraints,
        fitness_targets=fitness_targets,
        indicator_filters=indicator_filters,
        label=args.label,
        catalog_snapshot=catalog_snapshot,
        created_at=datetime.now(timezone.utc).isoformat(),
        updated_at=datetime.now(timezone.utc).isoformat(),
    )

    # Validar
    errors = run_config.validate()
    if errors:
        for e in errors:
            _err(e)
        return 1

    # ── Persistir en DB ───────────────────────────────────────────────────────
    db = Database(args.db)
    try:
        await db.connect()
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(run_config)
    except Exception as exc:
        _err(f"No se pudo crear el run en la DB: {exc}")
        return 1
    finally:
        await db.close()

    if args.quiet:
        print(run_id)
        return 0

    # ── Imprimir prompt rico ───────────────────────────────────────────────────
    W = 70
    print(f"\n{'='*W}")
    print(f"  RTB-Flow v1.0 — LLM Strategy Generator")
    print(f"{'='*W}")
    print(f"  run_id         : {run_id}")
    print(f"  período        : {args.date_from} -> {args.date_to}")
    print(f"  backtest_mode  : {args.backtest_mode}")
    print(f"  dirección      : {args.direction}")
    print(f"  timeframes     : {', '.join(trigger_timeframes)}")
    if context_timeframes:
        print(f"  ctx timeframes : {', '.join(context_timeframes)}")
    print(f"  capital        : ${args.initial_capital:,.2f}  leverage: {args.leverage}x")
    print(f"  max_iterations : {args.max_iterations}")
    print(f"  módulos        : {', '.join(modules)}")
    if families:
        print(f"  familias       : {', '.join(families)}")
    if excludes:
        print(f"  excluidos      : {', '.join(excludes)}")

    # ── Natural-language strategy objective ──────────────────────────────────
    print(f"\n{'─'*W}")
    print("  STRATEGY BRIEF (authoritative operator input)")
    print(f"{'─'*W}")
    print(args.strategy_brief)

    # ── Sizing ────────────────────────────────────────────────────────────────
    print(f"\n{'─'*W}")
    print(f"  POSITION SIZING (override — se aplica en cada submit)")
    print(f"{'─'*W}")
    if args.sizing_mode == "fixed_usd":
        print(f"  sizing_mode    : fixed_usd")
        print(f"  fixed_usd      : ${fixed_usd_amount or 100.0:.2f}")
    elif args.sizing_mode == "pct_capital":
        print(f"  sizing_mode    : pct_capital")
        print(f"  position_pct   : {base_pct or 5.0}%")
    elif args.sizing_mode == "convergence":
        print(f"  sizing_mode    : convergence")
        print(f"  base_pct       : {base_pct or 1.0}%")
        print(f"  per_extra      : {per_extra or 1.0}%")
        print(f"  max_pct        : {max_pct or 8.0}%")
    else:
        print(f"  sizing_mode    : (sin override — el LLM define en YAML)")

    # ── Fitness targets ────────────────────────────────────────────────────────
    print(f"\n{'─'*W}")
    print(f"  FITNESS TARGETS (tu estrategia debe superar estos)")
    print(f"{'─'*W}")
    print(f"  min_profit_factor  : >= {args.min_pf}")
    print(f"  min_win_rate       : >= {args.min_win_rate}%")
    print(f"  min_trades         : >= {args.min_trades}")
    print(f"  max_drawdown       : <= {args.max_dd}%")
    print(f"  max_stagnation     : <= {args.max_stagnation}%")
    print(f"  max_consec_losses  : <= {args.max_consec_loss}")
    print(f"  min_avg_pnl        : >= ${args.min_avg_pnl:.2f}")

    # ── Exit constraints ───────────────────────────────────────────────────────
    has_exit_constraints = any([
        args.sl_types, args.sl_range, args.tp_types, args.tp1_range, args.tp2_range,
        args.trailing_types, args.max_hold_range, args.tp1_close_range,
        args.exit_on_exhaustion is not None, args.context_invalidation is not None,
    ])
    if has_exit_constraints:
        print(f"\n{'─'*W}")
        print(f"  EXIT CONSTRAINTS (tu YAML debe respetar estos — validación fatal)")
        print(f"{'─'*W}")
        if args.sl_types:
            print(f"  sl_types           : {args.sl_types}")
        if args.sl_range:
            print(f"  sl_range           : [{args.sl_range[0]}, {args.sl_range[1]}]")
        if args.tp_types:
            print(f"  tp_types           : {args.tp_types}")
        if args.tp1_range:
            print(f"  tp1_range          : [{args.tp1_range[0]}, {args.tp1_range[1]}]")
        if args.tp2_range:
            print(f"  tp2_range          : [{args.tp2_range[0]}, {args.tp2_range[1]}]")
        if args.trailing_types:
            print(f"  trailing_types     : {args.trailing_types}")
        if args.max_hold_range:
            print(f"  max_hold_seconds   : [{args.max_hold_range[0]}, {args.max_hold_range[1]}]")
        if args.tp1_close_range:
            print(f"  tp1_close_pct      : [{args.tp1_close_range[0]}, {args.tp1_close_range[1]}]")
        if args.exit_on_exhaustion is not None:
            print(f"  exit_on_exhaustion : {args.exit_on_exhaustion}")
        if args.context_invalidation is not None:
            print(f"  context_invalidation: {args.context_invalidation}")

    # ── Catálogo filtrado ──────────────────────────────────────────────────────
    print(f"\n{'─'*W}")
    print(f"  CATÁLOGO FILTRADO ({len(filtered)} indicadores disponibles)")
    print(f"  {len(required_entries)} required / {len(optional_entries)} optional")
    print(f"{'─'*W}")

    if required_entries:
        print(f"\n  [REQUIRED] — Indicadores core (usa al menos 1 como required_condition):")
        # Agrupar por módulo
        for mod in ["orderflow", "depth", "general"]:
            req_mod = [e for e in required_entries if e.get("module") == mod]
            if not req_mod:
                continue
            print(f"\n    [{mod.upper()}]")
            for e in req_mod:
                tfs = e.get("timeframes", [None])
                tf_str = ", ".join(str(t) for t in tfs) if tfs != [None] else "realtime"
                avail = "/".join(e.get("available_in", []))
                fam = e.get("family", "?")
                dir_e = e.get("direction", "BOTH")
                desc = e.get("description_template", "")
                print(
                    f"      {e['name']:<45}  tf={tf_str:<12}  "
                    f"dir={dir_e:<5}  fam={fam:<20}  [{avail}]"
                )
                if desc:
                    print(f"        -> {desc}")

    if optional_entries:
        # Mostrar solo primeros 40 para no saturar el prompt
        shown = optional_entries[:40]
        print(f"\n  [OPTIONAL] — Indicadores de soporte (N de M):")
        for mod in ["orderflow", "depth", "general"]:
            opt_mod = [e for e in shown if e.get("module") == mod]
            if not opt_mod:
                continue
            print(f"\n    [{mod.upper()}]")
            for e in opt_mod:
                tfs = e.get("timeframes", [None])
                tf_str = ", ".join(str(t) for t in tfs) if tfs != [None] else "realtime"
                fam = e.get("family", "?")
                dir_e = e.get("direction", "BOTH")
                print(
                    f"      {e['name']:<45}  tf={tf_str:<12}  "
                    f"dir={dir_e:<5}  fam={fam}"
                )
        if len(optional_entries) > 40:
            print(f"\n    ... y {len(optional_entries) - 40} indicadores optional más (total={len(optional_entries)})")

    # ── YAML Schema ────────────────────────────────────────────────────────────
    print(f"\n{'─'*W}")
    print(f"  YAML SCHEMA — Estructura requerida")
    print(f"{'─'*W}")

    # Construir ejemplo de position_size
    if args.sizing_mode == "fixed_usd":
        ps_example = f"""position_size:
  sizing_mode: fixed_usd
  fixed_usd_amount: {fixed_usd_amount or 100.0}"""
    elif args.sizing_mode == "pct_capital":
        ps_example = f"""position_size:
  sizing_mode: convergence
  base_pct: {base_pct or 5.0}
  per_extra_optional: 0.0
  max_pct: {max_pct or base_pct or 5.0}"""
    elif args.sizing_mode == "convergence":
        ps_example = f"""position_size:
  sizing_mode: convergence
  base_pct: {base_pct or 1.0}
  per_extra_optional: {per_extra or 1.0}
  max_pct: {max_pct or 8.0}"""
    else:
        ps_example = """position_size:
  sizing_mode: convergence  # o fixed_usd
  base_pct: 1.0
  per_extra_optional: 0.25
  max_pct: 2.5"""

    # Construir ejemplo de exit_config según constraints
    trailing_types_list = _parse_csv(args.trailing_types, default=["structure", "breakeven"])
    sl_types_list = _parse_csv(args.sl_types, default=["fixed_pct"])
    tp_types_list = _parse_csv(args.tp_types, default=["rr_ratio"])
    trailing_type_ex = trailing_types_list[0]
    max_hold_ex = args.max_hold_range[0] if args.max_hold_range else 1800
    tp1_close_ex = args.tp1_close_range[0] if args.tp1_close_range else 50
    eoe_ex = str(args.exit_on_exhaustion).lower() if args.exit_on_exhaustion is not None else "false"
    ctx_inv_ex = str(args.context_invalidation).lower() if args.context_invalidation is not None else "true"
    sl_type_ex = sl_types_list[0]
    sl_val_ex = args.sl_range[0] if args.sl_range else 0.5
    tp_type_ex = tp_types_list[0]
    tp1_val_ex = args.tp1_range[0] if args.tp1_range else 1.5
    tp2_val_ex = args.tp2_range[0] if args.tp2_range else 2.5

    print(f"""
name: mi_estrategia_v1
version: "1.0"
direction: {args.direction if args.direction != "BOTH" else "LONG"}  # LONG | SHORT
enabled: true
primary_timeframe: 5m

required_conditions:
  - module: orderflow           # módulo del indicador
    indicator: delta_current    # nombre exacto del catálogo
    timeframe: 5m               # omitir si tf=realtime
    operator: ">"
    value: 100
    description: "delta positivo en barra activa"

optional_conditions:
  min_required: 1               # cuántos de los opcionales deben cumplirse
  conditions:
    - module: general
      indicator: price_above_vwap_session
      operator: "=="
      value: true
      description: "precio sobre vwap"

stop_loss:
  type: {sl_type_ex}
  value: {sl_val_ex}

take_profit:
  type: {tp_type_ex}
  value: {tp1_val_ex}

take_profit_2:
  type: {tp_type_ex}
  value: {tp2_val_ex}

{ps_example}

exit_config:
  trailing:
    enabled: true
    type: {trailing_type_ex}
    activation_rr: 1.0
  tp1_close_pct: {tp1_close_ex}
  max_hold_seconds: {max_hold_ex}
  exit_on_context_invalidation: {ctx_inv_ex}
  exit_on_exhaustion: {eoe_ex}

tags: ["scalping", "orderflow"]
""")

    # ── Notas ──────────────────────────────────────────────────────────────────
    print(f"{'─'*W}")
    print(f"  NOTAS IMPORTANTES")
    print(f"{'─'*W}")
    print(f"  • Usa SOLO indicadores del catálogo filtrado de arriba")
    print(f"  • position_size es OVERRIDE — el run lo define y no puedes cambiarlo")
    print(f"  • Operadores válidos: ==, !=, >, >=, <, <=")
    print(f"  • Para indicadores realtime (tf=None) NO incluyas el campo timeframe")
    print(f"  • Para indicadores con timeframe específico (ej: 5m) inclúyelo siempre")
    if args.backtest_mode == "fast":
        print(f"  • Modo 'fast': sin depth, sin absorción en tape, sin sweeps")
    elif args.backtest_mode == "precise":
        print(f"  • Modo 'precise': aggTrades disponibles, sin depth (módulo 3.2)")
    else:
        print(f"  • Modo 'full': todos los módulos disponibles incluido depth")
    print(f"  • Estrategia PASS = superar TODOS los fitness targets de arriba")
    print(f"  • Aprendizaje sugerido: analiza los filter_failures de cada submit")

    # ── Submit command ─────────────────────────────────────────────────────────
    print(f"\n{'─'*W}")
    print(f"  SUBMIT COMMAND")
    print(f"{'─'*W}")
    print(f"  # Desde archivo:")
    print(f"  python scripts/llm_generator.py submit --run-id {run_id} --yaml <file.yaml>")
    print(f"")
    print(f"  # Desde stdin:")
    print(f"  cat strategy.yaml | python scripts/llm_generator.py submit --run-id {run_id}")
    print(f"")
    print(f"  # Con número de iteración explícito:")
    print(f"  python scripts/llm_generator.py submit --run-id {run_id} --yaml <file.yaml> --iteration 1")
    print(f"")
    print(f"  # Ver estado:")
    print(f"  python scripts/llm_generator.py status --run-id {run_id}")
    print(f"")
    print(f"  # Ver resultados aprobados:")
    print(f"  python scripts/llm_generator.py results --run-id {run_id}")
    print(f"{'='*W}\n")

    return 0


# ─── Subcomando: submit ───────────────────────────────────────────────────────


def build_submit_parser(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    """Registra el subcomando submit."""
    p = sub.add_parser(
        "submit",
        help="Envía un YAML, lo backtestea y evalúa fitness",
        description="""
Toma un YAML de estrategia (desde --yaml o stdin), valida su estructura,
lo backtestea con la configuración del run, evalúa fitness y persiste el resultado.

Exit codes:
  0  — Backtest OK + fitness PASS
  1  — Error (YAML inválido, DB inalcanzable, fallo de backtest)
  2  — Backtest OK pero fitness FAIL
        """,
    )
    p.add_argument("--run-id", required=True, help="run_id obtenido de start-run")
    p.add_argument("--yaml", default=None, help="Ruta al YAML. Si se omite, lee de stdin")
    p.add_argument("--iteration", type=int, default=None,
                   help="Número de iteración (si se omite, se auto-incrementa)")
    p.add_argument("--skip-catalog-check", action="store_true",
                   help="Relaja el filtro de modo/familia/dirección (valida existencia "
                        "contra el catálogo COMPLETO). NO desactiva la validación de "
                        "nombres: un indicador inventado sigue siendo rechazado.")
    p.add_argument("--db", default=DB_PATH, help=f"Ruta a la DB SQLite. Default: {DB_PATH}")
    p.add_argument("--data-dir", default="data", help="Directorio de datos históricos. Default: data")
    p.add_argument("--output-dir", default="results", help="Directorio de reportes. Default: results")
    p.add_argument("--quiet", "-q", action="store_true", help="Silenciar logs de progreso")
    p.add_argument("--save-yaml", action="store_true",
                   help=f"Guardar YAML aprobado en {RESULTS_DIR}/<run_id>/ (solo si pasa fitness)")


async def cmd_submit(args: argparse.Namespace) -> int:
    """Ejecuta submit: valida, backtestea, evalúa y persiste."""
    import logging
    level = logging.WARNING if args.quiet else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    # 1. Leer YAML
    if args.yaml:
        if not os.path.isfile(args.yaml):
            _err(f"Archivo YAML no encontrado: {args.yaml}")
            return 1
        with open(args.yaml, encoding="utf-8") as f:
            raw_yaml = f.read()
    else:
        raw_yaml = sys.stdin.read()

    if not raw_yaml.strip():
        _err("YAML vacío — nada que procesar")
        return 1

    # 2. Parsear YAML
    try:
        yaml_data: dict = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        _err(f"YAML inválido: {exc}")
        return 1

    if not isinstance(yaml_data, dict):
        _err("El YAML debe ser un documento YAML de tipo dict/mapping")
        return 1

    # 2b. Guardrails (antes NO validaba nada y corría el motor LEGACY sin avisar):
    #  - Aviso fuerte: 'submit' usa BacktestReplay (motor Legacy RETIRADO). Sus
    #    resultados NO son canónicos ni fieles a Cribado/paper/real y NO deben
    #    usarse para promover estrategias — usar la API /run-manual o
    #    scripts/run_backtest_nautilus.py para screening real.
    #  - Gate de indicadores no soportados por Cribado: HARD (aborta).
    #  - Reglas semánticas R01-R08: se SURFACEAN (no bloquean — mismo criterio
    #    que el path manual: es una herramienta de dev).
    _err(
        "AVISO: 'submit' corre el motor LEGACY (BacktestReplay), RETIRADO para "
        "estrategias nuevas. Resultados NO canónicos (no fieles a Cribado/paper/"
        "real) — NO promover en base a esto. Usá la API /run-manual o "
        "scripts/run_backtest_nautilus.py para screening real."
    )
    try:
        from backend.generator.nautilus_indicator_gate import (
            find_unsupported_nautilus_indicators,
        )
        _unsupported = find_unsupported_nautilus_indicators(raw_yaml)
        if _unsupported:
            _err(
                "Indicadores no soportados por Nautilus Cribado: "
                f"{_unsupported}. Abortado (no se backtestea una estrategia muerta)."
            )
            return 1
    except Exception as _gate_exc:
        # FAIL-CLOSED: el gate es duro. Si no se puede evaluar (import/parse falla),
        # abortar en vez de degradarlo silenciosamente a no-op.
        _err(f"No se pudo correr el gate de indicadores Cribado: {_gate_exc}. Abortado.")
        return 1
    try:
        from backend.signals.semantic_validator import validate_strategy_semantics
        _sem = validate_strategy_semantics(yaml_data)
        _sem_errors = [
            i for i in _sem.issues
            if (getattr(i.severity, "value", str(i.severity)) == "ERROR")
        ]
        if _sem_errors:
            # Se SURFACEA (no bloquea): R01-R08 son guardrails del LLM, no leyes del
            # submit manual/dev — el usuario decide (mismo criterio que el path manual).
            _err(
                "ADVERTENCIA — violaciones semánticas R01-R08 (no bloquean, revisar): "
                + "; ".join(i.message for i in _sem_errors)
            )
    except Exception as _sem_exc:
        # No bloquea, pero no lo silenciamos del todo (consistencia con el path manual).
        _err(f"(no se pudo correr la validación semántica R01-R08: {_sem_exc})")

    # 3. Reconstruir config completa desde la DB via LLMRunConfig
    db = Database(args.db)
    try:
        await db.connect()
        storage = GeneratorStorage(db)
        await storage.initialize()

        try:
            llm_cfg = await storage.get_llm_run_config(args.run_id)
        except KeyError:
            _err(f"Run '{args.run_id}' no encontrado en la DB")
            await db.close()
            return 1

        # También necesitamos total_tested para auto-incrementar la iteración
        run_row = await storage.get_run_detail(args.run_id)
    except Exception as exc:
        _err(f"No se pudo conectar a la DB o leer el run: {exc}")
        await db.close()
        return 1

    current_tested = int(run_row.get("total_tested") or 0) if run_row else 0
    iteration = args.iteration if args.iteration is not None else current_tested + 1

    # Exponer run_config como dict compat para helpers existentes
    run_config: dict[str, Any] = {
        "date_from": llm_cfg.date_from,
        "date_to": llm_cfg.date_to,
        "backtest_mode": llm_cfg.backtest_mode,
        "initial_capital": llm_cfg.initial_capital,
        "leverage": llm_cfg.leverage,
        "max_iterations": llm_cfg.max_iterations,
        "direction": llm_cfg.direction,
        "modules": llm_cfg.modules,
        "families": llm_cfg.families,
        "excludes": llm_cfg.excludes,
        "sizing_mode": llm_cfg.sizing_mode,
        "base_pct": llm_cfg.sizing_params.get("base_pct"),
        "per_extra_optional": llm_cfg.sizing_params.get("per_extra", llm_cfg.sizing_params.get("per_extra_optional")),
        "max_pct": llm_cfg.sizing_params.get("max_pct"),
        "fixed_usd_amount": llm_cfg.sizing_params.get("fixed_usd"),
        "min_profit_factor": llm_cfg.fitness_targets.get("min_pf", 1.0),
        "max_drawdown_pct": llm_cfg.fitness_targets.get("max_dd", 20.0),
        "max_stagnation_pct": llm_cfg.fitness_targets.get("max_stagnation", 40.0),
        "min_trades": llm_cfg.fitness_targets.get("min_trades", 100),
        "max_consecutive_losses": llm_cfg.fitness_targets.get("max_consec_loss", 20),
        "min_win_rate": llm_cfg.fitness_targets.get("min_win_rate", 0.0),
        "min_avg_trade_pnl": llm_cfg.fitness_targets.get("min_avg_pnl", 0.0),
        **llm_cfg.exit_constraints,
    }

    # 4. Auto-incrementar iteración (ya calculada arriba)

    # 5. Validaciones estructurales del YAML — FATAL
    struct_errors = _validate_yaml_structure(yaml_data)
    if struct_errors:
        _err("YAML con errores estructurales:")
        for e in struct_errors:
            _err(f"  • {e}")
        await db.close()
        return 1

    # 6. Validación de exit constraints del run — FATAL
    exit_errors = _validate_exit_constraints(yaml_data, run_config)
    if exit_errors:
        _err("YAML viola constraints del run:")
        for e in exit_errors:
            _err(f"  • {e}")
        await db.close()
        return 1

    # 6b. Gate de operabilidad: verificar que todos los módulos usados en la estrategia
    #     estén disponibles en el modo de backtest configurado — FATAL
    operability_errors = _validate_module_operability(yaml_data, llm_cfg.backtest_mode)

    if operability_errors:
        _err("YAML rechazado — módulos incompatibles con el modo de backtest:")
        for e in operability_errors:
            _err(f"  • {e}")
        await db.close()
        return 1

    # 6c. Gate de indicadores trade-only: verificar que ningún indicador referenciado
    #     requiera process_trade() tick-by-tick (no disponible en ningún modo de backtest).
    indicator_refs: dict[str, set[str]] = {}

    def _collect_refs(conditions: list[dict]) -> None:
        for cond in conditions:
            mod = cond.get("module", "")
            ind = cond.get("indicator", "")
            tf = cond.get("timeframe")
            if not mod or not ind:
                continue
            key = ind.split(".", 1)[0]
            if tf and not key.endswith(f"_{tf}"):
                key = f"{key}_{tf}"
            indicator_refs.setdefault(mod, set()).add(key)

    req = yaml_data.get("required_conditions") or yaml_data.get("entry_conditions", [])
    _collect_refs(req)
    opt_block = yaml_data.get("optional_conditions")
    if isinstance(opt_block, dict):
        _collect_refs(opt_block.get("conditions", []))
    _collect_refs(yaml_data.get("exit_conditions") or [])

    from backend.backtest.indicator_availability import check_indicators_available
    trade_only_errors = check_indicators_available(indicator_refs)
    if trade_only_errors:
        _err("YAML rechazado — indicadores no computables en el backtester vectorizado:")
        _err("(requieren procesamiento trade-by-trade que ningún modo de backtest realiza)")
        for k in trade_only_errors:
            _err(f"  • {k}")
        await db.close()
        return 1

    # 7. Validación de catálogo / disponibilidad de indicadores — FATAL
    # L-1: el check de EXISTENCIA de nombres corre SIEMPRE (un indicador inventado
    # nunca debe llegar al backtest legacy). --skip-catalog-check solo relaja el
    # FILTRO de modo/familia/dirección (usa el catálogo COMPLETO como set disponible),
    # no desactiva la validación de existencia. Antes el flag saltaba todo el bloque.
    if True:
        # Usar catalog_snapshot si está disponible (garantiza reproducibilidad), salvo
        # que se pida skip del filtro — ahí se usa el catálogo completo (existencia).
        snapshot = llm_cfg.catalog_snapshot
        if (not args.skip_catalog_check) and snapshot and snapshot.get("required_indicators") is not None:
            available_names = {
                e["name"]
                for e in (snapshot.get("required_indicators", []) + snapshot.get("optional_indicators", []))
            }
        else:
            catalog = _get_catalog()
            if args.skip_catalog_check:
                # Solo existencia: catálogo completo, sin filtrar por modo/familia.
                available_names = {e["name"] for e in catalog}
            else:
                filtered = _filter_catalog(
                    catalog,
                    llm_cfg.modules,
                    yaml_data.get("direction", llm_cfg.direction),
                    llm_cfg.backtest_mode,
                    llm_cfg.families,
                    llm_cfg.excludes,
                )
                available_names = {e["name"] for e in filtered}

        catalog_errors: list[str] = []

        def _check_inds(conditions: list[dict], section: str) -> None:
            for cond in conditions:
                ind = cond.get("indicator", "")
                if ind not in available_names:
                    _scope = ("no existe en el catálogo" if args.skip_catalog_check
                              else f"not available in backtest mode "
                                   f"'{llm_cfg.backtest_mode}' for modules={llm_cfg.modules}, "
                                   f"direction={llm_cfg.direction}, families={llm_cfg.families or 'ALL'}")
                    catalog_errors.append(f"indicator '{ind}' {_scope}")

        req = yaml_data.get("required_conditions") or yaml_data.get("entry_conditions", [])
        _check_inds(req, "required")
        opt_block = yaml_data.get("optional_conditions")
        if isinstance(opt_block, dict):
            _check_inds(opt_block.get("conditions", []), "optional")
        exit_conditions = yaml_data.get("exit_conditions") or []
        _check_inds(exit_conditions, "exit")

        if catalog_errors:
            _err("Strategy validation failed:")
            for msg in catalog_errors:
                _err(f"- {msg}")
            await db.close()
            return 1

    # 8. Aplicar position_size override desde run_config — SIEMPRE
    yaml_data = _apply_position_size_override(yaml_data, run_config)

    # 9. Backtest
    date_from = llm_cfg.date_from
    date_to = llm_cfg.date_to
    backtest_mode = llm_cfg.backtest_mode
    initial_capital = llm_cfg.initial_capital
    leverage = llm_cfg.leverage
    slippage_pct = llm_cfg.slippage_pct
    strategy_name = yaml_data.get("name", "llm_strategy")
    safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in strategy_name)

    bt_start = time.time()
    tmpdir = tempfile.mkdtemp(prefix="rtb_llmgen_")
    try:
        yaml_path = os.path.join(tmpdir, f"{safe_name}.yaml")
        with open(yaml_path, "w", encoding="utf-8") as fh:
            yaml.dump(yaml_data, fh, default_flow_style=False, allow_unicode=True, sort_keys=False)

        bt_config = BacktestConfig(
            strategy_file=yaml_path,
            strategy_name=None,
            date_from=date_from,
            date_to=date_to,
            mode=backtest_mode,
            initial_capital=initial_capital,
            leverage=leverage,
            slippage_pct=slippage_pct,
            taker_fee=llm_cfg.taker_fee,
            maker_fee=llm_cfg.maker_fee,
            entry_fee_type="taker",
            exit_fee_type="taker",
            max_position_size_pct=100.0,
            allow_shorts=True,
            timeframes=["5m", "15m", "1h", "4h", "1D"],
            output_dir=args.output_dir,
            save_trades=False,
            save_equity_curve=False,
            verbose=not args.quiet,
            indicator_update_interval=5,
            max_trades=0,
            symbol="btcusdt",
            data_dir=args.data_dir,
        )

        if not args.quiet:
            print(f"\n{'─'*60}")
            print(f"  Iteración #{iteration}  |  {strategy_name}")
            print(f"  Período    : {date_from} -> {date_to}  [{backtest_mode}]")
            print(f"  Capital    : ${initial_capital:,.2f}  lev={leverage}x")
            print(f"{'─'*60}")

        replay = BacktestReplay()
        try:
            bt_result = await replay.run(bt_config, strategies_dir=tmpdir)
        except RuntimeError as exc:
            _err(f"Backtest falló: {exc}")
            await db.close()
            return 1
        except Exception as exc:
            _err(f"Error inesperado en backtest: {exc}")
            await db.close()
            return 1

        metrics = bt_result.get("metrics", {})
        equity_curve = bt_result.get("equity_curve", [])
        trades = bt_result.get("trades", [])

    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    # 10. Evaluar fitness
    period_days = _calc_period_days(date_from, date_to)
    fitness_eval = FitnessEvaluator(
        filters=FitnessFilters(
            min_profit_factor=float(run_config.get("min_profit_factor", 1.0)),
            max_drawdown_pct=float(run_config.get("max_drawdown_pct", 15.0)),
            min_trades=int(run_config.get("min_trades", 10)),
            min_win_rate=float(run_config.get("min_win_rate", 40.0)),
            max_consecutive_losses=int(run_config.get("max_consecutive_losses", 15)),
            min_avg_trade_pnl=float(run_config.get("min_avg_trade_pnl", 0.0)),
            max_stagnation_pct=float(run_config.get("max_stagnation_pct", 30.0)),
        )
    )

    fitness_result = fitness_eval.evaluate(
        strategy_name=strategy_name,
        metrics=metrics,
        equity_curve=equity_curve,
        trades=trades,
        backtest_mode=backtest_mode,
        period_days=period_days,
    )
    fitness_result.direction = str(yaml_data.get("direction", "LONG"))
    fitness_result.yaml_content = yaml.dump(yaml_data, allow_unicode=True, default_flow_style=False)
    fitness_result.equity_curve = equity_curve
    fitness_result.exit_reasons_summary = metrics.get("by_exit_reason", {})

    # 11. Persistir resultado
    bt_duration = time.time() - bt_start
    out_dir = os.path.join(RESULTS_DIR, args.run_id)
    os.makedirs(out_dir, exist_ok=True)
    saved_yaml_path = os.path.join(out_dir, f"iteration_{iteration}_{safe_name}.yaml")
    with open(saved_yaml_path, "w", encoding="utf-8") as f:
        f.write(fitness_result.yaml_content)

    exit_breakdown = _summarize_exit_breakdown(metrics, fitness_result.total_trades)
    trade_distribution = _summarize_trade_distribution(trades)
    equity_summary = _summarize_equity_curve(equity_curve, initial_capital)
    fitness_d = fitness_result.to_dict()
    fitness_d["iteration"] = iteration

    backtest_result_payload = {
        "strategy_name": strategy_name,
        "direction": fitness_result.direction,
        "metrics": metrics,
        "equity_curve": equity_curve,
        "trades": trades,
        "backtest_duration_seconds": bt_duration,
        "exit_breakdown": exit_breakdown,
        "trade_distribution": trade_distribution,
        "equity_summary": equity_summary,
    }
    fitness_payload = {
        **fitness_d,
        "strategy_name": strategy_name,
        "direction": fitness_result.direction,
        "fitness_passed": fitness_result.passes_filters,
        "fitness_failures": fitness_result.filter_failures,
    }

    try:
        await storage.save_llm_iteration(
            run_id=args.run_id,
            iteration_number=iteration,
            strategy_yaml=saved_yaml_path,
            yaml_content=fitness_result.yaml_content,
            backtest_result=backtest_result_payload,
            fitness_result=fitness_payload,
            source="cli",
            yaml_path=saved_yaml_path,
            llm_provider="manual",
            llm_model=None,
            llm_reasoning=None,
        )

    except Exception as exc:
        _err(f"Error al persistir resultado en DB: {exc}")
        return 1
    finally:
        await db.close()

    # 12. Guardar YAML aprobado si se pidió
    if fitness_result.passes_filters and args.save_yaml:
        print(f"\n  YAML guardado en: {saved_yaml_path}")

    # 13. Imprimir resumen
    status_icon = "✓ PASS" if fitness_result.passes_filters else "✗ FAIL"
    print(f"\n{'='*60}")
    print(f"  Iteración #{iteration}  ->  {status_icon}  [{strategy_name}]")
    print(f"{'='*60}")
    print(f"  Trades        : {fitness_result.total_trades}")
    print(f"  Win Rate      : {fitness_result.win_rate:.1f}%")
    print(f"  PnL neto      : ${fitness_result.net_profit:+.2f}")
    print(f"  Profit Factor : {fitness_result.profit_factor:.3f}")
    print(f"  Max Drawdown  : {fitness_result.max_drawdown_pct:.1f}%")
    print(f"  Sharpe        : {fitness_result.sharpe:.3f}")
    print(f"  Stagnation    : {fitness_result.stagnation_pct:.1f}%")
    print(f"  Stability R²  : {fitness_result.stability:.4f}")
    print(f"  Ret/DD ratio  : {fitness_result.ret_dd_ratio:.3f}")
    print(f"  Fitness score : {fitness_result.fitness_score:.4f}")
    print(f"{'─'*60}")
    if saved_yaml_path:
        print(f"  Strategy YAML : {saved_yaml_path}")

    if fitness_result.passes_filters:
        print(f"  -> Estrategia APROBADA (run_id={args.run_id}  iter={iteration})")
    else:
        print(f"  -> Estrategia RECHAZADA - razones:")
        for fail in fitness_result.filter_failures:
            print(f"     • {fail}")

    # Exit reasons
    exit_reasons = metrics.get("by_exit_reason", {})
    if exit_reasons:
        print(f"\n  Salidas por razón:")
        for reason, info in exit_reasons.items():
            if isinstance(info, dict):
                cnt = info.get("count", info.get("trades", "?"))
                wr = info.get("win_rate", "?")
                pnl = info.get("total_pnl", info.get("pnl", "?"))
                print(f"    {reason:20s}: {cnt} trades  WR={wr}  PnL=${pnl}")
            else:
                print(f"    {reason}: {info}")

    # Próxima iteración
    max_iterations = run_config.get("max_iterations", 50)
    print(f"\n  Iteración {iteration}/{max_iterations} — "
          f"run_id={args.run_id}")
    print(f"{'='*60}\n")

    return 0 if fitness_result.passes_filters else 2


# ─── Subcomando: status ───────────────────────────────────────────────────────


def build_status_parser(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    """Registra el subcomando status."""
    p = sub.add_parser(
        "status",
        help="Muestra el estado de un run por run_id",
    )
    p.add_argument("--run-id", required=True, help="run_id del run a consultar")
    p.add_argument("--db", default=DB_PATH, help=f"Ruta a la DB SQLite. Default: {DB_PATH}")
    p.add_argument("--json", action="store_true", help="Output en JSON")


async def cmd_status(args: argparse.Namespace) -> int:
    """Ejecuta status: muestra estado de un run."""
    db = Database(args.db)
    try:
        await db.connect()
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = await storage.get_run_detail(args.run_id)
        iterations = await storage.get_run_iterations(args.run_id)
        top_strategies = await storage.get_top_strategies(args.run_id, limit=5)
    except Exception as exc:
        _err(f"Error consultando DB: {exc}")
        await db.close()
        return 1
    finally:
        await db.close()

    if not run:
        _err(f"Run '{args.run_id}' no encontrado")
        return 1

    run_config = run.get("config") or {}

    if args.json:
        output = {
            "run_id": run["run_id"],
            "status": run["status"],
            "total_tested": run["total_tested"],
            "total_passed": run["total_passed"],
            "total_failed": run["total_failed"],
            "max_iterations": run_config.get("max_iterations", 50),
            "created_at": run["created_at"],
            "config": run_config,
            "strategies_count": len(iterations),
        }
        print(json.dumps(output, indent=2, default=str))
        return 0

    total_tested = int(run.get("total_tested") or 0)
    total_passed = int(run.get("total_passed") or 0)
    total_failed = int(run.get("total_failed") or 0)
    max_iter = int(run_config.get("max_iterations") or 50)

    W = 65
    print(f"\n{'='*W}")
    print(f"  Run Status — {run['run_id']}")
    print(f"{'='*W}")
    print(f"  Status         : {run['status']}")
    print(f"  Iteraciones    : {total_tested} / {max_iter}  "
          f"({'%.0f' % (total_tested/max_iter*100 if max_iter else 0)}%)")
    print(f"  Aprobadas      : {total_passed}  ({'%.1f' % (total_passed/total_tested*100 if total_tested else 0.0)}%)")
    print(f"  Rechazadas     : {total_failed}")
    print(f"  Creado         : {run['created_at']}")
    if run.get("completed_at"):
        print(f"  Completado     : {run['completed_at']}")

    if run_config:
        indicator_filters = run_config.get("indicator_filters", {})
        fitness_targets = run_config.get("fitness_targets", {})
        print(f"\n  Configuración:")
        print(f"    Período      : {run_config.get('date_from')} -> {run_config.get('date_to')}")
        print(f"    Modo         : {run_config.get('backtest_mode')}")
        print(f"    Dirección    : {run_config.get('direction')}")
        print(f"    Módulos      : {indicator_filters.get('modules')}")
        print(f"    Capital      : ${run_config.get('initial_capital')}  lev={run_config.get('leverage')}x")
        print(f"    Fitness      : PF>={fitness_targets.get('min_pf')}  "
              f"WR>={fitness_targets.get('min_win_rate')}%  "
              f"Trades>={fitness_targets.get('min_trades')}  "
              f"DD<={fitness_targets.get('max_dd')}%")

    strategies = run.get("strategies", [])
    passed = [s for s in strategies if s.get("passes_filters")]
    failed = [s for s in strategies if not s.get("passes_filters")]

    if top_strategies:
        print(f"\n  BEST RESULTS — Top {min(5, len(top_strategies))} aprobadas:")
        print(f"  {'#':<3} {'Nombre':<35} {'Fitness':>7} {'PF':>5} {'WR':>6} {'Trades':>6} {'DD%':>6}")
        print(f"  {'─'*3} {'─'*35} {'─'*7} {'─'*5} {'─'*6} {'─'*6} {'─'*6}")
        for i, s in enumerate(top_strategies, 1):
            print(
                f"  {i:<3} {s['strategy_name'][:35]:<35} "
                f"{(s.get('fitness_score') or 0.0):>7.4f} "
                f"{(s.get('profit_factor') or 0.0):>5.2f} "
                f"{(s.get('win_rate') or 0.0):>6.1f}% "
                f"{(s.get('total_trades') or 0):>6} "
                f"{(s.get('max_drawdown_pct') or 0.0):>6.1f}%"
            )

    # ── Últimas iteraciones ───────────────────────────────────────────────────
    if iterations:
        last_n = iterations[-10:]
        print(f"\n  ÚLTIMAS ITERACIONES — {len(last_n)} más recientes (total={len(iterations)}):")
        for s in reversed(last_n):
            icon = "✓" if s.get("passes_filters") else "✗"
            failures = s.get("filter_failures")
            if isinstance(failures, str):
                try:
                    failures = json.loads(failures)
                except Exception:
                    failures = [failures]
            fail_str = (", ".join(failures or []))[:50] if not s.get("passes_filters") else "PASS"
            print(
                f"    Iter {s.get('iteration', '?')}: {s['strategy_name'][:26]:<26}  "
                f"fitness={(s.get('fitness_score') or 0.0):.4f}  {fail_str}"
            )

    # ── Contadores de razones de rechazo ─────────────────────────────────────
    if failed:
        reason_counts: dict[str, int] = {}
        for s in failed:
            failures = s.get("filter_failures")
            if isinstance(failures, str):
                try:
                    failures = json.loads(failures)
                except Exception:
                    failures = [failures]
            for f_item in (failures or []):
                # Extraer razón corta (antes de ":")
                short = str(f_item).split(":")[0].strip()[:40]
                reason_counts[short] = reason_counts.get(short, 0) + 1

        if reason_counts:
            print(f"\n  RAZONES DE RECHAZO más frecuentes:")
            top_reasons = sorted(reason_counts.items(), key=lambda x: x[1], reverse=True)[:5]
            for reason, cnt in top_reasons:
                print(f"    {cnt:>3}x  {reason}")

    print(f"{'='*W}\n")
    return 0


# ─── Subcomando: results ──────────────────────────────────────────────────────


def build_results_parser(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    """Registra el subcomando results."""
    p = sub.add_parser(
        "results",
        help="Lista estrategias aprobadas de un run con detalles de fitness",
    )
    p.add_argument("--run-id", required=True, help="run_id del run a consultar")
    p.add_argument("--db", default=DB_PATH, help=f"Ruta a la DB SQLite. Default: {DB_PATH}")
    p.add_argument("--json", action="store_true", help="Output en JSON (sin equity curves)")
    p.add_argument("--all", action="store_true", help="Incluir también las rechazadas")
    p.add_argument(
        "--save-approved", action="store_true",
        help=f"Guardar YAMLs aprobados en {RESULTS_DIR}/<run_id>/"
    )
    p.add_argument("--limit", type=int, default=50, help="Máximo de resultados a mostrar. Default: 50")
    p.add_argument("--top", type=int, default=None,
                   help="Mostrar solo el top N por fitness_score (ordenados desc)")


async def cmd_results(args: argparse.Namespace) -> int:
    """Ejecuta results: lista estrategias aprobadas."""
    db = Database(args.db)
    try:
        await db.connect()
        storage = GeneratorStorage(db)
        await storage.initialize()
        run = await storage.get_run_detail(args.run_id)
        top_limit = args.top or args.limit
        top_strategies = await storage.get_top_strategies(args.run_id, limit=top_limit)
    except Exception as exc:
        _err(f"Error consultando DB: {exc}")
        await db.close()
        return 1
    finally:
        await db.close()

    if not run:
        _err(f"Run '{args.run_id}' no encontrado")
        return 1

    all_strategies = run.get("strategies", [])
    if args.all:
        strategies = sorted(all_strategies, key=lambda s: s.get("fitness_score") or 0.0, reverse=True)
    else:
        strategies = top_strategies

    if args.all and args.top:
        strategies = strategies[:args.top]
    elif args.all:
        strategies = strategies[:args.limit]

    if args.json:
        output = []
        for s in strategies:
            s_copy = {k: v for k, v in s.items() if k not in ("equity_curve_json",)}
            if isinstance(s_copy.get("filter_failures"), str):
                try:
                    s_copy["filter_failures"] = json.loads(s_copy["filter_failures"])
                except Exception:
                    pass
            output.append(s_copy)
        print(json.dumps(output, indent=2, default=str))
        return 0

    run_config = run.get("config") or {}
    max_iter = int(run_config.get("max_iterations") or 50)
    total_tested = int(run.get("total_tested") or 0)
    total_passed = int(run.get("total_passed") or 0)

    prefix = "Todas" if args.all else "Aprobadas"
    W = 75
    print(f"\n{'='*W}")
    print(f"  {prefix} — Run: {run['run_id']}")
    print(f"  Iteraciones: {total_tested}/{max_iter}  |  Aprobadas: {total_passed}  |  Mostrando: {len(strategies)}")
    print(f"{'='*W}")

    if not strategies:
        print(f"\n  Sin resultados {'(incluyendo rechazadas)' if args.all else 'aprobados'}.")
        print(f"{'='*W}\n")
        return 0

    print(f"\n  {'#':<4} {'Nombre':<35} {'Fitness':>7} {'PF':>6} {'WR':>6} "
          f"{'Trades':>6} {'DD%':>6} {'PnL':>9}  {'Dir':<5}  Estado")
    print(f"  {'─'*4} {'─'*35} {'─'*7} {'─'*6} {'─'*6} {'─'*6} {'─'*6} {'─'*9}  {'─'*5}  {'─'*4}")

    for i, s in enumerate(strategies, 1):
        passed_icon = "✓ PASS" if s.get("passes_filters") else "✗ FAIL"
        dd = abs(float(s.get("max_drawdown_pct") or 0.0))
        print(
            f"  {i:<4} {s['strategy_name'][:35]:<35} "
            f"{(s.get('fitness_score') or 0.0):>7.4f} "
            f"{(s.get('profit_factor') or 0.0):>6.2f} "
            f"{(s.get('win_rate') or 0.0):>6.1f}% "
            f"{(s.get('total_trades') or 0):>6} "
            f"{dd:>6.1f}% "
            f"${(s.get('net_profit') or 0.0):>+8.2f}  "
            f"{(s.get('direction') or '?'):<5}  {passed_icon}"
        )

    print(f"\n  Total mostrados: {len(strategies)} (universo total: {len(all_strategies)})")

    # Guardar YAMLs aprobados
    if args.save_approved:
        out_dir = os.path.join(RESULTS_DIR, args.run_id)
        os.makedirs(out_dir, exist_ok=True)
        saved = 0

        db2 = Database(args.db)
        try:
            await db2.connect()
            storage2 = GeneratorStorage(db2)
            for s in strategies:
                if not s.get("passes_filters"):
                    continue
                strategy_id = s.get("id")
                if strategy_id is None:
                    continue
                yaml_content = await storage2.get_strategy_yaml(strategy_id)
                if yaml_content:
                    safe_name = "".join(
                        c if c.isalnum() or c in "-_" else "_"
                        for c in s["strategy_name"]
                    )
                    out_file = os.path.join(out_dir, f"{safe_name}.yaml")
                    with open(out_file, "w", encoding="utf-8") as f:
                        f.write(yaml_content)
                    saved += 1
        finally:
            await db2.close()

        print(f"\n  Guardados {saved} YAMLs aprobados en: {out_dir}")

    print(f"{'='*W}\n")
    return 0


# ─── Parser principal ─────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    """Construye el parser argparse con todos los subcomandos."""
    parser = argparse.ArgumentParser(
        prog="llm_generator",
        description="RTB-Flow v1.0 — CLI stateless para generación de estrategias LLM",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Ejemplos:

  # Abrir un run (prompt completo para el LLM):
  python scripts/llm_generator.py start-run \\
      --date-from 2026-01-01 --date-to 2026-03-10 --backtest-mode precise \\
      --modules orderflow general --direction LONG \\
      --min-pf 1.2 --min-trades 20

  # Solo el run_id (para scripts):
  RUN=$(python scripts/llm_generator.py start-run --date-from 2026-01-01 --date-to 2026-03-10 --quiet)

  # Enviar una estrategia:
  python scripts/llm_generator.py submit --run-id $RUN --yaml strategy.yaml

  # Desde stdin:
  cat strategy.yaml | python scripts/llm_generator.py submit --run-id $RUN

  # Estado del run:
  python scripts/llm_generator.py status --run-id $RUN

  # Resultados top 10 por fitness:
  python scripts/llm_generator.py results --run-id $RUN --top 10
        """,
    )
    sub = parser.add_subparsers(dest="subcommand", metavar="SUBCOMANDO")
    sub.required = True

    build_start_run_parser(sub)
    build_submit_parser(sub)
    build_status_parser(sub)
    build_results_parser(sub)
    build_auto_run_parser(sub)

    return parser


# ─── auto-run: parser ─────────────────────────────────────────────────────────


def build_auto_run_parser(sub) -> None:  # type: ignore[no-untyped-def]
    """Registra el subcomando auto-run."""
    p = sub.add_parser(
        "auto-run",
        help="Loop autónomo: llama al LLM, backtestea y reitera hasta cumplir objetivos.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=textwrap.dedent(
            """
            Ejecuta el loop autónomo de generación de estrategias.

            El loop llama al LLM, parsea el YAML, lo backtestea con el motor
            existente, evalúa fitness y reitera con feedback hasta alcanzar el
            target de estrategias aprobadas o agotar el presupuesto.

            Requiere un run_id creado previamente con start-run.

            Ejemplos:
              python scripts/llm_generator.py auto-run --run-id $RUN
              python scripts/llm_generator.py auto-run --run-id $RUN --max-budget 2.0 --target-passed 3
              python scripts/llm_generator.py auto-run --run-id $RUN --dry-run
            """
        ),
    )
    p.add_argument("--run-id", required=True, help="Run ID existente (creado con start-run).")
    p.add_argument("--provider", default="anthropic", help="Proveedor LLM (default: anthropic).")
    p.add_argument("--model", default=None, help="Modelo LLM. Si se omite, usa el default del proveedor.")
    p.add_argument("--temperature", type=float, default=0.7, help="Temperatura del LLM (default: 0.7).")
    p.add_argument("--max-tokens", type=int, default=4096, help="Máximo de tokens de respuesta (default: 4096).")
    p.add_argument(
        "--response-format",
        default="yaml_strategy",
        help="Formato de respuesta esperado del LLM (default: yaml_strategy).",
    )
    p.add_argument("--target-passed", type=int, default=1, help="Número de estrategias PASS que detienen el loop (default: 1).")
    p.add_argument("--max-budget", type=float, default=1.0, help="Presupuesto máximo en USD (default: 1.0).")
    p.add_argument("--max-failures", type=int, default=5, help="Fallos consecutivos antes de abortar (default: 5).")
    p.add_argument("--patience", type=int, default=10, help="Iteraciones sin mejora antes de abortar (default: 10).")
    p.add_argument("--dry-run", action="store_true", help="Corre el loop sin ejecutar backtest ni evaluar fitness.")
    p.add_argument("--data-dir", default="data", help="Directorio de datos históricos (default: data).")
    p.add_argument("--output-dir", default="results", help="Directorio de resultados (default: results).")
    p.add_argument("--db", default=DB_PATH, help=f"Ruta a la base de datos SQLite (default: {DB_PATH}).")
    p.add_argument("-q", "--quiet", action="store_true", help="Solo imprime el resumen final.")


# ─── auto-run: handler ────────────────────────────────────────────────────────


async def cmd_auto_run(args: argparse.Namespace) -> int:
    """Loop autónomo de generación de estrategias via LLM."""
    from backend.generator.llm_designer import DesignerConfig, StrategyIterator

    db = Database(args.db)
    await db.connect()
    storage = GeneratorStorage(db)
    await storage.initialize()

    try:
        # Cargar configuración del run
        run_config = await storage.get_llm_run_config(args.run_id)
        if run_config is None:
            print(f"[ERROR] Run ID '{args.run_id}' no encontrado en la base de datos.", file=sys.stderr)
            return 1

        designer_config = DesignerConfig(
            provider=args.provider,
            model=args.model,
            temperature=args.temperature,
            max_tokens=args.max_tokens,
            response_format=args.response_format,
            target_passed=args.target_passed,
            max_budget_usd=args.max_budget,
            max_failures=args.max_failures,
            patience=args.patience,
            dry_run=args.dry_run,
        )

        if not args.quiet:
            print(f"\n{'─' * 60}")
            print(f"  auto-run  |  run_id: {args.run_id}")
            print(f"  provider : {args.provider}  model: {args.model or '(default)'}")
            print(f"  budget   : ${args.max_budget:.2f}  target: {args.target_passed} PASS  patience: {args.patience}")
            if args.dry_run:
                print("  ⚠  DRY-RUN — backtest deshabilitado")
            print(f"{'─' * 60}\n")

        # Bootstrap IndicatorRegistry desde el runtime (igual que replay.py)
        from backend.backtest.replay import BacktestReplay
        _replay = BacktestReplay()
        _registry, _, _ = _replay._setup_modules()

        # Crear y ejecutar el iterator
        iterator = StrategyIterator(
            run_config=run_config,
            designer_config=designer_config,
            storage=storage,
            indicator_registry=_registry,
        )
        summary = await iterator.run(data_dir=args.data_dir, output_dir=args.output_dir)

        # Imprimir resumen
        print(f"\n{'═' * 60}")
        print(f"  LOOP COMPLETADO")
        print(f"  Stop reason  : {summary.stop_reason.value}")
        print(f"  Iteraciones  : {summary.total_iterations}")
        print(f"  PASS         : {summary.passed_count}")
        print(f"  FAIL         : {summary.failed_count}")
        best = f"{summary.best_fitness:.4f}" if summary.best_fitness is not None else "n/a"
        print(f"  Best fitness : {best}")
        print(f"  Costo total  : ${summary.total_cost_usd:.4f}")
        if summary.best_strategy_name:
            print(f"  Mejor est.   : {summary.best_strategy_name}")
        print(f"{'═' * 60}\n")

        # Exit codes: 0=éxito con PASS, 1=error, 2=completado sin PASS
        if summary.stop_reason.value == "error":
            return 1
        return 0 if summary.passed_count >= 1 else 2

    except Exception as exc:
        print(f"[ERROR] auto-run falló: {exc}", file=sys.stderr)
        import traceback
        traceback.print_exc()
        return 1
    finally:
        await db.close()


# ─── Dispatcher ───────────────────────────────────────────────────────────────


def main() -> None:
    """Punto de entrada principal del CLI."""
    parser = build_parser()
    args = parser.parse_args()

    cmd_map = {
        "start-run": cmd_start_run,
        "submit": cmd_submit,
        "status": cmd_status,
        "results": cmd_results,
        "auto-run": cmd_auto_run,
    }

    fn = cmd_map.get(args.subcommand)
    if fn is None:
        parser.print_help()
        sys.exit(1)

    exit_code = asyncio.run(fn(args))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
