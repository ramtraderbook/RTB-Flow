#!/usr/bin/env python3
"""CLI for RTB-Flow Nautilus backtester (single-strategy, precise mode).

Mirrors the interface of scripts/run_backtest.py but uses the Nautilus
engine (backend_nautilus/) instead of the legacy engine (backend/).

Usage:
    python scripts/run_backtest_nautilus.py \\
        --strategy 05152026_diagnostic_vwap_tap_fidelity \\
        --from 2026-03-10 --to 2026-03-10

    python scripts/run_backtest_nautilus.py \\
        --strategy 05142026_test_generator_manual_vah_position_only \\
        --from 2026-03-01 --to 2026-03-15 \\
        --capital 1000 --leverage 10 --verbose

Notes:
  - Mode is always "precise" (aggTrades tick-by-tick). fast/full not supported yet.
  - Single-strategy only. Multi-strategy concurrent runs are deferred (known debt).
  - The Nautilus venv must be on PATH or specified via PYTHON env var.
    Recommended: run directly with .venv-nautilus/Scripts/python.exe
"""

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

# ── Path setup ─────────────────────────────────────────────────────────────────
# Project root (RTB-Flow-v1.0)
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)

# Nautilus worktree root — only needed so nautilus_trader (installed in .venv-nautilus)
# is on sys.path. backend_nautilus itself lives in PROJECT_ROOT.
NAUTILUS_ROOT = "C:/Users/ramir/Desktop/RTB-Flow-nautilus"

# Insert PROJECT_ROOT first so backend_nautilus from RTB-Flow-v1.0 wins over any
# backend_nautilus that might exist in the nautilus worktree (CWD = worktree adds
# '' which resolves to the worktree dir). Insert both explicitly, PROJECT_ROOT first.
for _p in [NAUTILUS_ROOT, PROJECT_ROOT]:
    if _p in sys.path:
        sys.path.remove(_p)
sys.path.insert(0, NAUTILUS_ROOT)
sys.path.insert(0, PROJECT_ROOT)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="RTB-Flow v1.0 — Nautilus Backtester (precise mode, single-strategy)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Run diagnostic strategy for one day
  python scripts/run_backtest_nautilus.py \\
      --strategy 05152026_diagnostic_vwap_tap_fidelity \\
      --from 2026-03-10 --to 2026-03-10

  # Run with custom capital/leverage over a week
  python scripts/run_backtest_nautilus.py \\
      --strategy 05142026_test_generator_manual_vah_position_only \\
      --from 2026-03-10 --to 2026-03-15 \\
      --capital 1000 --leverage 10 --verbose

  # Save output to a custom directory
  python scripts/run_backtest_nautilus.py \\
      --strategy momentum_long \\
      --from 2026-03-01 --to 2026-03-31 \\
      --output results/my_run/

