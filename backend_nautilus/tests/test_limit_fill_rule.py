"""Maker fill rules at the replay CLI and the installed Nautilus venue."""

import json
import sys
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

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

from backend_nautilus.data.catalog_helpers import make_instrument, quotes_from_trade_ticks
from backend_nautilus.signals import strategy_loader
from scripts import run_backtest_nautilus as cli


DAY = "2026-03-10"
STRATEGY = "05152026_diagnostic_vwap_tap_fidelity"
DATA = Path(__file__).parent / "fixtures" / "data"


def _argv(output, *options):
    return ["--strategy", STRATEGY, "--from", DAY, "--to", DAY,
            "--data-dir", str(DATA), "--output", str(output), "--max-ticks", "20",
            *options]


def _set_execution(monkeypatch, *, entry_order="market", tp_order="limit"):
    # Exercise the typed loader contract without depending on the parallel YAML change.
    load = strategy_loader.load_strategies

    def load_with_execution(*args, **kwargs):
        strategies = load(*args, **kwargs)
        for strategy in strategies.values():
            strategy.execution = SimpleNamespace(
                entry_order=entry_order, tp_order=tp_order,
                entry_timeout_seconds=60, entry_offset_bps=0.0,
            )
        return strategies

    monkeypatch.setattr(strategy_loader, "load_strategies", load_with_execution)


def _main(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["run_backtest_nautilus.py", *argv])
    cli.main()


@pytest.mark.parametrize("options, expected", [([], "cross"), (["--limit-fill-rule", "touch"], "touch")])
def test_limit_fill_rule_is_persisted(monkeypatch, tmp_path, options, expected):
    _set_execution(monkeypatch, entry_order="limit")
    _main(monkeypatch, _argv(tmp_path, *options))
    metrics = json.loads((tmp_path / "metrics.json").read_text(encoding="utf-8"))
    assert metrics["limit_fill_rule"] == expected
    assert metrics["fill_model"] == (
        {"prob_fill_on_limit": 0.0, "prob_slippage": 0.0, "seed": 42}
        if expected == "cross" else "default_certain_fill"
    )
    assert f"Limit fills: {expected}" in (tmp_path / "report.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("execution", [{"entry_order": "limit"}, {"tp_order": "limit_post_only"}])
@pytest.mark.parametrize("lane", [["--execution-mode", "compat_fixed_slippage"], ["--use-nautilus-cache"]])
def test_limit_execution_rejects_non_replay_lanes(monkeypatch, tmp_path, capsys, execution, lane):
    _set_execution(monkeypatch, **execution)
    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, _argv(tmp_path, *lane))
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        "Error: limit execution requires fresh Replay Nautilus "
        "(--execution-mode nautilus_trade_fill without --use-nautilus-cache).\n"
    )
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("rule, supplied, required", [("cross", "1", "0"), ("touch", "0", "1")])
def test_limit_fill_rule_rejects_conflicting_touch_probability(
    monkeypatch, tmp_path, capsys, rule, supplied, required,
):
    _set_execution(monkeypatch, tp_order="limit_post_only")
    with pytest.raises(SystemExit) as exc:
        _main(monkeypatch, _argv(tmp_path, "--limit-fill-rule", rule, "--prob-fill-on-limit", supplied))
    assert exc.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == (
        f"Error: --limit-fill-rule {rule} requires "
        f"--prob-fill-on-limit {required} or leaving it unset.\n"
    )
    assert list(tmp_path.iterdir()) == []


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
    _set_execution(monkeypatch)
    _main(monkeypatch, _argv(explicit, "--limit-fill-rule", "cross"))
    for name in ("metrics.json", "trades.json", "equity.json", "report.txt"):
        assert (original / name).read_bytes() == (explicit / name).read_bytes()
    assert "limit_fill_rule" not in json.loads((explicit / "metrics.json").read_text(encoding="utf-8"))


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


@pytest.mark.parametrize("with_quotes", [False, True])
@pytest.mark.parametrize("rule,crosses,fill_tick", [("cross", False, None), ("cross", True, 4), ("touch", False, 2)])
def test_installed_venue_limit_fills(rule, crosses, fill_tick, with_quotes):
    instrument = make_instrument()
    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR")))
    args = cli._parse_args([])
    venue_kwargs = cli._build_replay_venue_kwargs(args, rule)
    assert venue_kwargs.get("liquidity_consumption", False) is (rule == "cross")
    assert venue_kwargs.get("queue_position", False) is (rule == "cross")
    try:
        engine.add_venue(**venue_kwargs)
        engine.add_instrument(instrument)
        strategy = _RestingBuy(instrument)
        engine.add_strategy(strategy)
        prices = [60001, 60000, 60000, 59999 if crosses else 60000]
        ticks = [TradeTick(instrument.id, instrument.make_price(price), instrument.make_qty(0.1),
                           AggressorSide.SELLER, TradeId(str(i)), i, i)
                 for i, price in enumerate(prices, 1)]
        engine.add_data(ticks, sort=False)
        if with_quotes:
            engine.add_data(quotes_from_trade_ticks(ticks, instrument), sort=False)
        engine.sort_data()
        engine.run()
        assert strategy.order.is_post_only
        assert strategy.fills == (
            [] if fill_tick is None else [(fill_tick, LiquiditySide.MAKER, instrument.make_qty(0.01))]
        )
    finally:
        engine.dispose()
