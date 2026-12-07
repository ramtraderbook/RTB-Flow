#!/usr/bin/env python3
"""Supervise the indicator-only node independently of Data and Lab."""
from __future__ import annotations

import argparse
from collections import deque
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

# Reuse Lab's OS locks, process-creation identity checks and race-free signalling.
ROOT = Path(__file__).resolve().parents[1]
import importlib.util
_spec = importlib.util.spec_from_file_location('_indicator_lab_helpers', ROOT / 'scripts' / 'lab_supervisor.py')
_os_helpers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_os_helpers)

LOGS = ROOT / 'logs' / 'indicator_node'
_os_helpers.LOGS = LOGS
_os_helpers.STATE = LOGS / 'state.json'
_os_helpers.STOP = LOGS / 'stop.json'
_os_helpers.LOCK = LOGS / 'supervisor.lock'
MAX_START_FAILURES = 3


def child_command():
    return [str(ROOT / '.venv-nautilus' / 'Scripts' / 'python.exe'), str(ROOT / 'scripts' / 'run_indicator_node.py'), '--port', '8002']


def healthy():
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _os_helpers._NoRedirect())
    try:
        with opener.open('http://127.0.0.1:8002/health', timeout=5) as response:
            body = json.loads(response.read(65536))
            return response.status == 200 and isinstance(body, dict) and body.get('status') == 'ok'
    except (OSError, ValueError, urllib.error.URLError):
        return False


def verified(state, field):
    pid = state.get(field)
    created = state.get('pid_created' if field == 'pid' else 'supervisor_created')
    if created is None or _os_helpers.process_creation_time(pid) != created:
        return False
    command = _os_helpers.process_command(pid)
    if not command:
        return False
    expected = 'run_indicator_node.py' if field == 'pid' else 'indicator_node_supervisor.py'
    if isinstance(command, str):
        import shlex
        try:
            command = [x.strip('"') for x in shlex.split(command, posix=False)]
        except ValueError:
            return False
    return any(x.replace('\\', '/').split('/')[-1] == expected for x in command)


def supervise():
    LOGS.mkdir(parents=True, exist_ok=True)
    state = {'session': uuid.uuid4().hex, 'supervisor_pid': os.getpid(),
             'supervisor_created': _os_helpers.process_creation_time(os.getpid()),
             'pid': None, 'restart_count': 0, 'reason': 'starting'}
    _os_helpers.save_state(state)
    failures = 0
    while not _os_helpers.load_state().get('stopped'):
        try:
            with (LOGS / 'node.log').open('a', encoding='utf-8') as log:
                child = subprocess.Popen(child_command(), cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                         creationflags=0x08000000 if os.name == 'nt' else 0)
        except OSError as exc:
            state['reason'] = f'launch failed: {exc}'
            _os_helpers.save_state(state)
            return 1
        state.update(pid=child.pid, pid_created=_os_helpers.process_creation_time(child.pid), reason='warming')
        _os_helpers.save_state(state)
        ever_healthy = False
        try:
            while child.poll() is None:
                if _os_helpers.load_state().get('stopped'):
                    _os_helpers.stop_child(child)
                    return 0
                if healthy():
                    if not ever_healthy:
                        failures = 0
                        state['reason'] = 'healthy'
                        _os_helpers.save_state(state)
                    ever_healthy = True
                time.sleep(5)
        except KeyboardInterrupt:
            _os_helpers.stop_child(child)
            return 0
        state['restart_count'] += 1
        failures = 1 if ever_healthy else failures + 1
        state.update(pid=None, pid_created=None, reason=f'node exited {child.returncode}; warm startup failures: {failures}')
        if failures >= MAX_START_FAILURES:
            state['reason'] += '; stopped after repeated warm startup failures; inspect node.log'
            _os_helpers.save_state(state)
            return 1
        _os_helpers.save_state(state)
        delay = min(60, 2 ** min(state['restart_count'], 6))
        for _ in range(delay):
            if _os_helpers.load_state().get('stopped'):
                return 0
            time.sleep(1)
    return 0


def stop():
    state = _os_helpers.load_state()
    child_ok = verified(state, 'pid')
    supervisor_ok = verified(state, 'supervisor_pid')
    if not child_ok and not supervisor_ok:
        print('Refused: tracked process identity cannot be verified')
        return 1
    LOGS.mkdir(parents=True, exist_ok=True)
    marker = _os_helpers.STOP.with_suffix('.json.tmp')
    marker.write_text(json.dumps({'session': state.get('session')}), encoding='utf-8')
    os.replace(marker, _os_helpers.STOP)
    if child_ok and not supervisor_ok:
        try:
            _os_helpers.terminate_pid(state['pid'], state['pid_created'])
        except OSError as exc:
            print(f'Cannot stop node: {exc}')
            return 1
    if supervisor_ok:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            current = _os_helpers.load_state()
            if not verified(state, 'supervisor_pid') and not verified(current, 'pid'):
                print('Indicator node stopped')
                return 0
            time.sleep(0.2)
        print('Timeout stopping indicator node')
        return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    start = sub.add_parser('start')
    start.add_argument('--daemon', action='store_true')
    sub.add_parser('stop')
    sub.add_parser('status')
    log = sub.add_parser('log')
    log.add_argument('--lines', type=int, default=50)
    args = parser.parse_args()
    if args.command == 'start':
        state = _os_helpers.load_state()
        if any(verified(state, field) for field in ('pid', 'supervisor_pid')):
            print('Refused: indicator node already running')
            return 1
        if args.daemon:
            kwargs = {'cwd': ROOT, 'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
            if os.name == 'nt':
                kwargs['creationflags'] = 0x00000008 | 0x00000200
            else:
                kwargs['start_new_session'] = True
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'start'], **kwargs)
            return 0
        lock = _os_helpers.acquire_lock()
        if lock is None:
            print('Refused: supervisor lock held')
            return 1
        try:
            return supervise()
        finally:
            lock.close()
    if args.command == 'stop':
        return stop()
    if args.command == 'status':
        state = _os_helpers.load_state()
        alive = verified(state, 'pid')
        print(f"Indicator node: {'running' if alive else 'down'}; {state.get('reason', 'not started')}; restarts={state.get('restart_count', 0)}")
        if alive:
            print('Health (endpoint identity not verified): ' + ('ok' if healthy() else 'unavailable or not ready'))
        return 0
    try:
        with (LOGS / 'node.log').open(encoding='utf-8', errors='replace') as stream:
            print(''.join(deque(stream, maxlen=max(0, args.lines))), end='')
        return 0
    except OSError as exc:
        print(f'Cannot read log: {exc}')
        return 1


if __name__ == '__main__':
    sys.exit(main())
