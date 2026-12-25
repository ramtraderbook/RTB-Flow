"""Offline live maker checks: real strategy orders, real gate logic, no venue I/O."""

import asyncio
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from nautilus_trader.adapters.binance.common.enums import BinanceAccountType, BinanceEnvironment
from nautilus_trader.adapters.binance.execution import BinanceCommonExecutionClient
from nautilus_trader.adapters.binance.futures.enums import BinanceFuturesEnumParser

from backend_nautilus.tests.test_execution_config import _save
from backend_nautilus.tests.test_limit_entry_replay import _Probe, _run
from backend_nautilus.tests.test_limit_legacy_lane import _TwoSidedEntryBar


class _LiveProbe(_Probe):
    execution_gate = None
    capture = None

    def on_start(self):
        self._config.live_mode = True
        self._config.execution_gate = self.execution_gate
        self._maker_replay_quotes_loaded = False  # prove live does not require the Replay feed flag
        super().on_start()

    def submit_order(self, order, *args, **kwargs):
        if self.capture is not None:
            self.capture.append(order)
        super().submit_order(order, *args, **kwargs)


def test_live_limit_uses_gtx_and_times_out_without_market_chase():
    orders = []

    class Capture(_LiveProbe):
        capture = orders

    r = _run([(0, 50_000., 1.), (1, 50_000., 1.), (4, 50_000., 1.), (5, 50_000., 1.)],
             brackets=False, probe_type=Capture)
    order, = orders
    assert order.is_post_only and not order.is_reduce_only
    assert r.orders == {'entry': [('CANCELED', .010, 0., False, True, 'GTC')]}
    assert r.snapshots[-1][1:] == (0, 0, None, False)
    assert r.metrics['limit_entry']['cancelled_on_timeout'] == 1
    assert r.net == 0

    # Invoke the installed Binance submit seam with the actual strategy order,
    # replacing only the REST transport and client config context.
    client = SimpleNamespace(
        _binance_account_type=BinanceAccountType.USDT_FUTURES,
        _http_account=SimpleNamespace(new_order=AsyncMock()),
        _enum_parser=BinanceFuturesEnumParser(), _recv_window=5000,
        _use_gtd=False, _use_reduce_only=True, _is_dual_side_position=False,
    )
    for name in ('_determine_time_in_force', '_determine_good_till_date',
                 '_determine_reduce_only', '_determine_reduce_only_str'):
        setattr(client, name, getattr(BinanceCommonExecutionClient, name).__get__(client))
    asyncio.run(BinanceCommonExecutionClient._submit_limit_order(client, order, None, None, False))
    client._http_account.new_order.assert_awaited_once()
    payload = client._http_account.new_order.await_args.kwargs
    assert (payload['order_type'].value, payload['time_in_force'].value, payload['reduce_only']) == (
        'LIMIT', 'GTX', 'False',
    )
    assert payload['good_till_date'] is None


def test_testnet_refuses_maker_without_reduce_only_before_connect(tmp_path, monkeypatch, capsys):
    from scripts import run_live_nautilus as live

    _save(tmp_path, '{tp_order: limit_post_only}')
    monkeypatch.setattr(live, '_load_dotenv', lambda _: None)
    monkeypatch.setenv('TESTNET_USE_REDUCE_ONLY', 'false')
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'candidate',
                        '--strategies-dir', str(tmp_path), '--session-id', 'mock-testnet', '--testnet-exec'])
    monkeypatch.setattr(live, '_precheck_market_data_or_exit', lambda *_: pytest.fail('attempted connection'))
    with pytest.raises(SystemExit) as exc:
        live.main()
    assert exc.value.code == 2
    assert capsys.readouterr() == (
        '', 'ERROR: Maker execution requires reduce-only exits. Unset TESTNET_USE_REDUCE_ONLY=false.\n',
    )


def test_operator_flatten_cancels_a_resting_entry_even_while_flat(caplog):
    from scripts import run_live_nautilus as live

    class FlattenProbe(_LiveProbe):
        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            if self.snapshots[-1][0] == 1:
                assert live._maker_flatten_pending(self)
                live._flatten_strategy_position(self, tick.instrument_id)
            if self.snapshots[-1][0] == 2:
                assert not live._maker_flatten_pending(self)

    r = _run([(0, 50_000., 1.), (1, 50_000., 1.), (2, 49_949., .010), (5, 50_000., 1.)],
             brackets=False, probe_type=FlattenProbe)
    assert r.orders == {'entry': [('CANCELED', .010, 0., False, True, 'GTC')]}
    assert r.snapshots[-1][1:] == (0, 0, None, False)
    assert r.net == 0
    assert 'canceling pending maker orders' in caplog.text


def test_operator_flatten_closes_fill_that_beats_a_pending_entry_cancel():
    from scripts import run_live_nautilus as live

    class FlattenRaceProbe(_LiveProbe):
        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            if self.snapshots[-1][0] == 2:
                live._flatten_strategy_position(self, tick.instrument_id)

    r = _run([(0, 50_000., 1.), (1, 50_000., 1.), (2, 50_000., 1.), (3, 49_949., .004),
              (4, 50_000., 1.), (5, 50_000., 1.), (6, 50_000., 1.)], brackets=False, probe_type=FlattenRaceProbe,
             insert_ms=1500., cancel_ms=1500.)
    assert r.orders['entry'] == [('CANCELED', .010, .004, False, True, 'GTC')]
    assert [(row['exit_reason'], row['exit_fill_quantity']) for row in r.ledger] == [('operator_flatten', .004)]
    assert len(r.orders['other']) == 1 and r.net == 0.


