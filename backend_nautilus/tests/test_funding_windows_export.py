"""Funding settlement exposure is recorded without changing the ledger."""
import pytest

from backend_nautilus.backtest import funding_rates
from backend_nautilus.analysis.stats.mc_engine import funding_cash_flow_total
from backend_nautilus.tests.test_funding_settlement_seam import (
    _bar, _bare_funding_strategy, _open_trade, _GRID_MS,
)


def test_bar_close_condition_exit_fill_timestamp_and_funding(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from backend.signals.exit_manager import ExitSignal
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0001)
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(strategies_dir='backend/signals/strategies',
        registry=RegistryAdapter(), backtest_config=BacktestConfig(strategy_file=''),
        execution_mode='nautilus_trade_fill'))
    strat._native_submitted_client_ids.add('entry')
    strat.on_order_filled(SimpleNamespace(ts_event=1_000_000_000, client_order_id='entry',
        order_id='entry-order', position_id='pos', order_side='BUY', last_px=60000.0,
        last_qty=0.007, commission=0.0))
    strat._current_position = SimpleNamespace(update_extremes=lambda _: None)
    strat._exit_manager = SimpleNamespace(check_exit=lambda **_: ExitSignal(reason='max_hold_time', exit_price=60000.0, close_pct=100.0))
    strat._context = None
    strat.close_all_positions = Mock()
    strat._accrue_funding(_bar(_GRID_MS - 1, 60000))
    assert strat._check_exit_at_price(60000.0, _GRID_MS, conditions_only=True)
    row = strat._native_ledger_trade_pending_close
    assert row['exit_intended_time'] == _GRID_MS
    strat._accrue_funding(_bar(_GRID_MS, 60000))
    fill_ns = (_GRID_MS - 444) * 1_000_000
    strat.on_order_filled(SimpleNamespace(ts_event=fill_ns, client_order_id='exit',
        order_id='exit-order', position_id='pos', order_side='SELL', last_px=60000.0,
        last_qty=0.007, commission=0.0))
    strat.on_position_closed({'position_id': 'pos', 'realized_pnl': 0.0, 'price': 60000.0, 'ts_event': fill_ns})
    exported = strat.native_trades_for_metrics()[0]
    assert row['exit_fill_time'] == fill_ns
    assert exported['exit_time'] == fill_ns
    assert exported['exit_fill_time_ms'] == _GRID_MS - 444
    assert exported['exit_decision_ms'] == _GRID_MS
    assert row['accrued_funding'] == -0.042
    assert row['funding_windows'][0]['timestamp_ms'] == _GRID_MS


def test_real_replay_condition_exit_exports_boundary_decision(tmp_path, monkeypatch):
    import pandas as pd
    from pathlib import Path
    from backend_nautilus.tests import test_depth_strategy_replay_e2e as fixture
    # Seed the tiny replay with price movement from the committed aggTrades fixture.
    source = Path(__file__).parent / 'fixtures/data/btcusdt/aggTrades/2026-03-10.parquet'
    frame = pd.read_parquet(source)
    prices = frame['price'].iloc[:2].astype(float).tolist()
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0001)
    engine, strat, registry, instrument = fixture._build(tmp_path, 'passive_absorption_active', 'PassiveAbsorptionActor')
    path = tmp_path / 'depth_e2e.yaml'
    yaml = path.read_text(encoding='utf-8').replace('context_invalidation: true', 'context_invalidation: false, max_hold_seconds: 600')
    path.write_text(yaml, encoding='utf-8')
    try:
        entry = _GRID_MS - 600000
        books, trades = fixture._qualified(instrument, 'passive_absorption_active', entry)
        fixture._feed(engine, instrument, books=books, trades=trades)
        fixture._feed(engine, instrument, bars=[fixture._bar(instrument, entry)],
                      trades=[fixture._tick(instrument, entry + 1000)])
        last_price = 50000 + prices[1] - prices[0]
        fixture._feed(engine, instrument, trades=[fixture._tick(instrument, _GRID_MS - 443, price=last_price)],
                      bars=[fixture._bar(instrument, _GRID_MS)])
        engine.end()
        rows = strat.native_trades_for_metrics()
        assert len(rows) == 1 and rows[0]['exit_reason'] == 'max_hold_time'
        assert rows[0]['exit_decision_ms'] == fixture.BASE_MS + _GRID_MS
        assert rows[0]['exit_fill_time_ms'] is not None
        assert rows[0]['funding_windows'][-1]['timestamp_ms'] == fixture.BASE_MS + _GRID_MS
    finally:
        engine.dispose()


