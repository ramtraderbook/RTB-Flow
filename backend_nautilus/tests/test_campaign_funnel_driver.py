import sqlite3
from dataclasses import replace

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs, StageRunBusy
from backend_nautilus.campaign.funnel import FunnelStore
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _IS_FROM, _IS_TO, _NOW_MS, _OOS_FROM, _OOS_TO,
    _count_rows, _make_driver, _make_store, _run, _seed_campaign,
    _seed_candidate_at, _seed_dual_replay_proof, _seed_dual_wfo_proof, _write_metrics, _write_replay_companions,
)


def _driver(store, tmp_path, candidate):
    jobs = _FakeJobManager([])
    return _make_driver(store, tmp_path, job_manager=jobs, candidate_id=candidate), jobs


def _advance(driver, tmp_path, candidate, stage, result_class, trades=1):
    path = tmp_path / (candidate + stage + result_class)
    dates = (_OOS_FROM, _OOS_TO) if stage == 'oos' else (_IS_FROM, _IS_TO)
    _write_metrics(path, {'date_from': dates[0], 'date_to': dates[1],
                          'result_class': result_class, 'total_trades': trades,
                          **({'exit_model': 'native_bracket'} if stage == 'replay' else {})})
    if stage == 'replay':
        _write_replay_companions(path)
        legacy = tmp_path / (candidate + stage + 'legacy')
        def produce():
            _write_metrics(legacy, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                                    'result_class': result_class, 'total_trades': trades,
                                    'exit_model': 'bar_close_heuristic'})
            _write_replay_companions(legacy)
            return str(legacy), 'done', None
        driver._jobs._plan.append(produce)
    return _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(**{stage + '_results_dir': str(path)})))


def _fresh_replay(driver, tmp_path, candidate, result_class):
    def produce(model):
        def output():
            path = tmp_path / (candidate + 'fresh' + result_class + model)
            _write_metrics(path, {'date_from': _IS_FROM, 'date_to': _IS_TO,
                                  'result_class': result_class, 'total_trades': 1,
                                  'validation_status': 'WARNING' if result_class == 'BLOCKED' else 'OK',
                                  'execution_mode': 'nautilus_trade_fill', 'exit_model': model})
            _write_replay_companions(path)
            return str(path), 'done', None
        return output
    before = len(driver._jobs.spawn_calls)
    driver._jobs._plan.extend([produce('native_bracket'), produce('bar_close_heuristic')])
    result = _run(driver.advance(now_ms=_NOW_MS))
    assert len(driver._jobs.spawn_calls) == before + 2
    return result


