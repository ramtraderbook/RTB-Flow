"""Unit test: legacy fast-mode dependency expansion for flow_confluence_*.

judgment-day Round 1, Fix A (Judge A, WARNING-real): the LEGACY engine's
fast-mode gating (`GeneralModule`/`OrderFlowModule._needs_any()`, wired from
`SignalEngine.get_referenced_indicators_by_module()` via
`configure_fast_backtest()` in `backend/backtest/replay.py`) did NOT expand a
`flow_confluence_*` reference into its producer set the way the Nautilus
engine's `actor_planner._actors_for_ref` does. A legacy FAST-mode strategy
referencing ONLY `flow_confluence_*` keys (never `cvd_`/`delta_`/
`absorption_`/`vwap_`/`volume_`/`value_area_state_` directly) would silently
skip computing those producers, degrading `flow_confluence_score()` to
`(0, 0, "NEUTRAL")`.

This is a lightweight unit-level test of
`SignalEngine.get_referenced_indicators_by_module()` (the shared
dependency-expansion point) rather than a full legacy fast backtest, which
needs `data/`. It asserts the returned ref set for BOTH modules includes the
producer prefixes required by `flow_confluence_score()`
(backend/indicators/orderflow/flow_confluence.py), which — via
`_needs_any()` — makes the fast-mode gates in
`backend/indicators/orderflow/module.py` (need_cvd/need_delta/
need_absorption) and `backend/indicators/general/module.py`
(need_volume/need_vwap) evaluate True.
"""
from __future__ import annotations

from unittest.mock import MagicMock

from backend.signals.engine import SignalEngine
from backend.signals.models import SignalCondition, Strategy


def _make_flow_confluence_only_strategy() -> Strategy:
    """A strategy that references ONLY flow_confluence_* keys (no direct
    cvd_/delta_/absorption_/vwap_/volume_/value_area_state_ references)."""
    return Strategy(
        name="flow_confluence_only",
        version="1.0",
        description="test",
        direction="long",
        enabled=True,
        required_conditions=[
            SignalCondition(
                module="orderflow",
                indicator="flow_confluence_long",
                operator=">=",
                value=3,
                description="flow confluence long",
            ),
        ],
        exit_conditions=[
            SignalCondition(
                module="orderflow",
                indicator="flow_confluence_signal",
                operator="==",
                value="NEUTRAL",
                description="flow confluence exit",
            ),
        ],
    )


def test_flow_confluence_only_strategy_expands_to_producer_keys() -> None:
    """The ref set used to build fast-mode `_fast_required_indicators` must
    include the producer prefixes flow_confluence_score() reads, in BOTH
    the orderflow and general module ref sets."""
    engine = SignalEngine(registry=MagicMock())
    engine.add_strategy(_make_flow_confluence_only_strategy())

    refs = engine.get_referenced_indicators_by_module()

    orderflow_refs = refs.get("orderflow", set())
    general_refs = refs.get("general", set())

    assert "flow_confluence_long" in orderflow_refs
    assert "flow_confluence_signal" in orderflow_refs

    # Orderflow-side producers: CVD (1h+4h agreement), Delta dominance, Absorption.
    assert "cvd_direction_1h" in orderflow_refs
    assert "cvd_direction_4h" in orderflow_refs
    assert "delta_dominance_15m" in orderflow_refs
    assert "absorption_active_15m" in orderflow_refs

    # General-side producers: value area state, VWAP session position, volume.
    assert "value_area_state_4h" in general_refs
    assert "vwap_session_position" in general_refs
    assert "volume_15m_unusual" in general_refs


def test_flow_confluence_only_strategy_satisfies_orderflow_needs_any_gates() -> None:
    """End-to-end at the gate level: feed the expanded ref set into
    OrderFlowModule.configure_fast_backtest() and confirm the `_needs_any()`
    gates that flow_confluence_score() depends on evaluate True."""
    from backend.indicators.orderflow.module import OrderFlowModule

    engine = SignalEngine(registry=MagicMock())
    engine.add_strategy(_make_flow_confluence_only_strategy())
    refs = engine.get_referenced_indicators_by_module()

    module = OrderFlowModule.__new__(OrderFlowModule)
    module.configure_fast_backtest(refs.get("orderflow", set()))

    assert module._needs_any("flow_confluence_") is True
    assert module._needs_any("cvd_") is True
    assert module._needs_any("delta_") is True
    assert module._needs_any("absorption_") is True


def test_flow_confluence_only_strategy_satisfies_general_needs_any_gates() -> None:
    """Mirror of the orderflow gate test for GeneralModule (need_volume /
    need_vwap gate volume_15m_unusual / vwap_session_position)."""
    from backend.indicators.general.module import GeneralModule

    engine = SignalEngine(registry=MagicMock())
    engine.add_strategy(_make_flow_confluence_only_strategy())
    refs = engine.get_referenced_indicators_by_module()

    module = GeneralModule.__new__(GeneralModule)
    module.configure_fast_backtest(refs.get("general", set()))

    assert module._needs_any("volume_") is True
    assert module._needs_any("vwap_") is True
