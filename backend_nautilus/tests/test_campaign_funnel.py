import json
import hashlib
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend_nautilus.campaign import machine
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at, _seed_dual_replay_proof


def setup_funnel(tmp_path, entries, k=2):
    from backend_nautilus.campaign.funnel import FunnelStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp')
    for name, verdict, trades, pnl in entries:
        _seed_candidate_at(db, 'camp', name, 'MINTED')
        if verdict:
            artifact = tmp_path / (name + '.json')
            data = json.dumps({'total_trades': trades, 'pnl': pnl}).encode()
            artifact.write_bytes(data)
            machine.apply_gate_result(store, GateResult(gate_id='cribado', campaign_id='camp',
                candidate_id=name, verdict=Verdict(verdict), artifact_path=str(artifact),
                artifact_sha256=hashlib.sha256(data).hexdigest(), details={'total_trades': trades, 'pnl': pnl},
                produced_at_ms=1), ts_ms=1)
    funnel = FunnelStore(db)
    funnel.open_funnel('camp', k)
    return db, store, funnel


def test_missing_dual_proof_cannot_select_funnel_winner(tmp_path):
    from backend_nautilus.campaign.funnel import NonDecisive
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0)])
    funnel.freeze('camp', 1)
    gate_id = _replay(store, 'a', 'PASS')
    with pytest.raises(NonDecisive, match='dual replay proof required'):
        funnel.record_attempt('camp', gate_id, 3)
    state = funnel.status('camp')
    assert state['funnel']['status'] == 'FROZEN'
    assert state['funnel']['winner_candidate_id'] is None
    assert state['attempts'] == []
    assert not funnel.is_oos_eligible('camp', 'a')


def _driver_replay(store, tmp_path, candidate):
    from backend_nautilus.tests import test_campaign_driver as helpers
    original = helpers._write_metrics
    def write_metrics(path, payload):
        original(path, {**payload, 'execution_mode': 'nautilus_trade_fill'})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(helpers, '_write_metrics', write_metrics)
        _seed_dual_replay_proof(store, tmp_path, campaign_id='camp', candidate_id=candidate)
    return store._conn.execute("SELECT id FROM campaign_gate_results WHERE campaign_id='camp' AND candidate_id=? AND gate_id='replay' ORDER BY id DESC LIMIT 1", (candidate,)).fetchone()[0]


def test_attempt_binds_persisted_replay_evidence(tmp_path):
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0)])
    funnel.freeze('camp', 1)
    gate_id = _driver_replay(store, tmp_path, 'a')
    funnel.record_attempt('camp', gate_id, 3)
    attempt = funnel.status('camp')['attempts'][0]
    gate = store._conn.execute('SELECT artifact_sha256 FROM campaign_gate_results WHERE id=?', (gate_id,)).fetchone()
    assert (attempt['candidate_id'], attempt['verdict'], attempt['artifact_sha256']) == ('a', 'PASS', gate['artifact_sha256'])
    assert funnel.is_oos_eligible('camp', 'a')


def test_order_freeze_prefilter_and_idempotence(tmp_path):
    entries = [('b', 'PASS', 8, 0), ('a', 'PASS', 8, 0), ('c', 'PASS', 2, 100000), ('d', 'PASS', 9, 0)]
    db, store, funnel = setup_funnel(tmp_path, entries)
    funnel.discard('camp', 'd', 'operator choice', 1)
    funnel.freeze('camp', 1)
    before = funnel.status('camp')
    assert [m['candidate_id'] for m in before['members']] == ['a', 'b']
    assert [m['activity_trades'] for m in before['members']] == [8, 8]
    funnel.freeze('camp', 2)
    assert funnel.status('camp') == before
    json.dumps(before)
    with pytest.raises(Exception):
        funnel.open_funnel('camp', 3)