def _setup(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    for candidate in ('a', 'b', 'c', 'd'):
        _seed_candidate_at(db, 'camp1', candidate, 'MINTED')
    funnel = FunnelStore(db)
    funnel.open_funnel('camp1', 2)
    return db, store, funnel


def _screen_all(tmp_path, store, funnel):
    for candidate, trades in [('a', 9), ('b', 5), ('c', 2), ('d', 0)]:
        driver, _ = _driver(store, tmp_path, candidate)
        result = _advance(driver, tmp_path, candidate, 'cribado', 'SCREENING', trades)
        assert result.verdict == (Verdict.FAIL if candidate == 'd' else Verdict.PASS)
        assert funnel.status('camp1')['funnel']['status'] == ('FROZEN' if candidate == 'd' else 'OPEN')
    assert [(m['candidate_id'], m['activity_trades']) for m in funnel.status('camp1')['members']] == [('a', 9), ('b', 5)]


def _busy(driver, reason, db):
    before = _count_rows(db, 'campaign_gate_results')
    with pytest.raises(StageRunBusy) as exc:
        _run(driver.advance(now_ms=_NOW_MS))
    assert exc.value.reason == reason
    assert _count_rows(db, 'campaign_gate_results') == before
    assert not driver._jobs.spawn_calls


def _state(db, candidate, state):
    with sqlite3.connect(db) as conn:
        conn.execute('UPDATE campaign_candidates SET state=? WHERE candidate_id=?', (state, candidate))


def test_funnel_refuses_caller_replay_without_side_effects(tmp_path):
    db, store, funnel = _setup(tmp_path)
    _screen_all(tmp_path, store, funnel)
    driver, jobs = _driver(store, tmp_path, 'a')
    before = _count_rows(db, 'campaign_gate_results')
    runs_before = driver._stage_runs.list_runs('a')
    with pytest.raises(StageRunBusy) as exc:
        _advance(driver, tmp_path, 'a', 'replay', 'VALIDATED')
    assert exc.value.reason == 'funnel_requires_fresh_replay'
    assert _count_rows(db, 'campaign_gate_results') == before
    assert funnel.status('camp1')['attempts'] == []
    assert not jobs.spawn_calls
    assert driver._stage_runs.list_runs('a') == runs_before


@pytest.mark.parametrize('mode', [None, 'compat_fixed_slippage', 'nautilus_l2_fill'])
def test_funnel_fresh_replay_requires_native_mode(tmp_path, mode):
    db, store, funnel = _setup(tmp_path)
    _screen_all(tmp_path, store, funnel)
    driver, jobs = _driver(store, tmp_path, 'a')
    path = tmp_path / 'spawned'
    def produce():
        payload = {'date_from': _IS_FROM, 'date_to': _IS_TO, 'result_class': 'VALIDATED', 'total_trades': 1}
        if mode is not None:
            payload['execution_mode'] = mode
        _write_metrics(path, payload)
        return str(path), 'done', None
    jobs._plan.extend([produce, produce])
    result = _run(driver.advance(now_ms=_NOW_MS))
    assert result.verdict == Verdict.ENGINE_ERROR
    assert len(jobs.spawn_calls) == 2
    assert funnel.status('camp1')['attempts'] == []
    assert funnel.status('camp1')['funnel']['winner_candidate_id'] is None


def test_funnel_sequence_and_oos(tmp_path):
    db, store, funnel = _setup(tmp_path)
    a, _ = _driver(store, tmp_path, 'a')
    assert _advance(a, tmp_path, 'a', 'cribado', 'SCREENING', 9).verdict == Verdict.PASS
    _busy(a, 'funnel_not_frozen', db)
    for candidate, trades in [('b', 5), ('c', 2), ('d', 0)]:
        driver, _ = _driver(store, tmp_path, candidate)
        _advance(driver, tmp_path, candidate, 'cribado', 'SCREENING', trades)
    assert [(m['candidate_id'], m['activity_trades']) for m in funnel.status('camp1')['members']] == [('a', 9), ('b', 5)]
    b, _ = _driver(store, tmp_path, 'b')
    c, _ = _driver(store, tmp_path, 'c')
    _busy(c, 'not_shortlisted', db)
    _busy(b, 'funnel_out_of_order', db)
    assert _fresh_replay(a, tmp_path, 'a', 'BLOCKED').verdict == Verdict.FAIL
    assert funnel.next_decisive('camp1')['candidate_id'] == 'b'
    assert _fresh_replay(b, tmp_path, 'b', 'VALIDATED').verdict == Verdict.PASS
    assert funnel.status('camp1')['funnel']['winner_candidate_id'] == 'b'
    _state(db, 'c', 'LATENCY_PASSED')
    before = _count_rows(db, 'campaign_oos_looks')
    # A nonwinner cannot obtain dual PASS proof; that guard denies first.
    _busy(c, 'dual_replay_required', db)
    assert _count_rows(db, 'campaign_oos_looks') == before
    _seed_dual_wfo_proof(store, tmp_path, candidate_id='b')
    _state(db, 'b', 'LATENCY_PASSED')
    assert _advance(b, tmp_path, 'b', 'oos', 'VALIDATED').verdict == Verdict.PASS
    assert _count_rows(db, 'campaign_oos_looks') == before + 1


def test_all_fail_closes_funnel(tmp_path):
    db, store, funnel = _setup(tmp_path)
    _screen_all(tmp_path, store, funnel)
    for candidate in ('a', 'b'):
        driver, _ = _driver(store, tmp_path, candidate)
        assert _fresh_replay(driver, tmp_path, candidate, 'BLOCKED').verdict == Verdict.FAIL
    assert funnel.status('camp1')['funnel']['status'] == 'NONE_PASS'
    c, _ = _driver(store, tmp_path, 'c')
    _busy(c, 'funnel_closed', db)


def test_inconclusive_is_retryable(tmp_path, monkeypatch):
    db, store, funnel = _setup(tmp_path)
    _screen_all(tmp_path, store, funnel)
    a, _ = _driver(store, tmp_path, 'a')
    original = a._evaluate_stage
    async def inconclusive(*args):
        return replace(await original(*args), verdict=Verdict.INCONCLUSIVE)
    monkeypatch.setattr(a, '_evaluate_stage', inconclusive)
    assert _fresh_replay(a, tmp_path, 'a', 'VALIDATED').verdict == Verdict.INCONCLUSIVE
    assert funnel.status('camp1')['attempts'] == []
    assert funnel.next_decisive('camp1')['candidate_id'] == 'a'


def test_reconcile_after_cribado_crash(tmp_path, monkeypatch):
    db, store, funnel = _setup(tmp_path)
    for candidate, trades in [('a', 9), ('b', 5), ('c', 2)]:
        driver, _ = _driver(store, tmp_path, candidate)
        _advance(driver, tmp_path, candidate, 'cribado', 'SCREENING', trades)
    driver, _ = _driver(store, tmp_path, 'd')
    with monkeypatch.context() as patch:
        patch.setattr(FunnelStore, 'freeze', lambda *args: (_ for _ in ()).throw(RuntimeError('crash')))
        with pytest.raises(RuntimeError, match='crash'):
            _advance(driver, tmp_path, 'd', 'cribado', 'SCREENING', 0)
    assert funnel.status('camp1')['funnel']['status'] == 'OPEN'
    b, _ = _driver(store, tmp_path, 'b')
    _busy(b, 'funnel_out_of_order', db)
    assert funnel.status('camp1')['funnel']['status'] == 'FROZEN'


def test_reconcile_after_winning_replay_crash(tmp_path, monkeypatch):
    db, store, funnel = _setup(tmp_path)
    _screen_all(tmp_path, store, funnel)
    a, _ = _driver(store, tmp_path, 'a')
    with monkeypatch.context() as patch:
        patch.setattr(FunnelStore, 'record_attempt', lambda *args: (_ for _ in ()).throw(RuntimeError('crash')))
        with pytest.raises(RuntimeError, match='crash'):
            _fresh_replay(a, tmp_path, 'a', 'VALIDATED')
    assert funnel.status('camp1')['attempts'] == []
    _seed_dual_wfo_proof(store, tmp_path, candidate_id='a')
    _state(db, 'a', 'LATENCY_PASSED')
    assert _advance(a, tmp_path, 'a', 'oos', 'VALIDATED').verdict == Verdict.PASS
    assert funnel.status('camp1')['funnel']['winner_candidate_id'] == 'a'
    assert _count_rows(db, 'campaign_oos_looks') == 1


def test_concurrent_reconcile(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    db, store, funnel = _setup(tmp_path)
    _screen_all(tmp_path, store, funnel)
    driver, _ = _driver(store, tmp_path, 'a')
    with monkeypatch.context() as patch:
        patch.setattr(FunnelStore, 'record_attempt', lambda *args: (_ for _ in ()).throw(RuntimeError('crash')))
        with pytest.raises(RuntimeError, match='crash'):
            _fresh_replay(driver, tmp_path, 'a', 'VALIDATED')
    other = FunnelStore(db)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda f: f.reconcile('camp1', 2), [funnel, other]))
    before = funnel.status('camp1')
    assert before['funnel']['winner_candidate_id'] == 'a'
    assert len(before['attempts']) == 1
    funnel.reconcile('camp1', 3)
    assert funnel.status('camp1') == before


