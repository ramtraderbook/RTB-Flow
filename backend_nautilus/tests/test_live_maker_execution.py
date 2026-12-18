"""Offline live maker checks: real strategy orders, real gate logic, no venue I/O."""

import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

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


def test_operator_flatten_cancels_a_resting_entry_even_while_flat():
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


class _GateInjected(Exception):
    pass


@pytest.mark.parametrize('stop_at', ['environment', 'enable', 'evidence', 'confirm',
                                     'reduce_only', 'dirty_venue', 'dry_run'])
def test_mainnet_maker_uses_existing_gates_in_order(tmp_path, monkeypatch, caplog, capsys, stop_at):
    from nautilus_trader.live import node
    from backend_nautilus.live import execution_gate as gates
    from backend_nautilus.tests.test_mainnet_execution_gate import _positive_sessions, _write_evidence
    from scripts import run_live_nautilus as live

    _save(tmp_path, '{entry_order: limit, entry_offset_bps: 10, entry_timeout_seconds: 4}')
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
    if stop_at in ('reduce_only', 'dirty_venue'):
        monkeypatch.setenv('MAINNET_EXEC_DRY_RUN', 'false')
    monkeypatch.delenv('MAINNET_EVIDENCE_MAX_AGE_DAYS', raising=False)
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'candidate',
                        '--strategies-dir', str(tmp_path), '--session-id', 'mock-maker-gates',
                        '--real', '--confirm-mainnet', 'wrong' if stop_at == 'confirm' else 'fake-token'])
    for name in ('_load_dotenv', '_precheck_market_data_or_exit', '_reject_replay_only_depth_live',
                 '_check_live_feed_coverage', '_check_mainnet_testnet_key_collision'):
        monkeypatch.setattr(live, name, lambda *_a, **_kw: None)
    monkeypatch.setattr(live, '_resolve_session_paths', lambda *_: ('state', 'snapshot', 'tmp', 'stop'))
    monkeypatch.setattr(live, '_resolve_flatten_file', lambda *_: 'flatten')
    monkeypatch.setattr(live, '_read_crash_recovery_state', lambda *_: {'capital': 10000.})
    monkeypatch.setattr(live, '_layering_actor_needed', lambda *_a, **_kw: False)
    monkeypatch.setattr(live, '_resolve_session_start_equity', lambda *_: 10000.)
    seen = []

    def venue_precheck(_key, _secret, env):
        assert stop_at == 'dirty_venue' and env is BinanceEnvironment.LIVE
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
        assert entry.execution.entry_order == 'limit'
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
            'reduce_only': (['evidence', 'confirm'], 'Maker execution requires reduce-only exits.'),
            'dirty_venue': (['evidence', 'confirm', 'venue'], 'Maker execution refused: venue has 1 open order(s)'),
        }[stop_at]
        assert seen == ['assert_mainnet_safe', *steps]
        assert message in caplog.text + capsys.readouterr().err
