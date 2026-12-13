import pytest

from backend_nautilus.tests._engineering_r4_reader import BoundaryError, check_inventory, unavailable_funding


def test_r4_inventory_requires_latency_and_excludes_reserved_stages():
    check_inventory('LATENCY_PASSED', ['scenarios', 'latency'], ['monte_carlo'], [('SCENARIOS_PASSED', 'LATENCY_PASSED')])
    for args in [
        ('SCENARIOS_PASSED', [], [], []),
        ('LATENCY_PASSED', ['oos'], [], []),
        ('LATENCY_PASSED', [], ['paper'], []),
        ('LATENCY_PASSED', [], [], [('LATENCY_PASSED', 'OOS_PASSED')]),
    ]:
        with pytest.raises(BoundaryError):
            check_inventory(*args)


def test_unavailable_funding_uses_real_loader_and_restores(tmp_path, monkeypatch):
    from backend_nautilus.backtest import funding_rates
    original = funding_rates._DATA_PATH
    monkeypatch.setattr(funding_rates, '_TABLE_LOADED', False)
    monkeypatch.setattr(funding_rates, '_TABLE', None)
    monkeypatch.setattr(funding_rates, '_TABLE_ERROR', None)
    with unavailable_funding(tmp_path):
        assert funding_rates.table_meta() is None
    assert funding_rates._DATA_PATH == original
    assert not funding_rates._TABLE_LOADED


def test_unavailable_funding_rejects_preloaded_or_existing(tmp_path, monkeypatch):
    from backend_nautilus.backtest import funding_rates
    monkeypatch.setattr(funding_rates, '_TABLE_LOADED', True)
    with pytest.raises(BoundaryError):
        with unavailable_funding(tmp_path):
            pass
    monkeypatch.setattr(funding_rates, '_TABLE_LOADED', False)
    (tmp_path / 'unavailable-funding.json').write_text('{}')
    with pytest.raises(BoundaryError):
        with unavailable_funding(tmp_path):
            pass