@pytest.mark.parametrize('brackets', [False, True])
def test_operator_flatten_retries_after_synchronous_close_failure(brackets):
    attempts = []

    class RetryProbe(_LiveProbe):
        def close_all_positions(self, *args, **kwargs):
            attempts.append(self.snapshots[-1][0])
            if len(attempts) == 1:
                raise RuntimeError('transient')
            return super().close_all_positions(*args, **kwargs)

        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            if self.snapshots[-1][0] == 2:
                with pytest.raises(RuntimeError, match='not submitted'):
                    self.request_maker_flatten()
                assert self._pending_native_exit is None
                if brackets:
                    stop = self.cache.order(self._bracket_sl_id)
                    assert stop.is_open and not stop.is_pending_cancel and float(stop.leaves_qty) == .010
            if self.snapshots[-1][0] == 3:
                self.request_maker_flatten()
                self.request_maker_flatten()  # A genuinely dispatched close is still deduplicated.

    r = _run([(0, 50000, 1), (1, 49949, .010), (2, 50000, 1),
              (3, 50000, 1), (8, 48900, 1)], brackets=brackets, probe_type=RetryProbe)
    assert attempts == [2, 3]
    assert r.orders['other'] == [('FILLED', .010, .010, True, False, 'GTC')]
    assert r.net == 0.


def test_operator_flatten_closes_in_flight_market_entry_with_post_only_tp():
    from scripts import run_live_nautilus as live

    observed_net = {}

    class MarketRaceProbe(_LiveProbe):
        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            sec = self.snapshots[-1][0]
            observed_net[sec] = float(self.portfolio.net_position(tick.instrument_id))
            if sec == 1:
                live._flatten_strategy_position(self, tick.instrument_id)
                assert live._maker_flatten_pending(self)
                assert self._pending_native_exit is None

    r = _run([(0, 50000, 1), (1, 50000, 1), (2, 50000, 1),
              (3, 50000, 1), (8, 50000, 1), (9, 51100, 1)], market=True,
             tp_post_only=True, insert_ms=1500., brackets=False, probe_type=MarketRaceProbe)
    assert observed_net[1] == observed_net[8] == 0.
    assert r.orders['other'] == [('FILLED', .010, .010, True, False, 'GTC')]
    assert 'take_profit_1' not in r.orders
    assert [(row['exit_reason'], row['exit_fill_quantity']) for row in r.ledger] == [('operator_flatten', .010)]


@pytest.mark.parametrize('always_fails', [True, False])
def test_stop_resize_recovers_from_synchronous_cancel_failure(always_fails):
    attempts = []
    observed = {}

    class CancelFailure(_LiveProbe):
        def on_start(self):
            self._config.maker_stop_requires_replace = True
            super().on_start()

        def cancel_order(self, order, *args, **kwargs):
            if order.order_type.name == 'STOP_MARKET':
                attempts.append(float(order.quantity))
                if (always_fails and self.snapshots[-1][0] < 11) or len(attempts) == 1:
                    raise RuntimeError('transport')
            return super().cancel_order(order, *args, **kwargs)

        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            sec = self.snapshots[-1][0]
            observed[sec] = (
                float(self.portfolio.net_position(tick.instrument_id)),
                [float(o.leaves_qty) for o in self.cache.orders_open()
                 if o.order_type.name == 'STOP_MARKET'],
            )
            if always_fails and sec == 11:
                # Transport is back; existing orphan cleanup must drain the old stop.
                self._live_sweep_orphan_protective_orders()

    r = _run([(0, 50000, 1), (1, 49949, .004), (2, 49948, .006), (3, 50000, 1),
              (8, 50000, 1), (9, 51100, 1), (10, 51100, 1), (11, 51100, 1)],
             brackets=True, tp_post_only=True, probe_type=CancelFailure)
    assert attempts[:2] == [.004, .004]
    if always_fails:
        assert observed[8][0] == 0.
        assert r.orders['other'] == [('FILLED', .010, .010, True, False, 'GTC')]
    else:
        assert observed[8] == (.010, [.010])
        assert 'other' not in r.orders
    assert r.net == 0.


def test_stop_resize_flattens_after_synchronous_replacement_submission_failure():
    attempts = []
    observed_net = {}

    class SubmitFailure(_LiveProbe):
        def on_start(self):
            self._config.maker_stop_requires_replace = True
            super().on_start()

        def submit_order(self, order, *args, **kwargs):
            if order.order_type.name == 'STOP_MARKET' and float(order.quantity) > .004:
                attempts.append(float(order.quantity))
                raise RuntimeError('submission unavailable')
            return super().submit_order(order, *args, **kwargs)

        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            observed_net[self.snapshots[-1][0]] = float(self.portfolio.net_position(tick.instrument_id))

    r = _run([(0, 50000, 1), (1, 49949, .004), (2, 49948, .006), (3, 50000, 1),
              (8, 48900, 1), (9, 51100, 1)], brackets=True, probe_type=SubmitFailure)
    assert attempts == [.010]
    assert observed_net[8] == 0.
    assert r.orders['stop_loss'] == [('CANCELED', .004, 0., True, False, 'GTC')]
    assert r.orders['other'] == [('FILLED', .010, .010, True, False, 'GTC')]
    assert r.net == 0.


def test_binance_native_stop_replaced_at_confirmed_quantity():
    attempts = []

    class BinanceProbe(_LiveProbe):
        def on_start(self):
            self._config.maker_stop_requires_replace = True
            super().on_start()

        def modify_order(self, order, *args, **kwargs):
            if order.order_type.name == 'STOP_MARKET':
                attempts.append(order.client_order_id)
                return  # Binance cannot amend a STOP_MARKET.
            super().modify_order(order, *args, **kwargs)

    r = _run([(0, 50_000., 1.), (1, 49_949., .004), (2, 49_948., .006),
              (3, 48_990., .010), (4, 48_980., .010)], brackets=True,
             tp_post_only=True, probe_type=BinanceProbe)
    assert attempts == []
    assert r.orders['stop_loss'] == [
        ('CANCELED', .004, 0., True, False, 'GTC'), ('FILLED', .010, .010, True, False, 'GTC'),
    ]
    assert [(row['exit_reason'], row['exit_fill_quantity']) for row in r.ledger] == [('stop_loss', .010)]
    assert r.net == 0


