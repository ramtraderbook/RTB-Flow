"""The resume watcher must not reconfigure process logging (worker import side effect)."""
import subprocess
import sys
from pathlib import Path

CODE = r'''
import asyncio, logging
from backend.generator.run_control_watcher import watch_run_control

class Cursor:
    async def fetchone(self):
        return (1,)

class Ctx:
    async def __aenter__(self):
        return Cursor()
    async def __aexit__(self, *exc):
        return False

class Conn:
    def execute(self, *args, **kwargs):
        return Ctx()

class Engine:
    is_paused = False
    def request_stop(self):
        pass

before = (len(logging.getLogger().handlers), logging.getLogger().level)
asyncio.run(watch_run_control(Conn(), 'r', Engine(), interval=0))
print(before, (len(logging.getLogger().handlers), logging.getLogger().level))
'''


def test_watcher_leaves_root_logging_untouched():
    root = Path(__file__).resolve().parents[3]
    out = subprocess.run([sys.executable, '-c', CODE], cwd=root, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    before, after = out.stdout.strip().split(') (')
    assert before + ')' == '(' + after, out.stdout
