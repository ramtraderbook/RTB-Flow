"""RegistryBridge — two-argument bridge between signal components and RegistryAdapter.

The master SignalEngine calls registry.get(module, key) and registry.get_module(name).
RegistryAdapter uses a flat key space (no module prefix). This bridge translates the
two-argument call to the flat adapter call, and implements get_module() with the
active-module sentinel logic from base.py:192.

Active modules by backtest mode:
  precise → {general, orderflow, technical}
  full    → {general, orderflow, technical, depth}

depth_active (PR1, A1): depth activation is a function of the ACTOR PLAN, not
just the backtest mode. When `depth_active=True` is passed (the caller has
already derived it as `bool(plan.depth_actor_trust_tiers)` — the depth-only
subset of trust tiers, true only when a depth actor, e.g. DepthSnapshotActor/
WallActor/StackingActor/ExhaustionActor, was actually planned for this
strategy; NOT the general `actor_trust_tiers`, which also flags non-depth
SCREENING actors like ChangepointActor), "depth" is added to the active set for
ANY mode, including "precise" — the only mode used in production backtests.
Default `depth_active=False` keeps the active set byte-identical to today for
every existing caller (no depth actor planned → module stays absent →
`get_module("depth")` still raises `BacktestInvalidStrategyError` via
trigger_evaluator, same as before this change).

get_module(name) → _MODULE_STUB (truthy) if name in active_modules, else None.
A truthy stub (not None) passes the `is None` gate in trigger_evaluator without
exposing any methods — silence is correct; None means "absent".
"""
from __future__ import annotations

from typing import Any

from backend_nautilus.registry.adapter import RegistryAdapter


# ── Sentinel ──────────────────────────────────────────────────────────────────

class _ModuleStub:
    """Truthy sentinel returned by get_module() for active modules.

    Holds no data — only truthiness matters (trigger_evaluator checks `is None`).
    """
    __slots__ = ()

    def __repr__(self) -> str:
        return "<_ModuleStub>"


_MODULE_STUB = _ModuleStub()

# Active modules per backtest mode name.
ACTIVE_MODULES: dict[str, frozenset[str]] = {
    "precise": frozenset({"general", "orderflow", "technical"}),
    "full": frozenset({"general", "orderflow", "technical", "depth"}),
    # fast mode: same as precise (depth not active)
    "fast": frozenset({"general", "orderflow", "technical"}),
}


# ── Bridge ────────────────────────────────────────────────────────────────────

class RegistryBridge:
    """Adapts two-arg registry calls to the flat RegistryAdapter interface.

    Usage:
        bridge = RegistryBridge(adapter, mode="precise")
        bridge.get("general", "vwap_session_tap")  # → adapter.get("vwap_session_tap")
        bridge.get_module("depth")                  # → None (not active in precise)
        bridge.get_module("general")               # → _MODULE_STUB (truthy)

        # depth-active precise (PR1, A1) — depth_active derived by the caller
        # from the active ActorPlan, never hardcoded:
        bridge = RegistryBridge(adapter, mode="precise", depth_active=True)
        bridge.get_module("depth")                  # → _MODULE_STUB (truthy)
    """

    def __init__(
        self,
        adapter: RegistryAdapter,
        mode: str = "precise",
        depth_active: bool = False,
    ) -> None:
        self._adapter = adapter
        self._mode = mode
        self._depth_active = bool(depth_active)
        base_active = ACTIVE_MODULES.get(mode, ACTIVE_MODULES["precise"])
        self._active: frozenset[str] = (
            base_active | frozenset({"depth"}) if self._depth_active else base_active
        )

    # ── Interface matching IndicatorRegistry ──────────────────────────────────

    def get(self, module: str, key: str) -> Any:
        """Translate two-arg get to flat adapter lookup.

        Module prefix is discarded — keys are unique across modules in the
        flat RegistryAdapter namespace.
        """
        return self._adapter.get(key)

    def get_module(self, name: str) -> _ModuleStub | None:
        """Return truthy stub if module is active, None otherwise.

        Replicates IndicatorRegistry.get_module() (base.py:192) semantics:
        trigger_evaluator checks `is None` to detect absent modules.
        Returning None for inactive modules triggers BacktestInvalidStrategyError
        (FR-RB-2, FR-TE-1).
        """
        if name in self._active:
            return _MODULE_STUB
        return None

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def depth_active(self) -> bool:
        return self._depth_active
