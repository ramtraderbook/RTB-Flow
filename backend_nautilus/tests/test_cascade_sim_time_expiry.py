from types import SimpleNamespace

from backend_nautilus.indicators.orderflow.liquidations_actor import LiquidationActor, _make_bar_type_agg


class Registry:
    def __init__(self):
        self.values = {}

    def set(self, key, value):
        self.values[key] = value


def _active_actor(tmp_path):
    registry = Registry()
    actor = LiquidationActor(registry, data_dir=tmp_path)
    for i in range(10):
        actor.inject_liquidation_live({"timestamp": 1_700_000_000_000 + i * 1000, "price": 100, "quantity": 1, "side": "SELL"})
    assert registry.values["liq_cascade_active"] is True
    return actor, registry


def test_cascade_expires_on_tick_without_new_liquidations(tmp_path):
    actor, registry = _active_actor(tmp_path)
    actor.on_trade_tick(SimpleNamespace(ts_event=1_700_000_100_000 * 1_000_000))
    assert registry.values["liq_cascade_active"] is False
    assert registry.values["liq_cascade_count"] == 0


def test_cascade_expires_on_bar_without_new_liquidations(tmp_path):
    actor, registry = _active_actor(tmp_path)
    bar = SimpleNamespace(bar_type=_make_bar_type_agg(actor._instrument_id, "5m"),
                          ts_event=1_700_000_100_000 * 1_000_000, open=100, close=100)
    actor.on_bar(bar)
    assert registry.values["liq_cascade_active"] is False
    assert registry.values["liq_cascade_count"] == 0
