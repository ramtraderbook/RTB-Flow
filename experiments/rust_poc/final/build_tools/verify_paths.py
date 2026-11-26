"""Static preflight only. This program never invokes a compiler or launches a job."""
import argparse
import json
import os
from pathlib import Path
import sys


def checked_directory(value):
    p = Path(value)
    if not p.is_absolute():
        raise ValueError(f"absolute path required: {value}")
    # Inspect each existing component before resolving; junctions are reparse points.
    current = Path(p.anchor)
    for part in p.parts[1:]:
        current = current / part
        st = os.lstat(current)
        if getattr(st, 'st_file_attributes', 0) & 0x400 or current.is_symlink():
            raise ValueError(f"reparse point or symlink: {current}")
    if not p.is_dir():
        raise ValueError(f"directory required: {p}")
    return p.resolve(strict=True)


def overlap(a, b):
    a, b = os.path.normcase(str(a)), os.path.normcase(str(b))
    return os.path.commonpath([a, b]) in (a, b) if os.path.splitdrive(a)[0] == os.path.splitdrive(b)[0] else False


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'deps', 'target', 'temp', 'python', 'product'):
        parser.add_argument('--' + name, required=True, help='existing absolute directory')
    args = parser.parse_args()
    if os.name != 'nt':
        print('FAIL: Windows required; reparse-point checks unavailable', file=sys.stderr)
        return 2
    try:
        paths = {k: checked_directory(v) for k, v in vars(args).items()}
        keys = list(paths)
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                if overlap(paths[a], paths[b]):
                    raise ValueError(f'overlapping paths: {a}, {b}')
        for name in ('Cargo.toml', 'Cargo.lock', 'src/lib.rs'):
            p = paths['source'] / name
            st = os.lstat(p)
            if not p.is_file() or getattr(st, 'st_file_attributes', 0) & 0x400:
                raise ValueError(f'ordinary source file required: {p}')
        # A nested src junction must not escape the verified source tree.
        checked_directory(str(paths['source'] / 'src'))
    except (OSError, ValueError) as exc:
        print(f'FAIL: {exc}', file=sys.stderr)
        return 2
    print(json.dumps({'result': 'STATIC_PATHS_ONLY', 'paths': {k: str(v) for k, v in paths.items()},
                      'build_authorized': False,
                      'unverified': ['physical isolation', 'hard links and mount aliases', 'dependency integrity',
                                     'secrets', 'Python environment', 'resource pressure', 'job object',
                                     'priority and affinity', 'monitoring', 'TOCTOU']}, indent=2))
    return 0


if __name__ == '__main__':
    sys.exit(main())
