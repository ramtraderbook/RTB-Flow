"""judgment-day round 3 re-judge (FIX 4) — `_scoped_rmtree` strict containment.

`_scoped_rmtree(path, allowed_root, ...)` used to accept `path == allowed_root`
(the `or resolved_path != resolved_root` allowance), letting a caller delete
the ENTIRE allowed root without raising. Each of the three copies
(fold_runner.py, optimizer.py, scenarios/runner.py) must now require STRICT
containment: `path` must be a proper descendant of `allowed_root`.
"""

from __future__ import annotations

import os

import pytest


def test_fold_runner_scoped_rmtree_rejects_root_itself(tmp_path):
    from backend_nautilus.analysis.wfo import fold_runner
    from backend_nautilus.analysis.wfo.contracts import WfoError

    root = str(tmp_path)
    with pytest.raises(WfoError):
        fold_runner._scoped_rmtree(root, root, context="test root escape")
    assert os.path.isdir(root)


def test_fold_runner_scoped_rmtree_accepts_child_path(tmp_path):
    from backend_nautilus.analysis.wfo import fold_runner

    child = tmp_path / "child"
    child.mkdir()
    fold_runner._scoped_rmtree(str(child), str(tmp_path), context="test child ok")
    assert not child.exists()


def test_optimizer_scoped_rmtree_rejects_root_itself(tmp_path):
    from backend_nautilus.analysis.wfo import optimizer
    from backend_nautilus.analysis.wfo.contracts import WfoError

    root = str(tmp_path)
    with pytest.raises(WfoError):
        optimizer._scoped_rmtree(root, root, context="test root escape")
    assert os.path.isdir(root)


def test_optimizer_scoped_rmtree_accepts_child_path(tmp_path):
    from backend_nautilus.analysis.wfo import optimizer

    child = tmp_path / "child"
    child.mkdir()
    optimizer._scoped_rmtree(str(child), str(tmp_path), context="test child ok")
    assert not child.exists()


def test_scenarios_runner_scoped_rmtree_rejects_root_itself(tmp_path):
    from backend_nautilus.analysis.scenarios import runner
    from backend_nautilus.analysis.scenarios.contracts import ScenarioError

    root = str(tmp_path)
    with pytest.raises(ScenarioError):
        runner._scoped_rmtree(root, root, context="test root escape")
    assert os.path.isdir(root)


def test_scenarios_runner_scoped_rmtree_accepts_child_path(tmp_path):
    from backend_nautilus.analysis.scenarios import runner

    child = tmp_path / "child"
    child.mkdir()
    runner._scoped_rmtree(str(child), str(tmp_path), context="test child ok")
    assert not child.exists()


# --- Escape via a NONEXISTENT path (FIX 4 reordering: the scope check must run
# BEFORE the existence check, so an escaping path that doesn't exist still
# raises instead of silently early-returning). One case per copy. ---


def test_fold_runner_scoped_rmtree_rejects_nonexistent_escape(tmp_path):
    from backend_nautilus.analysis.wfo import fold_runner
    from backend_nautilus.analysis.wfo.contracts import WfoError

    root = str(tmp_path / "root")
    os.makedirs(root)
    escaping = str(tmp_path / "elsewhere" / "child")  # outside root, does NOT exist
    with pytest.raises(WfoError):
        fold_runner._scoped_rmtree(escaping, root, context="test nonexistent escape")


def test_optimizer_scoped_rmtree_rejects_nonexistent_escape(tmp_path):
    from backend_nautilus.analysis.wfo import optimizer
    from backend_nautilus.analysis.wfo.contracts import WfoError

    root = str(tmp_path / "root")
    os.makedirs(root)
    escaping = str(tmp_path / "elsewhere" / "child")
    with pytest.raises(WfoError):
        optimizer._scoped_rmtree(escaping, root, context="test nonexistent escape")


def test_scenarios_runner_scoped_rmtree_rejects_nonexistent_escape(tmp_path):
    from backend_nautilus.analysis.scenarios import runner
    from backend_nautilus.analysis.scenarios.contracts import ScenarioError

    root = str(tmp_path / "root")
    os.makedirs(root)
    escaping = str(tmp_path / "elsewhere" / "child")
    with pytest.raises(ScenarioError):
        runner._scoped_rmtree(escaping, root, context="test nonexistent escape")
