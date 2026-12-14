#!/usr/bin/env python3
"""Supervisor independiente para el proceso Lab."""
from __future__ import annotations

import argparse
from collections import deque
from datetime import datetime, timezone
import http.client
import json
import logging
import os
from pathlib import Path
import signal
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]
LOGS = Path(os.environ.get('RTB_LAB_SUPERVISOR_LOGS_DIR') or ROOT / 'logs')
STATE = LOGS / 'lab_supervisor_state.json'
STOP = LOGS / 'lab_supervisor_stop.json'
LOCK = LOGS / 'lab_supervisor.lock'
WINDOWS = os.name == 'nt'
BACKOFF_BASE = 2
BACKOFF_CAP = 60
COOLDOWN_RESTARTS = 3
COOLDOWN_WINDOW = 600
COOLDOWN_SECONDS = 1800
HEALTH_INTERVAL = 10
HEALTH_FAILURES = 3
HEALTH_TIMEOUT = 5


def print(*values, sep=' ', end='\n', file=None, flush=False):
    """Print safely even when the destination uses a legacy encoding."""
    stream = file if file is not None else sys.stdout
    text = sep.join(str(value) for value in values) + end
    try:
        stream.write(text)
    except UnicodeEncodeError:
        encoding = getattr(stream, 'encoding', None) or 'ascii'
        stream.write(text.encode(encoding, errors='replace').decode(encoding))
    if flush:
        stream.flush()


def save_state(state):
    LOGS.mkdir(parents=True, exist_ok=True)
    temporary = STATE.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(state), encoding='utf-8')
    os.replace(temporary, STATE)


def load_state():
    try:
        value = json.loads(STATE.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            return {}
        try:
            marker = json.loads(STOP.read_text(encoding='utf-8'))
            if marker.get('session') == value.get('session'):
                value['stopped'] = True
        except (OSError, ValueError, AttributeError):
            pass
        return value
    except (OSError, ValueError):
        return {}


def acquire_lock():
    """Hold an OS lock until the returned file is closed."""
    LOGS.mkdir(parents=True, exist_ok=True)
    handle = LOCK.open('a+b')
    try:
        if WINDOWS:
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        handle.close()
        return None


def process_creation_time(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        if WINDOWS:
            import ctypes
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                return None
            try:
                created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
                if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel_time), ctypes.byref(user_time)):
                    return None
                return (created.dwHighDateTime << 32) | created.dwLowDateTime
            finally:
                kernel.CloseHandle(handle)
        data = Path(f'/proc/{pid}/stat').read_text(encoding='utf-8')
        return int(data[data.rfind(')') + 2:].split()[19])
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def child_environment():
    env = os.environ.copy()
    env.pop('RTB_LAB_SUPERVISOR_CHILD', None)
    env.pop('RTB_LAB_LAUNCH_NONCE', None)
    env.pop('RTB_LAB_INSTANCE_TOKEN', None)
    env.setdefault('RTB_LAB_PORT', '8001')
    executable = sys.executable
    if WINDOWS and sys.prefix != sys.base_prefix:
        executable = getattr(sys, '_base_executable', None) or sys.executable
        env['__PYVENV_LAUNCHER__'] = sys.executable
    return executable, env


def launch_child(instance=None):
    LOGS.mkdir(parents=True, exist_ok=True)
    executable, env = child_environment()
    if instance is not None:
        env['RTB_LAB_INSTANCE_TOKEN'] = instance
    with (LOGS / 'lab.log').open('a', encoding='utf-8') as log:
        return subprocess.Popen([executable, '-m', 'backend.lab_app'], cwd=ROOT,
                                env=env, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=0x08000000 if WINDOWS else 0)


