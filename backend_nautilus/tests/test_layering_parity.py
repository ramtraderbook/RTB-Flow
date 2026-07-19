"""BLOCKING backtest==live parity gate — LayeringActor must be IDENTICAL
regardless of which rail's injection mechanism calls `on_data()` (spec
"Backtest==live parity is a blocking gate", Phase 7.1, design.md ADR-0011
simultaneity).

WU3 shipped the actor + both rails' delivery mechanisms with a documented
DEVIATION from design.md (the design never literally specified the live
delivery mechanism): backtest feeds `RawL2Snapshot` through
`BacktestEngine.add_data()` -> Nautilus msgbus `subscribe_data`/`on_data`
dispatch (`engine_runner.add_raw_l2_data_to_engine`), while live injects via
`LiveL2FeedThread`'s direct method-call callback (`_emit()` -> `on_snapshot`
-> `LayeringActor.on_data()` directly, no msgbus). This gate PROVES those two
injection mechanisms produce an IDENTICAL published-key sequence for an
IDENTICAL `RawL2Snapshot` sequence. If they ever diverge (msgbus
reordering/dedup/lag, subscription-filter edge cases, sort-tie handling,
etc.), that is a genuine fidelity failure and this test MUST fail — it is not
papered over by asserting only final state or only a subset of keys.

No real live-captured session exists yet (WU3's `LiveL2Recorder` has never
run against the real network in this sandbox — WU3 Deviation #4), so this
gate reuses the SAME hand-built, fully deterministic `RawL2Snapshot`
sequence `test_layering_determinism.py` already exercises (imported, not
duplicated) and drives it through BOTH rails' REAL injection mechanisms:

  - "backtest rail": a REAL `nautilus_trader` `BacktestEngine` (mirrors
    `test_backtest_depth_feed_e2e.py`'s `_build_engine_actors_registry` mold)
    with a REAL `LayeringActor` added via `engine.add_actor()`, fed via
    `CustomData`-wrapped `engine.add_data()` — the exact production path
    `add_raw_l2_data_to_engine()` uses.
  - "live rail": a second, independent `LayeringActor` instance receiving
    the SAME snapshots via direct `actor.on_data(snapshot)` calls — the
    exact call shape `LiveL2FeedThread._emit()` -> `on_snapshot` uses. This
    test isolates the INJECTION MECHANISM under test ("direct method call"
    vs "msgbus dispatch") — the WS/REST network plumbing sitting above that
    mechanism in `LiveL2FeedThread` is untested-against-real-network by
    design (see WU3 Deviation #4), out of scope for a parity gate.

Run via .venv-nautilus ONLY:
    C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_layering_parity.py -v
"""
from __future__ import annotations

import sys
from decimal import Decimal
from pathlib import Path

_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import CustomData, DataType, TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, OmsType
from nautilus_trader.model.identifiers import ClientId, TradeId, TraderId, Venue
from nautilus_trader.model.objects import Money

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.data.depth_data import RawL2Snapshot
from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.tests.test_layering_determinism import (
    _ALL_KEYS,
    _build_fixed_sequence,
)

# `_publish()` (layering_actor.py) writes all 11 keys unconditionally, in a
# fixed dict-literal order, on every call — so chunking a flat `set()` call
# log into groups of this size reconstructs each discrete publish event
# without needing a producer-side hook.
_KEYS_PER_PUBLISH = len(_ALL_KEYS)


class _SpyRegistryAdapter(RegistryAdapter):
    """Records every `set()` call in call order — see `_KEYS_PER_PUBLISH`."""

    def __init__(self) -> None:
        super().__init__()
        self.call_log: list[tuple[str, object]] = []

    def set(self, key: str, value) -> None:
        self.call_log.append((key, value))
        super().set(key, value)

    def publish_sequence(self) -> list[dict]:
        chunks: list[dict] = []
        for i in range(0, len(self.call_log), _KEYS_PER_PUBLISH):
            chunk = self.call_log[i : i + _KEYS_PER_PUBLISH]
            chunks.append(dict(chunk))
        return chunks


def _run_live_rail_direct_injection(snapshots: list[RawL2Snapshot], instrument_id) -> list[dict]:
    """"Live rail": direct method-call injection — the exact shape
    `LiveL2FeedThread._emit()` uses (`on_snapshot(snapshot)` calls
    `LayeringActor.on_data(snapshot)` directly, no msgbus)."""
    registry = _SpyRegistryAdapter()
    actor = LayeringActor(registry=registry, instrument_id=instrument_id)
    for snapshot in snapshots:
        actor.on_data(snapshot)
    return registry.publish_sequence()


