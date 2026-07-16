"""B1 (cribado-r2-sibling-paths) — every ``FULL_ACTOR_ORDER`` name must
resolve to a source file that is actually inside the code_hash's hashed
input set.

``FULL_ACTOR_ORDER`` (``backend_nautilus/backtest/actor_planner.py``) is a
tuple of CLASS-NAME STRINGS; there is no runtime name->class registry
(``engine_runner`` imports each one via a function-local import block). So
this test owns ``_ACTOR_IMPORTS`` — a deliberate SECOND listing mirroring
``engine_runner``'s import block — and resolves each name through it,
importing the real class, then asserting ``inspect.getfile(cls)`` falls
under one of ``_HASHED_INDICATOR_DIRS`` (under
``backend_nautilus/indicators/``) or equals a ``_HASHED_SPECIFIC_FILES``
entry (both imported from ``cache.py``'s WU7 constants — single source of
truth with the hash function itself).

A ``FULL_ACTOR_ORDER`` name absent from ``_ACTOR_IMPORTS`` FAILS LOUD — this
is the intended trip-wire: a new actor added to the canonical order without
updating this map is a coverage gap, not a maintenance nuisance to silence.

Requires the real Nautilus engine (importing 27 actor classes pulls in
``nautilus_trader.common.actor``) — run under ``.venv-nautilus``.
"""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER
from backend_nautilus.backtest.cache import _HASHED_INDICATOR_DIRS, _HASHED_SPECIFIC_FILES

# Mirrors backend_nautilus/backtest/engine_runner.py's canonical 27-actor
# import block (build_raw_actors_and_strategy, ~line 1433). Deliberately a
# SECOND listing — a name missing here fails this test loudly, which IS the
# point (see module docstring).
_ACTOR_IMPORTS: dict[str, str] = {
    "VWAPActor": "backend_nautilus.indicators.general.vwap_actor:VWAPActor",
    "OHLCVActor": "backend_nautilus.indicators.general.ohlcv_actor:OHLCVActor",
    "BarStatsActor": "backend_nautilus.indicators.general.bar_stats_actor:BarStatsActor",
    "GeneralAccumulatorsActor": "backend_nautilus.indicators.general.general_accumulators_actor:GeneralAccumulatorsActor",
    "OITrackerActor": "backend_nautilus.indicators.general.oi_tracker_actor:OITrackerActor",
    "VolumeProfileActor": "backend_nautilus.indicators.general.volume_profile_actor:VolumeProfileActor",
    "VwapMultiperiodActor": "backend_nautilus.indicators.general.vwap_multiperiod_actor:VwapMultiperiodActor",
    "PriceLevelsActor": "backend_nautilus.indicators.general.price_levels_actor:PriceLevelsActor",
    "FundingActor": "backend_nautilus.indicators.general.funding_actor:FundingActor",
    "NetPositionsActor": "backend_nautilus.indicators.general.net_positions_actor:NetPositionsActor",
    "CVDActor": "backend_nautilus.indicators.orderflow.cvd_actor:CVDActor",
    "DeltaActor": "backend_nautilus.indicators.orderflow.delta_actor:DeltaActor",
    "ChangepointActor": "backend_nautilus.indicators.orderflow.changepoint_actor:ChangepointActor",
    "FlowEmaActor": "backend_nautilus.indicators.orderflow.flow_ema_actor:FlowEmaActor",
    "AggressiveOrderTrackerActor": "backend_nautilus.indicators.orderflow.aggressive_actor:AggressiveOrderTrackerActor",
    "AbsorptionActor": "backend_nautilus.indicators.orderflow.absorption_actor:AbsorptionActor",
    "ImbalanceActor": "backend_nautilus.indicators.orderflow.imbalance_actor:ImbalanceActor",
    "TrappedActor": "backend_nautilus.indicators.orderflow.trapped_actor:TrappedActor",
    "SweepActor": "backend_nautilus.indicators.orderflow.sweep_actor:SweepActor",
    "FootprintActor": "backend_nautilus.indicators.orderflow.footprint_actor:FootprintActor",
    "AggTradeOrderFlowExtrasActor": "backend_nautilus.indicators.orderflow.aggtrade_extras_actor:AggTradeOrderFlowExtrasActor",
    "TradeVelocityActor": "backend_nautilus.indicators.orderflow.trade_velocity_actor:TradeVelocityActor",
    "LevelRejectionActor": "backend_nautilus.indicators.orderflow.level_rejection_actor:LevelRejectionActor",
    "FlowConfluenceActor": "backend_nautilus.indicators.orderflow.flow_confluence_actor:FlowConfluenceActor",
    "OISignalsActor": "backend_nautilus.indicators.orderflow.oi_signals_actor:OISignalsActor",
    "LiquidationActor": "backend_nautilus.indicators.orderflow.liquidations_actor:LiquidationActor",
    "TechnicalIndicatorsActor": "backend_nautilus.indicators.technical.technical_actor:TechnicalIndicatorsActor",
}


