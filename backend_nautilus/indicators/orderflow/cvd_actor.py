"""CVDActor — NautilusTrader Actor that wraps CVDCalculator.

Fase 1 pilot: ports the CVD indicator from master to Nautilus Actor,
proving parity and performance targets.

Fase 2 Lote 1 update:
- Inherits BaseAccumulatorActor for shared warmup/bar-type scaffolding.
- Adds publish_data(CVDSnapshot) call on every bar close (FR-CF-1).
- data_dir injected via BaseAccumulatorActor.__init__ (FR-CF-2).

Design:
- CVDCalculator is the single source of truth (copied verbatim from master).
- CVDActor is a thin glue: subscribe, convert tick, call calculator, publish snapshot.
- RegistryAdapter holds the flat key-value output for downstream consumers.
- Warmup reads Binance klines parquet directly (Nautilus Bar lacks taker_buy_base_vol).
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from pathlib import Path

# OF1-A-010: `_seed_tf_from_df`'s `df: pd.DataFrame` annotation referenced
# `pd` without an import — harmless today only because
# `from __future__ import annotations` defers evaluation, but
# `typing.get_type_hints()` would raise NameError. A TYPE_CHECKING-only guard
# does NOT fix this (the import never executes at runtime, so get_type_hints
# still fails) — import unconditionally instead. Zero import-time cost
# concern here: base_accumulator_actor (imported below, unconditionally)
# already imports pandas at module scope, so it is already loaded.
import pandas as pd

from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import Bar, BarType, BarSpecification, TradeTick, DataType, CustomData
from nautilus_trader.model.enums import AggressorSide, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
    _make_bar_type,
    _bar_type_to_tf,
    INSTRUMENT_ID_STR,
)
from backend_nautilus.indicators.orderflow.cvd import (
    CVDCalculator,
    CONFLUENCE_TFS,
    divergence_confluence,
)
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Re-export helpers for test compatibility
# ---------------------------------------------------------------------------

_TF_TO_BAR_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "5m":  (5,  BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "1h":  (1,  BarAggregation.HOUR),
    "4h":  (4,  BarAggregation.HOUR),
    "1D":  (1,  BarAggregation.DAY),
}

# Which TF belongs to which reset cycle (mirrors CVDCalculator.reset_daily /
# reset_weekly / reset_quarterly). Used both to anchor reset timers to the
# UTC calendar (FIX-2) and to bound seed accumulation to the current reset
# horizon (FIX-3).
_TF_RESET_GROUP: dict[str, str] = {
    "5m": "daily",
    "15m": "daily",
    "1h": "weekly",
    "4h": "quarterly",
    "1D": "quarterly",
}


# ---------------------------------------------------------------------------
# UTC-calendar boundary helpers (pure functions — no Nautilus kernel needed)
# ---------------------------------------------------------------------------
#
# BUG (forensic audit, FIX-2): the previous _schedule_resets used
# clock.set_timer with plain intervals (days=1, weeks=1, days=91) anchored to
# ACTOR START, not the UTC calendar. An off-midnight live start caused a
# spurious intraday daily reset; weekly/quarterly had no UTC-alignment
# fallback at all (they'd fire every 7/91 days from whatever moment the actor
# happened to start, not Monday 00:00 UTC / quarter start).
#
# These helpers convert epoch ns/ms to a UTC datetime via a float division
# (`now_ns / 1e9` or `now_ms / 1000.0`) before computing the boundary. That
# float64 conversion DOES lose sub-second precision at this epoch magnitude —
# it is not integer arithmetic — so every boundary this module produces is
# only accurate to the nearest whole second. This is why
# `_on_quarterly_reset_timer` nudges by +1 SECOND (not +1ns) before
# recomputing the next boundary: a sub-second nudge would be silently
# absorbed by the float64 rounding and `_next_utc_quarter_start_ns` would
# return the SAME boundary again, causing an infinite immediate re-fire loop.
# MUST still be fed sim-time/clock nanoseconds/ms — never
# datetime.now()/time.time().

def _next_utc_midnight_ns(now_ns: int) -> int:
    """Next 00:00 UTC at or after `now_ns` (in ns since epoch)."""
    now_dt = datetime.fromtimestamp(now_ns / 1e9, tz=timezone.utc)
    midnight_today = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
    if now_dt > midnight_today:
        midnight_today += timedelta(days=1)
    return int(midnight_today.timestamp()) * 1_000_000_000


def _next_utc_monday_midnight_ns(now_ns: int) -> int:
    """Next Monday 00:00 UTC at or after `now_ns` (in ns since epoch)."""
    now_dt = datetime.fromtimestamp(now_ns / 1e9, tz=timezone.utc)
    midnight_today = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
    days_until_monday = (7 - midnight_today.weekday()) % 7  # Monday == 0
    candidate = midnight_today + timedelta(days=days_until_monday)
    if candidate < now_dt:
        candidate += timedelta(weeks=1)
    return int(candidate.timestamp()) * 1_000_000_000


def _next_utc_quarter_start_ns(now_ns: int) -> int:
    """Next quarter start (Jan/Apr/Jul/Oct 1, 00:00 UTC) at or after `now_ns`."""
    now_dt = datetime.fromtimestamp(now_ns / 1e9, tz=timezone.utc)
    for month in (1, 4, 7, 10):
        candidate = datetime(now_dt.year, month, 1, tzinfo=timezone.utc)
        if candidate >= now_dt:
            return int(candidate.timestamp()) * 1_000_000_000
    candidate = datetime(now_dt.year + 1, 1, 1, tzinfo=timezone.utc)
    return int(candidate.timestamp()) * 1_000_000_000


def _prev_utc_midnight_ms(now_ms: int) -> int:
    """Most recent 00:00 UTC at or before `now_ms` (in ms since epoch)."""
    now_dt = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc)
    midnight_today = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
    return int(midnight_today.timestamp()) * 1000


def _prev_utc_monday_midnight_ms(now_ms: int) -> int:
    """Most recent Monday 00:00 UTC at or before `now_ms` (in ms since epoch)."""
    now_dt = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc)
    midnight_today = datetime(now_dt.year, now_dt.month, now_dt.day, tzinfo=timezone.utc)
    days_since_monday = midnight_today.weekday()  # Monday == 0
    candidate = midnight_today - timedelta(days=days_since_monday)
    return int(candidate.timestamp()) * 1000


def _prev_utc_quarter_start_ms(now_ms: int) -> int:
    """Most recent quarter start (Jan/Apr/Jul/Oct 1, 00:00 UTC) at or before `now_ms`."""
    now_dt = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc)
    quarter_month = ((now_dt.month - 1) // 3) * 3 + 1
    candidate = datetime(now_dt.year, quarter_month, 1, tzinfo=timezone.utc)
    return int(candidate.timestamp()) * 1000


def _reset_horizon_start_ms(tf: str, now_ms: int) -> int:
    """Start of the CURRENT reset horizon for `tf`, given `now_ms` (ms since epoch).

    5m/15m reset daily -> horizon = most recent UTC midnight.
    1h resets weekly -> horizon = most recent UTC Monday midnight.
    4h/1D reset quarterly -> horizon = most recent UTC quarter start.
    """
    group = _TF_RESET_GROUP[tf]
    if group == "daily":
        return _prev_utc_midnight_ms(now_ms)
    elif group == "weekly":
        return _prev_utc_monday_midnight_ms(now_ms)
    return _prev_utc_quarter_start_ms(now_ms)


# ---------------------------------------------------------------------------
# CVDSnapshot — lightweight payload published on each bar close
# ---------------------------------------------------------------------------

class CVDSnapshot(NautilusData):
    """Snapshot of CVD state for one timeframe at bar close.

    Inherits from NautilusData so it can be published via Actor.publish_data
    and stored in RegistryAdapter.
    """

    def __new__(
        cls,
        instrument_id: str,
        timeframe: str,
        ts_event: int,
        ts_init: int,
        cvd: float,
        cvd_percentile: "float | None",
        cvd_change: float,
        cvd_direction: str,
        cvd_divergence: "str | None",
        cvd_divergence_bars_ago: int,
        cvd_divergence_strength: "str | None",
        cvd_divergence_hidden: "str | None",
        cvd_divergence_hidden_bars_ago: int,
        cvd_divergence_hidden_strength: "str | None",
        cvd_history: list,
    ) -> "CVDSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.timeframe = timeframe
        instance.cvd = cvd
        instance.cvd_percentile = cvd_percentile
        instance.cvd_change = cvd_change
        instance.cvd_direction = cvd_direction
        instance.cvd_divergence = cvd_divergence
        instance.cvd_divergence_bars_ago = cvd_divergence_bars_ago
        instance.cvd_divergence_strength = cvd_divergence_strength
        instance.cvd_divergence_hidden = cvd_divergence_hidden
        instance.cvd_divergence_hidden_bars_ago = cvd_divergence_hidden_bars_ago
        instance.cvd_divergence_hidden_strength = cvd_divergence_hidden_strength
        instance.cvd_history = cvd_history
        return instance

    def __repr__(self) -> str:
        return (
            f"CVDSnapshot(tf={self.timeframe}, cvd={self.cvd:.4f}, "
            f"cvd_percentile={self.cvd_percentile}, ts_event={self.ts_event})"
        )


# ---------------------------------------------------------------------------
# CVDActor
# ---------------------------------------------------------------------------

class CVDActor(BaseAccumulatorActor):
    """Thin glue between NautilusTrader and CVDCalculator.

    Lifecycle:
    - on_start: subscribe TradeTick + 5 BarTypes, schedule reset timers,
                trigger warmup.
    - on_trade_tick: convert tick to legacy dict, feed to CVDCalculator.
    - on_bar: identify TF, call close_period, build+publish CVDSnapshot.
    - Timer callbacks: reset_daily/weekly/quarterly on UTC schedule.
    - _seed_from_parquet: warmup from klines parquet (graceful on miss).
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths, WU-R2-FIX2): derivado de la raiz del
        # repo (no hardcodeado al clon de un desarrollador especifico) —
        # orderflow -> indicators -> backend_nautilus -> repo. Siempre
        # sobreescrito por los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        strict_warmup: bool = False,
        replay_start_ms: int | None = None,
    ) -> None:
        super().__init__(
            registry=registry,
            data_dir=data_dir,
            strict_warmup=strict_warmup,
            tfs=list(TIMEFRAMES.keys()),
            enable_daily_reset=False,  # CVD manages its own timers (daily/weekly/quarterly)
        )

        self._replay_start_ms = replay_start_ms
        self._cvd_calc = CVDCalculator()

        # Day-crossing fallback — date of last processed tick (UTC)
        self._last_date: datetime | None = None
        self._last_weekly_reset = None
        self._last_quarterly_reset = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        # Build bar types and subscribe (via base helpers)
        self._setup_bar_types()
        self._subscribe_all()

        # Schedule CVD-specific resets (daily/weekly/quarterly)
        self._schedule_resets()

        # Warmup from parquet (graceful — does not raise)
        self._seed_all_from_parquet(self._replay_start_ms)

    def _schedule_resets(self) -> None:
        """Schedule UTC-calendar-aligned reset timers (FIX-2).

        Daily  (00:00 UTC): resets 5m + 15m CVD.
        Weekly (Mon 00:00 UTC): resets 1h CVD.
        Quarterly (Jan/Apr/Jul/Oct 00:00 UTC): resets 4h + 1D CVD.

        Uses one-shot alerts (set_time_alert_ns) anchored to the next real
        UTC boundary — computed from the clock's current sim-time/wall-time
        (self.clock.timestamp_ns()), never datetime.now()/time.time() — then
        each callback reschedules the NEXT boundary. This fixes the previous
        bug where clock.set_timer(interval=...) anchored resets to actor
        START instead of the UTC calendar (spurious intraday daily reset on
        off-midnight live start; no UTC alignment at all for weekly/quarterly).

        In backtest (TestClock), alerts fire when clock advances past the
        alert time. In live, they fire on wall clock.
        """
        self._daily_alert_seq = 0
        self._weekly_alert_seq = 0
        self._quarterly_alert_seq = 0

        now_ns = self.clock.timestamp_ns()
        self._schedule_next_daily_alert(_next_utc_midnight_ns(now_ns))
        self._schedule_next_weekly_alert(_next_utc_monday_midnight_ns(now_ns))
        self._schedule_next_quarterly_alert(_next_utc_quarter_start_ns(now_ns))

    # ------------------------------------------------------------------
    # Alert (re)scheduling — one-shot, UTC-boundary-anchored
    # ------------------------------------------------------------------

    def _schedule_next_daily_alert(self, alert_ns: int) -> None:
        self._daily_alert_seq += 1
        self.clock.set_time_alert_ns(
            name=f"cvd_daily_reset_{self._daily_alert_seq}",
            alert_time_ns=alert_ns,
            callback=self._on_daily_reset_timer,
        )

    def _schedule_next_weekly_alert(self, alert_ns: int) -> None:
        self._weekly_alert_seq += 1
        self.clock.set_time_alert_ns(
            name=f"cvd_weekly_reset_{self._weekly_alert_seq}",
            alert_time_ns=alert_ns,
            callback=self._on_weekly_reset_timer,
        )

    def _schedule_next_quarterly_alert(self, alert_ns: int) -> None:
        self._quarterly_alert_seq += 1
        self.clock.set_time_alert_ns(
            name=f"cvd_quarterly_reset_{self._quarterly_alert_seq}",
            alert_time_ns=alert_ns,
            callback=self._on_quarterly_reset_timer,
        )

    # ------------------------------------------------------------------
    # Timer callbacks
    # ------------------------------------------------------------------

    def _on_daily_reset_timer(self, event) -> None:
        event_dt = datetime.fromtimestamp(event.ts_event / 1e9, tz=timezone.utc)
        event_date = event_dt.date()
        # Idempotency vs the day-crossing fallback (on_trade_tick): if a
        # post-midnight tick already reset for this UTC day, do NOT re-zero — a
        # second reset would discard the 5m/15m CVD accumulated between that tick
        # and this timer. In backtest the timer always fires before the
        # post-midnight tick, so _last_date is still the previous day here and
        # the reset proceeds normally (determinism preserved).
        if self._last_date is not None and self._last_date >= event_date:
            logger.debug(
                "CVD daily reset timer skipped: already reset for %s via fallback",
                event_date,
            )
        else:
            self._cvd_calc.reset_daily()
            self._last_date = event_date
            logger.debug("CVD daily reset fired (UTC-aligned): 5m + 15m")
        # UTC days are always exactly 86400s (no DST in UTC) — reschedule by
        # a fixed offset from the boundary that just fired, no recompute needed.
        self._schedule_next_daily_alert(event.ts_event + 86_400 * 1_000_000_000)

    def _on_weekly_reset_timer(self, event) -> None:
        event_date = datetime.fromtimestamp(event.ts_event / 1e9, tz=timezone.utc).date()
        if self._last_weekly_reset is None or self._last_weekly_reset < event_date:
            self._cvd_calc.reset_weekly()
            self._last_weekly_reset = event_date
            logger.debug("CVD weekly reset fired (UTC-aligned): 1h")
        self._schedule_next_weekly_alert(event.ts_event + 7 * 86_400 * 1_000_000_000)

    def _on_quarterly_reset_timer(self, event) -> None:
        event_date = datetime.fromtimestamp(event.ts_event / 1e9, tz=timezone.utc).date()
        if self._last_quarterly_reset is None or self._last_quarterly_reset < event_date:
            self._cvd_calc.reset_quarterly()
            self._last_quarterly_reset = event_date
            logger.debug("CVD quarterly reset fired (UTC-aligned): 4h + 1D")
        # Quarters have variable length (90/91/92 days) — recompute via the
        # boundary helper, seeded 1 SECOND past the boundary that just fired
        # (not 1ns: `datetime.fromtimestamp(ns / 1e9)` loses sub-second
        # precision at this epoch magnitude in float64, so a 1ns nudge is
        # silently absorbed and `_next_utc_quarter_start_ns` returns the SAME
        # boundary again, causing an infinite immediate re-fire loop). A
        # 1-second nudge is safely representable and still well within the
        # same UTC day for any realistic boundary.
        self._schedule_next_quarterly_alert(
            _next_utc_quarter_start_ns(event.ts_event + 1_000_000_000)
        )

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def _advance_calendar(self, current_date) -> None:
        previous = self._last_date
        if previous is not None and current_date > previous:
            self._cvd_calc.reset_daily()
            week_start = current_date - timedelta(days=current_date.weekday())
            previous_week = previous - timedelta(days=previous.weekday())
            if week_start > previous_week and (self._last_weekly_reset is None or self._last_weekly_reset < week_start):
                self._cvd_calc.reset_weekly()
                self._last_weekly_reset = week_start
            quarter_start = current_date.replace(month=((current_date.month - 1) // 3) * 3 + 1, day=1)
            if quarter_start > previous and (self._last_quarterly_reset is None or self._last_quarterly_reset < quarter_start):
                self._cvd_calc.reset_quarterly()
                self._last_quarterly_reset = quarter_start
        if previous is None or current_date > previous:
            self._last_date = current_date

    def on_trade_tick(self, tick: TradeTick) -> None:
        # Synthetic close ticks are injected only to let Nautilus match a
        # reduce-only native smoke close. They are execution plumbing, not market
        # flow data, and can arrive after bar actors advanced their active
        # periods. Do not feed them into CVDCalculator.
        if str(tick.trade_id).startswith("NATIVE-CLOSE-"):
            return

        # Day-crossing fallback for daily reset (safety net)
        tick_dt = datetime.fromtimestamp(tick.ts_event / 1e9, tz=timezone.utc)
        tick_date = tick_dt.date()
        self._advance_calendar(tick_date)

        # Convert Nautilus TradeTick to legacy dict
        # AggressorSide.SELLER means buyer is maker -> is_buyer_maker=True -> delta -qty
        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        trade_dict = {
            "price": float(tick.price),
            "quantity": float(tick.size),
            "is_buyer_maker": is_buyer_maker,
            "timestamp_ms": tick.ts_event // 1_000_000,
        }
        self._cvd_calc.add_trade(trade_dict)

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        # Derive period_start_ms: bar.ts_event is bar close (ns), offset by TF duration
        bar_close_ms = bar.ts_event // 1_000_000
        period_start_ms = bar_close_ms - TIMEFRAMES[tf] * 1000

        # Empty bars can precede the first trade after a calendar boundary.
        # Use the bar's period start so a midnight closing bar remains in the
        # preceding day; the timer and tick fallback share the same date guard.
        period_date = datetime.fromtimestamp(period_start_ms / 1000, tz=timezone.utc).date()
        self._advance_calendar(period_date)

        # Close the period in the calculator. Issue #268: MILLISECONDS end to
        # end — the warm-up seed stores klines `open_time` in ms, so the live
        # close must not append seconds (`period_start_ms / 1000.0`).
        self._cvd_calc.close_period(tf, float(period_start_ms))

        # Build snapshot from calculator state
        # get_all_indicators returns cvd_history_{tf} as hist[-50:] (matching master)
        all_ind = self._cvd_calc.get_all_indicators(tf)

        snapshot = CVDSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            timeframe=tf,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            cvd=self._cvd_calc._cvd[tf],
            cvd_percentile=all_ind[f"cvd_percentile_{tf}"],
            cvd_change=all_ind[f"cvd_change_{tf}"],
            cvd_direction=all_ind[f"cvd_direction_{tf}"],
            cvd_divergence=all_ind[f"cvd_divergence_{tf}"],
            cvd_divergence_bars_ago=all_ind[f"cvd_divergence_{tf}_bars_ago"],
            cvd_divergence_strength=all_ind[f"cvd_divergence_{tf}_strength"],
            cvd_divergence_hidden=all_ind[f"cvd_divergence_hidden_{tf}"],
            cvd_divergence_hidden_bars_ago=all_ind[f"cvd_divergence_hidden_{tf}_bars_ago"],
            cvd_divergence_hidden_strength=all_ind[f"cvd_divergence_hidden_{tf}_strength"],
            cvd_history=all_ind[f"cvd_history_{tf}"],  # already sliced to [-50:] by master
        )

        # Publish to registry (flat keys)
        self._registry.set_snapshot(tf, snapshot)

        # Confluencia multi-TF de divergencia CVD — lee del registry los
        # valores YA publicados para cada TF de CONFLUENCE_TFS (parity twin
        # del wiring legacy en module.py). Scalars planos, sin CVDSnapshot ni
        # adapter.py edit.
        regular = {
            t: self._registry.get(f"cvd_divergence_{t}") for t in CONFLUENCE_TFS
        }
        hidden = {
            t: self._registry.get(f"cvd_divergence_hidden_{t}") for t in CONFLUENCE_TFS
        }
        bullish_confluence, bearish_confluence = divergence_confluence(regular, hidden)
        self._registry.set("cvd_divergence_bullish_confluence", bullish_confluence)
        self._registry.set("cvd_divergence_bearish_confluence", bearish_confluence)

        # Publish snapshot on message bus (FR-CF-1)
        data_type = DataType(CVDSnapshot, metadata={"tf": tf})
        self.publish_data(data_type, snapshot)

    # ------------------------------------------------------------------
    # Warmup from Binance klines parquet
    # ------------------------------------------------------------------

    def _seed_all_from_parquet(
        self, replay_start_ms: int | None = None,
    ) -> None:
        """Seed CVDCalculator from klines parquet for all TFs.

        Uses the shared bounded loader via BaseAccumulatorActor helpers.
        CVD intentionally does NOT declare WARMUP_MAX_BARS_BY_TF — absolute
        CVD values require full history for correct cvd_direction comparisons.

        FIX-3 (forensic audit): the seed is bounded to the CURRENT reset
        horizon per TF (most recent UTC daily/weekly/quarterly boundary at or
        before "now") — matching what organic replay would have accumulated
        since the last reset. Without this bound, the full parquet history
        gets summed unconditionally into the running _cvd, which can far
        exceed the organic post-reset value.

        "now" is replay_start_ms when known (backtest engine_runner path);
        otherwise the actor's own clock (sim-time in backtest, wall-time in
        live via Nautilus's Clock abstraction — never datetime.now()/time.time()).

        Graceful on missing file: log WARNING, zero-init, mark warmed_up=True.
        """
        now_ms = replay_start_ms if replay_start_ms is not None else self.clock.timestamp_ms()
        df = self._load_klines_bounded(now_ms)
        if df is None:
            logger.warning(
                "CVD warmup: no klines_1m parquet files found in %s. "
                "Starting with zero CVD (graceful).",
                self._data_dir / "btcusdt" / "klines_1m",
            )
            for tf in TIMEFRAMES:
                self._is_warmed_up[tf] = True
            return

        for tf in TIMEFRAMES:
            self._seed_tf_from_df(tf, df, now_ms)
            self._is_warmed_up[tf] = True

    def _seed_tf_from_df(self, tf: str, df: pd.DataFrame, now_ms: int) -> None:
        """Resample 1m klines to target TF via base helper and seed CVD.

        The klines parquet uses 'taker_buy_volume' (base asset).
        Master uses 'taker_buy_base_vol' internally — same concept.
        Column names are mapped to the format CVDCalculator.seed_from_klines expects.

        FIX-3: only bars from the CURRENT reset horizon onward (>= the most
        recent UTC daily/weekly/quarterly boundary at or before `now_ms`) are
        fed to the calculator — bars from a previous reset cycle would never
        have survived an organic reset and must not be double-counted here.
        """
        horizon_start_ms = _reset_horizon_start_ms(tf, now_ms)

        rows = self._resample_klines(
            df, tf,
            sum_cols=["volume", "taker_buy_volume"],
            last_cols=["close"],
            end_ms=now_ms,
        )
        klines = [
            {
                "taker_buy_base_vol": r.get("taker_buy_volume", 0.0),
                "volume": r.get("volume", 0.0),
                "close": r.get("close", 0.0),
                "timestamp": r.get("open_time", 0.0),
            }
            for r in rows
            if horizon_start_ms <= r.get("open_time", 0.0)
        ]

        if not klines:
            logger.warning("CVD warmup: no klines for TF=%s after resampling.", tf)
            return

        self._cvd_calc.seed_from_klines(tf, klines)
        logger.info(
            "CVD warmup TF=%s: seeded %d bars (bounded to reset horizon since %d ms), cvd=%.4f",
            tf, len(klines), horizon_start_ms, self._cvd_calc._cvd[tf],
        )
