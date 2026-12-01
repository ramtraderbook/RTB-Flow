import asyncio

from backend.indicators.general.open_interest import OITracker


class Client:
    def __init__(self):
        self.value = 100.0
        self.timestamp = 1000

    async def get_open_interest(self):
        return {"oi": self.value, "timestamp": self.timestamp}


def poll(tracker, client, value, timestamp):
    client.value, client.timestamp = value, timestamp
    return asyncio.run(tracker.poll())


def test_percentiles_include_new_extremes_between_samples():
    client = Client()
    tracker = OITracker(client)
    base = 1_800_000_000_000
    for i in range(12):
        poll(tracker, client, 100.0 + i, base + i * 1_800_000)
    high = poll(tracker, client, 200.0, base + 11 * 1_800_000 + 60_000)
    assert high['oi_percentile_24h'] == 100.0
    assert high['oi_percentile_week'] == 100.0
    low = poll(tracker, client, 50.0, base + 11 * 1_800_000 + 120_000)
    assert low['oi_percentile_24h'] == 0.0
    assert low['oi_percentile_week'] == 0.0


def test_empty_single_constant_and_degraded_week():
    client = Client()
    tracker = OITracker(client)
    first = poll(tracker, client, 100.0, 1000)
    assert first['oi_percentile_24h'] == 50.0
    assert first['oi_percentile_week'] is None
    base = 1_800_000_000_000
    for i in range(12):
        result = poll(tracker, client, 100.0, base + i * 1_800_000)
        assert result['oi_percentile_24h'] == 50.0
        assert result['oi_percentile_week'] == (50.0 if i >= 9 else None)
