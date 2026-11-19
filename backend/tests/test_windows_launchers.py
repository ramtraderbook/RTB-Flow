from pathlib import Path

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
    assert 'Base de datos: %RTB_DB_PATH%' in text
    assert 'supervisor.py start --split --daemon %*' in text


def test_lab_launcher():
    text = launcher(NAMES[1]).decode()
    for setting in ['RTB_DB_PATH=%ROOT%\\rtbflow.db', 'RTB_LAB_GENERATOR=1',
                    'RTB_LAB_AI=1', 'RTB_LAB_AI_DATA_PORT=8000',
                    'RTB_LAB_RESEARCH_DATA_PORT=8000']:
        assert f'set "{setting}"' in text
    assert 'if not defined RTB_DB_PATH set "RTB_DB_PATH=%ROOT%\\rtbflow.db"' in text
    assert 'Base de datos: %RTB_DB_PATH%' in text
    assert '.venv-nautilus\\Scripts\\python.exe' in text
    assert 'lab_supervisor.py start --daemon %*' in text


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
