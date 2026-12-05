#!python -I
"""Locked/offline cargo adapter and receipt verifier for publisher control."""
import json
import os
import subprocess
import sys


EXPECTED = ['build', '--lib', '-p', 'nautilus-backtest', '-p', 'nautilus-common',
            '-p', 'nautilus-core', '-p', 'nautilus-model', '-p', 'nautilus-persistence',
            '-p', 'nautilus-pyo3', '--release', '--no-default-features', '--features',
            'arrow,cython-compat,extension-module,ffi,postgres,python,tracing-bridge']
EFFECTIVE = [*EXPECTED, '--locked', '--offline']


def same_directory(left, right):
    return os.path.samefile(left, right)


def verify_receipt(path, checkout):
    with open(path, encoding='utf-8') as receipt:
        calls = [json.loads(line) for line in receipt if line.strip()]
    if not any(isinstance(call, dict) and call.get('original_argv') == EXPECTED
               and call.get('effective_argv') == EFFECTIVE
               and call.get('returncode') == 0
               and isinstance(call.get('cwd'), str)
               and same_directory(call['cwd'], checkout) for call in calls):
        raise ValueError('Nested cargo build evidence missing or mismatched')


def main():
    args = sys.argv[1:]
    if args and args[0] == '--verify-receipt':
        if len(args) != 3:
            raise ValueError('expected receipt and checkout')
        verify_receipt(args[1], args[2])
        return 0
    real = os.environ['PUBLISHER_REAL_CARGO']
    if not os.path.isabs(real) or os.path.samefile(real, sys.argv[0]):
        raise ValueError('invalid or recursive cargo executable')
    original = args[:]
    index = 1 if args and args[0].startswith('+') else 0
    if len(args) > index and args[index] == 'build':
        boundary = args.index('--') if '--' in args else len(args)
        args[boundary:boundary] = ['--locked', '--offline']
    result = subprocess.run([real, *args], check=False)
    if result.returncode:
        return result.returncode
    if original == EXPECTED and same_directory(os.getcwd(), os.environ['PUBLISHER_CHECKOUT']):
        with open(os.environ['PUBLISHER_CARGO_LOG'], 'a', encoding='utf-8') as receipt:
            receipt.write(json.dumps({'original_argv': original, 'effective_argv': args,
                                      'cwd': os.getcwd(), 'returncode': result.returncode}) + '\n')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, KeyError, ValueError, TypeError) as exc:
        print(f'publisher cargo: {exc}', file=sys.stderr)
        sys.exit(1)