def test_multi_candidate_requires_funnel_before_replay(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'a', 'MINTED')
    _seed_candidate_at(db, 'camp1', 'b', 'IDEA')
    a, jobs = _driver(store, tmp_path, 'a')
    assert _advance(a, tmp_path, 'a', 'cribado', 'SCREENING').verdict == Verdict.PASS
    before = _count_rows(db, 'campaign_gate_results')
    runs = a._stage_runs.list_runs('a')
    with pytest.raises(StageRunBusy, match='funnel_required'):
        _advance(a, tmp_path, 'a', 'replay', 'VALIDATED')
    assert _count_rows(db, 'campaign_gate_results') == before
    assert a._stage_runs.list_runs('a') == runs
    assert not jobs.spawn_calls
    FunnelStore(db).open_funnel('camp1', 2)


def test_replay_persists_decisive_admission_marker(tmp_path):
    db, store, funnel = _setup(tmp_path)
    _screen_all(tmp_path, store, funnel)
    member = funnel.next_decisive('camp1')
    boundary = funnel._boundary(store._conn, 'camp1', member['position'])
    driver, _ = _driver(store, tmp_path, 'a')
    result = _fresh_replay(driver, tmp_path, 'a', 'VALIDATED')
    assert result.details['funnel_decisive'] == {
        'position': member['position'], 'frozen_after_gate_id': boundary}


@pytest.mark.parametrize('stage,supplied', [('replay', False), ('replay', True), ('oos', False), ('oos', True)])
def test_open_rejected_during_claimed_stage(tmp_path, monkeypatch, stage, supplied):
    from backend_nautilus.campaign.funnel import FunnelConflict
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'a', 'MINTED')
    driver, jobs = _driver(store, tmp_path, 'a')
    _advance(driver, tmp_path, 'a', 'cribado', 'SCREENING')
    if stage == 'oos':
        _seed_dual_replay_proof(store, tmp_path, candidate_id='a')
        _seed_dual_wfo_proof(store, tmp_path, candidate_id='a')
        _state(db, 'a', 'LATENCY_PASSED')
    funnel = FunnelStore(db)
    original = driver._stage_runs.claim
    before = _count_rows(db, 'campaign_gate_results')
    def claim(*args, **kwargs):
        result = original(*args, **kwargs)
        with pytest.raises(FunnelConflict, match='^stage in flight$'):
            funnel.open_funnel('camp1')
        assert funnel.status('camp1')['funnel'] is None
        raise RuntimeError('stop after claim')
    monkeypatch.setattr(driver._stage_runs, 'claim', claim)
    inputs = StageInputs(**{stage + '_results_dir': str(tmp_path)}) if supplied else StageInputs()
    with pytest.raises(RuntimeError, match='stop after claim'):
        _run(driver.advance(now_ms=_NOW_MS, stage_inputs=inputs))
    assert _count_rows(db, 'campaign_gate_results') == before
    assert not jobs.spawn_calls