@pytest.mark.parametrize("incident", ["refused", "triggered", "stale", "refused_twice", "triggered_json"])
def test_live_maker_safety(incident):
    from scripts import run_live_nautilus as live

    class Risk(_LiveProbe):
        refusals = 0

        def on_start(self):
            self._config.maker_stop_requires_replace = True
            s = self._strategies["s"]
            s.execution = replace(s.execution, entry_timeout_seconds=300)
            super().on_start()

        def cancel_order(self, order, *args, **kwargs):
            refusal_limit = {"refused": 1, "refused_twice": 2}.get(incident, 0)
            if self.refusals < refusal_limit and order.order_type.name == "STOP_MARKET":
                self.refusals += 1
                self.on_order_cancel_rejected(SimpleNamespace(client_order_id=order.client_order_id))
                return
            return super().cancel_order(order, *args, **kwargs)

        def on_order_rejected(self, event):
            if incident.startswith("triggered") and self.cache.order(event.client_order_id).order_type.name == "STOP_MARKET":
                reason = ("{'code': -2021, 'msg': 'Order would immediately trigger.'}" if incident == "triggered"
                          else 'Binance rejected: {"msg":"Localized venue text", "code": "-2021"}')
                event = SimpleNamespace(client_order_id=event.client_order_id, ts_event=event.ts_event,
                                        due_post_only=False, reason=reason)
            super().on_order_rejected(event)

        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            sec = self.snapshots[-1][0]
            if sec == 1 and incident == "stale":
                self._freshness_tracker = SimpleNamespace(last_touch_ms=lambda _: 123)
                node = Mock()
                watchdog = live._StalePositionWatchdogThread(node, self, tick.instrument_id, 120.)
                with patch.object(live.time, "time", return_value=1000.):
                    watchdog.check_once()
                with patch.object(live.time, "time", return_value=1121.):
                    assert watchdog.check_once(), "No defensive cancel scheduled"
                self._freshness_tracker = None
                node.kernel.loop.call_soon_threadsafe.assert_called_once()
            if sec == 8 and incident != "stale":
                net = abs(float(self.portfolio.net_position(tick.instrument_id)))
                stops = [float(o.leaves_qty) for o in self.cache.orders_open()
                         if o.order_type.name == "STOP_MARKET" and o.is_reduce_only]
                if incident.startswith("triggered") or incident == "refused_twice":
                    assert net == 0., net
                if not incident.startswith("triggered"):
                    assert stops == ([net] if net else []), (net, stops)

    tape = [(0, 50000, 1), (1, 49949, .004), (2, 49948, .006)]
    if incident == "stale":
        tape = [(0, 50000, 1), (1, 50000, 1), (302, 50000, 1), (305, 50000, 1)]
    else:
        px = 48900 if incident.startswith("triggered") else 50000
        tape += [(3, px, 1), (5, px, 1), (8, px, 1), (9, 51100, 1), (12, 51100, 1)]
    r = _run(tape, brackets=incident != "stale", cancel_ms=1500., probe_type=Risk)
    if incident == "refused_twice":
        assert r.orders["stop_loss"] == [("CANCELED", .004, 0., True, False, "GTC")]
        assert [(row["exit_reason"], row["exit_fill_quantity"]) for row in r.ledger] == [
            ("stop_resize_cancel_rejected", .010),
        ]


@pytest.mark.parametrize("filled", [0., .004])
def test_stale_watchdog_cancels_maker_remainder_and_closes_confirmed_fill(filled):
    from scripts import run_live_nautilus as live

    class CancelProbe(_LiveProbe):
        def on_start(self):
            s = self._strategies['s']
            s.execution = replace(s.execution, entry_timeout_seconds=300)
            super().on_start()

        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            if self.snapshots[-1][0] != 2:
                return
            self._freshness_tracker = SimpleNamespace(last_touch_ms=lambda _: 123)
            node = Mock()
            watchdog = live._StalePositionWatchdogThread(node, self, tick.instrument_id, 120.)
            with patch.object(live.time, "time", return_value=1000.):
                assert not watchdog.check_once()
            with patch.object(live.time, "time", return_value=1121.):
                assert watchdog.check_once()
            callback, *args = node.kernel.loop.call_soon_threadsafe.call_args.args
            callback(*args)
            assert watchdog.last_result == ("pending" if filled else "entry_cancel_pending")
            self._freshness_tracker = None

    r = _run([(0, 50000, 1), (1, 49949, filled) if filled else (1, 50000, 1),
              (2, 50000, 1), (3, 50000, 1), (4, 50000, 1), (5, 49948, .010),
              (6, 48900, 1), (7, 48900, 1)], brackets=True,
             cancel_ms=1500., probe_type=CancelProbe)
    assert r.orders['entry'] == [('CANCELED', .010, filled, False, True, 'GTC')]
    assert r.metrics['limit_entry']['cancelled_on_timeout'] == 0
    assert r.snapshots[5][1:] == ((1, 1, r.snapshots[1][3], False) if filled else (0, 0, None, False))
    assert r.net == 0.
    if filled:
        assert r.orders['stop_loss'] == [('CANCELED', filled, 0., True, False, 'GTC')]
        assert r.orders['other'] == [('FILLED', filled, filled, True, False, 'GTC')]
        assert [(row['exit_reason'], row['exit_fill_quantity']) for row in r.ledger] == [('operator_flatten', filled)]
    else:
        assert r.orders.keys() == {'entry'}
        assert r.ledger == []


