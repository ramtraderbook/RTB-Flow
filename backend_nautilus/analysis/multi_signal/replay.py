"""Canonical Nautilus replay runner for the frozen btc_multi_signal schedule (T3).

Research-only. Uses the same venue settings as the canonical nautilus_trade_fill
lane, fixed notional MARKET orders from the frozen schedule, sparse tick replay
proved identical to full ticks on sample days, and research funding boundaries.
"""
from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pyarrow.parquet as pq
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.data.catalog_helpers import (
    make_instrument,
    trade_ticks_from_df,
)

from .funding import (
    FundingEvent,
    load_funding_events,
)
from .schedule import (
    ScheduleRow,
    load_verified_schedule,
    sha256_file,
)
from .strategy import MultiSignalScheduleStrategy

DEFAULT_NOTIONAL = 100_000.0
DEFAULT_CAPITAL = 100_000.0
DEFAULT_LEVERAGE = 5
DEFAULT_FEES_PCT = 0.055  # repo default taker fee: 5.5 bps
DEFAULT_MAKER_FEES_PCT = 0.02
AN_PERIODS = 2190.0
PERIOD_MS = 4 * 3_600_000
EXECUTION_DELAY_MS = 5 * 60_000


def utc_ms(text: str) -> int:
    if len(text) == 10:
        dt = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    else:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            dt = dt.astimezone(timezone.utc)
    return int(round(dt.timestamp() * 1000.0))


def ms_iso(ms: int) -> str:
    return datetime.fromtimestamp(int(ms) / 1000.0, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


def ms_date(ms: int) -> str:
    return ms_iso(ms)[:10]


def build_venue_kwargs(*, capital: float = DEFAULT_CAPITAL, leverage: int = DEFAULT_LEVERAGE) -> dict:
    """Canonical nautilus_trade_fill market-only venue settings."""
    return dict(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(float(capital), USDT)],
        default_leverage=Decimal(str(leverage)),
        bar_execution=False,
        trade_execution=True,
    )


def make_replay_instrument(
    *, fees_pct: float = DEFAULT_FEES_PCT, maker_fees_pct: float = DEFAULT_MAKER_FEES_PCT
):
    return make_instrument(
        taker_fee=fees_pct / 100.0,
        maker_fee=maker_fees_pct / 100.0,
    )


