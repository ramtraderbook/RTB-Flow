"""Independent tests for true-WFO recovery bindings."""
import json
from pathlib import Path

import pytest

from backend_nautilus.approval import true_wfo_checkpoint as checkpoint
from backend_nautilus.tests.test_campaign_true_wfo_checkpoint import env, run, WrapperRunner


def test_copied_terminal_evidence_cannot_cross_replay_identity(env, monkeypatch):
    original = checkpoint.apply_gate_result
    def interrupted(*args, **kwargs):
        raise RuntimeError('interrupted')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', interrupted)
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    old_artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    old_progress = old_artifact.with_name('progress.json')
    old_bytes = old_artifact.read_bytes(), old_progress.read_bytes()
    new_dir = env[0] / 'new-checkpoint'
    new_dir.mkdir()
    artifact, progress = new_dir / 'true_wfo.json', new_dir / 'progress.json'
    artifact.write_bytes(old_bytes[0])
    progress.write_bytes(old_bytes[1])
    monkeypatch.setattr(checkpoint, 'work_dir', lambda *args: new_dir)
    monkeypatch.setattr(checkpoint, 'replay_identity', lambda *_: 'new-identity')
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_: 'new-identity')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    count = len(env[2].list_dispatches('c'))
    def no_wrapper(*args, **kwargs):
        pytest.fail('must not dispatch')
    result = run(env, no_wrapper, [])
    assert result['status'] == 'BLOCKED'
    assert 'identity' in result['error'].lower()
    assert (artifact.read_bytes(), progress.read_bytes()) == old_bytes
    assert (old_artifact.read_bytes(), old_progress.read_bytes()) == old_bytes
    assert len(env[2].list_dispatches('c')) == count


def test_changed_identity_runs_in_new_directory_preserving_old(env, monkeypatch):
    import sys
    wrapper = sys.modules[WrapperRunner.__module__].wrapper
    original = checkpoint.apply_gate_result
    def interrupted(*args, **kwargs):
        raise RuntimeError('interrupted')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', interrupted)
    with pytest.raises(RuntimeError, match='interrupted'):
        run(env, WrapperRunner(), [])
    old_artifact = next((env[0] / 'results').rglob('true_wfo.json'))
    old_progress = old_artifact.with_name('progress.json')
    before = old_artifact.read_bytes(), old_progress.read_bytes()
    monkeypatch.setattr(checkpoint, 'replay_identity', lambda *_: 'new-identity')
    monkeypatch.setattr('backend_nautilus.campaign.oat_policy.replay_identity', lambda *_: 'new-identity')
    monkeypatch.setattr(wrapper, 'replay_identity', lambda *_: 'new-identity')
    monkeypatch.setattr(checkpoint, 'apply_gate_result', original)
    runner = WrapperRunner()
    assert run(env, runner, [])['state'] == 'TRUE_WFO_PASSED'
    assert runner.children > 0
    artifacts = list((env[0] / 'results').rglob('true_wfo.json'))
    assert len(artifacts) == 2
    assert (old_artifact.read_bytes(), old_progress.read_bytes()) == before
