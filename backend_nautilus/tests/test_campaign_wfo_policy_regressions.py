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


@pytest.mark.parametrize('field,value', [
    ('version', True), ('timeframe', 15), ('mode', False),
    ('n_folds', 1.0), ('is_days', True), ('oos_days', '5'),
    ('purge', -0.0), ('embargo', float('nan')),
    ('usable_is_days', True), ('usable_from', 123), ('usable_to', False),
    ('fallback', 0), ('reason', 7),
    ('thresholds.pass_min_profitable_folds', True),
    ('thresholds.pass_median_decay_gt', 'bad'),
    ('thresholds.warning_min_profitable_folds', 1.0),
    ('thresholds.warning_median_decay_gt', float('inf')),
    ('thresholds.dsr_warning_max', float('-inf')),
    ('thresholds.dsr_hard_fail_max', True),
    ('thresholds.accept_warning', 1),
    ('thresholds.max_fold_profit_share', 'bad'),
])
def test_public_store_rejects_bad_policy_field_types(tmp_path, field, value):
    import copy
    _, store = _make_store(tmp_path)
    p = copy.deepcopy(policy())
    target = p
    keys = field.split('.')
    for key in keys[:-1]:
        target = target[key]
    target[keys[-1]] = value
    brief = StrategyBrief(**BASE, wfo_policy=p)
    with pytest.raises((ValueError, CampaignError, TypeError)):
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
            is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to)
    assert store.get_campaign('c') is None


def test_public_store_rejects_negative_zero_integer_token(tmp_path):
    _, store = _make_store(tmp_path)
    brief = StrategyBrief(**BASE, wfo_policy=policy())
    raw = brief.to_json().replace('"pass_min_profitable_folds": 2', '"pass_min_profitable_folds": -0')
    assert '-0' in raw
    with pytest.raises(ValueError):
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol=brief.symbol, brief_json=raw, is_from=brief.is_from, is_to=brief.is_to,
            oos_from=brief.oos_from, oos_to=brief.oos_to)
    assert store.get_campaign('c') is None


def test_wfo_pin_is_rechecked_in_gate_transaction(tmp_path, monkeypatch):
    from backend_nautilus.campaign.contracts import GateResult, Verdict
    from backend_nautilus.campaign.machine import apply_gate_result
    from backend_nautilus.campaign import stage_runs

    db, store = _make_store(tmp_path)
    p = policy()
    create_campaign(store, StrategyBrief(**BASE, wfo_policy=p),
                    campaign_id='c', candidate_id='d', ts_ms=1, wfo_recommendation=p)
    store._conn.execute("UPDATE campaign_candidates SET state='REPLAY_PASSED', yaml_sha256=?",
                        (_MINTED_HASH,))
    monkeypatch.setattr(stage_runs, '_verified_wfo_recovery', lambda *args: {'valid': True})
    original = store.apply_gate_evidence_and_transition

    def change_brief_then_commit(**kwargs):
        import sqlite3
        with sqlite3.connect(db) as other:
            brief = json.loads(store.get_campaign_full('c')['brief_json'])
            brief['wfo_policy']['purge'] = True
            other.execute("UPDATE campaigns SET brief_json=? WHERE campaign_id='c'", (json.dumps(brief),))
        return original(**kwargs)

    monkeypatch.setattr(store, 'apply_gate_evidence_and_transition', change_brief_then_commit)
    result = GateResult('wfo', 'c', 'd', Verdict.FAIL, None, None, {'exit_models': {}}, 2)
    with pytest.raises((ValueError, CampaignError)):
        apply_gate_result(store, result, ts_ms=2)
    assert store.get_candidate('d')['state'] == 'REPLAY_PASSED'
    assert not store.list_gate_results('d')