# A nonwinner cannot obtain dual PASS proof; that guard denies before claiming OOS.
@pytest.mark.parametrize('stage,supplied,reason', [('replay', False, 'funnel_not_frozen'), ('replay', True, 'funnel_requires_fresh_replay'), ('oos', False, 'dual_replay_required'), ('oos', True, 'dual_replay_required')])
def test_funnel_opened_before_claim_rechecks_admission(tmp_path, monkeypatch, stage, supplied, reason):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'a', 'MINTED')
    driver, jobs = _driver(store, tmp_path, 'a')
    _advance(driver, tmp_path, 'a', 'cribado', 'SCREENING')
    if stage == 'oos':
        _state(db, 'a', 'LATENCY_PASSED')
    funnel = FunnelStore(db)
    original = driver._stage_runs.claim
    before = _count_rows(db, 'campaign_gate_results')
    oos_runs_before = sum(run['stage'] == 'oos' for run in driver._stage_runs.list_runs('a'))
    def claim(*args, **kwargs):
        funnel.open_funnel('camp1')
        if stage == 'replay' and not supplied:
            _seed_candidate_at(db, 'camp1', 'b', 'MINTED')
        return original(*args, **kwargs)
    monkeypatch.setattr(driver._stage_runs, 'claim', claim)
    inputs = StageInputs(**{stage + '_results_dir': str(tmp_path)}) if supplied else StageInputs()
    with pytest.raises(StageRunBusy) as exc:
        _run(driver.advance(now_ms=_NOW_MS, stage_inputs=inputs))
    assert exc.value.reason == reason
    assert _count_rows(db, 'campaign_gate_results') == before
    assert not jobs.spawn_calls
    if stage == 'oos':
        assert sum(run['stage'] == 'oos' for run in driver._stage_runs.list_runs('a')) == oos_runs_before
    else:
        assert driver._stage_runs.list_runs('a')[-1]['status'] == 'RELEASED'


@pytest.mark.parametrize('reserved,last', [(False, False), (True, False), (False, True)])
def test_downstream_rejection_reconciles_winner(tmp_path, reserved, last):
    from backend_nautilus.campaign import machine
    from backend_nautilus.campaign.contracts import GateResult
    db, store, funnel = _setup(tmp_path)
    _screen_all(tmp_path, store, funnel)
    a, _ = _driver(store, tmp_path, 'a')
    assert _fresh_replay(a, tmp_path, 'a', 'VALIDATED').verdict == Verdict.PASS
    if reserved:
        digest = store.get_candidate_full('a')['yaml_sha256']
        store.reveal_oos_window(campaign_id='camp1', candidate_id='a', yaml_sha256=digest, ts_ms=_NOW_MS)
    if last:
        # The other finalist has already been terminally rejected.
        _state(db, 'b', 'CANDIDATE_REJECTED')
    machine.apply_gate_result(store, GateResult(gate_id='wfo', campaign_id='camp1', candidate_id='a',
        verdict=Verdict.FAIL, artifact_path=None, artifact_sha256=None, details={}, produced_at_ms=_NOW_MS), ts_ms=_NOW_MS)
    assert not funnel.is_oos_eligible('camp1', 'a')
    b, _ = _driver(store, tmp_path, 'b')
    if reserved:
        _busy(b, 'funnel_closed', db)
        assert funnel.status('camp1')['funnel']['winner_candidate_id'] == 'a'
    elif last:
        funnel.reconcile('camp1', _NOW_MS)
        assert funnel.status('camp1')['funnel']['status'] == 'NONE_PASS'
    else:
        assert _fresh_replay(b, tmp_path, 'b', 'VALIDATED').verdict == Verdict.PASS
        assert funnel.is_oos_eligible('camp1', 'b')
    if not reserved:
        attempts = funnel.status('camp1')['attempts']
        assert [(r['candidate_id'], r['verdict']) for r in attempts if r['candidate_id'] == 'a'] == [('a', 'PASS'), ('a', 'REJECTED_DOWNSTREAM')]


def test_no_funnel_preserves_single_candidate(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'a', 'MINTED')
    a, _ = _driver(store, tmp_path, 'a')
    assert _advance(a, tmp_path, 'a', 'cribado', 'SCREENING').verdict == Verdict.PASS
    assert _advance(a, tmp_path, 'a', 'replay', 'VALIDATED').verdict == Verdict.PASS