def _run_backtest_rail_msgbus_dispatch(snapshots: list[RawL2Snapshot], instrument) -> list[dict]:
    """"Backtest rail": a REAL BacktestEngine, REAL LayeringActor added via
    `engine.add_actor()`, fed via `CustomData`-wrapped `engine.add_data()` —
    the exact production path `add_raw_l2_data_to_engine()` uses."""
    engine = BacktestEngine(
        config=BacktestEngineConfig(
            trader_id=TraderId("LAYERING-PARITY-001"),
            logging=LoggingConfig(log_level="ERROR"),
        )
    )
    engine.add_venue(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(500.0, USDT)],
        default_leverage=Decimal("5"),
    )
    engine.add_instrument(instrument)

    registry = _SpyRegistryAdapter()
    actor = LayeringActor(registry=registry, instrument_id=instrument.id)
    engine.add_actor(actor)

    # One TradeTick so engine.run() has something else besides raw-L2 data to
    # dispatch (mirrors test_backtest_depth_feed_e2e.py's mold) — timestamped
    # strictly BEFORE the first RawL2Snapshot so it can never perturb raw-L2
    # ordering/ties.
    tick = TradeTick(
        instrument_id=instrument.id,
        price=instrument.make_price(70_050.0),
        size=instrument.make_qty(0.01),
        aggressor_side=AggressorSide.BUYER,
        trade_id=TradeId("T-LAYERING-PARITY-0"),
        ts_event=snapshots[0].ts_event - 1_000_000_000,
        ts_init=snapshots[0].ts_init - 1_000_000_000,
    )
    engine.add_data([tick], sort=False)

    raw_l2_data_type = DataType(RawL2Snapshot)
    wrapped = [CustomData(data_type=raw_l2_data_type, data=s) for s in snapshots]
    # Same `client_id` rationale as `add_raw_l2_data_to_engine`: `CustomData`
    # has no `instrument_id` of its own.
    engine.add_data(wrapped, client_id=ClientId("BINANCE"), sort=False)

    engine.sort_data()
    engine.run()
    engine.dispose()

    return registry.publish_sequence()


class TestBacktestLiveInjectionParity:
    """THE BLOCKING GATE. Both rails must publish the SAME sequence of
    layering snapshots for the SAME `RawL2Snapshot` sequence."""

    def test_msgbus_dispatch_and_direct_injection_publish_identical_sequences(self):
        instrument = make_instrument()
        snapshots = _build_fixed_sequence()
        # `_build_fixed_sequence()` bakes its own instrument via an internal
        # `make_instrument()` call — assert both instances resolve to the
        # SAME instrument_id (both are `TestInstrumentProvider.btcusdt_perp_
        # binance()`, deterministic/fixed) so a subscription-filter mismatch
        # can never silently drop data on the backtest rail and produce a
        # false pass here.
        assert snapshots[0].instrument_id == instrument.id, (
            "fixture instrument_id must match this test's instrument_id — "
            "otherwise LayeringActor's instrument-filtered subscription "
            "would silently drop every snapshot on the backtest rail and "
            "this gate would give a false pass (both sequences empty)"
        )

        live_sequence = _run_live_rail_direct_injection(snapshots, instrument.id)
        backtest_sequence = _run_backtest_rail_msgbus_dispatch(snapshots, instrument)

        assert len(live_sequence) == len(snapshots), (
            "every snapshot in this fixture is spaced >0.5s apart (throttle-safe) "
            "— the live/direct rail must publish exactly once per snapshot"
        )
        assert len(backtest_sequence) == len(live_sequence), (
            f"BLOCKING PARITY FAILURE: backtest rail (msgbus dispatch) published "
            f"{len(backtest_sequence)} times, live rail (direct injection) published "
            f"{len(live_sequence)} times, for the IDENTICAL {len(snapshots)}-snapshot "
            f"sequence — the two injection mechanisms diverged in HOW MANY TIMES the "
            f"actor computed/published, not just in the published values"
        )
        for i, (bt_snap, live_snap) in enumerate(zip(backtest_sequence, live_sequence)):
            assert bt_snap == live_snap, (
                f"BLOCKING PARITY FAILURE at publish #{i}: backtest rail (msgbus "
                f"dispatch) published {bt_snap!r} but live rail (direct injection) "
                f"published {live_snap!r} for the IDENTICAL input snapshot — same "
                f"actor code (`on_data`), different result depending on delivery "
                f"mechanism. This is exactly the fidelity gap this gate exists to catch."
            )
