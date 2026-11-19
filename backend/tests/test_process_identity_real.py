"""Real-process checks for the identity-verified terminator (no mocks)."""
import subprocess
import sys

from backend.generator.process_identity import terminate_verified_process
from backend.generator.storage import process_creation_time


def _sleeper():
    return subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])


def test_refuses_when_creation_time_does_not_match():
    child = _sleeper()
    try:
        created = process_creation_time(child.pid)
        assert created is not None
        assert terminate_verified_process(child.pid, created + 1) is False
        assert child.poll() is None, 'a mismatched identity must never be signalled'
    finally:
        child.kill()
        child.wait(timeout=10)


def test_terminates_exact_process_and_confirms_exit():
    child = _sleeper()
    created = process_creation_time(child.pid)
    assert terminate_verified_process(child.pid, created) is True
    assert child.wait(timeout=10) is not None
