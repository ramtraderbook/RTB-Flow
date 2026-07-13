"""compare_fills_vs_backtest.py -- Backtest-vs-real fill fidelity harness (WU5, H3/H4).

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
     corresponding real ORDER execution(s), using side + a timestamp
     tolerance (plus, when available, `RTB-LEG:*` leg tags / `position_id`
     -- see H4 below) as the matching key.
  4. Emits per-fill diffs (entry/exit price delta in bps, DIRECTION/LEG-AWARE
     ADVERSE bps -- see `adverse_slippage_bps`, H3 -- latency-to-fill,
     commission delta) and a SUMMARY.md with aggregate statistics.

FAILS LOUD on any unmatched fill/trade -- unmatched pairs are never silently
dropped; the script exits non-zero if `unmatched > 0`.

H3 -- direction/leg-aware adverse slippage: the headline SUMMARY.md/summary()
percentiles are computed over `adverse_slippage_bps` (positive = worse than
the backtest reference price), NOT the raw signed `*_price_delta_bps` --
pooling raw signed deltas across LONG/SHORT and entry/exit lets favorable and
adverse slippage CANCEL, which is meaningless for calibrating an
execution-fidelity haircut. The raw signed deltas are still kept per-diff-row
for audit.

H4 -- leg-aware pairing (partial-TP sessions): RTB strategies commonly use a
TP1 partial close, so a single live position can yield 1 entry order + 2 exit
orders (3 orders total) while the backtest reports that position as 2
separate `Trade` rows (one per exit leg, both sharing the same conceptual
entry). `yaml_signal_strategy.py` tags every order it submits with an
`RTB-LEG:{entry|stop_loss|take_profit_1|take_profit_2|exit:{reason}|
flatten_overfill}` tag, and `LiveFillRecorder` records both that tag and
`OrderFilled.position_id` on each fill row. When present, `pair_and_diff`
delegates to `_pair_and_diff_leg_aware`, which groups real orders by
`position_id` (fallback: entry-tag boundaries) and backtest `Trade` rows by
shared `(entry_time, entry_price, direction)`, then matches each exit order
to the `Trade` row whose `exit_reason` equals the order's leg tag.
Tag-less/pre-H4 recordings (no `RTB-LEG:*` tags AND no `position_id` on any
real order) fall back to the legacy strict 2-orders-per-1-backtest-trade
path, which still reports the explicit `partial_tp_session_unsupported`
diagnostic (non-zero exit) for a partial-TP session it cannot pair.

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

    H4: also carries through `tags` and `position_id` (from the FIRST fill of
    each order -- both are order-level metadata, identical across every
    partial fill of the same order) so the leg-aware pairing branch in
    `pair_and_diff` can consume them. Absent in pre-H4 recordings (both keys
    then hold `None`, same as any other missing field).

    L-agg-None: a fill row with a missing/empty `client_order_id` is EXCLUDED
    from aggregation, never merged under a shared `None`/`""` key -- without
    this guard, every coid-less row across the whole session would collapse
    into a single phantom "order" (summed qty/notional from unrelated fills),
    silently corrupting VWAP price and downstream pairing. Excluded rows are
    counted and reported via a loud stderr warning (never silent) so a
    coid-less capture is visible instead of masquerading as a clean run.
    """
    order_index: dict[str, int] = {}
    orders: list[dict] = []
    # commission is None whenever ANY fill in the aggregated order is
    # missing a commission -- a partially-commission-less multi-fill order
    # must report "unknown" (None), never an understated partial sum, so
    # downstream commission-delta reporting doesn't silently mislead.
    commission_unknown: dict[str, bool] = {}
    excluded_no_coid = 0
    for fill in real_fills:
        coid = fill.get("client_order_id")
        if not coid:
            excluded_no_coid += 1
            continue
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
                "tags": fill.get("tags"),
                "position_id": fill.get("position_id"),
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

    if excluded_no_coid:
        print(
            f"WARNING: aggregate_fills_by_order excluded {excluded_no_coid} fill row(s) "
            "with a missing/empty client_order_id -- these are NOT merged into any "
            "order and are dropped from pairing entirely (fail-loud, never a silent "
            "phantom-order merge).",
            file=sys.stderr,
        )

    return orders


