"""Hash inclusion and exclusions tested only on temporary copies."""
from pathlib import Path
import shutil

from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
from backend_nautilus.tests.test_code_hash_coverage import _copy_hashed_inputs_to


def test_catalog_helpers_included_in_code_hash(tmp_path):
    _copy_hashed_inputs_to(tmp_path, Path(__file__).resolve().parents[2])
    before = _compute_hash_for_backend_nautilus(tmp_path)
    path = tmp_path / 'backend_nautilus/data/catalog_helpers.py'
    path.write_bytes(path.read_bytes() + b'\n# mutation\n')
    assert _compute_hash_for_backend_nautilus(tmp_path) != before


def test_simulator_and_metrics_remain_excluded_from_code_hash(tmp_path):
    root = Path(__file__).resolve().parents[2]
    _copy_hashed_inputs_to(tmp_path, root)
    before = _compute_hash_for_backend_nautilus(tmp_path)
    for relative in ('backend_nautilus/backtest/simulator.py', 'backend_nautilus/backtest/metrics.py'):
        path = tmp_path / relative
        shutil.copy2(root / relative, path)
        path.write_bytes(path.read_bytes() + b'\n# mutation\n')
    assert _compute_hash_for_backend_nautilus(tmp_path) == before
