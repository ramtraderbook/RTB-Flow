import asyncio
import hashlib
import json
import sys

import pytest

from backend_nautilus.analysis.wfo.purged_folds import generate_folds
from backend_nautilus.campaign.authoring import StrategyBrief, create_campaign
from backend_nautilus.campaign.driver import StageInputs
from backend_nautilus.campaign.errors import CampaignError
from backend_nautilus.campaign.stage_runs import verified_dual_wfo
from backend_nautilus.campaign.wfo_tf_policy import resolve_wfo_policy
from backend_nautilus.tests.test_campaign_driver import (
    _FakeJobManager, _MINTED_HASH, _NOW_MS, _make_driver, _make_store,
    _seed_campaign, _seed_dual_replay_proof,
)
from scripts import run_campaign

BASE = dict(symbol='BTCUSDT', timeframe='15m', directions='long', reference_capital=1234,
            sizing={}, execution={}, is_from='2026-01-01', is_to='2026-06-30',
            oos_from='2026-07-01', oos_to='2026-07-15', parameters={}, logic='verification')


def policy():
    return resolve_wfo_policy('15m', is_from=BASE['is_from'], is_to=BASE['is_to'],
                              coverage_from='2026-01-11', coverage_to='2026-06-07')


def test_wfo_rejects_nonexistent_timeframe():
    with pytest.raises(ValueError, match='timeframe'):
        resolve_wfo_policy('7m', usable_is_days=120)


def test_wfo_recommend_db_does_not_create_sqlite_sidecars(tmp_path, monkeypatch):
    db, store = _make_store(tmp_path)
    store.close()
    _seed_campaign(db, 'camp1')
    assert sorted(p.name for p in tmp_path.iterdir()) == ['campaign.db']
    before = hashlib.sha256((tmp_path / 'campaign.db').read_bytes()).digest()
    monkeypatch.setattr(run_campaign, 'recommend_wfo', lambda brief: policy())
    monkeypatch.setattr(sys, 'argv', ['run_campaign.py', 'recommend-wfo', '--db', db,
                                     '--campaign-id', 'camp1'])
    assert run_campaign.main() == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ['campaign.db']
    assert hashlib.sha256((tmp_path / 'campaign.db').read_bytes()).digest() == before


@pytest.mark.parametrize('field,value', [('purge', True), ('embargo', 1.0)])
def test_creation_refuses_noninteger_wfo_geometry(tmp_path, field, value):
    _, store = _make_store(tmp_path)
    p = policy()
    with pytest.raises(ValueError, match='WFO policy'):
        create_campaign(store, StrategyBrief(**BASE, wfo_policy={**p, field: value}),
                        campaign_id='camp1', candidate_id='cand1', ts_ms=1,
                        wfo_recommendation=p)
    assert store.get_campaign_full('camp1') is None


@pytest.mark.parametrize('edit', ['remove', 'insert', 'version', 'artifact_geometry', 'type_alias'])
def test_first_dispatch_cannot_rebind_frozen_wfo_policy(tmp_path, edit):
    _, store = _make_store(tmp_path)
    rec = policy()
    p = None if edit == 'insert' else rec
    create_campaign(store, StrategyBrief(**BASE, wfo_policy=p), campaign_id='camp1',
                    candidate_id='cand1', ts_ms=1, **({'wfo_recommendation': p} if p else {}))
    store._conn.execute('UPDATE campaign_candidates SET state=?, yaml_sha256=? WHERE candidate_id=?',
                        ('CRIBADO_PASSED', _MINTED_HASH, 'cand1'))
    _seed_dual_replay_proof(store, tmp_path)
    brief = json.loads(store.get_campaign_full('camp1')['brief_json'])
    if edit == 'remove':
        del brief['wfo_policy']
    elif edit == 'insert':
        brief['wfo_policy'] = rec
    elif edit == 'version':
        brief['wfo_policy']['version'] = 'unregistered-test-version'
    elif edit == 'type_alias':
        brief['wfo_policy']['purge'] = True
    store._conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?',
                        (json.dumps(brief), 'camp1'))

    def output(model):
        def write():
            path = tmp_path / (model + '.json')
            start, end = ((rec['usable_from'], rec['usable_to']) if 'wfo_policy' in brief
                          else (BASE['is_from'], BASE['is_to']))
            folds = generate_folds(start, end, k_folds=3, is_days=10, oos_days=5,
                                   purge_days=1, embargo_days=1)
            path.write_text(json.dumps({
                'run': {'strategy': 'momentum_long', 'date_from': start, 'date_to': end}, 'verdict': 'PASS',
                'strategy_yaml_sha256': _MINTED_HASH, 'folds': [{
                    'is_window': [f.is_from, f.is_to], 'oos_window': [f.oos_from, f.oos_to],
                    'is_metrics': {'exit_model': model}, 'oos_metrics': {'exit_model': model},
                } for f in folds],  # Matching bounds but NOT the pinned folds.
            }), encoding='utf-8')
            return str(path), 'done', None
        return write

    jobs = _FakeJobManager([output('native_bracket'), output('bar_close_heuristic')])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    try:
        result = asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(), poll_interval_s=0))
    except (CampaignError, ValueError):
        assert not verified_dual_wfo(store, 'camp1', 'cand1')
        return
    if edit in ('remove', 'insert', 'version', 'type_alias'):
        assert not jobs.spawn_calls, 'edited brief reached WFO dispatch'
    assert result.verdict.value != 'PASS'
    assert not verified_dual_wfo(store, 'camp1', 'cand1')


