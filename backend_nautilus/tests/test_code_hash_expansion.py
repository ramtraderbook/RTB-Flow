"""Cache hash expansion tests, isolated from the active worktree."""
from pathlib import Path

import pytest

from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
from backend_nautilus.tests.test_code_hash_coverage import _copy_hashed_inputs_to


@pytest.mark.parametrize('relative_path', [
    'backend_nautilus/backtest/bar_snapshot_actor.py',
    'backend_nautilus/backtest/engine_runner.py',
    'backend_nautilus/registry/adapter.py',
    'backend_nautilus/backtest/actor_planner.py',
])
def test_specific_file_included_in_hash(tmp_path, relative_path):
    _copy_hashed_inputs_to(tmp_path, Path(__file__).resolve().parents[2])
    before = _compute_hash_for_backend_nautilus(tmp_path)
    path = tmp_path / relative_path
    path.write_bytes(path.read_bytes() + b'\n# mutation\n')
    assert _compute_hash_for_backend_nautilus(tmp_path) != before


def test_indicator_dir_change_still_changes_hash(tmp_path):
    _copy_hashed_inputs_to(tmp_path, Path(__file__).resolve().parents[2])
    path = next((tmp_path / 'backend_nautilus/indicators/general').rglob('*.py'))
    before = _compute_hash_for_backend_nautilus(tmp_path)
    path.write_bytes(path.read_bytes() + b'\n# mutation\n')
    assert _compute_hash_for_backend_nautilus(tmp_path) != before
