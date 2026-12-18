"""Maker fill rules at the replay CLI and the installed Nautilus venue."""

import json
import logging
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.common.config import LoggingConfig
from nautilus_trader.model.currencies import USDT
from nautilus_trader.model.data import TradeTick
from nautilus_trader.model.enums import AccountType, AggressorSide, LiquiditySide, OmsType, OrderSide
from nautilus_trader.model.identifiers import TradeId, Venue
from nautilus_trader.model.objects import Money
from nautilus_trader.trading.strategy import Strategy

from backend_nautilus.data.catalog_helpers import make_instrument
from backend_nautilus.signals import execution_config
from scripts import run_backtest_nautilus as cli


DAY = "2026-03-10"
STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
DATA = Path(__file__).parent / "fixtures" / "data"
STRATEGY_YAML = Path(__file__).resolve().parents[2] / "backend/signals/strategies" / f"{STRATEGY}.yaml"


def _argv(output, *options):
    return ["--strategy", STRATEGY, "--from", DAY, "--to", DAY,
            "--data-dir", str(DATA), "--output", str(output), "--max-ticks", "20",
            *options]


def _execution_args(tmp_path, *, entry_order="market", tp_order="limit"):
    strategies_dir = tmp_path / "strategies"
    strategies_dir.mkdir()
    execution = {"entry_order": entry_order, "tp_order": tp_order}
    if entry_order == "limit":
        execution["entry_timeout_seconds"] = 60
    text = STRATEGY_YAML.read_text(encoding="utf-8").rstrip()
    (strategies_dir / STRATEGY_YAML.name).write_text(
        f"{text}\nexecution: {json.dumps(execution)}\n", encoding="utf-8",
    )
    return ["--strategies-dir", str(strategies_dir)]


def _main(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["run_backtest_nautilus.py", *argv])
    cli.main()


@pytest.mark.parametrize("options, expected", [([], "cross"), (["--limit-fill-rule", "touch"], "touch")])
@pytest.mark.parametrize("execution", [{"entry_order": "limit"}, {"tp_order": "limit_post_only"}])
def test_limit_fill_rule_is_persisted(monkeypatch, tmp_path, options, expected, execution):
    output = tmp_path / "output"
    _main(monkeypatch, _argv(output, *_execution_args(tmp_path, **execution), *options))
    metrics = json.loads((output / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["limit_fill_rule"] == expected
    assert metrics["fill_model"] == (
        {"prob_fill_on_limit": 0.0, "prob_slippage": 0.0, "seed": 42}
        if expected == "cross" else "default_certain_fill"
    )
    assert f"Limit fills: {expected}" in (output / "report.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("execution", [{"entry_order": "limit"}, {"tp_order": "limit_post_only"}])
def test_limit_execution_rejects_compat_replay(monkeypatch, tmp_path, capsys, caplog, execution):
    caplog.set_level(logging.WARNING, logger="signals.strategy_loader")
    output = tmp_path / "output"
    shared_guard = execution_config.require_replay_for_maker_execution
    guarded = []

    def capture_guard(strategies, *, lane):
        strategies = tuple(strategies)
        guarded.extend(strategy.execution for strategy in strategies)
        shared_guard(strategies, lane=lane)

    monkeypatch.setattr(execution_config, "require_replay_for_maker_execution", capture_guard)
    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, _argv(output, *_execution_args(tmp_path, **execution),
                                 "--execution-mode", "compat_fixed_slippage"))
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "Error: limit execution requires fresh Replay Nautilus "
        "(--execution-mode nautilus_trade_fill without --use-nautilus-cache).\n"
    )
    assert not output.exists()
    config, = guarded
    assert isinstance(config, execution_config.ExecutionConfig)
    assert config.uses_maker_execution


@pytest.mark.parametrize("execution", [{"entry_order": "limit"}, {"tp_order": "limit_post_only"}])
@pytest.mark.parametrize("extra_flags", [[], ["--native-bracket-exits"]])
def test_legacy_bar_exits_accept_maker(monkeypatch, tmp_path, capsys, execution, extra_flags):
    output = tmp_path / "output"
    _main(monkeypatch, _argv(
        output, *_execution_args(tmp_path, **execution),
        "--legacy-bar-exits", *extra_flags,
    ))
    expected = (
        "Warning: both --native-bracket-exits and --legacy-bar-exits were passed; "
        "--legacy-bar-exits takes precedence (legacy bar-close heuristic will be used).\n"
        if extra_flags else ""
    )
    captured = capsys.readouterr()
    assert expected in captured.err
    assert "Error:" not in captured.err
    assert json.loads((output / "metrics.json").read_text(encoding="utf-8"))["limit_fill_rule"] == "cross"


@pytest.mark.parametrize("execution", [{"entry_order": "limit"}, {"tp_order": "limit_post_only"}])
@pytest.mark.parametrize("insert,cancel", [("0", "1000"), ("1000", "0")])
def test_maker_rejects_asymmetric_latency(monkeypatch, tmp_path, capsys, caplog, execution, insert, cancel):
    caplog.set_level(logging.WARNING, logger="signals.strategy_loader")
    output = tmp_path / "output"
    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, _argv(
            output, *_execution_args(tmp_path, **execution),
            "--insert-latency-ms", insert, "--cancel-latency-ms", cancel,
        ))
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "Error: maker execution requires equal --insert-latency-ms and --cancel-latency-ms.\n"
    )
    assert not output.exists()


