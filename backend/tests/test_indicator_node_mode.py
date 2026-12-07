"""Offline safety checks for the indicator node consumer."""

import io
import json

from backend.indicators.node_source import NodeSnapshotClient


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
