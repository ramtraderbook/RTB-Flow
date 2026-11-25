"""Hot-path caches in Volume Profile and BarStats must not change any published value."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import random

from backend_nautilus.indicators.general import volume_profile as vp
from backend_nautilus.indicators.general.bar_stats import TIMEFRAMES, BarStatsCalculator


def _reference_age_days(date_formed, now_ms):
    try:
        formed = datetime.fromisoformat(date_formed.replace("Z", "+00:00"))
        now_dt = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc)
        return (now_dt - formed).days
    except (ValueError, TypeError):
        return 0


def test_age_days_matches_uncached_parse_for_every_date_form():
    calc = vp.VolumeProfileCalculator()
    dates = ["2026-03-01T04:00:00Z", "2026-03-01T04:00:00+00:00", "2026-02-27T23:59:59.999000+00:00",
             "2026-03-01", "not-a-date", ""]  # naive and invalid dates both give 0, as before
    for now_ms in (1773000000000, 1773000000000, 1773086399999, 1773086400000, 1775000000000):
        calc._current_ts_ms = now_ms
        for _ in range(2):  # second pass is served from the caches
            assert [calc._calc_age_days(d) for d in dates] == [_reference_age_days(d, now_ms) for d in dates]


def test_non_string_dates_keep_raising_like_before():
    import pytest
    calc = vp.VolumeProfileCalculator()
    calc._current_ts_ms = 1773000000000
    # Not routed through the hashable cache: same AttributeError as the uncached code.
    for bad in (None, ["2026-03-01"], 20260301):
        with pytest.raises(AttributeError):
            calc._calc_age_days(bad)


def test_parsed_dates_are_reused_across_publications():
    vp._parse_date_formed.cache_clear()
    calc = vp.VolumeProfileCalculator()
    calc._current_ts_ms = 1773000000000
    for _ in range(50):
        calc._calc_age_days("2026-03-01T04:00:00Z")
    info = vp._parse_date_formed.cache_info()
    assert info.misses == 1 and info.hits == 49


def test_bar_stats_key_names_and_order_are_unchanged():
    calc = BarStatsCalculator()
    result = calc.update_trade({"timestamp": 1773000000000, "price": 70000.0, "quantity": 0.5, "is_buyer_maker": False})
    assert list(result) == list(TIMEFRAMES)
    for tf, values in result.items():
        assert list(values) == [f"bar_stats_{tf}_{k}" for k in (
            "current", "last", "avg_volume", "avg_delta", "avg_oi_change", "volume_stddev",
            "delta_stddev", "vol_vs_avg_pct", "delta_vs_avg_pct")]


def test_bar_stats_repeated_runs_are_identical_across_bar_closes():
    def run():
        rng = random.Random(5)
        calc = BarStatsCalculator()
        out = []
        ts = 1773000000000
        for i in range(4000):
            ts += rng.randrange(0, 90_000)
            if i % 300 == 0:
                calc.update_oi(1e9 + rng.random() * 1e6)
            out.append(repr(calc.update_trade({"timestamp": ts, "price": 70000 + rng.random() * 500,
                                              "quantity": rng.random(), "is_buyer_maker": rng.random() < 0.5})))
        return out
    assert run() == run()


# Digest recorded with the code before these caches (cbdd7c74) and reproduced
# by the cached code: it pins published values to the uncached behaviour, not
# only to themselves.
_PRE_CACHE_DIGEST = "30082349bde003a6fcfc7129235ce3f6fb9b305fc83f53f2f855bb02e3192bab"


def test_outputs_match_digest_recorded_before_the_caches():
    h = hashlib.sha256()
    rng = random.Random(20261124)
    calc = BarStatsCalculator()
    ts = 1773000000000
    for i in range(20000):
        ts += rng.randrange(0, 120_000)
        if i % 97 == 0:
            calc.update_oi(1e9 + rng.random() * 1e7)
        h.update(repr(calc.update_trade({"timestamp": ts, "price": 70000 + rng.random() * 900,
                                         "quantity": rng.random() * 2,
                                         "is_buyer_maker": rng.random() < 0.5})).encode())
    h.update(repr([calc.get_history(tf, 24) for tf in ("5m", "1h", "1D")]
                  if hasattr(calc, "get_history") else None).encode())
    vpc = vp.VolumeProfileCalculator()
    dates = ["2026-03-01T04:00:00Z", "2026-02-27T23:59:59.999000+00:00", "2026-01-15T12:00:00+00:00", "bad", ""]
    for _ in range(3000):
        vpc._current_ts_ms = 1773000000000 + rng.randrange(0, 90 * 86_400_000)
        h.update(repr([vpc._calc_age_days(rng.choice(dates)) for _ in range(4)]).encode())
    assert h.hexdigest() == _PRE_CACHE_DIGEST
