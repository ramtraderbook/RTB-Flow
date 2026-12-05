"""Verify installed native module bytes against a specific control wheel."""

import argparse
import hashlib
import importlib
import importlib.metadata
import json
import os
import platform
from pathlib import Path
import struct
import sys
import sysconfig
import zipfile


def same_path(left, right):
    try:
        return os.path.samefile(Path(left).resolve(strict=True), Path(right).resolve(strict=True))
    except (OSError, ValueError, TypeError):
        return False


def verify_interpreter(*, isolated, implementation, version, pointer_bytes, platform,
                       prefix, base_prefix, executable, base_executable):
    if not isolated:
        raise ValueError('isolated mode -I is required')
    if (implementation, version, pointer_bytes, platform) != ('CPython', '3.14.4', 8, 'win32'):
        raise ValueError('expected Windows x64 CPython 3.14.4')
    root = os.environ.get('PUBLISHER_VERIFY_VENV')
    base = os.environ.get('PYO3_PYTHON')
    if not root or not base or not same_path(prefix, root) or same_path(prefix, base_prefix):
        raise ValueError('verification virtual environment identity mismatch')
    if not same_path(executable, Path(root) / 'Scripts' / 'python.exe'):
        raise ValueError('verification executable identity mismatch')
    if not same_path(base_executable, base):
        raise ValueError('base executable identity mismatch')


def verify_package(wheel, site_root, package, version):
    if version != '1.231.0':
        raise ValueError('wrong nautilus-trader distribution version')
    site = Path(site_root).resolve()
    spec = package.__spec__
    origin = getattr(package, '__file__', None)
    if not origin or spec is None or not spec.origin or not same_path(origin, spec.origin):
        raise ValueError('namespace or mismatched package origin')
    path = Path(origin).resolve()
    expected = site / 'nautilus_trader' / '__init__.py'
    if not same_path(path, expected):
        raise ValueError('package outside clean site-packages')
    for locations in (package.__path__, spec.submodule_search_locations):
        if locations is None or len(locations) != 1 or not same_path(locations[0], expected.parent):
            raise ValueError('shadowed package search path')
    member = 'nautilus_trader/__init__.py'
    with zipfile.ZipFile(wheel) as archive:
        if archive.namelist().count(member) != 1:
            raise ValueError('missing or ambiguous package wheel member')
        installed_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        if installed_hash != hashlib.sha256(archive.read(member)).hexdigest():
            raise ValueError('hash mismatch: ' + member)
    return {'origin': str(path), 'sha256': installed_hash}


def verify_origins(wheel, site_root, origins):
    site_root = Path(site_root).resolve()
    if len(origins) != 2:
        raise ValueError('expected two distinct extension modules')
    evidence = {}
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        for member, origin in origins.items():
            origin = Path(origin).resolve()
            if not origin.is_relative_to(site_root):
                raise ValueError(f'extension outside clean site-packages: {origin}')
            if origin.relative_to(site_root).as_posix() != member:
                raise ValueError(f'wheel path mismatch: {origin}')
            if names.count(member) != 1 or not member.endswith(('.pyd', '.so')):
                raise ValueError(f'missing or ambiguous native wheel member: {member}')
            installed_hash = hashlib.sha256(origin.read_bytes()).hexdigest()
            wheel_hash = hashlib.sha256(archive.read(member)).hexdigest()
            if installed_hash != wheel_hash:
                raise ValueError(f'hash mismatch: {member}')
            evidence[member] = {'origin': str(origin), 'sha256': installed_hash}
    return evidence


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('wheel', type=Path)
    parser.add_argument('--source-root', type=Path, required=True)
    args = parser.parse_args()
    verify_interpreter(isolated=sys.flags.isolated, implementation=platform.python_implementation(),
                       version=platform.python_version(), pointer_bytes=struct.calcsize('P'),
                       platform=sys.platform, prefix=sys.prefix, base_prefix=sys.base_prefix,
                       executable=sys.executable, base_executable=getattr(sys, '_base_executable', None))
    source = args.source_root.resolve()
    if Path.cwd().resolve().is_relative_to(source):
        raise ValueError('working directory is inside source checkout')
    if sys.prefix == sys.base_prefix:
        raise ValueError('a separate virtual environment is required')
    site = Path(sysconfig.get_path('platlib')).resolve()
    if not site.is_relative_to(Path(sys.prefix).resolve()):
        raise ValueError('site-packages outside verification virtual environment')
    distributions = [d for d in importlib.metadata.distributions(path=[str(site)])
                     if (d.metadata.get('Name') or '').lower().replace('_', '-') == 'nautilus-trader']
    if len(distributions) != 1:
        raise ValueError('missing or ambiguous nautilus-trader distribution')
    distribution = distributions[0]
    files = distribution.files
    if files is None or sum(str(f).replace('\\', '/') == 'nautilus_trader/__init__.py' for f in files) != 1:
        raise ValueError('distribution does not uniquely own package')
    package = importlib.import_module('nautilus_trader')
    package_evidence = verify_package(args.wheel, site, package, distribution.version)
    modules = [importlib.import_module('nautilus_trader.common.component'),
               importlib.import_module('nautilus_trader.backtest.engine')]
    for module, name in zip(modules, ('MessageBus', 'BacktestEngine')):
        cls = getattr(module, name)
        if not isinstance(cls, type) or cls.__module__ != module.__name__ or cls.__name__ != name:
            raise ValueError(f'{name} does not originate in {module.__name__}')
        if module.__spec__ is None or not module.__spec__.origin or not same_path(module.__file__, module.__spec__.origin):
            raise ValueError(f'mismatched extension origin: {module.__name__}')
    origins = {}
    for module in modules:
        origin = Path(module.__file__).resolve()
        if not origin.is_relative_to(site):
            raise ValueError(f'extension outside clean site-packages: {origin}')
        origins[origin.relative_to(site).as_posix()] = origin
    if len(origins) != 2:
        raise ValueError('expected two distinct extension modules')
    print(json.dumps({'wheel_sha256': hashlib.sha256(args.wheel.read_bytes()).hexdigest(),
                      'package': package_evidence,
                      'extensions': verify_origins(args.wheel, site, origins)}, indent=2))


if __name__ == '__main__':
    main()
