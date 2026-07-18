"""Study F — Seasonal Template (Extensibility Proof) (spec.md "Study F —
Seasonal Template (Extensibility Proof)").

Reads 1m klines DIRECTLY (``DataLoader.load_klines_1m``), NOT the Cribado
cache — the Phase-1 study proving the registry pattern extends to a
non-VP, non-cache data source with ZERO core-runner edits (design.md
Decision J): this module registers itself exactly like every other study;
``runner.py`` only needed a new dispatch entry (a data-plumbing concern,
not a study-logic one).

Buckets: ``month`` (1-12) and ``weekday`` (Monday=0..Sunday=6) from DAILY
open/close returns (October = month "10", the concrete worked example);
``hour`` (UTC 0-23) from HOURLY open/close returns, pooling every day in
range — the intraday counterpart, naturally reaching a larger N sooner than
the daily buckets. Every bucket is a CLOSED bar, never a forming one (no
look-ahead by construction — the caller only ever passes an already-
finalized ``[date_from, date_to]`` range, same convention as the rest of
SPE).

Never hardcodes textbook seasonal percentages (CLAUDE.md "Never hardcode
textbook percentages") — every P̂ is measured from
``data/btcusdt/klines_1m`` on disk; with ~180 days present, most per-year
cells legitimately report ``INSUFFICIENT_DATA`` (spec.md "Thin history
yields honest INSUFFICIENT_DATA").

Pure stdlib/pandas — MUST NEVER import ``nautilus_trader`` (design.md §3).
``DataLoader`` itself has no nautilus dependency (pandas/pyarrow only), so
no lazy-import boundary is needed here.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

import pandas as pd

from backend.probability.events import specs_phase1
from backend.probability.studies.registry import register_study
from backend.probability.types import StudyDefinition

STUDY_ID = "F"
STUDY_VERSION = "1.0.0"

BUCKET_MONTH = "month"
BUCKET_WEEKDAY = "weekday"
BUCKET_HOUR = "hour"

OCTOBER_MONTH = 10  # the study's concrete worked example (spec.md "October query")


def _default_load_klines_1m(
    date_from: str, date_to: str, *, symbol: str, data_dir: str
) -> pd.DataFrame:
    from backend.backtest.data_loader import DataLoader

    loader = DataLoader(data_dir=data_dir)
    return loader.load_klines_1m(date_from, date_to, symbol=symbol)


# Monkeypatchable module-level reference — tests replace this directly
# (`monkeypatch.setattr(seasonal, "load_klines_1m_fn", fake)`) so the
# default-venv suite never touches real Parquet files on disk (Batch 5 hard
# constraint: "monkeypatch the lazy loader").
load_klines_1m_fn: Callable[..., pd.DataFrame] = _default_load_klines_1m


@dataclass(frozen=True)
class DailyReturn:
    date: str  # YYYY-MM-DD
    year: int
    month: int
    weekday: int  # Monday=0
    open: float
    close: float
    return_bps: float


@dataclass(frozen=True)
class HourlyReturn:
    hour: int  # UTC 0-23
    open: float
    close: float
    return_bps: float


def klines_to_daily_returns(klines: pd.DataFrame | None) -> list[DailyReturn]:
    """Resample 1m klines to one open/close per UTC calendar date."""
    if klines is None or klines.empty:
        return []
    df = klines.copy()
    df["_date"] = pd.to_datetime(df["open_time"], unit="ms", utc=True).dt.date
    out: list[DailyReturn] = []
    for date_val, group in df.groupby("_date"):
        group = group.sort_values("open_time")
        open_px = float(group.iloc[0]["open"])
        close_px = float(group.iloc[-1]["close"])
        if open_px <= 0:
            continue
        return_bps = (close_px - open_px) / open_px * 10_000.0
        out.append(
            DailyReturn(
                date=date_val.isoformat(),
                year=date_val.year,
                month=date_val.month,
                weekday=date_val.weekday(),
                open=open_px,
                close=close_px,
                return_bps=return_bps,
            )
        )
    return sorted(out, key=lambda d: d.date)


def klines_to_hourly_returns(klines: pd.DataFrame | None) -> list[HourlyReturn]:
    """Resample 1m klines to one open/close per UTC hour-of-day, POOLING
    every day in range (hour 14 on day 1 and hour 14 on day 2 both
    contribute to the SAME ``hour=14`` bucket) — the intraday counterpart
    of the daily month/weekday buckets."""
    if klines is None or klines.empty:
        return []
    df = klines.copy()
    ts = pd.to_datetime(df["open_time"], unit="ms", utc=True)
    df["_hour_bucket"] = ts.dt.floor("h")
    out: list[HourlyReturn] = []
    for bucket_start, group in df.groupby("_hour_bucket"):
        group = group.sort_values("open_time")
        open_px = float(group.iloc[0]["open"])
        close_px = float(group.iloc[-1]["close"])
        if open_px <= 0:
            continue
        return_bps = (close_px - open_px) / open_px * 10_000.0
        out.append(
            HourlyReturn(
                hour=int(pd.Timestamp(bucket_start).hour), open=open_px, close=close_px,
                return_bps=return_bps,
            )
        )
    return out


STUDY_F = StudyDefinition(
    id=STUDY_ID,
    family="F",
    version=STUDY_VERSION,
    description=(
        "Seasonal template (non-VP, non-cache) — month/weekday/hour-of-day "
        "return buckets read DIRECTLY from klines (mean return bps, "
        "hit-rate-positive Wilson CI, per-year breakdown). Extensibility "
        "proof: registers via the SAME StudyDefinition + registry pattern "
        "as every other study, zero core-runner edits (design.md "
        "Decision J)."
    ),
    required_features=("klines_1m",),
    event_spec=None,
    outcome_specs=specs_phase1.SEASONAL_OUTCOME_KEYS,
    strata=("year",),
    min_n=50,
    lookback_policy="klines_direct_no_cache",
    no_lookahead_rules=("only closed daily/hourly bars are bucketed, never a forming bar",),
)

register_study(STUDY_F)