def test_market_only_keeps_asymmetric_latency(monkeypatch, tmp_path):
    output = tmp_path / "output"
    _main(monkeypatch, _argv(output, "--insert-latency-ms", "1", "--cancel-latency-ms", "2"))
    metrics = json.loads((output / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["latency_model_ms"] == {"base": 0.0, "insert": 1.0, "cancel": 2.0}
    assert "limit_fill_rule" not in metrics


def test_legacy_bar_exits_accept_market_only(monkeypatch, tmp_path):
    output = tmp_path / "output"
    _main(monkeypatch, _argv(output, "--legacy-bar-exits"))
    metrics = json.loads((output / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["exit_model"] == "bar_close_heuristic"
    assert "limit_fill_rule" not in metrics
    assert "limit_entry" not in metrics


@pytest.mark.parametrize("rule, supplied, required", [("cross", "1", "0"), ("touch", "0", "1")])
def test_limit_fill_rule_rejects_conflicting_touch_probability(
    monkeypatch, tmp_path, capsys, caplog, rule, supplied, required,
):
    caplog.set_level(logging.WARNING, logger="signals.strategy_loader")
    output = tmp_path / "output"
    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, _argv(output, *_execution_args(tmp_path, tp_order="limit_post_only"),
                                 "--limit-fill-rule", rule, "--prob-fill-on-limit", supplied))
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"Error: --limit-fill-rule {rule} requires "
        f"--prob-fill-on-limit {required} or leaving it unset.\n"
    )
    assert not output.exists()


def test_market_only_keeps_legacy_venue_and_output(monkeypatch, tmp_path):
    market_args = cli._parse_args(["--limit-fill-rule", "cross"])
    # Snapshot of the pre-rule default add_venue kwargs.
    assert cli._build_replay_venue_kwargs(market_args, None) == dict(
        venue=Venue("BINANCE"), oms_type=OmsType.NETTING, account_type=AccountType.MARGIN,
        base_currency=USDT, starting_balances=[Money(market_args.capital, USDT)],
        default_leverage=Decimal(str(market_args.leverage)), bar_execution=False,
        trade_execution=True,
    )
    original, explicit = tmp_path / "original", tmp_path / "explicit"
    _main(monkeypatch, _argv(original))
    # Compare identical YAML bytes: changing the source changes the reported provenance hash.
    _main(monkeypatch, _argv(explicit, "--limit-fill-rule", "cross"))
    for name in ("metrics.json", "trades.json", "equity.json", "report.txt"):
        assert (original / name).read_bytes() == (explicit / name).read_bytes()
    assert "limit_fill_rule" not in json.loads((explicit / "metrics.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize('lane', ['single', 'legacy', 'parquet-midnight', 'catalog-midnight', 'subwindow', 'missing-quotes'])
def test_cli_maker_matches_only_the_current_observation(monkeypatch, tmp_path, capsys, lane):
    import pandas as pd
    from nautilus_trader.backtest import engine as engine_module
    from nautilus_trader.model.data import QuoteTick
    from nautilus_trader.persistence import catalog

    from backend_nautilus.backtest import actor_planner, engine_runner
    from backend_nautilus.backtest.data_loader import DataLoader
    from backend_nautilus.data.catalog_helpers import trade_ticks_from_df
    from backend_nautilus.tests.test_limit_entry_replay import _Probe, _START
    from scripts import convert_aggTrades_to_catalog

    boundary = lane.endswith('midnight')
    first_day, last_day = ('2026-03-09', '2026-03-11') if boundary else (DAY, DAY)
    start = int(pd.Timestamp(DAY, tz='UTC').timestamp())
    signal = start + (86398 if boundary else 1198 if lane == 'subwindow' else 0)
    warmup = start - 60
    observations = [(signal + i, px, qty) for i, px, qty in [
        (0, 50000, 1), (1, 49950, .5), (2, 49949, .003), (2, 49960, .5),
        (3, 49970, .5), (6, 51010, 1), (7, 51010, 1),
    ]]
    if boundary:
        observations.insert(0, (warmup, 50000, 1))
    frame = pd.DataFrame([(ts * 1000, px, qty, px <= 50000) for ts, px, qty in observations],
                         columns=['timestamp', 'price', 'quantity', 'is_buyer_maker'])
    data = tmp_path / 'data'
    agg_trades = data / 'btcusdt' / 'aggTrades'
    agg_trades.mkdir(parents=True)
    for day, day_start_ms in cli._date_range_ms(first_day, last_day):
        frame[frame.timestamp.between(day_start_ms, day_start_ms + 86_400_000, inclusive='left')].to_parquet(
            agg_trades / f'{day}.parquet',
        )

    probe = _Probe(short=False, market=False, brackets=lane != 'legacy', offset=10.,
                   evaluations=(signal - _START // 10**9,),
                   legacy_exit=None, tp1_pct=100., tp_post_only=False)
    monkeypatch.setattr(engine_runner, 'build_raw_actors_and_strategy', lambda **_: ([], probe))
    options = ['--signal-start', DAY] if boundary else []
    if lane == 'legacy':
        options += ['--legacy-bar-exits']
    if lane == 'catalog-midnight':
        class Catalog:
            def __init__(self, _):
                self.ticks = trade_ticks_from_df(frame, make_instrument())

            def trade_ticks(self, *, instrument_ids, start, end):
                # Catalog reads are inclusive at both ends; a midnight trade
                # must be fed only by the following day.
                return [tick for tick in self.ticks if start <= tick.ts_init <= end]

            def bars(self, **_):
                return []

        monkeypatch.setattr(catalog, 'ParquetDataCatalog', Catalog)
        monkeypatch.setattr(convert_aggTrades_to_catalog, 'assert_catalog_current', lambda *_: None)
        options += ['--use-catalog', '--catalog-dir', str(data)]
    elif lane == 'subwindow':
        # Activate the real depth batching branch with empty auxiliary input.
        monkeypatch.setattr(actor_planner, '_BUCKETED_DEPTH_ACTORS', {'VWAPActor'})
        monkeypatch.setattr(DataLoader, 'load_depth', lambda *_, **__: [])
        run_subwindow = cli._run_day_chunked_by_subwindow
        subwindow_calls = []

        def record_subwindow(**kwargs):
            subwindow_calls.append(kwargs['day_str'])
            return run_subwindow(**kwargs)

        monkeypatch.setattr(cli, '_run_day_chunked_by_subwindow', record_subwindow)
    elif lane == 'missing-quotes':
        engines = []

        class TradeOnlyEngine:
            def __init__(self, config):
                self.engine = BacktestEngine(config)
                engines.append(self.engine)

            def __getattr__(self, name):
                return getattr(self.engine, name)

            def add_data(self, events, **kwargs):
                return self.engine.add_data([e for e in events if not isinstance(e, QuoteTick)], **kwargs)

        monkeypatch.setattr(engine_module, 'BacktestEngine', TradeOnlyEngine)

    class ObservedReplay(Exception):
        pass

    finish = cli._finish_replay

    def assert_replay(engine, strat, *args, **kwargs):
        try:
            finish(engine, strat, *args, **kwargs)
            entry, = [o for o in engine.cache.orders() if o.is_post_only and not o.is_reduce_only]
            assert (entry.status.name, float(entry.filled_qty)) == ('CANCELED', .003)
            assert [snapshot[0] for snapshot in probe.snapshots] == [ts - _START // 10**9 for ts, *_ in observations]
            assert next(snapshot[1] for snapshot in probe.snapshots
                        if snapshot[0] == signal + 1 - _START // 10**9) == 0
        finally:
            engine.dispose()
        raise ObservedReplay  # No metrics/files needed to inspect the venue fills.

    monkeypatch.setattr(cli, '_finish_replay', assert_replay)
    output = tmp_path / 'output'
    argv = ['--strategy', STRATEGY, '--from', first_day, '--to', last_day,
            '--data-dir', str(data), '--output', str(output),
            *_execution_args(tmp_path, entry_order='limit'), *options]
    if lane == 'missing-quotes':
        try:
            with pytest.raises(SystemExit) as exc:
                _main(monkeypatch, argv)
        finally:
            for engine in engines:
                engine.dispose()
        assert exc.value.code == 1
        assert 'Maker execution requires the synthetic Replay quote feed.' in capsys.readouterr().out
        assert not probe.snapshots
    else:
        with pytest.raises(ObservedReplay):
            _main(monkeypatch, argv)
        if lane == 'subwindow':
            assert subwindow_calls == [DAY]
    assert not output.exists()


@pytest.mark.parametrize('execution', [{'entry_order': 'limit'}, {'tp_order': 'limit_post_only'}])
def test_programmatic_backtest_rejects_maker_without_cli_feed(tmp_path, execution):
    from backend_nautilus.backtest.config import BacktestConfig
    from backend_nautilus.registry.adapter import RegistryAdapter
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy, YAMLSignalStrategyConfig

    _, strategies_dir = _execution_args(tmp_path, **execution)
    strategy = YAMLSignalStrategy(YAMLSignalStrategyConfig(
        strategies_dir=strategies_dir, strategy_name=STRATEGY, registry=RegistryAdapter(),
        execution_mode='nautilus_trade_fill', backtest_config=BacktestConfig(
            strategy_file=strategies_dir, native_bracket_exits=True, execution_mode='nautilus_trade_fill',
        ),
    ))
    instrument = make_instrument()
    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level='ERROR')))
    try:
        engine.add_venue(**cli._build_replay_venue_kwargs(cli._parse_args([]), None))
        engine.add_instrument(instrument)
        engine.add_strategy(strategy)
        engine.add_data([TradeTick(instrument.id, instrument.make_price(px), instrument.make_qty(qty),
                                   AggressorSide.SELLER, TradeId(str(ts)), ts, ts)
                         for ts, px, qty in [(1, 50000, 1), (2, 49949, .003), (3, 49960, .5)]])
        with pytest.raises(execution_config.MakerExecutionUnsupportedError, match='synthetic Replay quote feed'):
            engine.run()
        assert not engine.cache.orders()
    finally:
        engine.dispose()


@pytest.mark.parametrize('execution', [{'entry_order': 'limit'}, {'tp_order': 'limit_post_only'}])
def test_l2_bundle_bound_yaml_rejects_maker_before_replay(tmp_path, execution):
    from hashlib import sha256

    from backend_nautilus.backtest.l2_manifest import ManifestError, validate_replay_bundle
    from backend_nautilus.tests.test_l2_manifest import _bundle_hash, _rebind_bundle, _write_producer_bundle

    bundle_path, authority_path, files = _write_producer_bundle(tmp_path)
    strategy = files['strategy']
    if execution.get('entry_order') == 'limit':
        execution = {**execution, 'entry_timeout_seconds': 60}
    strategy.chmod(0o644)
    strategy.write_bytes(strategy.read_bytes().rstrip() + b'\nexecution: ' + json.dumps(execution).encode() + b'\n')
    strategy.chmod(0o444)
    fingerprint = dict(size=strategy.stat().st_size, sha256=sha256(strategy.read_bytes()).hexdigest())
    authority = json.loads(authority_path.read_bytes())
    authority['strategy'].update(fingerprint)
    authority_path.chmod(0o644)
    authority_path.write_text(json.dumps(authority, sort_keys=True, separators=(',', ':')), encoding='utf-8')
    authority_path.chmod(0o444)
    bundle = json.loads(bundle_path.read_bytes())
    bundle['authority_hash'] = _bundle_hash(authority)
    bundle['strategy'].update(fingerprint)
    _rebind_bundle(bundle_path, bundle)
    with pytest.raises(ManifestError, match='nautilus_l2_fill does not support maker execution'):
        validate_replay_bundle(bundle_path, authority_path, project_id='rtb')


class _MarketAfterConsumedLevel(Strategy):
    def __init__(self, instrument):
        super().__init__()
        self.instrument = instrument
        self.orders_by_tick = {}

    def on_start(self):
        self.subscribe_trade_ticks(self.instrument.id)

    def on_trade_tick(self, tick):
        side = {1: OrderSide.BUY, 2: OrderSide.SELL, 4: OrderSide.BUY}.get(tick.ts_event)
        if side is not None:
            order = self.order_factory.market(
                self.instrument.id, side, self.instrument.make_qty(.02 if tick.ts_event == 2 else .01),
                reduce_only=tick.ts_event == 4,
            )
            self.orders_by_tick[tick.ts_event] = order
            self.submit_order(order)


def test_cross_market_exit_at_revisited_consumed_level():
    instrument = make_instrument()
    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level='ERROR')))
    try:
        engine.add_venue(**cli._build_replay_venue_kwargs(cli._parse_args([]), 'cross'))
        engine.add_instrument(instrument)
        strategy = _MarketAfterConsumedLevel(instrument)
        engine.add_strategy(strategy)
        ticks = [TradeTick(instrument.id, instrument.make_price(price), instrument.make_qty(.002),
                           side, TradeId(str(i)), i, i)
                 for i, (price, side) in enumerate([
                     (60000, AggressorSide.BUYER), (60000, AggressorSide.SELLER),
                     (59999, AggressorSide.BUYER), (60000, AggressorSide.BUYER),
                 ], 1)]
        cli._add_replay_trade_batch(engine, instrument, ticks, feed_bracket_quotes=True, maker_strategy=strategy)
        engine.sort_data()
        engine.run()
        assert [(order.status.name, float(order.filled_qty)) for order in strategy.orders_by_tick.values()] == [
            ('FILLED', .01), ('FILLED', .02), ('FILLED', .01),
        ]
        assert not engine.cache.positions_open(instrument_id=instrument.id)
    finally:
        engine.dispose()


class _RestingBuy(Strategy):
    def __init__(self, instrument):
        super().__init__()
        self.instrument = instrument
        self.order = None
        self.fills = []

    def on_start(self):
        self.subscribe_trade_ticks(self.instrument.id)

    def on_trade_tick(self, tick):
        if self.order is None:
            self.order = self.order_factory.limit(
                self.instrument.id, OrderSide.BUY, self.instrument.make_qty(0.01),
                self.instrument.make_price(60000), post_only=True,
            )
            self.submit_order(self.order)

    def on_order_filled(self, event):
        self.fills.append((event.ts_event, event.liquidity_side, event.last_qty))


@pytest.mark.parametrize("rule,crosses,fill_tick", [("cross", False, None), ("cross", True, 4), ("touch", False, 2)])
def test_installed_venue_limit_fills(rule, crosses, fill_tick):
    instrument = make_instrument()
    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    args = cli._parse_args([])
    venue_kwargs = cli._build_replay_venue_kwargs(args, rule)
    assert venue_kwargs["liquidity_consumption"] is True
    assert venue_kwargs.get("queue_position", False) is (rule == "cross")
    assert venue_kwargs["use_market_order_acks"] is True
    try:
        engine.add_venue(**venue_kwargs)
        engine.add_instrument(instrument)
        strategy = _RestingBuy(instrument)
        engine.add_strategy(strategy)
        prices = [60001, 60000, 60000, 59999 if crosses else 60000]
        ticks = [TradeTick(instrument.id, instrument.make_price(price), instrument.make_qty(0.1),
                           AggressorSide.SELLER, TradeId(str(i)), i, i)
                 for i, price in enumerate(prices, 1)]
        cli._add_replay_trade_batch(engine, instrument, ticks, feed_bracket_quotes=True, maker_strategy=strategy)
        engine.sort_data()
        engine.run()
        assert strategy.order.is_post_only
        assert strategy.fills == (
            [] if fill_tick is None else [(fill_tick, LiquiditySide.MAKER, instrument.make_qty(0.01))]
        )
    finally:
        engine.dispose()