def test_interrupted_wfo_cannot_recover_after_brief_edit(tmp_path):
    from types import SimpleNamespace
    from unittest.mock import patch
    from backend_nautilus.campaign import driver as dm
    from backend_nautilus.campaign.process_identity import ProcessIdentity
    from backend_nautilus.campaign.stage_runs import StageRunStore
    from scripts.run_wfo_nautilus import _parse_args

    class Probe:
        dead = False
        calls = 0
        def current_identity(self):
            return 10, ProcessIdentity(True, 1.0)
        def identity(self, pid):
            if pid == 11 and not self.dead:
                self.calls += 1
                alive = self.calls in (1, 3)
            else:
                alive = not self.dead and pid == 10
            return ProcessIdentity(alive, 1.0 if alive else None)

    db, store = _make_store(tmp_path)
    rec = policy()
    create_campaign(store, StrategyBrief(**BASE, wfo_policy=rec), campaign_id='camp1',
                    candidate_id='cand1', ts_ms=1, wfo_recommendation=rec)
    store._conn.execute('UPDATE campaign_candidates SET state=?, yaml_sha256=? WHERE candidate_id=?',
                        ('CRIBADO_PASSED', _MINTED_HASH, 'cand1'))
    _seed_dual_replay_proof(store, tmp_path)

    class Jobs(_FakeJobManager):
        async def spawn(self, **kw):
            run = _parse_args(kw['cmd_args'])
            model = 'bar_close_heuristic' if run.legacy_bar_exits else 'native_bracket'
            folds = generate_folds(run.date_from, run.date_to, k_folds=run.k_folds,
                                   is_days=run.is_days, oos_days=run.oos_days,
                                   purge_days=run.purge_days, embargo_days=run.embargo_days)
            path = tmp_path / (model + '.json')
            path.write_text(json.dumps({'run': {'strategy': run.strategy, 'date_from': run.date_from, 'date_to': run.date_to},
                'verdict': 'PASS', 'strategy_yaml_sha256': _MINTED_HASH, 'folds': [
                    {'is_window': [f.is_from, f.is_to], 'oos_window': [f.oos_from, f.oos_to],
                     'is_metrics': {'exit_model': model}, 'oos_metrics': {'exit_model': model}} for f in folds]}), encoding='utf-8')
            self._plan.append(lambda: (str(path), 'done', None))
            job = await super().spawn(**kw)
            job.proc = SimpleNamespace(pid=11)
            return job

    jobs = Jobs([])
    driver = _make_driver(store, tmp_path, job_manager=jobs)
    probe = Probe()
    runs = StageRunStore(db, lambda: 100, probe)
    driver._stage_runs = runs
    args = dict(now_ms=_NOW_MS, stage_inputs=StageInputs(wfo_workers=2), poll_interval_s=0)
    with patch.object(dm, 'apply_gate_result', side_effect=asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(driver.advance(**args))
    assert any(row['output_ref'] for row in runs.list_runs() if row['stage'] == 'wfo')
    brief = json.loads(store.get_campaign_full('camp1')['brief_json'])
    brief['wfo_policy']['n_folds'] = 4
    store._conn.execute('UPDATE campaigns SET brief_json=? WHERE campaign_id=?', (json.dumps(brief), 'camp1'))
    probe.dead = True
    before = len(jobs.spawn_calls)
    with pytest.raises((CampaignError, ValueError)):
        asyncio.run(driver.resume(**args))
    assert len(jobs.spawn_calls) == before
    assert not verified_dual_wfo(store, 'camp1', 'cand1')


def test_public_create_cannot_seal_unrecognized_policy(tmp_path):
    _, store = _make_store(tmp_path)
    brief = StrategyBrief(**BASE, wfo_policy={**policy(), 'version': 'unknown'})
    with pytest.raises((ValueError, CampaignError)):
        store.create_campaign(
            campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol=brief.symbol, brief_json=brief.to_json(),
            is_from=brief.is_from, is_to=brief.is_to,
            oos_from=brief.oos_from, oos_to=brief.oos_to,
        )
    assert store.get_campaign('c') is None


def test_sealed_wfo_cannot_reject_without_bound_evidence(tmp_path):
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.machine import apply_gate_result

    _, store = _make_store(tmp_path)
    p = policy()
    create_campaign(store, StrategyBrief(**BASE, wfo_policy=p),
                    campaign_id='c', candidate_id='d', ts_ms=1,
                    wfo_recommendation=p)
    store._conn.execute("UPDATE campaign_candidates SET state='REPLAY_PASSED'")
    with pytest.raises((ValueError, CampaignError)):
        apply_gate_result(
            store, GateResult('wfo', 'c', 'd', Verdict.FAIL, None, None, {}, 2),
            ts_ms=2,
        )
    assert store.get_candidate('d')['state'] == 'REPLAY_PASSED'
    assert not store.list_gate_results('d')


def test_policy_seal_rejects_sqlite_replace(tmp_path):
    import sqlite3

    _, store = _make_store(tmp_path)
    create_campaign(store, StrategyBrief(**BASE), campaign_id='c',
                    candidate_id='d', ts_ms=1)
    original = tuple(store._conn.execute(
        'SELECT * FROM campaign_wfo_policy_seals WHERE campaign_id=?', ('c',)
    ).fetchone())
    with pytest.raises(sqlite3.IntegrityError):
        store._conn.execute(
            'INSERT OR REPLACE INTO campaign_wfo_policy_seals VALUES (?,?,?,?)',
            (*original[:3], 2),
        )
