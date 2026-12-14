"""Compat parity subprocess timeout policy and failure handling."""

import logging
import subprocess
from types import SimpleNamespace

import pytest

from scripts import run_backtest_nautilus as runner


def args(end="2026-03-01"):
    return runner._parse_args(["--strategy", "test", "--from", "2026-03-01", "--to", end])


@pytest.mark.parametrize("end,expected", [("2026-03-01", 3600), ("2026-03-06", 3600), ("2026-03-07", 4200), ("2026-03-21", 12600)])
def test_timeout_scales_with_inclusive_replay_days(monkeypatch, caplog, end, expected):
    monkeypatch.delenv("RTB_PARITY_BASELINE_TIMEOUT_S", raising=False)
    observed = []
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: observed.append(kw["timeout"]) or SimpleNamespace(returncode=1, stdout="", stderr=""))
    with caplog.at_level(logging.INFO, logger=runner.__name__):
        runner._run_compat_baseline_for_parity(args(end))
    assert observed == [expected]
    assert str(expected) in caplog.text


def test_unpadded_dates_use_cli_date_parser(monkeypatch):
    monkeypatch.delenv("RTB_PARITY_BASELINE_TIMEOUT_S", raising=False)
    observed = []
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: observed.append(kw["timeout"]) or SimpleNamespace(returncode=1, stdout="", stderr=""))
    runner._run_compat_baseline_for_parity(runner._parse_args(["--strategy", "test", "--from", "2026-3-1", "--to", "2026-3-7"]))
    assert observed == [4200]


def test_fresh_completion_uses_startup_evidence_not_replaced_file(tmp_path, monkeypatch):
    import hashlib
    import json
    import os
    summary = tmp_path / 'summary.json'
    old = b'{"gate_status":"passed"}'
    summary.write_bytes(old)
    digest = hashlib.sha256(old).hexdigest()
    (tmp_path / 'request.json').write_text(json.dumps({'expected_binding': {'fidelity_gate_sha256': digest}}))
    monkeypatch.setenv('RTB_FRESH_ARTIFACT_DIR', str(tmp_path))
    monkeypatch.setenv('RTB_FIDELITY_GATES_SUMMARY', str(summary))
    published = []
    monkeypatch.setattr(runner, 'publish_fresh_completion_from_output', lambda *args, **kwargs: published.append(kwargs['fidelity_gate']))
    summary.write_bytes(b'new summary')
    runner._publish_fresh_child_completion('output', digest, True)
    assert published == [{'sha256': digest, 'status': 'passed'}]
    runner._publish_fresh_child_completion('output', digest, False)
    assert published[-1]['status'] == 'failed'


def test_positive_override(monkeypatch):
    monkeypatch.setenv("RTB_PARITY_BASELINE_TIMEOUT_S", "12.5")
    observed = []
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: observed.append(kw["timeout"]) or SimpleNamespace(returncode=1, stdout="", stderr=""))
    runner._run_compat_baseline_for_parity(args("2026-03-21"))
    assert observed == [12.5]


@pytest.mark.parametrize("value", ["", "bad", "0", "-1", "nan", "inf"])
def test_invalid_override_warns_and_uses_default(monkeypatch, caplog, value):
    monkeypatch.setenv("RTB_PARITY_BASELINE_TIMEOUT_S", value)
    observed = []
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: observed.append(kw["timeout"]) or SimpleNamespace(returncode=1, stdout="", stderr=""))
    with caplog.at_level(logging.WARNING, logger=runner.__name__):
        runner._run_compat_baseline_for_parity(args("2026-03-21"))
    assert observed == [12600]
    assert "RTB_PARITY_BASELINE_TIMEOUT_S" in caplog.text


def test_timeout_returns_baseline_error(monkeypatch):
    monkeypatch.setenv("RTB_PARITY_BASELINE_TIMEOUT_S", "3")
    def timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output=b"partial out", stderr=b"partial err")
    monkeypatch.setattr(runner.subprocess, "run", timeout)
    result = runner._run_compat_baseline_for_parity(args())
    assert result == {"_parity_baseline_error": "timeout", "timeout_s": 3.0, "stdout_tail": "partial out", "stderr_tail": "partial err"}
    metrics = {"result_class": runner.RESULT_VALIDATED, "parity_report": {"status": "baseline_failed", "baseline_error": result}}
    runner._apply_parity_report_override(metrics, execution_mode="nautilus_trade_fill", parity_report_requested=True)
    assert metrics["result_class"] == runner.RESULT_BLOCKED


def test_nonzero_return_is_unchanged(monkeypatch):
    monkeypatch.delenv("RTB_PARITY_BASELINE_TIMEOUT_S", raising=False)
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: SimpleNamespace(returncode=7, stdout="x" * 1001, stderr="error"))
    assert runner._run_compat_baseline_for_parity(args()) == {"_parity_baseline_error": 7, "stdout_tail": "x" * 1000, "stderr_tail": "error"}


def test_real_timeout_reaps_child(monkeypatch):
    import sys
    import time

    monkeypatch.setenv("RTB_PARITY_BASELINE_TIMEOUT_S", "2")
    real_run = subprocess.run
    real_popen = subprocess.Popen
    children = []
    timeouts = []

    def tracked_popen(*positional, **kwargs):
        child = real_popen(*positional, **kwargs)
        children.append(child)
        return child

    def sleep_instead(cmd, **kwargs):
        timeouts.append(kwargs["timeout"])
        return real_run([sys.executable, "-c", "import time; time.sleep(30)"], **kwargs)

    monkeypatch.setattr(runner.subprocess, "Popen", tracked_popen)
    monkeypatch.setattr(runner.subprocess, "run", sleep_instead)
    start = time.monotonic()
    result = runner._run_compat_baseline_for_parity(args())
    elapsed = time.monotonic() - start

    assert 1.8 <= elapsed < 15
    assert timeouts == [2.0]
    assert len(children) == 1 and children[0].poll() is not None
    assert result == {"_parity_baseline_error": "timeout", "timeout_s": 2.0, "stdout_tail": "", "stderr_tail": ""}
