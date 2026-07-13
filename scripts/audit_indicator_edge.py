#!/usr/bin/env python3
"""Audita el edge predictivo individual de cada indicador booleano-trigger.

Genera estrategias mínimas mono-trigger LONG (un único required_condition,
SL/TP/max_hold idénticos), las backtestea contra una ventana fija, y rankea
por Profit Factor + Expectancy.

Output: results/audit_indicator_edge_<timestamp>/ranking.csv

Uso:
    python scripts/audit_indicator_edge.py --from 2026-01-15 --to 2026-02-15
    python scripts/audit_indicator_edge.py --from 2026-01-15 --to 2026-02-15 --direction short
    python scripts/audit_indicator_edge.py --horizons scalping intraday context
"""
import argparse
import asyncio
import logging
import os
import shutil
import sys
import time
from datetime import datetime

import pandas as pd
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.backtest.config import BacktestConfig
from backend.backtest.replay import BacktestReplay


# ── Config por defecto ───────────────────────────────────────────────────────
DEFAULT_SL_PCT = 0.4
DEFAULT_TP_RR = 1.5
DEFAULT_MAX_HOLD = 3600  # 1h
DEFAULT_BASE_PCT = 1.0
_RUNTIME_SL_PCT = DEFAULT_SL_PCT
_RUNTIME_TP_RR = DEFAULT_TP_RR
SLUG_REPLACE = str.maketrans({"/": "_", "\\": "_", " ": "_"})

import re
_THRESHOLD_RE = re.compile(r"^\s*(>=|<=|>|<|==|!=)\s*(-?\d+(?:\.\d+)?)\s*$")


def parse_threshold(expr: str):
    """'> 50' -> ('>', 50.0). 'between X and Y' -> None (skipped)."""
    if not isinstance(expr, str):
        return None
    m = _THRESHOLD_RE.match(expr)
    if not m:
        return None
    return m.group(1), float(m.group(2))


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("--from", dest="date_from", default="2026-01-15")
    p.add_argument("--to", dest="date_to", default="2026-02-15")
    p.add_argument("--mode", choices=["fast", "precise"], default="fast")
    p.add_argument("--direction", choices=["long", "short", "both"], default="long")
    p.add_argument(
        "--horizons", nargs="+",
        default=["scalping", "intraday"],
        help="Horizontes a auditar (scalping/intraday/swing/context).",
    )
    p.add_argument(
        "--data-types", nargs="+",
        default=["bool"],
        help="Tipos a auditar (bool/float/str). bool es lo más limpio para v1.",
    )
    p.add_argument(
        "--catalog",
        default="backend/llm/semantic_catalog.yaml",
        help="Path al catálogo semántico.",
    )
    p.add_argument("--capital", type=float, default=500.0)
    p.add_argument("--leverage", type=int, default=5)
    p.add_argument(
        "--max-hold-seconds", type=int, default=DEFAULT_MAX_HOLD,
        help=f"Default {DEFAULT_MAX_HOLD}s (1h).",
    )
    p.add_argument("--sl-pct", type=float, default=DEFAULT_SL_PCT, help="Stop loss percent. Default 0.4")
    p.add_argument("--tp-rr", type=float, default=DEFAULT_TP_RR, help="TP risk-reward ratio. Default 1.5")
    p.add_argument(
        "--limit", type=int, default=0,
        help="Limitar a N indicadores (0 = todos).",
    )
    return p.parse_args()


def load_eligible_indicators(catalog_path: str, horizons, data_types):
    """Carga el catálogo semántico y filtra triggers booleanos del horizonte fast."""
    with open(catalog_path, "r", encoding="utf-8") as f:
        catalog = yaml.safe_load(f)

    eligible = []
    for module, items in catalog.items():
        for it in items:
            role = it.get("role_hint", "")
            if role not in ("trigger", "either"):
                continue
            if it.get("data_type") not in data_types:
                continue
            if it.get("horizon") not in horizons:
                continue
            eligible.append({
                "module": module,
                "name": it["name"],
                "data_type": it["data_type"],
                "family": it.get("family", ""),
                "horizon": it.get("horizon", ""),
                "typical_thresholds": it.get("typical_thresholds") or {},
            })
    return eligible


def split_indicator_tf(name: str):
    """Separa un nombre como 'oi_squeeze_1h' en (base, '1h'). Devuelve (name, None) si no hay sufijo TF."""
    for tf in ("5m", "15m", "1h", "4h", "1D"):
        if name.endswith(f"_{tf}"):
            return name[: -(len(tf) + 1)], tf
    return name, None


