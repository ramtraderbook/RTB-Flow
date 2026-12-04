"""Conservative pre-start check; this module does not alter dispatch.

A successful check describes the registered topology at this instant only. It
cannot guarantee later subscription order or prevent later registration.
"""
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any

from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.common.enums import ComponentState
from nautilus_trader.model.identifiers import InstrumentId

from backend_nautilus.backtest.actor_planner import FULL_ACTOR_ORDER, SUPPORTED_NATIVE_SLOTS
from backend_nautilus.backtest.bar_snapshot_actor import BarSnapshotActor
from backend_nautilus.indicators.native_engine_actor import NATIVE_ACTOR_SLOTS, NativeEngineActor
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy


@dataclass(frozen=True)
class ClosedDispatchPlan:
    extras: NativeEngineActor
    velocity: NativeEngineActor
    actors: tuple


@dataclass(frozen=True)
class Eligibility:
    plan: ClosedDispatchPlan | None = None
    reason: str | None = None


def eligible_closed_dispatch(*, engine: Any, composition: str, selection: frozenset,
                             actors: Any, strategy: Any, registry: Any,
                             instrument_id: Any, first_start_evidence: bool = False) -> Eligibility:
    """Inspect topology; caller must attest it has never started or been reset.

    READY alone is not proof of history: a reset can restore READY. This
    attestation is caller-owned and must cover trader, strategy and all actors.
    """
    def no(reason):
        return Eligibility(reason=reason)

    if composition not in ('replay', 'cribado') or type(engine) is not BacktestEngine:
        return no('unowned composition')
    if type(selection) is not frozenset or selection != SUPPORTED_NATIVE_SLOTS:
        return no('not a full explicit native selection')
    if type(instrument_id) is not InstrumentId:
        return no('invalid instrument')
    if type(actors) not in (tuple, list):
        return no('invalid actor sequence')
    actors = tuple(actors)
    if (len(actors) != len(FULL_ACTOR_ORDER)
            or any(type(a) is not NativeEngineActor for a in actors)
            or tuple(NATIVE_ACTOR_SLOTS.get(a._native_slot) for a in actors) != FULL_ACTOR_ORDER
            or any(str(a.id) != f'NativeEngine-{name}' for a, name in zip(actors, FULL_ACTOR_ORDER))
            or frozenset(a._native_slot for a in actors) != SUPPORTED_NATIVE_SLOTS):
        return no('noncanonical actors')
    if (type(strategy) is not YAMLSignalStrategy or strategy._config.live_mode
            or strategy._config.execution_mode == 'nautilus_l2_fill'
            or strategy._config.registry is not registry):
        return no('noncanonical strategy')
    registered = tuple(engine.trader.actors())
    if composition == 'replay':
        expected = actors
    else:
        if len(registered) != len(actors) + 1 or type(registered[-1]) is not BarSnapshotActor:
            return no('noncanonical cribado topology')
        snapshot = registered[-1]
        if snapshot._registry is not registry or snapshot._bar_type_5m.instrument_id != instrument_id:
            return no('snapshot ownership mismatch')
        expected = actors + (snapshot,)
    if len(registered) != len(expected) or any(a is not b for a, b in zip(registered, expected)):
        return no('registered actor topology mismatch')
    strategies = tuple(engine.trader.strategies())
    if len(strategies) != 1 or strategies[0] is not strategy:
        return no('registered strategy topology mismatch')
    if first_start_evidence is not True:
        return no('missing first-start evidence')
    if any(component.state != ComponentState.READY
           for component in (engine.trader, strategy, *expected)):
        return no('invalid lifecycle')
    if any(a._registry is not registry or type(a._instrument_id) is not InstrumentId
           or a._instrument_id != instrument_id for a in actors):
        return no('registry or instrument mismatch')
    extras = next(a for a in actors if a._native_slot == 'extras')
    velocity = next(a for a in actors if a._native_slot == 'velocity')
    if any(a._engine is not extras._engine for a in actors):
        return no('shared engine mismatch')
    topic = f'data.trades.{instrument_id.venue}.{instrument_id.symbol}'
    if any(fnmatchcase(topic, sub.topic) for sub in extras.msgbus.subscriptions()):
        return no('pre-existing trade subscriber')
    return Eligibility(plan=ClosedDispatchPlan(extras, velocity, actors))