def lab_port(raw=None):
    if raw is None:
        raw = os.environ.get('RTB_LAB_PORT', '8001')
    if not isinstance(raw, str) or not raw or not raw.isascii() or not raw.isdecimal() or len(raw) > 10:
        raise ValueError('RTB_LAB_PORT must be a decimal port from 1 to 65535, excluding Data')
    port = int(raw)
    if not 1 <= port <= 65535 or port == 8_000:
        raise ValueError('RTB_LAB_PORT must be a decimal port from 1 to 65535, excluding Data')
    return port


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: a redirected health probe is not Lab."""

    def redirect_request(self, *args, **kwargs):
        return None


def healthy(port=None, instance=None):
    # Stdlib only: this supervisor runs under .venv-nautilus, which has no `requests`.
    try:
        port = lab_port(str(port) if port is not None else None)
    except ValueError:
        return False
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(f'http://127.0.0.1:{port}/api/lab/health', method='GET')
    try:
        with opener.open(request, timeout=HEALTH_TIMEOUT) as response:
            if getattr(response, 'status', None) != 200:
                return False
            if instance is None:
                return True
            body = json.loads(response.read(65536))
            return isinstance(body, dict) and body.get('service') == 'rtb-flow-lab' and body.get('instance') == instance
    except (urllib.error.URLError, OSError, ValueError, UnicodeError, http.client.HTTPException):
        return False


def process_command(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    try:
        if WINDOWS:
            script = f'(Get-CimInstance Win32_Process -Filter "ProcessId = {pid}").CommandLine'
            result = subprocess.run(['powershell', '-NoProfile', '-Command', script],
                                    capture_output=True, text=True, timeout=10,
                                    creationflags=0x08000000)
            return result.stdout.strip() if result.returncode == 0 else None
        return Path(f'/proc/{pid}/cmdline').read_bytes().decode('utf-8').rstrip('\0').split('\0')
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None


def verified_identity(state, field):
    pid = state.get(field)
    recorded = state.get('pid_created' if field == 'pid' else 'supervisor_created')
    created = process_creation_time(pid)
    if created is None or recorded is None or created != recorded:
        return False
    command = process_command(pid)
    if not command:
        return False
    try:
        argv = command if isinstance(command, list) else [part.strip('\"') for part in shlex.split(command, posix=False)]
    except ValueError:
        return False
    if field == 'pid':
        return ('backend.main' not in argv and 'backend.main:app' not in argv
                and any(argv[i:i + 2] == ['-m', 'backend.lab_app'] for i in range(len(argv) - 1)))
    return any(part.replace('\\', '/').split('/')[-1] == 'lab_supervisor.py' for part in argv)


def pid_alive(pid):
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    return process_creation_time(pid) is not None


def terminate_pid(pid, recorded_created):
    """Signal the process through the same OS handle that proves its identity.

    Re-checking the creation time on the handle used to terminate closes the
    PID-reuse window: a recycled PID (e.g. Data) has a different creation time.
    """
    if WINDOWS:
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        # PROCESS_TERMINATE | PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE
        handle = kernel.OpenProcess(0x0001 | 0x1000 | 0x00100000, False, pid)
        if not handle:
            raise OSError('cannot open Lab process')
        try:
            created, exited, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
            if not kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                          ctypes.byref(kernel_time), ctypes.byref(user_time)):
                raise OSError('cannot read Lab process identity')
            if ((created.dwHighDateTime << 32) | created.dwLowDateTime) != recorded_created:
                raise OSError('Lab process identity changed; refusing to signal')
            if not kernel.TerminateProcess(handle, 1):
                raise OSError('TerminateProcess failed')
            kernel.WaitForSingleObject(handle, 10_000)
        finally:
            kernel.CloseHandle(handle)
        return
    pidfd_open = getattr(os, 'pidfd_open', None)
    send = getattr(signal, 'pidfd_send_signal', None)
    if pidfd_open is None or send is None:
        raise OSError('no race-free process handle on this platform; refusing to signal')
    fd = pidfd_open(pid)
    try:
        if process_creation_time(pid) != recorded_created:
            raise OSError('Lab process identity changed; refusing to signal')
        send(fd, signal.SIGTERM)
    finally:
        os.close(fd)


def restart_delay(count, history):
    now = time.monotonic()
    history[:] = [stamp for stamp in history if now - stamp < COOLDOWN_WINDOW]
    history.append(now)
    if len(history) >= COOLDOWN_RESTARTS:
        logging.warning('Lab restart cooldown')
        remaining = COOLDOWN_SECONDS
        while remaining > 0:
            if load_state().get('stopped'):
                return
            interval = min(1, remaining)
            time.sleep(interval)
            remaining -= interval
        history.clear()
    else:
        time.sleep(min(BACKOFF_CAP, BACKOFF_BASE * 2 ** min(count - 1, 30)))


def stop_child(child):
    child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=10)


def start_fidelity_refresh():
    """Request the shared refresh off the supervisor's startup path."""
    if os.environ.get('RTB_LAB_FIDELITY_AUTO_REFRESH', '1') == '0':
        logging.info('Lab fidelity auto-refresh disabled')
        return

    def request():
        try:
            if str(ROOT) not in sys.path:
                sys.path.insert(0, str(ROOT))
            from backend.generator.fidelity_refresh import request_status
            from backend_nautilus.api.backtest_routes import _resolve_nautilus_python
            python = _resolve_nautilus_python()
            state = request_status(python)
            if state.get('status') == 'needed':
                state = request_status(python, start=True)
            if state.get('status') in {'failed', 'interrupted'}:
                logging.error('Lab fidelity auto-refresh: %s', state.get('message', state['status']))
            else:
                logging.info('Lab fidelity auto-refresh: %s', state.get('status'))
        except Exception:
            logging.exception('Lab fidelity auto-refresh unavailable')

    try:
        threading.Thread(target=request, daemon=True).start()
    except Exception:
        logging.exception('Lab fidelity auto-refresh could not start')