def _resolve_actor_class(actor_name: str):
    if actor_name not in _ACTOR_IMPORTS:
        pytest.fail(
            f"FULL_ACTOR_ORDER contains {actor_name!r}, which is MISSING from "
            "this test's _ACTOR_IMPORTS map — a new actor was added to the "
            "canonical order without updating this test's coverage map. Add "
            "an entry mapping it to 'module.path:ClassName' (mirroring "
            "engine_runner.py's import block) before this test can verify "
            "its hash coverage."
        )
    module_path, class_name = _ACTOR_IMPORTS[actor_name].split(":")
    import importlib

    module = importlib.import_module(module_path)
    return getattr(module, class_name)


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _is_hash_covered(source_path: Path) -> bool:
    project_root = _project_root()
    for subdir in _HASHED_INDICATOR_DIRS:
        indicator_dir = (project_root / "backend_nautilus" / "indicators" / subdir).resolve()
        try:
            source_path.relative_to(indicator_dir)
            return True
        except ValueError:
            continue
    for relative_path in _HASHED_SPECIFIC_FILES:
        if source_path == (project_root / relative_path).resolve():
            return True
    return False


@pytest.mark.parametrize("actor_name", FULL_ACTOR_ORDER)
def test_full_actor_order_member_is_hash_covered(actor_name: str) -> None:
    cls = _resolve_actor_class(actor_name)
    source_path = Path(inspect.getfile(cls)).resolve()

    assert _is_hash_covered(source_path), (
        f"FULL_ACTOR_ORDER member {actor_name!r} resolves to {source_path} — "
        "NOT inside any _HASHED_INDICATOR_DIRS subdir nor a "
        "_HASHED_SPECIFIC_FILES entry. A change to this actor's source would "
        "silently NOT invalidate the Cribado cache (code_hash coverage gap)."
    )


def test_all_current_actors_covered() -> None:
    """All 27 current FULL_ACTOR_ORDER actors resolve under the hashed set —
    aggregate sanity check mirroring the parametrized test above."""
    uncovered: list[str] = []
    for actor_name in FULL_ACTOR_ORDER:
        cls = _resolve_actor_class(actor_name)
        source_path = Path(inspect.getfile(cls)).resolve()
        if not _is_hash_covered(source_path):
            uncovered.append(f"{actor_name} -> {source_path}")

    assert not uncovered, (
        f"{len(uncovered)}/{len(FULL_ACTOR_ORDER)} FULL_ACTOR_ORDER actor(s) "
        f"are NOT hash-covered:\n  " + "\n  ".join(uncovered)
    )


def test_actor_imports_map_has_no_stale_entries() -> None:
    """Every _ACTOR_IMPORTS key must still be a real FULL_ACTOR_ORDER member
    — an entry left behind after an actor is removed from the canonical
    order is dead weight (not a correctness bug, but a maintenance smell
    worth catching)."""
    stale = set(_ACTOR_IMPORTS) - set(FULL_ACTOR_ORDER)
    assert not stale, f"_ACTOR_IMPORTS has stale entries not in FULL_ACTOR_ORDER: {stale}"
