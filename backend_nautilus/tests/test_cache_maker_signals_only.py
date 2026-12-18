"""Synthetic Cribado contracts for maker YAML; never runs a fresh replay."""
from datetime import datetime, timezone
import json

import pytest

from backend_nautilus.backtest import nautilus_cache_evaluator as cache
from backend_nautilus.backtest.nautilus_cache_parallel import batch_evaluate_parallel
from backend_nautilus.signals.signal_observations import serialize_entry_signals
from backend_nautilus.tests.test_nautilus_batch_worker import (
    _read_run,
    _read_strategies,
    _setup_test_db,
    _valid_stub_yaml,
)

DATE = "2026-03-10"
FIRST_MS = int(datetime(2026, 3, 10, tzinfo=timezone.utc).timestamp() * 1000) + 300_000
MAKER_BLOCKS = (
    "{entry_order: limit, entry_offset_bps: 20, entry_timeout_seconds: 1}",
    "{tp_order: limit_post_only}",
    "{entry_order: limit, entry_timeout_seconds: 1, tp_order: limit_post_only}",
)
NOTE = "Maker execution ignored for screening; maker PnL requires a fresh Replay Nautilus."


def _strategy_yaml(name):
    return _valid_stub_yaml(name).replace("base_pct: 1.0", "base_pct: 10.0").replace("max_pct: 2.5", "max_pct: 10.0")


@pytest.fixture
def cached_day(tmp_path, monkeypatch, caplog):
    for name in ("signals.strategy_loader", "signals.yaml_signal_strategy"):
        caplog.set_level("CRITICAL", logger=name)
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "")
    context = cache._resolve_cache_context(symbol="BTCUSDT", execution_mode="compat_fixed_slippage",
                                           imbalance_warmup_enabled=False, imbalance_warmup_lookback_days=0)
    snapshots = [cache.RegistrySnapshot(timestamp_ms=FIRST_MS + i * 300_000, values={
        "ohlcv_close": 70_000.0 - i * 1_000,
        "price_above_vwap_session": True,
    }) for i in range(3)]
    key = cache.CacheKey.from_context(context, date=DATE)
    cache_dir = tmp_path / "cache"
    cache.CacheStorage(cache_dir).save(cache.DayCache(key=key, snapshots=snapshots, total_ticks=3))
    return cache_dir


def _route(route, name, **kwargs):
    if route == "single":
        return cache.evaluate_from_nautilus_cache(name, DATE, DATE, **kwargs)
    if route == "batch":
        return cache.batch_evaluate_from_nautilus_cache([name], DATE, DATE, **kwargs)[name]
    return batch_evaluate_parallel([name], DATE, DATE, workers=1, **kwargs)[name]


def _signals(strategy):
    return serialize_entry_signals(strategy, "0" * 64)["observations"]


@pytest.mark.parametrize("route", ["single", "batch", "parallel"])
@pytest.mark.parametrize("block", MAKER_BLOCKS)
def test_maker_signals_match_market_twin_without_financial_results(tmp_path, cached_day, route, block, capsys):
    yaml = _strategy_yaml("candidate")
    path = tmp_path / "candidate.yaml"
    path.write_text(yaml, encoding="utf-8")
    kwargs = {"strategies_dir": str(tmp_path), "cache_dir": str(cached_day)}
    market_trades, market_metrics, market = _route(route, "candidate", **kwargs)
    expected_signals = _signals(market)
    assert expected_signals and expected_signals[0] == {"side": "LONG", "timestamp_ms": FIRST_MS}
    assert market_trades and market_metrics["total_pnl"] != 0
    assert "execution_ignored" not in market_metrics
    assert capsys.readouterr() == ("", "")

    maker_yaml = yaml + f"execution: {block}\n"
    path.write_text(maker_yaml, encoding="utf-8")
    trades, metrics, maker = _route(route, "candidate", **kwargs)
    assert _signals(maker) == expected_signals
    assert metrics["entry_times"] == [s["timestamp_ms"] for s in expected_signals]
    assert metrics["result_class"] == "SCREENING"
    assert metrics["approximate"] is True
    assert metrics["execution_ignored"] == "maker"
    assert metrics["execution_note"] == NOTE
    assert not {"total_pnl", "win_rate", "limit_entry", "limit_execution"} & metrics.keys()
    assert trades == [] and maker._sim is None
    assert capsys.readouterr() == ("", "")
    assert path.read_text(encoding="utf-8") == maker_yaml


