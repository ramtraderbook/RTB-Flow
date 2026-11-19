import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend_nautilus.campaign.process_identity import ProcessIdentity, ProbeError
from backend_nautilus.campaign.stage_runs import StageRunError, StageRunStore


class Probe:
    def __init__(self):
        self.states = {10: ProcessIdentity(True, 1.0)}

    def current_identity(self):
        return 10, ProcessIdentity(True, 1.0)

    def identity(self, pid):
        value = self.states.get(pid, ProcessIdentity(False, None))
        if isinstance(value, Exception):
            raise value
        return value


@pytest.fixture
def setup(tmp_path):
    clock = [100]
    probe = Probe()
    db = str(tmp_path / 'db')
    return StageRunStore(db, lambda: clock[0], probe), clock, probe, db


def claim(store, owner='owner', deadline=None):
    return store.claim('campaign', 'candidate', 'stage', 'plan', 'input', owner, 5, deadline)


def running(store):
    first = claim(store)
    assert first.acquired and first.reason == 'acquired'
    store.mark_spawned(first.run['run_id'], 'owner', 20, 2.0)
    return first.run['run_id']


def test_race(tmp_path):
    db = str(tmp_path / 'db')
    probe = Probe()
    stores = [StageRunStore(db, lambda: 100, probe) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, stores))
    assert sum(result.acquired for result in results) == 1
    assert sorted(result.reason for result in results) == ['acquired', 'in_progress']


def test_expiry_heartbeat_and_owner_guard(setup):
    store, clock, probe, _ = setup
    run_id = running(store)
    clock[0] = 200
    assert claim(store, 'other').reason == 'in_progress'
    before = store.list_runs()
    with pytest.raises(StageRunError):
        store.heartbeat(run_id, 'other', 30)
    assert store.list_runs() == before
    store.heartbeat(run_id, 'owner', 30)
    row = store.list_runs()[0]
    assert row['heartbeat_at_ms'] == 200 and row['lease_expires_at_ms'] == 230


@pytest.mark.parametrize('owner', [ProcessIdentity(False, None), ProcessIdentity(True, 2.0)])
def test_dead_or_reused_owner_reclaims_with_proof(setup, owner):
    store, clock, probe, _ = setup
    running(store)
    probe.states[10] = owner
    result = claim(store, 'other')
    assert result.acquired
    old, new = store.list_runs()
    assert old['status'] == 'ABANDONED' and new['attempt'] == 2
    proof = json.loads(old['recovery_proof_json'])
    assert proof['owner']['pid'] == 10 and proof['owner']['observed'] == 'gone'
    assert proof['child']['pid'] == 20 and proof['at_ms'] == 100


def test_orphan_and_spawn_ambiguity(setup):
    store, _, probe, _ = setup
    running(store)
    probe.states[10] = ProcessIdentity(False, None)
    probe.states[20] = ProcessIdentity(True, 2.0)
    before = store.list_runs()
    assert claim(store, 'other').reason == 'orphan_child_running'
    assert store.list_runs() == before


def test_spawning_dead_owner_is_ambiguous(setup):
    store, _, probe, _ = setup
    claim(store)
    probe.states[10] = ProcessIdentity(False, None)
    before = store.list_runs()
    assert claim(store, 'other').reason == 'spawn_ambiguous'
    assert store.list_runs() == before


@pytest.mark.parametrize('identity', [ProbeError('unknown'), ProcessIdentity(True, None)])
def test_unknown_never_writes(setup, identity):
    store, _, probe, _ = setup
    running(store)
    probe.states[10] = identity
    before = store.list_runs()
    assert claim(store, 'other').reason == 'identity_unknown'
    assert store.list_runs() == before


def test_running_without_child_dead_owner_reclaims_with_proof(setup):
    store, _, probe, db = setup
    run_id = claim(store).run['run_id']
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE campaign_stage_runs SET status='RUNNING' WHERE run_id=?", (run_id,))
    probe.states[10] = ProcessIdentity(False, None)
    assert claim(store, 'other').acquired
    old, new = store.list_runs()
    proof = json.loads(old['recovery_proof_json'])
    assert old['status'] == 'ABANDONED' and new['attempt'] == 2
    assert proof['owner']['observed'] == 'gone'
    assert proof['child'] == {'pid': None, 'created_at': None, 'observed': 'gone'}


def test_child_probe_error_preserves_row(setup):
    store, _, probe, _ = setup
    running(store)
    probe.states[10] = ProcessIdentity(False, None)
    probe.states[20] = ProbeError('unknown child')
    before = store.list_runs()
    assert claim(store, 'other').reason == 'identity_unknown'
    assert store.list_runs() == before


def test_deadline(setup):
    store, clock, _, _ = setup
    claim(store, deadline=120)
    clock[0] = 121
    assert claim(store, 'other').reason == 'deadline_exceeded'


def test_no_deadline(setup):
    store, clock, _, _ = setup
    claim(store)
    clock[0] = 999999
    assert claim(store, 'other').reason == 'in_progress'


def test_operator_release(setup):
    store, _, probe, _ = setup
    run_id = claim(store).run['run_id']
    before = store.list_runs()
    with pytest.raises(StageRunError):
        store.operator_release(run_id, True)
    assert store.list_runs() == before
    probe.states[10] = ProbeError('unknown')
    with pytest.raises(StageRunError):
        store.operator_release(run_id, True)
    assert store.list_runs() == before
    probe.states[10] = ProcessIdentity(False, None)
    with pytest.raises(StageRunError):
        store.operator_release(run_id, False)
    assert store.list_runs() == before
    store.operator_release(run_id, True)
    row = store.list_runs()[0]
    assert row['status'] == 'ABANDONED'
    assert json.loads(row['recovery_proof_json']) == {'operator_asserted_no_child': True, 'at_ms': 100}


def test_complete_binding_and_mutation_guards(setup):
    store, _, _, _ = setup
    run_id = running(store)
    for method, args in [(store.complete, ('other', 'evidence')), (store.fail, ('other',)), (store.release, ('other',))]:
        with pytest.raises(StageRunError):
            method(run_id, *args)
    store.complete(run_id, 'owner', 'evidence')
    before = store.list_runs()
    assert claim(store, 'other').reason == 'already_complete'
    with pytest.raises(StageRunError):
        store.heartbeat(run_id, 'owner', 5)
    assert store.list_runs() == before