@pytest.mark.parametrize("brackets", [False, True])
@pytest.mark.parametrize("late_fill", [False, True])
def test_stale_partial_maker_cancel_refused(brackets, late_fill):
    from scripts import run_live_nautilus as live

    class Watch(_LiveProbe):
        def on_start(self):
            s = self._strategies["s"]
            s.execution = replace(s.execution, entry_timeout_seconds=300)
            super().on_start()

        def cancel_order(self, order, *args, **kw):
            if not order.is_reduce_only and self.snapshots[-1][0] == 2:
                self.on_order_cancel_rejected(SimpleNamespace(client_order_id=order.client_order_id))
                return
            return super().cancel_order(order, *args, **kw)

        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            sec = self.snapshots[-1][0]
            if sec == 2:
                self._freshness_tracker = SimpleNamespace(last_touch_ms=lambda _: 100)
                node = Mock()
                watchdog = live._StalePositionWatchdogThread(node, self, tick.instrument_id, 120.)
                for now in (1000, 1121, 1126, 1156, 1191):
                    with patch.object(live.time, "time", return_value=now):
                        if watchdog.check_once():
                            callback, *args = node.kernel.loop.call_soon_threadsafe.call_args.args
                            callback(*args)
                self._freshness_tracker = None
            if sec == 195:
                net = float(self.portfolio.net_position(tick.instrument_id))
                assert net == 0., net

    tape = [(0, 50000, 1), (1, 49949, .004), (2, 50000, 1), (195, 50000, 1),
            (302, 50000, 1), (305, 50000, 1)]
    if late_fill:
        tape[4:4] = [(196, 49948, .006), (197, 50000, 1)]
    r = _run(tape, probe_type=Watch, brackets=brackets)
    if late_fill:
        assert r.orders["entry"] == [("FILLED", .010, .010, False, True, "GTC")]
        assert r.orders["other"] == [("FILLED", qty, qty, True, False, "GTC") for qty in (.004, .006)]
    else:
        assert r.orders["other"] == [("FILLED", .004, .004, True, False, "GTC")]
    assert r.net == 0.
    if brackets:
        assert r.orders["stop_loss"] == [("CANCELED", .004, 0., True, False, "GTC")]


def test_live_legacy_post_only_tp_protects_only_the_confirmed_entry():
    r = _run([(0, 50_000., 1.), (1, 49_949., .004), (2, 49_948., .006),
              (3, 51_010., .010), (4, 50_000., 1.)], brackets=False,
             tp_post_only=True, probe_type=_LiveProbe)
    assert r.protection_accepted == [('RTB-LEG:take_profit_1', .004)]
    assert [update[1:] for update in r.protection_updates] == [('RTB-LEG:take_profit_1', .010)]
    assert r.orders['take_profit_1'] == [('FILLED', .010, .010, True, True, 'GTC')]
    assert 'stop_loss' not in r.orders
    assert r.net == 0


def test_live_legacy_tp_and_stop_keep_separate_fill_identity():
    class TwoSidedLiveProbe(_LiveProbe, _TwoSidedEntryBar):
        pass

    tape = [(0, 50000, 1), (1, 50000, 1), (2, 50051, .010), (3, 48800, .003),
            (4, 51200, .001), (5, 50000, .001), (6, 50001, .001), (7, 50002, .001),
            (8, 50003, 1), (10, 50004, 1)]
    r = _run(tape, legacy_exit=5, short=True, brackets=False, tp1_pct=50.,
             probe_type=TwoSidedLiveProbe, insert_ms=500., cancel_ms=500.)
    assert [(row['exit_reason'], row['exit_fill_quantity']) for row in r.ledger] == [
        ('take_profit_1', .005), ('stop_loss', .005),
    ]
    assert len(r.orders['other']) == 1 and r.net == 0.


@pytest.mark.parametrize('brackets', [False, True])
def test_stopped_live_maker_snapshot_preserves_open_ledger(tmp_path, brackets):
    from backend_nautilus.tests.test_live_shutdown_persistence import _make_publisher
    from scripts import run_live_nautilus as live

    snapshots = []

    class StopProbe(_LiveProbe):
        def on_stop(self):
            super().on_stop()
            self._native_current_equity = 10_042.5
            publisher = _make_publisher(live, tmp_path / 'snapshot.json', [])
            publisher._strategy = self
            snapshots.append(publisher._build_snapshot())

    result = _run([(0, 50000., 1.), (1, 49949., .010), (2, 50000., 1.)],
                  brackets=brackets, probe_type=StopProbe)
    row, = result.rows
    snapshot, = snapshots
    assert row['status'] == 'OPEN'
    assert snapshot['capital'] == 10_042.5
    assert snapshot['maker_cycle_undrained'] is True
    trade, = snapshot['trade_history']
    assert trade['status'] == 'OPEN' and trade['entry_price'] == 49950.


def test_unknown_entry_rejection_holds_slot_and_cancels_when_venue_accepts():
    from nautilus_trader.core.uuid import UUID4
    from nautilus_trader.model.events import OrderRejected
    from nautilus_trader.model.identifiers import AccountId
    from scripts import run_live_nautilus as live

    queries = []
    forwarded = []

    class Ambiguous(_LiveProbe):
        def query_order(self, order, *args, **kwargs):
            queries.append(order.client_order_id)

        def submit_order(self, order, *args, **kwargs):
            if order.is_post_only and not order.is_reduce_only and not queries:
                engine = SimpleNamespace(_handle_event_with_tracking=forwarded.append,
                                         _reconcile_order_report=Mock())
                live._install_live_maker_rejection_guard(engine, self)
                event = OrderRejected(order.trader_id, order.strategy_id, order.instrument_id,
                                      order.client_order_id, AccountId('BINANCE-001'), 'Request timed out',
                                      UUID4(), self.clock.timestamp_ns(), self.clock.timestamp_ns())
                engine._handle_event_with_tracking(event)
                engine._handle_event_with_tracking(event)
                assert self._limit_entry.order is order and self._maker_drain is not None
                assert forwarded == []
            return super().submit_order(order, *args, **kwargs)

    result = _run([(0, 50000., 1.), (1, 50000., 1.), (2, 49949., .010), (4, 50000., 1.)],
                  brackets=False, probe_type=Ambiguous)
    assert len(queries) == 1
    assert result.orders == {'entry': [('CANCELED', .010, 0., False, True, 'GTC')]}
    assert result.rows == [] and result.net == 0.
    assert result.snapshots[-1][1:] == (0, 0, None, False)
    assert result.metrics['limit_entry']['post_only_rejected'] == 0


