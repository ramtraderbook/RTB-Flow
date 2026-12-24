"""Maker entry lifecycle through real Nautilus matching (only the signal is stubbed)."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
import json
import logging
from types import SimpleNamespace

import pytest
from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.data import Bar, BarType, QuoteTick, TradeTick
from nautilus_trader.model.enums import AggressorSide, OrderSide
from nautilus_trader.model.identifiers import TradeId, TraderId
from nautilus_trader.model.objects import Price, Quantity

from backend_nautilus.backtest.config import BacktestConfig
from backend_nautilus.backtest.metrics import BacktestMetrics
from backend_nautilus.data.catalog_helpers import INSTRUMENT_ID, make_instrument
from backend_nautilus.registry.adapter import RegistryAdapter
from backend_nautilus.signals.execution_config import ExecutionConfig
from backend_nautilus.signals.exit_manager import ExitConfig, ExitManager
from backend_nautilus.signals.models import Signal, SignalType
from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig
from scripts.run_backtest_nautilus import (
    _add_replay_trade_batch, _annotate_native_execution_metrics, _build_replay_venue_kwargs, _finish_replay,
)

_START = 1_700_000_000_000_000_000
_BAR = BarType.from_str(f'{INSTRUMENT_ID}-5-MINUTE-LAST-EXTERNAL')


class _Probe(YAMLSignalStrategy):
    def __init__(self, *, short, market, brackets, offset, evaluations, legacy_exit, tp1_pct, tp_post_only):
        super().__init__(YAMLSignalStrategyConfig(
            strategies_dir='', registry=RegistryAdapter(), execution_mode='nautilus_trade_fill',
            backtest_config=BacktestConfig(strategy_file='', initial_capital=10_000.),
        ))
        self._native_bracket_exits = brackets
        self._instrument_id = INSTRUMENT_ID
        self._strategies = {'s': SimpleNamespace(
            enabled=True, cooldown_seconds=300, max_daily_trades=1, allowed_market_modes=None,
            exit_conditions=[],
            stop_loss=SimpleNamespace(type='fixed_pct'),
            execution=ExecutionConfig(
                entry_order='market' if market else 'limit',
                entry_offset_bps=0. if market else offset,
                entry_timeout_seconds=None if market else 4,
                tp_order='limit_post_only' if tp_post_only else 'limit',
            ),
        )}
        self._context = SimpleNamespace(is_valid=lambda _: True, is_stale=lambda _: False)
        self.kind = SignalType.SHORT if short else SignalType.LONG
        self.sl, self.tp = (51_000., 49_000.) if short else (49_000., 51_000.)
        self._trigger_evaluator = SimpleNamespace(evaluate_strategy=lambda *_: SimpleNamespace(
            signal=self.kind.value, stop_loss_price=self.sl,
        ))
        self.evaluations = evaluations
        self.legacy_exit = legacy_exit
        self.tp1_pct = tp1_pct
        self.snapshots = []
        self.protection_accepted = []
        self.protection_updates = []

    def _get_current_price(self):
        return 50_000.04

    def _create_signal(self, strategy, evaluation, price, now_ms):
        return Signal(type=self.kind, strategy_name='s', timestamp=now_ms, price=price,
                      stop_loss=self.sl, take_profit=self.tp, position_size_pct=10.,
                      take_profit_2=52_000. if self.tp1_pct < 100. else None)

    def _load_exit_config(self, strategy):
        return ExitConfig(tp1_close_pct=self.tp1_pct)

    def _native_entry_quantity(self, sig, price):
        return .010

    def on_start(self):
        self._require_maker_replay_feed(self._strategies.values())
        self.subscribe_trade_ticks(INSTRUMENT_ID)
        if self.legacy_exit is not None:
            self._bar_type_5m = _BAR
            self._exit_manager = ExitManager(self._config.registry)
            self.subscribe_bars(_BAR)

    def on_order_accepted(self, event):
        super().on_order_accepted(event)
        order = self.cache.order(event.client_order_id)
        if order.is_reduce_only and order.tags:
            self.protection_accepted.append((order.tags[0], float(order.quantity)))

    def on_order_updated(self, event):
        super().on_order_updated(event)
        order = self.cache.order(event.client_order_id)
        if order.is_reduce_only and order.tags:
            self.protection_updates.append((event.ts_event - _START, order.tags[0], float(event.quantity)))

    def on_order_modify_rejected(self, event):
        super().on_order_modify_rejected(event)
        self.protection_updates.append((event.ts_event - _START, event.reason))

    def on_trade_tick(self, tick):
        super().on_trade_tick(tick)
        second = (tick.ts_event - _START) // 1_000_000_000
        if second in self.evaluations:
            self._evaluate(tick.ts_event // 1_000_000)
        if second == self.legacy_exit:
            self._config.registry.set('ohlcv_close', float(tick.price))
        self.snapshots.append((second, len(self.signals), self._daily_count.get('s', 0),
                               self._last_signal_time.get('s'), self._current_position is not None))


def _run(tape, *, short=False, market=False, brackets=True, offset=10., evaluations=(0,),
         cancel_ms=0., insert_ms=0., base_ms=0., legacy_exit=None, tp1_pct=100., tp_post_only=False,
         probe_type=_Probe, start_ns=_START, cli_eof=False, limit_fill_rule='cross'):
    probe = probe_type(short=short, market=market, brackets=brackets, offset=offset,
                   evaluations=evaluations, legacy_exit=legacy_exit, tp1_pct=tp1_pct,
                   tp_post_only=tp_post_only)
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId('LIMIT-TEST-001'), logging=LoggingConfig(bypass_logging=True),
    ))
    args = SimpleNamespace(latency_ms=base_ms, insert_latency_ms=insert_ms, cancel_latency_ms=cancel_ms,
                           verbose=False, capital=10_000., leverage=5,
                           execution_mode='nautilus_trade_fill', prob_fill_on_limit=None,
                           prob_slippage=None, fill_model_seed=42)
    try:
        rule = None if market and not tp_post_only else limit_fill_rule
        engine.add_venue(**_build_replay_venue_kwargs(args, rule))
        instrument = make_instrument(maker_fee=.0002, taker_fee=.00055)
        engine.add_instrument(instrument)
        engine.add_strategy(probe)
        data = []
        for i, (second, price, size) in enumerate(tape):
            ts = start_ns + second * 1_000_000_000
            quote_size = Quantity.from_str(f'{1. if market else size:.3f}')
            if brackets and not cli_eof and rule is None:
                data.append(QuoteTick(INSTRUMENT_ID, Price.from_str(f'{price:.1f}'),
                                      Price.from_str(f'{price:.1f}'), quote_size, quote_size, ts, ts))
            data.append(TradeTick(INSTRUMENT_ID, Price.from_str(f'{price:.1f}'),
                                  Quantity.from_str(f'{size:.3f}'),
                                  AggressorSide.BUYER if price > 50_000 else AggressorSide.SELLER,
                                  TradeId(f'T-{i}'), ts, ts))
            if second == legacy_exit:
                px = Price.from_str(f'{price:.1f}')
                data.append(Bar(_BAR, px, px, px, px, quote_size, ts, ts))
        if cli_eof or rule is not None:
            ticks = [tick for tick in data if isinstance(tick, TradeTick)]
            _add_replay_trade_batch(engine, instrument, ticks, feed_bracket_quotes=brackets or rule is not None,
                                    maker_strategy=probe if rule is not None else None)
            bars = [bar for bar in data if isinstance(bar, Bar)]
            if bars:
                engine.add_data(bars, sort=False)
            engine.sort_data()
            engine.run(streaming=cli_eof)
            if cli_eof:
                engine.clear_data()
                _finish_replay(engine, probe, instrument, tape[-1][1], ts,
                               maker_enabled=probe._uses_limit_execution(), latency_args=args)
        else:
            engine.add_data(data)
            engine.run()
        orders = {}
        order_prices = {}
        signed_fills = {}
        for order in engine.cache.orders():
            role = (order.tags or ['other'])[0].removeprefix('RTB-LEG:')
            orders.setdefault(role, []).append((order.status.name, float(order.quantity),
                                                float(order.filled_qty), order.is_reduce_only,
                                                order.is_post_only, order.time_in_force.name))
            signed_fills.setdefault(role, []).append(
                float(order.filled_qty) * (1 if order.side == OrderSide.BUY else -1)
            )
            if hasattr(order, 'price'):
                order_prices.setdefault(role, []).append(float(order.price))
        rows = probe.native_trades_for_metrics()
        closed = [t for t in rows if t['status'] == 'CLOSED']
        metrics = BacktestMetrics.calculate_from_event_ledger(closed, 10_000., [])
        _annotate_native_execution_metrics(metrics, rows, len(closed), strategy=probe)
        return SimpleNamespace(rows=rows, metrics=metrics, orders=orders, order_prices=order_prices,
                               signed_fills=signed_fills,
                               ledger=probe.native_trade_history,
                               net=float(probe.portfolio.net_position(INSTRUMENT_ID)),
                               snapshots=probe.snapshots, followups=getattr(probe, 'followups', None),
                               protection_accepted=probe.protection_accepted,
                               protection_updates=probe.protection_updates)
    finally:
        engine.dispose()


def _bytes(result):
    # Native position and order IDs in the strategy ledger are deterministic.
    return json.dumps([result.rows, result.metrics], default=str, sort_keys=True).encode()


@pytest.mark.parametrize('short', [False, True])
def test_limit_entry_cross_and_protected_exit(short):
    cross = 50_051. if short else 49_949.
    touch = 50_050.1 if short else 49_950.
    exit_price = 48_999.
    r = _run([(0, 50_000., 1.), (1, touch, 1.), (2, cross, .003),
              (3, cross, .007), (5, exit_price, 1.), (6, exit_price, 1.)], short=short)
    assert r.snapshots[1] == (1, 0, 0, None, False)
    assert r.snapshots[2] == (2, 1, 1, (_START // 1_000_000) + 2_000, True)
    assert r.orders['entry'] == [('FILLED', .01, .01, False, True, 'GTC')]
    assert r.protection_accepted == [('RTB-LEG:stop_loss', .003), ('RTB-LEG:take_profit_1', .003)]
    assert r.orders['stop_loss'][0][1] == .01
    assert r.orders['take_profit_1'][0][1] == .01
    assert r.orders['take_profit_1' if short else 'stop_loss'][0][2] == .01
    assert r.rows[0]['entry_price'] == pytest.approx(touch)
    assert r.rows[0]['entry_fee'] == pytest.approx(touch * .01 * .0002, abs=1e-8)
    assert r.metrics['limit_entry']['filled'] == 1
    assert r.metrics['limit_entry']['partially_filled'] == 1


@pytest.mark.parametrize('qty', [0., .003, .010])
def test_limit_entry_eof_terminal_cancel_without_strategy_callback(qty):
    tape = [(0, 50_000., 1.), (1, 49_949., qty) if qty else (1, 50_000., 1.)]
    result = _run(tape)
    assert result.net == 0.
    assert result.orders['entry'] == [
        ('FILLED' if qty == .010 else 'CANCELED', .010, qty, False, True, 'GTC'),
    ]
    assert result.signed_fills['entry'] == [qty]
    stats = result.metrics['limit_entry']
    assert (stats['filled'], stats['partially_filled'], stats['cancelled_on_timeout']) == (
        int(qty > 0), int(0 < qty < .010), 0,
    )
    if qty:
        eof_role, = [role for role in result.orders if role.startswith('RTB-MAKER-EOF:')]
        assert result.orders[eof_role] == [('FILLED', qty, qty, True, False, 'GTC')]
        assert result.signed_fills[eof_role] == [-qty]
        for protection in ('stop_loss', 'take_profit_1'):
            assert result.orders[protection] == [('CANCELED', qty, 0., True, False, 'GTC')]
        row, = result.rows
        assert (row['status'], row['exit_source'], row['entry_quantity'], row['pnl_net']) == (
            'CLOSED', 'native_end_of_data_synthetic', qty, None,
        )
        ledger_row, = result.ledger
        assert ledger_row['exit_reason'] == 'END_OF_DATA'
        assert ledger_row.get('exit_fill_quantity') is None
    else:
        assert list(result.orders) == ['entry']
        assert result.rows == result.ledger == []
    repeat = _run(tape)
    assert _bytes(result) == _bytes(repeat)
    assert (result.orders, result.signed_fills, result.net) == (repeat.orders, repeat.signed_fills, repeat.net)


@pytest.mark.parametrize('qty', [0., .003])
def test_limit_entry_eof_delayed_cancel_remains_invalid(qty):
    tape = [(0, 50_000., 1.), (1, 49_949., qty) if qty else (1, 50_000., 1.)]
    with pytest.raises(RuntimeError, match='Maker lifecycle did not drain before replay end: maker entry missing or not terminal'):
        _run(tape, cancel_ms=2000.)


@pytest.mark.parametrize('thin_tp', [False, True])
def test_cli_eof_does_not_invent_maker_liquidity(thin_tp):
    tape = [(0, 50000, 1), (1, 49949, .010 if thin_tp else .003)]
    if thin_tp:
        tape.append((2, 51010, .001))
    result = _run(tape, cli_eof=True)
    assert result.signed_fills['entry'] == [.010 if thin_tp else .003]
    assert result.signed_fills['take_profit_1'] == [-.001 if thin_tp else 0.]
    residual, = [row for row in result.rows if row['exit_source'] == 'native_end_of_data_synthetic']
    eof_role, = [role for role in result.orders if role.startswith('RTB-MAKER-EOF:')]
    assert result.signed_fills[eof_role] == [-(.009 if thin_tp else .003)]
    assert result.net == 0.
    assert residual['pnl_net'] is None
    assert result.metrics['total_pnl'] == 0.


_PRE_ENTRY_EXTREME_TAPE = [(0, 50000, 1), (1, 51010, 1), (2, 49949, .010),
                          (3, 49960, 1), (4, 48980, 1), (6, 50000, 1)]


class _PreEntryExtremeProbe(_Probe):
    def on_bar(self, bar):
        super().on_bar(Bar(bar.bar_type, Price.from_str('50000.0'), Price.from_str('51010.0'),
                           Price.from_str('49949.0'), bar.close, bar.volume, bar.ts_event, bar.ts_init))

    def _load_exit_config(self, strategy):
        return ExitConfig(tp1_close_pct=100., trailing_enabled=True, trailing_type='breakeven')


def test_native_trailing_ignores_pre_entry_bar_extreme():
    result = _run(_PRE_ENTRY_EXTREME_TAPE, legacy_exit=3, probe_type=_PreEntryExtremeProbe)
    row, = result.rows
    assert row['exit_reason'] == 'stop_loss'
    assert row['exit_fill_time_ms'] == _START // 1_000_000 + 4000


@pytest.mark.parametrize('short', [False, True])
@pytest.mark.parametrize('breach_after_fill', [False, True])
def test_legacy_replay_uses_only_post_fill_bar_extremes(short, breach_after_fill):
    class EntryBar(_Probe):
        def on_bar(self, bar):
            high, low = (52000., 48900.)
            super().on_bar(Bar(bar.bar_type, Price.from_str('50000.0'),
                               Price.from_str(f'{high:.1f}'), Price.from_str(f'{low:.1f}'),
                               bar.close, bar.volume, bar.ts_event, bar.ts_init))

    pre_tp, cross, post_stop = (48900., 50051., 52000.) if short else (52000., 49949., 48900.)
    # Submit only after the pre-fill extremes: otherwise the pre-fill stop
    # observation would itself cross the resting entry.
    tape = [(0, pre_tp, 1.), (1, post_stop, 1.), (2, 50000., 1.), (3, cross, .010),
            (4, post_stop if breach_after_fill else 50000., 1.),
            (5, 50000., 1.), (6, 50000., 1.)]
    r = _run(tape, short=short, brackets=False, evaluations=(2,), legacy_exit=5,
             probe_type=EntryBar, cli_eof=True)
    row, = r.rows
    assert row['exit_reason'] == ('stop_loss' if breach_after_fill else 'END_OF_DATA')
    assert r.net == 0.
    assert 'stop_loss' not in r.orders  # No native STOP_MARKET in this lane.
    if breach_after_fill:
        assert row['exit_time'] >= _START + 5_000_000_000
    else:
        assert row['exit_source'] == 'native_end_of_data_synthetic'
        assert row['pnl_net'] is None
        assert r.metrics['total_pnl'] == 0.


@pytest.mark.parametrize('favorable_tick_after_fill', [False, True])
def test_legacy_maker_trailing_uses_post_fill_watermark(favorable_tick_after_fill):
    class Trailing(_Probe):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.tp = 53000.

        def on_bar(self, bar):
            super().on_bar(Bar(bar.bar_type, Price.from_str('51200.0'), Price.from_str('51200.0'),
                               Price.from_str('49890.0'), bar.close, bar.volume, bar.ts_event, bar.ts_init))

        def _load_exit_config(self, strategy):
            return ExitConfig(trailing_enabled=True, trailing_type='breakeven', trailing_activation_rr=1.)

    tape = [(0, 51200., 1.), (1, 50000., 1.), (2, 49949., .010),
            (3, 51200. if favorable_tick_after_fill else 50000., 1.),
            (4, 49890., 1.), (5, 49890., 1.)]
    r = _run(tape, brackets=False, evaluations=(1,), legacy_exit=4, probe_type=Trailing, cli_eof=True)
    row, = r.rows
    assert row['exit_reason'] == ('trailing_stop' if favorable_tick_after_fill else 'END_OF_DATA')
    assert r.net == 0.


@pytest.mark.parametrize('rule,entry_second', [('cross', 2), ('touch', 1)])
def test_legacy_replay_does_not_fill_remainder_on_off_limit_trades(rule, entry_second):
    tape = [(0, 50000, 1), (1, 49950, .003), (2, 49949, .003),
            (3, 49960, .5), (4, 49970, .5), (6, 51010, 1), (7, 51010, 1)]
    if rule == 'touch':
        tape[2] = (2, 49960, .5)
    r = _run(tape, brackets=False, legacy_exit=6, cli_eof=True, limit_fill_rule=rule)
    assert r.orders['entry'] == [('CANCELED', .01, .003, False, True, 'GTC')]
    assert r.snapshots[1][1:3] == ((1, 1) if rule == 'touch' else (0, 0))
    assert r.metrics['limit_entry']['cancelled_on_timeout'] == 1
    row, = r.rows
    assert row['entry_time'] == _START + entry_second * 1_000_000_000
    assert row['exit_reason'] == 'take_profit_1'
    assert r.net == 0.


@pytest.mark.parametrize('off_limit_second,off_limit_price', [(2, 49960), (2, 50000), (1, 49960)])
@pytest.mark.parametrize('latency', [{}, {'base_ms': 100, 'insert_ms': 100, 'cancel_ms': 100}])
def test_native_replay_does_not_fill_remainder_on_off_limit_trades(off_limit_second, off_limit_price, latency):
    # With latency, let the pending post-only entry reach the exchange on
    # an unmarketable observation before the first crossing print.
    lead = [(0, 50000, 1), (1, 50000, 1)] if latency else [(0, 50000, 1)]
    shift = int(bool(latency))
    tape = lead + [(1 + shift, 49949, .003), (off_limit_second + shift, off_limit_price, .5),
                   (3 + shift, 49970, .5), (6, 51010, 1), (7, 51010, 1)]
    result = _run(tape, cli_eof=True, **latency)
    assert result.orders['entry'] == [('CANCELED', .01, .003, False, True, 'GTC')]
    assert result.orders['take_profit_1'][0][2] == .003


def test_touch_fills_at_equality_but_does_not_reuse_the_same_thin_quote():
    result = _run([(0, 50000, 1), (1, 49950, .003), (2, 49960, .5), (6, 51010, 1)],
                  cli_eof=True, limit_fill_rule='touch')
    assert result.orders['entry'] == [('CANCELED', .01, .003, False, True, 'GTC')]
    assert result.orders['take_profit_1'][0][2] == .003


def test_limit_entry_touch_timeout_and_ignored_signal():
    r = _run([(0, 50_000., 1.), (1, 49_950., 1.), (2, 50_000., 1.),
              (5, 50_000., 1.), (6, 49_949., 1.)], evaluations=(0, 2))
    assert r.rows == []
    assert all(s[1:] == (0, 0, None, False) for s in r.snapshots)
    assert r.orders == {'entry': [('CANCELED', .01, 0., False, True, 'GTC')]}
    assert r.metrics['limit_entry'] == dict(submitted=1, filled=0, partially_filled=0,
                                          cancelled_on_timeout=1, post_only_rejected=0,
                                          ignored_signals_while_resting=1, invalid_price_rejected=0,
                                          invalid_stop_rejected=0,
                                          timeout_overflow_rejected=0)


def test_limit_entry_post_only_rejection():
    r = _run([(0, 49_999., 1.), (1, 49_999., 1.)], offset=0.)
    assert r.orders == {'entry': [('REJECTED', .01, 0., False, True, 'GTC')]}
    assert r.rows == []
    assert all(s[1:] == (0, 0, None, False) for s in r.snapshots)
    assert r.metrics['limit_entry']['post_only_rejected'] == 1


@pytest.fixture
def maker_warnings(caplog, monkeypatch):
    logger = logging.getLogger('signals.yaml_signal_strategy')
    monkeypatch.setattr(logger, 'propagate', True)
    caplog.set_level(logging.WARNING, logger=logger.name)
    return lambda: [rec.getMessage() for rec in caplog.records
                    if rec.name == logger.name and '[maker]' in rec.getMessage()]


def _assert_ingress_refused(result, counter):
    assert result.orders == {}
    assert result.signed_fills == {}
    assert result.net == 0.
    assert result.rows == result.ledger == []
    assert all(s[1:] == (0, 0, None, False) for s in result.snapshots)
    assert result.metrics['limit_entry'] == {
        'submitted': 0, 'filled': 0, 'partially_filled': 0, 'cancelled_on_timeout': 0,
        'post_only_rejected': 0, 'ignored_signals_while_resting': 0,
        'invalid_stop_rejected': int(counter == 'invalid_stop_rejected'),
        'invalid_price_rejected': int(counter == 'invalid_price_rejected'),
        'timeout_overflow_rejected': int(counter == 'timeout_overflow_rejected'),
    }


@pytest.mark.parametrize('short,limit,cross,target', [
    (False, 49_950., 49_949.9, 51_010.),
    (True, 50_050.1, 50_050.2, 48_990.),
])
@pytest.mark.parametrize('relation', ['equal', 'beyond', 'valid'])
def test_limit_entry_rounded_stop_boundary(maker_warnings, short, limit, cross, target, relation):
    # At equality the unrounded price is on the safe side in both directions.
    step = {'equal': 0., 'beyond': -.1, 'valid': .2}[relation]
    stop = round(limit + (step if short else -step), 1)

    class StopProbe(_Probe):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.sl = stop

    result = _run([(0, 50_000., 1.), (1, cross, .01), (2, target, 1.)],
                  short=short, probe_type=StopProbe)
    if relation != 'valid':
        _assert_ingress_refused(result, 'invalid_stop_rejected')
        required = 'below' if short else 'above'
        assert maker_warnings() == [
            f'[maker][s] LIMIT entry rejected: tick-rounded price {limit:.1f} '
            f'must be strictly {required} stop-loss {stop:.1f}',
        ]
    else:
        assert result.order_prices['entry'] == [limit]
        assert result.orders['entry'] == [('FILLED', .01, .01, False, True, 'GTC')]
        assert result.snapshots[1] == (1, 1, 1, _START // 1_000_000 + 1_000, True)
        assert result.rows[0]['exit_reason'] == 'take_profit_1'
        assert result.net == 0.
        assert result.metrics['limit_entry']['invalid_stop_rejected'] == 0
        assert maker_warnings() == []


class _OffTickStopProbe(_Probe):
    def __init__(self, *, short, **kwargs):
        super().__init__(short=short, **kwargs)
        self.sl = 50_020. * (1 + (.1 if short else -.1) / 100)

    def _get_current_price(self):
        return 50_020.


@pytest.mark.parametrize('short,limit,cross,target', [
    (False, 49_970., 49_969.9, 51_010.),
    (True, 50_070., 50_070.1, 48_990.),
])
def test_limit_entry_native_stop_collision(maker_warnings, short, limit, cross, target):
    result = _run([(0, 50_020., 1.), (1, cross, .01), (2, cross, 1.), (3, target, 1.)],
                  offset=9.99, short=short, probe_type=_OffTickStopProbe)
    _assert_ingress_refused(result, 'invalid_stop_rejected')
    required = 'below' if short else 'above'
    stop = 50_020. * (1 + (.1 if short else -.1) / 100)
    assert maker_warnings() == [
        f'[maker][s] LIMIT entry rejected: tick-rounded price {limit:.1f} must be strictly '
        f'{required} native stop trigger {limit:.1f} (stop-loss {stop})',
    ]


def test_limit_entry_native_stop_collision_allows_protected_retry():
    class RetryProbe(_OffTickStopProbe):
        def _evaluate(self, now_ms):
            if now_ms > _START // 1_000_000:
                self.sl = 49_960.02  # Native SL rounds to 49_960.0, now safely below entry.
            super()._evaluate(now_ms)

    tape = [(0, 50_020., 1.), (1, 49_969.9, .01), (2, 50_020., 1.), (3, 49_969.9, .003),
            (7, 50_020., 1.), (8, 49_959.9, .003), (9, 49_959.8, 1.)]

    def run():
        return _run(tape, offset=9.99, evaluations=(0, 2), probe_type=RetryProbe)

    result = run()
    assert result.snapshots[:3] == [(s, 0, 0, None, False) for s in range(3)]
    assert result.snapshots[3] == (3, 1, 1, _START // 1_000_000 + 3_000, True)
    assert result.orders == {
        'entry': [('CANCELED', .01, .003, False, True, 'GTC')],
        'stop_loss': [('FILLED', .003, .003, True, False, 'GTC')],
        'take_profit_1': [('CANCELED', .003, 0., True, False, 'GTC')],
    }
    assert result.protection_accepted == [('RTB-LEG:stop_loss', .003), ('RTB-LEG:take_profit_1', .003)]
    row, = result.rows
    assert (row['entry_quantity'], row['exit_reason'], result.net) == (.003, 'stop_loss', 0.)
    assert result.metrics['limit_entry'] == {
        'submitted': 1, 'filled': 1, 'partially_filled': 1, 'cancelled_on_timeout': 1,
        'post_only_rejected': 0, 'ignored_signals_while_resting': 0,
        'invalid_stop_rejected': 1, 'invalid_price_rejected': 0, 'timeout_overflow_rejected': 0,
    }
    repeat = run()
    assert _bytes(result) == _bytes(repeat)
    assert (result.orders, result.snapshots) == (repeat.orders, repeat.snapshots)


@pytest.mark.parametrize('overflow_ns', [-1, 0, 1])
def test_limit_entry_native_clock_deadline(maker_warnings, overflow_ns):
    timeout = 16_746_744_073
    sim_ns = (2**64 - 1) - timeout * 1_000_000_000 + overflow_ns

    class TimeoutProbe(_Probe):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._strategies['s'].execution = replace(
                self._strategies['s'].execution, entry_timeout_seconds=timeout,
            )

    result = _run([(0, 50_000., 1.), (1, 49_949., .01), (2, 51_010., 1.)],
                  start_ns=sim_ns, probe_type=TimeoutProbe)
    if overflow_ns > 0:
        _assert_ingress_refused(result, 'timeout_overflow_rejected')
        assert maker_warnings() == [
            f'[maker][s] LIMIT entry rejected: sim-time {sim_ns} ns + timeout {timeout} s '
            'exceeds the uint64 nanosecond clock range',
        ]
    else:
        assert result.orders['entry'] == [('FILLED', .01, .01, False, True, 'GTC')]
        assert result.rows[0]['exit_reason'] == 'take_profit_1'
        assert result.metrics['limit_entry']['timeout_overflow_rejected'] == 0
        assert maker_warnings() == []


def test_limit_entry_fill_during_timeout_cancel():
    # Cancel requested at t=4, reaches venue at t=7. Both fills are real exposure.
    r = _run([(0, 50_000., 1.), (2, 49_949., .002), (5, 49_949., .003),
              (8, 50_000., 1.), (9, 51_010., 1.), (10, 51_010., 1.)],
             cancel_ms=3_000.)
    assert r.orders['entry'] == [('CANCELED', .01, .005, False, True, 'GTC')]
    assert r.metrics['limit_entry']['cancelled_on_timeout'] == 1
    assert r.metrics['limit_entry']['partially_filled'] == 1
    assert r.rows[0]['entry_quantity'] == .005
    assert r.rows[0]['status'] == 'CLOSED'
    assert sum(order[2] for role, orders in r.orders.items() if role != 'entry' for order in orders) == .005
    assert r.rows[0]['exit_reason'] == 'take_profit_1'
    assert r.protection_accepted == [('RTB-LEG:stop_loss', .002), ('RTB-LEG:take_profit_1', .002)]
    assert r.orders['stop_loss'][0][1] == .005
    assert r.orders['take_profit_1'][0][1:3] == (.005, .005)


def test_limit_entry_timeout_releases_daily_and_cooldown_for_new_signal():
    r = _run([(0, 50_000., 1.), (5, 50_000., 1.), (6, 50_000., 1.),
              (7, 49_949., .010), (8, 51_010., 1.)], evaluations=(0, 6))
    assert [(status, filled) for status, _, filled, *_ in r.orders['entry']] == [
        ('CANCELED', 0.), ('FILLED', .01),
    ]
    assert r.snapshots[-1][1:4] == (1, 1, _START // 1_000_000 + 7_000)
    assert len(r.rows) == 1


def test_limit_entry_timeout_before_venue_acceptance():
    r = _run([(0, 50_000., 1.), (5, 50_000., 1.), (7, 50_000., 1.),
              (8, 50_000., 1.), (9, 49_949., 1.)], insert_ms=6_000.)
    assert r.orders == {'entry': [('CANCELED', .01, 0., False, True, 'GTC')]}
    assert r.metrics['limit_entry']['cancelled_on_timeout'] == 1
    assert r.rows == []


def test_limit_entry_tp_fires_before_remainder_timeout():
    r = _run([(0, 50_000., 1.), (1, 49_949., .003), (2, 51_010., .003),
              (3, 49_949., 1.), (5, 51_010., 1.)])
    assert r.orders['entry'] == [('CANCELED', .01, .003, False, True, 'GTC')]
    assert len(r.rows) == 1
    assert r.rows[0]['exit_reason'] == 'take_profit_1'
    assert r.orders['take_profit_1'][0][2] == .003


def test_limit_entry_growth_after_tp1_uses_opening_vwap_and_protects_remainder():
    r = _run([(0, 50_000., 1.), (1, 49_949., .006), (2, 51_010., .003),
              (3, 49_949., .004), (4, 50_000., 1.), (5, 50_000., 1.),
              (6, 52_010., 1.), (8, 52_010., 1.)], cancel_ms=3_000., tp1_pct=50.)
    assert r.orders['entry'][0][2] == .01
    assert r.orders['stop_loss'][0][1] == .007
    assert r.orders['take_profit_1'][0][1:3] == (.003, .003)
    assert r.orders['take_profit_2'][0][1:3] == (.007, .007), r.protection_updates
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'take_profit_2']
    assert [row['entry_price'] for row in r.rows] == pytest.approx([49_950., 49_950.])
    assert sum(row['entry_fee'] for row in r.rows) == pytest.approx(49_950. * .01 * .0002, abs=1e-8)


def test_limit_entry_tp2_filling_before_amend_keeps_protecting_new_exposure():
    r = _run([(0, 50_000., 1.), (1, 49_949., .006), (2, 51_010., .003),
              (3, 49_949., .004), (4, 50_000., 1.), (5, 52_010., 1.),
              (6, 52_010., 1.), (8, 52_010., 1.)], cancel_ms=3_000., tp1_pct=50.)
    assert sum(order[2] for order in r.orders['take_profit_2']) == .007
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'take_profit_2', 'take_profit_2']
    assert sum(row['entry_fee'] for row in r.rows) == pytest.approx(49_950. * .01 * .0002, abs=1e-8)


def test_limit_entry_grows_during_a_deferred_tp1_partial():
    r = _run([(0, 50_000., 1.), (1, 49_949., .006), (2, 51_010., .001),
              (3, 49_949., .004), (4, 50_000., 1.), (5, 50_000., 1.),
              (6, 51_010., 1.), (8, 52_010., 1.)], cancel_ms=3_000., tp1_pct=50.)
    assert r.orders['entry'][0][2] == .01
    assert r.orders['take_profit_1'][0][1:3] == (.005, .005), r.protection_updates
    assert r.orders['take_profit_2'][0][1:3] == (.005, .005)
    assert [row['exit_reason'] for row in r.rows] == ['take_profit_1', 'take_profit_2']


def test_limit_entry_grows_while_protection_is_in_flight():
    r = _run([(0, 50_000., 1.), (2, 50_000., 1.), (3, 49_949., .003),
              (4, 49_948., .007), (5, 50_000., 1.), (6, 51_010., 1.)], insert_ms=2_000.)
    assert r.orders['entry'][0][2] == .01
    assert r.orders['stop_loss'][0][1] == .01
    assert r.orders['take_profit_1'][0][1:3] == (.01, .01)


def test_limit_entry_gap_through_stop_on_open():
    r = _run([(0, 50_000., 1.), (1, 48_999., .003), (2, 48_998., 1.),
              (3, 49_949., 1.), (5, 50_000., 1.)])
    assert r.orders['entry'][0][0:3] == ('CANCELED', .01, .003)
    assert len(r.rows) == 1
    assert r.rows[0]['exit_reason'] == 'stop_loss'
    assert r.rows[0]['exit_price'] < 49_000.


def test_limit_entry_tp_split_after_same_tick_stop():
    class Probe(_Probe):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self._strategies['s'].cooldown_seconds = 0
            self._strategies['s'].max_daily_trades = 99
            self.splits = []

        def on_trade_tick(self, tick):
            super().on_trade_tick(tick)
            if (tick.ts_event - _START) // 1_000_000_000 in (5, 14):
                leaves = sorted(
                    (order.tags[0].removeprefix('RTB-LEG:'), float(order.leaves_qty))
                    for order in self.cache.orders_open(instrument_id=INSTRUMENT_ID)
                    if order.tags and order.tags[0].startswith('RTB-LEG:take_profit')
                )
                self.splits.append((float(self.portfolio.net_position(INSTRUMENT_ID)), leaves))

        def on_stop(self):
            assert self.splits == [
                (.004, [('take_profit_1', .002), ('take_profit_2', .002)]),
                (.006, [('take_profit_1', .003), ('take_profit_2', .003)]),
            ]
            super().on_stop()

    tape = [(0, 50000., 1.), (3, 49949., .003), (4, 49000., .004),
            (5, 50000., .004), (13, 49948., .002)]
    tape += [(s, 50000., 1.) for s in range(14, 23)]
    result = _run(tape, cancel_ms=3000., tp1_pct=50., tp_post_only=True,
                  evaluations=(0, 19), probe_type=Probe)
    assert result.net == 0.
    assert result.signed_fills['entry'] == [.009]
    assert sum(result.signed_fills['stop_loss']) == pytest.approx(-.003)


def test_limit_entry_cancels_tp_leg_whose_stop_adjusted_size_rounds_to_zero():
    class Probe(_Probe):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.residual = None
            self.tp2_shrank_to_zero = False

        def _native_entry_quantity(self, sig, price):
            return .007

        def on_position_changed(self, event):
            self.residual = float(event.quantity)
            try:
                super().on_position_changed(event)
            finally:
                self.residual = None

        def cancel_order(self, order, *args, **kwargs):
            if self.residual == .003 and order.tags == ['RTB-LEG:take_profit_2']:
                self.tp2_shrank_to_zero = True
            return super().cancel_order(order, *args, **kwargs)

        def on_stop(self):
            assert self.tp2_shrank_to_zero
            super().on_stop()

    tape = [(0, 50000., 1.), (2, 49949., .004), (3, 49000., .004),
            (5, 50000., .004), (9, 50000., 1.)]
    result = _run(tape, tp1_pct=85., tp_post_only=True, probe_type=Probe)
    assert result.net == 0.
    assert result.signed_fills['entry'] == [.007]
    assert result.signed_fills['take_profit_2'] == [0.]
    assert result.orders['take_profit_2'][0][0] == 'CANCELED'


@pytest.mark.parametrize('size,last_second,base_ms', [(1., 8, 0.), (.003, 4, 500.)])
def test_cli_maker_eof_drains_latency_without_new_liquidity(size, last_second, base_ms):
    tape = [(0, 50000., 1.), (1, 50000., 1.)]
    if base_ms:
        tape.append((2, 50000., 1.))
    tape += [(3, 49949., size)] + [(s, 50000., 1.) for s in range(4, last_second + 1)]
    latency = dict(base_ms=base_ms, insert_ms=1000., cancel_ms=1000.)
    result = _run(tape, cli_eof=True, **latency)
    qty = min(size, .010)
    eof_role, = [role for role in result.orders if role.startswith('RTB-MAKER-EOF:')]
    assert result.signed_fills == {
        'entry': [qty], 'stop_loss': [0.], 'take_profit_1': [0.], eof_role: [-qty],
    }
    assert result.orders['entry'][0][0] == ('FILLED' if qty == .010 else 'CANCELED')
    assert result.orders['stop_loss'][0][0] == result.orders['take_profit_1'][0][0] == 'CANCELED'
    assert result.net == 0.
    row, = result.rows
    assert (row['exit_source'], row['pnl_net']) == ('native_end_of_data_synthetic', None)
    assert result.metrics['total_pnl'] == 0.
    assert len(result.snapshots) == len(tape)
    assert _bytes(result) == _bytes(_run(tape, cli_eof=True, **latency))


@pytest.mark.parametrize('short, price, rounded', [
    (False, 0.01, '0.0'), (False, 100., '99.9'), (True, 1e9, '1001000000.0'),
])
def test_limit_entry_price_out_of_range(maker_warnings, short, price, rounded):
    class Probe(_Probe):
        def _get_current_price(self):
            return price

    result = _run([(0, 50000., 1.), (1, 50000., 1.)], short=short, probe_type=Probe)
    _assert_ingress_refused(result, 'invalid_price_rejected')
    assert maker_warnings() == [
        f'[maker][s] LIMIT entry rejected: tick-rounded price {rounded} is outside the instrument price range'
    ]


def test_growth_during_amend_then_partial_tp():
    class Longer(_Probe):
        def __init__(self, **kw):
            super().__init__(**kw)
            s = self._strategies['s']
            s.execution = replace(s.execution, entry_timeout_seconds=20)
    tape = [(0, 50000., 1.), (2, 50000., 1.), (3, 49949., .004), (4, 49948., .002),
            (5, 50000., 1.), (6, 49947., .002), (7, 51010., .001)]
    tape += [(s, 50000., 1.) for s in range(8, 15)]
    tape += [(15, 51010., 1.), (16, 52010., 1.), (20, 50000., 1.)]
    r = _run(tape, base_ms=1500., tp1_pct=50., tp_post_only=True, probe_type=Longer, cli_eof=True)
    assert r.signed_fills['entry'] == [.008]
    assert r.signed_fills['take_profit_1'] == [-.004], r.signed_fills
    assert r.signed_fills['take_profit_2'] == [-.004]
    assert r.net == 0.


def test_split_on_equal_latency_stop_then_growth():
    tape = [(0, 50000., 1.), (1, 50000., 1.), (2, 49949., .003),
            (3, 50000., 1.), (4, 49000., .004), (4, 49948., .002)]
    tape += [(s, 50000., 1.) for s in range(5, 11)]
    tape += [(11, 51010., 1.), (12, 52010., 1.), (15, 50000., 1.)]
    r = _run(tape, insert_ms=1000., cancel_ms=1000., tp1_pct=50., tp_post_only=True, cli_eof=True)
    assert r.signed_fills['entry'] == [.009]
    assert sum(r.signed_fills['stop_loss']) == -.003
    assert r.signed_fills['take_profit_1'] == r.signed_fills['take_profit_2'] == [-.003]


def test_growth_during_zero_leg_cancel_rearms_once():
    tape = [(0, 50000., 1.), (1, 50000., 1.), (2, 49949., .004),
            (3, 50000., 1.), (4, 49000., .003), (4, 49948., .002),
            (5, 50000., 1.), (6, 50000., 1.), (7, 50000., 1.),
            (8, 51010., 1.), (9, 52010., 1.), (12, 50000., 1.)]
    for pct, leg in [(15., 1), (85., 2)]:
        r = _run(tape, insert_ms=1000., cancel_ms=1000., tp1_pct=pct,
                 tp_post_only=True, cli_eof=True)
        assert r.signed_fills['entry'] == [.009]
        assert sum(r.signed_fills['stop_loss']) == -.004
        assert sorted(r.orders[f'take_profit_{leg}']) == [
            ('CANCELED', .001, 0., True, True, 'GTC'),
            ('FILLED', .001, .001, True, True, 'GTC'),
        ]
        assert r.signed_fills[f'take_profit_{3-leg}'] == [-.004]
        assert r.net == 0.


def test_thin_tp_at_latency_eof():
    tape = [(0, 50000., 1.), (1, 50000., 1.), (2, 49949., 1.), (3, 50000., 1.), (4, 51010., .001)]
    r = _run(tape, insert_ms=1000., cancel_ms=1000., cli_eof=True)
    tag, = [k for k in r.orders if k.startswith('RTB-MAKER-EOF:')]
    assert r.signed_fills[tag] == [-.009]
    assert r.signed_fills['take_profit_1'] == [-.001]
    assert r.net == 0. and r.rows[-1]['pnl_net'] is None
    assert len(r.snapshots) == len(tape)


def test_limit_entry_repeat_run():
    tape = [(0, 50_000., 1.), (2, 49_949., .003), (5, 50_000., 1.), (6, 51_010., 1.)]
    assert _bytes(_run(tape)) == _bytes(_run(tape))


def test_limit_entry_market_golden():
    r = _run([(0, 50_000., 1.), (1, 50_000., 1.), (2, 51_010., 1.), (3, 51_010., 1.)],
             market=True)
    assert r.rows[0]['status'] == 'CLOSED'
    assert 'limit_entry' not in r.metrics
    assert sha256(_bytes(r)).hexdigest() == '4d77267f25fb3588d51d3c57c5af0563a129f040cbe671f0f44fa3dbc44d04a4'


def test_bar_close_market_post_only_tp_grows_with_entry_slices():
    """JD-B3-001: base bar_close behaviour grows post-only TP on slice fills."""
    tape = [
        (0, 50_000., .004), (1, 50_000., 1.), (2, 50_000., 1.),
        (3, 50_000., 1.), (4, 51_010., 1.), (5, 51_010., 1.),
        (6, 50_000., 1.),
    ]
    result = _run(
        tape, market=True, tp_post_only=True, brackets=False,
        legacy_exit=5, cli_eof=True,
    )
    assert result.protection_accepted == [('RTB-LEG:take_profit_1', .004)]
    assert result.protection_updates == [(0, 'RTB-LEG:take_profit_1', .010)]
    assert result.orders['take_profit_1'][0][1] == .010
    assert result.rows[0]['exit_reason'] == 'take_profit_1'
    assert result.net == 0.
