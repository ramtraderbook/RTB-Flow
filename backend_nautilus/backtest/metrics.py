from __future__ import annotations
import math
from typing import Any, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from backend_nautilus.backtest.simulator import SimulatedTrade


class BacktestMetrics:
    """Calcula métricas completas de rendimiento de un backtest."""

    @staticmethod
    def event_ledger_trade_proxy(trade: dict[str, Any]):
        """Return a SimulatedTrade-like proxy for native event-ledger trades."""

        class _EventLedgerTradeProxy:
            __slots__ = (
                "pnl_net",
                "is_winner",
                "entry_fee",
                "exit_fee",
                "convergence_score",
                "market_mode",
                "exit_reason",
                "duration_seconds",
            )

            def __init__(self, source: dict[str, Any]) -> None:
                self.pnl_net = BacktestMetrics._safe_float(
                    source.get("pnl_net", source.get("realized_pnl"))
                )
                self.is_winner = self.pnl_net > 0
                self.entry_fee = BacktestMetrics._safe_float(source.get("entry_fee"))
                self.exit_fee = BacktestMetrics._safe_float(source.get("exit_fee"))
                self.convergence_score = source.get("convergence_score", 0) or 0
                self.market_mode = source.get("market_mode") or ""
                self.exit_reason = source.get("exit_reason") or ""
                self.duration_seconds = source.get("duration_seconds")

        return _EventLedgerTradeProxy(trade)

    @staticmethod
    def calculate_from_event_ledger(
        trades: List[dict[str, Any]],
        initial_capital: float,
        equity_curve: List[dict],
    ) -> dict:
        """Calculate metrics from Nautilus-native event-ledger trade dicts."""
        # BUG 3 (fidelity): exclude ledger rows that carry no realized PnL. The
        # end-of-data synthetic close (exit_source="native_end_of_data_synthetic",
        # exit_reason="END_OF_DATA") is written as status="CLOSED" but with
        # pnl_net=None so it stays auditable in trades.json — it MUST NOT count in
        # trade stats. _safe_float(None) -> 0.0 would otherwise book it as a $0
        # LOSING trade (is_winner = 0.0 > 0 -> False), contaminating total_trades,
        # win_rate, avg_loss, sharpe, sortino and total_fees. total_pnl is
        # equity-based and is unaffected either way. Bounded to <=1 row/backtest
        # (the last open position at end-of-data) but can flip a borderline finalist.
        #
        # HARDENING: the ORIGINAL filter relied SOLELY on pnl_net being None,
        # which today always coincides with the synthetic close but is an
        # incidental, not intentional, signal — a future exit leg could
        # legitimately write pnl_net=None for an unrelated reason and would
        # then be silently (and correctly, per the fallback below) dropped
        # with no explicit record of WHY. The explicit
        # exit_source="native_end_of_data_synthetic" marker is now the
        # PRIMARY signal (self-documenting intent); pnl_net is None remains a
        # defensive fallback so any row with no real PnL — marked or not —
        # never gets scored as a phantom $0 trade.
        _EOD_SYNTHETIC_MARKER = "native_end_of_data_synthetic"
        scored = [
            t for t in trades
            if t.get("exit_source") != _EOD_SYNTHETIC_MARKER
            and t.get("pnl_net", t.get("realized_pnl")) is not None
        ]
        proxies = [BacktestMetrics.event_ledger_trade_proxy(t) for t in scored]
        metrics = BacktestMetrics.calculate(proxies, initial_capital, equity_curve)
        # JD-R2 item 1: separate concerns. WIN/LOSS/count/ratio stats score only
        # rows with a real PnL (above). But real fees on None-PnL rows (the EOD
        # synthetic close) WERE actually charged to the account/equity, so they
        # belong in total_fees — otherwise total_fees under-reports by that <=1-row
        # entry fee and is inconsistent with the equity-based total_pnl (which
        # already reflects the fee). Sum fees across ALL rows, not just scored.
        metrics["total_fees"] = sum(
            BacktestMetrics._safe_float(t.get("entry_fee"))
            + BacktestMetrics._safe_float(t.get("exit_fee"))
            for t in trades
        )
        metrics["_source"] = "event_ledger"
        return metrics

    @staticmethod
    def calculate(
        trades: List["SimulatedTrade"],
        initial_capital: float,
        equity_curve: List[dict],
    ) -> dict:
        """Calcula todas las métricas.

        Retorna dict con todas las métricas detalladas.
        """
        if not trades:
            return BacktestMetrics._empty_metrics(initial_capital)

        final_capital = equity_curve[-1]["equity"] if equity_curve else initial_capital
        total_pnl = final_capital - initial_capital
        total_pnl_pct = total_pnl / initial_capital * 100

        winners = [t for t in trades if t.is_winner]
        losers = [t for t in trades if not t.is_winner]

        total_trades = len(trades)
        win_count = len(winners)
        loss_count = len(losers)
        win_rate = win_count / total_trades * 100 if total_trades > 0 else 0

        # Profit metrics
        gross_profit = sum(t.pnl_net for t in winners) if winners else 0
        gross_loss = abs(sum(t.pnl_net for t in losers)) if losers else 0
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else float('inf') if gross_profit > 0 else 0

        avg_win = gross_profit / win_count if win_count > 0 else 0
        avg_loss = -gross_loss / loss_count if loss_count > 0 else 0
        avg_trade = total_pnl / total_trades if total_trades > 0 else 0

        win_rate_decimal = win_rate / 100
        expectancy = (win_rate_decimal * avg_win) + ((1 - win_rate_decimal) * avg_loss)
        avg_rr = abs(avg_win / avg_loss) if avg_loss != 0 else 0

        # Rachas
        max_consecutive_wins = BacktestMetrics._max_streak(trades, wins=True)
        max_consecutive_losses = BacktestMetrics._max_streak(trades, wins=False)

        # Drawdown del equity curve
        max_drawdown_pct = 0.0
        max_drawdown_abs = 0.0
        if equity_curve:
            dd_points = [p for p in equity_curve if p["drawdown_pct"] < 0]
            if dd_points:
                # Worst-% drawdown point. The $ drawdown must use the running peak
                # AT that point (peak - equity), NOT the all-time-high peak —
                # otherwise it overstates the figure when the worst % drawdown
                # happened before the equity reached its high-water mark.
                max_dd_point = max(dd_points, key=lambda p: abs(p["drawdown_pct"]))
                max_drawdown_pct = abs(max_dd_point["drawdown_pct"])
                max_drawdown_abs = max_dd_point["peak"] - max_dd_point["equity"]

        # Duraciones
        durations = [t.duration_seconds for t in trades if t.duration_seconds is not None]
        avg_duration = sum(durations) / len(durations) if durations else 0

        winner_durations = [t.duration_seconds for t in winners if t.duration_seconds is not None]
        loser_durations = [t.duration_seconds for t in losers if t.duration_seconds is not None]
        avg_winner_duration = sum(winner_durations) / len(winner_durations) if winner_durations else 0
        avg_loser_duration = sum(loser_durations) / len(loser_durations) if loser_durations else 0

        # ATIT (Average Time in Trade) — median complements the mean because trade
        # durations are right-skewed (a few long holds inflate the average). A median
        # ATIT far below the mean is a tell that the strategy is capturing delayed
        # momentum on a few trades rather than the short-horizon flow it claims.
        median_duration = BacktestMetrics._median(durations)
        median_winner_duration = BacktestMetrics._median(winner_durations)
        median_loser_duration = BacktestMetrics._median(loser_durations)

        # Ratios
        returns = [t.pnl_net / initial_capital for t in trades]
        avg_return = sum(returns) / len(returns) if returns else 0

        if len(returns) > 1:
            variance = sum((r - avg_return) ** 2 for r in returns) / (len(returns) - 1)
            std_return = math.sqrt(variance)
        else:
            std_return = 0

        # Sharpe (anualizado, asumiendo 250 "trading days")
        sharpe = (avg_return / std_return) * math.sqrt(250) if std_return > 0 else 0

        # Sortino (solo downside)
        negative_returns = [r for r in returns if r < 0]
        if negative_returns:
            downside_variance = sum(r ** 2 for r in negative_returns) / len(negative_returns)
            downside_std = math.sqrt(downside_variance)
            sortino = (avg_return / downside_std) * math.sqrt(250) if downside_std > 0 else 0
        else:
            sortino = float('inf') if avg_return > 0 else 0

        # SQN
        n = min(total_trades, 100)
        sqn = (avg_return / std_return) * math.sqrt(n) if std_return > 0 and n > 0 else 0

        # Calmar
        calmar = total_pnl_pct / max_drawdown_pct if max_drawdown_pct > 0 else 0

        # Estancamiento — máximo de días sin un nuevo máximo de equity
        # Se mide desde el primer trade que cae del pico hasta el trade que hace nuevo máximo
        #
        # UNIT NOTE (fix r3): calculate() is SHARED across lanes that feed
        # DIFFERENT timestamp units:
        #   - Native path (YAMLSignalStrategy._record_native_equity_snapshot)
        #     writes Nautilus ts_event in NANOSECONDS (~1.7e18 today).
        #   - Compat/Cribado path (TradeSimulator.equity_curve) writes
        #     MILLISECONDS (~1.7e12 today; see simulator.py "timestamp ms").
        # A fixed ns divisor zeroed the ms lanes (÷1e6 under-report → ~0.0),
        # a fixed ms divisor blew up the ns lane by 1e6. Sniff the unit per
        # timestamp instead. Threshold rationale:
        #   - real ms epochs are ~1.7e12 today and stay < 1e13 until ~year 2287
        #     (grow ~3.15e10/yr), so real ms curves classify as ms;
        #   - real ns epochs are ~1.7e18 today and are always >> 1e17, so real
        #     ns curves classify as ns;
        #   - synthetic ns fixtures anchored near t=0 (e.g. the existing
        #     stagnation unit test, min nonzero = 1 day = 8.64e13 ns) also stay
        #     above 1e13, so they classify as ns.
        # 1e13 therefore cleanly separates every ms and ns curve we feed. Deltas
        # and starts use the same per-point divisor so mixed-unit curves never
        # occur in practice.
        _NS_PER_DAY = 86_400_000_000_000
        _MS_PER_DAY = 86_400_000
        _NS_THRESHOLD = 1e13

        def _per_day(ts: float) -> float:
            return _NS_PER_DAY if ts > _NS_THRESHOLD else _MS_PER_DAY

        max_stagnation_days = 0.0
        stagnation_start_ts = None
        for point in equity_curve:
            if point["drawdown_pct"] < 0:
                if stagnation_start_ts is None:
                    stagnation_start_ts = point["timestamp"]
                duration_days = (
                    point["timestamp"] - stagnation_start_ts
                ) / _per_day(point["timestamp"])
                if duration_days > max_stagnation_days:
                    max_stagnation_days = duration_days
            else:
                stagnation_start_ts = None

        # Comisiones
        total_fees = sum((t.entry_fee or 0) + (t.exit_fee or 0) for t in trades)

        # Desglose por Conviction Score
        by_cs: dict = {}
        for cs in range(1, 6):
            cs_trades = [t for t in trades if t.convergence_score == cs]
            if cs_trades:
                cs_winners = [t for t in cs_trades if t.is_winner]
                by_cs[str(cs)] = {
                    "trades": len(cs_trades),
                    "win_rate": len(cs_winners) / len(cs_trades) * 100,
                    "avg_pnl": sum(t.pnl_net for t in cs_trades) / len(cs_trades),
                    "total_pnl": sum(t.pnl_net for t in cs_trades),
                }

        # Desglose por razón de salida — incluye avg_pnl y avg_duration
        # para que el feedback al LLM pueda diagnosticar la firma del setup
        # (P3: "TP1 deja +0.55%, SL -0.40%, max_hold -0.05%" en lugar de
        # solo "PF 0.51 < 1.0").
        by_exit: dict = {}
        for reason in set(t.exit_reason for t in trades if t.exit_reason):
            reason_trades = [t for t in trades if t.exit_reason == reason]
            reason_winners = [t for t in reason_trades if t.is_winner]
            n = len(reason_trades)
            sum_pnl = sum(t.pnl_net for t in reason_trades)
            durations_r = [t.duration_seconds for t in reason_trades if t.duration_seconds is not None]
            avg_dur_r = sum(durations_r) / len(durations_r) if durations_r else 0.0
            by_exit[reason] = {
                "count": n,
                "win_rate": len(reason_winners) / n * 100 if n else 0.0,
                "total_pnl": sum_pnl,
                "avg_pnl": sum_pnl / n if n else 0.0,
                "avg_duration_seconds": avg_dur_r,
            }

        # Desglose por Market Mode
        by_mode: dict = {}
        for mode in set(t.market_mode for t in trades if t.market_mode):
            mode_trades = [t for t in trades if t.market_mode == mode]
            mode_winners = [t for t in mode_trades if t.is_winner]
            by_mode[mode] = {
                "trades": len(mode_trades),
                "win_rate": len(mode_winners) / len(mode_trades) * 100,
                "total_pnl": sum(t.pnl_net for t in mode_trades),
                "avg_pnl": sum(t.pnl_net for t in mode_trades) / len(mode_trades),
            }

        return {
            "initial_capital": initial_capital,
            "final_capital": final_capital,
            "total_pnl": total_pnl,
            "total_pnl_pct": total_pnl_pct,
            "total_trades": total_trades,
            "winners": win_count,
            "losers": loss_count,
            "win_rate": win_rate,
            "gross_profit": gross_profit,
            "gross_loss": gross_loss,
            "profit_factor": profit_factor,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "avg_trade": avg_trade,
            "expectancy": expectancy,
            "avg_rr": avg_rr,
            "max_consecutive_wins": max_consecutive_wins,
            "max_consecutive_losses": max_consecutive_losses,
            "max_drawdown_pct": max_drawdown_pct,
            "max_drawdown_abs": max_drawdown_abs,
            "avg_duration_seconds": avg_duration,
            "avg_winner_duration_seconds": avg_winner_duration,
            "avg_loser_duration_seconds": avg_loser_duration,
            "median_duration_seconds": median_duration,
            "median_winner_duration_seconds": median_winner_duration,
            "median_loser_duration_seconds": median_loser_duration,
            "sharpe_ratio": sharpe,
            "sortino_ratio": sortino,
            "sqn": sqn,
            "calmar_ratio": calmar,
            "total_fees": total_fees,
            "max_stagnation_days": round(max_stagnation_days, 1),
            "by_convergence_score": by_cs,
            "by_exit_reason": by_exit,
            "by_market_mode": by_mode,
        }

    @staticmethod
    def _median(values: list) -> float:
        """Mediana de una lista numérica (0.0 si está vacía)."""
        if not values:
            return 0.0
        ordered = sorted(float(v) for v in values)
        n = len(ordered)
        mid = n // 2
        if n % 2 == 1:
            return ordered[mid]
        return (ordered[mid - 1] + ordered[mid]) / 2.0

    @staticmethod
    def _avg(values: list) -> float:
        """Promedio de una lista numérica (0.0 si está vacía)."""
        return sum(values) / len(values) if values else 0.0

    @staticmethod
    def execution_quality(trades: List[dict[str, Any]]) -> dict:
        """Bloque de calidad de ejecución (taker) para el camino native.

        Mide el SLIPPAGE ADVERSO en basis points (positivo = peor para el trade),
        comparando el precio de decisión pretendido contra el precio de fill real,
        más la tasa de salidas parciales (TP1).

        Por qué bps direccional y no un "fill rate" literal: RTB-Flow cruza el
        spread con market orders, así que una tasa de llenado pasiva sería ~100%
        e inútil. Lo que de verdad diverge entre backtest y live/real es el
        slippage realizado. La convención es signo-consciente por dirección:
        un short que vende más barato de lo pretendido es ADVERSO (positivo),
        igual que un long que paga de más. El promedio crudo de deltas en USD
        (native_avg_entry_fill_delta) NO sirve porque mezcla signos de long/short.

        Espera dicts con shape de ``native_trades_for_metrics`` (claves:
        ``direction`` LONG/SHORT, ``entry_fill_delta`` = entry_price - intended,
        ``entry_intended_price``, ``exit_fill_delta`` = exit_price - intended,
        ``exit_intended_price``, ``is_partial``). Trades sin esos campos se
        ignoran para el slippage (compat/Cribado quedan fuera sin romper).
        """
        entry_bps: list[float] = []
        exit_bps: list[float] = []
        roundtrip_bps: list[float] = []
        partial_count = 0
        total = 0
        for t in trades:
            total += 1
            if t.get("is_partial"):
                partial_count += 1
            direction = str(t.get("direction") or "").upper()
            sign = 1.0 if direction == "LONG" else (-1.0 if direction == "SHORT" else 0.0)
            if sign == 0.0:
                continue
            e_bps: Optional[float] = None
            x_bps: Optional[float] = None
            e_delta = t.get("entry_fill_delta")
            e_intended = BacktestMetrics._safe_float(t.get("entry_intended_price"))
            if e_delta is not None and e_intended > 0:
                e_adverse = sign * BacktestMetrics._safe_float(e_delta)
                e_bps = e_adverse / e_intended * 10_000.0
                entry_bps.append(e_bps)
            x_delta = t.get("exit_fill_delta")
            x_intended = BacktestMetrics._safe_float(t.get("exit_intended_price"))
            if x_delta is not None and x_intended > 0:
                # La salida es del lado opuesto a la entrada → el signo se invierte.
                x_adverse = -sign * BacktestMetrics._safe_float(x_delta)
                x_bps = x_adverse / x_intended * 10_000.0
                exit_bps.append(x_bps)
            if e_bps is not None and x_bps is not None:
                roundtrip_bps.append(e_bps + x_bps)
        return {
            "trades_total": total,
            "trades_with_slippage": len(entry_bps),
            "avg_entry_slippage_bps": BacktestMetrics._avg(entry_bps),
            "avg_exit_slippage_bps": BacktestMetrics._avg(exit_bps),
            "avg_roundtrip_slippage_bps": BacktestMetrics._avg(roundtrip_bps),
            "worst_entry_slippage_bps": max(entry_bps) if entry_bps else 0.0,
            "worst_exit_slippage_bps": max(exit_bps) if exit_bps else 0.0,
            "partial_exit_count": partial_count,
            "partial_exit_rate_pct": (partial_count / total * 100.0) if total else 0.0,
        }

    @staticmethod
    def _max_streak(trades: list, wins: bool) -> int:
        """Calcula la racha máxima de wins o losses consecutivos."""
        max_streak = 0
        current_streak = 0
        for trade in trades:
            if trade.is_winner == wins:
                current_streak += 1
                max_streak = max(max_streak, current_streak)
            else:
                current_streak = 0
        return max_streak

    @staticmethod
    def _safe_float(value: Any) -> float:
        if value is None:
            return 0.0
        try:
            return float(value)
        except (TypeError, ValueError):
            try:
                return float(str(value).split()[0])
            except (TypeError, ValueError, IndexError):
                return 0.0

    @staticmethod
    def _empty_metrics(initial_capital: float) -> dict:
        """Métricas vacías cuando no hay trades."""
        return {
            "initial_capital": initial_capital,
            "final_capital": initial_capital,
            "total_pnl": 0,
            "total_pnl_pct": 0,
            "total_trades": 0,
            "winners": 0,
            "losers": 0,
            "win_rate": 0,
            "gross_profit": 0,
            "gross_loss": 0,
            "profit_factor": 0,
            "avg_win": 0,
            "avg_loss": 0,
            "avg_trade": 0,
            "expectancy": 0,
            "avg_rr": 0,
            "max_consecutive_wins": 0,
            "max_consecutive_losses": 0,
            "max_drawdown_pct": 0,
            "max_drawdown_abs": 0,
            "avg_duration_seconds": 0,
            "avg_winner_duration_seconds": 0,
            "avg_loser_duration_seconds": 0,
            "median_duration_seconds": 0,
            "median_winner_duration_seconds": 0,
            "median_loser_duration_seconds": 0,
            "sharpe_ratio": 0,
            "sortino_ratio": 0,
            "sqn": 0,
            "calmar_ratio": 0,
            "total_fees": 0,
            "max_stagnation_days": 0,
            "by_convergence_score": {},
            "by_exit_reason": {},
            "by_market_mode": {},
        }
