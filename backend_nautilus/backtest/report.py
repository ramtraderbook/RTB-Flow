"""DEPRECATED — DO NOT USE for the canonical Nautilus backtest report.

F10: this ``ReportGenerator`` has ZERO importers in the canonical path. The live
Nautilus report is built by ``scripts/run_backtest_nautilus.py::_build_report_text``
(+ ``_save_outputs`` for trades.json / metrics.json / equity.json), NOT here. This
module is stale and its ``_build_report_text`` does NOT carry the current fields
(liquidated / floor-masked / funding / reconciliation banners). Left in place only
to avoid churn; if you need to change the report, change the runner's builder. Do
not resurrect this class without wiring it into the canonical pipeline first.
"""

import os
import json
import csv
from datetime import datetime, timezone
from typing import List, TYPE_CHECKING

if TYPE_CHECKING:
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.backtest.simulator import SimulatedTrade


class ReportGenerator:
    """Genera reportes de backtest en múltiples formatos."""

    def __init__(self, config: "BacktestConfig"):
        self.config = config

    def generate(
        self,
        metrics: dict,
        trades: List["SimulatedTrade"],
        equity_curve: List[dict],
        strategy_name: str,
    ) -> str:
        """Genera reporte completo y guarda archivos. Retorna path del directorio."""

        # Crear directorio de resultados
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")  # wall-clock-ok: filesystem/report naming timestamp, not decision path
        safe_name = strategy_name.replace(" ", "_").lower()
        result_dir = os.path.join(
            self.config.output_dir,
            f"backtest_{ts}_{safe_name}"
        )
        os.makedirs(result_dir, exist_ok=True)

        # Generar texto del reporte
        report_text = self._build_report_text(metrics, strategy_name)

        # Guardar archivos
        if self.config.verbose:
            print(report_text)

        # 1. report.txt
        with open(os.path.join(result_dir, "report.txt"), "w", encoding="utf-8") as f:
            f.write(report_text)

        # 2. summary.json
        with open(os.path.join(result_dir, "summary.json"), "w", encoding="utf-8") as f:
            json.dump(metrics, f, indent=2, default=str)

        # 3. trades.csv
        if self.config.save_trades and trades:
            trades_path = os.path.join(result_dir, "trades.csv")
            with open(trades_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=trades[0].to_dict().keys())
                writer.writeheader()
                for t in trades:
                    writer.writerow(t.to_dict())

        # 4. equity_curve.csv
        if self.config.save_equity_curve and equity_curve:
            eq_path = os.path.join(result_dir, "equity_curve.csv")
            with open(eq_path, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=equity_curve[0].keys())
                writer.writeheader()
                writer.writerows(equity_curve)

        return result_dir

    def _build_report_text(self, metrics: dict, strategy_name: str) -> str:
        """Construye el texto formateado del reporte."""
        cfg = self.config

        def fmt(v, decimals=2, prefix="$", sign=False):
            """Formatea un número con separador de miles y coma decimal (estilo ES)."""
            if v is None:
                return "N/A"
            try:
                formatted = f"{abs(v):,.{decimals}f}".replace(",", "X").replace(".", ",").replace("X", ".")
                if sign and v >= 0:
                    return f"+{prefix}{formatted}"
                elif v < 0:
                    return f"-{prefix}{formatted}"
                return f"{prefix}{formatted}"
            except (TypeError, ValueError):
                return str(v)

        def fmt_pct(v, sign=False):
            if v is None:
                return "N/A"
            s = "+" if sign and v >= 0 else ("-" if v < 0 else "")
            return f"{s}{abs(v):.2f}%"

        def fmt_ratio(v):
            if v is None or v == 0:
                return "0,00"
            if v == float('inf'):
                return "inf"
            return f"{v:.2f}".replace(".", ",")

        m = metrics

        lines = [
            "=" * 56,
            "RTB-Flow v1.0 -- REPORTE DE BACKTEST",
            "=" * 56,
            f"Estrategia: {strategy_name}",
            f"Periodo:    {cfg.date_from} -> {cfg.date_to}",
            f"Modo:       {cfg.mode.upper()}",
            f"Capital:    ${cfg.initial_capital:,.2f} USDT | Leverage: {cfg.leverage}x",
            f"Fees:       Entry {cfg.entry_fee_type} ({(cfg.maker_fee if cfg.entry_fee_type == 'maker' else cfg.taker_fee)*100:.3f}%) + Exit {cfg.exit_fee_type} ({(cfg.maker_fee if cfg.exit_fee_type == 'maker' else cfg.taker_fee)*100:.3f}%)",
            f"Slippage:   {cfg.slippage_pct:.3f}%",
            "-" * 30 + " RESULTADO " + "-" * 15,
            f"Capital final:  ${m['final_capital']:,.2f}",
            f"PnL Total:      {fmt(m['total_pnl'], sign=True)} ({fmt_pct(m['total_pnl_pct'], sign=True)})",
            f"Total trades:   {m['total_trades']}",
            f"Total fees:     ${m['total_fees']:,.2f}",
            "-" * 30 + " WIN/LOSS " + "-" * 16,
            f"Win Rate:       {m['win_rate']:.1f}%",
            f"Winners:        {m['winners']} | Losers: {m['losers']}",
            f"Profit Factor:  {fmt_ratio(m['profit_factor'])}",
            f"Avg Win:        ${m['avg_win']:+,.2f}",
            f"Avg Loss:       ${m['avg_loss']:,.2f}",
            f"Expectancy:     ${m['expectancy']:+,.2f} por trade",
            f"Avg R:R:        {m['avg_rr']:.2f}",
            "-" * 30 + " RIESGO " + "-" * 18,
            f"Max Drawdown:   {fmt_pct(-m['max_drawdown_pct'])} (-${m['max_drawdown_abs']:,.2f})",
            f"Max Wins consec.:   {m['max_consecutive_wins']}",
            f"Max Loss consec.:   {m['max_consecutive_losses']}",
            "-" * 30 + " RATIOS " + "-" * 18,
            f"Sharpe:   {m['sharpe_ratio']:.2f}",
            f"Sortino:  {m['sortino_ratio']:.2f}",
            f"SQN:      {m['sqn']:.2f}",
            f"Calmar:   {m['calmar_ratio']:.2f}",
        ]

        # Ejecucion — ATIT (avg + mediana) y slippage adverso taker (solo native).
        # La mediana se muestra siempre (universal); el slippage solo cuando el
        # camino native lo computo (execution_quality presente con datos).
        atit_avg = m.get("avg_duration_seconds") or 0
        atit_med = m.get("median_duration_seconds") or 0
        lat = m.get("latency_model_ms")
        if atit_avg or atit_med or lat is not None:
            lines.append("-" * 29 + " EJECUCION " + "-" * 16)
        if atit_avg or atit_med:
            lines.append(f"ATIT (avg/med): {atit_avg:,.0f}s / {atit_med:,.0f}s")
        if lat is not None:
            base = lat.get("base", 0) or 0
            note = "baseline optimista (0ms)" if base == 0 else "modelada"
            lines.append(f"Latencia:       {base:.0f}ms ({note})")
        eq = m.get("execution_quality")
        if eq and eq.get("trades_with_slippage"):
            lines.append(
                f"Slippage adverso (bps): entrada {eq['avg_entry_slippage_bps']:+.1f} | "
                f"salida {eq['avg_exit_slippage_bps']:+.1f} | "
                f"roundtrip {eq['avg_roundtrip_slippage_bps']:+.1f}"
            )
            lines.append(
                f"Peor entrada: {eq['worst_entry_slippage_bps']:+.1f} bps | "
                f"Salidas parciales: {eq['partial_exit_rate_pct']:.0f}%"
            )

        # Por Convergence Score
        if m.get("by_convergence_score"):
            lines.append("-" * 25 + " POR CONVERGENCE SCORE " + "-" * 9)
            for cs, data in sorted(m["by_convergence_score"].items()):
                lines.append(
                    f"CS {cs}: {data['trades']:2d} trades | WR {data['win_rate']:.1f}% | "
                    f"PnL ${data['total_pnl']:+,.2f}"
                )

        # Por razon de salida
        if m.get("by_exit_reason"):
            lines.append("-" * 25 + " POR RAZON DE SALIDA " + "-" * 10)
            for reason, data in m["by_exit_reason"].items():
                lines.append(
                    f"{reason:<15} {data['count']:3d} trades | WR {data['win_rate']:.0f}% | "
                    f"PnL ${data['total_pnl']:+,.2f}"
                )

        lines.append("=" * 56)

        return "\n".join(lines)

    @staticmethod
    def build_comparison_table(results: List[dict]) -> str:
        """Construye tabla comparativa de multiples estrategias."""
        if not results:
            return ""

        lines = [
            "=" * 80,
            "COMPARATIVA DE ESTRATEGIAS",
            "=" * 80,
            f"{'Estrategia':<30} {'Trades':>6} {'WR':>7} {'PF':>6} {'PnL':>10} {'MaxDD':>8} {'Sharpe':>7}",
            "-" * 80,
        ]

        for r in results:
            m = r["metrics"]
            pf = m["profit_factor"]
            pf_str = f"{pf:.2f}" if pf != float('inf') else "inf"
            lines.append(
                f"{r['strategy_name']:<30} "
                f"{m['total_trades']:>6} "
                f"{m['win_rate']:>6.1f}% "
                f"{pf_str:>6} "
                f"{m['total_pnl']:>+10.2f} "
                f"{-m['max_drawdown_pct']:>7.1f}% "
                f"{m['sharpe_ratio']:>7.2f}"
            )

        lines.append("=" * 80)
        return "\n".join(lines)
