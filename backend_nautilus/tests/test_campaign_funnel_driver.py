import sqlite3
from dataclasses import replace

import pytest

from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import StageInputs, StageRunBusy
from backend_nautilus.campaign.funnel import FunnelStore
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _IS_FROM, _IS_TO, _NOW_MS, _OOS_FROM, _OOS_TO,
    _count_rows, _make_driver, _make_store, _run, _seed_campaign,
    _seed_candidate_at, _write_metrics,
)


def _driver(store, tmp_path, candidate):
    jobs = _FakeJobManager([])
    return _make_driver(store, tmp_path, job_manager=jobs, candidate_id=candidate), jobs


def _advance(driver, tmp_path, candidate, stage, result_class, trades=1):
    path = tmp_path / (candidate + stage + result_class)
    dates = (_OOS_FROM, _OOS_TO) if stage == 'oos' else (_IS_FROM, _IS_TO)
    _write_metrics(path, {'date_from': dates[0], 'date_to': dates[1],
                          'result_class': result_class, 'total_trades': trades})
    return _run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(**{stage + '_results_dir': str(path)})))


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
    assert _advance(a, tmp_path, 'a', 'replay', 'BLOCKED').verdict == Verdict.FAIL
    assert funnel.next_decisive('camp1')['candidate_id'] == 'b'
    assert _advance(b, tmp_path, 'b', 'replay', 'VALIDATED').verdict == Verdict.PASS
    assert funnel.status('camp1')['funnel']['winner_candidate_id'] == 'b'
    _state(db, 'c', 'LATENCY_PASSED')
    before = _count_rows(db, 'campaign_oos_looks')
    _busy(c, 'funnel_not_winner', db)
    assert _count_rows(db, 'campaign_oos_looks') == before
    _state(db, 'b', 'LATENCY_PASSED')
    assert _advance(b, tmp_path, 'b', 'oos', 'VALIDATED').verdict == Verdict.PASS
    assert _count_rows(db, 'campaign_oos_looks') == before + 1


def test_all_fail_closes_funnel(tmp_path):
    db, store, funnel = _setup(tmp_path)
    _screen_all(tmp_path, store, funnel)
    for candidate in ('a', 'b'):
        driver, _ = _driver(store, tmp_path, candidate)
        assert _advance(driver, tmp_path, candidate, 'replay', 'BLOCKED').verdict == Verdict.FAIL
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
    assert _advance(a, tmp_path, 'a', 'replay', 'VALIDATED').verdict == Verdict.INCONCLUSIVE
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
            _advance(a, tmp_path, 'a', 'replay', 'VALIDATED')
    assert funnel.status('camp1')['attempts'] == []
    _state(db, 'a', 'LATENCY_PASSED')
    assert _advance(a, tmp_path, 'a', 'oos', 'VALIDATED').verdict == Verdict.PASS
    assert funnel.status('camp1')['funnel']['winner_candidate_id'] == 'a'
    assert _count_rows(db, 'campaign_oos_looks') == 1


def test_concurrent_reconcile(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    db, store, funnel = _setup(tmp_path)
    _screen_all(tmp_path, store, funnel)
    store.record_gate_evidence_only(campaign_id='camp1', candidate_id='a', gate_id='replay',
        verdict='PASS', artifact_path=None, artifact_sha256='hash', details_json='{}', produced_at_ms=1)
    other = FunnelStore(db)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda f: f.reconcile('camp1', 2), [funnel, other]))
    before = funnel.status('camp1')
    assert before['funnel']['winner_candidate_id'] == 'a'
    assert len(before['attempts']) == 1
    funnel.reconcile('camp1', 3)
    assert funnel.status('camp1') == before


def test_no_funnel_preserves_single_candidate(tmp_path):
    db, store = _make_store(tmp_path)
    _seed_campaign(db, 'camp1')
    _seed_candidate_at(db, 'camp1', 'a', 'MINTED')
    a, _ = _driver(store, tmp_path, 'a')
    assert _advance(a, tmp_path, 'a', 'cribado', 'SCREENING').verdict == Verdict.PASS
    assert _advance(a, tmp_path, 'a', 'replay', 'VALIDATED').verdict == Verdict.PASS
