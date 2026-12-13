from pathlib import Path
import ast
import re
import os
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
NAMES = ['start_data_split.cmd', 'start_lab.cmd', 'start_lab_ui.cmd', 'start_monitor.cmd']


def launcher(name):
    return (ROOT / 'scripts' / name).read_bytes()


def _install_python_stub(target_dir: Path) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    exe = Path(sys.executable)
    shutil.copyfile(exe, target_dir / 'python.exe')
    pyvenv_cfg = exe.parent.parent / 'pyvenv.cfg'
    if pyvenv_cfg.is_file():
        shutil.copyfile(pyvenv_cfg, target_dir.parent / 'pyvenv.cfg')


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


def test_all_cmd_launchers_are_ascii():
    for path in sorted((ROOT / 'scripts').glob('*.cmd')):
        assert path.read_bytes().isascii(), f'{path.name} contains non-ASCII bytes'


def test_data_launcher():
    text = launcher(NAMES[0]).decode()
    assert 'set "RTB_DATA_RESEARCH_INPUTS=1"' in text
    assert 'set "RTB_DATA_AI_INPUTS=1"' in text
    assert 'if not defined RTB_DB_PATH set "RTB_DB_PATH=%ROOT%\\rtbflow.db"' in text
    assert 'Base de datos: "%RTB_DB_PATH%"' in text
    assert 'supervisor.py start --split --daemon %*' in text
    assert 'echo Indicadores: nodo Rust (127.0.0.1:8002)\r\n' in text
    node_call = 'if exist "%ROOT%\\scripts\\start_indicator_node.cmd" call "%ROOT%\\scripts\\start_indicator_node.cmd"'
    assert node_call in text
    assert 'call "%ROOT%\\scripts\\start_indicator_node.cmd" %*' not in text
    assert text.index(node_call) < text.index('set "RTB_DATA_RESEARCH_INPUTS=1"')
    assert text.index(node_call) < text.index('supervisor.py start --split --daemon %*')
    assert 'Indicadores: legacy (rollback)' not in text
    assert 'Indicadores: shadow' not in text
    assert 'set "RTB_DATA_INDICATOR_SOURCE=' not in text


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


def test_lab_default_native_slots_match_planner():
    text = launcher('start_lab.cmd').decode()
    match = re.search(r'set "RTB_NATIVE_ENGINE=([a-z_,]+)"', text)
    assert match, 'missing default native slot list'
    slots = match.group(1).split(',')
    tree = ast.parse((ROOT / 'backend_nautilus/backtest/actor_planner.py').read_text(encoding='utf-8'))
    assignment = next(node for node in tree.body if isinstance(node, ast.Assign)
                      and any(isinstance(target, ast.Name) and target.id == 'SUPPORTED_NATIVE_SLOTS'
                              for target in node.targets))
    expected = ast.literal_eval(assignment.value.args[0])
    assert len(slots) == len(set(slots))
    assert set(slots) == expected


@pytest.mark.skipif(os.name != 'nt', reason='requires real Windows cmd.exe')
@pytest.mark.parametrize('lab_engine,native,expected,message', [
    (None, None, 'default', 'Motor de indicadores: Rust (27 slots)'),
    ('PyThOn', 'vwap', '', 'Motor de indicadores: Python'),
    (None, 'vwap,delta', 'vwap,delta', 'Motor de indicadores: RTB_NATIVE_ENGINE=vwap,delta'),
])
def test_lab_engine_selection(tmp_path, lab_engine, native, expected, message):
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    (scripts / 'start_lab.cmd').write_bytes(launcher('start_lab.cmd'))
    (scripts / 'lab_supervisor.py').write_text(
        'import os\nprint("STUB_ENGINE=" + os.environ.get("RTB_NATIVE_ENGINE", ""))\n',
        encoding='utf-8')
    stub = tmp_path / '.venv-nautilus' / 'Scripts'
    _install_python_stub(stub)
    env = os.environ.copy()
    env.pop('RTB_LAB_ENGINE', None)
    env.pop('RTB_NATIVE_ENGINE', None)
    if lab_engine is not None:
        env['RTB_LAB_ENGINE'] = lab_engine
    if native is not None:
        env['RTB_NATIVE_ENGINE'] = native
    result = subprocess.run(['cmd.exe', '/d', '/c', str(scripts / 'start_lab.cmd')],
                            cwd=tmp_path, env=env, capture_output=True, text=True)
    if expected == 'default':
        match = re.search(r'set "RTB_NATIVE_ENGINE=([a-z_,]+)"', launcher('start_lab.cmd').decode())
        assert match
        expected = match.group(1)
    assert result.returncode == 0, result.stderr
    assert result.stderr == ''
    assert message in result.stdout
    assert f'STUB_ENGINE={expected}' in result.stdout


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
        _install_python_stub(stub)
        env['PATH'] = str(stub) + os.pathsep + env['PATH']
    else:
        stub = tmp_path / '.venv-nautilus' / 'Scripts'
        _install_python_stub(stub)
    result = subprocess.run(['cmd.exe', '/d', '/c', str(scripts / name)], cwd=tmp_path,
                            env=env, capture_output=True, text=True)
    assert result.returncode == 7, result.stderr
    assert result.stderr == ''
    assert f'Base de datos: "{db_path}"' in result.stdout
    assert f'STUB_DB={db_path}' in result.stdout
    assert 'STUB_ARGS=start' in result.stdout


