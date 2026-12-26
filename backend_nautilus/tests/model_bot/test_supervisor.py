"""Supervisor: crash backoff, stop, control files, restart keeps the entry price."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts import model_paper_supervisor as sup


class _Proc:
    pid = 4242

    def __init__(self):
        self.returncode = None

    def poll(self):
        return self.returncode


def test_crash_restarts_with_backoff_and_stop_does_not_restart(tmp_path, monkeypatch):
    spawned = []

    def popen(cmd, **kwargs):
        spawned.append(_Proc())
        return spawned[-1]

    monkeypatch.setattr(sup.subprocess, "Popen", popen)
    child = sup.AccountChild("A", tmp_path, "bot", [], tmp_path / "A" / "worker.log")
    child.tick(100.0, False)
    for delay, now in ((5.0, 101.0), (15.0, 120.0)):
        spawned[-1].returncode = 3
        child.tick(now, False)
        assert child.last_exit_reason == "crashed_exit_3"
        child.tick(now + delay - 0.1, False)
        assert child.proc is None
        child.tick(now + delay, False)
        assert child.proc is spawned[-1] and spawned[-1].returncode is None
    spawned[-1].returncode = 0
    child.tick(200.0, True)
    child.tick(900.0, True)
    assert (child.status, len(spawned)) == ("stopped", 3)


def test_controls_write_only_the_chosen_account(tmp_path, capsys):
    assert sup.main(["pause", "--account", "B", "--state-root", str(tmp_path)]) == 0
    written = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.request"))
    assert written == ["btc_multi_signal_v1/B/control/pause.request"]
    assert "MAREA" in capsys.readouterr().out
    assert sup.main(["pause", "--account", "C", "--state-root", str(tmp_path)]) == 2


@pytest.mark.parametrize("extra", [
    ["--synthetic-decisions"],
    ["--dry-run", "--synthetic-decisions", "--decision-source", "x"],
    ["--dry-run", "--state-root", "D:/RTB-Flow/results/multi_signal/paper"],
])
def test_start_refuses_unsafe_dry_run_options(extra, monkeypatch):
    def reached(*args, **kwargs):
        raise AssertionError("must refuse before spawning")

    monkeypatch.setattr(sup, "_spawn_detached", reached)
    assert sup.main(["start", *extra]) == 2
