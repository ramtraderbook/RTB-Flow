"""Offline safety checks for the indicator node consumer."""

import io
import json

from backend.indicators.node_source import NodeSnapshotClient
from backend.utils.indicator_scheduler import IndicatorScheduler


class FakeRegistry:
    def get_frontend_snapshot(self):
        return {'general': {'price_high_daily': 111, 'missing': 5},
                'orderflow': {'cvd_5m': 222}, 'depth': {'wall': 333}}

    def get_snapshot(self):
        snapshot = self.get_frontend_snapshot()
        snapshot['general']['ohlcv_5m'] = 999
        return snapshot


class FakeNode:
    def __init__(self):
        self.fresh = True

    def snapshot(self, newest):
        return ({'fresh': self.fresh, 'seq': 3, 'age_ms': 4},
                {'price_high_daily': 42, 'cvd_5m': 7, 'delta_5m': 9} if self.fresh else {})


def test_node_scheduler_payload_and_merge_clears_previous_values():
    node = FakeNode()
    scheduler = IndicatorScheduler(indicator_registry=FakeRegistry(), indicator_source='node', node_client=node)
    fresh = scheduler._compute_cycle_sync()
    assert fresh['general']['price_high_daily'] == 42
    assert fresh['general']['missing'] is None
    assert fresh['general']['ohlcv_5m'] is None
    assert fresh['orderflow']['cvd_5m'] == 7
    assert fresh['orderflow']['delta_5m'] == 9
    assert fresh['depth'] == {'wall': 333}
    assert fresh['indicator_source'] == {'mode': 'node', 'fresh': True, 'seq': 3, 'age_ms': 4}
    scheduler._latest_snapshot = fresh
    node.fresh = False
    assert scheduler.get_latest_snapshot()['orderflow']['cvd_5m'] is None
    stale = scheduler._compute_cycle_sync()
    assert stale['depth'] == fresh['depth']
    assert stale['indicator_source']['fresh'] is False
    for module in ('general', 'orderflow'):
        merged = {**fresh[module], **stale[module]}
        assert all(value is None for value in merged.values())
        assert set(fresh[module]) <= set(stale[module])


def test_legacy_and_shadow_scheduler_match_golden():
    golden = FakeRegistry().get_frontend_snapshot()
    for source in ('legacy', 'shadow'):
        scheduler = IndicatorScheduler(indicator_registry=FakeRegistry(), indicator_source=source, node_client=FakeNode())
        assert scheduler._compute_cycle_sync() == golden


def test_failed_node_expires_even_when_exchange_timestamp_does_not_advance(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("backend.indicators.node_source.time.monotonic", lambda: now[0])
    client = NodeSnapshotClient()
    client.stale_s = 15
    payload = {"schema": 1, "values": {"cvd_5m": 7}, "seq": 1, "last_trade_ts_ms": 1000}
    monkeypatch.setattr("backend.indicators.node_source.urlopen", lambda *a, **k: io.BytesIO(json.dumps(payload).encode()))
    client.poll_once()
    assert client.values_or_none(["cvd_5m"], 1000) == {"cvd_5m": 7}
    now[0] += 16
    assert client.state(1000)["fresh"] is False
    assert client.values_or_none(["cvd_5m"], 1000) == {"cvd_5m": None}