def test_real_replay_open_at_boundary_preserves_eod_decision(tmp_path, monkeypatch):
    from backend_nautilus.tests import test_depth_strategy_replay_e2e as fixture
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0001)
    engine, strat, _, instrument = fixture._build(tmp_path, 'passive_absorption_active', 'PassiveAbsorptionActor')
    path = tmp_path / 'depth_e2e.yaml'
    yaml = path.read_text(encoding='utf-8').replace('context_invalidation: true',
                                                    'context_invalidation: false, max_hold_seconds: 86400')
    path.write_text(yaml, encoding='utf-8')
    try:
        entry = _GRID_MS - 600000
        books, trades = fixture._qualified(instrument, 'passive_absorption_active', entry)
        fixture._feed(engine, instrument, books=books, trades=trades)
        fixture._feed(engine, instrument, bars=[fixture._bar(instrument, entry)],
                      trades=[fixture._tick(instrument, entry + 1000)])
        fixture._feed(engine, instrument, trades=[fixture._tick(instrument, _GRID_MS - 38)],
                      bars=[fixture._bar(instrument, _GRID_MS)])
        assert strat._native_open_trade is not None
        engine.end()
        rows = strat.native_trades_for_metrics()
        assert len(rows) == 1
        assert rows[0]['exit_reason'] == 'END_OF_DATA'
        assert rows[0]['pnl_net'] is None
        assert rows[0]['exit_decision_ms'] == fixture.BASE_MS + _GRID_MS
        assert rows[0]['funding_windows'][-1]['timestamp_ms'] == fixture.BASE_MS + _GRID_MS
    finally:
        engine.dispose()


@pytest.mark.parametrize('native_brackets', [False, True])
def test_real_replay_eod_close_after_prior_max_hold(tmp_path, monkeypatch, native_brackets):
    from backend_nautilus.tests import test_depth_strategy_replay_e2e as fixture
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0001)
    engine, strat, _, instrument = fixture._build(tmp_path, 'passive_absorption_active', 'PassiveAbsorptionActor')
    strat._config.backtest_config.native_bracket_exits = native_brackets
    path = tmp_path / 'depth_e2e.yaml'
    yaml = (path.read_text(encoding='utf-8')
            .replace('context_invalidation: true', 'context_invalidation: false, max_hold_seconds: 86400')
            .replace('cooldown_seconds: 3600', 'cooldown_seconds: 0')
            .replace('max_daily_trades: 1', 'max_daily_trades: 10'))
    path.write_text(yaml, encoding='utf-8')
    try:
        first = 300000
        books, trades = fixture._qualified(instrument, 'passive_absorption_active', first)
        fixture._feed(engine, instrument, books=books, trades=trades)
        fixture._feed(engine, instrument, bars=[fixture._bar(instrument, first)],
                      trades=[fixture._tick(instrument, first + 1000)])
        expiry = first + 86400000
        books, trades = fixture._qualified(instrument, 'passive_absorption_active', expiry)
        fixture._feed(engine, instrument, books=books, trades=trades)
        fixture._feed(engine, instrument, bars=[fixture._bar(instrument, expiry)],
                      trades=[fixture._tick(instrument, expiry + 1000)])
        end = 4 * _GRID_MS
        fixture._feed(engine, instrument, trades=[fixture._tick(instrument, end - 38),
                                                  fixture._tick(instrument, end + 1)],
                      bars=[fixture._bar(instrument, end)])
        engine.end()
        rows = strat.native_trades_for_metrics()
        assert len(rows) == 2, rows
        assert rows[0]['exit_reason'] == 'max_hold_time'
        # This minimal engine produces no filled stop-time order: the row is
        # the distinct unscored synthetic EOD marker, not a venue-filled exit.
        assert rows[1]['exit_reason'] == 'END_OF_DATA'
        assert rows[1]['pnl_net'] is None
        assert rows[1]['exit_decision_ms'] == fixture.BASE_MS + end
    finally:
        engine.dispose()