def supervise():
    LOGS.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=LOGS / 'lab_supervisor.log', level=logging.INFO)
    launch = os.environ.pop('RTB_LAB_LAUNCH_NONCE', None)
    state = {'pid': None, 'started_at': None, 'restart_count': 0, 'supervisor_pid': os.getpid(), 'stopped': False, 'session': uuid.uuid4().hex, 'launch': launch}
    state['environment'] = {name: os.environ[name] for name in ('RTB_DB_PATH', 'RTB_LAB_GENERATOR', 'RTB_LAB_AI', 'RTB_LAB_AI_DATA_PORT', 'RTB_LAB_RESEARCH_DATA_PORT', 'RTB_LAB_PORT') if name in os.environ}
    state['supervisor_created'] = process_creation_time(state['supervisor_pid'])
    save_state(state)
    history = []
    refresh_requested = False
    while True:
        if load_state().get('session') == state['session'] and load_state().get('stopped'):
            return
        state['instance'] = uuid.uuid4().hex
        child = launch_child(state['instance'])
        if not refresh_requested:
            start_fidelity_refresh()
            refresh_requested = True
        try:
            state.update(pid=child.pid, pid_created=process_creation_time(child.pid), started_at=datetime.now(timezone.utc).isoformat())
            save_state(state)
            if load_state().get('stopped'):
                stop_child(child)
                return
            failures = 0
            health_terminated = False
            while (exit_code := child.poll()) is None:
                time.sleep(HEALTH_INTERVAL)
                if load_state().get('stopped'):
                    stop_child(child)
                    return
                exit_code = child.poll()
                if exit_code is not None:
                    break
                failures = 0 if healthy(None, state.get('instance')) else failures + 1
                if failures >= HEALTH_FAILURES:
                    # Only the child handle created by this supervisor is signalled here.
                    logging.warning('Lab health check failed %s times (timeout %ss); terminating', HEALTH_FAILURES, HEALTH_TIMEOUT)
                    health_terminated = True
                    child.terminate()
                    try:
                        child.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        logging.error('Lab did not stop; refusing to spawn another')
                        return
                    break
        except KeyboardInterrupt:
            if child.poll() is None:
                stop_child(child)
            return
        if load_state().get('stopped'):
            return
        if not health_terminated:
            logging.warning('Lab exited with code %s', exit_code)
        state['restart_count'] += 1
        save_state(state)
        restart_delay(state['restart_count'], history)
        if load_state().get('stopped'):
            return


