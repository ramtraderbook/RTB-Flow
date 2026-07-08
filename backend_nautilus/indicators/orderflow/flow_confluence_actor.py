"""FlowConfluenceActor — NautilusTrader Actor wrapping flow_confluence_score.

Stateless, bar-only cross-reading actor: reads 6 already-published GENERAL +
ORDERFLOW registry keys and publishes 3 flat composite scalars. Modeled on
LevelRejectionActor's cross-read recipe (backend_nautilus/indicators/orderflow/
level_rejection_actor.py) but simpler — no calculator instance, no trade-tick
handler, no timeframe-suffixed aliases (global scalars).

Cross-read ordering (CRITICAL — see engine_runner.py build_registry_and_actors):
this actor MUST run AFTER all 6 producer actors have published this cycle:
VWAPActor, CVDActor, DeltaActor, AbsorptionActor, GeneralAccumulatorsActor
(volume_15m_unusual fallback), and VolumeProfileActor (value_area_state_4h).
`build_registry_and_actors` places this actor LAST in `actors_with_bar`
(after `technical_actor`) specifically because `VolumeProfileActor` is placed
near the END of that list, AFTER LevelRejectionActor's name-slot — inserting
this actor merely after LevelRejectionActor's slot (matching its
FULL_ACTOR_ORDER name-slot) would read a one-cycle-stale value_area_state_4h.
Do NOT "clean up" that asymmetry without re-verifying the ordering guarantee.

Fires on every bar close (any TF); idempotent (pure function of the current
registry snapshot, no accumulated state).

Wall-clock discipline: no time.time() / datetime.now() anywhere — reads only
the current-cycle registry snapshot via `self._registry.get(key)`.

Published keys (3 flat, global scalars, no `_{tf}` suffix):
  flow_confluence_long    int  0-5  — never None
  flow_confluence_short   int  0-5  — never None
  flow_confluence_signal  str  "LONG"|"SHORT"|"NEUTRAL"
"""
from __future__ import annotations

import logging

from nautilus_trader.model.data import Bar

from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
)
from backend_nautilus.indicators.orderflow.flow_confluence import flow_confluence_score
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)


class FlowConfluenceActor(BaseAccumulatorActor):
    """Thin glue between NautilusTrader and flow_confluence_score.

    Stateless: no calculator, no accumulated state, no on_trade_tick handler
    (bar-only routing, `_ROUTING_BAR_ONLY` in engine_runner.py). On every bar
    close (any subscribed TF), re-reads the 6 producer keys from the flat
    registry and republishes the 3 composite scalars.
    """

    def __init__(self, registry: RegistryAdapter) -> None:
        super().__init__(
            registry=registry,
            tfs=list(TIMEFRAMES.keys()),
            enable_daily_reset=False,
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._setup_bar_types()
        self._subscribe_all()
        self._seed_all()

    def _seed_all(self) -> None:
        """No warmup needed — pure cross-read of already-published keys."""
        for tf in self._tfs:
            self._is_warmed_up[tf] = True

    # ------------------------------------------------------------------
    # Bar close handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        """On any bar close: recompute and republish the composite score.

        Idempotent and cheap — pure function of the current registry
        snapshot, no per-bar state carried forward.
        """
        long, short, signal = flow_confluence_score(self._registry.get)
        self._registry.set("flow_confluence_long", long)
        self._registry.set("flow_confluence_short", short)
        self._registry.set("flow_confluence_signal", signal)