def generate_yaml_for_indicator(ind: dict, direction: str, max_hold: int,
                                threshold_label: str = None,
                                operator: str = "==", value=True) -> dict:
    """Construye un YAML mínimo mono-trigger.

    Para bools: usa op `==` value `True/False` según direction (long usa True, short usa False).
    Para floats: pasa threshold_label + operator + value explícitos.
    """
    base, tf = split_indicator_tf(ind["name"])
    primary_tf = tf or "5m"

    safe_dir = direction.upper()
    slug = ind["name"].translate(SLUG_REPLACE)
    if threshold_label:
        strategy_name = f"audit_{direction}_{slug}_{threshold_label}"
    else:
        strategy_name = f"audit_{direction}_{slug}"

    cond = {
        "module": ind["module"],
        "indicator": base if tf else ind["name"],
        "operator": operator,
        "value": value,
        "description": f"audit mono-trigger: {ind['name']} {operator} {value}",
    }
    if tf:
        cond["timeframe"] = tf

    return {
        "name": strategy_name,
        "version": "audit-1.0",
        "description": f"Audit mono-trigger {direction.upper()} para {ind['name']} ({ind['family']}/{ind['horizon']})",
        "direction": safe_dir,
        "enabled": True,
        "primary_timeframe": primary_tf,
        "cooldown_seconds": 60,
        "max_daily_trades": 50,
        "allowed_market_modes": ["TRENDING_BULLISH", "TRENDING_BEARISH", "RANGE", "TRANSITION"],
        "required_conditions": [cond],
        "stop_loss": {"type": "fixed_pct", "value": _RUNTIME_SL_PCT, "offset_pct": 0.05},
        "take_profit": {"type": "rr_ratio", "value": _RUNTIME_TP_RR},
        "position_size": {
            "sizing_mode": "convergence",
            "base_pct": DEFAULT_BASE_PCT,
            "per_extra_optional": 0.0,
            "max_pct": DEFAULT_BASE_PCT,
        },
        "exit_config": {
            "trailing": {"enabled": False},
            "tp1_close_pct": 100,
            "context_invalidation": False,
            "max_hold_seconds": max_hold,
            "exit_on_exhaustion": False,
        },
        "tags": ["audit", direction, ind["family"], ind["horizon"]],
    }


def write_yamls(eligible, output_dir, direction, max_hold) -> list[str]:
    """Genera un YAML por (indicador, threshold) en output_dir."""
    os.makedirs(output_dir, exist_ok=True)
    names = []
    directions = ["long", "short"] if direction == "both" else [direction]

    for ind in eligible:
        for d in directions:
            if ind["data_type"] == "bool":
                # Bool: long entra cuando trigger == True. Short entra cuando trigger == True (mismo trigger, dirección opuesta del trade).
                yaml_doc = generate_yaml_for_indicator(ind, d, max_hold, operator="==", value=True)
                fname = f"{yaml_doc['name']}.yaml"
                with open(os.path.join(output_dir, fname), "w", encoding="utf-8") as f:
                    yaml.safe_dump(yaml_doc, f, sort_keys=False, allow_unicode=True)
                names.append(yaml_doc["name"])
            elif ind["data_type"] == "float":
                # Generar un YAML por cada threshold parseable
                for label, expr in (ind.get("typical_thresholds") or {}).items():
                    parsed = parse_threshold(expr)
                    if not parsed:
                        continue
                    op, val = parsed
                    yaml_doc = generate_yaml_for_indicator(
                        ind, d, max_hold, threshold_label=label, operator=op, value=val
                    )
                    fname = f"{yaml_doc['name']}.yaml"
                    with open(os.path.join(output_dir, fname), "w", encoding="utf-8") as f:
                        yaml.safe_dump(yaml_doc, f, sort_keys=False, allow_unicode=True)
                    names.append(yaml_doc["name"])
    return names


def compute_per_strategy_metrics(trades_csv: str) -> pd.DataFrame:
    df = pd.read_csv(trades_csv)
    if df.empty:
        return pd.DataFrame()

    rows = []
    for name, d in df.groupby("strategy_name"):
        wins = d[d.pnl_net > 0]
        losses = d[d.pnl_net < 0]
        gross_win = wins.pnl_net.sum()
        gross_loss = abs(losses.pnl_net.sum())
        pf = (gross_win / gross_loss) if gross_loss > 0 else (999.0 if gross_win > 0 else 0.0)
        rows.append({
            "strategy": name,
            "trades": len(d),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / len(d) * 100, 2),
            "profit_factor": round(pf, 3),
            "total_pnl_net": round(d.pnl_net.sum(), 4),
            "expectancy": round(d.pnl_net.mean(), 4),
            "avg_win": round(wins.pnl_net.mean(), 4) if len(wins) else 0.0,
            "avg_loss": round(losses.pnl_net.mean(), 4) if len(losses) else 0.0,
            "tp_hits": int((d.exit_reason == "take_profit_1").sum()),
            # FIX 4 (ronda-3): a trailing-raised SL is bucketed "trailing_stop", not
            # "stop_loss", but it IS a stop-out. Count both terminal-SL labels so
            # sl_hits does not undercount if a trailing config is used (mirror of
            # _SL_TERMINAL_REASONS in yaml_signal_strategy.py).
            "sl_hits": int(d.exit_reason.isin(["stop_loss", "trailing_stop"]).sum()),
            "timeouts": int((d.exit_reason == "max_hold_time").sum()),
        })
    return pd.DataFrame(rows).sort_values("profit_factor", ascending=False).reset_index(drop=True)


