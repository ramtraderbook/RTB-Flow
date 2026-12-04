"""Replay bootstrap must use its own checkout and the active interpreter."""
import ast
import subprocess
import sys
import tempfile
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run_backtest_nautilus.py"


def test_shifted_replay_bootstrap_uses_staged_root_and_installed_dependency():
    # Execute only the real bootstrap, stopping before CLI imports/side effects.
    source = SCRIPT.read_text(encoding="utf-8")
    tree = ast.parse(source)
    boundary = next(node for node in tree.body if isinstance(node, ast.ImportFrom)
                    and node.module == "backend_nautilus.signals.models")
    bootstrap = "\n".join(source.splitlines()[:boundary.lineno - 1])
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "shifted checkout"
        scripts = root / "scripts"
        scripts.mkdir(parents=True)
        (root / "replay_root_probe.py").write_text("origin = 'staged'\n", encoding="utf-8")
        fixture = scripts / "bootstrap.py"
        fixture.write_text(bootstrap + '''
external = "C:/Users/ramir/Desktop/RTB-Flow-v1.0"
assert external not in sys.path, sys.path
assert sys.path[0] == PROJECT_ROOT
import importlib.abc
class Guard(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        assert external not in sys.path, sys.path
sys.meta_path.insert(0, Guard())
import replay_root_probe
import pytest
assert replay_root_probe.origin == "staged"
assert replay_root_probe.__file__.startswith(PROJECT_ROOT)
assert pytest.__file__
''', encoding="utf-8")
        result = subprocess.run([sys.executable, "-I", "-B", str(fixture)],
                                capture_output=True, text=True, cwd=temp)
        assert result.returncode == 0, result.stderr
