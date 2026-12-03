# The installed engine version is part of the Cribado cache identity.
import nautilus_trader
import pytest

from backend_nautilus.backtest import cache


def test_engine_version_changes_cache_identity(monkeypatch, tmp_path):
    monkeypatch.setattr(nautilus_trader, '__version__', '1.227.0')
    old = cache._compute_hash_for_backend_nautilus(tmp_path)
    monkeypatch.setattr(nautilus_trader, '__version__', '1.231.0')
    new = cache._compute_hash_for_backend_nautilus(tmp_path)
    assert old != new
    assert new == cache._compute_hash_for_backend_nautilus(tmp_path)


def test_missing_version_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(nautilus_trader, '__version__', '')
    with pytest.raises(RuntimeError, match='Cannot determine NautilusTrader version'):
        cache._compute_hash_for_backend_nautilus(tmp_path)
