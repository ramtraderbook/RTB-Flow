"""Live actor discovery uses canonical slots across Python and native hosts."""

import ast
import os
from pathlib import Path
import subprocess
import sys

from backend_nautilus.indicators.depth.layering_actor import LayeringActor
from backend_nautilus.indicators.general.oi_tracker_actor import OITrackerActor
from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
from backend_nautilus.live.actor_lookup import find_actor


def test_python_lookup_does_not_load_native_modules():
    root = Path(__file__).resolve().parents[2]
    script = """
import sys
sys.path.insert(0, sys.argv[1])
forbidden = {
    'backend_nautilus.native.engine_native',
    'backend_nautilus.indicators.native_engine_actor',
    'rtb_indicator_engine',
}
class BlockNative:
    def find_spec(self, fullname, path=None, target=None):
        if fullname in forbidden:
            raise AssertionError('native loader invoked: ' + fullname)
sys.meta_path.insert(0, BlockNative())
from backend_nautilus.live.actor_lookup import find_actor
from backend_nautilus.indicators.depth.layering_actor import LayeringActor
actor = LayeringActor(registry=None)
assert find_actor([actor], 'layering') is actor
assert find_actor([actor], 'ohlcv') is None
assert not forbidden.intersection(sys.modules)
"""
    env = os.environ.copy()
    env.pop("RTB_NATIVE_ENGINE", None)
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(root)],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


class DerivedOITracker(OITrackerActor):
    pass


class StubEngine:
    def key_table(self):
        return []


def test_finds_python_oi_and_subclass(tmp_path):
    actor = OITrackerActor(registry=None, data_dir=tmp_path)
    derived = DerivedOITracker(registry=None, data_dir=tmp_path)
    assert find_actor([actor], "oi_tracker") is actor
    assert find_actor([derived], "oi_tracker") is derived


def test_finds_native_oi_slot(tmp_path):
    actor = NativeEngineActor(registry=None, data_dir=tmp_path, slot="oi_tracker", engine=StubEngine())
    assert find_actor([actor], "oi_tracker") is actor
    assert find_actor([actor], "layering") is None
    # Native hosts inherit OHLCVActor regardless of their actual slot.
    assert find_actor([actor], "ohlcv") is None


def test_finds_layering_and_absent():
    actor = LayeringActor(registry=None)
    assert find_actor([actor], "layering") is actor
    assert find_actor([actor], "oi_tracker") is None
    assert find_actor([], "oi_tracker") is None


def _launcher_expression(name):
    launcher = Path(__file__).resolve().parents[2] / "scripts/run_live_nautilus.py"
    tree = ast.parse(launcher.read_text(encoding="utf-8"))
    expression = next(
        node.value for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == name for target in node.targets)
    )
    return compile(ast.Expression(expression), str(launcher), "eval")


def test_launcher_finds_renamed_native_oi_host(tmp_path):
    class RenamedOIHost(NativeEngineActor):
        pass

    oi = RenamedOIHost(registry=None, data_dir=tmp_path, slot="oi_tracker", engine=StubEngine())
    funding = NativeEngineActor(registry=None, data_dir=tmp_path, slot="funding", engine=StubEngine())
    discovery = _launcher_expression("_oi_actor_inst")
    assert eval(discovery, {"actors_all": [funding, oi], "find_actor": find_actor}) is oi
    assert eval(discovery, {"actors_all": [funding], "find_actor": find_actor}) is None


def test_launcher_finds_renamed_layering_actor():
    class RenamedLayeringActor(LayeringActor):
        pass

    layering = RenamedLayeringActor(registry=None)
    discovery = _launcher_expression("_layering_actor_inst")
    assert eval(discovery, {
        "actors_all": [layering], "find_actor": find_actor, "_layering_needed": True,
    }) is layering
    assert eval(discovery, {
        "actors_all": [layering], "find_actor": find_actor, "_layering_needed": False,
    }) is None
