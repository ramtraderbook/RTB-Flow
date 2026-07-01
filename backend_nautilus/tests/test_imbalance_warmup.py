from __future__ import annotations

import pandas as pd
import pytest

from backend_nautilus.backtest.engine_runner import _resolve_imbalance_warmup_trades
from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator
from backend_nautilus.indicators.orderflow.imbalance_actor import ImbalanceActor
from backend_nautilus.indicators.orderflow.imbalance_warmup import warm_imbalance_from_aggtrades
from backend_nautilus.registry.adapter import RegistryAdapter


def _trade(ts_ms: int, price: float = 84_000.0, quantity: float = 1.0, *, buyer_aggressive: bool = True) -> dict:
    return {
        "timestamp": ts_ms,
        "price": price,
        "quantity": quantity,
        "is_buyer_maker": not buyer_aggressive,
    }


def _manual_replay(trades: list[dict], *, replay_start_ms: int, timeframe: str = "5m") -> ImbalanceCalculator:
    calc = ImbalanceCalculator()
    duration_ms = 300_000
    current_period: int | None = None
    for trade in [t for t in trades if int(t["timestamp"]) < replay_start_ms]:
        ts_ms = int(trade["timestamp"])
        period = (ts_ms // duration_ms) * duration_ms
        if current_period is None:
            current_period = period
        while current_period is not None and period > current_period:
            calc.close_period(timeframe)
            current_period += duration_ms
        calc.add_trade({
            "price": trade["price"],
            "quantity": trade["quantity"],
            "is_buyer_maker": trade["is_buyer_maker"],
        })
    if current_period is not None:
        calc.close_period(timeframe)
    return calc


def test_warmup_uses_only_trades_before_replay_start() -> None:
    replay_start_ms = 600_000
    trades = [
        _trade(299_999, price=84_000.0),
        _trade(replay_start_ms, price=84_100.0),
        _trade(replay_start_ms + 1, price=84_200.0),
    ]

    result = warm_imbalance_from_aggtrades(
        trades,
        replay_start_ms=replay_start_ms,
        timeframes=("5m",),
    )

    assert result.processed_trades == 1
    result.calculator.add_trade(_trade(600_001, price=84_300.0))
    result.calculator.close_period("5m")
    snap = result.calculator.get_all_indicators("5m")
    assert snap["imbalance_buy_percentile_5m"] is not None


def test_warmup_matches_manual_add_trade_and_close_period_path() -> None:
    replay_start_ms = 900_000
    trades = [
        _trade(10_000, price=84_000.0, buyer_aggressive=True),
        _trade(20_000, price=84_010.0, buyer_aggressive=False),
        _trade(310_000, price=84_020.0, buyer_aggressive=True),
        _trade(620_000, price=84_030.0, buyer_aggressive=False),
        _trade(900_000, price=84_040.0, buyer_aggressive=True),
    ]

    result = warm_imbalance_from_aggtrades(
        trades,
        replay_start_ms=replay_start_ms,
        timeframes=("5m",),
    )
    manual = _manual_replay(trades, replay_start_ms=replay_start_ms)

    assert result.calculator.get_all_indicators("5m") == manual.get_all_indicators("5m")
    assert result.closed_periods["5m"] == 3


def test_warmup_is_deterministic_across_runs() -> None:
    replay_start_ms = 1_200_000
    trades = [
        _trade(i * 60_000, price=84_000.0 + i * 10.0, quantity=0.1 + i / 100, buyer_aggressive=i % 2 == 0)
        for i in range(18)
    ]

    first = warm_imbalance_from_aggtrades(trades, replay_start_ms=replay_start_ms, timeframes=("5m",))
    second = warm_imbalance_from_aggtrades(list(reversed(trades)), replay_start_ms=replay_start_ms, timeframes=("5m",))

    assert first.processed_trades == second.processed_trades
    assert first.closed_periods == second.closed_periods
    assert first.calculator.get_all_indicators("5m") == second.calculator.get_all_indicators("5m")


def test_no_warmup_trades_returns_cold_status() -> None:
    result = warm_imbalance_from_aggtrades(
        [_trade(600_000), _trade(600_001)],
        replay_start_ms=600_000,
        timeframes=("5m",),
    )

    assert result.processed_trades == 0
    assert result.closed_periods == {"5m": 0}
    assert result.status == "cold_no_trades"
    assert result.calculator.get_all_indicators("5m")["imbalance_buy_percentile_5m"] is None


def test_actor_seed_from_aggtrades_warms_calculator_history() -> None:
    actor = ImbalanceActor(registry=RegistryAdapter())
    trades = [
        _trade(10_000, price=84_000.0),
        _trade(310_000, price=84_010.0),
        _trade(610_000, price=84_020.0),
    ]

    result = actor.seed_from_aggtrades(trades, replay_start_ms=900_000, timeframes=("5m",))
    actor._calc.add_trade({"price": 84_030.0, "quantity": 1.0, "is_buyer_maker": False})
    actor._calc.close_period("5m")

    assert result.status == "warmed"
    assert result.processed_trades == 3
    snap = actor._calc.get_all_indicators("5m")
    assert snap["imbalance_buy_percentile_5m"] is not None


def test_actor_constructor_can_apply_optional_warmup() -> None:
    actor = ImbalanceActor(
        registry=RegistryAdapter(),
        imbalance_warmup_trades=[
            _trade(10_000, price=84_000.0),
            _trade(310_000, price=84_010.0),
        ],
        replay_start_ms=600_000,
    )

    assert actor._imbalance_warmup_result is not None
    assert actor._imbalance_warmup_result.processed_trades == 2


def test_engine_warmup_resolution_preserves_explicit_injected_trades(tmp_path) -> None:
    explicit = [_trade(1)]

    resolved = _resolve_imbalance_warmup_trades(
        data_dir=tmp_path,
        replay_start_ms=600_000,
        symbol="btcusdt",
        enabled=True,
        lookback_days=1,
        explicit_trades=explicit,
    )

    assert resolved is explicit


def test_engine_warmup_resolution_loads_bounded_parquet_rows(tmp_path) -> None:
    agg_dir = tmp_path / "btcusdt" / "aggTrades"
    agg_dir.mkdir(parents=True)
    pd.DataFrame(
        {
            "timestamp": [599_999, 600_000],
            "price": [84_000.0, 84_001.0],
            "quantity": [0.1, 0.2],
            "is_buyer_maker": [False, True],
        }
    ).to_parquet(agg_dir / "1970-01-01.parquet", index=False)

    resolved = _resolve_imbalance_warmup_trades(
        data_dir=tmp_path,
        replay_start_ms=600_000,
        symbol="btcusdt",
        enabled=True,
        lookback_days=1,
    )

    assert [row["timestamp"] for row in resolved] == [599_999]
    assert resolved[0]["price"] == 84_000.0


def test_engine_warmup_resolution_disabled_keeps_cold_default(tmp_path) -> None:
    assert _resolve_imbalance_warmup_trades(
        data_dir=tmp_path,
        replay_start_ms=600_000,
        symbol="btcusdt",
        enabled=False,
        lookback_days=0,
    ) is None


def test_engine_warmup_resolution_requires_bounded_lookback_when_enabled(tmp_path) -> None:
    with pytest.raises(ValueError, match="lookback"):
        _resolve_imbalance_warmup_trades(
            data_dir=tmp_path,
            replay_start_ms=600_000,
            symbol="btcusdt",
            enabled=True,
            lookback_days=0,
        )