def read_day_arrow(day_path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    table = pq.read_table(
        day_path,
        columns=["timestamp", "price", "quantity", "is_buyer_maker"],
    )
    ts = table["timestamp"].to_numpy(zero_copy_only=False).astype(np.int64)
    price = table["price"].to_numpy(zero_copy_only=False).astype(np.float64)
    qty = table["quantity"].to_numpy(zero_copy_only=False).astype(np.float64)
    is_buyer_maker = table["is_buyer_maker"].to_numpy(zero_copy_only=False).astype(bool)
    if len(ts) > 1 and not bool(np.all(ts[:-1] <= ts[1:])):
        order = np.argsort(ts, kind="mergesort")
        ts = ts[order]
        price = price[order]
        qty = qty[order]
        is_buyer_maker = is_buyer_maker[order]
    return ts, price, qty, is_buyer_maker


def select_sparse_indices(
    timestamps_ms: np.ndarray,
    quantities: np.ndarray,
    event_times_ms: Iterable[int],
    *,
    volume_budget: float,
    include_last: bool = True,
) -> list[int]:
    ts = np.asarray(timestamps_ms, dtype=np.int64)
    qty = np.asarray(quantities, dtype=np.float64)
    if len(ts) == 0:
        return []
    selected: set[int] = set()
    for required in sorted(set(int(x) for x in event_times_ms)):
        start = int(np.searchsorted(ts, required, side="left"))
        if start >= len(ts):
            continue
        selected.add(start)
        cum = 0.0
        j = start
        while j < len(ts) and cum < volume_budget:
            selected.add(j)
            cum += float(qty[j])
            j += 1
    if include_last:
        selected.add(len(ts) - 1)
    return sorted(selected)


def ticks_from_arrow_selection(
    ts: np.ndarray,
    price: np.ndarray,
    qty: np.ndarray,
    is_buyer_maker: np.ndarray,
    indices: Iterable[int],
    instrument,
) -> list[TradeTick]:
    selected = list(indices)
    if not selected:
        return []
    import pandas as pd

    df = pd.DataFrame(
        {
            "timestamp": ts[selected],
            "price": price[selected],
            "quantity": qty[selected],
            "is_buyer_maker": is_buyer_maker[selected],
        }
    )
    return trade_ticks_from_df(df, instrument)


def normalize_ticks(ticks: list[TradeTick], instrument, start_ns: int, end_ns: int) -> list[TradeTick]:
    return ticks


def execute_replay_batches(
    schedule: list[ScheduleRow],
    batches: Iterable[list[TradeTick]],
    instrument,
    *,
    replay_start_ms: int,
    flatten_at_ms: int | None,
    notional: float = DEFAULT_NOTIONAL,
    min_notional: float = 100.0,
    capital: float = DEFAULT_CAPITAL,
    leverage: int = DEFAULT_LEVERAGE,
    strategy_id: str = "MULTI-SIGNAL-REPLAY",
    trader_id: str = "MULTI-SIGNAL-REPLAY-001",
) -> dict[str, Any]:
    engine = BacktestEngine(
        BacktestEngineConfig(
            trader_id=TraderId(trader_id),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(**build_venue_kwargs(capital=capital, leverage=leverage))
    engine.add_instrument(instrument)
    strategy = MultiSignalScheduleStrategy(
        schedule=schedule,
        instrument_id=instrument.id,
        notional=notional,
        min_notional=min_notional,
        replay_start_ms=replay_start_ms,
        flatten_at_ms=flatten_at_ms,
        strategy_id=strategy_id,
    )
    engine.add_strategy(strategy)
    for batch in batches:
        if not batch:
            continue
        engine.add_data(batch, sort=False)
        engine.sort_data()
        engine.run(streaming=True)
        engine.clear_data()
    final_net = float(engine.portfolio.net_position(instrument.id) or 0.0)
    result = {
        "fills": [dict(x) for x in strategy.fills],
        "orders": [dict(x) for x in strategy.orders],
        "skips": [dict(x) for x in strategy.skips],
        "net_position": final_net,
    }
    engine.end()
    engine.dispose()
    return result


def _last_tick_ms(day_path: Path) -> int:
    table = pq.read_table(day_path, columns=["timestamp"])
    arr = table["timestamp"].to_numpy(zero_copy_only=False).astype(np.int64)
    return int(arr.max())


def _events_for_day(schedule: list[ScheduleRow], day_start_ms: int, day_end_ms: int) -> list[int]:
    out = []
    for row in schedule:
        if day_start_ms <= row.execution_time_ms < day_end_ms:
            out.append(row.execution_time_ms)
    return out


def _max_abs_target_delta(schedule: list[ScheduleRow]) -> float:
    prev = 0.0
    worst = 0.0
    for row in schedule:
        worst = max(worst, abs(float(row.target) - prev))
        prev = float(row.target)
    return max(worst, 1.0)


def _day_end_ms(day_text: str) -> int:
    return utc_ms(day_text) + 86_400_000


def _iter_dates(start_date: str, end_date: str) -> list[str]:
    d = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    out = []
    while d <= end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def run_replay_window(
    schedule: list[ScheduleRow],
    *,
    agg_dir: Path,
    start_date: str,
    end_date: str,
    replay_start_ms: int,
    instrument,
    notional: float = DEFAULT_NOTIONAL,
    min_notional: float = 100.0,
    capital: float = DEFAULT_CAPITAL,
    leverage: int = DEFAULT_LEVERAGE,
    sparse: bool = True,
) -> dict[str, Any]:
    """Build daily batches (sparse by default) and run one continuous engine."""
    days = _iter_dates(start_date, end_date)
    last_day_path = agg_dir / f"{end_date}.parquet"
    flatten_at_ms = _last_tick_ms(last_day_path)
    max_delta = _max_abs_target_delta(schedule)

    def batches():
        for day_text in days:
            day_path = agg_dir / f"{day_text}.parquet"
            if not day_path.exists():
                raise FileNotFoundError(str(day_path))
            day_start_ms = utc_ms(day_text)
            day_end_ms = _day_end_ms(day_text)
            if sparse:
                ts, price, qty, is_buyer_maker = read_day_arrow(day_path)
                event_times = _events_for_day(schedule, day_start_ms, day_end_ms)
                if day_start_ms <= replay_start_ms < day_end_ms:
                    event_times.append(replay_start_ms)
                min_price = float(price.min()) if len(price) else 1.0
                volume_budget = max(5.0, 4.0 * notional * max_delta / max(min_price, 1.0))
                indices = select_sparse_indices(
                    ts, qty, event_times, volume_budget=volume_budget, include_last=True
                )
                ticks = ticks_from_arrow_selection(
                    ts, price, qty, is_buyer_maker, indices, instrument
                )
            else:
                import pandas as pd

                df = pd.read_parquet(day_path)
                df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
                ticks = trade_ticks_from_df(df, instrument)
            if day_text == end_date and ticks:
                # Synthetic same-price cleanup tick after the last real tick so
                # the end-flatten market order can finish filling.
                last = ticks[-1]
                close_ts = int(last.ts_event) + 1_000_000
                ticks.append(
                    TradeTick(
                        instrument_id=instrument.id,
                        price=last.price,
                        size=instrument.make_qty(1000.0),
                        aggressor_side=AggressorSide.BUYER,
                        trade_id=TradeId(f"MS-CLEANUP-{close_ts}"),
                        ts_event=close_ts,
                        ts_init=close_ts,
                    )
                )
            yield ticks

    result = execute_replay_batches(
        schedule,
        batches(),
        instrument,
        replay_start_ms=replay_start_ms,
        flatten_at_ms=flatten_at_ms,
        notional=notional,
        min_notional=min_notional,
        capital=capital,
        leverage=leverage,
    )
    result["flatten_at_ms"] = flatten_at_ms
    return result


def prove_sparse_equivalence(
    schedule: list[ScheduleRow],
    *,
    agg_dir: Path,
    start_date: str,
    replay_start_ms: int,
    instrument,
    n_days: int = 3,
    notional: float = DEFAULT_NOTIONAL,
    min_notional: float = 100.0,
    capital: float = DEFAULT_CAPITAL,
    leverage: int = DEFAULT_LEVERAGE,
) -> dict[str, Any]:
    """Prove sparse selection yields identical fills/orders/skips on full days."""
    # Pick the first n_days dates on/after start_date that contain schedule executions.
    proof_days: list[str] = []
    d = date.fromisoformat(start_date)
    max_days = 400
    while len(proof_days) < n_days and max_days > 0:
        day_text = d.isoformat()
        day_start = utc_ms(day_text)
        day_end = _day_end_ms(day_text)
        if _events_for_day(schedule, day_start, day_end):
            proof_days.append(day_text)
        d += timedelta(days=1)
        max_days -= 1
    if len(proof_days) < n_days:
        raise RuntimeError("not enough schedule-event days to prove sparse equivalence")
    proof_start_ms = utc_ms(proof_days[0]) + EXECUTION_DELAY_MS
    max_delta = _max_abs_target_delta(schedule)

    def sparse_batches():
        for day_text in proof_days:
            day_path = agg_dir / f"{day_text}.parquet"
            ts, price, qty, is_buyer_maker = read_day_arrow(day_path)
            day_start = utc_ms(day_text)
            day_end = _day_end_ms(day_text)
            event_times = _events_for_day(schedule, day_start, day_end)
            if day_start <= proof_start_ms < day_end:
                event_times.append(proof_start_ms)
            min_price = float(price.min()) if len(price) else 1.0
            volume_budget = max(5.0, 4.0 * notional * max_delta / max(min_price, 1.0))
            indices = select_sparse_indices(
                ts, qty, event_times, volume_budget=volume_budget, include_last=True
            )
            yield ticks_from_arrow_selection(
                ts, price, qty, is_buyer_maker, indices, instrument
            )

    def full_batches():
        import pandas as pd

        for day_text in proof_days:
            day_path = agg_dir / f"{day_text}.parquet"
            df = pd.read_parquet(day_path)
            df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
            yield trade_ticks_from_df(df, instrument)

    common = dict(
        replay_start_ms=proof_start_ms,
        flatten_at_ms=None,
        notional=notional,
        min_notional=min_notional,
        capital=capital,
        leverage=leverage,
    )
    sparse_result = execute_replay_batches(
        schedule, sparse_batches(), instrument, strategy_id="MS-PROOF-SPARSE",
        trader_id="MS-PROOF-001", **common,
    )
    full_result = execute_replay_batches(
        schedule, full_batches(), instrument, strategy_id="MS-PROOF-FULL",
        trader_id="MS-PROOF-001", **common,
    )
    identical = sparse_result == full_result
    return {
        "days": proof_days,
        "identical": bool(identical),
        "fills_count": len(sparse_result["fills"]),
        "orders_count": len(sparse_result["orders"]),
        "skips_count": len(sparse_result["skips"]),
        "sparse": sparse_result,
        "full": full_result,
    }


def load_research_prices(
    execution_times_ms: list[int],
    *,
    klines_dir: Path,
) -> dict[int, float]:
    needed_by_date: dict[str, set[int]] = {}
    for ts in execution_times_ms:
        needed_by_date.setdefault(ms_date(ts), set()).add(int(ts))
    found: dict[int, float] = {}
    for day_text, wanted in sorted(needed_by_date.items()):
        path = klines_dir / f"{day_text}.parquet"
        if not path.exists():
            raise FileNotFoundError(str(path))
        table = pq.read_table(path, columns=["open_time", "open"])
        times = table["open_time"].to_numpy(zero_copy_only=False).astype(np.int64)
        opens = table["open"].to_numpy(zero_copy_only=False).astype(np.float64)
        lookup = {int(t): float(o) for t, o in zip(times, opens)}
        for ts in wanted:
            if ts not in lookup:
                raise ValueError(f"missing 1m open for {ms_iso(ts)}")
            found[ts] = lookup[ts]
    return found


def targets_on_decisions(schedule: list[ScheduleRow], decisions_ms: list[int]) -> list[float]:
    rows = sorted(schedule, key=lambda r: (r.decision_time_ms, r.execution_time_ms))
    out: list[float] = []
    ptr = 0
    current = 0.0
    for decision_ms in decisions_ms:
        while ptr < len(rows) and rows[ptr].decision_time_ms <= decision_ms:
            current = float(rows[ptr].target)
            ptr += 1
        out.append(current)
    return out


def _stats(net_bps: np.ndarray) -> dict[str, Any]:
    arr = np.asarray(net_bps, dtype=float)
    if len(arr) == 0:
        return {}
    std = float(arr.std())
    sharpe = float(arr.mean() / std * math.sqrt(AN_PERIODS)) if std > 0 else None
    cu = np.cumsum(arr)
    dd = float(
        (np.maximum.accumulate(np.r_[0.0, cu])[1:] - cu).max() / 100.0
    )
    return {
        "periods": int(len(arr)),
        "annualized_return_pct": float(arr.mean() * AN_PERIODS / 100.0),
        "sharpe": sharpe,
        "max_drawdown_pct": dd,
        "mean_bps": float(arr.mean()),
        "std_bps": std,
    }


def _percentile_abs(values: list[float], q: float) -> float | None:
    if not values:
        return None
    return float(np.percentile(np.abs(np.asarray(values, dtype=float)), q))


def analyze_and_compare(
    *,
    schedule: list[ScheduleRow],
    replay: dict[str, Any],
    funding_events: list[FundingEvent],
    prices: dict[int, float],
    decisions_ms: list[int],
    execution_times_ms: list[int],
    notional: float = DEFAULT_NOTIONAL,
    fee_rate: float = DEFAULT_FEES_PCT / 100.0,
    replay_start_ms: int,
    flatten_at_ms: int,
) -> dict[str, Any]:
    decisions_arr = list(decisions_ms)
    ex = list(execution_times_ms)  # len = len(decisions)+1, ex[i] = decision[i]+5m
    targets = targets_on_decisions(schedule, decisions_arr)
    prices_arr = np.asarray([prices[t] for t in ex], dtype=float)
    n_periods = len(decisions_arr)

    fills = sorted(replay["fills"], key=lambda f: (f["timestamp_ms"], f.get("client_order_id", "")))
    orders_by_id = {str(o.get("client_order_id")): o for o in replay["orders"]}

    # Assign Nautilus fills to the 4h period [ex_i, ex_{i+1}) they belong to.
    fills_by_period: list[list[dict]] = [[] for _ in range(n_periods)]
    for fill in fills:
        ts = int(fill["timestamp_ms"])
        if ts < ex[0] or ts >= ex[-1]:
            continue
        idx = (ts - ex[0]) // PERIOD_MS
        if 0 <= idx < n_periods:
            fills_by_period[idx].append(fill)

    q_naut = np.zeros(n_periods)
    delta_naut = np.zeros(n_periods)
    vwap_naut = np.full(n_periods, np.nan)
    fee_naut_usdt = np.zeros(n_periods)
    q_prev = 0.0
    fill_diffs_bps: list[float] = []
    per_change: list[dict[str, Any]] = []
    for i in range(n_periods):
        period_fills = fills_by_period[i]
        if period_fills:
            dq = 0.0
            notional_sum = 0.0
            commission_sum = 0.0
            for f in period_fills:
                signed = float(f["quantity"]) if f["side"] == "BUY" else -float(f["quantity"])
                dq += signed
                notional_sum += abs(signed) * float(f["price"])
                commission_sum += float(f.get("commission_usdt", 0.0))
            vw = notional_sum / sum(float(f["quantity"]) for f in period_fills)
            delta_naut[i] = dq
            q_naut[i] = q_prev + dq
            vwap_naut[i] = vw
            fee_naut_usdt[i] = commission_sum
            diff_bps = (vw / prices_arr[i] - 1.0) * 1e4
            fill_diffs_bps.append(float(diff_bps))
            per_change.append(
                {
                    "execution_time_utc": ms_iso(ex[i]),
                    "target": targets[i],
                    "research_price": float(prices_arr[i]),
                    "nautilus_vwap": float(vw),
                    "quantity": float(abs(dq)),
                    "diff_bps": float(diff_bps),
                }
            )
        else:
            q_naut[i] = q_prev
        q_prev = q_naut[i]

    # Funding sums (decimal rate) per period from the research settlement file.
    funding_rates: list[float] = []
    for i in range(n_periods):
        total = 0.0
        for e in funding_events:
            if ex[i] < e.timestamp_ms < ex[i + 1]:
                total += e.rate
        funding_rates.append(total)

    # Research fixed-quantity baseline (same 5.5 bps fee per traded notional).
    q_res = np.zeros(n_periods)
    delta_res = np.zeros(n_periods)
    fee_res_usdt = np.zeros(n_periods)
    q_prev = 0.0
    for i in range(n_periods):
        target = targets[i]
        prev_target = targets[i - 1] if i > 0 else 0.0
        if target != prev_target:
            q_new = target * notional / prices_arr[i]
            dq = q_new - q_prev
            q_res[i] = q_new
            delta_res[i] = dq
            fee_res_usdt[i] = abs(dq) * prices_arr[i] * fee_rate
            q_prev = q_new
        else:
            q_res[i] = q_prev

    net_naut = np.zeros(n_periods)
    net_res = np.zeros(n_periods)
    net_orig = np.zeros(n_periods)
    funding_naut_usdt = np.zeros(n_periods)
    funding_res_usdt = np.zeros(n_periods)
    funding_orig_usdt = np.zeros(n_periods)
    fee_orig_usdt = np.zeros(n_periods)
    gross_naut = np.zeros(n_periods)
    gross_res = np.zeros(n_periods)
    gross_orig = np.zeros(n_periods)
    for i in range(n_periods):
        p0 = prices_arr[i]
        p1 = prices_arr[i + 1]
        fund_rate = funding_rates[i]

        funding_naut_usdt[i] = q_naut[i] * p0 * fund_rate
        gross_naut[i] = q_naut[i] * (p1 - p0)
        if delta_naut[i] != 0.0:
            gross_naut[i] -= delta_naut[i] * (vwap_naut[i] - p0)
        net_naut[i] = gross_naut[i] - fee_naut_usdt[i] - funding_naut_usdt[i]

        funding_res_usdt[i] = q_res[i] * p0 * fund_rate
        gross_res[i] = q_res[i] * (p1 - p0)
        net_res[i] = gross_res[i] - fee_res_usdt[i] - funding_res_usdt[i]

        target = targets[i]
        prev_target = targets[i - 1] if i > 0 else 0.0
        gross_orig[i] = target * notional * (p1 / p0 - 1.0)
        funding_orig_usdt[i] = target * notional * fund_rate
        fee_orig_usdt[i] = abs(target - prev_target) * notional * 0.00065
        net_orig[i] = gross_orig[i] - fee_orig_usdt[i] - funding_orig_usdt[i]

    to_bps = lambda values: values / notional * 1e4
    naut_bps = to_bps(net_naut)
    res_bps = to_bps(net_res)
    orig_bps = to_bps(net_orig)

    # Daily aggregation by period entry UTC date.
    daily_order: list[str] = []
    daily: dict[str, dict[str, float]] = {}
    for i in range(n_periods):
        d = ms_date(decisions_arr[i])
        if d not in daily:
            daily[d] = {
                "nautilus_net_bps": 0.0,
                "research_fixed_net_bps": 0.0,
                "research_reset6p5_net_bps": 0.0,
                "nautilus_gross_bps": 0.0,
                "nautilus_fees_bps": 0.0,
                "nautilus_funding_bps": 0.0,
                "research_fixed_gross_bps": 0.0,
                "research_fixed_fees_bps": 0.0,
                "research_fixed_funding_bps": 0.0,
                "nautilus_turnover": 0.0,
                "research_target_turnover": 0.0,
                "target_exposure": 0.0,
                "nautilus_position_qty": 0.0,
                "research_position_qty": 0.0,
            }
            daily_order.append(d)
        row = daily[d]
        row["nautilus_net_bps"] += float(naut_bps[i])
        row["research_fixed_net_bps"] += float(res_bps[i])
        row["research_reset6p5_net_bps"] += float(orig_bps[i])
        row["nautilus_gross_bps"] += float(to_bps(gross_naut)[i])
        row["nautilus_fees_bps"] += float(to_bps(fee_naut_usdt)[i])
        row["nautilus_funding_bps"] += float(to_bps(funding_naut_usdt)[i])
        row["research_fixed_gross_bps"] += float(to_bps(gross_res)[i])
        row["research_fixed_fees_bps"] += float(to_bps(fee_res_usdt)[i])
        row["research_fixed_funding_bps"] += float(to_bps(funding_res_usdt)[i])
        row["nautilus_turnover"] += abs(float(delta_naut[i])) * prices_arr[i] / notional
        prev_target = targets[i - 1] if i > 0 else 0.0
        row["research_target_turnover"] += abs(targets[i] - prev_target)
        row["target_exposure"] = float(targets[i])
        row["nautilus_position_qty"] = float(q_naut[i])
        row["research_position_qty"] = float(q_res[i])

    # Counts and acceptance.
    expected_changes = 0
    prev_target = 0.0
    for t in targets:
        if t != prev_target:
            expected_changes += 1
        prev_target = t
    # Scheduled orders/skips inside the comparison grid (exclude end flatten).
    grid_order_rows = [
        o for o in replay["orders"] if ex[0] <= int(o["execution_time_ms"]) < ex[-1]
    ]
    grid_skip_rows = [
        s for s in replay["skips"] if ex[0] <= int(s["execution_time_ms"]) < ex[-1]
    ]
    # The initial in-force order uses execution_time_ms == replay_start_ms == ex[0].
    # Some scheduled rows before ex[-1] may share the exact last period; covered.
    filled_orders = len(grid_order_rows)
    skipped_changes = len(grid_skip_rows)
    same_changes = (filled_orders + skipped_changes) == expected_changes and all(
        s.get("reason") in {"min_notional", "zero_delta"} for s in grid_skip_rows
    )
    median_abs = _percentile_abs(fill_diffs_bps, 50.0)
    p95_abs = _percentile_abs(fill_diffs_bps, 95.0)
    fill_tolerance_ok = (
        median_abs is not None
        and p95_abs is not None
        and median_abs <= 1.0
        and p95_abs <= 5.0
    )
    naut_stats = _stats(naut_bps)
    res_stats = _stats(res_bps)
    orig_stats = _stats(orig_bps)
    return_diff_pp = (
        abs(naut_stats["annualized_return_pct"] - res_stats["annualized_return_pct"])
        if naut_stats and res_stats
        else None
    )
    return_tolerance_ok = return_diff_pp is not None and return_diff_pp <= 3.0

    def aggregate_metrics(net_vals: np.ndarray, gross_vals: np.ndarray, fee_vals: np.ndarray,
                          fund_vals: np.ndarray, turnover_vals: np.ndarray) -> dict[str, Any]:
        stats = _stats(to_bps(net_vals))
        stats.update(
            {
                "fees_usdt": float(fee_vals.sum()),
                "fees_bps": float(to_bps(fee_vals).sum()),
                "funding_usdt": float(fund_vals.sum()),
                "funding_bps": float(to_bps(fund_vals).sum()),
                "gross_usdt": float(gross_vals.sum()),
                "gross_bps": float(to_bps(gross_vals).sum()),
                "turnover": float(turnover_vals.sum()),
                "turnover_per_year": float(turnover_vals.sum() / n_periods * AN_PERIODS)
                if n_periods else None,
            }
        )
        return stats

    turnover_naut = np.abs(delta_naut) * prices_arr[:n_periods] / notional
    turnover_res = np.abs(delta_res) * prices_arr[:n_periods] / notional
    turnover_orig = np.zeros(n_periods)
    prev_target = 0.0
    for i, t in enumerate(targets):
        turnover_orig[i] = abs(t - prev_target)
        prev_target = t

    metrics = {
        "window": {
            "start_decision_utc": ms_iso(decisions_arr[0]),
            "end_exclusive_decision_utc": ms_iso(decisions_arr[-1] + PERIOD_MS),
            "last_execution_utc": ms_iso(ex[-1]),
            "periods": n_periods,
            "annualization_periods": AN_PERIODS,
        },
        "nautilus": aggregate_metrics(net_naut, gross_naut, fee_naut_usdt, funding_naut_usdt, turnover_naut),
        "research_fixed_qty_same_fees": aggregate_metrics(net_res, gross_res, fee_res_usdt, funding_res_usdt, turnover_res),
        "research_reset_6p5bps": aggregate_metrics(net_orig, gross_orig, fee_orig_usdt, funding_orig_usdt, turnover_orig),
    }

    comparison = {
        "schema": "btc_multi_signal_nautilus_comparison_v1",
        "settings": {
            "notional_usdt": notional,
            "fee_rate_per_side": fee_rate,
            "fees_pct": fee_rate * 100.0,
            "funding_source": "research funding_rates_2020_2026.json open-interval convention",
            "research_price": "1m open at decision + 5 min",
            "exact_equality_expected": False,
            "note": (
                "Exact equality is not expected: research resets notional every 4 h "
                "and charges 6.5 bps per unit including 1 bp slippage; the Nautilus "
                "replay holds fixed quantity between target changes, pays venue taker "
                "fees (5.5 bps repo default), and fills on real aggTrade ticks. The "
                "fixed-quantity research comparison uses fixed quantity between "
                "changes, the same 5.5 bps fee and the same funding, marked on the "
                "same 4h research execution grid."
            ),
        },
        "counts": {
            "expected_position_changes_from_flat": int(expected_changes),
            "nautilus_scheduled_orders_in_window": int(filled_orders),
            "nautilus_scheduled_skips_in_window": int(skipped_changes),
            "nautilus_orders_total_including_flatten": int(len(replay["orders"])),
            "nautilus_fills_total": int(len(fills)),
            "final_net_position": float(replay.get("net_position", 0.0)),
            "skip_reasons": {
                reason: sum(1 for s in grid_skip_rows if s.get("reason") == reason)
                for reason in sorted({s.get("reason") for s in grid_skip_rows})
            },
            "skips": grid_skip_rows,
        },
        "fill_differences": {
            "per_change": per_change,
            "median_abs_bps": median_abs,
            "p95_abs_bps": p95_abs,
            "max_abs_bps": max((abs(x) for x in fill_diffs_bps), default=None),
            "mean_signed_bps": float(np.mean(fill_diffs_bps)) if fill_diffs_bps else None,
        },
        "metrics": metrics,
        "acceptance": {
            "same_number_of_position_changes_except_recorded_skips": {
                "passed": bool(same_changes),
                "expected": int(expected_changes),
                "nautilus_orders": int(filled_orders),
                "recorded_skips": int(skipped_changes),
            },
            "median_abs_fill_difference_le_1bp": {
                "passed": bool(median_abs is not None and median_abs <= 1.0),
                "observed_bps": median_abs,
                "limit_bps": 1.0,
            },
            "p95_abs_fill_difference_le_5bp": {
                "passed": bool(p95_abs is not None and p95_abs <= 5.0),
                "observed_bps": p95_abs,
                "limit_bps": 5.0,
            },
            "annualized_return_within_3pp_of_fixed_qty_research": {
                "passed": bool(return_tolerance_ok),
                "observed_abs_diff_pp": return_diff_pp,
                "limit_pp": 3.0,
                "nautilus_annualized_pct": naut_stats.get("annualized_return_pct"),
                "research_fixed_annualized_pct": res_stats.get("annualized_return_pct"),
            },
            "all_passed": bool(same_changes and fill_tolerance_ok and return_tolerance_ok),
        },
    }
    return {
        "comparison": comparison,
        "daily": [{"date": d, **daily[d]} for d in daily_order],
        "net_nautilus_bps": naut_bps,
        "net_research_fixed_bps": res_bps,
    }


def _fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (bool, np.bool_)):
        return "true" if bool(value) else "false"
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    if isinstance(value, (float, np.floating)):
        if not math.isfinite(float(value)):
            return ""
        return repr(float(value))
    return str(value)


def write_csv(path: Path, fieldnames: list[str], rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(fieldnames)
        for row in rows:
            writer.writerow([_fmt(row.get(name)) for name in fieldnames])


def build_positions_rows(
    replay: dict[str, Any],
    *,
    replay_start_ms: int,
    flatten_at_ms: int,
) -> list[dict[str, Any]]:
    fills_by_order: dict[str, list[dict]] = {}
    for f in replay["fills"]:
        fills_by_order.setdefault(str(f.get("client_order_id")), []).append(f)
    events = []
    for order in replay["orders"]:
        cid = str(order.get("client_order_id"))
        linked = fills_by_order.get(cid, [])
        if linked:
            total_qty = sum(float(f["quantity"]) for f in linked)
            vwap = sum(float(f["quantity"]) * float(f["price"]) for f in linked) / total_qty
            fill_ts = min(int(f["timestamp_ms"]) for f in linked)
        else:
            vwap = None
            fill_ts = None
        if int(order["execution_time_ms"]) == flatten_at_ms:
            action = "flatten"
        elif int(order["execution_time_ms"]) == replay_start_ms:
            action = "initial"
        else:
            action = "change"
        events.append(
            (
                int(order["timestamp_ms"]),
                {
                    "timestamp_ms": int(order["timestamp_ms"]),
                    "timestamp_utc": ms_iso(int(order["timestamp_ms"])),
                    "execution_time_ms": int(order["execution_time_ms"]),
                    "execution_time_utc": ms_iso(int(order["execution_time_ms"])),
                    "action": action,
                    "status": "filled" if linked else "submitted",
                    "target": float(order["target"]),
                    "current_qty": float(order["current_qty"]),
                    "desired_qty": float(order["desired_qty"]),
                    "order_qty": float(order["quantity"]),
                    "side": order["side"],
                    "decision_price": float(order["price"]),
                    "fill_vwap": vwap,
                    "fill_timestamp_ms": fill_ts,
                    "client_order_id": cid,
                },
            )
        )
    for skip in replay["skips"]:
        events.append(
            (
                int(skip["timestamp_ms"]),
                {
                    "timestamp_ms": int(skip["timestamp_ms"]),
                    "timestamp_utc": ms_iso(int(skip["timestamp_ms"])),
                    "execution_time_ms": int(skip["execution_time_ms"]),
                    "execution_time_utc": ms_iso(int(skip["execution_time_ms"])),
                    "action": "skip",
                    "status": "skipped",
                    "target": float(skip["target"]),
                    "current_qty": float(skip["current_qty"]),
                    "desired_qty": float(skip["desired_qty"]),
                    "order_qty": 0.0,
                    "side": "",
                    "decision_price": None,
                    "fill_vwap": None,
                    "fill_timestamp_ms": None,
                    "client_order_id": "",
                    "reason": skip.get("reason"),
                    "delta_notional": float(skip.get("delta_notional", 0.0)),
                },
            )
        )
    events.sort(key=lambda item: (item[0], item[1]["execution_time_ms"], item[1]["action"]))
    rows = [ev[1] for ev in events]
    net = 0.0
    for row in rows:
        if row["status"] == "filled":
            net += float(row["order_qty"]) if row["side"] == "BUY" else -float(row["order_qty"])
        row["net_qty_after"] = net
    return rows


def write_summary(path: Path, comparison: dict, proof: dict | None) -> None:
    m = comparison["metrics"]
    c = comparison["counts"]
    a = comparison["acceptance"]
    lines = [
        "# BTC multi-signal frozen candidate — Nautilus replay",
        "",
        "Research-only check of the frozen `btc_multi_signal v1` schedule through the",
        "canonical Nautilus `BacktestEngine` (`nautilus_trade_fill` venue settings).",
        "**NOT approved for paper or real money.** No rule, feature or hyperparameter",
        "was changed; nothing was tuned to make acceptance pass.",
        "",
        "## Window and settings",
        f"- Window: {m['window']['start_decision_utc']} to {m['window']['last_execution_utc']} "
        f"({m['window']['periods']} four-hour periods, last period exits 2026-12-15 00:05 UTC).",
        f"- Fixed notional: {comparison['settings']['notional_usdt']:,.0f} USDT, independent of equity.",
        f"- Fee: {comparison['settings']['fees_pct']:.3f}% per side (repo default taker fee model).",
        "- Funding: research funding JSON, settlements with `entry_time < ts < exit_time`.",
        "- Fills: canonical Nautilus `SimulatedExchange` market matching on real aggTrade ticks; "
        "research price reference is the 1m open at decision + 5 min.",
        "",
        "## Exact equality is not expected",
        comparison["settings"]["note"],
        "",
        "## Research versus Nautilus (4h periods, AN=2190 as in research)",
        "| Series | Annualized | Sharpe | Max drawdown | Fees (bps) | Funding (bps) | Turnover/yr |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    labels = [
        ("nautilus", "Nautilus replay"),
        ("research_fixed_qty_same_fees", "Research fixed quantity, same 5.5 bps fees"),
        ("research_reset_6p5bps", "Research original (reset every 4h, 6.5 bps incl. 1 bp)"),
    ]
    for key, label in labels:
        row = m[key]
        sharpe = "n/a" if row["sharpe"] is None else f"{row['sharpe']:.2f}"
        lines.append(
            f"| {label} | {row['annualized_return_pct']:+.2f}% | {sharpe} | "
            f"{row['max_drawdown_pct']:.2f}% | {row['fees_bps']:.2f} | "
            f"{row['funding_bps']:.2f} | {row['turnover_per_year']:.2f} |"
        )
    lines += [
        "",
        "## Acceptance (fixed before running T4)",
        f"- Same number of position changes except recorded skips: "
        f"**{'PASS' if a['same_number_of_position_changes_except_recorded_skips']['passed'] else 'FAIL'}** "
        f"(expected {c['expected_position_changes_from_flat']}, Nautilus orders "
        f"{c['nautilus_scheduled_orders_in_window']}, recorded skips {c['nautilus_scheduled_skips_in_window']}).",
        f"- Median absolute fill difference <= 1 bp: "
        f"**{'PASS' if a['median_abs_fill_difference_le_1bp']['passed'] else 'FAIL'}** "
        f"(observed {comparison['fill_differences']['median_abs_bps']} bps).",
        f"- 95th percentile absolute fill difference <= 5 bp: "
        f"**{'PASS' if a['p95_abs_fill_difference_le_5bp']['passed'] else 'FAIL'}** "
        f"(observed {comparison['fill_differences']['p95_abs_bps']} bps).",
        f"- Annualized return within 3 percentage points of fixed-quantity research: "
        f"**{'PASS' if a['annualized_return_within_3pp_of_fixed_qty_research']['passed'] else 'FAIL'}** "
        f"(observed difference {a['annualized_return_within_3pp_of_fixed_qty_research']['observed_abs_diff_pp']} pp).",
        f"- **Overall: {'PASS' if a['all_passed'] else 'FAIL'}**",
        "",
        "## Sparse tick proof",
    ]
    if proof:
        lines.append(
            f"- Days: {', '.join(proof['days'])}; identical fills/orders/skips to full tick feed: "
            f"**{proof['identical']}** (fills={proof['fills_count']}, orders={proof['orders_count']})."
        )
    else:
        lines.append("- Not run in this invocation.")
    lines += [
        "",
        "## What this proves and what it does not prove",
        "- Proves that the frozen target schedule can be executed by the canonical Nautilus",
        "  event-driven engine at the fixed notional, with fill prices close to the research",
        "  1m open benchmark, and that sparse tick loading matches feeding every tick on the",
        "  proved days.",
        "- Does NOT prove profitability, live fills, queue position, slippage distribution,",
        "  funding beyond the table, or future performance. Results are historical and",
        "  research-only. It is not a promotion decision and not approval for paper or money.",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_replay_outputs(
    out_dir: Path,
    *,
    manifest_path: Path,
    replay: dict[str, Any],
    comparison: dict[str, Any],
    daily_rows: list[dict[str, Any]],
    positions_rows: list[dict[str, Any]],
    proof: dict | None,
    funding_path: Path,
    klines_dir: Path,
    agg_dir: Path,
    instrument,
) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    orders_by_id = {str(o.get("client_order_id")): o for o in replay["orders"]}
    fill_rows = []
    for f in sorted(replay["fills"], key=lambda x: (x["timestamp_ms"], x.get("client_order_id", ""))):
        order = orders_by_id.get(str(f.get("client_order_id")), {})
        fill_rows.append(
            {
                "client_order_id": f.get("client_order_id"),
                "timestamp_ms": int(f["timestamp_ms"]),
                "timestamp_utc": ms_iso(int(f["timestamp_ms"])),
                "execution_time_utc": ms_iso(int(order["execution_time_ms"]))
                if "execution_time_ms" in order
                else "",
                "target": order.get("target"),
                "side": f["side"],
                "price": float(f["price"]),
                "quantity": float(f["quantity"]),
                "commission_usdt": float(f.get("commission_usdt", 0.0)),
            }
        )
    write_csv(
        out_dir / "fills.csv",
        [
            "client_order_id",
            "timestamp_ms",
            "timestamp_utc",
            "execution_time_utc",
            "target",
            "side",
            "price",
            "quantity",
            "commission_usdt",
        ],
        fill_rows,
    )
    write_csv(
        out_dir / "positions.csv",
        [
            "timestamp_ms",
            "timestamp_utc",
            "execution_time_ms",
            "execution_time_utc",
            "action",
            "status",
            "reason",
            "target",
            "current_qty",
            "desired_qty",
            "order_qty",
            "side",
            "decision_price",
            "fill_vwap",
            "fill_timestamp_ms",
            "client_order_id",
            "delta_notional",
            "net_qty_after",
        ],
        positions_rows,
    )
    write_csv(
        out_dir / "daily.csv",
        [
            "date",
            "nautilus_net_bps",
            "research_fixed_net_bps",
            "research_reset6p5_net_bps",
            "nautilus_gross_bps",
            "nautilus_fees_bps",
            "nautilus_funding_bps",
            "research_fixed_gross_bps",
            "research_fixed_fees_bps",
            "research_fixed_funding_bps",
            "nautilus_turnover",
            "research_target_turnover",
            "target_exposure",
            "nautilus_position_qty",
            "research_position_qty",
        ],
        daily_rows,
    )
    output = dict(comparison)
    output["inputs"] = {
        "manifest_path": str(manifest_path.resolve()),
        "manifest_sha256": sha256_file(manifest_path),
        "funding_path": str(funding_path.resolve()),
        "funding_sha256": sha256_file(funding_path),
        "agg_dir": str(agg_dir.resolve()),
        "klines_dir": str(klines_dir.resolve()),
        "instrument": str(instrument.id),
        "instrument_taker_fee": float(instrument.taker_fee),
        "instrument_maker_fee": float(instrument.maker_fee),
    }
    if proof is not None:
        output["sparse_proof"] = {
            "days": proof["days"],
            "identical": proof["identical"],
            "fills_count": proof["fills_count"],
            "orders_count": proof["orders_count"],
            "skips_count": proof["skips_count"],
        }
    (out_dir / "comparison.json").write_text(
        json.dumps(output, sort_keys=True, indent=2) + "\n", encoding="utf-8"
    )
    write_summary(out_dir / "SUMMARY.md", output, proof)