@pytest.mark.parametrize('outcome', ['definitive', 'cancel_confirmed', 'cancel_missing_fill'])
def test_rejection_guard_preserves_nautilus_order_state(outcome):
    from contextlib import closing

    from nautilus_trader.cache.cache import Cache
    from nautilus_trader.common.component import LiveClock, MessageBus
    from nautilus_trader.core.uuid import UUID4
    from nautilus_trader.execution.reports import OrderStatusReport
    from nautilus_trader.live.execution_engine import LiveExecutionEngine
    from nautilus_trader.live.reconciliation import create_order_canceled_event
    from nautilus_trader.model.enums import OrderStatus
    from nautilus_trader.model.events import OrderRejected
    from nautilus_trader.model.identifiers import AccountId, TraderId
    from nautilus_trader.test_kit.stubs.events import TestEventStubs
    from nautilus_trader.test_kit.stubs.execution import TestExecStubs
    from nautilus_trader.test_kit.providers import TestInstrumentProvider

    from scripts import run_live_nautilus as live

    definitive = outcome == 'definitive'
    instrument = TestInstrumentProvider.btcusdt_perp_binance()
    order = TestExecStubs.limit_order(instrument=instrument)
    entry = SimpleNamespace(order=order, submit_status_unknown=False)

    def flag_unknown(cid):
        assert cid == order.client_order_id
        entry.submit_status_unknown = True

    strategy = SimpleNamespace(_limit_entry=entry, _hold_unknown_live_limit_entry=flag_unknown)
    with closing(asyncio.new_event_loop()) as loop:
        cache, clock = Cache(), LiveClock()
        engine = LiveExecutionEngine(loop, MessageBus(TraderId('PROBE-001'), clock), cache, clock)
        cache.add_instrument(instrument)
        cache.add_order(order)
        account = AccountId('BINANCE-001')
        engine._handle_event_with_tracking(TestEventStubs.order_submitted(order, account_id=account))
        live._install_live_maker_rejection_guard(engine, strategy)
        now = clock.timestamp_ns()
        reject = OrderRejected(order.trader_id, order.strategy_id, order.instrument_id, order.client_order_id,
                               account, 'GTX_ORDER_REJECT' if definitive else 'UNKNOWN', UUID4(),
                               now, now, due_post_only=definitive)
        engine._handle_event_with_tracking(reject)
        if definitive:
            assert order.status == OrderStatus.REJECTED and not entry.submit_status_unknown
        else:
            assert order.status == OrderStatus.SUBMITTED and entry.submit_status_unknown
            engine._handle_event_with_tracking(TestEventStubs.order_accepted(order, account_id=account))
            assert order.status == OrderStatus.ACCEPTED
            engine._handle_event_with_tracking(create_order_canceled_event(order, clock.timestamp_ns()))
            assert order.status == OrderStatus.ACCEPTED
            report = OrderStatusReport(
                account, order.instrument_id, order.venue_order_id, order.side, order.order_type,
                order.time_in_force, OrderStatus.CANCELED, order.quantity,
                order.quantity if outcome == 'cancel_missing_fill' else order.filled_qty,
                UUID4(), now, now, now, client_order_id=order.client_order_id, price=order.price,
            )
            assert engine._reconcile_order_report(report, [])
            assert order.status == (OrderStatus.CANCELED if outcome == 'cancel_confirmed' else OrderStatus.ACCEPTED)


def test_live_logs_resting_drain_cause_once(caplog):
    result = _run([(second, 50000., 1.) for second in range(6)], brackets=False,
                  evaluations=(0, 1, 2, 3), probe_type=_LiveProbe)
    assert result.metrics['limit_entry']['ignored_signals_while_resting'] == 3
    assert caplog.text.count('Entry deferred: maker entry or exposure still open') == 1


@pytest.mark.parametrize('probe_type', [type('TwoSidedLiveProbe', (_LiveProbe, _TwoSidedEntryBar), {}),
                                        _TwoSidedEntryBar], ids=['live', 'replay'])
def test_native_stop_backstop_ignores_pre_fill_extrema(probe_type):
    tape = [(0, 50000, 1), (1, 48800, 1), (2, 51200, 1), (3, 49949, .010),
            (4, 50000, 1), (5, 50000, 1), (6, 50000, 1), (8, 50000, 1), (10, 51100, 1)]
    result = _run(tape, brackets=True, legacy_exit=5, evaluations=(2,), probe_type=probe_type)
    assert [(row['exit_reason'], row['exit_fill_quantity']) for row in result.ledger] == [
        ('take_profit_1', .010),
    ]
    assert result.snapshots[6][-1] is True and result.net == 0.


@pytest.mark.parametrize('dirty', [False, True])
def test_armed_market_start_checks_reconciled_orders(dirty):
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    inst = object()
    strategy = SimpleNamespace(_instrument_id=inst, _config=SimpleNamespace(live_mode=True),
                               _armed_venue_start_check=True, _native_bracket_exits=False,
                               cache=Mock(**{'orders_open.return_value': [object()] if dirty else [],
                                             'positions_open.return_value': []}))
    YAMLSignalStrategy._check_native_bracket_start_state(strategy)
    assert strategy._native_brackets_start_blocked is dirty
    strategy.cache.orders_open.assert_called_once_with(instrument_id=inst)
    strategy.cache.positions_open.assert_called_once_with(instrument_id=inst)