def test_runner_forced_close_does_not_inherit_same_bar_exit_reason(monkeypatch):
    from types import SimpleNamespace
    from backend.signals.exit_manager import ExitSignal
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(strategies_dir='backend/signals/strategies',
        registry=RegistryAdapter(), backtest_config=BacktestConfig(strategy_file=''),
        execution_mode='nautilus_trade_fill'))
    def fill(cid, side, ts, price):
        strat.on_order_filled(SimpleNamespace(ts_event=ts, client_order_id=cid,
            order_id=cid, position_id='pos', order_side=side, last_px=price,
            last_qty=0.007, commission=0.0))
    strat._native_submitted_client_ids.add('entry1')
    fill('entry1', 'BUY', 1_000_000_000, 60000.0)
    strat._current_position = SimpleNamespace(entry_time_ms=1000)
    strat._pending_native_exit_reason = 'max_hold_time'
    strat._pending_native_exit = {'reason': 'max_hold_time', 'intended_time': _GRID_MS,
                                  'intended_price': 60000.0, 'exit_price': 60000.0}
    strat._process_exit_inline(ExitSignal(reason='max_hold_time', exit_price=60000, close_pct=100.0))
    strat._current_position = SimpleNamespace(entry_time_ms=_GRID_MS)
    strat._open_native_position_id = strat._TENTATIVE_POSITION_ID
    fill('exit1', 'SELL', (_GRID_MS - 1) * 1_000_000, 60000.0)
    strat.on_position_closed({'position_id': 'pos', 'realized_pnl': 0.0,
                              'price': 60000.0, 'ts_event': (_GRID_MS - 1) * 1_000_000})
    assert strat.native_trades_for_metrics()[0]['exit_reason'] == 'max_hold_time'
    assert strat._pending_native_exit_reason == 'max_hold_time'
    strat._native_submitted_client_ids.add('entry2')
    fill('entry2', 'BUY', _GRID_MS * 1_000_000, 60000.0)
    strat._last_bar_close_ms = 2 * _GRID_MS
    strat._mark_native_replay_eod_close()
    fill('exit2', 'SELL', (2 * _GRID_MS - 38) * 1_000_000, 60001.0)
    strat.on_position_closed({'position_id': 'pos', 'realized_pnl': 0.007,
                              'price': 60001.0, 'ts_event': (2 * _GRID_MS - 38) * 1_000_000})
    row = strat.native_trades_for_metrics()[1]
    assert row['exit_reason'] == 'end_of_data_force_close'
    assert row['exit_decision_ms'] == 2 * _GRID_MS
    assert row['exit_fill_time_ms'] == 2 * _GRID_MS - 38
    assert row['pnl_net'] == 0.007


def test_runner_eod_marker_does_not_override_pending_bracket_exit():
    from backend_nautilus.tests.test_funding_settlement_reconcile import _bare_funding_close_strategy
    strat = _bare_funding_close_strategy()
    strat._last_bar_close_ms = _GRID_MS
    row = {'entry_time': 0, 'entry_side': 'BUY', 'entry_quantity': 1.0,
           'status': 'OPEN', 'accrued_funding': 0.0}
    strat._native_open_trade = row
    strat._pending_native_exit = {'source': 'bracket_fill', 'reason': 'stop_loss'}
    strat._pending_native_exit_reason = 'stop_loss'
    strat._mark_native_replay_eod_close()
    strat.on_position_closed({'position_id': None, 'realized_pnl': -5.0,
                              'price': 50000.0, 'ts_event': _GRID_MS * 1_000_000})
    assert row['exit_reason'] == 'stop_loss'
    assert row['realized_pnl'] == -5.0


