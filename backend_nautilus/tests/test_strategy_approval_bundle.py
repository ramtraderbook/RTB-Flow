from __future__ import annotations

import asyncio
from contextlib import closing
import json
import sqlite3

import pytest

from backend_nautilus.approval.bundle import AuthoredCandidate, BundleWorkflow, CodexStrategyBundle
from backend_nautilus.approval.contracts import sha256_bytes
from backend_nautilus.approval.store import ApprovalStore
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.process_identity import ProcessIdentity, ProbeError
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

    def files():
        return {path.relative_to(tmp_path): path.read_bytes()
                for path in tmp_path.rglob('*') if path.is_file()}

    def campaign_state():
        with CampaignStore(str(db)) as store:
            return (dict(store.get_campaign_full('campaign')),
                    dict(store.get_candidate_full('candidate')))

    before_state = campaign_state()
    before_files = files()
    assert db.relative_to(tmp_path) in before_files
    assert main(args) == 2
    out = capsys.readouterr()
    assert out.out == '' and out.err == 'campaign candidate missing or YAML hash mismatch\n'
    assert files() == before_files
    assert campaign_state() == before_state
    with closing(sqlite3.connect(f'{db.as_uri()}?mode=ro', uri=True)) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' "
                            "AND name LIKE 'strategy_approval_%'").fetchall() == []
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


def test_overlapping_bundle_starts_run_screening_once(tmp_path):
    async def exercise():
        started, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def screen(run_id, runtime):
            calls.append(run_id)
            started.set()
            await release.wait()

        workflow = BundleWorkflow(Storage(), ApprovalStore(tmp_path / 'db'),
                                  semantic_validator=lambda value: True, screening_runner=screen)
        first = asyncio.create_task(workflow.start(bundle()))
        await started.wait()
        second = asyncio.create_task(workflow.start(bundle()))
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(first, second)
        assert len(calls) == 1
        assert results[1]['reason'] == 'bundle_screening_in_progress'
        assert results[0]['downstream_calls'] == 1
        assert results[1]['downstream_calls'] == 0
        assert (await workflow.start(bundle()))['downstream_calls'] == 0

    asyncio.run(exercise())