def _leg_from_tags(tags: list | None) -> str | None:
    """Extract the RTB leg identifier from an order's `RTB-LEG:*` tag (H4).

    Returns "entry", "stop_loss", "take_profit_1", "take_profit_2",
    "flatten_overfill", or the bare exit reason string for an
    "RTB-LEG:exit:{reason}" tag (e.g. "max_hold_time", "context_invalidation")
    -- these bare-reason and "stop_loss"/"take_profit_1"/"take_profit_2"
    strings are exactly the values `yaml_signal_strategy.py` writes into
    `Trade.exit_reason`, which is what makes leg<->Trade matching possible.

    Returns None if no `RTB-LEG:` tag is present (tag-less/pre-H4 order).
    """
    if not tags:
        return None
    for tag in tags:
        if isinstance(tag, str) and tag.startswith("RTB-LEG:"):
            suffix = tag[len("RTB-LEG:"):]
            if suffix.startswith("exit:"):
                return suffix[len("exit:"):]
            return suffix
    return None


def _group_real_orders_by_position(real_orders: list[dict]) -> list[list[dict]]:
    """Group aggregated real orders into per-position groups (H4).

    Preferred grouping key: `position_id` (from `OrderFilled.position_id`,
    identical for every leg of the same live position). Falls back to
    entry-tag boundaries (`RTB-LEG:entry` starts a new group, subsequent
    orders join it) when `position_id` was never recorded (pre-H4 fill rows
    that still happen to carry `tags`).

    Input `real_orders` must already be in first-seen (chronological) order
    (see `aggregate_fills_by_order`) for the entry-tag-boundary fallback to
    be correct.
    """
    if any(o.get("position_id") for o in real_orders):
        groups_by_key: dict[object, list[dict]] = {}
        key_order: list[object] = []
        for order in real_orders:
            pid = order.get("position_id")
            # An order with no position_id (shouldn't happen once ANY order in
            # the session has one, but defensively) becomes its own singleton
            # group so it is never silently merged into an unrelated position.
            key = pid if pid is not None else ("__no_position_id__", order["client_order_id"])
            if key not in groups_by_key:
                groups_by_key[key] = []
                key_order.append(key)
            groups_by_key[key].append(order)
        return [groups_by_key[k] for k in key_order]

    groups: list[list[dict]] = []
    current: list[dict] | None = None
    for order in real_orders:
        leg = _leg_from_tags(order.get("tags"))
        if leg == "entry":
            if current is not None:
                groups.append(current)
            current = [order]
        else:
            if current is None:
                # An exit-tagged (or tag-less) order with no preceding entry
                # in this fallback path -- start a group with no entry so it
                # fails loud downstream ("leg_group_missing_entry_order")
                # instead of being silently dropped.
                current = []
            current.append(order)
    if current is not None:
        groups.append(current)
    return groups


def _group_trades_by_entry(trades_sorted: list[Trade]) -> dict[tuple, list[Trade]]:
    """Group backtest `Trade` rows that share the same conceptual entry.

    Partial-TP1 sessions write ONE backtest `Trade` row per exit leg, all
    sharing the same `(entry_time, entry_price, direction)` -- this is the
    only reliable way to reconstruct "these N Trade rows are legs of the
    same live position" from `trades.json` alone (it carries no explicit
    position/group id). Iteration order of the returned dict matches
    `trades_sorted` (first-seen group order).
    """
    groups: dict[tuple, list[Trade]] = {}
    for trade in trades_sorted:
        key = (trade.entry_time, trade.entry_price, trade.direction)
        groups.setdefault(key, []).append(trade)
    return groups


