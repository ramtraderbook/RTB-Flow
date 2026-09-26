#!/usr/bin/env python3
"""Auditoría de edge por indicador del motor legacy — RETIRADA (LB-05).

Este script era el arnés de diagnóstico del motor legacy: generaba
estrategias mínimas mono-trigger, las backtesteba vía
``backend.backtest.replay`` / ``backend.backtest.config`` y rankeaba por
Profit Factor + Expectancy. Ese motor está retirado (ver
docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md): ejecutar este script imprime el
contrato de retiro (JSON en stderr) y sale con código 2.

El edge se valida hoy con el motor Nautilus (canónico):
``scripts/run_backtest_nautilus.py`` (Cribado con ``--use-nautilus-cache``
para filtrar candidatos por señales; Replay Nautilus para PnL fiel).

Se conserva ``compute_per_strategy_metrics`` — seam pura CSV→DataFrame sin
dependencia del motor retirado — porque está pinneada por
``backend_nautilus/tests/test_audit_indicator_edge_sl_hits_fix4.py``.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd


def compute_per_strategy_metrics(trades_csv: str) -> pd.DataFrame:
    """Per-strategy metrics from a legacy trades.csv (pure pandas seam).

    Kept (not engine-dependent) because it is pinned by
    backend_nautilus/tests/test_audit_indicator_edge_sl_hits_fix4.py.
    """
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


if __name__ == "__main__":
    from backend.backtest.retirement import emit_cli_refusal

    sys.exit(
        emit_cli_refusal(
            stream=sys.stderr,
            extra=(
                "Este arnés de diagnóstico del motor legacy está retirado; "
                "usa scripts/run_backtest_nautilus.py."
            ),
        )
    )
