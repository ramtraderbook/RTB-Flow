from __future__ import annotations
import math
from typing import Any, List, Optional, TYPE_CHECKING

from backend_nautilus.signals.models import (
    MACRO_ENTRY_DECISION_ABSENT,
    MacroEntryDecision,
    macro_entry_decision_allows_entry,
    macro_entry_decision_from_carrier,
)

if TYPE_CHECKING:
    from backend_nautilus.backtest.simulator import SimulatedTrade


class BacktestMetrics:
    """Calcula métricas completas de rendimiento de un backtest."""

    @staticmethod
    def l2_experimental_audit(audit: dict[str, Any]) -> dict[str, Any]:
        """Seal L2 replay metadata so no consumer can promote it by gate state."""
        sealed = dict(audit)
        sealed.update({
            "execution_mode": "nautilus_l2_fill",
            "result_class": "EXPERIMENTAL",
            "scope": "backtest_only",
            "purpose": "sensitivity_only",
            "promotion_allowed": False,
        })
        return sealed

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
                "macro_entry_decision",
                "exit_reason",
                "duration_seconds",
                "capital_at_entry",
            )

            def __init__(self, source: dict[str, Any]) -> None:
                self.pnl_net = BacktestMetrics._safe_float(
                    source.get("pnl_net", source.get("realized_pnl"))
                )
                # follow-up #2: per-trade compounding base (None → fixed initial_capital)
                _cae = source.get("capital_at_entry")
                self.capital_at_entry = (
                    BacktestMetrics._safe_float(_cae) if _cae is not None else None
                )
                # B3: break-even (pnl_net == 0) is classified as a non-winner by
                # convention; near-impossible with taker fees. Kept CONSISTENT across
                # native/compat/Cribado lanes on purpose.
                self.is_winner = self.pnl_net > 0
                self.entry_fee = BacktestMetrics._safe_float(source.get("entry_fee"))
                self.exit_fee = BacktestMetrics._safe_float(source.get("exit_fee"))
                self.convergence_score = source.get("convergence_score", 0) or 0
                self.market_mode = source.get("market_mode") or ""
                decision = source.get("macro_entry_decision", MACRO_ENTRY_DECISION_ABSENT)
                if isinstance(decision, str):
                    decision = MacroEntryDecision(decision)
                self.macro_entry_decision = decision
                if (
                    self.macro_entry_decision is not MACRO_ENTRY_DECISION_ABSENT
                    and not macro_entry_decision_allows_entry(self.macro_entry_decision)
                ):
                    raise ValueError("macro entry decision must be ENFORCED_ALLOWED")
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
        # exit_reason="END_OF_DATA") has pnl_net=None and MUST NOT count in trade
        # stats. It is EXCLUDED from the persisted trades.json (the writer,
        # run_backtest_nautilus.py::_persistable_trades, drops it) — the open-at-EOD
        # position stays represented via metrics["native_open_trades"], and its entry
        # fee remains a real cost counted in total_fees below. _safe_float(None) -> 0.0
        # would otherwise book it as a $0 LOSING trade (is_winner = 0.0 > 0 -> False),
        # contaminating total_trades, win_rate, avg_loss, sharpe and sortino. total_pnl
        # is equity-based and is unaffected either way. Bounded to <=1 row/backtest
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
        # Funding-settlement modeling (v1): Σ row accrued_funding across ALL
        # rows (scored + EOD-open) — a cross-check against the strategy's own
        # `funding_total` counter (run_backtest_nautilus.py disclosure).
        metrics["total_funding"] = sum(
            BacktestMetrics._safe_float(t.get("accrued_funding")) for t in trades
        )
        metrics["_source"] = "event_ledger"
        return metrics

    @staticmethod
    def execution_haircut(
        trades: List[dict[str, Any]],
        slippage_pct: float,
        initial_capital: float,
    ) -> dict:
        """Post-hoc execution-quality haircut for NATIVE (nautilus_trade_fill) runs.

        WU1 (C1/H4/H5/M1/M5 fidelity audit): native mode fills via NautilusTrader's
        `SimulatedExchange` and does NOT apply `--slippage-pct` to any order/fill
        price (see `scripts/run_backtest_nautilus.py` — slippage is compat-only).
        That made the `slippage_5x` robustness stress a NO-OP for native runs: the
        stressed replay was byte-identical to the baseline, so the retention gate
        always passed WITHOUT the shock ever biting.

        This is a METRICS-LAYER cost model, not a fill-price mutation: it estimates
        what a `slippage_pct`-per-side execution cost would have been, as a notional
        haircut applied AFTER the fact to the venue-faithful PnL, for FITNESS/RANKING
        purposes only. It never touches trades/fills/the ledger/equity curve — the
        raw `total_pnl`/`total_pnl_pct` remain venue-faithful and the 3-way
        reconciliation (`reconcile_three_way`) stays bit-identical.

        Cost model (roundtrip, per scored trade):
            cost_usdt = Sum( entry_price * quantity + exit_price * quantity ) * (slippage_pct / 100)

        `quantity` is reconstructed per-row from that row's own
        `position_size_usdt / entry_price` (each leg of a partial-TP position
        carries its OWN `position_size_usdt`, computed from its own fill quantity —
        see `YAMLSignalStrategy._native_position_size_usdt` / `native_trades_for_metrics`
        — so partial legs are costed once each, never double-counted).

        Scored rows MIRROR `calculate_from_event_ledger`'s filter for CLOSED trades
        (any row whose `pnl_net`/`realized_pnl` is None is an open/unrealized row
        and is excluded from the roundtrip cost sum below). The ONE exception is
        the end-of-data synthetic close (`exit_source ==
        "native_end_of_data_synthetic"`): that position never exited, but it DID
        pay a real entry-side execution cost when it was opened. L3 (fill-fidelity
        R2): instead of skipping the row entirely (which under-costed a position
        still open at EOD), charge a ONE-SIDED entry-only cost:

            eod_cost_usdt = position_size_usdt * (slippage_pct / 100)

        (no exit-side term — there is no exit price/notional for a position that
        never closed). A CLOSED, non-EOD row with no PnL is a data anomaly (same
        discipline as `reconcile_three_way`) — it is EXCLUDED from the cost sum
        (no price/qty to cost) and counted in `anomalous_rows` so it is never
        silently dropped. An EOD row with a missing/None/zero
        `position_size_usdt` or `entry_price == 0` is likewise counted in
        `anomalous_rows` (same fail-loud discipline as the normal path).

        Linear in `slippage_pct` by construction (no rounding/branching on its
        value), so `execution_haircut(trades, 5*s, cap)["cost_usdt"] == 5 *
        execution_haircut(trades, s, cap)["cost_usdt"]` for any fixed `trades`.

        `initial_capital` (judgment-day round 1, FIX 6): intentionally UNUSED
        in the cost model above -- the haircut is a per-trade notional cost
        (entry/exit notional * slip_frac), not capital-relative. Kept in the
        signature for forward-compat (a capital-relative cost cap/normalization
        is a plausible future refinement) rather than dropped, since there are
        ~15 call sites across scripts/ and backend_nautilus/tests/ today; not
        touching the public signature.

        M4 (fill-fidelity R2, doc-only): the cost model above is FLAT per exit
        leg -- `slip_frac` is applied uniformly regardless of `exit_reason`. A
        market-triggered `stop_loss` (which chases price and is gap-through
        prone in fast markets) is costed IDENTICALLY to a passive
        `take_profit_1`/`take_profit_2` LIMIT touch (which, per the
        execution_quality docstring above, already fills optimistically
        100%-on-touch with no queue model). This under-costs SL-heavy
        strategies relative to TP-heavy ones. TODO: replace the single flat
        `slippage_pct` with a per-`exit_reason` bps table derived from the
        measured adverse-p95 (grouped by leg/exit type — the harness now
        reports per-leg adverse percentiles, see `execution_quality`), with
        SL/stop-market expected to carry the worst (highest) bps of the
        group. Not implemented here -- doc/TODO only, no multiplier invented.

        fill-fidelity R4 (doc-only): both this per-`exit_reason` table AND the
        flat `--slippage-pct` default itself (2 bps roundtrip, see the CLI
        help in scripts/run_backtest_nautilus.py) are BLOCKED ON REAL FILL
        DATA (N=0) -- no numbers are invented here. Calibrate from the
        measured adverse-p95 once `scripts/compare_fills_vs_backtest.py` has
        real paper/testnet fill sessions to compare against.
        """
        per_trade = BacktestMetrics.execution_haircut_per_trade(trades, slippage_pct)
        # fill-fidelity R4 fix (JD Judge A, CRITICAL): NOT `sum()` -- Python's
        # built-in `sum()` uses Neumaier compensated summation since 3.12,
        # which differs from naive left-to-right `+=` by ~1 ULP on a subset
        # of float inputs. The pre-R4 code accumulated with a plain `+=` loop
        # in list order; this reproduces that EXACT arithmetic (byte-identity
        # requirement for the WU1 "pure refactor") and also guarantees a
        # float (not int) `0.0` on an empty `per_trade` list.
        cost_usdt = 0.0
        for r in per_trade:
            cost_usdt += r["cost_usdt"]
        anomalous_rows = sum(1 for r in per_trade if r["anomalous"])

        return {
            "per_side_pct": BacktestMetrics._safe_float(slippage_pct),
            "roundtrip_bps": BacktestMetrics._safe_float(slippage_pct) * 2 * 100,
            "cost_usdt": cost_usdt,
            "model": "post_hoc_notional_bps",
            "applies_to": "fitness_ranking",
            "anomalous_rows": anomalous_rows,
        }

    @staticmethod
    def execution_haircut_per_trade(
        trades: List[dict[str, Any]],
        slippage_pct: float,
    ) -> List[dict]:
        """Per-row execution-haircut cost breakdown (WU1, foundation for
        haircut-aware ranking/consumers).

        PURE REFACTOR of `execution_haircut`'s inner loop (byte-identical
        arithmetic, iteration order, filters and exemptions -- see that
        method's docstring for the full cost-model rationale). Returns ONE
        dict per input row, IN THE SAME ORDER, so callers can build adjusted
        per-trade series (e.g. haircut-adjusted PnL for profit_factor/Sharpe/
        Sortino) without re-deriving the cost math:

            {"cost_usdt": float, "anomalous": bool,
             "sided": "roundtrip" | "entry_only" | "none"}

        - Closed, scored rows (real pnl, not EOD/LIQ synthetic) -> "roundtrip",
          cost = (entry_notional + exit_notional) * slip_frac.
        - EOD-synthetic / liquidation-synthetic rows -> "entry_only",
          cost = entry_notional * slip_frac (exit leg exempt -- see
          `execution_haircut` docstring, Liquidation-Price Haircut Exemption).
        - Anomalous rows (missing/None pnl on a non-EOD/LIQ row, or a
          missing/zero position_size_usdt / entry_price==0 on either
          branch) -> cost 0.0, anomalous=True, sided="none".
        """
        _EOD_SYNTHETIC_MARKER = "native_end_of_data_synthetic"
        # Liquidation-Price Haircut Exemption (fidelity tradeoff, documented in
        # specs/backtest-liquidation-halt/spec.md): the forced liquidation
        # close books exactly at the computed liquidation price — no slippage
        # haircut — the same exemption END_OF_DATA synthetic closes get.
        _LIQ_SYNTHETIC_MARKER = "native_liquidation_synthetic"
        _sf = BacktestMetrics._safe_float
        slip_frac = _sf(slippage_pct) / 100.0

        results: List[dict] = []
        for t in trades:
            pnl = t.get("pnl_net", t.get("realized_pnl"))
            if t.get("exit_source") in (_EOD_SYNTHETIC_MARKER, _LIQ_SYNTHETIC_MARKER):
                # L3 (fill-fidelity R2): the position never exited (EOD) or was
                # force-closed at the exempt liquidation price (LIQ) — either way
                # its EXIT slippage is exempt, but it DID pay a real entry-side
                # execution cost when opened. Charge the ONE-SIDED entry cost only.
                # R3 (fidelity-hardening review, false positive): `entry_price`
                # below is NOT dead -- the cost math intentionally uses
                # `entry_notional` (raw position_size_usdt) directly, never
                # `entry_price`, but `entry_price` IS load-bearing for the
                # `entry_price == 0.0` leg of the anomalous-row guard right
                # below (a row with a valid position_size but a zero/missing
                # entry_price is still an anomaly and must not silently cost
                # $0 uncounted). Left in place, unchanged.
                entry_price = _sf(t.get("entry_price"))
                raw_position_size = t.get("position_size_usdt")
                if (
                    raw_position_size is None
                    or raw_position_size == 0.0
                    or entry_price == 0.0
                ):
                    results.append(
                        {"cost_usdt": 0.0, "anomalous": True, "sided": "none"}
                    )
                    continue
                entry_notional = _sf(raw_position_size)
                results.append(
                    {
                        "cost_usdt": entry_notional * slip_frac,
                        "anomalous": False,
                        "sided": "entry_only",
                    }
                )
                continue
            if pnl is None:
                # A CLOSED, non-EOD row with no realized PnL is a data anomaly
                # (mirrors reconcile_three_way's anomalous_rows discipline) — it
                # carries no reliable price/quantity to cost, so it contributes
                # $0 to the haircut but is surfaced, never silently dropped.
                results.append({"cost_usdt": 0.0, "anomalous": True, "sided": "none"})
                continue

            entry_price = _sf(t.get("entry_price"))
            exit_price = _sf(t.get("exit_price"))
            raw_position_size = t.get("position_size_usdt")
            if raw_position_size is None or raw_position_size == 0.0 or entry_price == 0.0:
                # judgment-day round 1, FIX 5 (+ round 2 polish): a
                # pnl-bearing, non-EOD row with a missing/None
                # position_size_usdt, an EXPLICIT 0.0 position_size_usdt, or
                # entry_price == 0 would otherwise silently contribute $0 to
                # the haircut (undercosting this row) WITHOUT being counted
                # in anomalous_rows -- fail-loud discipline (same as the
                # pnl-None branch above) requires this to be surfaced too,
                # since it under-costs execution risk. `== 0.0` only matches
                # exactly zero, never a legitimately tiny-but-nonzero
                # position (e.g. 0.01 USDT notional still costs a haircut).
                results.append({"cost_usdt": 0.0, "anomalous": True, "sided": "none"})
                continue
            entry_notional = _sf(raw_position_size)
            quantity = entry_notional / entry_price
            exit_notional = quantity * exit_price
            results.append(
                {
                    "cost_usdt": (entry_notional + exit_notional) * slip_frac,
                    "anomalous": False,
                    "sided": "roundtrip",
                }
            )

        return results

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
            # F1: even with zero SCORABLE trades the equity curve can carry real
            # charged costs — e.g. the entry commission of a position still open
            # at end-of-data (booked into equity by the synthetic close). Deriving
            # final_capital/total_pnl/drawdown from the curve keeps total_pnl
            # consistent with total_fees instead of reporting total_pnl=0 while
            # total_fees>0. WR/ratios stay 0 (there is no completed trade).
            return BacktestMetrics._empty_metrics(initial_capital, equity_curve)

        macro_counts = BacktestMetrics._macro_trade_entry_decision_counts(trades)

        # R5-8: None-safe access — a malformed curve point with an explicit
        # "equity": None (external/replayed data) must fall back to initial_capital,
        # not KeyError or become a bogus 0.0. The internal producer always writes
        # floats, so this is defensive-only and byte-identical on real curves.
        _last_eq = equity_curve[-1].get("equity") if equity_curve else None
        final_capital = (
            BacktestMetrics._safe_float(_last_eq)
            if _last_eq is not None
            else initial_capital
        )
        total_pnl = final_capital - initial_capital

        # B4: equity-floor round-trip understatement. Producer/execution lanes floor
        # equity at max(equity, 0); on a wipeout (cumulative realized loss exceeds
        # capital) the equity-derived total_pnl UNDERSTATES the true loss (equity is
        # clamped to 0 while trades kept accruing). Detect a true wipeout from the sum
        # of realized per-trade PnL and, only then, report the UNFLOORED figures so a
        # catastrophic loss is not hidden. Normal (non-clamped) runs keep the
        # equity-derived values EXACTLY as before → byte-identical (determinism).
        # NOTE: as of the bar-close liquidation halt (v1, native lane only —
        # see openspec/changes/2026-07-12-nautilus-liquidation-halt/design.md),
        # a real maintenance-margin breach halt CAN fire during on_bar and is
        # signalled by the event-based `liquidation_halts` metric below (count
        # of exit_reason="liquidation" rows), NOT by this `liquidated` flag —
        # `liquidated` stays DEPLETION-only (realized_final <= eps); a cross
        # liquidation force-closes one position and leaves residual equity > 0,
        # so `liquidated` correctly stays False on a halted-but-solvent run
        # (D-003). `reconcile_three_way` does NOT consume the liquidation row's
        # `liq_fee_booked_to_equity` audit stamp (R2-002) — the cumulative
        # snapshot delta already reconciles.
        _LIQUIDATION_EPS = 1e-9
        total_realized_pnl = sum(t.pnl_net for t in trades)
        # F3 (generalizes B4): the producer floors rolling equity at 0. On a true
        # wipeout the equity-derived total_pnl UNDERSTATES the loss. The SAME
        # masking also happens if equity dips below 0 mid-run and later RECOVERS
        # to a non-negative close: the floor "gives back" the sub-zero excursion,
        # so initial+Σrealized can be >= 0 yet still BELOW the floored final. Both
        # cases are caught by comparing the realized-sum-implied final against the
        # (possibly floored) equity-derived final — whenever realized implies a
        # SMALLER final, the floor masked a real loss, so report the honest
        # (unfloored) figures. Normal runs have realized == equity-derived to the
        # last bit → the branch is skipped → byte-identical (determinism preserved).
        realized_final = initial_capital + total_realized_pnl
        # `liquidated` means the account was DEPLETED: realized equity at or below
        # zero. R5-7: use `<= eps` (not the old strict `< -eps`) so a run
        # that lands EXACTLY at 0 equity (e.g. capital 1000, realized PnL exactly
        # -1000) is correctly flagged as wiped instead of slipping through the
        # strict inequality. A normal run lands at realized_final ≈ capital (far
        # above eps), so no healthy run is ever flagged.
        liquidated = realized_final <= _LIQUIDATION_EPS
        # RONDA 2 hardening: only treat this as floor-masking if the equity curve
        # ACTUALLY hit the floor — a snapshot pinned to exactly 0.0 (the producer
        # floors via max(equity, 0.0), so a genuine floor event leaves an exact 0.0
        # point; a healthy run never does). Gating on that — instead of purely on
        # the float-sum comparison against a fixed 1e-9 eps — removes any chance
        # that accumulated float-summation drift on a very long (thousands-of-trades)
        # run spuriously flips masking and swaps the equity-derived figures for the
        # realized sum. `liquidated` is OR-ed in belt-and-suspenders (a true wipeout
        # always floors, but never hide it on a float edge).
        # Exact 0.0 check (RONDA 3): the producer writes the floored value as a real
        # 0.0 float, so compare exactly. Using _safe_float here would coerce a
        # malformed None equity point to 0.0 and count it as a spurious floor event
        # (inconsistent with the None-hardening elsewhere). None == 0.0 is False.
        _floored = any(
            p.get("equity") == 0.0 for p in equity_curve
        ) if equity_curve else False
        equity_floor_masked = (realized_final < (final_capital - _LIQUIDATION_EPS)) and (
            _floored or liquidated
        )
        if equity_floor_masked:
            total_pnl = total_realized_pnl
            final_capital = realized_final

        # A8: guard initial_capital <= 0 (avoid ZeroDivisionError; a pct return over a
        # non-positive base is meaningless → 0.0).
        total_pnl_pct = (total_pnl / initial_capital * 100) if initial_capital > 0 else 0.0

        winners = [t for t in trades if t.is_winner]
        losers = [t for t in trades if not t.is_winner]

        total_trades = len(trades)
        win_count = len(winners)
        loss_count = len(losers)
        win_rate = win_count / total_trades * 100 if total_trades > 0 else 0

        # Profit metrics
        gross_profit = sum(t.pnl_net for t in winners) if winners else 0
        gross_loss = abs(sum(t.pnl_net for t in losers)) if losers else 0
        # profit_factor == inf is intentional (no losses); Python json.load + the WFO
        # degenerate-fitness guard handle it. Do NOT convert to null — that crashes
        # float() in fold_runner.
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else float('inf') if gross_profit > 0 else 0

        avg_win = gross_profit / win_count if win_count > 0 else 0
        avg_loss = -gross_loss / loss_count if loss_count > 0 else 0
        # R5-5: mean over the SAME scored rows the count uses, not the
        # equity-derived total_pnl. In an EOD-open run total_pnl carries the open
        # position's entry fee that total_trades does NOT count, so total_pnl/n mixed
        # bases (headline ≠ mean of the rows). Use the scored realized sum → the two
        # agree. Byte-identical on normal runs (total_pnl == total_realized_pnl there).
        avg_trade = total_realized_pnl / total_trades if total_trades > 0 else 0

        win_rate_decimal = win_rate / 100
        expectancy = (win_rate_decimal * avg_win) + ((1 - win_rate_decimal) * avg_loss)
        avg_rr = abs(avg_win / avg_loss) if avg_loss != 0 else 0

        # Rachas
        max_consecutive_wins = BacktestMetrics._max_streak(trades, wins=True)
        max_consecutive_losses = BacktestMetrics._max_streak(trades, wins=False)

        # Drawdown del equity curve
        max_drawdown_pct = 0.0
        max_drawdown_abs = 0.0
        # B2: true worst DOLLAR dip = max(running_peak - equity) over the WHOLE curve.
        # This may occur at a higher peak (thus a SMALLER %) than the worst-% point,
        # so it is a distinct figure from max_drawdown_abs (the $ gap AT the worst-%
        # point). Both are reported; neither replaces the other.
        max_drawdown_abs_peak = 0.0
        if equity_curve:
            # R5-8: None-safe access throughout — a malformed curve point
            # (external/replayed data with a None field) must not KeyError/TypeError.
            # _safe_float(None) -> 0.0, so a None drawdown_pct is treated as "no
            # drawdown" rather than crashing the `< 0` comparison. Internal producer
            # writes floats → byte-identical on real curves.
            _sf = BacktestMetrics._safe_float
            dd_points = [p for p in equity_curve if _sf(p.get("drawdown_pct")) < 0]
            if dd_points:
                # Worst-% drawdown point. The $ drawdown must use the running peak
                # AT that point (peak - equity), NOT the all-time-high peak —
                # otherwise it overstates the figure when the worst % drawdown
                # happened before the equity reached its high-water mark.
                max_dd_point = max(dd_points, key=lambda p: abs(_sf(p.get("drawdown_pct"))))
                max_drawdown_pct = abs(_sf(max_dd_point.get("drawdown_pct")))
                max_drawdown_abs = _sf(max_dd_point.get("peak")) - _sf(max_dd_point.get("equity"))
            # Running peak is monotone non-decreasing, so peak - equity >= 0 always;
            # the max over the whole curve is the deepest dollar dip.
            max_drawdown_abs_peak = max(
                (_sf(p.get("peak")) - _sf(p.get("equity")) for p in equity_curve),
                default=0.0,
            )
            if max_drawdown_abs_peak < 0.0:
                max_drawdown_abs_peak = 0.0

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
        # A8: guard initial_capital <= 0 — a per-trade return over a non-positive base
        # is undefined; degrade to 0.0 returns instead of dividing by zero.
        # R5-13 CONVENTION (intentional, not a bug): each trade's return is
        # normalized by the FIXED initial_capital, not the rolling equity at that
        # trade's entry. This keeps Sharpe/Sortino comparable across strategies and
        # runs (a single stable base). Under compounding sizing the true per-trade
        # ROE differs, but a rolling per-trade-capital base makes ratios drift with
        # the equity path and lose cross-run comparability — a deliberate tradeoff.
        # A per-trade-capital variant is a deferred analytics refinement.
        if initial_capital > 0:
            returns = [t.pnl_net / initial_capital for t in trades]
        else:
            returns = [0.0 for _ in trades]
        avg_return = sum(returns) / len(returns) if returns else 0

        if len(returns) > 1:
            variance = sum((r - avg_return) ** 2 for r in returns) / (len(returns) - 1)
            std_return = math.sqrt(variance)
        else:
            std_return = 0

        # Timestamp-unit sniffer (used by the stagnation loop further down).
        # ms epochs are ~1.7e12 today (< 1e13 until
        # ~year 2287); ns epochs are ~1.7e18 (always >> 1e13); synthetic ns fixtures
        # anchored near t=0 (min nonzero 1 day = 8.64e13 ns) also stay above 1e13.
        # 1e13 therefore cleanly separates every ms and ns timestamp we feed.
        _NS_PER_DAY = 86_400_000_000_000
        _MS_PER_DAY = 86_400_000
        _NS_THRESHOLD = 1e13

        def _per_day(ts: float) -> float:
            return _NS_PER_DAY if ts > _NS_THRESHOLD else _MS_PER_DAY

        # Per-trade Sharpe/Sortino annualized by a fixed 365-day crypto calendar
        # factor. Comparable across strategies (same factor); intentionally NOT
        # frequency-adjusted — trade-frequency annualization was reverted (JD-R4)
        # because it made ratios explode on clustered/short-window runs.
        _annual_factor = math.sqrt(365)

        # Sharpe (annualized by the fixed crypto calendar factor — see note above)
        sharpe = (avg_return / std_return) * _annual_factor if std_return > 0 else 0

        # Sortino (downside only). A9: downside deviation divides the sum of squared
        # negative returns by the TOTAL return count (standard definition), NOT the
        # downside-only count — dividing by len(negative_returns) overstated the
        # downside deviation denominator and understated Sortino.
        negative_returns = [r for r in returns if r < 0]
        if negative_returns:
            downside_variance = sum(r ** 2 for r in negative_returns) / len(returns)
            downside_std = math.sqrt(downside_variance)
            sortino = (avg_return / downside_std) * _annual_factor if downside_std > 0 else 0
        else:
            # sortino == inf is intentional (no downside); Python json.load + the WFO
            # degenerate-fitness guard handle it. Do NOT convert to null — that crashes
            # float() in fold_runner.
            sortino = float('inf') if avg_return > 0 else 0

        # SQN
        n = min(total_trades, 100)
        sqn = (avg_return / std_return) * math.sqrt(n) if std_return > 0 and n > 0 else 0

        # Follow-up #2: COMPOUND-BASE Sharpe/Sortino/SQN. Normalize each trade's return
        # by the ROLLING equity at that trade's entry (capital_at_entry) — the true
        # per-trade ROE under compounding sizing — instead of the fixed initial_capital.
        # Falls back to initial_capital per trade when capital_at_entry is absent
        # (legacy rows / lanes that don't record it), so a run with NO capital_at_entry
        # yields numbers byte-identical to the fixed-base ratios. Reported ALONGSIDE the
        # canonical fixed-base ratios (kept for cross-run comparability), not replacing
        # them — this is the honest per-trade-capital view.
        def _annualized_ratios(rets: list) -> tuple:
            if not rets:
                return 0.0, 0.0, 0.0
            avg = sum(rets) / len(rets)
            sd = math.sqrt(sum((r - avg) ** 2 for r in rets) / (len(rets) - 1)) if len(rets) > 1 else 0.0
            sh = (avg / sd) * _annual_factor if sd > 0 else 0
            neg = [r for r in rets if r < 0]
            if neg:
                dsd = math.sqrt(sum(r ** 2 for r in neg) / len(rets))
                so = (avg / dsd) * _annual_factor if dsd > 0 else 0
            else:
                so = float('inf') if avg > 0 else 0
            _n = min(len(rets), 100)
            sq = (avg / sd) * math.sqrt(_n) if sd > 0 and _n > 0 else 0
            return sh, so, sq

        def _per_trade_base(t) -> float:
            cae = getattr(t, "capital_at_entry", None)
            if cae is not None and cae > 0:
                return cae
            return initial_capital if initial_capital > 0 else 0.0

        _compound_bases = [_per_trade_base(t) for t in trades]  # evaluate once per trade
        returns_compound = [
            (t.pnl_net / b) if b > 0 else 0.0
            for t, b in zip(trades, _compound_bases)
        ]
        sharpe_compound, sortino_compound, sqn_compound = _annualized_ratios(returns_compound)

        # Calmar. R5-9: a profitable run with ZERO drawdown has an
        # (infinitely) good risk-adjusted return — report inf, matching the
        # profit_factor/sortino inf convention (Python json.load + the WFO
        # degenerate-fitness guard handle it). 0 stays 0 for a non-profitable
        # zero-drawdown run (flat/negative with no dip).
        if max_drawdown_pct > 0:
            calmar = total_pnl_pct / max_drawdown_pct
        else:
            calmar = float('inf') if total_pnl_pct > 0 else 0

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
        # occur in practice. (``_per_day`` is defined once above, in the Ratios
        # section, and reused here.)
        max_stagnation_days = 0.0
        stagnation_start_ts = None
        _sf2 = BacktestMetrics._safe_float  # F-8: None-safe timestamp/dd access
        for point in equity_curve:
            ts = _sf2(point.get("timestamp"))
            if _sf2(point.get("drawdown_pct")) < 0:
                if stagnation_start_ts is None:
                    stagnation_start_ts = ts
                duration_days = (ts - stagnation_start_ts) / _per_day(ts)
                if duration_days > max_stagnation_days:
                    max_stagnation_days = duration_days
            else:
                # R5-10: a sparse curve can jump from an underwater point
                # straight to the recovery point (new high). Count the FULL time
                # underwater — up to and INCLUDING this recovery point — before
                # resetting, otherwise the tail (last DD → recovery) is dropped and
                # a long stagnation reads as ~0 on a low-resolution curve.
                if stagnation_start_ts is not None:
                    duration_days = (ts - stagnation_start_ts) / _per_day(ts)
                    if duration_days > max_stagnation_days:
                        max_stagnation_days = duration_days
                stagnation_start_ts = None

        # Comisiones
        total_fees = sum((t.entry_fee or 0) + (t.exit_fee or 0) for t in trades)

        # Desglose por Conviction Score
        # F11: iterate over the ACTUAL convergence scores present (sorted), not a
        # hardcoded 1..5 range — a strategy with >5 optional conditions can score
        # CS 6+, and those trades would silently vanish from this breakdown (their
        # counts/PnL never surfaced). sorted() keeps deterministic key order.
        by_cs: dict = {}
        for cs in sorted(set(t.convergence_score for t in trades)):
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
        # A4: iterate SORTED — a bare set() has nondeterministic iteration order,
        # which leaks into metrics.json dict key order and breaks bit-exact
        # determinism across runs.
        for reason in sorted(set(t.exit_reason for t in trades if t.exit_reason)):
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
        # A4: sorted for deterministic dict key order (see by_exit above).
        for mode in sorted(set(t.market_mode for t in trades if t.market_mode)):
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
            "max_drawdown_abs_peak": max_drawdown_abs_peak,
            "liquidated": liquidated,
            "equity_floor_masked": equity_floor_masked,
            "avg_duration_seconds": avg_duration,
            "avg_winner_duration_seconds": avg_winner_duration,
            "avg_loser_duration_seconds": avg_loser_duration,
            "median_duration_seconds": median_duration,
            "median_winner_duration_seconds": median_winner_duration,
            "median_loser_duration_seconds": median_loser_duration,
            "sharpe_ratio": sharpe,
            "sortino_ratio": sortino,
            "sqn": sqn,
            # follow-up #2: per-trade-capital (compounding) variants, alongside the
            # fixed-base ones above. Equal to the fixed-base values when no trade
            # carries capital_at_entry.
            "sharpe_ratio_compound": sharpe_compound,
            "sortino_ratio_compound": sortino_compound,
            "sqn_compound": sqn_compound,
            "calmar_ratio": calmar,
            "total_fees": total_fees,
            "max_stagnation_days": round(max_stagnation_days, 1),
            "by_convergence_score": by_cs,
            "by_exit_reason": by_exit,
            "by_market_mode": by_mode,
            "macro_trade_entry_decision_counts": macro_counts,
            # Event-based halt signal (D-003): count of exit_reason="liquidation"
            # rows, naturally available from the by_exit breakdown above. This —
            # NOT the depletion `liquidated` flag — is the authoritative "a
            # liquidation halt occurred" signal (a cross liquidation leaves
            # residual equity > 0, so `liquidated` may stay False).
            "liquidation_halts": by_exit.get("liquidation", {}).get("count", 0),
        }

    @staticmethod
    def reconcile_final_capital(metrics: dict, producer_final_capital: float) -> float:
        """Return the final_capital to emit given a producer (execution-lane) value.

        B4/F3: on a LIQUIDATED or FLOOR-MASKED run, calculate() already set the
        UNFLOORED final_capital (initial + realized PnL, possibly negative or just
        lower than the floored curve). Producer/execution values are floored at 0,
        so they MUST NOT overwrite it — that would hide the loss. On normal runs
        the producer value wins (byte-identical to pre-B4 behavior). Callers assign
        the result back to metrics["final_capital"].
        """
        if metrics.get("liquidated") or metrics.get("equity_floor_masked"):
            return metrics.get("final_capital", producer_final_capital)
        return producer_final_capital

    @staticmethod
    def reconcile_three_way(
        metrics: dict,
        trades: List[dict[str, Any]],
        initial_capital: float,
        tol: float = 1e-6,
    ) -> dict:
        """F9: 3-way reconciliation control (WARN-ONLY at run level).

        Verifica que la equity-based final_capital del reporte concilie con un
        cálculo INDEPENDIENTE hecho desde el ledger de trades:

            final_capital == initial_capital
                             + Σ(pnl_net de trades puntuables)
                             − Σ(fees de posiciones abiertas al EOD, solo caso normal)

        Los fees de una posición que quedó abierta al fin de data (fila sintética
        EOD / status OPEN) son un costo real que sí entra en la equity pero NO en la
        suma de pnl_net (esa fila no puntúa), así que deben restarse para cerrar la
        cuenta en un run normal. En un run floor-masked/liquidado la equity se
        sobreescribe con el PnL realizado (F3, descartando esa resta), así que la
        expectativa correcta es `initial + Σscored` — el control queda ACTIVO igual
        (RONDA 2: nunca dar pase ciego a un run floor-masked, o una regresión del
        unfloor F3 sería invisible acá).

        IMPORTANTE (RONDA 2): esto es un control de OBSERVABILIDAD warn-only. NO
        lanza ni aborta el run ni degrada result_class hoy — el runner loguea un
        WARNING y el reporte muestra un banner; se expone en metrics['reconciliation']
        para que un desfase (F1/F3) no pase en silencio. Gatear la promoción
        (paper/real) sobre reconciliation.ok es follow-up separado.

        Una fila CLOSED no-EOD sin pnl_net es una ANOMALÍA de datos (no una posición
        abierta legítima): se cuenta en `anomalous_rows` y fuerza ok=False en vez de
        absorberse en silencio.
        """
        _EOD = "native_end_of_data_synthetic"
        sum_pnl = 0.0
        unscored_open_fees = 0.0
        unscored_open_funding = 0.0
        anomalous_rows = 0
        for t in trades:
            pnl = t.get("pnl_net", t.get("realized_pnl"))
            if pnl is not None:
                sum_pnl += BacktestMetrics._safe_float(pnl)
                continue
            # No realized PnL on this row. Legit only for an open-at-EOD position.
            is_eod_open = t.get("exit_source") == _EOD or t.get("status") == "OPEN"
            if not is_eod_open:
                # A CLOSED, non-EOD row with no PnL — data anomaly, flag it loud.
                anomalous_rows += 1
            # R5-1: subtract this row's fees ONLY when the EOD close booked
            # them SEPARATELY into equity (never-partial case → -entry_fee snapshot).
            # In the partial-then-EOD case NT already netted the FULL entry fee into
            # the scored TP1 leg's pnl_net and the booking was SKIPPED, so the fee is
            # already inside Σscored — subtracting it here again double-counts and
            # false-positives the RECONCILIATION WARNING. The producer stamps
            # `eod_fee_booked_to_equity` to distinguish the two cases exactly.
            if t.get("eod_fee_booked_to_equity"):
                unscored_open_fees += BacktestMetrics._safe_float(
                    t.get("entry_fee")
                ) + BacktestMetrics._safe_float(t.get("exit_fee"))
            # Funding-settlement modeling (v1): signed symmetric term to
            # `unscored_open_fees` — an EOD-open row's accrued funding was
            # booked into equity but never scored into Σpnl (its realized_pnl
            # stays None). Summed ONLY from rows stamping
            # `eod_funding_booked_to_equity` (a SCORED close already carries
            # its funding inside pnl_net, counted via `sum_pnl` above).
            if t.get("eod_funding_booked_to_equity"):
                unscored_open_funding += BacktestMetrics._safe_float(
                    t.get("accrued_funding")
                )
        final_capital = BacktestMetrics._safe_float(metrics.get("final_capital"))
        floor_masked = bool(
            metrics.get("equity_floor_masked") or metrics.get("liquidated")
        )
        if floor_masked:
            expected_final = initial_capital + sum_pnl
        else:
            expected_final = (
                initial_capital + sum_pnl - unscored_open_fees + unscored_open_funding
            )
        diff = abs(final_capital - expected_final)
        return {
            "ok": diff <= tol and anomalous_rows == 0,
            "final_capital": final_capital,
            "expected_final_from_trades": expected_final,
            "sum_trade_pnl": sum_pnl,
            "unscored_open_fees": unscored_open_fees,
            "unscored_open_funding": unscored_open_funding,
            "anomalous_rows": anomalous_rows,
            "total_pnl": BacktestMetrics._safe_float(metrics.get("total_pnl")),
            "max_abs_diff": diff,
            "tolerance": tol,
            "floor_masked": floor_masked,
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

        Por qué bps direccional y no un "fill rate" literal: las ENTRADAS son
        market orders que cruzan el spread, así que ahí una tasa de llenado
        pasiva sería ~100% e inútil. PERO las SALIDAS TP1/TP2 en modo bracket
        nativo (default, ADR-0009) SÍ son LIMIT orders reduce-only que reposan
        en el venue y llenan al 100% al tocar el precio -- sin FillModel
        adjunto el `SimulatedExchange` NO modela cola de posición
        (prob_fill_on_limit=1.0/prob_slippage=0.0 por default de Nautilus),
        lo cual es optimista en la pata de salida. Mitigaciones: el haircut de
        ejecución (siempre activo, ver metrics["execution_haircut"]) más el
        FillModel conservador opt-in (`--prob-fill-on-limit`/`--prob-slippage`,
        solo diagnóstico de stress, nunca credencial de promoción -- ver
        `backend_nautilus/backtest/fill_model.py`). Lo que de verdad diverge
        entre backtest y live/real es el slippage realizado. La convención es
        signo-consciente por dirección:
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
            # Additive, informational only: this whole block measures fill-price
            # drift AFTER a signal already fired (intended decision price vs. the
            # SimulatedExchange fill price) — it says nothing about signal timing,
            # queue position on resting orders, or real-venue latency/rejects.
            "scope": "post_signal_drift_only",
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
    def _macro_trade_entry_decision_counts(trades: List["SimulatedTrade"]) -> dict[str, int]:
        counts = {decision.value: 0 for decision in MacroEntryDecision}
        for trade in trades:
            decision = macro_entry_decision_from_carrier(trade)
            if decision is MACRO_ENTRY_DECISION_ABSENT:
                continue
            if not macro_entry_decision_allows_entry(decision):
                raise ValueError("macro entry decision must be ENFORCED_ALLOWED")
            counts[decision.value] += 1
        return counts

    @staticmethod
    def _empty_metrics(
        initial_capital: float,
        equity_curve: Optional[List[dict]] = None,
    ) -> dict:
        """Métricas vacías cuando no hay trades PUNTUABLES.

        F1: si se pasa una equity curve no vacía (p.ej. una posición abierta al
        fin de data cuyo entry fee ya se cargó a la equity), se derivan
        final_capital/total_pnl/drawdown de la curva para que total_pnl reconcilie
        con total_fees. Sin curva, comportamiento previo (todo en initial_capital).
        """
        final_capital = initial_capital
        total_pnl = 0.0
        total_pnl_pct = 0.0
        max_drawdown_pct = 0.0
        max_drawdown_abs = 0.0
        max_drawdown_abs_peak = 0.0
        if equity_curve:
            # None-safe (RONDA 2): an explicit "equity": None must fall back to
            # initial_capital, not silently become 0.0 (a bogus -100% loss); and a
            # None drawdown_pct must not raise on the `< 0` comparison.
            _last_eq = equity_curve[-1].get("equity")
            final_capital = (
                BacktestMetrics._safe_float(_last_eq)
                if _last_eq is not None
                else initial_capital
            )
            total_pnl = final_capital - initial_capital
            total_pnl_pct = (
                total_pnl / initial_capital * 100 if initial_capital > 0 else 0.0
            )
            dd_points = [
                p for p in equity_curve
                if BacktestMetrics._safe_float(p.get("drawdown_pct")) < 0
            ]
            if dd_points:
                worst = max(
                    dd_points,
                    key=lambda p: abs(BacktestMetrics._safe_float(p.get("drawdown_pct"))),
                )
                max_drawdown_pct = abs(
                    BacktestMetrics._safe_float(worst.get("drawdown_pct"))
                )
                max_drawdown_abs = BacktestMetrics._safe_float(
                    worst.get("peak", final_capital)
                ) - BacktestMetrics._safe_float(worst.get("equity", final_capital))
            max_drawdown_abs_peak = max(
                (
                    BacktestMetrics._safe_float(p.get("peak", 0))
                    - BacktestMetrics._safe_float(p.get("equity", 0))
                    for p in equity_curve
                ),
                default=0.0,
            )
            if max_drawdown_abs_peak < 0.0:
                max_drawdown_abs_peak = 0.0
        return {
            "initial_capital": initial_capital,
            "final_capital": final_capital,
            "total_pnl": total_pnl,
            "total_pnl_pct": total_pnl_pct,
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
            "max_drawdown_pct": max_drawdown_pct,
            "max_drawdown_abs": max_drawdown_abs,
            "max_drawdown_abs_peak": max_drawdown_abs_peak,
            "liquidated": False,
            "equity_floor_masked": False,
            "avg_duration_seconds": 0,
            "avg_winner_duration_seconds": 0,
            "avg_loser_duration_seconds": 0,
            "median_duration_seconds": 0,
            "median_winner_duration_seconds": 0,
            "median_loser_duration_seconds": 0,
            "sharpe_ratio": 0,
            "sortino_ratio": 0,
            "sqn": 0,
            "sharpe_ratio_compound": 0,
            "sortino_ratio_compound": 0,
            "sqn_compound": 0,
            "calmar_ratio": 0,
            "total_fees": 0,
            "max_stagnation_days": 0,
            "by_convergence_score": {},
            "by_exit_reason": {},
            "by_market_mode": {},
            "macro_trade_entry_decision_counts": {
                decision.value: 0 for decision in MacroEntryDecision
            },
            "liquidation_halts": 0,
        }