def stop():
    state = load_state()
    pid = state.get('pid')
    child_verified = verified_identity(state, 'pid')
    supervisor_verified = verified_identity(state, 'supervisor_pid')
    if not child_verified and not supervisor_verified:
        print('Refused: tracked Lab process identity cannot be verified')
        return 1
    # Separate marker: the monitor is the only writer of its state snapshot.
    LOGS.mkdir(parents=True, exist_ok=True)
    temporary = STOP.with_suffix('.json.tmp')
    temporary.write_text(json.dumps({'session': state.get('session')}), encoding='utf-8')
    os.replace(temporary, STOP)
    if child_verified and not supervisor_verified:
        try:
            terminate_pid(pid, state.get('pid_created'))
        except (OSError, subprocess.SubprocessError) as exc:
            print(f'Could not stop Lab: {exc}')
            return 1
    if supervisor_verified:
        deadline = time.monotonic() + 30
        while True:
            current = load_state()
            supervisor_running = process_creation_time(state.get('supervisor_pid')) == state.get('supervisor_created')
            child_created = current.get('pid_created')
            child_running = (child_created is not None and
                             process_creation_time(current.get('pid')) == child_created)
            if not supervisor_running and not child_running:
                break
            if time.monotonic() >= deadline:
                print('Timeout waiting for Lab supervisor and child to stop')
                return 1
            time.sleep(0.2)
    print(f'Stopped Lab pid {pid}')
    return 0


def valid_db_path(value):
    try:
        return bool(value and '<' not in value and '>' not in value
                    and Path(value).is_absolute() and Path(value).is_file())
    except (OSError, ValueError, TypeError):
        return False


