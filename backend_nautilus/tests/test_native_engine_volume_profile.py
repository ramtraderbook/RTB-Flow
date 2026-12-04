"""Trade-by-trade Volume Profile accumulation and calendar rollover parity."""
from datetime import datetime, timezone
import pickle
import sys
import pytest
from backend_nautilus.tests.native_parity_helpers import assert_writes_equal

from backend_nautilus.indicators.general import volume_profile as vp
from backend_nautilus.native.engine_native import IndicatorEngine


@pytest.mark.parametrize('stamp', [1785715200000, 0])
def test_seeded_naked_vpoc_age_and_missing_time(stamp):
    from backend_nautilus.indicators.errors import MissingSimTimeError
    oracle = vp.VolumeProfileCalculator()
    oracle._naked.add(90000.0, '1D', '2026-07-01T00:00:00Z', 1.0)
    engine = IndicatorEngine()
    engine.volume_profile_seed_trade_state(oracle._trade_calcs, oracle._bar_starts, oracle._naked.get_all_by_category())
    oracle.update_trade({'timestamp': stamp, 'price': 100000.0, 'quantity': 1.0, 'is_buyer_maker': False})
    if stamp == 0:
        with pytest.raises(MissingSimTimeError) as expected_error:
            oracle.get_indicators()
        with pytest.raises(MissingSimTimeError) as actual_error:
            engine.volume_profile_on_trade(0, 100000.0, 1.0, False)
        assert str(actual_error.value) == str(expected_error.value)
    else:
        expected = list(oracle.get_indicators().items())
        actual = engine.volume_profile_on_trade(stamp * 1_000_000, 100000.0, 1.0, False)
        assert_writes_equal(actual, expected)
        assert dict(actual)['naked_vpoc_nearest']['age_days'] == 33
        assert dict(actual)['naked_vpocs_daily'][0]['age_days'] == 33


@pytest.mark.parametrize('date', ['2026-07-01T00:00:00Z', '2026-07-01 10:30',
                                  '2026-07-01T03:00:00+02:00', 'invalid'])
def test_naked_vpoc_date_parsing_parity(date):
    stamp = 1785715200000
    oracle = vp.VolumeProfileCalculator()
    oracle._naked.add(90000.0, '1D', date, 1.0)
    engine = IndicatorEngine()
    engine.volume_profile_seed_trade_state(oracle._trade_calcs, oracle._bar_starts,
                                           oracle._naked.get_all_by_category())
    oracle.update_trade({'timestamp': stamp, 'price': 100000.0, 'quantity': 1.0,
                         'is_buyer_maker': False})
    assert_writes_equal(engine.volume_profile_on_trade(stamp * 1_000_000, 100000.0, 1.0, False),
                        list(oracle.get_indicators().items()))


def test_engine_trade_does_not_import_legacy_vp_extension(monkeypatch):
    monkeypatch.setitem(sys.modules, "backend_nautilus.native.vp_native", None)
    engine = IndicatorEngine()
    engine.volume_profile_update_trade(1785715200000, 100.0, 1.0, False)
    assert engine.volume_profile_debug_state()["profiles"]["4h"][100.0]["vol"] == 1.0


def test_publication_matches_python_throttle_and_taps():
    oracle = vp.VolumeProfileCalculator()
    engine = IndicatorEngine()
    hourly = [{"high": 110.0, "low": 90.0, "close": 100.0, "volume": 1.0, "timestamp": 1}]
    daily = [{"high": 120.0, "low": 100.0, "close": 110.0, "volume": 2.0, "timestamp": 1}]
    engine.volume_profile_seed_klines(hourly, daily)
    oracle.update_from_klines_1h(hourly)
    oracle.update_from_klines_1d(daily)
    last_publish = -250
    start = int(datetime(2026, 8, 2, 23, 59, tzinfo=timezone.utc).timestamp() * 1000)
    for delta, price in ((0, 100.0), (249, 101.0), (250, 100.0), (59_000, 100.0), (60_000, 120.0), (60_250, 100.0), (181_000, 100.0)):
        stamp = start + delta
        if delta == 60_000:
            hourly.append({"high": 140.0, "low": 120.0, "close": 130.0, "volume": 3.0, "timestamp": stamp - 1})
            daily.append({"high": 140.0, "low": 120.0, "close": 130.0, "volume": 3.0, "timestamp": stamp - 1})
            engine.volume_profile_seed_klines(hourly, daily)
            oracle.update_from_klines_1h(hourly)
            oracle.update_from_klines_1d(daily)
        oracle.update_trade({"timestamp": stamp, "price": price, "quantity": 0.1, "is_buyer_maker": False})
        expected = []
        if stamp - last_publish >= 250:
            expected = list(oracle.get_indicators().items())
            last_publish = stamp
        actual = engine.volume_profile_on_trade(stamp * 1_000_000, price, 0.1, False)
        assert_writes_equal(actual, expected)
        if delta == 0:
            assert dict(actual)["vpoc_4h_tap"] is False
        if delta == 250:
            assert dict(actual)["vpoc_4h_tap"] is True
        if delta == 60_000:
            assert dict(actual)["vpoc_4h_tap"] is False
            assert dict(actual)["vpoc_1M"] == 130.0
        engine = pickle.loads(pickle.dumps(engine))