@pytest.mark.parametrize('path,value', [
    ('cribado_engine_selection', 'rust'),
    ('cribado_engine_selection.0', False),
    ('cribado_code_hash', 42),
    ('coverage_gaps.oi', '2026-01-11'),
    ('coverage_gaps.aggTrades.0', True),
    ('warmup.required_days_by_leg.cribado_recommended', 60.0),
    ('warmup.available_from_by_source.klines_1m', False),
    ('warmup.replay.aggtrades_preroll_days', -0.0),
    ('warmup.replay.kline_seeding.exists', 1),
    ('warmup.replay.kline_seeding.method', None),
    ('warmup.cribado.recommended_days', True),
    ('warmup.cribado.days.2026-01-11.warmup_degraded', 0),
    ('warmup.cribado.days.2026-01-11.warmup_days_achieved', 60.0),
    ('warmup.cribado.days.2026-01-11.chunk_start_day', 123),
    ('warmup.cribado.gaps', [True]),
    ('warmup.ok', 0),
])
def test_public_store_rejects_bad_coverage_metadata(tmp_path, path, value):
    p = policy()
    p.update(cribado_engine_selection=['volume_profile'], cribado_code_hash='abc',
        coverage_gaps={'aggTrades': ['2026-01-11'], 'oi': [], 'cribado': []},
        warmup={
            'required_days_by_leg': {'replay_aggtrades': 0, 'cribado_recommended': 60},
            'available_from_by_source': {'klines_1m': None},
            'replay': {'aggtrades_preroll_days': 0, 'note': 'note', 'ok': False,
                'kline_seeding': {'available_from': None, 'exists': False, 'source': 'source', 'method': 'method'}},
            'cribado': {'recommended_days': 60, 'gaps': [], 'ok': True,
                'days': {'2026-01-11': {'warmup_days_requested': 60, 'warmup_days_achieved': 60,
                                       'warmup_degraded': False, 'chunk_start_day': '2025-11-12'}}},
            'ok': False, 'gaps': []})
    target = p
    keys = path.split('.')
    for key in keys[:-1]:
        target = target[int(key)] if isinstance(target, list) else target[key]
    if isinstance(target, list):
        target[int(keys[-1])] = value
    else:
        target[keys[-1]] = value
    _, store = _make_store(tmp_path)
    brief = StrategyBrief(**BASE, wfo_policy=p)
    with pytest.raises((ValueError, CampaignError, TypeError)):
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
            is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to)
    assert store.get_campaign('c') is None


@pytest.mark.parametrize('field,value', [
    ('timeframe', '7m'), ('mode', 'anchored'), ('is_days', 11),
    ('oos_days', 6), ('usable_from', '2025-12-31'),
    ('usable_to', '2026-07-01'),
])
def test_store_refuses_impossible_policy(tmp_path, field, value):
    _, store = _make_store(tmp_path)
    p = policy()
    p[field] = value
    brief = StrategyBrief(**BASE, wfo_policy=p)
    with pytest.raises((ValueError, CampaignError)):
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
            is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to)
    assert store.get_campaign('c') is None


def test_store_gate_rejects_pinless_wfo(tmp_path):
    _, store = _make_store(tmp_path)
    p = policy()
    create_campaign(store, StrategyBrief(**BASE, wfo_policy=p), campaign_id='c',
                    candidate_id='d', ts_ms=1, wfo_recommendation=p)
    store._conn.execute("UPDATE campaign_candidates SET state='REPLAY_PASSED'")
    with pytest.raises((ValueError, CampaignError)):
        store.apply_gate_evidence_and_transition(
            campaign_id='c', candidate_id='d', gate_id='wfo', verdict='PASS',
            artifact_path=None, artifact_sha256=None, details_json='{}',
            produced_at_ms=2, from_state='REPLAY_PASSED', to_state='WFO_PASSED',
            ts_ms=2, actor='gate:wfo')
    assert store.get_candidate('d')['state'] == 'REPLAY_PASSED'
    assert not store.list_gate_results('d')


