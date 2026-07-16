"""LevelRejectionActor — NautilusTrader Actor wrapping LevelRejectionCalculator.

Fase 2 Lote 5: ports LevelRejectionCalculator from master to Nautilus Actor.
This is the FIRST cross-reading indicator — it consumes output from other Actors
via the shared RegistryAdapter.

Design (replica of _update_level_rejection_levels + _update_realtime_indicators):
- On a 1h OR 4h bar close: read footprint keys + naked_vpoc_nearest + vwap_session from
  RegistryAdapter FOR THE TF THAT JUST CLOSED ONLY, call set_reference_levels() +
  set_vwap() on the calc. `set_reference_levels()` REPLACES the active level set
  (see level_rejection.py:94-110) — this matches legacy's
  `_update_level_rejection_levels(timeframe)` (module.py:592-625), which is invoked
  by `on_period_close_sync` with the SINGLE timeframe that just closed, never both.
  On a coincident 1h+4h close (every 4h boundary), legacy's aggregator dispatches
  1h before 4h (TIMEFRAMES dict order "5m,15m,1h,4h,1D" — backend/config.py +
  backend/engine/aggregator.py:109), so 4h is applied LAST and its levels win.
  Nautilus subscribes bar types in the same TIMEFRAMES order (_setup_bar_types),
  so coincident on_bar calls arrive 1h-then-4h here too, reproducing the same
  last-wins order without extra bookkeeping.
- Per trade tick (throttle 250ms sim-time): call add_trade() + update(price, ts_s, False).
- Publish 6 keys from get_indicators() to RegistryAdapter.

Cross-read ordering:
- FootprintActor + VWAPActor must be registered BEFORE LevelRejectionActor in the
  Nautilus node, so they publish to the shared RegistryAdapter before this actor reads.
- In backtest single-thread, this ordering is deterministic.

Wall-clock discipline:
- Throttle uses sim-time from trade tick (tick.ts_event / 1e9).
- No time.time() / datetime.now() anywhere.

Published keys (6 flat):
  level_rejection_long       bool   — rebote alcista confirmado
  level_rejection_short      bool   — rechazo bajista confirmado
  level_rejection_level      float  — precio del nivel que generó el rechazo
  level_rejection_type       str    — "VPOC"|"VAH"|"VAL"|"NAKED_VPOC"|"VWAP"
  level_rejection_watching   bool   — ventana de observación activa
  level_rejection_watch_type str    — tipo de nivel siendo observado
"""
from __future__ import annotations

import logging
from pathlib import Path

from nautilus_trader.model.data import Bar, TradeTick
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
    INSTRUMENT_ID_STR,
)
from backend_nautilus.indicators.orderflow.level_rejection import LevelRejectionCalculator
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)

# Throttle for update() calls: 250ms sim-time.
# BEHAVIOR CHANGE (finding #8): aligned from 5.0s down to 0.25s to match
# Legacy (module.py TRADE_PUBLISH_THROTTLE_S=0.25) and the SweepActor/
# AggressiveActor cadence. WHY: `add_trade()` only accumulates delta while
# `_watching` is True, and `_watching` is only set inside `update()`. At a
# 5.0s throttle, a fast level rejection (proximity → delta reversal → exit)
# that fully resolves in <5s was MISSED entirely — update() never fired inside
# the observation window. 0.25s restores fast-rejection resolution and Legacy
# parity. See test_fast_rejection_now_confirmed_after_cadence_alignment.
LR_UPDATE_THROTTLE_S: float = 0.25

# TFs for which we rebuild reference levels on bar close (matches module.py: "1h" and "4h")
_LEVEL_TFS = ("1h", "4h")


def _publish_with_timeframe_aliases(registry: RegistryAdapter, indicators: dict[str, object]) -> None:
    for key, val in indicators.items():
        registry.set(key, val)
        for tf in TIMEFRAMES:
            registry.set(f"{key}_{tf}", val)


