from backend.indicators.orderflow.module import OrderFlowModule


class Registry:
    def get(self, *args, **kwargs):
        return None


def test_legacy_cascade_expires_on_trade_without_liquidation():
    module = OrderFlowModule(Registry())
    module._backtest_mode = True
    for i in range(10):
        module.liquidations.add_liquidation({"timestamp": 1_700_000_000_000 + i * 1000,
                                             "price": 68000, "quantity": 1, "side": "SELL"})
    module._last_trade_ts_s = 1_700_000_009
    module._update_period_indicators("5m")
    assert module.get_value("liq_cascade_active") is True
    module.process_trade_sync({"timestamp": 1_700_000_100_000, "price": 68000,
                               "quantity": 0.1, "is_buyer_maker": False})
    assert module.get_value("liq_cascade_active") is False
    assert module.get_value("liq_cascade_count") == 0


def test_legacy_cascade_expires_on_bar_without_new_trades():
    module = OrderFlowModule(Registry())
    module._backtest_mode = True
    base = 1_700_000_100_000
    for i in range(10):
        module.liquidations.add_liquidation({"timestamp": base + i * 1000,
                                             "price": 68000, "quantity": 1, "side": "SELL"})
    module._last_trade_ts_s = (base + 9000) / 1000
    module._update_period_indicators("5m")
    assert module.get_value("liq_cascade_active") is True
    module.on_period_close_sync("5m", {"timestamp": base + 300_000, "close": 68000}, base)
    assert module.get_value("liq_cascade_active") is False
    assert module.get_value("liq_cascade_count") == 0