async def run(args):
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    global _RUNTIME_SL_PCT, _RUNTIME_TP_RR
    _RUNTIME_SL_PCT = args.sl_pct
    _RUNTIME_TP_RR = args.tp_rr

    eligible = load_eligible_indicators(args.catalog, args.horizons, args.data_types)
    if args.limit > 0:
        eligible = eligible[: args.limit]

    if not eligible:
        print("No hay indicadores elegibles con los filtros dados.")
        return

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    audit_dir = os.path.abspath(f"results/audit_indicator_edge_{timestamp}")
    yamls_dir = os.path.join(audit_dir, "strategies")
    runs_dir = os.path.join(audit_dir, "runs")
    os.makedirs(yamls_dir, exist_ok=True)
    os.makedirs(runs_dir, exist_ok=True)

    print(f"Auditando {len(eligible)} indicadores ({args.direction.upper()}) en {args.date_from} -> {args.date_to} mode={args.mode}")
    print(f"Estrategias generadas en: {yamls_dir}")

    write_yamls(eligible, yamls_dir, args.direction, args.max_hold_seconds)

    # Cada YAML va a su propio dir+backtest para evitar la posición global compartida del simulator
    yaml_files = sorted([f for f in os.listdir(yamls_dir) if f.endswith(".yaml")])
    print(f"Total backtests a correr: {len(yaml_files)}")

    all_trades_dfs = []
    t0 = time.time()
    fail_count = 0

    for i, yf in enumerate(yaml_files, 1):
        strat_name = yf[:-5]
        single_dir = os.path.join(runs_dir, strat_name)
        os.makedirs(single_dir, exist_ok=True)
        # Copiar el yaml solo al dir aislado
        shutil.copy(os.path.join(yamls_dir, yf), os.path.join(single_dir, yf))

        config = BacktestConfig(
            strategy_file=single_dir,
            strategy_name=None,
            date_from=args.date_from,
            date_to=args.date_to,
            mode=args.mode,
            initial_capital=args.capital,
            leverage=args.leverage,
            symbol="btcusdt",
            data_dir="data",
            output_dir=single_dir,
            slippage_pct=0.01,
            save_trades=True,
            verbose=False,
            force_enabled=True,
        )

        try:
            replay = BacktestReplay()
            result = await replay.run(config, single_dir, db=None)
            tcsv = os.path.join(result["report_dir"], "trades.csv")
            if os.path.exists(tcsv):
                df = pd.read_csv(tcsv)
                if not df.empty:
                    all_trades_dfs.append(df)
            if i % 10 == 0 or i == len(yaml_files):
                elapsed = time.time() - t0
                rate = i / elapsed
                eta = (len(yaml_files) - i) / rate if rate > 0 else 0
                print(f"  [{i}/{len(yaml_files)}] {strat_name[:60]:<60} | {elapsed:.0f}s elapsed | ETA {eta:.0f}s")
        except Exception as exc:
            fail_count += 1
            print(f"  [{i}/{len(yaml_files)}] FAIL {strat_name}: {exc}")

    elapsed = time.time() - t0
    print(f"\nTodos los backtests terminados en {elapsed:.1f}s ({fail_count} fallos)")

    if not all_trades_dfs:
        print("Sin trades generados por ninguna estrategia.")
        return

    full_df = pd.concat(all_trades_dfs, ignore_index=True)
    consolidated_csv = os.path.join(audit_dir, "all_trades.csv")
    full_df.to_csv(consolidated_csv, index=False)
    print(f"Trades consolidados: {consolidated_csv} ({len(full_df)} trades)")

    metrics = compute_per_strategy_metrics(consolidated_csv)
    if metrics.empty:
        print("⚠️ Sin trades en este periodo.")
        return

    out_csv = os.path.join(audit_dir, "ranking.csv")
    metrics.to_csv(out_csv, index=False)

    print(f"\nRanking guardado: {out_csv}")
    print(f"\nTop 15 por Profit Factor (mín 10 trades):")
    filtered = metrics[metrics.trades >= 10]
    print(filtered.head(15).to_string(index=False))

    print(f"\nResumen agregado:")
    print(f"  Indicadores con ≥10 trades: {len(filtered)}/{len(metrics)}")
    print(f"  Indicadores con PF ≥ 1.0:   {(filtered.profit_factor >= 1.0).sum()}")
    print(f"  Indicadores con PF ≥ 1.2:   {(filtered.profit_factor >= 1.2).sum()}")
    print(f"  Indicadores con PF ≥ 1.5:   {(filtered.profit_factor >= 1.5).sum()}")


def main():
    args = parse_args()
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
