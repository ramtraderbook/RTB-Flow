"""El cierre de período no debe duplicar barras en bar_stats.

En live, BarStatsCalculator.update_trade() ya agrega la barra cerrada cuando
llega el primer trade del período siguiente. on_period_close_sync() volvía a
agregarla con push_period_bar() (pensado para el backtest vectorizado, donde
update_trade() no se llama), dejando cada barra dos veces en el historial, la
copia sin OHLC. Consumidores como MarketModeClassifier leen las últimas barras
de bar_stats_4h_history y veían máximos, mínimos y cierres en cero intercalados."""

from unittest.mock import MagicMock

from backend.indicators.general.module import GeneralModule

_4H_MS = 4 * 60 * 60 * 1000
_PERIOD_A = 1_700_006_400_000  # múltiplo exacto de 4h
_PERIOD_B = _PERIOD_A + _4H_MS


def _build_module() -> GeneralModule:
    module = GeneralModule(MagicMock())
    module._backtest_mode = True
    module._fast_required_indicators = None
    return module


def _trade(ts_ms: int, price: float, qty: float = 1.0, is_buyer_maker: bool = False) -> dict:
    return {"timestamp": ts_ms, "price": price, "quantity": qty, "is_buyer_maker": is_buyer_maker}


def _period_data(period_start_ms: int) -> dict:
    # Forma del evento de cierre del aggregator en live: volúmenes sin OHLC.
    return {
        "buy_volume": 3.0,
        "sell_volume": 1.0,
        "volume": 4.0,
        "trade_count": 3,
        "vwap": 101.0,
        "period_start": period_start_ms,
        "timestamp": period_start_ms + _4H_MS,
    }


def _bars(module: GeneralModule) -> list[dict]:
    return module.bar_stats.get_history("4h")


def test_live_close_does_not_duplicate_the_bar_recorded_from_trades() -> None:
    module = _build_module()
    for offset, price in ((1_000, 100.0), (2_000, 105.0), (3_000, 99.0)):
        module.bar_stats.update_trade(_trade(_PERIOD_A + offset, price))
    # El primer trade del período siguiente cierra la barra A desde los trades.
    module.bar_stats.update_trade(_trade(_PERIOD_B + 1_000, 101.0))

    module.on_period_close_sync("4h", _period_data(_PERIOD_A), _PERIOD_A / 1000.0)

    bars = [bar for bar in _bars(module) if bar["period_start_ms"] == _PERIOD_A]
    assert len(bars) == 1
    assert (bars[0]["open"], bars[0]["high"], bars[0]["low"], bars[0]["close"]) == (100.0, 105.0, 99.0, 99.0)
    assert module.get_value("bar_stats_4h_history") == _bars(module)


def test_close_before_rollover_preserves_trade_bar_and_registry() -> None:
    module = _build_module()
    module.bar_stats.update_oi(100.0)
    module.bar_stats.update_trade(_trade(_PERIOD_A + 1_000, 100.0, 2.0))
    module.bar_stats.update_trade(_trade(_PERIOD_A + 2_000, 105.0, 1.0, True))
    module.bar_stats.update_oi(110.0)
    module.oi.get_current = MagicMock(return_value={"oi_current": 110.0})

    module.on_period_close_sync("4h", _period_data(_PERIOD_A), _PERIOD_A / 1000.0)
    bar = _bars(module)[-1]
    assert (bar["open"], bar["high"], bar["low"], bar["close"]) == (100.0, 105.0, 100.0, 105.0)
    assert (bar["buy_volume"], bar["sell_volume"], bar["delta"], bar["oi_change"]) == (2.0, 1.0, 1.0, 10.0)
    assert module.get_value("bar_stats_4h_history") == _bars(module)

    result = module.bar_stats.update_trade(_trade(_PERIOD_B + 1_000, 110.0))
    assert len(_bars(module)) == 1
    assert _bars(module)[0] == bar
    assert result["4h"]["bar_stats_4h_last"] == bar
    assert result["4h"]["bar_stats_4h_avg_volume"] == 3.0


def test_two_consecutive_live_closes_leave_one_bar_per_period() -> None:
    module = _build_module()
    module.bar_stats.update_trade(_trade(_PERIOD_A + 1_000, 100.0))
    module.bar_stats.update_trade(_trade(_PERIOD_B + 1_000, 110.0))
    module.on_period_close_sync("4h", _period_data(_PERIOD_A), _PERIOD_A / 1000.0)
    module.bar_stats.update_trade(_trade(_PERIOD_B + _4H_MS + 1_000, 120.0))
    module.on_period_close_sync("4h", _period_data(_PERIOD_B), _PERIOD_B / 1000.0)

    assert [bar["period_start_ms"] for bar in _bars(module)] == [_PERIOD_A, _PERIOD_B]
    assert all(bar["high"] > 0 for bar in _bars(module))


def test_backtest_close_without_trades_still_builds_the_bar() -> None:
    # Replay vectorizado: update_trade() no se llama y el cierre trae el OHLC.
    module = _build_module()
    data = {**_period_data(_PERIOD_A), "open": 100.0, "high": 105.0, "low": 99.0, "close": 104.0}

    module.on_period_close_sync("4h", data, _PERIOD_A / 1000.0)
    module.on_period_close_sync("4h", {**data, "period_start": _PERIOD_B, "close": 106.0}, _PERIOD_B / 1000.0)

    assert [(bar["period_start_ms"], bar["close"]) for bar in _bars(module)] == [(_PERIOD_A, 104.0), (_PERIOD_B, 106.0)]
