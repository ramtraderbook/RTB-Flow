"""Private live input seam: bounded keys and production-shape detachment."""
from types import SimpleNamespace
from unittest.mock import Mock

from backend.probability.live_market_inputs import capture_live_market_inputs


def test_capture_allowlist_and_detaches_published_delta_bars():
    history = [{"delta": 1.5, "timestamp": 123, "buy_volume": 4}]
    general = {"volume_5m_zscore": 0.0, "price_prev_high_daily": 110,
               "price_prev_low_daily": 90, "price_high_daily": 105,
               "price_low_daily": 95, "vah_1D": 999}
    modules = {
        "general": SimpleNamespace(get_all_values=lambda: general),
        "orderflow": SimpleNamespace(get_all_values=lambda: {"delta_history_5m": history, "other": 1}),
    }
    freshness = Mock()
    freshness.has_critical_stale.return_value = (False, [])
    state = SimpleNamespace(symbol="btcusdt", last_price=101,
                            signal_engine=SimpleNamespace(freshness=freshness),
                            indicator_registry=SimpleNamespace(get_module=modules.get))
    inputs = capture_live_market_inputs(state, clock=lambda: 12.0)
    assert inputs.symbol == "BTCUSDT"
    assert inputs.price == 101 and inputs.is_stale is False
    freshness.has_critical_stale.assert_called_once_with(12000.0)
    assert inputs.general_values == {k: v for k, v in general.items() if k != "vah_1D"}
    assert inputs.orderflow_values == {"delta_history_5m": [{"delta": 1.5}]}
    history[0]["delta"] = 7
    history.append({"delta": 9})
    assert inputs.orderflow_values["delta_history_5m"] == [{"delta": 1.5}]


def test_missing_modules_and_unverified_history_preserve_semantics():
    clock = Mock(side_effect=AssertionError("clock should not be called"))
    missing = capture_live_market_inputs(SimpleNamespace(symbol=""), clock=clock)
    assert missing.symbol == "BTCUSDT" and missing.is_stale is True
    assert missing.price is None and missing.general_values is None and missing.orderflow_values is None
    history = iter([{"delta": 1}])
    modules = {
        "general": SimpleNamespace(get_all_values=lambda: {}),
        "orderflow": SimpleNamespace(get_all_values=lambda: {"delta_history_5m": history}),
    }
    state = SimpleNamespace(indicator_registry=SimpleNamespace(get_module=modules.get))
    inputs = capture_live_market_inputs(state, clock=clock)
    assert inputs.general_values == {}
    assert inputs.orderflow_values["delta_history_5m"] is history


def test_falsy_module_values_do_not_publish_indicators():
    class FalsyDict(dict):
        def __bool__(self):
            return False

    for values in (False, 0, FalsyDict(volume_5m_zscore=1.2, delta_history_5m=[{"delta": 2}])):
        module = SimpleNamespace(get_all_values=lambda: values)
        state = SimpleNamespace(indicator_registry=SimpleNamespace(get_module=lambda _: module))
        inputs = capture_live_market_inputs(state, clock=lambda: 0)
        assert inputs.general_values == inputs.orderflow_values == {}
