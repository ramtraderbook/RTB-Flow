"""Synthetic identity controls; these do not prove a compiled wheel import."""
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import types
import zipfile

import pytest

SCRIPT = Path(__file__).with_name('verify_publisher_wheel.py')
spec = importlib.util.spec_from_file_location('verifier_identity', SCRIPT)
v = importlib.util.module_from_spec(spec)
spec.loader.exec_module(v)


def test_cli_rejects_nonisolated(tmp_path):
    p = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path / 'x.whl'), '--source-root', str(tmp_path / 'source')], cwd=tmp_path, capture_output=True, text=True)
    assert p.returncode != 0
    assert 'isolated mode' in p.stderr


def test_interpreter_identity(tmp_path, monkeypatch):
    root = tmp_path / 'venv'
    (root / 'Scripts').mkdir(parents=True)
    exe = root / 'Scripts' / 'python.exe'
    exe.write_bytes(b'')
    base = tmp_path / 'base.exe'
    base.write_bytes(b'')
    monkeypatch.setenv('PUBLISHER_VERIFY_VENV', str(root))
    monkeypatch.setenv('PYO3_PYTHON', str(base))
    state = dict(isolated=True, implementation='CPython', version='3.14.4', pointer_bytes=8, platform='win32', prefix=str(root), base_prefix=str(tmp_path), executable=str(exe), base_executable=str(base))
    v.verify_interpreter(**state)
    for key, value in [('isolated', False), ('implementation', 'PyPy'), ('version', '3.14.3'), ('pointer_bytes', 4), ('platform', 'linux'), ('prefix', str(tmp_path)), ('executable', str(base)), ('base_executable', str(exe))]:
        with pytest.raises(ValueError):
            v.verify_interpreter(**(state | {key: value}))
    monkeypatch.delenv('PYO3_PYTHON')
    with pytest.raises(ValueError):
        v.verify_interpreter(**state)


def test_existing_extension_origin_api(tmp_path):
    site = tmp_path / 'site'
    names = ['nautilus_trader/common/component.pyd', 'nautilus_trader/backtest/engine.pyd']
    wheel = tmp_path / 'control.whl'
    with zipfile.ZipFile(wheel, 'w') as archive:
        for name in names:
            path = site / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())
            archive.writestr(name, name.encode())
    assert set(v.verify_origins(wheel, site, {n: site / n for n in names})) == set(names)
    (site / names[0]).write_bytes(b'tampered')
    with pytest.raises(ValueError, match='hash mismatch'):
        v.verify_origins(wheel, site, {n: site / n for n in names})


def test_package_identity_and_tamper(tmp_path):
    site = tmp_path / 'site-packages'
    init = site / 'nautilus_trader' / '__init__.py'
    init.parent.mkdir(parents=True)
    init.write_bytes(b'package')
    wheel = tmp_path / 'control.whl'
    def build(data=b'package', duplicate=False):
        with zipfile.ZipFile(wheel, 'w') as archive:
            archive.writestr('nautilus_trader/__init__.py', data)
            if duplicate:
                archive.writestr('nautilus_trader/__init__.py', data)
    build()
    pkg = types.SimpleNamespace(__file__=str(init), __spec__=types.SimpleNamespace(origin=str(init), submodule_search_locations=[str(init.parent)]), __path__=[str(init.parent)])
    assert v.verify_package(wheel, site, pkg, '1.231.0')['sha256']
    with pytest.raises(ValueError):
        v.verify_package(wheel, site, pkg, '1.230.0')
    pkg.__path__ = [str(tmp_path)]
    with pytest.raises(ValueError):
        v.verify_package(wheel, site, pkg, '1.231.0')
    pkg.__path__ = [str(init.parent)]
    pkg.__spec__.origin = None
    with pytest.raises(ValueError):
        v.verify_package(wheel, site, pkg, '1.231.0')
    pkg.__spec__.origin = str(init)
    build(b'other')
    with pytest.raises(ValueError, match='hash mismatch'):
        v.verify_package(wheel, site, pkg, '1.231.0')
    build(duplicate=True)
    with pytest.raises(ValueError, match='ambiguous'):
        v.verify_package(wheel, site, pkg, '1.231.0')