# Terminal-SL exit reasons that a static ``RTB-LEG:stop_loss`` order tag may map to.
# ROOT CAUSE (see mem audit/exit-execution-fidelity): the order tag is written ONCE
# at submission (``RTB-LEG:stop_loss``) and is NOT rewritten when the SL is
# trailing-raised (the modify_order reuses the same order). So a trailing-raised SL
# EXIT carries the static leg tag ``stop_loss`` but the backtest ``Trade.exit_reason``
# is ``trailing_stop`` — both are terminal SL closes. Mirror of
# ``_SL_TERMINAL_REASONS`` in ``backend_nautilus/signals/yaml_signal_strategy.py``.
_SL_LEG_EXIT_REASONS = ("stop_loss", "trailing_stop")


def _leg_matches(leg: str, exit_reason: str) -> bool:
    """True if a backtest ``exit_reason`` corresponds to the real order ``leg`` tag.

    A ``leg == "stop_loss"`` (from the static ``RTB-LEG:stop_loss`` tag, never
    rewritten on a trailing raise) must ALSO match ``exit_reason == "trailing_stop"``
    — a trailing-raised SL is still a terminal SL close sharing the static tag.
    Every other leg matches its exit_reason exactly.
    """
    if leg == "stop_loss":
        return exit_reason in _SL_LEG_EXIT_REASONS
    return exit_reason == leg