def test_expired_live_screening_cannot_overlap(tmp_path, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr('backend_nautilus.approval.bundle.time.time', lambda: clock[0])

    async def exercise():
        started, release = asyncio.Event(), asyncio.Event()
        calls = []

        async def screen(run_id, runtime):
            calls.append(run_id)
            started.set()
            await release.wait()

        workflow = BundleWorkflow(Storage(), ApprovalStore(tmp_path / 'db'),
                                  semantic_validator=lambda value: True, screening_runner=screen)
        first = asyncio.create_task(workflow.start(bundle()))
        await started.wait()
        clock[0] += 86401
        second = asyncio.create_task(workflow.start(bundle()))
        await asyncio.sleep(0)
        release.set()
        results = await asyncio.gather(first, second, return_exceptions=True)
        assert len(calls) == 1
        assert results[1]['reason'] == 'bundle_screening_in_progress'
        assert results[0]['downstream_calls'] == 1

    asyncio.run(exercise())


def test_screening_failure_is_retryable(tmp_path):
    calls = []
    def screen(run_id, runtime):
        calls.append(run_id)
        if len(calls) == 1:
            raise RuntimeError('failed')
    workflow = BundleWorkflow(Storage(), ApprovalStore(tmp_path / 'db'),
                              semantic_validator=lambda value: True, screening_runner=screen)
    with pytest.raises(RuntimeError):
        asyncio.run(workflow.start(bundle()))
    asyncio.run(workflow.start(bundle()))
    asyncio.run(workflow.start(bundle()))
    assert len(calls) == 2


def test_expired_screening_lease_without_containment_fails_closed(tmp_path):
    store = ApprovalStore(tmp_path / 'db')
    item = bundle()
    op = store.start_pending(item.strategy_request.idempotency_key, item.run_id, item.manifest_sha256)
    class DeadProbe:
        def current_identity(self):
            return 10, ProcessIdentity(True, 1.0)
        def identity(self, pid):
            return ProcessIdentity(False, None)
    store.claim_stage_run(op.operation_id, op.validated_candidate_id, 'bundle_screening',
                          item.manifest_sha256, item.manifest_sha256, 'bundle_workflow',
                          item.run_id, now_ms=0, lease_ms=1, owner=(20, 2.0))
    calls = []
    workflow = BundleWorkflow(Storage(), store, semantic_validator=lambda value: True,
                              screening_runner=lambda run_id, runtime: calls.append(run_id), probe=DeadProbe())
    asyncio.run(workflow.start(item))
    assert calls == []


def test_expired_unknown_owner_fails_closed(tmp_path):
    class UnknownProbe:
        def current_identity(self):
            return 10, ProcessIdentity(True, 1.0)
        def identity(self, pid):
            raise ProbeError('unknown')
    store = ApprovalStore(tmp_path / 'db')
    item = bundle()
    op = store.start_pending(item.strategy_request.idempotency_key, item.run_id, item.manifest_sha256)
    stage, _ = store.claim_stage_run(op.operation_id, op.validated_candidate_id, 'bundle_screening',
        item.manifest_sha256, item.manifest_sha256, 'bundle_workflow', item.run_id,
        now_ms=0, lease_ms=1, owner=(20, 2.0))
    calls = []
    workflow = BundleWorkflow(Storage(), store, semantic_validator=lambda value: True,
        screening_runner=lambda *args: calls.append(args), clock=lambda: 100, probe=UnknownProbe())
    result = asyncio.run(workflow.start(item))
    assert result['reason'] == 'bundle_screening_in_progress' and calls == []
    assert store.stage_run(stage.stage_run_id) == stage


def test_heartbeat_renews_and_stops(tmp_path):
    async def exercise():
        store = ApprovalStore(tmp_path / 'db')
        entered, release = asyncio.Event(), asyncio.Event()
        async def screen(*args):
            entered.set()
            await release.wait()
        workflow = BundleWorkflow(Storage(), store, semantic_validator=lambda value: True,
                                  screening_runner=screen, lease_ms=30)
        task = asyncio.create_task(workflow.start(bundle()))
        await entered.wait()
        with sqlite3.connect(store.path) as db:
            before = db.execute('SELECT lease_expires_at_ms FROM strategy_approval_stage_runs').fetchone()[0]
        await asyncio.sleep(.05)
        with sqlite3.connect(store.path) as db:
            after = db.execute('SELECT lease_expires_at_ms FROM strategy_approval_stage_runs').fetchone()[0]
        assert after > before
        release.set()
        await task
        await asyncio.sleep(.02)
        with sqlite3.connect(store.path) as db:
            assert db.execute('SELECT lease_expires_at_ms FROM strategy_approval_stage_runs').fetchone()[0] == after
    asyncio.run(exercise())


def test_cancelled_thread_screening_keeps_claim(tmp_path):
    import threading
    async def exercise():
        entered, release = threading.Event(), threading.Event()
        calls = []
        def blocking():
            calls.append(1)
            entered.set()
            release.wait(5)
        async def screen(*args):
            await asyncio.to_thread(blocking)
        workflow = BundleWorkflow(Storage(), ApprovalStore(tmp_path / 'db'),
            semantic_validator=lambda _: True, screening_runner=screen)
        task = asyncio.create_task(workflow.start(bundle()))
        await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        try:
            result = await workflow.start(bundle())
            assert result['reason'] == 'bundle_screening_in_progress'
            assert len(calls) == 1
        finally:
            release.set()
    asyncio.run(exercise())


def test_heartbeat_error_does_not_discard_success(tmp_path, monkeypatch):
    async def exercise():
        store = ApprovalStore(tmp_path / 'db')
        def broken(*args):
            raise OSError('heartbeat failed')
        monkeypatch.setattr(store, 'renew_stage_run', broken)
        calls = []
        async def screen(*args):
            calls.append(1)
            await asyncio.sleep(.05)
        workflow = BundleWorkflow(Storage(), store, semantic_validator=lambda _: True,
                                  screening_runner=screen, lease_ms=30)
        await workflow.start(bundle())
        await workflow.start(bundle())
        assert calls == [1]
    asyncio.run(exercise())


@pytest.mark.parametrize("valid", [False, True])
def test_retry_after_generator_admission_validates_and_runs_once(tmp_path, valid):
    class ExistingStorage:
        async def admit_screening_milestone(self, run, intent, runtime):
            return run.run_id, "intent", False

    store = ApprovalStore(tmp_path / "db")
    validated, screened = [], []
    def validate(value):
        validated.append(value)
        return valid
    def screen(run_id, runtime):
        screened.append(run_id)
    workflow = BundleWorkflow(ExistingStorage(), store, semantic_validator=validate, screening_runner=screen)
    first = asyncio.run(workflow.start(bundle()))
    assert validated
    assert first["status"] == ("READY" if valid else "FAILED")
    assert len(screened) == int(valid)
    asyncio.run(workflow.start(bundle()))
    assert len(screened) == int(valid)


def test_in_process_dead_owner_recovery(tmp_path):
    class Probe:
        def current_identity(self):
            return 10, ProcessIdentity(True, 1.0)
        def identity(self, pid):
            return ProcessIdentity(False, None)
    async def exercise():
        store = ApprovalStore(tmp_path / 'db')
        entered = asyncio.Event()
        async def screen(*args):
            entered.set()
            await asyncio.Event().wait()
        first = BundleWorkflow(Storage(), store, semantic_validator=lambda _: True,
            screening_runner=screen, screening_in_process=True, clock=lambda: 0, probe=Probe(), lease_ms=1)
        task = asyncio.create_task(first.start(bundle()))
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        calls = []
        second = BundleWorkflow(Storage(), store, semantic_validator=lambda _: True,
            screening_runner=lambda *args: calls.append(args), screening_in_process=True,
            clock=lambda: 100, probe=Probe(), lease_ms=1)
        result = await second.start(bundle())
        assert result['downstream_calls'] == 1 and len(calls) == 1
    asyncio.run(exercise())


def test_operator_release_requires_proof_and_records_receipt(tmp_path, capsys):
    store = ApprovalStore(tmp_path / 'db')
    item = bundle()
    op = store.start_pending(item.strategy_request.idempotency_key, item.run_id, item.manifest_sha256)
    stage, _ = store.claim_stage_run(op.operation_id, op.validated_candidate_id, 'bundle_screening',
        item.manifest_sha256, item.manifest_sha256, 'bundle_workflow', item.run_id,
        now_ms=0, lease_ms=1, owner=(20, 2.0))
    class Probe:
        def __init__(self, identity): self.result = identity
        def identity(self, pid):
            if isinstance(self.result, Exception): raise self.result
            return self.result
    for value in (ProcessIdentity(True, 2.0), ProcessIdentity(True, None), ProbeError('unknown')):
        with pytest.raises(ValueError):
            store.operator_release_stage_run(stage.stage_run_id, True, probe=Probe(value))
        assert store.stage_run(stage.stage_run_id).status == 'RUNNING'
    with pytest.raises(ValueError):
        store.operator_release_stage_run(stage.stage_run_id, False, probe=Probe(ProcessIdentity(False, None)))
    proof = store.operator_release_stage_run(stage.stage_run_id, True, probe=Probe(ProcessIdentity(False, None)))
    assert proof['owner_proof'] == 'owner_gone'
    assert store.receipts(op.operation_id)[0]['payload'] == proof


def test_operator_release_cli_legacy_and_confirmation(tmp_path, capsys):
    db = tmp_path / 'db'
    store = ApprovalStore(db)
    item = bundle()
    op = store.start_pending(item.strategy_request.idempotency_key, item.run_id, item.manifest_sha256)
    stage, _ = store.claim_stage_run(op.operation_id, op.validated_candidate_id, 'bundle_screening',
        item.manifest_sha256, item.manifest_sha256, 'bundle_workflow', item.run_id, now_ms=0, lease_ms=1)
    args = ['--db', str(db), '--results-root', str(tmp_path), 'release-screening', '--operation-id', op.operation_id]
    assert main(args) == 2
    assert capsys.readouterr().err
    assert store.stage_run(stage.stage_run_id).status == 'RUNNING'
    assert main(args + ['--confirm-no-screening']) == 0
    assert json.loads(capsys.readouterr().out)['owner_proof'] == 'legacy_unknown'
