"""OHLCVActor — NautilusTrader Actor that wraps OHLCVCalculator.

Fase 2 Lote 2: ports OHLCV bars from master to Nautilus Actor.

Design:
- OHLCVCalculator is the single source of truth (copied verbatim from master, 1 import edit).
- OHLCVActor is a thin glue: subscribe TradeTick, convert tick, call calculator, publish.
- Publishes 30 keys (6 per TF × 5 TFs) to RegistryAdapter after every tick.
- No warmup (pure tick, no kline seed required).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from nautilus_trader.core.data import Data as NautilusData
from nautilus_trader.model.data import TradeTick, DataType
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
    INSTRUMENT_ID_STR,
)
from backend_nautilus.indicators.general.ohlcv import OHLCVCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)


class OHLCVSnapshot(NautilusData):
    """Snapshot of OHLCV state for one timeframe at bar close."""

    def __new__(
        cls,
        instrument_id: str,
        timeframe: str,
        ts_event: int,
        ts_init: int,
        bar_dict: dict,
    ) -> "OHLCVSnapshot":
        instance = super().__new__(cls, ts_event=ts_event, ts_init=ts_init)
        instance.instrument_id = instrument_id
        instance.timeframe = timeframe
        instance.bar_dict = bar_dict
        return instance

    def __repr__(self) -> str:
        return f"OHLCVSnapshot(tf={self.timeframe}, ts_event={self.ts_event})"


class OHLCVActor(BaseAccumulatorActor):
    """Thin glue between NautilusTrader and OHLCVCalculator.

    Lifecycle:
    - on_start: subscribe TradeTick + 5 BarTypes.
    - on_trade_tick: convert tick, feed calculator, publish 30 registry keys.
    - on_bar: detect bar close, publish OHLCVSnapshot.
    - _seed_all: no-op (pure tick, no warmup needed).
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        # G1 (cribado-r2-sibling-paths): derivado de la raiz del repo (no
        # hardcodeado al clon de un desarrollador especifico) — general ->
        # indicators -> backend_nautilus -> repo. Siempre sobreescrito por
        # los callers reales.
        data_dir: str | Path = str(Path(__file__).resolve().parents[3] / "data"),
        strict_warmup: bool = False,
        actor_config: Any = None,
    ) -> None:
        super().__init__(
            registry=registry,
            data_dir=data_dir,
            strict_warmup=strict_warmup,
            tfs=list(TIMEFRAMES.keys()),
            enable_daily_reset=False,
            actor_config=actor_config,
        )
        self._ohlcv_calc = OHLCVCalculator()
        # Track history length per TF to detect bar closes inside on_trade_tick
        self._history_len: dict[str, int] = {tf: 0 for tf in TIMEFRAMES}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._setup_bar_types()
        self._subscribe_all()
        self._seed_all()

    def _seed_all(self) -> None:
        """No-op: OHLCV is pure tick, no kline warmup needed."""
        for tf in self._tfs:
            self._is_warmed_up[tf] = True

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        ts_ms = tick.ts_event // 1_000_000
        trade = {
            "timestamp": ts_ms,
            "price": float(tick.price),
            "quantity": float(tick.size),
        }
        result = self._ohlcv_calc.update(trade)

        # Publish all 30 keys to registry (6 per TF).
        #
        # KNOWN LANDMINE (forensic audit LOW-1, pinned in
        # test_ohlcv_calculator_edge_cases.py::TestPerTickBoundaryKeySemantics):
        # these per-tick `ohlcv_{tf}_open/high/low/close/volume` keys ALWAYS
        # reflect the IN-PROGRESS bar as of this exact tick, never the
        # just-CLOSED bar. When a tick's timestamp lands exactly on a period
        # boundary, OHLCVCalculator.update() closes the old bar and opens a
        # brand-new one FROM THAT SAME TICK inside this one call (ohlcv.py
        # `update()`, `ps > bar.period_start_ms` branch) — so at that instant
        # these keys collapse to the new bar's single-tick value (open==high
        # ==low==close== that one tick's price), NOT the just-closed bar's
        # true high/low/close.
        #
        # Any consumer that needs the just-CLOSED bar's OHLC MUST read the
        # Nautilus `Bar` event in `on_bar` below (or `get_history()`/
        # `on_period_close()`), NOT these per-tick keys. The strategy already
        # does this correctly: it reads `bar.high/low/close` from the `Bar`
        # event, and the fidelity-critical `ohlcv_close` registry key is
        # published separately from `bar.close` in `on_bar` (see the fidelity
        # comment there) — never from these per-tick keys.
        for tf, indicators in result.items():
            for key, value in indicators.items():
                self._registry.set(key, value)

        # Track history length per TF (used only to detect growth for diagnostics;
        # ohlcv_close itself is published in on_bar — see below).
        for tf in TIMEFRAMES:
            hist = self._ohlcv_calc._history.get(tf)
            if hist is None:
                continue
            self._history_len[tf] = len(hist)

    # ------------------------------------------------------------------
    # Bar handler — detect bar close, publish snapshot
    # ------------------------------------------------------------------

    def on_bar(self, bar) -> None:
        from backend_nautilus.indicators.base_accumulator_actor import _bar_type_to_tf
        tf = _bar_type_to_tf(bar.bar_type)
        if tf is None:
            return

        # FIDELITY (bar-event fix): publish ohlcv_close from the Nautilus Bar
        # event's own `bar.close` field — NOT from OHLCVCalculator.on_period_close().
        #
        # Root cause of the previous regression: on_period_close() returns
        # _history[-1], but _history only gains bar N when the first tick of
        # period N+1 arrives via on_trade_tick (see ohlcv.py:69-71). In the
        # common production case the next-period tick arrives AFTER the bar event
        # (the bar event fires at ts_event = period_end, which is strictly before
        # any tick with ts_event > period_end). Therefore on_period_close() at
        # on_bar time returns bar N-1 (one bar stale) or None — wrong.
        #
        # bar.close is ALWAYS the just-closed bar N's true close price, assembled
        # by bars_from_df (catalog_helpers.py:101-106) from the same aggTrades as
        # OHLCVCalculator, using the identical period boundary formula and
        # last-price semantics. It is timing-independent: it carries the correct
        # value regardless of when the next-period tick arrives.
        #
        # Nautilus dispatches on_bar in actor registration order (see
        # test_actor_order_c1.py). OHLCVActor is registered before
        # YAMLSignalStrategy in every builder, so this write is visible to the
        # strategy's on_bar within the SAME dispatch cycle — zero lag.
        bar_close_val = float(bar.close)
        if bar_close_val > 0:
            self._registry.set("ohlcv_close", bar_close_val)

        # G5 (source symmetry): publish ohlcv_{tf}_high/low/open from the SAME
        # just-closed Bar event, for the SAME reason as ohlcv_close above — the
        # per-tick `ohlcv_{tf}_high/low/open` keys published in on_trade_tick
        # reflect the IN-PROGRESS bar (see the landmine comment there) and, on a
        # boundary-aligned tick (~2-3% of bars), collapse to the new bar's
        # single-tick value instead of the just-closed bar's true wick range.
        # The Nautilus cache lane's BarSnapshotActor already overrides
        # ohlcv_5m_high/low from bar.high/low as defense-in-depth (see
        # bar_snapshot_actor.py) — this closes the gap at the SOURCE so the
        # LIVE registry (read by the strategy's entry/exit condition
        # evaluation) also holds bar-true values, for EVERY timeframe this
        # actor tracks. Note this LIVE-registry fix applies per-TF, but the
        # cache SNAPSHOT only captures values at the 5m bar close (see
        # BarSnapshotActor) — the live fix is broader than what the cache
        # persists. BarSnapshotActor's override remains as defense-in-depth
        # for the 5m cache path.
        bar_high_val = float(bar.high)
        bar_low_val = float(bar.low)
        bar_open_val = float(bar.open)
        if bar_high_val > 0:
            self._registry.set(f"ohlcv_{tf}_high", bar_high_val)
        if bar_low_val > 0:
            self._registry.set(f"ohlcv_{tf}_low", bar_low_val)
        if bar_open_val > 0:
            self._registry.set(f"ohlcv_{tf}_open", bar_open_val)
        # JD-A-003 (completes G5): the tf-suffixed close (e.g. ohlcv_5m_close)
        # was missing from this block — only the unsuffixed ohlcv_close (line
        # ~173 above) got the bar-true fix. ohlcv_{tf}_close stayed on the
        # per-tick contaminated value, same cache-vs-replay boundary divergence
        # G5 targets for high/low/open. bar_close_val is already computed above.
        if bar_close_val > 0:
            self._registry.set(f"ohlcv_{tf}_close", bar_close_val)

        # JD-A-005 (JD-R3): ohlcv_{tf}_volume was the one G5 field left off this
        # block — BarSnapshotActor overrides `ohlcv_5m_volume` from `bar.volume`
        # when persisting a cache snapshot (see FIX 5 in bar_snapshot_actor.py),
        # but the LIVE registry never got the matching source-side publish, so a
        # live/paper consumer of `ohlcv_{tf}_volume` (or a fresh-replay reader
        # outside the cache path) still saw the per-tick, boundary-contaminated
        # value. Same fix family and same 0-is-invalid-sentinel convention as
        # open/high/low/close above — a bar can legitimately have zero volume
        # (extremely low-liquidity period), so guard with `>=` not `>` to avoid
        # silently dropping a genuine all-zero bar the way a strict `> 0` would.
        bar_volume_val = float(bar.volume)
        if bar_volume_val >= 0:
            self._registry.set(f"ohlcv_{tf}_volume", bar_volume_val)

        # OHLCVSnapshot carries the full bar dict (open/high/low/close/volume)
        # and is published for downstream consumers. It still uses on_period_close
        # because the Nautilus Bar object does not carry all six OHLCV fields in
        # the same dict format. In the common case this snapshot data lags one bar
        # relative to the bar event, but ohlcv_close (the entry price) is already
        # correctly published above from bar.close before this point.
        #
        # KNOWN (forensic audit LOW-2, latent — not a bug, no fix needed): this
        # snapshot is published from `on_period_close(tf)`, which reads
        # `_history[-1]` — populated lazily on the FIRST TICK OF THE FOLLOWING
        # PERIOD (ohlcv.py `update()`), not at this bar-close instant. In the
        # common production case (next-period tick arrives after this bar
        # event) `_history` has not been updated yet for THIS bar, so the
        # snapshot published here is ONE BAR STALE relative to the `Bar` event
        # that just triggered it. There is currently NO production consumer of
        # `OHLCVSnapshot` (verified: no `subscribe_data(OHLCVSnapshot, ...)` in
        # the codebase) — if one is added, it must NOT assume this snapshot
        # matches the bar that triggered `on_bar`. The fidelity-critical
        # `ohlcv_close` value is published SEPARATELY (from `bar.close`,
        # zero-lag) above — do not read it from this snapshot.
        closed = self._ohlcv_calc.on_period_close(tf)
        if closed is None:
            return

        snapshot = OHLCVSnapshot(
            instrument_id=INSTRUMENT_ID_STR,
            timeframe=tf,
            ts_event=bar.ts_event,
            ts_init=bar.ts_init,
            bar_dict=closed,
        )
        data_type = DataType(OHLCVSnapshot, metadata={"tf": tf})
        self.publish_data(data_type, snapshot)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_history(self, tf: str) -> list[dict]:
        """Return closed bar history for the given timeframe."""
        return self._ohlcv_calc.get_history(tf)

    def on_period_close(self, tf: str) -> dict | None:
        """Return the last closed bar for the given timeframe."""
        return self._ohlcv_calc.on_period_close(tf)