def _pair_and_diff_leg_aware(
    real_orders: list[dict],
    trades_sorted: list[Trade],
    tolerance_ms: int,
) -> tuple[list[dict], list[dict]]:
    """Leg-aware pairing (H4): consumes `RTB-LEG:*` tags / `position_id` to
    pair a 1-entry + N-exit-leg real position against N backtest `Trade`
    rows sharing the same entry (partial-TP1 sessions).

    For each real position group: the single entry order is paired against
    EVERY backtest leg's `entry_price` (they conceptually share the entry --
    a partial close does not change the entry). Each exit order is paired
    to the backtest `Trade` row in the same group whose `exit_reason` string
    matches the exit order's leg tag (see `_leg_from_tags`), tie-broken by
    timestamp proximity to `Trade.exit_time` if the group has duplicate exit
    reasons.

    Returns (diffs, unmatched), same fail-loud contract as `pair_and_diff`.
    """
    diffs: list[dict] = []
    unmatched: list[dict] = []

    real_groups = _group_real_orders_by_position(real_orders)
    trade_groups = _group_trades_by_entry(trades_sorted)
    used_trade_group_keys: set[tuple] = set()

    for real_group in real_groups:
        entry_order = None
        exit_orders: list[tuple[dict, str | None]] = []
        for order in real_group:
            leg = _leg_from_tags(order.get("tags"))
            if leg == "entry" and entry_order is None:
                entry_order = order
            else:
                exit_orders.append((order, leg))

        if entry_order is None:
            unmatched.append({
                "reason": "leg_group_missing_entry_order",
                "position_id": real_group[0].get("position_id") if real_group else None,
                "client_order_ids": [o["client_order_id"] for o in real_group],
            })
            continue

        matched_key = None
        for key, trade_group in trade_groups.items():
            if key in used_trade_group_keys:
                continue
            entry_time = key[0]
            if abs(int(entry_order["ts_event_ms"]) - int(entry_time)) <= tolerance_ms:
                matched_key = key
                break

        if matched_key is None:
            unmatched.append({
                "reason": "unmatched_real_entry_no_backtest_group",
                "client_order_id": entry_order["client_order_id"],
            })
            # This position's exit orders also have no backtest group.
            for exit_order, leg in exit_orders:
                unmatched.append({
                    "reason": "unmatched_real_exit_no_backtest_leg",
                    "client_order_id": exit_order["client_order_id"],
                    "leg": leg,
                })
            continue

        used_trade_group_keys.add(matched_key)
        direction = matched_key[2]
        remaining_trades = list(trade_groups[matched_key])

        expected_entry_side = "BUY" if direction == "LONG" else "SELL"
        if entry_order.get("order_side") != expected_entry_side:
            unmatched.append({
                "reason": "side_mismatch",
                "leg": "entry",
                "client_order_id": entry_order["client_order_id"],
                "direction": direction,
                "entry_fill_side": entry_order.get("order_side"),
            })
            for exit_order, leg in exit_orders:
                unmatched.append({
                    "reason": "unmatched_real_exit_no_backtest_leg",
                    "client_order_id": exit_order["client_order_id"],
                    "leg": leg,
                })
            continue

        expected_exit_side = "SELL" if direction == "LONG" else "BUY"
        # R2-002: a partial-TP position has ONE physical entry fill but N exit
        # legs. Emitting entry_adverse_bps/entry_latency_ms on EVERY leg row
        # would over-weight that single entry fill by N in summarize()'s
        # pooled/entry-only percentiles (the calibration numbers this harness
        # produces). Emit the entry-side fields on only the FIRST matched leg
        # of this position; subsequent legs carry None for those fields
        # (summarize() skips None). Exit-side fields stay per-leg (correct --
        # each exit leg is a distinct physical fill).
        entry_diff_emitted = False
        for exit_order, leg in exit_orders:
            if leg is None:
                unmatched.append({
                    "reason": "exit_order_missing_leg_tag",
                    "client_order_id": exit_order["client_order_id"],
                })
                continue

            candidates = [t for t in remaining_trades if _leg_matches(leg, t.exit_reason)]
            if not candidates:
                unmatched.append({
                    "reason": "unmatched_real_exit_no_backtest_leg",
                    "client_order_id": exit_order["client_order_id"],
                    "leg": leg,
                })
                continue

            trade = min(
                candidates,
                key=lambda t: abs(int(exit_order["ts_event_ms"]) - int(t.exit_time)),
            )
            exit_ts_diff_ms = abs(int(exit_order["ts_event_ms"]) - int(trade.exit_time))
            entry_ts_diff_ms = abs(int(entry_order["ts_event_ms"]) - int(trade.entry_time))

            if entry_ts_diff_ms > tolerance_ms or exit_ts_diff_ms > tolerance_ms:
                unmatched.append({
                    "reason": "timestamp_tolerance_exceeded",
                    "trade_id": trade.id,
                    "entry_ts_diff_ms": entry_ts_diff_ms,
                    "exit_ts_diff_ms": exit_ts_diff_ms,
                    "tolerance_ms": tolerance_ms,
                })
                continue

            if exit_order.get("order_side") != expected_exit_side:
                unmatched.append({
                    "reason": "side_mismatch",
                    "leg": leg,
                    "trade_id": trade.id,
                    "direction": direction,
                    "exit_fill_side": exit_order.get("order_side"),
                })
                continue

            remaining_trades.remove(trade)

            entry_price_delta_bps = (
                (float(entry_order["last_px"]) - trade.entry_price) / trade.entry_price * 10_000.0
            )
            exit_price_delta_bps = (
                (float(exit_order["last_px"]) - trade.exit_price) / trade.exit_price * 10_000.0
            )
            entry_adverse_bps = adverse_slippage_bps(
                float(entry_order["last_px"]), trade.entry_price, direction, "entry",
            )
            exit_adverse_bps = adverse_slippage_bps(
                float(exit_order["last_px"]), trade.exit_price, direction, "exit",
            )
            entry_commission = entry_order.get("commission")
            exit_commission = exit_order.get("commission")

            # R2-002/R2-003: this position's single physical entry fill is
            # paired against EVERY exit leg's Trade row (partial-TP1 sessions
            # emit N leg rows sharing one entry). Only the FIRST leg carries
            # the entry-side adverse/latency/commission fields -- otherwise
            # they'd be counted N times in summarize()'s pooled/entry-only
            # percentiles (R2-002), and the commission delta would compare
            # the real order's FULL entry commission against a remainder
            # leg's backtest entry_fee of 0 (the backtest attributes the full
            # entry fee to the first-closed leg only, conserving Sigma across
            # legs -- see yaml_signal_strategy.py ~2929-2943), producing a
            # spurious ~full-entry-commission "alarm" on every remainder leg
            # (R2-003). Subsequent legs report None for these three fields;
            # summarize() skips None entries.
            is_first_leg = not entry_diff_emitted
            entry_diff_emitted = True

            diffs.append({
                "trade_id": trade.id,
                "direction": direction,
                "leg": leg,
                "entry_price_delta_bps": entry_price_delta_bps,
                "exit_price_delta_bps": exit_price_delta_bps,
                "entry_adverse_bps": entry_adverse_bps if is_first_leg else None,
                "exit_adverse_bps": exit_adverse_bps,
                "entry_latency_ms": (entry_order.get("latency_to_fill_ms") if is_first_leg else None),
                "exit_latency_ms": exit_order.get("latency_to_fill_ms"),
                "entry_commission_delta": (
                    (entry_commission - trade.entry_fee if entry_commission is not None else None)
                    if is_first_leg else None
                ),
                "exit_commission_delta": (
                    exit_commission - trade.exit_fee if exit_commission is not None else None
                ),
                "entry_ts_diff_ms": entry_ts_diff_ms,
                "exit_ts_diff_ms": exit_ts_diff_ms,
            })

        for leftover_trade in remaining_trades:
            unmatched.append({
                "reason": "unmatched_backtest_trade_no_real_pair",
                "trade_id": leftover_trade.id,
            })

    for key, trade_group in trade_groups.items():
        if key in used_trade_group_keys:
            continue
        for trade in trade_group:
            unmatched.append({
                "reason": "unmatched_backtest_trade_no_real_pair",
                "trade_id": trade.id,
            })

    return diffs, unmatched


