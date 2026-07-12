"""compare_fills_vs_backtest.py -- Backtest-vs-real fill fidelity harness (WU5, H3).

Today the Replay Nautilus fill model (`nautilus_trade_fill`, `SimulatedExchange`)
has NEVER been compared against real (paper/testnet) Binance fills -- there was
no independent real-fill evidence to compare against (finding H3). This script
closes that gap:

  1. Reads a live-capture session dir written by `LiveTradeRecorder` (TradeTicks,
     under `{session}/btcusdt/aggTrades/*.parquet`) and `LiveFillRecorder`
     (own-strategy fills, `{session}/fills/fills.jsonl`).
  2. Re-runs a fresh Replay Nautilus (`--execution-mode nautilus_trade_fill`,
     the DEFAULT/canonical fill model) over the SAME window and the SAME
     captured tick data (`--data-dir {session}`), mirroring the subprocess
     pattern used by `backend_nautilus/analysis/wfo/fold_runner.py::run_segment`
     (guardrail #1: the execution mode is hard-coded, never parameterizable
     into cache mode).
  3. Aggregates real fills into per-order executions (grouped by
     `client_order_id`: summed qty, VWAP price, summed commission), then
     pairs each backtest trade's (entry_price, exit_price) against the
     corresponding pair of real ORDER executions (entry order, exit order),
     IN ORDER, using side + a timestamp tolerance as the matching key.
  4. Emits per-fill diffs (entry/exit price delta in bps, latency-to-fill,
     commission delta) and a SUMMARY.md with aggregate statistics.

FAILS LOUD on any unmatched fill/trade -- unmatched pairs are never silently
dropped; the script exits non-zero if `unmatched > 0`.

KNOWN LIMITATION -- partial-TP sessions are NOT supported by the pairing
logic below. RTB strategies commonly use a TP1 partial close, so a single
live position can yield 1 entry order + 2 exit orders (3 orders total) while
the backtest reports that position as 2 separate `Trade` rows (one per exit
leg, both sharing the same conceptual entry). The strict
"2 real orders <-> 1 backtest trade" pairing assumed here has no reliable way
to attribute the single shared entry order fill to two different backtest
trade legs without additional leg-identifying data that `LiveFillRecorder`
does not record today (no TP-tier / leg marker on the fill row). Rather than
silently cascade into a wall of confusing `side_mismatch`/`timestamp_tolerance`
noise, this harness DETECTS the real-order-count vs backtest-trade-count
asymmetry up front and reports a single explicit
`partial_tp_session_unsupported` diagnostic (non-zero exit). Leg-aware pairing
is a follow-up that needs a TP-tier tag threaded through the live order
lifecycle first.

Determinism: all diff/matching math operates ONLY on timestamps and prices
already recorded in the captured data / backtest output -- no wall-clock ever
enters the comparison logic.

Usage:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        scripts/compare_fills_vs_backtest.py \\
        --session-dir data/live_capture/20260710T120000Z \\
        --strategy momentum_long --from 2026-07-10 --to 2026-07-10 \\
        --capital 1000 --leverage 5 \\
        --output results/fill_fidelity/20260710T120000Z
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend_nautilus.analysis.contracts import RobustnessInputError, Trade  # noqa: E402
from backend_nautilus.analysis.loader import load_run  # noqa: E402

_REPLAY_SCRIPT = os.path.join(PROJECT_ROOT, "scripts", "run_backtest_nautilus.py")


class FillComparisonError(Exception):
    """Raised for any condition that makes the comparison unreliable or
    incomplete -- including (deliberately) unmatched fills/trades > 0."""


# ---------------------------------------------------------------------------
# Real fills I/O
# ---------------------------------------------------------------------------

def load_real_fills(fills_path: str) -> list[dict]:
    """Read a `LiveFillRecorder` JSONL file, sorted by fill time (ts_event_ms).

    Sort is deterministic and derived ONLY from the recorded ts_event_ms field
    (never wall-clock / file mtime), so re-running this on the same file always
    yields the same order.
    """
    if not os.path.isfile(fills_path):
        raise FillComparisonError(f"fills file not found: {fills_path!r}")
    rows: list[dict] = []
    with open(fills_path, "r", encoding="utf-8") as fh:
        for line_no, line in enumerate(fh, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise FillComparisonError(
                    f"{fills_path}:{line_no}: malformed JSONL row: {exc}"
                ) from exc
    rows.sort(key=lambda r: (r.get("ts_event_ms", 0), r.get("client_order_id", "")))
    return rows


# ---------------------------------------------------------------------------
# Matching + diff (pure, unit-testable -- no I/O, no wall-clock)
# ---------------------------------------------------------------------------

def aggregate_fills_by_order(real_fills: list[dict]) -> list[dict]:
    """Aggregate raw fill rows into one execution per `client_order_id`.

    A single order can receive multiple partial fills (e.g. a large market
    order sweeping several book levels) -- these must be aggregated into ONE
    order execution (summed qty, VWAP price, summed commission) BEFORE any
    entry/exit pairing, otherwise a multi-fill order would be mis-paired as
    if each partial fill were a separate order.

    Input `real_fills` must already be sorted by ts_event_ms (see
    `load_real_fills`) -- output preserves first-seen order per
    `client_order_id`, which is what pairing relies on.
    """
    order_index: dict[str, int] = {}
    orders: list[dict] = []
    # commission is None whenever ANY fill in the aggregated order is
    # missing a commission -- a partially-commission-less multi-fill order
    # must report "unknown" (None), never an understated partial sum, so
    # downstream commission-delta reporting doesn't silently mislead.
    commission_unknown: dict[str, bool] = {}
    for fill in real_fills:
        coid = fill.get("client_order_id")
        qty = float(fill.get("last_qty") or 0.0)
        px = float(fill.get("last_px") or 0.0)
        commission = fill.get("commission")
        if coid not in order_index:
            order_index[coid] = len(orders)
            commission_unknown[coid] = commission is None
            orders.append({
                "client_order_id": coid,
                "order_side": fill.get("order_side"),
                "_qty_sum": qty,
                "_notional_sum": qty * px,
                "commission": commission,
                "ts_event_ms": fill.get("ts_event_ms"),
                "latency_to_fill_ms": fill.get("latency_to_fill_ms"),
            })
        else:
            order = orders[order_index[coid]]
            order["_qty_sum"] += qty
            order["_notional_sum"] += qty * px
            if commission is None:
                commission_unknown[coid] = True
            elif not commission_unknown[coid]:
                order["commission"] = (order["commission"] or 0.0) + commission
            # Use the LATEST fill's ts_event_ms as the order's execution time
            # (last partial fill completes the order); latency stays keyed
            # to the FIRST fill (submit-to-first-fill is the meaningful
            # latency signal).
            order["ts_event_ms"] = fill.get("ts_event_ms")

    for order in orders:
        if commission_unknown.get(order["client_order_id"]):
            order["commission"] = None
        qty_sum = order.pop("_qty_sum")
        notional_sum = order.pop("_notional_sum")
        order["last_qty"] = qty_sum
        order["last_px"] = (notional_sum / qty_sum) if qty_sum else 0.0

    return orders


def pair_and_diff(
    real_fills: list[dict],
    trades: list[Trade],
    tolerance_ms: int = 60_000,
) -> tuple[list[dict], list[dict]]:
    """Pair real order executions (entry, exit) to backtest trades, in order.

    Real fills are first aggregated per `client_order_id` (see
    `aggregate_fills_by_order`) into one execution per real order, THEN
    paired 2-orders-per-1-backtest-trade (entry order, exit order).

    Matching key: side consistency with the trade's `direction`
    (LONG -> entry BUY / exit SELL, SHORT -> entry SELL / exit BUY) plus a
    timestamp tolerance between the real order's execution time and the
    backtest trade's recorded entry_time/exit_time.

    KNOWN LIMITATION (see module docstring): partial-TP positions produce 3+
    real orders (1 entry + 2+ exits) mapped to 2+ backtest Trade rows -- the
    strict 2-orders-per-trade assumption below cannot pair those. Rather than
    silently walking into a wall of `side_mismatch`/`timestamp_tolerance`
    noise, that asymmetry is DETECTED up front and reported as a single
    explicit `partial_tp_session_unsupported` diagnostic.

    Returns (diffs, unmatched). `unmatched` entries are NEVER silently
    dropped -- each one documents exactly why a pairing failed.
    """
    diffs: list[dict] = []
    unmatched: list[dict] = []

    real_orders = aggregate_fills_by_order(real_fills)
    trades_sorted = sorted(trades, key=lambda t: (t.entry_time, t.id))

    expected_order_count = 2 * len(trades_sorted)
    if real_orders and len(real_orders) != expected_order_count:
        # Partial-TP (or any other) fill-count/trade-count asymmetry --
        # explicit diagnostic instead of a confusing pairing cascade.
        return [], [{
            "reason": "partial_tp_session_unsupported",
            "real_order_count": len(real_orders),
            "backtest_trade_count": len(trades_sorted),
            "expected_real_order_count": expected_order_count,
            "detail": (
                "Real order count does not match 2x backtest trade count -- "
                "likely a TP1 partial-close session (1 entry + 2 exit orders "
                "per position) that this harness's strict entry/exit pairing "
                "cannot attribute without a leg/TP-tier marker on fill rows. "
                "See module docstring KNOWN LIMITATION."
            ),
        }]

    pairs: list[tuple[dict, dict]] = []
    i = 0
    while i + 1 < len(real_orders):
        pairs.append((real_orders[i], real_orders[i + 1]))
        i += 2

    n = min(len(pairs), len(trades_sorted))

    for idx in range(n):
        entry_fill, exit_fill = pairs[idx]
        trade = trades_sorted[idx]

        expected_entry_side = "BUY" if trade.direction == "LONG" else "SELL"
        expected_exit_side = "SELL" if trade.direction == "LONG" else "BUY"
        if entry_fill.get("order_side") != expected_entry_side or exit_fill.get("order_side") != expected_exit_side:
            unmatched.append({
                "reason": "side_mismatch",
                "trade_id": trade.id,
                "direction": trade.direction,
                "entry_fill_side": entry_fill.get("order_side"),
                "exit_fill_side": exit_fill.get("order_side"),
            })
            continue

        entry_ts_diff_ms = abs(int(entry_fill["ts_event_ms"]) - int(trade.entry_time))
        exit_ts_diff_ms = abs(int(exit_fill["ts_event_ms"]) - int(trade.exit_time))
        if entry_ts_diff_ms > tolerance_ms or exit_ts_diff_ms > tolerance_ms:
            unmatched.append({
                "reason": "timestamp_tolerance_exceeded",
                "trade_id": trade.id,
                "entry_ts_diff_ms": entry_ts_diff_ms,
                "exit_ts_diff_ms": exit_ts_diff_ms,
                "tolerance_ms": tolerance_ms,
            })
            continue

        entry_price_delta_bps = (
            (float(entry_fill["last_px"]) - trade.entry_price) / trade.entry_price * 10_000.0
        )
        exit_price_delta_bps = (
            (float(exit_fill["last_px"]) - trade.exit_price) / trade.exit_price * 10_000.0
        )
        entry_commission = entry_fill.get("commission")
        exit_commission = exit_fill.get("commission")

        diffs.append({
            "trade_id": trade.id,
            "direction": trade.direction,
            "entry_price_delta_bps": entry_price_delta_bps,
            "exit_price_delta_bps": exit_price_delta_bps,
            "entry_latency_ms": entry_fill.get("latency_to_fill_ms"),
            "exit_latency_ms": exit_fill.get("latency_to_fill_ms"),
            "entry_commission_delta": (
                entry_commission - trade.entry_fee if entry_commission is not None else None
            ),
            "exit_commission_delta": (
                exit_commission - trade.exit_fee if exit_commission is not None else None
            ),
            "entry_ts_diff_ms": entry_ts_diff_ms,
            "exit_ts_diff_ms": exit_ts_diff_ms,
        })

    for idx in range(n, len(pairs)):
        unmatched.append({"reason": "unmatched_real_pair_no_backtest_trade", "pair_index": idx})
    for idx in range(n, len(trades_sorted)):
        unmatched.append({
            "reason": "unmatched_backtest_trade_no_real_pair",
            "trade_id": trades_sorted[idx].id,
        })

    return diffs, unmatched


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    """Linear-interpolation percentile over an already-sorted list. Pure math,
    no numpy dependency (keeps the comparator importable without the
    nautilus venv's numpy version constraints)."""
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * pct
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    lower = sorted_vals[int(f)]
    upper = sorted_vals[int(c)]
    return lower + (upper - lower) * (k - f)


def summarize(diffs: list[dict], unmatched_count: int) -> dict:
    """Aggregate statistics over the price-delta / latency distributions.

    All price-delta bps are pooled from BOTH entry and exit legs (a single
    combined fidelity signal is more robust to a small sample size than two
    separate per-leg summaries).
    """
    bps_values = sorted(
        [d["entry_price_delta_bps"] for d in diffs] + [d["exit_price_delta_bps"] for d in diffs]
    )
    latency_values = [
        v for d in diffs for v in (d.get("entry_latency_ms"), d.get("exit_latency_ms"))
        if v is not None
    ]
    mean_latency = (sum(latency_values) / len(latency_values)) if latency_values else None

    return {
        "matched_trade_count": len(diffs),
        "unmatched_count": unmatched_count,
        "price_delta_bps_median": _percentile(bps_values, 0.5),
        "price_delta_bps_p95": _percentile(bps_values, 0.95),
        "price_delta_bps_p99": _percentile(bps_values, 0.99),
        "mean_latency_to_fill_ms": mean_latency,
    }


# ---------------------------------------------------------------------------
# Backtest replay subprocess (mirrors fold_runner.py::run_segment)
# ---------------------------------------------------------------------------

def build_replay_argv(
    python_exe: str,
    *,
    strategy: str,
    date_from: str,
    date_to: str,
    capital: float,
    leverage: int,
    symbol: str,
    data_dir: str,
    strategies_dir: str,
    output_dir: str,
) -> list[str]:
    """Same fidelity guardrail as `fold_runner._build_replay_argv`: the
    canonical `nautilus_trade_fill` execution mode is hard-coded here, never
    parameterizable, so this harness can never silently compare against a
    Cribado/compat run."""
    argv = [
        python_exe,
        _REPLAY_SCRIPT,
        "--strategy", strategy,
        "--from", date_from,
        "--to", date_to,
        "--mode", "precise",
        "--capital", str(capital),
        "--leverage", str(leverage),
        "--symbol", symbol,
        "--data-dir", data_dir,
        "--strategies-dir", strategies_dir,
        "--output", output_dir,
        "--execution-mode", "nautilus_trade_fill",
    ]
    # Fidelity guardrail (same intent as fold_runner._build_replay_argv):
    # this harness must NEVER compare real fills against a Cribado/compat
    # run. The guard above is tautological to re-check here (`argv` is built
    # from these exact literals two lines up, so it can never fire) -- kept
    # only as a comment/contract, not a runtime check. If this function is
    # ever refactored to build argv conditionally, RE-ADD a real assertion
    # here (e.g. `assert "--use-nautilus-cache" not in argv` and
    # `assert "nautilus_trade_fill" in argv`).
    return argv


def run_backtest_replay(argv: list[str], timeout_s: float) -> None:
    try:
        result = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout_s,
            encoding="utf-8", errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        raise FillComparisonError(f"replay timed out after {timeout_s:.0f}s") from exc
    except (FileNotFoundError, OSError) as exc:
        raise FillComparisonError(
            f"could not launch replay subprocess (bad interpreter or script path): {exc}"
        ) from exc

    if result.returncode != 0:
        stderr_tail = (result.stderr or "")[-2000:]
        raise FillComparisonError(f"replay failed rc={result.returncode}: {stderr_tail}")


# ---------------------------------------------------------------------------
# Output writers
# ---------------------------------------------------------------------------

def write_outputs(output_dir: str, diffs: list[dict], unmatched: list[dict], summary: dict) -> None:
    os.makedirs(output_dir, exist_ok=True)

    with open(os.path.join(output_dir, "fill_diffs.json"), "w", encoding="utf-8") as fh:
        json.dump({"diffs": diffs, "unmatched": unmatched, "summary": summary}, fh, indent=2, sort_keys=True)

    lines = [
        "# Backtest-vs-Real Fill Fidelity Report",
        "",
        f"Matched trades: {summary['matched_trade_count']}",
        f"Unmatched fills/trades: {summary['unmatched_count']}",
        "",
        "## Price delta (bps, entry+exit pooled)",
        f"- median: {_fmt(summary['price_delta_bps_median'])}",
        f"- p95:    {_fmt(summary['price_delta_bps_p95'])}",
        f"- p99:    {_fmt(summary['price_delta_bps_p99'])}",
        "",
        "## Latency to fill",
        f"- mean: {_fmt(summary['mean_latency_to_fill_ms'])} ms",
        "",
    ]
    if unmatched:
        lines.append("## Unmatched (FAIL LOUD -- never silently dropped)")
        for u in unmatched:
            lines.append(f"- {u}")
        lines.append("")
    with open(os.path.join(output_dir, "SUMMARY.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))


def _fmt(v) -> str:
    return "n/a" if v is None else f"{v:.4f}"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--session-dir", required=True, help="Live-capture session dir (LiveTradeRecorder + LiveFillRecorder output)")
    p.add_argument("--strategy", required=True)
    p.add_argument("--from", dest="date_from", required=True)
    p.add_argument("--to", dest="date_to", required=True)
    p.add_argument("--capital", type=float, default=1000.0)
    p.add_argument("--leverage", type=int, default=5)
    p.add_argument("--symbol", default="btcusdt")
    p.add_argument("--strategies-dir", default=os.path.join("backend", "signals", "strategies"))
    p.add_argument("--output", required=True, help="Harness output dir (SUMMARY.md + fill_diffs.json)")
    p.add_argument("--backtest-output", default=None, help="Where the fresh replay writes trades.json etc. Defaults to {output}/backtest_replay")
    p.add_argument("--python-exe", default=sys.executable)
    p.add_argument("--tolerance-ms", type=int, default=60_000, help="Max |real_ts - backtest_ts| to accept a pairing")
    p.add_argument("--timeout-s", type=float, default=3600.0)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    fills_path = os.path.join(args.session_dir, "fills", "fills.jsonl")
    try:
        real_fills = load_real_fills(fills_path)
    except FillComparisonError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    backtest_output_dir = args.backtest_output or os.path.join(args.output, "backtest_replay")

    replay_argv = build_replay_argv(
        args.python_exe,
        strategy=args.strategy,
        date_from=args.date_from,
        date_to=args.date_to,
        capital=args.capital,
        leverage=args.leverage,
        symbol=args.symbol,
        data_dir=args.session_dir,
        strategies_dir=args.strategies_dir,
        output_dir=backtest_output_dir,
    )

    try:
        run_backtest_replay(replay_argv, args.timeout_s)
        run_inputs = load_run(backtest_output_dir, capital_override=args.capital, require_fidelity=False)
    except (FillComparisonError, RobustnessInputError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    diffs, unmatched = pair_and_diff(real_fills, run_inputs.trades, tolerance_ms=args.tolerance_ms)
    summary = summarize(diffs, len(unmatched))
    write_outputs(args.output, diffs, unmatched, summary)

    print(f"Matched: {summary['matched_trade_count']}  Unmatched: {summary['unmatched_count']}")
    print(f"Report written to {args.output}")

    if unmatched:
        print(
            f"FAIL: {len(unmatched)} unmatched fill(s)/trade(s) -- see "
            f"{os.path.join(args.output, 'fill_diffs.json')}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