@pytest.mark.skipif(os.name != 'nt', reason='requires real Windows cmd.exe')
@pytest.mark.parametrize('node_exit', [0, 1])
def test_data_launcher_autostarts_indicator_node(tmp_path, node_exit):
    scripts = tmp_path / 'scripts'
    scripts.mkdir()
    (scripts / 'start_data_split.cmd').write_bytes(launcher('start_data_split.cmd'))
    node_stub = (
        '@echo off\r\n'
        'setlocal EnableExtensions DisableDelayedExpansion\r\n'
        'set "RTB_NATIVE_ENGINE=leaked_native"\r\n'
        'set "RTB_NODE_ONLY_VAR=leaked_only"\r\n'
        'echo NODE_ORDER args=[%*]\r\n'
        f'endlocal & exit /b {node_exit}\r\n'
    ).encode('ascii')
    (scripts / 'start_indicator_node.cmd').write_bytes(node_stub)
    (scripts / 'supervisor.py').write_text(
        'import os, sys\n'
        'print("SUPERVISOR_ORDER args=" + " ".join(sys.argv[1:]))\n'
        'print("SUPERVISOR_NATIVE=" + os.environ.get("RTB_NATIVE_ENGINE", ""))\n'
        'print("SUPERVISOR_NODE_ONLY=" + os.environ.get("RTB_NODE_ONLY_VAR", ""))\n'
        'print("SUPERVISOR_RESEARCH=" + os.environ.get("RTB_DATA_RESEARCH_INPUTS", ""))\n'
        'print("SUPERVISOR_AI=" + os.environ.get("RTB_DATA_AI_INPUTS", ""))\n'
        'sys.exit(9)\n',
        encoding='utf-8',
    )
    stub = tmp_path / 'bin'
    _install_python_stub(stub)
    env = os.environ.copy()
    env.pop('RTB_NATIVE_ENGINE', None)
    env.pop('RTB_NODE_ONLY_VAR', None)
    env['PATH'] = str(stub) + os.pathsep + env['PATH']

    result = subprocess.run(
        ['cmd.exe', '/d', '/c', str(scripts / 'start_data_split.cmd'), '--extra-flag', 'value'],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 9, result.stderr
    assert result.stderr == ''
    lines = result.stdout.splitlines()
    assert 'Indicadores: nodo Rust (127.0.0.1:8002)' in lines
    assert 'NODE_ORDER args=[]' in lines
    assert 'SUPERVISOR_ORDER args=start --split --daemon --extra-flag value' in lines
    assert lines.index('NODE_ORDER args=[]') < lines.index(
        'SUPERVISOR_ORDER args=start --split --daemon --extra-flag value'
    )
    assert 'SUPERVISOR_NATIVE=' in lines
    assert 'SUPERVISOR_NODE_ONLY=' in lines
    assert 'SUPERVISOR_RESEARCH=1' in lines
    assert 'SUPERVISOR_AI=1' in lines


def test_ui_and_monitor_launchers():
    ui = launcher(NAMES[2]).decode()
    monitor = launcher(NAMES[3]).decode()
    assert 'VITE_APP_PROFILE=lab' in ui and 'npm run dev' in ui
    assert ('data_freshness_monitor.py --expect-l2-recorder --expect-hf-recorder '
            '--logs-dir "%ROOT%\\logs" --repeat-intervals 900,3600,7200 '
            '--heartbeat-hours 8,20 --log-file "%ROOT%\\logs\\data_freshness_monitor.log" %*') in monitor
    assert 'setx' not in monitor.lower()
    assert 'if not defined RTB_MONITOR_TELEGRAM' not in monitor
    docs = (ROOT / 'docs/RTB_FLOW_DATA_LAB_REHEARSAL.md').read_text(encoding='utf-8')
    assert 'setx' not in docs.lower()
    assert '<RUTA' not in docs and 'C:\\Users' not in docs
    assert 'scripts\\start_monitor.cmd --send-test' in docs
    assert '%RTB_MONITOR_TELEGRAM_TOKEN%' not in monitor