def test_end_of_data_native_close_exports_boundary_decision(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0001)
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(strategies_dir='backend/signals/strategies',
        registry=RegistryAdapter(), backtest_config=BacktestConfig(strategy_file=''),
        execution_mode='nautilus_trade_fill'))
    strat._native_submitted_client_ids.add('entry')
    strat.on_order_filled(SimpleNamespace(ts_event=1_000_000_000, client_order_id='entry',
        order_id='entry-order', position_id='pos', order_side='BUY', last_px=60000.0,
        last_qty=0.007, commission=0.0))
    strat._current_position = SimpleNamespace()
    strat._instrument_id = 'BTCUSDT-PERP.BINANCE'
    strat._last_bar_close_ms = strat._last_eval_ms = _GRID_MS
    strat._last_bar_close_price = 60000.0
    strat._accrue_funding(_bar(_GRID_MS - 1, 60000))
    strat._accrue_funding(_bar(_GRID_MS, 60000))
    fill_ns = (_GRID_MS - 38) * 1_000_000
    def fill_close(*args):
        strat.on_order_filled(SimpleNamespace(ts_event=fill_ns, client_order_id='exit',
            order_id='exit-order', position_id='pos', order_side='SELL', last_px=60000.0,
            last_qty=0.007, commission=0.0))
        strat.on_position_closed({'position_id': 'pos', 'realized_pnl': 0.0,
                                  'price': 60000.0, 'ts_event': fill_ns})
    strat.close_all_positions = Mock(side_effect=fill_close)
    strat.on_stop()
    exported = strat.native_trades_for_metrics()[0]
    assert exported['exit_reason'] == 'end_of_data_force_close'
    assert exported['exit_fill_time_ms'] == _GRID_MS - 38
    assert exported['exit_decision_ms'] == _GRID_MS
    assert exported['funding_windows'][0]['timestamp_ms'] == _GRID_MS


def test_end_of_data_stashed_max_hold_keeps_boundary_decision(monkeypatch):
    from types import SimpleNamespace
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0001)
    strat = YAMLSignalStrategy(YAMLSignalStrategyConfig(strategies_dir='backend/signals/strategies',
        registry=RegistryAdapter(), backtest_config=BacktestConfig(strategy_file=''),
        execution_mode='nautilus_trade_fill'))
    strat._native_submitted_client_ids.add('entry')
    strat.on_order_filled(SimpleNamespace(ts_event=1_000_000_000, client_order_id='entry',
        order_id='entry-order', position_id='pos', order_side='BUY', last_px=60000.0,
        last_qty=0.007, commission=0.0))
    strat._last_bar_close_ms = strat._last_eval_ms = _GRID_MS
    strat._accrue_funding(_bar(_GRID_MS - 1, 60000))
    strat._accrue_funding(_bar(_GRID_MS, 60000))
    strat._native_ledger_trade_pending_close = strat._native_open_trade
    strat._native_open_trade = None
    strat._current_position = None
    strat._pending_native_exit_reason = 'max_hold_time'
    strat.on_stop()
    fill_ns = (_GRID_MS - 38) * 1_000_000
    strat.on_order_filled(SimpleNamespace(ts_event=fill_ns, client_order_id='exit',
        order_id='exit-order', position_id='pos', order_side='SELL', last_px=60000.0,
        last_qty=0.007, commission=0.0))
    strat.on_position_closed({'position_id': 'pos', 'realized_pnl': 0.0,
                              'price': 60000.0, 'ts_event': fill_ns})
    exported = strat.native_trades_for_metrics()[0]
    assert exported['exit_reason'] == 'max_hold_time'  # retain the existing reason
    assert exported['exit_decision_ms'] == _GRID_MS
    assert exported['funding_windows'][0]['timestamp_ms'] == _GRID_MS


