"""`features/volume_profile.py` — Cribado-cache adapter + klines fallback
(design.md Decision B).

Monkeypatches the LAZY `backend_nautilus`/`backend.backtest.data_loader`
imports at their call sites so this suite stays nautilus-free on the
default venv (per the apply-phase instruction: "use a synthetic
DayCache-like fixture (monkeypatch the lazy loader)").
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pandas as pd
import pytest

from backend.probability.features import volume_profile as vp_module
from backend.probability.features.base import (
    FEATURE_SOURCE_CACHE,
    FEATURE_SOURCE_KLINES_FALLBACK,
)


@dataclass
class _FakeSnapshot:
    timestamp_ms: int
    values: dict[str, Any] = field(default_factory=dict)


@dataclass
class _FakeDayCache:
    snapshots: list[_FakeSnapshot]


class _FakeCacheStorage:
    def __init__(self, day_cache: _FakeDayCache | None) -> None:
        self._day_cache = day_cache

    def __call__(self, cache_dir) -> "_FakeCacheStorage":  # mimics CacheStorage(cache_dir)
        return self

    def load(self, key) -> _FakeDayCache | None:
        return self._day_cache


def test_resolves_from_cache_last_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    day_cache = _FakeDayCache(
        snapshots=[
            _FakeSnapshot(1, {"vah_1D": 10.0, "val_1D": 5.0, "vpoc_1D": 7.0}),
            _FakeSnapshot(2, {"vah_1D": 11.0, "val_1D": 6.0, "vpoc_1D": 8.0}),
        ]
    )

    def _fake_resolve_from_cache(date, *, symbol, cache_dir):
        return vp_module._extract_vp(day_cache.snapshots[-1].values, source=FEATURE_SOURCE_CACHE)

    monkeypatch.setattr(vp_module, "_resolve_from_cache", _fake_resolve_from_cache)

    result = vp_module.resolve_prior_day_vp_levels("2026-01-01")
    assert result.available
    assert result.source == FEATURE_SOURCE_CACHE
    assert result.values == {"vah_1D": 11.0, "val_1D": 6.0, "vpoc_1D": 8.0}


def test_cache_unavailable_falls_back_to_klines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        vp_module, "_resolve_from_cache", lambda date, *, symbol, cache_dir: vp_module.FeatureResult.unavailable()
    )

    klines_df = pd.DataFrame(
        [
            {"open": 90.0, "high": 100.0, "low": 80.0, "close": 95.0, "volume": 10.0},
            {"open": 95.0, "high": 105.0, "low": 90.0, "close": 100.0, "volume": 20.0},
        ]
    )

    class _FakeLoader:
        def __init__(self, data_dir: str) -> None:
            self.data_dir = data_dir

        def load_klines_1m(self, date_from, date_to, symbol="btcusdt"):
            return klines_df

    class _FakeVPCalculator:
        def __init__(self) -> None:
            self._seeded = False

        def seed_trade_based(self, tf, klines) -> None:
            self._seeded = tf == "1D" and len(klines) == 2

        def get_vp_levels(self, tf) -> dict:
            assert self._seeded
            return {"vpoc": 97.0, "vah": 102.0, "val": 88.0}

    import backend.backtest.data_loader as data_loader_module
    import backend_nautilus.indicators.general.volume_profile as real_vp_module

    monkeypatch.setattr(data_loader_module, "DataLoader", _FakeLoader)
    monkeypatch.setattr(real_vp_module, "VolumeProfileCalculator", _FakeVPCalculator)

    result = vp_module.resolve_prior_day_vp_levels("2026-01-01")
    assert result.available
    assert result.source == FEATURE_SOURCE_KLINES_FALLBACK
    assert result.values == {"vah_1D": 102.0, "val_1D": 88.0, "vpoc_1D": 97.0}


def test_neither_source_available_is_honestly_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        vp_module, "_resolve_from_cache", lambda date, *, symbol, cache_dir: vp_module.FeatureResult.unavailable()
    )

    class _EmptyLoader:
        def __init__(self, data_dir: str) -> None:
            self.data_dir = data_dir

        def load_klines_1m(self, date_from, date_to, symbol="btcusdt"):
            return pd.DataFrame()

    import backend.backtest.data_loader as data_loader_module

    monkeypatch.setattr(data_loader_module, "DataLoader", _EmptyLoader)

    result = vp_module.resolve_prior_day_vp_levels("2026-01-01")
    assert not result.available
    assert result.values is None