def test_flatten_file_describes_resting_entry_action(tmp_path, caplog):
    from scripts import run_live_nautilus as live

    request = tmp_path / 'flatten.request'
    request.touch()
    node = Mock()
    strategy = SimpleNamespace(_config=SimpleNamespace(live_mode=True), _current_position=None,
                               _maker_drain=object(), _limit_entry=object())
    watcher = live._FlattenFileWatcherThread(node, strategy, 'BTCUSDT-PERP.BINANCE', str(request))
    with caplog.at_level('INFO'):
        assert watcher.check_once()
    node.kernel.loop.call_soon_threadsafe.assert_called_once()
    assert 'maker entry remains pending' in caplog.text
    assert 'canceling pending maker orders' not in caplog.text  # Callback has not run.
    assert 'nothing to flatten' not in caplog.text


@pytest.mark.parametrize('code,msg', [(-2019, 'Margin is insufficient.'), (-4164, 'MIN_NOTIONAL'),
                                     (-5022, 'GTX_ORDER_REJECT'), (-1111, 'BAD_PRECISION'),
                                     (-1013, 'INVALID_MESSAGE'), (-4003, 'QTY_LESS_THAN_ZERO')])
def test_definitive_submit_rejection_reaches_fsm(code, msg):
    from nautilus_trader.core.uuid import UUID4
    from nautilus_trader.live.reconciliation import create_order_rejected_event
    from nautilus_trader.model.events import OrderRejected
    from nautilus_trader.model.identifiers import AccountId
    from nautilus_trader.test_kit.providers import TestInstrumentProvider
    from nautilus_trader.test_kit.stubs.events import TestEventStubs
    from nautilus_trader.test_kit.stubs.execution import TestExecStubs
    from scripts import run_live_nautilus as live

    order = TestExecStubs.limit_order(instrument=TestInstrumentProvider.btcusdt_perp_binance(), post_only=True)
    account = AccountId('BINANCE-001')
    order.apply(TestEventStubs.order_submitted(order, account_id=account))
    entry = SimpleNamespace(order=order, submit_status_unknown=False)
    strategy = SimpleNamespace(_limit_entry=entry, _hold_unknown_live_limit_entry=lambda _: setattr(entry, 'submit_status_unknown', True))
    engine = SimpleNamespace(_handle_event_with_tracking=order.apply, _reconcile_order_report=Mock())
    live._install_live_maker_rejection_guard(engine, strategy)
    if code == -5022:
        engine._handle_event_with_tracking(create_order_rejected_event(order=order, ts_now=1, reason='UNKNOWN'))
        assert entry.submit_status_unknown and not order.is_closed
    engine._handle_event_with_tracking(OrderRejected(
        order.trader_id, order.strategy_id, order.instrument_id, order.client_order_id, account,
        str(dict(code=code, msg=msg)), UUID4(), 2, 2, due_post_only=code == -5022,
    ))
    assert order.status.name == 'REJECTED'


def test_flatten_with_lone_protection_does_not_claim_cancel(tmp_path, caplog):
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    from scripts import run_live_nautilus as live

    path = tmp_path / 'flatten.request'
    path.touch()
    strategy = SimpleNamespace(_config=SimpleNamespace(live_mode=True), _maker_drain=object(),
                               _current_position=None, _limit_entry=None, _pending_native_entry=None,
                               _native_open_trade=None, has_open_protective_orders=lambda: True, cancel_order=Mock())
    strategy.request_maker_flatten = YAMLSignalStrategy.request_maker_flatten.__get__(strategy)
    node = Mock()
    node.kernel.loop.call_soon_threadsafe.side_effect = lambda cb, *args: cb(*args)
    watcher = live._FlattenFileWatcherThread(node, strategy, 'BTCUSDT-PERP.BINANCE', str(path))
    with caplog.at_level('INFO'):
        assert watcher.check_once()
    assert watcher.last_result == 'pending'
    assert 'nothing to flatten' not in caplog.text
    assert 'canceling pending maker orders' not in caplog.text or strategy.cancel_order.called
    assert 'protective orders remain pending' in caplog.text
    strategy.cancel_order.assert_not_called()