class LevelRejectionActor(BaseAccumulatorActor):
    """Thin glue between NautilusTrader and LevelRejectionCalculator.

    Cross-read recipe (replica of module.py:_update_level_rejection_levels):
    On 1h OR 4h bar close (whichever tf actually closed — REPLACE semantics,
    matches legacy's per-closed-tf call, see module docstring above):
        read footprint_vpoc_{tf}, footprint_vah_{tf}, footprint_val_{tf}
        read naked_vpoc_nearest_above_{tf}, naked_vpoc_nearest_below_{tf}
        -> set_reference_levels(levels)   # replaces the WHOLE level set
        read vwap_session
        -> set_vwap(vwap)

    Per trade tick (throttled at LR_UPDATE_THROTTLE_S sim-time):
        add_trade(trade_dict)
        update(price, now_ts_s, passive_absorbed=False)
        publish 6 keys from get_indicators()

    passive_absorbed is always False in Fase 2 (depth = Fase 5).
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
    ) -> None:
        super().__init__(
            registry=registry,
            data_dir=data_dir,
            strict_warmup=strict_warmup,
            tfs=list(TIMEFRAMES.keys()),
            enable_daily_reset=False,
        )
        self._calc = LevelRejectionCalculator()

        # Throttle state for update() calls — sim-time in seconds
        self._last_update_ts_s: float = -LR_UPDATE_THROTTLE_S  # allow first call immediately

        # Last trade price (for throttled update)
        self._last_price: float = 0.0

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._setup_bar_types()
        self._subscribe_all()
        self._seed_all()

    def _seed_all(self) -> None:
        """No warmup needed — LevelRejection is tick-driven with registry cross-read."""
        for tf in self._tfs:
            self._is_warmed_up[tf] = True

    # ------------------------------------------------------------------
    # Trade tick handler
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        """Process each trade: accumulate micro-delta, throttled update + publish."""
        sim_ts_ms = tick.ts_event // 1_000_000
        sim_ts_s = tick.ts_event / 1e9

        is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)
        price = float(tick.price)
        qty = float(tick.size)

        trade_dict = {
            "price": price,
            "quantity": qty,
            "is_buyer_maker": is_buyer_maker,
            "timestamp_ms": sim_ts_ms,
        }

        # add_trade() accumulates micro-delta (only if watching — O(1) otherwise)
        self._calc.add_trade(trade_dict)

        self._last_price = price

        # Throttled update + publish (250ms sim-time — aligned to Legacy, see
        # LR_UPDATE_THROTTLE_S comment for the behavior-change rationale).
        # KNOWN micro-divergence (tracked with the throttle-cadence follow-up,
        # NOT fixed here): `sim_ts_s = tick.ts_event / 1e9` converts a large
        # nanosecond epoch integer to float64, which loses sub-microsecond
        # (sometimes sub-millisecond, at 2020s+ epoch magnitudes) precision.
        # This can make this `>=` comparison land on the opposite side of a
        # throttle boundary vs. legacy's pure-float second-arithmetic at exact
        # boundary ts values — i.e. a trade that legacy's cadence would count
        # in one throttle window can shift into the next window here (or vice
        # versa). Do NOT change the throttle logic to address this now.
        if sim_ts_s - self._last_update_ts_s >= LR_UPDATE_THROTTLE_S:
            self._last_update_ts_s = sim_ts_s

            # KNOWN depth-debt divergence (Fase 5): passive_absorbed is hardcoded
            # False here because Depth 3.2 (passive_absorption_active) isn't
            # ported to this cross-read path yet. Legacy feeds the real depth
            # flag (module.py:578 `registry.get("depth", "passive_absorption_active")`).
            # This is NOT a bug — the soft-confirmation branch in
            # `_check_confirmation()` (passive_absorbed AND delta-coherent) is
            # simply inert in Nautilus until depth actors are ported here.
            self._calc.update(price, sim_ts_s, passive_absorbed=False)

            # Publish 6 keys. NOTE: the `_{tf}` suffixed aliases (e.g.
            # level_rejection_long_4h) all carry the SAME scalar value as the
            # unsuffixed key — there is no per-tf scoping for this indicator
            # (it has one shared cross-tf window/result). Don't be misled into
            # thinking level_rejection_long_1h and level_rejection_long_4h can differ.
            _publish_with_timeframe_aliases(self._registry, self._calc.get_indicators())

    # ------------------------------------------------------------------
    # Bar close handler — rebuild reference levels on 1h/4h close
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        """On 1h or 4h bar close: cross-read registry and REPLACE reference levels
        with ONLY the levels of the tf that just closed (matches legacy's
        per-closed-tf replace semantics — see class/module docstrings above)."""
        tf = self._tf_from_bar(bar)
        if tf is None:
            return

        if tf not in _LEVEL_TFS:
            return

        # Replica of _update_level_rejection_levels(tf) from module.py:592-625.
        # Legacy is invoked with the SINGLE tf that just closed and REPLACES the
        # whole reference-level set (set_reference_levels has replace, not merge,
        # semantics — see level_rejection.py:94-110). Looping both "1h" and "4h"
        # here (as the old code did) is WRONG: it would always leave the calc
        # watching 4h's levels regardless of which tf actually closed, silently
        # discarding legitimate 1h-only closes. Apply ONLY the tf that closed —
        # on a coincident 1h+4h close, this method fires twice (once per
        # BarType, 1h first per _setup_bar_types/TIMEFRAMES order), so 4h still
        # ends up applied last, matching legacy's coincident-boundary order.
        #
        # KNOWN GAP (LOW, tracked as a follow-up, not fixed here): the
        # "1h-before-4h" delivery order on a coincident boundary is an
        # ASSERTED property of Nautilus's `BacktestEngine` bar dispatch (bars
        # subscribed in TIMEFRAMES order), verified here only indirectly via
        # `test_coincident_1h_4h_close_4h_wins_last` calling `on_bar()`
        # directly in that order — it is NOT verified end-to-end against a
        # real `BacktestEngine` run where both bar types close at the exact
        # same tick. A dedicated BacktestEngine-level dispatch-order
        # regression test is a tracked follow-up, not built here.
        levels: list[dict] = []

        for level_type, key in (
            ("VPOC", f"footprint_vpoc_{tf}"),
            ("VAH",  f"footprint_vah_{tf}"),
            ("VAL",  f"footprint_val_{tf}"),
        ):
            price = self._registry.get(key)
            if price and float(price) > 0:
                levels.append({"price": float(price), "type": level_type})

        # Naked VPOCs (published by FootprintActor on bar close)
        for side in ("above", "below"):
            price = self._registry.get(f"naked_vpoc_nearest_{side}_{tf}")
            if price and float(price) > 0:
                levels.append({"price": float(price), "type": "NAKED_VPOC"})

        if levels:
            self._calc.set_reference_levels(levels)

        # VWAP de sesión (published by VWAPActor — general module)
        vwap = self._registry.get("vwap_session")
        if vwap and float(vwap) > 0:
            self._calc.set_vwap(float(vwap))

        # After updating levels, run an immediate update if we have a valid price
        # (KNOWN depth-debt divergence: passive_absorbed hardcoded False — see
        # on_trade_tick() comment above for why.)
        if self._last_price > 0:
            sim_ts_s = bar.ts_event / 1e9
            self._calc.update(self._last_price, sim_ts_s, passive_absorbed=False)
            self._last_update_ts_s = sim_ts_s

            # Publish 6 keys
            _publish_with_timeframe_aliases(self._registry, self._calc.get_indicators())
