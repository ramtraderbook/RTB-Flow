"""S15: AUTO's 422 names the rejecting indicators; default data paths don't depend on CWD."""
from pathlib import Path

from backend.api import generator_routes as routes

ROOT = Path(routes.__file__).resolve().parents[2]


def _strategy(module, indicator):
    return {'name': indicator, 'direction': 'LONG',
            'required_conditions': [{'module': module, 'indicator': indicator, 'operator': '==', 'value': True}]}


def test_partition_reports_the_unsupported_indicators_it_dropped():
    kept, dropped, unsupported, _ = routes._partition_screenable_strategies(
        [_strategy('depth', 'layering_detected'), _strategy('depth', 'bid_wall_count'),
         _strategy('orderflow', 'delta_5m')], catalog=None)
    assert [s['name'] for s in kept] == ['delta_5m']
    assert dropped == 2
    assert unsupported == ['depth.bid_wall_count', 'depth.layering_detected']


def test_default_paths_are_anchored_to_the_project_root(monkeypatch, tmp_path):
    monkeypatch.delenv('RTB_DATA_DIR', raising=False)
    monkeypatch.delenv('NAUTILUS_CACHE_DIR', raising=False)
    monkeypatch.chdir(tmp_path)
    assert routes._rtb_data_dir() == ROOT / 'data'
    assert routes._nautilus_cache_dir() == ROOT / 'data' / 'nautilus_indicator_cache' / 'btcusdt_precise'


def test_explicit_path_overrides_are_kept_verbatim(monkeypatch):
    monkeypatch.setenv('RTB_DATA_DIR', 'custom_data')
    monkeypatch.setenv('NAUTILUS_CACHE_DIR', 'custom_cache')
    assert routes._rtb_data_dir() == Path('custom_data')
    assert routes._nautilus_cache_dir() == Path('custom_cache')