@pytest.mark.parametrize('bad', [
    {'timeframe': '7m'},
    {'mode': 'anchored'},
    {'usable_from': '2026-01-11', 'usable_to': '2026-01-12', 'usable_is_days': 999},
    {'usable_from': '2026-07-01', 'usable_to': '2026-07-15'},
])
def test_public_store_rejects_semantically_invalid_pin(tmp_path, bad):
    _, store = _make_store(tmp_path)
    brief = StrategyBrief(**BASE, wfo_policy={**policy(), **bad})
    with pytest.raises((ValueError, CampaignError)):
        store.create_campaign(
            campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol=brief.symbol, brief_json=brief.to_json(),
            is_from=brief.is_from, is_to=brief.is_to,
            oos_from=brief.oos_from, oos_to=brief.oos_to,
        )
    assert store.get_campaign('c') is None


def test_public_store_cannot_commit_pinless_wfo_pass(tmp_path):
    _, store = _make_store(tmp_path)
    p = policy()
    create_campaign(store, StrategyBrief(**BASE, wfo_policy=p),
                    campaign_id='c', candidate_id='d', ts_ms=1,
                    wfo_recommendation=p)
    store._conn.execute("UPDATE campaign_candidates SET state='REPLAY_PASSED'")
    with pytest.raises((ValueError, CampaignError)):
        store.apply_gate_evidence_and_transition(
            campaign_id='c', candidate_id='d', gate_id='wfo', verdict='PASS',
            artifact_path=None, artifact_sha256=None, details_json='{}',
            produced_at_ms=2, from_state='REPLAY_PASSED',
            to_state='WFO_PASSED', ts_ms=2, actor='gate:wfo',
        )
    assert store.get_candidate('d')['state'] == 'REPLAY_PASSED'
    assert not store.list_gate_results('d')


def test_foreign_wfo_receipts_cannot_cross_campaigns(tmp_path):
    from dataclasses import replace
    from backend_nautilus.campaign.machine import apply_gate_result
    from scripts.run_wfo_nautilus import _parse_args

    _, store = _make_store(tmp_path)
    p = policy()
    for campaign, candidate in [('camp1', 'cand1'), ('camp2', 'cand2')]:
        create_campaign(store, StrategyBrief(**BASE, wfo_policy=p), campaign_id=campaign,
                        candidate_id=candidate, ts_ms=1, wfo_recommendation=p)
        store._conn.execute('UPDATE campaign_candidates SET state=?, yaml_sha256=? WHERE candidate_id=?',
                            ('CRIBADO_PASSED' if campaign == 'camp1' else 'REPLAY_PASSED', _MINTED_HASH, candidate))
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
            return await super().spawn(**kw)

    driver = _make_driver(store, tmp_path, job_manager=Jobs([]))
    result = asyncio.run(driver.advance(now_ms=_NOW_MS, stage_inputs=StageInputs(), poll_interval_s=0))
    assert result.verdict.value == 'PASS'
    assert verified_dual_wfo(store, 'camp1', 'cand1')
    before = [dict(row) for row in store.list_gate_results('cand1')]
    with pytest.raises((ValueError, CampaignError)):
        apply_gate_result(store, replace(result, campaign_id='camp2', candidate_id='cand2'), ts_ms=_NOW_MS)
    assert store.get_candidate('cand2')['state'] == 'REPLAY_PASSED'
    assert not store.list_gate_results('cand2')
    assert [dict(row) for row in store.list_gate_results('cand1')] == before


@pytest.mark.parametrize('verb', ['REPLACE', 'INSERT OR REPLACE'])
def test_seal_replace_rejected_from_second_connection(tmp_path, verb):
    import sqlite3
    db, store = _make_store(tmp_path)
    create_campaign(store, StrategyBrief(**BASE), campaign_id='c', candidate_id='d', ts_ms=1)
    original = tuple(store._conn.execute("SELECT * FROM campaign_wfo_policy_seals WHERE campaign_id='c'").fetchone())
    with sqlite3.connect(db) as other:
        with pytest.raises(sqlite3.IntegrityError):
            other.execute(f'{verb} INTO campaign_wfo_policy_seals VALUES (?,?,?,?)', (*original[:3], 2))
    assert tuple(store._conn.execute("SELECT * FROM campaign_wfo_policy_seals WHERE campaign_id='c'").fetchone()) == original