def test_replay_metrics_export_final_bar_decision(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from scripts import run_backtest_nautilus as runner
    monkeypatch.setattr(runner, '_build_report_text', lambda **kwargs: 'report')
    strategy = SimpleNamespace(_last_bar_close_ms=1788393600000.0)
    runner._save_outputs(str(tmp_path), 'test', '2026-09-01', '2026-09-01', 1000, 1,
                         0, 0, 'nautilus_trade_fill', [], {}, [], signal_strategy=strategy)
    metrics = json.loads((tmp_path / 'metrics.json').read_text(encoding='utf-8'))
    assert metrics['replay_end_decision_ms'] == 1788393600000


def test_three_window_export_sum_is_exact(monkeypatch):
    rates = iter((0.0001, 0.000083, 0.000083))
    monkeypatch.setattr(funding_rates, "table_meta", lambda: {"rows": 3})
    monkeypatch.setattr(funding_rates, "get_rate", lambda _: next(rates))
    strategy = _bare_funding_strategy()
    strategy._native_open_trade = _open_trade(entry_time_ms=1, remaining_quantity=0.5)
    for ms in (_GRID_MS - 1, _GRID_MS, 2 * _GRID_MS, 3 * _GRID_MS):
        strategy._accrue_funding(_bar(ms, 60_000))
    row = strategy._native_open_trade
    assert len(row["funding_windows"]) == 3
    assert funding_cash_flow_total(row["funding_windows"]) == row["accrued_funding"]


def test_ambiguous_bracket_fill_before_boundary_is_charged_by_design(monkeypatch):
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0001)
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=1)
    strat._native_open_trade['exit_fill_time'] = (_GRID_MS - 444) * 1_000_000
    strat._pending_native_exit = {'source': 'bracket_fill'}
    strat._accrue_funding(_bar(_GRID_MS - 1, 60000))
    strat._accrue_funding(_bar(_GRID_MS, 60000))
    assert strat.funding_ambiguous_charged == 1
    assert strat._native_open_trade['funding_windows'][0]['timestamp_ms'] == _GRID_MS
    assert strat._native_open_trade['funding_windows'][0]['exit_timing'] == 'ambiguous_bracket'


def test_funding_windows_record_exact_accrual(monkeypatch):
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0001)
    strat = _bare_funding_strategy()
    strat._native_open_trade = _open_trade(entry_time_ms=0, remaining_quantity=0.5)
    strat._accrue_funding(_bar(_GRID_MS - 1, 60000))
    strat._accrue_funding(_bar(_GRID_MS, 60000))
    trade = strat._native_open_trade
    assert trade['funding_windows'] == [{'timestamp_ms': _GRID_MS, 'side': 1.0,
        'quantity': 0.5, 'mark_price': 60000.0, 'notional': 30000.0,
        'rate': 0.0001, 'cash_flow': -3.0}]
    assert funding_cash_flow_total(trade['funding_windows']) == trade['accrued_funding'] == -3.0


def test_funding_recording_preserves_preexisting_trade_and_equity_bytes(monkeypatch):
    import json
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 2})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0001)

    class DiscardRecords(list):
        def append(self, value):
            pass

    def run(record):
        strat = _bare_funding_strategy()
        strat._native_current_equity = 1234.5
        strat._native_open_trade = _open_trade(entry_time_ms=0, remaining_quantity=0.5)
        if not record:
            strat._native_open_trade['funding_windows'] = DiscardRecords()
        for timestamp in (_GRID_MS - 1, _GRID_MS, 2 * _GRID_MS):
            strat._accrue_funding(_bar(timestamp, 60000))
        trade = dict(strat._native_open_trade)
        windows = trade.pop('funding_windows')
        return json.dumps([trade, strat._native_current_equity, strat.funding_total], sort_keys=True).encode(), windows

    before, _ = run(False)
    after, windows = run(True)
    assert before == after
    assert len(windows) == 2


