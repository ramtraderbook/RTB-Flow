import os
import subprocess
import sys

import pytest

from backend_nautilus.campaign.process_identity import ProbeError, SystemProcessProbe


def test_current_process_has_stable_identity():
    probe = SystemProcessProbe()
    pid, first = probe.current_identity()
    assert pid == os.getpid()
    assert first.alive and first.created_at is not None
    assert probe.identity(pid) == first


@pytest.mark.skipif(os.name != 'nt', reason='Windows process lifecycle')
def test_finished_process_is_dead():
    process = subprocess.Popen([sys.executable, '-c', 'pass'])
    assert process.wait(timeout=20) == 0
    assert not SystemProcessProbe().identity(process.pid).alive


def test_unknown_probe_paths():
    probe = SystemProcessProbe()
    with pytest.raises(ProbeError):
        probe.identity(-1)
    with pytest.raises(ProbeError):
        probe.processes_with_env_marker('marker')