def test_mixed_maker_market_pool_matches_serial_results(tmp_path, cached_day):
    names = ["market", "maker"]
    (tmp_path / "market.yaml").write_text(_strategy_yaml("market"), encoding="utf-8")
    (tmp_path / "maker.yaml").write_text(
        _strategy_yaml("maker") + f"execution: {MAKER_BLOCKS[0]}\n", encoding="utf-8",
    )
    kwargs = {"strategies_dir": str(tmp_path), "cache_dir": str(cached_day)}
    serial = cache.batch_evaluate_from_nautilus_cache(names, DATE, DATE, **kwargs)
    parallel = batch_evaluate_parallel(names, DATE, DATE, workers=2, serial_fallback_threshold=0, **kwargs)
    assert list(parallel) == names
    for name in names:
        trades, metrics, strategy = parallel[name]
        expected_trades, expected_metrics, expected_strategy = serial[name]
        assert (trades, metrics, _signals(strategy)) == (expected_trades, expected_metrics, _signals(expected_strategy))
    assert parallel["maker"][2]._sim.equity_curve == []
    assert parallel["market"][2]._sim.equity_curve == serial["market"][2]._sim.equity_curve


def test_implicit_market_result_matches_explicit_default_byte_for_byte(tmp_path, cached_day):
    yaml = _strategy_yaml("candidate")
    path = tmp_path / "candidate.yaml"

    def screen(text):
        path.write_text(text, encoding="utf-8")
        trades, metrics, strategy = _route("single", "candidate", strategies_dir=str(tmp_path),
                                          cache_dir=str(cached_day))
        return json.dumps([trades, metrics, strategy._sim.equity_curve, _signals(strategy)]).encode()

    assert screen(yaml) == screen(yaml + "execution: {entry_order: market, tp_order: limit}\n")


def test_generator_screens_maker_on_signals_even_with_financial_prefilter(tmp_path, cached_day):
    from backend_nautilus.generator.nautilus_batch_worker import _run

    generated = [
        {"name": "maker", "yaml": _strategy_yaml("maker") + f"execution: {MAKER_BLOCKS[0]}\n"},
        {"name": "market", "yaml": _strategy_yaml("market")},
    ]
    db_path = str(tmp_path / "generator.db")
    _setup_test_db(db_path, "maker_run", generated, {
        "cribado_workers": 1,
        "min_profit_factor": 9999,
        "screening_gates": {"enabled": True, "min_trades": 1, "financial_prefilter": True},
    })
    _run("maker_run", db_path, str(cached_day))
    run = _read_run(db_path, "maker_run")
    assert (run["status"], run["total_tested"], run["total_passed"], run["total_failed"]) == (
        "completed", 2, 1, 1,
    )
    rows = {r["strategy_name"]: r for r in _read_strategies(db_path, "maker_run")}
    maker = rows["maker"]
    assert maker["yaml_content"] == generated[0]["yaml"]
    assert maker["result_class"] == "SCREENING"
    assert maker["passes_filters"] == 1
    assert json.loads(maker["filter_failures"]) == []
    assert maker["net_profit"] is None
    assert json.loads(maker["equity_curve_json"]) == []
    fitness = json.loads(maker["fitness_json"])
    assert fitness["net_profit"] is None and fitness["trades"] == []
    evidence = fitness["screening_evidence"]
    assert evidence["execution_ignored"] == "maker"
    assert evidence["approximate"] is True
    assert evidence["execution_note"] == NOTE
    assert "financial_prefilter" not in evidence
    market = rows["market"]
    assert market["passes_filters"] == 0
    assert market["net_profit"] != 0
    market_evidence = json.loads(market["fitness_json"])["screening_evidence"]
    assert evidence["entry_signal_count"] == market_evidence["entry_signal_count"] > 0
    assert market_evidence["financial_prefilter"]["verdict"] == "rejected"
    assert "execution_ignored" not in market_evidence
