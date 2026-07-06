"""ChangepointActor — thin NautilusTrader seam wrapping ChangepointDetector.

Mirrors DeltaActor's split pattern: this file is the ONLY place that touches
NautilusTrader/registry APIs. All BOCPD math lives in changepoint.py.

Standalone actor — zero coupling to MarketModeClassifier
(backend_nautilus/signals/market_mode.py). SCREENING-tier only: Cribado
PnL/WR must never be used to promote a strategy referencing changepoint_*.

Fidelity:
- Sim-time only: `bar.ts_event // 1_000_000` (same idiom as vwap_actor.py).
- The detector's `update()` call runs on EVERY bar close, regardless of the
  publish throttle — only the registry `set()` call is throttled.
- No import of MarketModeClassifier / market_mode module.
"""
from __future__ import annotations

import logging
import math
from typing import Any

from nautilus_trader.model.data import Bar, TradeTick

from backend_nautilus.indicators.base_accumulator_actor import (
    BaseAccumulatorActor,
    TIMEFRAMES,
)
from backend_nautilus.indicators.orderflow.changepoint import (
    ChangepointDetector,
    CHANGEPOINT_PUBLISH_THROTTLE_MS,
)
from backend_nautilus.registry.adapter import RegistryAdapter

logger = logging.getLogger(__name__)


class ChangepointActor(BaseAccumulatorActor):
    """Drives ChangepointDetector per-bar from the closed-bar `delta_{tf}` key.

    Lifecycle:
    - on_start: subscribe TradeTick + all TF BarTypes (via base scaffolding);
      no warmup/seed needed — the BOCPD posterior is well-defined from obs 1.
    - on_trade_tick: no-op (per-BAR cadence only, design lock).
    - on_bar: read delta_{tf} (produced by DeltaActor.on_bar, which runs first
      per FULL_ACTOR_ORDER), feed the detector, publish changepoint_* keys
      throttled by sim-ms (never throttles the detector.update() call).
    """

    def __init__(
        self,
        registry: RegistryAdapter,
        strict_warmup: bool = False,
    ) -> None:
        super().__init__(
            registry=registry,
            strict_warmup=strict_warmup,
            tfs=list(TIMEFRAMES.keys()),
            enable_daily_reset=False,
        )
        self._calc = ChangepointDetector()
        self._last_publish_ts_ms: dict[str, int] = {tf: -1 for tf in TIMEFRAMES}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_start(self) -> None:
        self._setup_bar_types()
        self._subscribe_all()
        self._seed_all()

    def _seed_all(self, replay_start_ms: int | None = None) -> None:
        # No history seeding needed — the NIG posterior is well-defined
        # from the very first observation (spec "Warmup — Fail-Closed Defaults
        # Before Sufficient Observations").
        for tf in self._tfs:
            self._is_warmed_up[tf] = True

    # ------------------------------------------------------------------
    # Trade tick handler — no-op (per-BAR cadence only, design lock)
    # ------------------------------------------------------------------

    def on_trade_tick(self, tick: TradeTick) -> None:
        pass

    # ------------------------------------------------------------------
    # Bar handler
    # ------------------------------------------------------------------

    def on_bar(self, bar: Bar) -> None:
        tf = self._tf_from_bar(bar)
        if tf is None:
            return

        delta_val = self._registry.get(f"delta_{tf}")
        # Degraded-data guard (DELIBERATE design decision, not a silent
        # skip): a missing (cold start / gap), non-numeric, or non-finite
        # (NaN/inf) delta must NOT reach the log-space posterior — a single
        # NaN observation poisons the run-length distribution permanently.
        # Coerce to a neutral 0.0 observation instead of skipping the update
        # — this keeps `detector.update()` firing every bar (the run-length
        # count must never desync across TFs) and is the least-surprising,
        # deterministic choice. See design.md "Gap / Degraded-Delta Policy".
        try:
            delta_num = float(delta_val)
        except (TypeError, ValueError):
            delta_num = 0.0
        if not math.isfinite(delta_num):
            delta_num = 0.0
        delta_val = delta_num

        now_ts_ms = bar.ts_event // 1_000_000

        # Posterior update runs on EVERY bar close — never gated by the
        # publish throttle (spec "Publish Throttling Never Alters the
        # Posterior Math").
        self._calc.update(tf, float(delta_val), now_ts_ms)

        last_publish = self._last_publish_ts_ms[tf]
        if now_ts_ms - last_publish >= CHANGEPOINT_PUBLISH_THROTTLE_MS:
            self._last_publish_ts_ms[tf] = now_ts_ms
            all_ind = self._calc.get_all_indicators(tf)
            for key, val in all_ind.items():
                self._registry.set(key, val)
