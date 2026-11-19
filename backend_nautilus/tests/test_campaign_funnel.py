import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend_nautilus.campaign import machine
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.tests.test_campaign_driver import _make_store, _seed_campaign, _seed_candidate_at


def setup_funnel(tmp_path, entries, k=2, prefilter=None):
    from backend_nautilus.campaign.funnel import FunnelStore
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp')
    for name, verdict, trades, pnl in entries:
        _seed_candidate_at(db, 'camp', name, 'MINTED')
        if verdict:
            machine.apply_gate_result(store, GateResult(gate_id='cribado', campaign_id='camp',
                candidate_id=name, verdict=Verdict(verdict), artifact_path=None,
                artifact_sha256='hash-'+name, details={'total_trades': trades, 'pnl': pnl},
                produced_at_ms=1), ts_ms=1)
    funnel = FunnelStore(db, prefilter=prefilter)
    funnel.open_funnel('camp', k)
    return db, store, funnel


def test_order_freeze_prefilter_and_idempotence(tmp_path):
    entries = [('b', 'PASS', 8, 0), ('a', 'PASS', 8, 0), ('c', 'PASS', 2, 100000), ('d', 'PASS', 9, 0)]
    db, store, funnel = setup_funnel(tmp_path, entries, prefilter=lambda candidate, details: candidate != 'd')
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
    funnel.freeze('camp', 3)
    assert funnel.status('camp')['funnel']['status'] == 'NONE_PASS'
    assert funnel.next_decisive('camp') is None


def test_attempts_and_oos(tmp_path):
    from backend_nautilus.campaign.funnel import NonDecisive, OutOfOrderAttempt
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0), ('b', 'PASS', 1, 0)])
    assert funnel.is_oos_eligible('absent', 'a')
    assert not funnel.is_oos_eligible('camp', 'a')
    funnel.freeze('camp', 1)
    with pytest.raises(OutOfOrderAttempt):
        funnel.record_attempt('camp', 'b', 1, 'PASS', 'hash', 2)
    for verdict in ('INCONCLUSIVE', 'ENGINE_ERROR'):
        with pytest.raises(NonDecisive):
            funnel.record_attempt('camp', 'a', 1, verdict, 'hash', 2)
    assert funnel.status('camp')['attempts'] == []
    assert funnel.next_decisive('camp')['candidate_id'] == 'a'
    funnel.record_attempt('camp', 'a', 1, 'FAIL', 'hash', 2)
    assert funnel.next_decisive('camp')['candidate_id'] == 'b'
    funnel.record_attempt('camp', 'b', 2, 'PASS', 'hash', 3)
    assert funnel.status('camp')['funnel']['status'] == 'WINNER'
    assert not funnel.is_oos_eligible('camp', 'a')
    assert funnel.is_oos_eligible('camp', 'b')
    with pytest.raises(OutOfOrderAttempt):
        funnel.record_attempt('camp', 'b', 2, 'PASS', 'hash', 4)


def test_all_fail_and_concurrent_freeze(tmp_path):
    from backend_nautilus.campaign.funnel import FunnelStore
    db, store, funnel = setup_funnel(tmp_path, [('a', 'PASS', 2, 0), ('b', 'PASS', 1, 0)])
    second = FunnelStore(db)
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(lambda f: f.freeze('camp', 1), (funnel, second)))
    assert funnel.status('camp')['members'] == second.status('camp')['members']
    funnel.record_attempt('camp', 'a', 1, 'FAIL', 'hash', 2)
    funnel.record_attempt('camp', 'b', 2, 'FAIL', 'hash', 3)
    assert funnel.status('camp')['funnel']['status'] == 'NONE_PASS'
    assert funnel.next_decisive('camp') is None
