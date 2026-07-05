"""E3 (judgment-day round 2) — `_scoped_rmtree` residue guard.

`shutil.rmtree(path, ignore_errors=True)` silently swallows a locked-file
error on Windows, leaving the directory non-empty while the caller assumes
an empty dir. Each of the three `_scoped_rmtree` copies (fold_runner.py,
optimizer.py, scenarios/runner.py) must detect that residue and raise its
module's error instead of silently proceeding.
"""

from __future__ import annotations

import os

import pytest


def _make_dir_with_file(tmp_path, name="residue_dir"):
    d = tmp_path / name
    d.mkdir()
    (d / "locked_file.txt").write_text("residue")
    return str(d)


def test_fold_runner_scoped_rmtree_raises_on_residue(tmp_path, monkeypatch):
    from backend_nautilus.analysis.wfo import fold_runner
    from backend_nautilus.analysis.wfo.contracts import WfoError

    path = _make_dir_with_file(tmp_path)
    monkeypatch.setattr(fold_runner.shutil, "rmtree", lambda p, ignore_errors=True: None)

    with pytest.raises(WfoError):
        fold_runner._scoped_rmtree(path, str(tmp_path), context="test residue")


def test_optimizer_scoped_rmtree_raises_on_residue(tmp_path, monkeypatch):
    from backend_nautilus.analysis.wfo import optimizer
    from backend_nautilus.analysis.wfo.contracts import WfoError

    path = _make_dir_with_file(tmp_path)
    monkeypatch.setattr(optimizer.shutil, "rmtree", lambda p, ignore_errors=True: None)

    with pytest.raises(WfoError):
        optimizer._scoped_rmtree(path, str(tmp_path), context="test residue")


def test_scenarios_runner_scoped_rmtree_raises_on_residue(tmp_path, monkeypatch):
    from backend_nautilus.analysis.scenarios import runner
    from backend_nautilus.analysis.scenarios.contracts import ScenarioError

    path = _make_dir_with_file(tmp_path)
    monkeypatch.setattr(runner.shutil, "rmtree", lambda p, ignore_errors=True: None)

    with pytest.raises(ScenarioError):
        runner._scoped_rmtree(path, str(tmp_path), context="test residue")


def test_fold_runner_scoped_rmtree_succeeds_when_rmtree_actually_empties_dir(tmp_path):
    """Sanity: the normal (non-residue) path must still succeed — rmtree
    genuinely empties the dir, so no residue is detected."""
    from backend_nautilus.analysis.wfo import fold_runner

    path = _make_dir_with_file(tmp_path)
    fold_runner._scoped_rmtree(path, str(tmp_path), context="test no residue")
    assert not os.path.isdir(path)
