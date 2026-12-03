"""BarStats actor reference behavior for the shared native engine port."""
from types import SimpleNamespace

from nautilus_trader.model.enums import AggressorSide

from backend_nautilus.indicators.general.bar_stats_actor import BarStatsActor


class RecordingRegistry:
    def __init__(self):
        self.writes = []

    def set(self, key, value):
        self.writes.append((key, value))


def test_reference_actor_zero_timestamp_and_boundary_oi_order(tmp_path):
    registry = RecordingRegistry()
    actor = BarStatsActor(registry, data_dir=tmp_path)
    calls = []
    actor._oi_lookup.get = lambda timestamp: calls.append(timestamp) or 100.0

    def tick(ms, price):
        registry.writes.clear()
        actor.on_trade_tick(SimpleNamespace(
            ts_event=ms * 1_000_000, price=price, size=1.0,
            aggressor_side=AggressorSide.BUYER,
        ))
        assert len(registry.writes) == 46
        return dict(registry.writes)

    first = tick(0, 100.0)
    assert first['bar_stats_5m_current']['period_start_ms'] == 0
    assert calls == []
    tick(300_000, 101.0)
    assert calls == [300_000]
    result = tick(600_000, 102.0)
    assert calls == [300_000, 600_000]
    assert result['bar_stats_5m_last']['open'] == 100.0
    assert result['bar_stats_5m_last']['close'] == 101.0
    assert result['bar_stats_5m_last']['oi_change'] == 0.0
    assert result['bar_stats_4h_history'] == []
