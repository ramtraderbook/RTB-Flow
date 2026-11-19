from pathlib import Path
import os
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
NAMES = ['start_data_split.cmd', 'start_lab.cmd', 'start_lab_ui.cmd', 'start_monitor.cmd']


def launcher(name):
    return (ROOT / 'scripts' / name).read_bytes()


@pytest.mark.parametrize('name', NAMES)
def test_launcher_common_contract(name):
    raw = launcher(name)
    text = raw.decode('utf-8')
    assert b'\n' not in raw.replace(b'\r\n', b'')
    assert '%~dp0' in text and '%%~fI' in text
    assert 'setlocal EnableExtensions DisableDelayedExpansion' in text
    assert '<RUTA' not in text and 'C:\\Users' not in text
    assert 'set "RTB_MONITOR_TELEGRAM_TOKEN=' not in text
    assert 'set "RTB_MONITOR_TELEGRAM_CHAT_ID=' not in text


def test_data_launcher():
    text = launcher(NAMES[0]).decode()
    assert 'set "RTB_DATA_RESEARCH_INPUTS=1"' in text
    assert 'set "RTB_DATA_AI_INPUTS=1"' in text
    assert 'if not defined RTB_DB_PATH set "RTB_DB_PATH=%ROOT%\\rtbflow.db"' in text
    assert 'Base de datos: "%RTB_DB_PATH%"' in text
    assert 'supervisor.py start --split --daemon %*' in text


def test_lab_launcher():
    text = launcher(NAMES[1]).decode()
    for setting in ['RTB_DB_PATH=%ROOT%\\rtbflow.db', 'RTB_LAB_GENERATOR=1',
                    'RTB_LAB_AI=1', 'RTB_LAB_AI_DATA_PORT=8000',
                    'RTB_LAB_RESEARCH_DATA_PORT=8000']:
        assert f'set "{setting}"' in text
    assert 'if not defined RTB_DB_PATH set "RTB_DB_PATH=%ROOT%\\rtbflow.db"' in text
    assert 'Base de datos: "%RTB_DB_PATH%"' in text
    assert '.venv-nautilus\\Scripts\\python.exe' in text
    assert 'lab_supervisor.py start --daemon %*' in text


@pytest.mark.skipif(os.name != 'nt', reason='requires real Windows cmd.exe')
@pytest.mark.parametrize('name,script', [(NAMES[0], 'supervisor.py'), (NAMES[1], 'lab_supervisor.py')])
def test_launcher_special_characters_and_exit(tmp_path, name, script):
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    (scripts / name).write_bytes(launcher(name))
    (scripts / script).write_text(
        'import os, sys\nprint("STUB_DB=" + os.environ["RTB_DB_PATH"])\n'
        'print("STUB_ARGS=" + " ".join(sys.argv[1:]))\nsys.exit(7)\n', encoding='utf-8')
    env = os.environ.copy()
    db_path = str(tmp_path / 'Market & Research!' / 'rtbflow.db')
    env['RTB_DB_PATH'] = db_path
    if name == NAMES[0]:
        stub = tmp_path / 'bin'
        stub.mkdir()
        shutil.copyfile(sys.executable, stub / 'python.exe')
        env['PATH'] = str(stub) + os.pathsep + env['PATH']
    else:
        stub = tmp_path / '.venv-nautilus' / 'Scripts'
        stub.mkdir(parents=True)
        shutil.copyfile(sys.executable, stub / 'python.exe')
    result = subprocess.run(['cmd.exe', '/d', '/c', str(scripts / name)], cwd=tmp_path,
                            env=env, capture_output=True, text=True)
    assert result.returncode == 7, result.stderr
    assert result.stderr == ''
    assert f'Base de datos: "{db_path}"' in result.stdout
    assert f'STUB_DB={db_path}' in result.stdout
    assert 'STUB_ARGS=start' in result.stdout


def test_ui_and_monitor_launchers():
    ui = launcher(NAMES[2]).decode()
    monitor = launcher(NAMES[3]).decode()
    assert 'VITE_APP_PROFILE=lab' in ui and 'npm run dev' in ui
    assert 'data_freshness_monitor.py --expect-l2-recorder %*' in monitor
    assert 'setx' not in monitor.lower()
    assert 'if not defined RTB_MONITOR_TELEGRAM' not in monitor
    docs = (ROOT / 'docs/RTB_FLOW_DATA_LAB_REHEARSAL.md').read_text(encoding='utf-8')
    assert 'setx' not in docs.lower()
    assert '<RUTA' not in docs and 'C:\\Users' not in docs
    assert 'scripts\\start_monitor.cmd --send-test' in docs
    assert '%RTB_MONITOR_TELEGRAM_TOKEN%' not in monitor