def pair_and_diff(
    real_fills: list[dict],
    trades: list[Trade],
    tolerance_ms: int = 60_000,
) -> tuple[list[dict], list[dict]]:
    """Pair real order executions (entry, exit) to backtest trades, in order.

    Real fills are first aggregated per `client_order_id` (see
    `aggregate_fills_by_order`) into one execution per real order.

    H4: when any real order carries `RTB-LEG:*` tags or a `position_id`
    (leg info present -- see `LiveFillRecorder`/`yaml_signal_strategy.py`),
    pairing is delegated to `_pair_and_diff_leg_aware`, which can attribute
    a 1-entry + N-exit-leg partial-TP1 session to N backtest `Trade` rows.
    This is a STRICT SUPERSET of the legacy 2-orders-per-trade case (a
    non-partial session is just a leg group of exactly 1 entry + 1 exit).

    Absent leg info (tag-less recordings, e.g. pre-H4 sessions), pairing
    falls back to the legacy strict 2-orders-per-1-backtest-trade path below,
    matched by side consistency with the trade's `direction`
    (LONG -> entry BUY / exit SELL, SHORT -> entry SELL / exit BUY) plus a
    timestamp tolerance between the real order's execution time and the
    backtest trade's recorded entry_time/exit_time.

    KNOWN LIMITATION (tag-less path only, see module docstring): partial-TP
    positions produce 3+ real orders (1 entry + 2+ exits) mapped to 2+
    backtest Trade rows -- the strict 2-orders-per-trade assumption below
    cannot pair those without leg info. Rather than silently walking into a
    wall of `side_mismatch`/`timestamp_tolerance` noise, that asymmetry is
    DETECTED up front and reported as a single explicit
    `partial_tp_session_unsupported` diagnostic.

    Returns (diffs, unmatched). `unmatched` entries are NEVER silently
    dropped -- each one documents exactly why a pairing failed.
    """
    diffs: list[dict] = []
    unmatched: list[dict] = []

    real_orders = aggregate_fills_by_order(real_fills)
    trades_sorted = sorted(trades, key=lambda t: (t.entry_time, t.id))

    leg_info_present = any(
        order.get("tags") or order.get("position_id") for order in real_orders
    )
    if leg_info_present:
        return _pair_and_diff_leg_aware(real_orders, trades_sorted, tolerance_ms)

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

        # Raw SIGNED deltas -- kept for audit (see module/function docstrings):
        # sign flips meaning by direction/leg, so these must NEVER feed the
        # headline percentiles directly.
        entry_price_delta_bps = (
            (float(entry_fill["last_px"]) - trade.entry_price) / trade.entry_price * 10_000.0
        )
        exit_price_delta_bps = (
            (float(exit_fill["last_px"]) - trade.exit_price) / trade.exit_price * 10_000.0
        )
        # Direction/leg-aware ADVERSE bps (positive = worse than backtest) --
        # THESE feed the headline percentiles (see summarize()).
        entry_adverse_bps = adverse_slippage_bps(
            float(entry_fill["last_px"]), trade.entry_price, trade.direction, "entry",
        )
        exit_adverse_bps = adverse_slippage_bps(
            float(exit_fill["last_px"]), trade.exit_price, trade.direction, "exit",
        )
        entry_commission = entry_fill.get("commission")
        exit_commission = exit_fill.get("commission")

        diffs.append({
            "trade_id": trade.id,
            "direction": trade.direction,
            "entry_price_delta_bps": entry_price_delta_bps,
            "exit_price_delta_bps": exit_price_delta_bps,
            "entry_adverse_bps": entry_adverse_bps,
            "exit_adverse_bps": exit_adverse_bps,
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


def adverse_slippage_bps(
    fill_px: float, ref_px: float, direction: str, leg: str,
) -> float:
    """Direction/leg-aware ADVERSE slippage in bps -- POSITIVE means the real
    fill was WORSE than the backtest reference price (H3).

    The raw signed `(fill_px - ref_px) / ref_px * 10_000` delta used
    previously flips meaning depending on direction and leg: a positive raw
    delta is adverse for a LONG entry (you paid more) but FAVORABLE for a
    LONG exit (you received more) -- pooling raw signed deltas across
    entry/exit/LONG/SHORT lets favorable and adverse slippage cancel out,
    which is meaningless for calibrating an execution-fidelity haircut.

    Sign convention (positive = ADVERSE, i.e. worse execution than the
    backtest reference):
      - LONG  entry: fill_px > ref_px (paid MORE)      -> positive
      - LONG  exit:  fill_px < ref_px (received LESS)  -> positive
      - SHORT entry: fill_px < ref_px (received LESS on the short open) -> positive
      - SHORT exit:  fill_px > ref_px (paid MORE to cover) -> positive

    Args:
        fill_px: the real order execution price.
        ref_px: the backtest's recorded entry_price/exit_price for the same leg.
        direction: "LONG" or "SHORT" (trade.direction).
        leg: "entry" or "exit".

    Raises:
        ValueError: for any direction/leg outside the 4-way matrix above --
            this is a pure function used to calibrate a fidelity haircut, so
            a typo'd direction/leg must fail loud, never silently default.
    """
    if ref_px == 0:
        raise ValueError(f"adverse_slippage_bps: ref_px is zero (direction={direction!r}, leg={leg!r})")

    raw_bps = (float(fill_px) - float(ref_px)) / float(ref_px) * 10_000.0

    if direction == "LONG" and leg == "entry":
        return raw_bps
    if direction == "LONG" and leg == "exit":
        return -raw_bps
    if direction == "SHORT" and leg == "entry":
        return -raw_bps
    if direction == "SHORT" and leg == "exit":
        return raw_bps

    raise ValueError(
        f"adverse_slippage_bps: unsupported direction/leg combo "
        f"direction={direction!r} leg={leg!r} (expected direction in "
        f"{{'LONG', 'SHORT'}} and leg in {{'entry', 'exit'}})"
    )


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
    """Aggregate statistics over the ADVERSE-slippage / latency distributions.

    H3 fix: the headline percentiles are computed over `adverse_*_bps`
    (direction/leg-aware, positive = worse-than-backtest -- see
    `adverse_slippage_bps`), NOT the raw signed `*_price_delta_bps`. Pooling
    raw signed deltas across LONG/SHORT and entry/exit lets favorable and
    adverse slippage CANCEL (e.g. a +10bps LONG-entry adverse delta and a
    -10bps LONG-exit adverse delta -- which is actually ALSO adverse, since a
    lower exit fill is worse for a long -- would net to ~0 in the raw pool,
    hiding the true adverse tail used to calibrate the execution haircut).

    Also reports per-leg (entry-only / exit-only) adverse sub-summaries so a
    leg-specific fidelity issue (e.g. slow SL fills) is not masked by pooling.
    The raw signed pooled fields are intentionally NOT recomputed here (kept
    per-diff-row only, for audit) since they are not a meaningful aggregate.
    """
    # R2-002: entry_adverse_bps is None on non-first legs of a partial-TP
    # position (the single physical entry fill is only counted once -- see
    # `_pair_and_diff_leg_aware`). Filter those out so a partial-TP entry
    # doesn't get pooled/counted N times against the N exit legs it's paired
    # with. exit_adverse_bps is always per-leg (each exit is a distinct fill)
    # and is never None here.
    entry_adverse_values = [d["entry_adverse_bps"] for d in diffs if d.get("entry_adverse_bps") is not None]
    exit_adverse_values = [d["exit_adverse_bps"] for d in diffs if d.get("exit_adverse_bps") is not None]
    adverse_pooled = sorted(entry_adverse_values + exit_adverse_values)
    entry_adverse = sorted(entry_adverse_values)
    exit_adverse = sorted(exit_adverse_values)
    latency_values = [
        v for d in diffs for v in (d.get("entry_latency_ms"), d.get("exit_latency_ms"))
        if v is not None
    ]
    mean_latency = (sum(latency_values) / len(latency_values)) if latency_values else None

    return {
        "matched_trade_count": len(diffs),
        "unmatched_count": unmatched_count,
        # Headline: pooled ADVERSE bps (positive = worse than backtest).
        "adverse_slippage_bps_median": _percentile(adverse_pooled, 0.5),
        "adverse_slippage_bps_p95": _percentile(adverse_pooled, 0.95),
        "adverse_slippage_bps_p99": _percentile(adverse_pooled, 0.99),
        # Per-leg sub-summaries.
        "entry_adverse_slippage_bps_median": _percentile(entry_adverse, 0.5),
        "entry_adverse_slippage_bps_p95": _percentile(entry_adverse, 0.95),
        "entry_adverse_slippage_bps_p99": _percentile(entry_adverse, 0.99),
        "exit_adverse_slippage_bps_median": _percentile(exit_adverse, 0.5),
        "exit_adverse_slippage_bps_p95": _percentile(exit_adverse, 0.95),
        "exit_adverse_slippage_bps_p99": _percentile(exit_adverse, 0.99),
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
        "## Adverse slippage (bps, entry+exit pooled -- positive = worse than backtest)",
        "Positive p95 = worst adverse slippage seen in 95% of fills (use this to",
        "calibrate an execution-fidelity haircut). A raw signed delta CANCELS",
        "favorable vs adverse slippage across LONG/SHORT and entry/exit -- these",
        "values are direction/leg-aware (see `adverse_slippage_bps` in this script).",
        f"- median: {_fmt(summary['adverse_slippage_bps_median'])}",
        f"- p95:    {_fmt(summary['adverse_slippage_bps_p95'])}",
        f"- p99:    {_fmt(summary['adverse_slippage_bps_p99'])}",
        "",
        "## Adverse slippage -- entry leg only (bps)",
        f"- median: {_fmt(summary['entry_adverse_slippage_bps_median'])}",
        f"- p95:    {_fmt(summary['entry_adverse_slippage_bps_p95'])}",
        f"- p99:    {_fmt(summary['entry_adverse_slippage_bps_p99'])}",
        "",
        "## Adverse slippage -- exit leg only (bps)",
        f"- median: {_fmt(summary['exit_adverse_slippage_bps_median'])}",
        f"- p95:    {_fmt(summary['exit_adverse_slippage_bps_p95'])}",
        f"- p99:    {_fmt(summary['exit_adverse_slippage_bps_p99'])}",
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