def status():
    state = load_state()
    env = state.get('environment') or {}
    pid = state.get('pid')
    alive = verified_identity(state, 'pid')
    try:
        port = lab_port(env.get('RTB_LAB_PORT', '8001'))
    except ValueError:
        port = None
    health = healthy(port, state.get('instance')) if alive and port is not None else False
    print('═' * 44)
    print(' RTB-Flow Lab — Estado')
    print('─' * 44)
    if alive:
        detail = f'🟢 Corriendo (PID {pid})'
        try:
            started = datetime.fromisoformat(state['started_at'].replace('Z', '+00:00'))
            if started.tzinfo is None:
                raise ValueError('missing timezone')
            started = started.astimezone(timezone.utc)
            minutes = max(0, int((datetime.now(timezone.utc) - started).total_seconds()) // 60)
            detail += f" desde {started:%Y-%m-%d %H:%M} UTC (hace {minutes // 60} h {minutes % 60} min)"
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
    else:
        detail = '🔴 Detenido' + (' (detenido a pedido)' if state.get('stopped') else '')
    print(f' Lab:          {detail}')
    if port is None:
        print(' Salud:        RTB_LAB_PORT registrado inválido; no se consultó')
    elif health:
        suffix = ' (sin verificación de instancia)' if state.get('instance') is None else ''
        print(f' Salud:        🟢 Responde en http://127.0.0.1:{port}{suffix}')
    elif alive:
        print(' Salud:        🟡 Proceso vivo pero no responde todavía')
    else:
        print(' Salud:        🔴 No disponible')
    print(f" Reinicios:    {state.get('restart_count', 0)}")
    db = env.get('RTB_DB_PATH')
    print(f' Base de datos: {db}' if valid_db_path(db) else
          ' Base de datos: ⚠️ sin RTB_DB_PATH válido: Generador, IA y campañas no funcionan')
    generator = '🟢 activo' if env.get('RTB_LAB_GENERATOR') == '1' else '🔴 apagado (falta RTB_LAB_GENERATOR=1)'
    ai = '🟢 activa' if env.get('RTB_LAB_AI') == '1' else '🔴 apagado (falta RTB_LAB_AI=1)'
    print(f' Generador:    {generator}        IA: {ai}')
    print(' Pantalla Lab: http://127.0.0.1:5173 (se arranca aparte)')
    print('═' * 44)


def warn_launch_environment():
    if not valid_db_path(os.environ.get('RTB_DB_PATH')):
        print('⚠️ sin RTB_DB_PATH válido: Generador, IA y campañas no funcionan')
    for name in ('RTB_LAB_GENERATOR', 'RTB_LAB_AI'):
        if os.environ.get(name) != '1':
            print(f'⚠️ apagado: falta {name}=1')


def wait_for_health(process, launch):
    started = time.monotonic()
    deadline = started + 90
    while time.monotonic() < deadline:
        if process.poll() is not None:
            print('⚠️ El supervisor Lab terminó antes de arrancar. Consultá log --lines 100.')
            return 1
        state = load_state()
        instance = state.get('instance')
        try:
            port = lab_port((state.get('environment') or {}).get('RTB_LAB_PORT', '8001'))
        except (ValueError, AttributeError):
            port = None
        if (state.get('launch') == launch and instance and port is not None
                and verified_identity(state, 'pid') and healthy(port, instance)):
            print(f'✅ Lab arrancó en {int(time.monotonic() - started)} s')
            status()
            return 0
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(1, remaining))
    print('⚠️ Lab no respondió en 90 s. Consultá status y log --lines 100.')
    return 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    start = sub.add_parser('start')
    start.add_argument('--daemon', action='store_true')
    start.add_argument('--no-wait', action='store_true', help='no esperar la salud del daemon')
    sub.add_parser('stop')
    sub.add_parser('status')
    log = sub.add_parser('log')
    log.add_argument('--lines', type=int, default=50)
    args = parser.parse_args()
    if args.command == 'start':
        try:
            lab_port()
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    if args.command == 'start':
        state = load_state()
        for field in ('pid', 'supervisor_pid'):
            pid = state.get(field)
            if verified_identity(state, field):
                print(f'Refused: Lab {field} {pid} is already running')
                return 1
        if os.environ.get('RTB_LAB_SUPERVISOR_CHILD') != '1':
            warn_launch_environment()
        if args.daemon:
            env = os.environ.copy()
            env['RTB_LAB_SUPERVISOR_CHILD'] = '1'
            launch = uuid.uuid4().hex
            env['RTB_LAB_LAUNCH_NONCE'] = launch
            env.pop('RTB_LAB_INSTANCE_TOKEN', None)
            kwargs = {'cwd': ROOT, 'stdin': subprocess.DEVNULL, 'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL, 'env': env}
            if WINDOWS:
                kwargs['creationflags'] = 0x00000008 | 0x00000200
            else:
                kwargs['start_new_session'] = True
            process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), 'start'], **kwargs)
            if sys.stdout.isatty() and not args.no_wait and os.environ.get('RTB_LAB_SUPERVISOR_CHILD') != '1':
                return wait_for_health(process, launch)
        else:
            lock = acquire_lock()
            if lock is None:
                print('Refused: Lab supervisor lock is held')
                return 1
            try:
                try:
                    supervise()
                except KeyboardInterrupt:
                    return stop()
            finally:
                lock.close()
    elif args.command == 'stop':
        return stop()
    elif args.command == 'status':
        status()
    else:
        try:
            with (LOGS / 'lab_supervisor.log').open(encoding='utf-8') as stream:
                print(''.join(deque(stream, maxlen=max(0, args.lines))), end='')
        except OSError as exc:
            print(f'Cannot read log: {exc}')
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