NOTE: Must be run with .venv-nautilus Python:
  C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \\
      scripts/run_backtest_nautilus.py ...
        """,
    )

    parser.add_argument(
        "--strategy",
        required=True,
        help="Strategy YAML name (without extension). Required.",
    )
    parser.add_argument(
        "--from", dest="date_from", required=True,
        help="Start date YYYY-MM-DD (inclusive).",
    )
    parser.add_argument(
        "--to", dest="date_to", required=True,
        help="End date YYYY-MM-DD (inclusive).",
    )
    parser.add_argument(
        "--mode", choices=["precise"], default="precise",
        help="Backtest mode. Only 'precise' (aggTrades) supported. Default: precise.",
    )
    parser.add_argument(
        "--capital", type=float, default=500.0,
        help="Initial capital in USDT. Default: 500.",
    )
    parser.add_argument(
        "--leverage", type=int, default=5,
        help="Leverage. Default: 5.",
    )
    parser.add_argument(
        "--slippage-pct", type=float, default=0.01,
        help="Slippage percentage per trade. Default: 0.01.",
    )
    parser.add_argument(
        "--fees-pct", type=float, default=0.055,
        help="Taker fee percentage. Default: 0.055 (Binance futures taker).",
    )
    parser.add_argument(
        "--symbol", default="btcusdt",
        help="Symbol in lowercase. Default: btcusdt.",
    )
    parser.add_argument(
        "--data-dir", default=os.path.join(PROJECT_ROOT, "data"),
        help="Historical data directory. Default: <project_root>/data.",
    )
    parser.add_argument(
        "--strategies-dir",
        default=os.path.join(PROJECT_ROOT, "backend", "signals", "strategies"),
        help="YAML strategies directory. Default: backend/signals/strategies/.",
    )
    parser.add_argument(
        "--output", default=None,
        help="Output directory. Default: results/nautilus_<timestamp>/.",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Enable detailed logging and progress output.",
    )
    parser.add_argument(
        "--info", action="store_true",
        help="Show available aggTrades data and exit.",
    )

    return parser.parse_args()


# ── Validation helpers ─────────────────────────────────────────────────────────

def _find_strategy_file(strategies_dir: str, name: str) -> str:
    """Return path to YAML file for strategy name, or exit with error."""
    for ext in (".yaml", ".yml"):
        path = os.path.join(strategies_dir, f"{name}{ext}")
        if os.path.exists(path):
            return path
    # List available
    available = sorted(
        f.replace(".yaml", "").replace(".yml", "")
        for f in os.listdir(strategies_dir)
        if f.endswith((".yaml", ".yml"))
    )
    print(f"Error: strategy '{name}' not found in {strategies_dir}")
    print(f"Available: {available}")
    sys.exit(1)


def _parse_date(s: str) -> datetime:
    try:
        return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        print(f"Error: invalid date '{s}'. Use YYYY-MM-DD format.")
        sys.exit(1)


def _date_range_ms(date_from: str, date_to: str) -> list[tuple[str, int]]:
    """Return list of (YYYY-MM-DD, replay_start_ms) for each day in [from, to]."""
    from datetime import timedelta
    dt = _parse_date(date_from)
    dt_end = _parse_date(date_to)
    result = []
    while dt <= dt_end:
        day_str = dt.strftime("%Y-%m-%d")
        start_ms = int(dt.timestamp() * 1000)
        result.append((day_str, start_ms))
        dt += timedelta(days=1)
    return result


def _check_data_available(data_dir: str, symbol: str, days: list[tuple]) -> list[str]:
    """Return list of days that are missing aggTrades parquet files."""
    missing = []
    for day_str, _ in days:
        path = os.path.join(data_dir, symbol, "aggTrades", f"{day_str}.parquet")
        if not os.path.exists(path):
            missing.append(day_str)
    return missing


def _show_info(data_dir: str, symbol: str) -> None:
    """Print available aggTrades date range."""
    agg_dir = os.path.join(data_dir, symbol, "aggTrades")
    if not os.path.isdir(agg_dir):
        print(f"No aggTrades directory found at: {agg_dir}")
        return
    files = sorted(
        f.replace(".parquet", "")
        for f in os.listdir(agg_dir)
        if f.endswith(".parquet")
    )
    if not files:
        print(f"No aggTrades parquet files found in: {agg_dir}")
        return
    total_mb = sum(
        os.path.getsize(os.path.join(agg_dir, f"{d}.parquet")) / 1024 / 1024
        for d in files
        if os.path.exists(os.path.join(agg_dir, f"{d}.parquet"))
    )
    print(f"\nAggTrades available for {symbol.upper()}:")
    print(f"  Range: {files[0]} -> {files[-1]}")
    print(f"  Days:  {len(files)}")
    print(f"  Size:  {total_mb:.1f} MB")
    print()


# ── Output helpers ─────────────────────────────────────────────────────────────

def _make_output_dir(output_arg: Optional[str], strategy_name: str) -> str:
    if output_arg:
        out_dir = output_arg
    else:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        safe = strategy_name.replace(" ", "_").lower()
        out_dir = os.path.join(PROJECT_ROOT, "results", f"nautilus_{ts}_{safe}")
    os.makedirs(out_dir, exist_ok=True)
    return out_dir


def _save_outputs(
    out_dir: str,
    strategy_name: str,
    date_from: str,
    date_to: str,
    capital: float,
    leverage: int,
    slippage_pct: float,
    fees_pct: float,
    trades: list,
    metrics: dict,
    equity_curve: list,
) -> None:
    """Persist trades.json, metrics.json, equity.json, report.txt."""

    # trades.json
    with open(os.path.join(out_dir, "trades.json"), "w", encoding="utf-8") as f:
        json.dump(trades, f, indent=2, default=str)

    # metrics.json
    with open(os.path.join(out_dir, "metrics.json"), "w", encoding="utf-8") as f:
        json.dump(metrics, f, indent=2, default=str)

    # equity.json
    with open(os.path.join(out_dir, "equity.json"), "w", encoding="utf-8") as f:
        json.dump(equity_curve, f, indent=2, default=str)

    # report.txt
    report = _build_report_text(
        strategy_name=strategy_name,
        date_from=date_from,
        date_to=date_to,
        capital=capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        fees_pct=fees_pct,
        metrics=metrics,
        trades=trades,
    )
    with open(os.path.join(out_dir, "report.txt"), "w", encoding="utf-8") as f:
        f.write(report)


def _build_report_text(
    strategy_name: str,
    date_from: str,
    date_to: str,
    capital: float,
    leverage: int,
    slippage_pct: float,
    fees_pct: float,
    metrics: dict,
    trades: list,
) -> str:
    """Build human-readable report text."""

    def fmt_pct(v, sign=False):
        if v is None:
            return "N/A"
        s = "+" if sign and v >= 0 else ("-" if v < 0 else "")
        return f"{s}{abs(v):.2f}%"

    def fmt_ratio(v):
        if v is None or v == 0:
            return "0.00"
        if v == float("inf"):
            return "inf"
        return f"{v:.2f}"

    m = metrics
    lines = [
        "=" * 60,
        "RTB-Flow v1.0 -- Nautilus Backtester Report",
        "=" * 60,
        f"Strategy:   {strategy_name}",
        f"Period:     {date_from} -> {date_to}",
        f"Mode:       PRECISE (aggTrades tick-by-tick)",
        f"Engine:     backend_nautilus (NautilusTrader)",
        f"Capital:    ${capital:,.2f} USDT | Leverage: {leverage}x",
        f"Fees:       Taker {fees_pct:.3f}% | Slippage: {slippage_pct:.3f}%",
        "-" * 30 + " RESULT " + "-" * 22,
        f"Final capital:  ${m.get('final_capital', capital):,.2f}",
        f"PnL Total:      ${m.get('total_pnl', 0):+,.2f}  ({fmt_pct(m.get('total_pnl_pct', 0), sign=True)})",
        f"Total trades:   {m.get('total_trades', 0)}",
        f"Total fees:     ${m.get('total_fees', 0):,.2f}",
        "-" * 30 + " WIN/LOSS " + "-" * 20,
        f"Win Rate:       {m.get('win_rate', 0):.1f}%",
        f"Winners:        {m.get('winners', 0)} | Losers: {m.get('losers', 0)}",
        f"Profit Factor:  {fmt_ratio(m.get('profit_factor', 0))}",
        f"Avg Win:        ${m.get('avg_win', 0):+,.2f}",
        f"Avg Loss:       ${m.get('avg_loss', 0):,.2f}",
        f"Expectancy:     ${m.get('expectancy', 0):+,.2f} per trade",
        f"Avg R:R:        {m.get('avg_rr', 0):.2f}",
        "-" * 30 + " RISK " + "-" * 24,
        f"Max Drawdown:   {fmt_pct(-m.get('max_drawdown_pct', 0))}",
        f"Max DD ($):     ${m.get('max_drawdown_abs', 0):,.2f}",
        f"Max wins consec.:  {m.get('max_consecutive_wins', 0)}",
        f"Max loss consec.:  {m.get('max_consecutive_losses', 0)}",
        "-" * 30 + " RATIOS " + "-" * 22,
        f"Sharpe:  {fmt_ratio(m.get('sharpe_ratio', 0))}",
        f"Sortino: {fmt_ratio(m.get('sortino_ratio', 0))}",
        f"SQN:     {fmt_ratio(m.get('sqn', 0))}",
        f"Calmar:  {fmt_ratio(m.get('calmar_ratio', 0))}",
    ]

    # By exit reason
    by_exit = m.get("by_exit_reason", {})
    if by_exit:
        lines.append("-" * 28 + " BY EXIT REASON " + "-" * 16)
        for reason, data in sorted(by_exit.items()):
            lines.append(
                f"  {reason:<20} {data['count']:3d} trades | "
                f"WR {data['win_rate']:.0f}% | PnL ${data['total_pnl']:+,.2f}"
            )

    # By market mode
    by_mode = m.get("by_market_mode", {})
    if by_mode:
        lines.append("-" * 28 + " BY MARKET MODE " + "-" * 16)
        for mode, data in sorted(by_mode.items()):
            lines.append(
                f"  {mode:<20} {data['trades']:3d} trades | "
                f"WR {data['win_rate']:.0f}% | PnL ${data['total_pnl']:+,.2f}"
            )

    lines.append("=" * 60)
    return "\n".join(lines)


# ── Main ───────────────────────────────────────────────────────────────────────

def main() -> None:
    args = parse_args()

    # ── Info mode ─────────────────────────────────────────────────────────────
    if args.info:
        _show_info(args.data_dir, args.symbol)
        sys.exit(0)

    # ── Logging ───────────────────────────────────────────────────────────────
    log_level = logging.DEBUG if args.verbose else logging.WARNING
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    # ── Validate strategy ─────────────────────────────────────────────────────
    _find_strategy_file(args.strategies_dir, args.strategy)  # exits if not found

    # ── Validate dates ─────────────────────────────────────────────────────────
    days = _date_range_ms(args.date_from, args.date_to)
    if not days:
        print(f"Error: date range [{args.date_from}, {args.date_to}] is empty.")
        sys.exit(1)

    # ── Check data availability ────────────────────────────────────────────────
    missing = _check_data_available(args.data_dir, args.symbol, days)
    if missing:
        # Skip missing days but warn — don't abort (partial range might be intentional)
        print(
            f"Warning: {len(missing)} day(s) missing aggTrades: {missing[:5]}"
            + ("..." if len(missing) > 5 else "")
        )
        available_days = [(d, ms) for d, ms in days if d not in missing]
        if not available_days:
            print("Error: no aggTrades data available for the requested range.")
            print(f"Run: python scripts/run_backtest_nautilus.py --info")
            sys.exit(1)
        days = available_days

    # ── Nautilus imports ───────────────────────────────────────────────────────
    try:
        import pandas as pd
        from nautilus_trader.model.identifiers import InstrumentId
        from backend_nautilus.backtest.config import BacktestConfig
        from backend_nautilus.backtest.engine_runner import (
            build_registry_and_actors,
            build_strategy,
            run_replay_loop,
        )
        from backend_nautilus.backtest.metrics import BacktestMetrics
    except ImportError as exc:
        print(f"Error: cannot import Nautilus dependencies: {exc}")
        print(
            "Make sure you are running with the Nautilus venv:\n"
            "  C:/Users/ramir/Desktop/RTB-Flow-nautilus/"
            ".venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py ..."
        )
        sys.exit(1)

    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    DATA_DIR = Path(args.data_dir)

    # ── BacktestConfig ─────────────────────────────────────────────────────────
    config = BacktestConfig(
        strategy_file=args.strategies_dir,
        strategy_name=args.strategy,
        date_from=args.date_from,
        date_to=args.date_to,
        mode=args.mode,
        initial_capital=args.capital,
        leverage=args.leverage,
        slippage_pct=args.slippage_pct,
        taker_fee=args.fees_pct / 100.0,
        data_dir=str(DATA_DIR),
        verbose=args.verbose,
    )

    if args.verbose:
        print(f"\n[Nautilus] Strategy:  {args.strategy}")
        print(f"[Nautilus] Period:    {args.date_from} -> {args.date_to} ({len(days)} day(s))")
        print(f"[Nautilus] Capital:   ${args.capital:,.2f} | Leverage: {args.leverage}x")
        print(f"[Nautilus] Fees:      {args.fees_pct:.3f}% taker | Slippage: {args.slippage_pct:.3f}%")
        print()

    # ── Day-by-day replay ─────────────────────────────────────────────────────
    # We re-initialize actors per day to maintain clean state boundaries.
    # Cross-day warmup state (kline seeds) is re-applied each time — this is
    # consistent with how the master backtester handles daily chunks.
    #
    # Known limitation (documented): multi-day runs accumulate capital across
    # days correctly, but indicator warm-up starts fresh per-day. For longer
    # ranges (multiple weeks), the first ~4H of each day has partial warm-up
    # for some indicators (same as master precise mode behavior).

    all_trades = []
    all_equity = []
    final_capital = args.capital
    running_capital = args.capital  # track across days

    for day_idx, (day_str, replay_start_ms) in enumerate(days):
        agg_path = DATA_DIR / args.symbol / "aggTrades" / f"{day_str}.parquet"

        if args.verbose:
            print(f"[Nautilus] Day {day_idx+1}/{len(days)}: {day_str}", flush=True)

        df = pd.read_parquet(str(agg_path))
        df = df.sort_values("timestamp").reset_index(drop=True)

        if args.verbose:
            print(f"[Nautilus]   Loaded {len(df):,} trades", flush=True)

        # Per-day config with current capital
        day_config = BacktestConfig(
            strategy_file=args.strategies_dir,
            strategy_name=args.strategy,
            date_from=day_str,
            date_to=day_str,
            mode=args.mode,
            initial_capital=running_capital,
            leverage=args.leverage,
            slippage_pct=args.slippage_pct,
            taker_fee=args.fees_pct / 100.0,
            data_dir=str(DATA_DIR),
            verbose=args.verbose,
        )

        try:
            registry, actors_with_bar, actors_tick = build_registry_and_actors(
                data_dir=DATA_DIR,
                replay_start_ms=replay_start_ms,
                instrument_id=INSTRUMENT_ID,
                trader_id=f"CLI-{day_str}",
                verbose=args.verbose,
            )

            build_strategy(
                registry=registry,
                instrument_id=INSTRUMENT_ID,
                strategies_dir=args.strategies_dir,
                backtest_config=day_config,
                actors_with_bar=actors_with_bar,
                actors_tick=actors_tick,
            )

            strat = actors_with_bar[-1]  # strategy is last

            result = run_replay_loop(
                df_trades=df,
                actors_with_bar=actors_with_bar,
                actors_tick=actors_tick,
                instrument_id=INSTRUMENT_ID,
                strategy=strat,
                verbose=args.verbose,
            )

        except Exception as exc:
            print(f"[Nautilus] ERROR on day {day_str}: {exc}")
            if args.verbose:
                import traceback
                traceback.print_exc()
            sys.exit(1)

        all_trades.extend(result.trade_history)
        all_equity.extend(result.equity_curve)
        running_capital = result.final_capital
        final_capital = running_capital

        if args.verbose:
            day_trades = result.trade_history
            day_pnl = sum(t.get("pnl_net", 0) for t in day_trades)
            print(
                f"[Nautilus]   {day_str}: {len(day_trades)} trades | "
                f"PnL ${day_pnl:+,.2f} | Capital ${running_capital:,.2f}",
                flush=True,
            )

    # ── Metrics ───────────────────────────────────────────────────────────────
    # BacktestMetrics.calculate() expects SimulatedTrade objects with .is_winner,
    # .pnl_net, etc. We have dicts — build a lightweight proxy.
    class _TProxy:
        """Lightweight SimulatedTrade proxy from dict for BacktestMetrics."""
        __slots__ = (
            "pnl_net", "is_winner", "entry_fee", "exit_fee",
            "convergence_score", "market_mode", "exit_reason",
            "duration_seconds",
        )

        def __init__(self, d: dict):
            self.pnl_net = d.get("pnl_net", 0.0) or 0.0
            self.is_winner = self.pnl_net > 0
            self.entry_fee = d.get("entry_fee") or 0.0
            self.exit_fee = d.get("exit_fee") or 0.0
            self.convergence_score = d.get("convergence_score", 0) or 0
            self.market_mode = d.get("market_mode") or ""
            self.exit_reason = d.get("exit_reason") or ""
            self.duration_seconds = d.get("duration_seconds")

    proxies = [_TProxy(t) for t in all_trades]
    metrics = BacktestMetrics.calculate(
        trades=proxies,
        initial_capital=args.capital,
        equity_curve=all_equity,
    )
    metrics["final_capital"] = final_capital

    # ── Output ────────────────────────────────────────────────────────────────
    out_dir = _make_output_dir(args.output, args.strategy)
    _save_outputs(
        out_dir=out_dir,
        strategy_name=args.strategy,
        date_from=args.date_from,
        date_to=args.date_to,
        capital=args.capital,
        leverage=args.leverage,
        slippage_pct=args.slippage_pct,
        fees_pct=args.fees_pct,
        trades=all_trades,
        metrics=metrics,
        equity_curve=all_equity,
    )

    # ── Summary ───────────────────────────────────────────────────────────────
    m = metrics
    print(f"\n{'='*60}")
    print(f"RTB-Flow Nautilus Backtester — Result")
    print(f"{'='*60}")
    print(f"  Strategy:      {args.strategy}")
    print(f"  Period:        {args.date_from} -> {args.date_to}")
    print(f"  Trades:        {m.get('total_trades', 0)}")
    print(f"  Win Rate:      {m.get('win_rate', 0):.1f}%")
    print(f"  Profit Factor: {m.get('profit_factor', 0):.2f}")
    pnl = m.get("total_pnl", 0)
    pnl_pct = m.get("total_pnl_pct", 0)
    print(f"  PnL Net:       ${pnl:+,.2f}  ({pnl_pct:+.1f}%)")
    print(f"  Max Drawdown:  {m.get('max_drawdown_pct', 0):.1f}%")
    print(f"  Sharpe:        {m.get('sharpe_ratio', 0):.2f}")
    print(f"\n  Output:        {out_dir}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    main()