def test_pending_and_zero_eligible(tmp_path):
    from backend_nautilus.campaign.funnel import FunnelNotReady
    db, store, funnel = setup_funnel(tmp_path, [('a', None, 0, 0), ('b', 'FAIL', 0, 0)])
    with pytest.raises(FunnelNotReady) as error:
        funnel.freeze('camp', 1)
    assert 'a' in error.value.pending_ids
    machine.apply_gate_result(store, GateResult(gate_id='cribado', campaign_id='camp', candidate_id='a',
        verdict=Verdict.INCONCLUSIVE, artifact_path=None, artifact_sha256=None, details={}, produced_at_ms=2), ts_ms=2)
    with pytest.raises(FunnelNotReady):
        funnel.freeze('camp', 3)
    funnel.discard('camp', 'a', 'cannot retry', 3)
    funnel.freeze('camp', 3)
    assert funnel.status('camp')['funnel']['status'] == 'NONE_PASS'
    assert funnel.next_decisive('camp') is None


def _replay(store, candidate, verdict, marked=True):
    details = {}
    if marked:
        from backend_nautilus.campaign.funnel import FunnelStore
        conn = store._conn
        funnel = FunnelStore(store._db_path)
        member = conn.execute('SELECT position FROM campaign_funnel_members WHERE campaign_id=? AND candidate_id=?', ('camp', candidate)).fetchone()
        if member:
            position = member['position']
            boundary = funnel._boundary(conn, 'camp', position)
            details['funnel_decisive'] = {'position': position, 'frozen_after_gate_id': boundary}
    gid = store.record_gate_evidence_only(campaign_id='camp', candidate_id=candidate,
        gate_id='replay', verdict=verdict, artifact_path=None, artifact_sha256='hash',
        details_json=json.dumps(details), produced_at_ms=2)
    if verdict in ('PASS', 'FAIL'):
        store._conn.execute("INSERT INTO campaign_transitions (campaign_id,candidate_id,from_state,to_state,ts_ms,actor,gate_result_id) VALUES (?,?,?,?,?,?,?)", ('camp', candidate, 'CRIBADO_PASSED', 'REPLAY_PASSED', 2, 'test', gid))
    return gid


def test_attempts_and_oos(tmp_path):
    from backend_nautilus.campaign.funnel import NonDecisive, OutOfOrderAttempt
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0), ('b', 'PASS', 1, 0)])
    assert funnel.is_oos_eligible('absent', 'a')
    assert not funnel.is_oos_eligible('camp', 'a')
    funnel.freeze('camp', 1)
    with pytest.raises(OutOfOrderAttempt):
        funnel.record_attempt('camp', _replay(store, 'b', 'PASS'), 2)
    for verdict in ('INCONCLUSIVE', 'ENGINE_ERROR'):
        with pytest.raises(NonDecisive):
            funnel.record_attempt('camp', _replay(store, 'a', verdict), 2)
    assert funnel.status('camp')['attempts'] == []
    assert funnel.next_decisive('camp')['candidate_id'] == 'a'
    funnel.record_attempt('camp', _replay(store, 'a', 'FAIL'), 2)
    assert funnel.next_decisive('camp')['candidate_id'] == 'b'
    funnel.record_attempt('camp', _driver_replay(store, tmp_path, 'b'), 3)
    assert funnel.status('camp')['funnel']['status'] == 'WINNER'
    assert not funnel.is_oos_eligible('camp', 'a')
    assert funnel.is_oos_eligible('camp', 'b')
    with pytest.raises(OutOfOrderAttempt):
        funnel.record_attempt('camp', _replay(store, 'b', 'PASS'), 4)


def test_recording_the_same_replay_result_twice_is_a_noop(tmp_path):
    """The post-apply fast path may race `reconcile`: re-recording the gate
    result already recorded must not raise nor add a second attempt."""
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0), ('b', 'PASS', 1, 0)])
    funnel.freeze('camp', 1)
    winner = _driver_replay(store, tmp_path, 'a')
    funnel.record_attempt('camp', winner, 2)
    funnel.record_attempt('camp', winner, 3)
    state = funnel.status('camp')
    assert state['funnel']['status'] == 'WINNER'
    assert len(state['attempts']) == 1


def test_all_fail_and_concurrent_freeze(tmp_path):
    from backend_nautilus.campaign.funnel import FunnelStore
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0), ('b', 'PASS', 1, 0)])
    second = FunnelStore(db)
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda f: f.freeze('camp', 1), (funnel, second)))
    assert funnel.status('camp')['members'] == second.status('camp')['members']
    funnel.record_attempt('camp', _replay(store, 'a', 'FAIL'), 2)
    funnel.record_attempt('camp', _replay(store, 'b', 'FAIL'), 3)
    assert funnel.status('camp')['funnel']['status'] == 'NONE_PASS'
    assert funnel.next_decisive('camp') is None