@pytest.mark.parametrize('submit_reason', ["{'code': -1007, 'msg': 'Timeout'}", 'network disconnected'])
@pytest.mark.parametrize('lookup_code', [-2013, -1021, None])
def test_unknown_gtx_waits_for_definitive_absent_order_lookup(submit_reason, lookup_code):
    from nautilus_trader.adapters.binance.http.error import BinanceClientError
    from nautilus_trader.core.uuid import UUID4
    from nautilus_trader.model.events import OrderRejected
    from nautilus_trader.model.identifiers import AccountId
    from nautilus_trader.test_kit.providers import TestInstrumentProvider
    from nautilus_trader.test_kit.stubs.events import TestEventStubs
    from nautilus_trader.test_kit.stubs.execution import TestExecStubs
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    from scripts import run_live_nautilus as live

    order = TestExecStubs.limit_order(instrument=TestInstrumentProvider.btcusdt_perp_binance(), post_only=True)
    account = AccountId('BINANCE-001')
    order.apply(TestEventStubs.order_submitted(order, account_id=account))
    entry = SimpleNamespace(order=order, submit_status_unknown=False, alert_name='entry')
    strategy = SimpleNamespace(_limit_entry=entry, _limit_entry_stats=SimpleNamespace(post_only_rejected=0),
                               clock=SimpleNamespace(timer_names=[], timestamp_ns=lambda: 1))
    strategy._finish_limit_entry = YAMLSignalStrategy._finish_limit_entry.__get__(strategy)

    def forward(event):
        order.apply(event)
        YAMLSignalStrategy._limit_entry_terminal(strategy, event, 'rejected')

    def hold(_):
        entry.submit_status_unknown = True

    strategy._hold_unknown_live_limit_entry = hold
    strategy.query_order = Mock()
    failure = (BinanceClientError(400, {'code': lookup_code, 'msg': 'lookup failure'}, {})
               if lookup_code is not None else TimeoutError('lookup timed out'))
    http_query = AsyncMock(side_effect=failure)
    account_api = SimpleNamespace(query_order=http_query)
    loop = Mock()
    loop.time.return_value = 10.
    engine = SimpleNamespace(_handle_event_with_tracking=forward, _reconcile_order_report=Mock(), _loop=loop)
    status_command = SimpleNamespace(client_order_id=order.client_order_id, venue_order_id=None,
                                     instrument_id=order.instrument_id)
    reject = OrderRejected(order.trader_id, order.strategy_id, order.instrument_id, order.client_order_id,
                           account, submit_reason, UUID4(), 2, 2)

    async def submit(_command):
        engine._handle_event_with_tracking(reject)
        assert entry.submit_status_unknown and order.status.name == 'SUBMITTED'
        loop.time.return_value = 20.  # Even a late lookup is too early if submit is still in flight.
        assert await client.generate_order_status_report(status_command) is None
        assert strategy._limit_entry is entry and not order.is_closed
        loop.call_later.assert_not_called()

    client = SimpleNamespace(_http_account=account_api, _recv_window=5000, _max_retries=1, _submit_order=submit,
                             _generate_order_status_retries={}, _log=Mock(), generate_order_rejected=Mock())
    client.generate_order_status_report = BinanceCommonExecutionClient.generate_order_status_report.__get__(client)
    live._install_live_maker_rejection_guard(engine, strategy, binance_client=client)
    asyncio.run(client._submit_order(SimpleNamespace(order=order)))
    assert asyncio.run(client.generate_order_status_report(status_command)) is None
    assert strategy._limit_entry is entry and not order.is_closed
    delay, callback, *args = loop.call_later.call_args.args
    assert delay >= 5.
    loop.time.return_value += delay
    callback(*args)
    strategy.query_order.assert_called_once_with(order)
    assert asyncio.run(client.generate_order_status_report(status_command)) is None
    assert http_query.await_count == 3
    for call in http_query.await_args_list:
        assert call.kwargs['orig_client_order_id'] == order.client_order_id.value
    client.generate_order_rejected.assert_not_called()
    if lookup_code == -2013:
        assert strategy._limit_entry is None and order.status.name == 'REJECTED'
    else:
        assert strategy._limit_entry is entry and order.status.name == 'SUBMITTED'


def test_late_absence_requires_matching_original_client_id():
    from nautilus_trader.adapters.binance.http.error import BinanceClientError
    from nautilus_trader.model.identifiers import AccountId, ClientOrderId, VenueOrderId
    from nautilus_trader.test_kit.providers import TestInstrumentProvider
    from nautilus_trader.test_kit.stubs.events import TestEventStubs
    from nautilus_trader.test_kit.stubs.execution import TestExecStubs
    from scripts import run_live_nautilus as live

    order = TestExecStubs.limit_order(instrument=TestInstrumentProvider.btcusdt_perp_binance(), post_only=True)
    order.apply(TestEventStubs.order_submitted(order, account_id=AccountId("BINANCE-001")))
    entry = SimpleNamespace(order=order, submit_status_unknown=True)
    strategy = SimpleNamespace(_limit_entry=entry, clock=SimpleNamespace(timestamp_ns=lambda: 3))
    loop = Mock()
    loop.time.return_value = 10.
    engine = SimpleNamespace(_loop=loop, _handle_event_with_tracking=order.apply, _reconcile_order_report=Mock())
    query = AsyncMock(side_effect=BinanceClientError(400, {"code": -2013, "msg": "Order does not exist."}, {}))
    client = SimpleNamespace(
        _http_account=SimpleNamespace(query_order=query), _recv_window=7500, _submit_order=AsyncMock(),
        _max_retries=3, _generate_order_status_retries={}, _log=Mock(),
    )
    client.generate_order_status_report = BinanceCommonExecutionClient.generate_order_status_report.__get__(client)
    live._install_live_maker_rejection_guard(engine, strategy, binance_client=client)
    asyncio.run(client._submit_order(SimpleNamespace(order=order)))

    def lookup(cid, venue=None):
        cmd = SimpleNamespace(instrument_id=order.instrument_id, client_order_id=cid, venue_order_id=venue)
        assert asyncio.run(client.generate_order_status_report(cmd)) is None

    loop.time.return_value = 18.499
    lookup(order.client_order_id)
    assert not order.is_closed
    loop.time.return_value = 18.5
    lookup(ClientOrderId("OTHER-ENTRY"))
    lookup(order.client_order_id, VenueOrderId("1234"))
    assert not order.is_closed
    lookup(order.client_order_id)
    assert order.status.name == "REJECTED"


class _GateInjected(Exception):
    pass


@pytest.mark.parametrize('stop_at', ['environment', 'enable', 'evidence', 'confirm',
                                     'reduce_only', 'dirty_venue', 'market_dirty_venue', 'dry_run'])