def test_funding_windows_follow_remainder_on_partial_close(monkeypatch):
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    from backend_nautilus.tests.test_funding_settlement_reconcile import _drive_partial_close_carry
    original = YAMLSignalStrategy._record_native_partial_close
    window = {'cash_flow': -4.0}

    def with_record(self, *args, **kwargs):
        self._native_open_trade['funding_windows'] = [window]
        return original(self, *args, **kwargs)

    monkeypatch.setattr(YAMLSignalStrategy, '_record_native_partial_close', with_record)
    strat, closed, remainder = _drive_partial_close_carry(accrued_funding=-4.0)
    exported = strat.native_trades_for_metrics()
    assert [row['opening_quantity'] for row in exported] == [0.2, 0.2]
    assert [row['entry_quantity'] for row in exported] == [0.2, 0.2]
    assert exported[0]['closed_quantity'] == 0.1
    assert closed['funding_windows'] == []
    assert remainder['funding_windows'] == [window]
    for trade in (closed, remainder):
        assert funding_cash_flow_total(trade['funding_windows']) == trade['accrued_funding']


def test_funding_windows_survive_liquidation_and_eod(monkeypatch):
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy
    from backend_nautilus.tests.test_funding_settlement_reconcile import (
        _bare_funding_close_strategy, _fire_liquidation_halt_with_funding,
    )
    original = YAMLSignalStrategy._fire_liquidation_halt
    window = {'cash_flow': -4.0}

    def with_record(self, *args, **kwargs):
        self._native_open_trade['funding_windows'] = [window]
        return original(self, *args, **kwargs)

    monkeypatch.setattr(YAMLSignalStrategy, '_fire_liquidation_halt', with_record)
    _, liquidated, _ = _fire_liquidation_halt_with_funding(equity=100.0, accrued_funding=-4.0)
    assert funding_cash_flow_total(liquidated['funding_windows']) == liquidated['accrued_funding']
    strat = _bare_funding_close_strategy(equity=1000.0)
    trade = {'entry_time': 0, 'entry_side': 'BUY', 'entry_quantity': 1.0,
             'entry_fee': 0.0, 'status': 'OPEN', 'accrued_funding': -4.0,
             'funding_windows': [window]}
    strat._native_open_trade = trade
    strat._native_position_snapshot_fired = True
    strat._last_bar_close_price = 50000.0
    strat._last_bar_close_ms = strat._last_eval_ms = 5000
    assert strat._force_close_native_end_of_data_if_backtest()
    assert funding_cash_flow_total(trade['funding_windows']) == trade['accrued_funding']


def test_funding_windows_survive_public_trade_export_and_writer(monkeypatch):
    from scripts.run_backtest_nautilus import _persistable_trades
    monkeypatch.setattr(funding_rates, 'table_meta', lambda: {'rows': 1})
    monkeypatch.setattr(funding_rates, 'get_rate', lambda _: 0.0001)
    strat = _bare_funding_strategy()
    # __new__ harness has no ledger-bound history list; the export now indexes
    # real fills by order identity, so supply the empty event list.
    strat.native_order_events = []
    strat._native_open_trade = _open_trade(entry_time_ms=0)
    strat._accrue_funding(_bar(_GRID_MS - 1, 60000))
    strat._accrue_funding(_bar(_GRID_MS, 60000))
    trade = strat._native_open_trade
    trade.update(exit_time=(_GRID_MS + 1) * 1000000, entry_price=60000,
                 exit_price=60001, realized_pnl=1, status='CLOSED')
    strat.native_trade_history = [trade]
    exported = strat.native_trades_for_metrics()
    assert exported[0]['funding_windows'] == trade['funding_windows']
    assert _persistable_trades(exported)[0]['funding_windows'] == trade['funding_windows']