def test_jd_unbacked_replay_is_not_decisive(tmp_path):
    db, store, funnel = setup_funnel(tmp_path, [("a", "PASS", 2, 0)])
    funnel.freeze("camp", 1)
    store.record_gate_evidence_only(campaign_id="camp", candidate_id="a", gate_id="replay",
        verdict="PASS", artifact_path=None, artifact_sha256=None, details_json="{}", produced_at_ms=2)
    funnel.reconcile("camp", 3)
    assert funnel.status("camp")["funnel"]["status"] != "WINNER"


def test_jd_inconclusive_remains_pending(tmp_path):
    from backend_nautilus.campaign.funnel import FunnelNotReady
    db, store, funnel = setup_funnel(tmp_path, [("a", "INCONCLUSIVE", 0, 0)])
    with pytest.raises(FunnelNotReady):
        funnel.freeze("camp", 3)


def test_jd_prefilter_removed(tmp_path):
    from backend_nautilus.campaign.funnel import FunnelStore
    db, store = _make_store(tmp_path)
    with pytest.raises(TypeError):
        FunnelStore(db, prefilter=lambda *_: True)


def test_jd_unverified_cribado_artifact_is_discarded(tmp_path):
    db, store, funnel = setup_funnel(tmp_path, [("a", "PASS", 2, 0)])
    (tmp_path / "a.json").write_text("tampered")
    funnel.freeze("camp", 3)
    assert funnel.status("camp")["members"] == []


def test_jd_open_after_replay_refused(tmp_path):
    from backend_nautilus.campaign.funnel import FunnelStore, FunnelConflict
    db, store = _make_store(tmp_path)
    _seed_campaign(db, "camp")
    _seed_candidate_at(db, "camp", "a", "MINTED")
    _replay(store, "a", "PASS")
    with pytest.raises(FunnelConflict):
        FunnelStore(db).open_funnel("camp")


def test_jd_activity_comes_from_verified_artifact_not_details(tmp_path):
    db, store, funnel = setup_funnel(tmp_path, [("a", "PASS", 1, 100), ("b", "PASS", 9, 0)], k=1)
    store._conn.execute("UPDATE campaign_gate_results SET details_json=? WHERE candidate_id='a'", ('{"total_trades":999}',))
    funnel.freeze("camp", 5)
    assert [(m['candidate_id'], m['activity_trades']) for m in funnel.status('camp')['members']] == [('b', 9)]


def test_downstream_rejection_invalidates_prior_next_member_replay(tmp_path):
    from backend_nautilus.campaign.funnel import NonDecisive
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0), ('b', 'PASS', 1, 0)])
    funnel.freeze('camp', 1)
    funnel.record_attempt('camp', _driver_replay(store, tmp_path, 'a'), 2)
    old = _replay(store, 'b', 'PASS')
    store._conn.execute("UPDATE campaign_candidates SET state='REPLAY_PASSED' WHERE candidate_id='a'")
    machine.apply_gate_result(store, GateResult(gate_id='wfo', campaign_id='camp', candidate_id='a',
        verdict=Verdict.FAIL, artifact_path=None, artifact_sha256=None, details={}, produced_at_ms=3), ts_ms=3)
    funnel.reconcile('camp', 4)
    assert funnel.next_decisive('camp')['candidate_id'] == 'b'
    assert not [a for a in funnel.status('camp')['attempts'] if a['candidate_id'] == 'b']
    with pytest.raises(NonDecisive):
        funnel.record_attempt('camp', old, 4)
    fresh = _driver_replay(store, tmp_path, 'b')
    funnel.record_attempt('camp', fresh, 5)
    assert funnel.status('camp')['funnel']['winner_candidate_id'] == 'b'
    assert funnel.is_oos_eligible('camp', 'b')


def test_jd_out_of_turn_evidence_cannot_be_reused(tmp_path):
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0), ('b', 'PASS', 1, 0)])
    funnel.freeze('camp', 1)
    old_b = _replay(store, 'b', 'PASS')
    funnel.record_attempt('camp', _replay(store, 'a', 'FAIL'), 2)
    funnel.reconcile('camp', 3)
    assert funnel.next_decisive('camp')['candidate_id'] == 'b'
    from backend_nautilus.campaign.funnel import NonDecisive
    with pytest.raises(NonDecisive):
        funnel.record_attempt('camp', old_b, 3)