def test_mainnet_maker_uses_existing_gates_in_order(tmp_path, monkeypatch, caplog, capsys, stop_at):
    from nautilus_trader.live import node
    from backend_nautilus.live import execution_gate as gates
    from backend_nautilus.tests.test_mainnet_execution_gate import _positive_sessions, _write_evidence
    from scripts import run_live_nautilus as live

    _save(tmp_path, '{}' if stop_at == 'market_dirty_venue' else
          '{entry_order: limit, entry_offset_bps: 10, entry_timeout_seconds: 4}')
    evidence = _write_evidence(tmp_path, _positive_sessions(1))
    for key, value in {
        'BINANCE_API_KEY': 'fake-key', 'BINANCE_API_SECRET': 'fake-secret',
        'MAINNET_EXEC_ENABLED': 'false' if stop_at == 'enable' else 'true',
        'MAINNET_EVIDENCE_PATH': str(tmp_path / 'missing.json' if stop_at == 'evidence' else evidence),
        'MAINNET_MIN_TESTNET_SESSIONS': '1', 'MAINNET_CONFIRM_TOKEN': 'fake-token',
        'MAINNET_MAX_POSITION_USDT': '1000', 'MAINNET_MAX_DAILY_LOSS_USDT': '25',
        'MAINNET_MAX_LEVERAGE': '5',
        'MAINNET_USE_REDUCE_ONLY': 'false' if stop_at == 'reduce_only' else 'true',
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv('MAINNET_EXEC_DRY_RUN', raising=False)
    if stop_at in ('reduce_only', 'dirty_venue', 'market_dirty_venue'):
        monkeypatch.setenv('MAINNET_EXEC_DRY_RUN', 'false')
    monkeypatch.delenv('MAINNET_EVIDENCE_MAX_AGE_DAYS', raising=False)
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'candidate',
                        '--strategies-dir', str(tmp_path), '--session-id', 'mock-maker-gates',
                        '--real', '--confirm-mainnet', 'wrong' if stop_at == 'confirm' else 'fake-token'])
    for name in ('_load_dotenv', '_precheck_market_data_or_exit', '_reject_replay_only_depth_live',
                 '_check_live_feed_coverage', '_check_mainnet_testnet_key_collision',
                 '_check_latency_receipt', '_check_robustness_receipt'):
        monkeypatch.setattr(live, name, lambda *_a, **_kw: None)
    monkeypatch.setattr(live, '_resolve_session_paths', lambda *_: ('state', 'snapshot', 'tmp', 'stop'))
    monkeypatch.setattr(live, '_resolve_flatten_file', lambda *_: 'flatten')
    monkeypatch.setattr(live, '_read_crash_recovery_state', lambda *_: {'capital': 10000.})
    monkeypatch.setattr(live, '_layering_actor_needed', lambda *_a, **_kw: False)
    monkeypatch.setattr(live, '_resolve_session_start_equity', lambda *_: 10000.)
    seen = []

    def venue_precheck(_key, _secret, env):
        assert stop_at in ('dirty_venue', 'market_dirty_venue') and env is BinanceEnvironment.LIVE
        seen.append('venue')
        return 'venue has 1 open order(s), 0 open algo order(s) and 0 open position(s) for BTCUSDT'

    monkeypatch.setattr(live, '_native_bracket_venue_precheck', venue_precheck)
    assert_safe, validate, confirm = (gates.assert_mainnet_safe, gates.validate_mainnet_evidence,
                                      gates.check_mainnet_confirm_token)

    def assert_safe_spy(env, *args):
        seen.append('assert_mainnet_safe')
        assert env is BinanceEnvironment.LIVE
        assert_safe(BinanceEnvironment.TESTNET if stop_at == 'environment' else env, *args)

    def validate_spy(*args):
        seen.append('evidence')
        return validate(*args)

    def confirm_spy(*args):
        seen.append('confirm')
        return confirm(*args)

    class Config:
        @property
        def execution_gate(self):
            pytest.fail('order access before gate injection')

        @execution_gate.setter
        def execution_gate(self, gate):
            seen.append('dry_run')
            assert gate.enabled and gate.dry_run
            assert not gate.allow_entry(symbol='BTCUSDT-PERP.BINANCE', notional_usdt=500.,
                                        leverage=5, current_equity=10000.)

            class DryRunProbe(_LiveProbe):
                execution_gate = gate
                capture = []

            r = _run([(0, 50_000., 1.), (1, 49_949., .010), (5, 50_000., 1.)],
                     brackets=False, probe_type=DryRunProbe)
            assert DryRunProbe.capture == []
            assert r.orders == {} and r.net == 0
            assert r.snapshots[-1][1:] == (0, 0, None, False)
            raise _GateInjected

    def build_strategy(**kwargs):
        entry, = kwargs['preloaded_strategies'].values()
        assert entry.execution.entry_order == ('market' if stop_at == 'market_dirty_venue' else 'limit')
        return [], SimpleNamespace(_config=Config())

    class MockNode:
        def __init__(self, *, config):
            seen.append('node')

        def add_data_client_factory(self, *_):
            pass

        def add_exec_client_factory(self, *_):
            pass

        def build(self):
            pass

    monkeypatch.setattr(gates, 'assert_mainnet_safe', assert_safe_spy)
    monkeypatch.setattr(gates, 'validate_mainnet_evidence', validate_spy)
    monkeypatch.setattr(gates, 'check_mainnet_confirm_token', confirm_spy)
    monkeypatch.setattr(live, '_build_actors_and_strategy', build_strategy)
    monkeypatch.setattr(node, 'TradingNode', MockNode)
    if stop_at == 'dry_run':
        with pytest.raises(_GateInjected):
            live.main()
        assert seen == ['assert_mainnet_safe', 'evidence', 'confirm', 'node', 'dry_run']
    else:
        with pytest.raises(SystemExit) as exc:
            live.main()
        assert exc.value.code == 2
        steps, message = {
            'environment': ([], 'expected LIVE/mainnet'),
            'enable': ([], "MAINNET_EXEC_ENABLED is not 'true'"),
            'evidence': (['evidence'], 'evidence gate failed'),
            'confirm': (['evidence', 'confirm'], '--confirm-mainnet does not match'),
            'reduce_only': (['evidence', 'confirm'], 'MAINNET_USE_REDUCE_ONLY=false is refused'),
            'dirty_venue': (['evidence', 'confirm', 'venue'], 'venue has 1 open order(s)'),
            'market_dirty_venue': (['evidence', 'confirm', 'venue'], 'venue has 1 open order(s)'),
        }[stop_at]
        assert seen == ['assert_mainnet_safe', *steps]
        assert message in caplog.text + capsys.readouterr().err