def test_volume_profile_selection_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.engine_runner import _make_volume_profile_actor, _canonical_actor_name
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.registry.adapter import RegistryAdapter
    monkeypatch.delenv("RTB_NATIVE_ENGINE", raising=False)
    off = _make_volume_profile_actor(RegistryAdapter(), tmp_path, 0)
    off_hash = _compute_hash_for_backend_nautilus()
    assert type(off).__name__ == "VolumeProfileActor"
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "volume_profile")
    native = _make_volume_profile_actor(RegistryAdapter(), tmp_path, 0)
    assert type(native).__name__ == "NativeEngineActor"
    assert _canonical_actor_name(native) == "VolumeProfileActor"
    assert _compute_hash_for_backend_nautilus() != off_hash


def test_host_seed_and_daily_refresh_match_python(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from nautilus_trader.model.enums import AggressorSide
    import backend_nautilus.indicators.general.volume_profile_actor as source
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor

    class Recorder:
        def __init__(self): self.writes = []
        def set(self, key, value): self.writes.append((key, value))

    start = int(datetime(2026, 8, 2, 23, 59, tzinfo=timezone.utc).timestamp() * 1000)
    monkeypatch.setattr(source, "aggregate_klines_1h", lambda *a, **k: [])
    monkeypatch.setattr(source, "aggregate_klines_1d", lambda *a, **k: [])
    monkeypatch.setattr(source, "load_klines_1m_df", lambda *a, **k: None)
    monkeypatch.setattr(source, "closed_minutes", lambda *a: None)
    monkeypatch.setattr(source, "ohlcv_from_minutes", lambda *a: None)
    seed = {"high": 110.0, "low": 90.0, "close": 100.0, "volume": 2.0, "timestamp": start - 60_000}
    monkeypatch.setattr(source, "current_bar_klines", lambda *a: {"4h": [seed], "1D": [seed], "1W": [seed]})
    monkeypatch.setattr(source, "naked_vpoc_history", lambda *a, **k: {"4h": [{"price": 80.0, "timeframe": "4h", "date_formed": "2026-08-02 12:00", "volume": 1.0}], "daily": [], "weekly": [], "monthly": []})
    left, right = Recorder(), Recorder()
    oracle = source.VolumeProfileActor(left, data_dir=tmp_path, replay_start_ms=start)
    actor = NativeEngineActor(right, data_dir=tmp_path, replay_start_ms=start, slot="volume_profile")
    oracle._seed(); actor._seed()
    for delta, price in ((0, 100.0), (59_000, 110.0), (60_000, 120.0), (60_250, 121.0)):
        tick = SimpleNamespace(ts_event=(start + delta)*1_000_000, price=price, size=1.0, aggressor_side=AggressorSide.BUYER)
        oracle.on_trade_tick(tick); actor.on_trade_tick(tick)
        assert_writes_equal(right.writes, left.writes)


def test_trade_profiles_and_naked_vpocs_across_calendar_boundaries(monkeypatch):
    monkeypatch.setattr(vp, "_VPCalculator", vp.PyVPCalculator)
    monkeypatch.setattr(vp, "NakedVPOCTracker", vp.PyNakedVPOCTracker)
    oracle = vp.VolumeProfileCalculator()
    engine = IndicatorEngine()
    events = [
        ("2026-08-02T19:59:59", 100.0, 0.1, False),
        ("2026-08-02T19:59:59", 110.0, 0.2, True),
        ("2026-08-02T20:00:00", 130.0, 0.3, False),
        ("2026-08-02T23:59:59", 120.0, 0.2, True),
        ("2026-08-03T00:00:00", 150.0, 0.4, False),
        ("2026-08-03T00:00:01", 100.0, 0.1, True),
        ("2026-08-04T04:00:00", 170.0, 0.5, False),
    ]
    for date, price, qty, maker in events:
        stamp = int(datetime.fromisoformat(date).replace(tzinfo=timezone.utc).timestamp() * 1000)
        closed = oracle.update_trade({"timestamp": stamp, "price": price, "quantity": qty, "is_buyer_maker": maker})
        result = engine.volume_profile_update_trade(stamp, price, qty, maker)
        assert result[0] == closed["naked_vpocs_removed"]
        by_tf = {bar["tf"]: bar for bar in closed["closed_bars"]}
        for tf, native in zip(("4h", "1D", "1W"), result[1:]):
            if tf not in by_tf:
                assert native is None
            else:
                expected_bar = by_tf[tf]
                assert native["bar_start_ms"] == expected_bar["bar_start_ms"]
                assert {key: native["closed"][key] for key in ("vpoc", "vah", "val", "total_volume")} == {
                    key: expected_bar[key] for key in ("vpoc", "vah", "val", "total_volume")
                }
        expected = {
            "profiles": {tf: {p: dict(v) for p, v in calc._profile.items()} for tf, calc in oracle._trade_calcs.items()},
            "bar_starts": dict(oracle._bar_starts),
            "naked": oracle._naked.get_all_by_category(),
        }
        assert engine.volume_profile_debug_state() == expected
        engine = pickle.loads(pickle.dumps(engine))
        assert engine.volume_profile_debug_state() == expected