def test_jd_rejected_and_operator_discard_unblock_freeze(tmp_path):
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0), ('b', None, 0, 0), ('c', None, 0, 0)])
    store._conn.execute("UPDATE campaign_candidates SET state='CANDIDATE_REJECTED' WHERE candidate_id='b'")
    funnel.discard('camp', 'c', 'depth preflight', 2)
    funnel.freeze('camp', 3)
    assert [m['candidate_id'] for m in funnel.status('camp')['members']] == ['a']
    assert {d['candidate_id'] for d in funnel.status('camp')['discards']} == {'b', 'c'}


def test_jd_rejected_frozen_member_is_skipped(tmp_path):
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0), ('b', 'PASS', 1, 0)])
    funnel.freeze('camp', 1)
    store._conn.execute("UPDATE campaign_candidates SET state='CANDIDATE_REJECTED' WHERE candidate_id='a'")
    funnel.reconcile('camp', 2)
    assert funnel.status('camp')['attempts'][0]['verdict'] == 'SKIPPED'
    assert funnel.next_decisive('camp')['candidate_id'] == 'b'


def test_jd_replay_between_open_and_freeze_is_not_fresh(tmp_path):
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0)])
    old = _replay(store, 'a', 'PASS')
    funnel.reconcile('camp', 2)
    assert funnel.status('camp')['funnel']['status'] == 'FROZEN'
    from backend_nautilus.campaign.funnel import NonDecisive
    with pytest.raises(NonDecisive):
        funnel.record_attempt('camp', old, 3)


def test_jd_reservation_prevents_open(tmp_path):
    from backend_nautilus.campaign.funnel import FunnelStore, FunnelConflict
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp')
    _seed_candidate_at(db, 'camp', 'a', 'MINTED')
    digest = store.get_candidate_full('a')['yaml_sha256']
    store.reveal_oos_window(campaign_id='camp', candidate_id='a', yaml_sha256=digest, ts_ms=1)
    with pytest.raises(FunnelConflict):
        FunnelStore(db).open_funnel('camp')


def test_jd_round2_unmarked_replay_is_not_decisive(tmp_path):
    from backend_nautilus.campaign.funnel import NonDecisive
    db, store, funnel = setup_funnel(tmp_path, [("a", "PASS", 2, 0)])
    funnel.freeze("camp", 1)
    gid = _replay(store, "a", "PASS", marked=False)
    with pytest.raises(NonDecisive):
        funnel.record_attempt("camp", gid, 2)
    funnel.reconcile("camp", 3)
    assert funnel.status("camp")["funnel"]["status"] == "FROZEN"


def test_jd_round2_skip_closes_previous_turn(tmp_path):
    db, store, funnel = setup_funnel(tmp_path, [("a", "PASS", 2, 0), ("b", "PASS", 1, 0)])
    funnel.freeze("camp", 1)
    old = _replay(store, "b", "PASS")
    store._conn.execute("UPDATE campaign_candidates SET state='CANDIDATE_REJECTED' WHERE candidate_id='a'")
    funnel.reconcile("camp", 3)
    state = funnel.status("camp")
    assert state["attempts"][0]["replay_gate_result_id"] == old
    assert funnel.next_decisive("camp")["candidate_id"] == "b"


@pytest.mark.parametrize("verdict", ["INCONCLUSIVE", "PASS", None])
def test_jd_round2_terminal_excluded_before_ranking(tmp_path, verdict):
    db, store, funnel = setup_funnel(tmp_path, [("a", verdict, 9, 0), ("b", "PASS", 1, 0)], k=1)
    store._conn.execute("UPDATE campaign_candidates SET state='CANDIDATE_REJECTED' WHERE candidate_id='a'")
    funnel.reconcile("camp", 3)
    state = funnel.status("camp")
    assert [m["candidate_id"] for m in state["members"]] == ["b"]
    assert any(d["candidate_id"] == "a" and "terminal" in d["reason"] for d in state["discards"])
