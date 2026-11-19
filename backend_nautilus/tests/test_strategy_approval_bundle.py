from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest

from backend_nautilus.approval.bundle import AuthoredCandidate, BundleWorkflow, CodexStrategyBundle
from backend_nautilus.approval.contracts import sha256_bytes
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.tests.test_codex_strategy_bundle import _brief, _request
from scripts.run_codex_strategy_approval import main


def seed_candidate(path, candidate_id, digest):
    with CampaignStore(str(path)) as store:
        store.ensure_schema()
        store.create_campaign(campaign_id='campaign', candidate_id=candidate_id, created_at_ms=0,
                              symbol='BTCUSDT', brief_json='{}', is_from='2024-01-01',
                              is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01')
        store.mint_candidate(campaign_id='campaign', candidate_id=candidate_id, from_state='IDEA',
                             to_state='MINTED', yaml_sha256=digest, ts_ms=1, actor='test')


def bundle():
    return CodexStrategyBundle(strategy_request=_request(), campaign_brief=_brief(), candidates=(
        AuthoredCandidate(name='first', yaml='name: first', acceptance_examples=({},)),
        AuthoredCandidate(name='second', yaml='name: second', acceptance_examples=({},))))


class Storage:
    async def admit_screening_milestone(self, run, intent, runtime):
        return run.run_id, 'intent', True


@pytest.mark.parametrize('valid', [True, False])
def test_bundle_workflow_initial_and_semantic_failure(tmp_path, valid):
    store = ApprovalStore(tmp_path / 'db')
    result = asyncio.run(BundleWorkflow(Storage(), store, semantic_validator=lambda value: valid).start(bundle()))
    op = store.get(result['operation_id'])
    assert (op.state, op.status) == (('BUNDLE_ADMITTED', 'READY') if valid else ('FAILED', 'FAILED'))
    assert len(store.receipts(op.operation_id)) == 1
    if not valid:
        assert result['reason'] == 'semantic_validation_failed:first'


@pytest.mark.parametrize('candidate,digest_match', [('absent', True), ('candidate', False)])
def test_cli_refuses_unbound_candidate_without_side_effects(tmp_path, capsys, candidate, digest_match):
    source = tmp_path / 'source.yaml'
    source.write_bytes(b'name: alpha\n')
    digest = sha256_bytes(source.read_bytes())
    db = tmp_path / 'db'
    seed_candidate(db, 'candidate', digest if digest_match else '0' * 64)
    args = ['--db', str(db), '--results-root', str(tmp_path / 'staging'), 'start',
            '--idempotency-key', 'key', '--candidate-id', candidate, '--strategy-name', 'alpha',
            '--yaml-path', str(source), '--yaml-sha256', digest]
    assert main(args) == 2
    out = capsys.readouterr()
    assert out.out == '' and out.err == 'campaign candidate missing or YAML hash mismatch\n'
    with sqlite3.connect(db) as conn:
        assert conn.execute('SELECT count(*) FROM strategy_approval_operations').fetchone()[0] == 0
        assert conn.execute('SELECT count(*) FROM strategy_approval_receipts').fetchone()[0] == 0
    assert not (tmp_path / 'staging').exists()


def test_resume_waiting_and_accepted_parameters_are_honest(tmp_path, capsys):
    store = ApprovalStore(tmp_path / 'db')
    op = store.start('key', 'candidate', 'a' * 64)
    cp = store.await_owner(op.operation_id, 'PARAMETERS', 'b' * 64, {})
    args = ['--db', str(tmp_path / 'db'), '--results-root', str(tmp_path), 'resume', '--operation-id', op.operation_id]
    assert main(args) == 0
    waiting = json.loads(capsys.readouterr().out)
    assert waiting['status'] == 'AWAITING_OWNER' and waiting['next_action'] == 'approve'
    assert store.get(op.operation_id).version == 0
    store.approve(op.operation_id, cp.checkpoint_id, cp.subject_sha256)
    assert main(args) == 0
    blocked = json.loads(capsys.readouterr().out)
    assert blocked['status'] == 'BLOCKED' and blocked['reason'] and blocked['next_action']
    assert store.get(op.operation_id).version == 0
