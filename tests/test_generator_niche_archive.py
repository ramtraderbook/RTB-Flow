import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi import FastAPI

from backend.api import generator_routes


def _row(number, pf, eligible=True):
    niche = ['orderflow_momentum', 'scalping', 'trend', 'partial']
    gate = 'candidate' if eligible else 'rejected'
    return {'run_id': 'run', 'iteration': number, 'id': number, 'strategy_id': number + 10,
            'outcome': 'pass' if eligible else 'fail_fitness', 'strategy_result_class': 'SCREENING', 'profit_factor': pf, 'total_trades': 20,
            'yaml_content': 'name: test', 'strategy_yaml_content': 'name: test',
            'llm_audit_json': json.dumps({'niche_v1': niche, 'niche_universe_size_v1': 10, 'catalog_version_v1': 'version-a', 'catalog_coverage_v1': {'before': 10, 'after': 20}, 'niche_coverage_v1': {'before': 0, 'after': 10},
                                          'novelty_v1': {'score': .5, 'reason': 'distinct'}}),
            'fitness_json': {'screening_evidence': {'eligible': eligible, 'eval_clean': True,
                'activity_gate': {'verdict': gate}, 'financial_prefilter': {'verdict': gate}}}}


@pytest.mark.asyncio
async def test_archive_uses_earliest_eligible_not_higher_pf_and_separates_replay(monkeypatch):
    storage = MagicMock()
    storage.get_run_detail = AsyncMock(return_value={'run_id': 'run'})
    storage.get_run_config_dict = AsyncMock(return_value={})
    storage.get_run_iterations = AsyncMock(return_value=[_row(3, 99), _row(1, .2), _row(2, 1, False)])
    storage.get_validation_attempts = AsyncMock(return_value=[{'attempt_id': 'a', 'strategy_id': 13, 'status': 'ACCEPTED'}])
    monkeypatch.setattr(generator_routes, '_storage', storage)
    app = FastAPI()
    app.include_router(generator_routes.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/api/generator/llm/runs/run/archive')
        assert response.status_code == 200
        archive = response.json()
        cell = archive['cells'][0]
        assert archive['coverage_pct'] == 10
        assert (cell['trials'], cell['eligible']) == (3, 2)
        assert cell['representative']['iteration'] == 1
        assert cell['representative']['strategy_id'] == 11
        assert cell['fresh_replay'][0]['status'] == 'ACCEPTED'
        assert archive['evidence_notice'] == 'Cribado aproximado; no es aprobación ni ranking financiero.'
        # A holdout outcome must not alter any screening choice.
        storage.get_validation_attempts.return_value = []
        without_replay = (await client.get('/api/generator/llm/runs/run/archive')).json()['cells'][0]
        assert without_replay['representative'] == cell['representative']
        assert without_replay['eligible'] == cell['eligible']
        iterations = await client.get('/api/generator/llm/runs/run/iterations')
        assert iterations.status_code == 200
        row = iterations.json()[0]
        assert row['niche'] == ['orderflow_momentum', 'scalping', 'trend', 'partial']
        assert row['catalog_coverage'] == {'before': 10, 'after': 20}
        assert row['niche_coverage'] == {'before': 0, 'after': 10}
        assert row['novelty'] == {'score': .5, 'reason': 'distinct'}


@pytest.mark.asyncio
async def test_unknown_gates_and_legacy_universe_fail_closed(monkeypatch):
    storage = MagicMock()
    storage.get_run_detail = AsyncMock(return_value={'run_id': 'run'})
    row = _row(1, 100)
    row['fitness_json']['screening_evidence'].pop('financial_prefilter')
    audit = json.loads(row['llm_audit_json'])
    audit.pop('niche_universe_size_v1')
    row['llm_audit_json'] = json.dumps(audit)
    storage.get_run_iterations = AsyncMock(return_value=[row])
    storage.get_validation_attempts = AsyncMock(return_value=[])
    monkeypatch.setattr(generator_routes, '_storage', storage)
    app = FastAPI()
    app.include_router(generator_routes.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        result = (await client.get('/api/generator/llm/runs/run/archive')).json()
    assert result['coverage_pct'] is None
    assert result['cells'][0]['trials'] == 1
    assert result['cells'][0]['eligible'] == 0
    assert result['cells'][0]['representative'] is None


@pytest.mark.asyncio
async def test_archive_reconstructs_real_persisted_iterations(tmp_path, monkeypatch):
    from backend.storage.database import Database
    from backend.generator.storage import GeneratorStorage
    from backend.generator.models import LLMRunConfig
    db = Database(str(tmp_path / 'real-archive.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        await storage.save_llm_run(LLMRunConfig(run_id='run', strategy_brief='test', date_from='2026-01-01',
                                               date_to='2026-01-10', indicator_filters={'modules': ['general']}))
        ids = []
        for number, pf in [(1, 0.3), (2, 8.0)]:
            row = _row(number, pf)
            ids.append(await storage.save_llm_iteration(run_id='run', iteration_number=number,
                strategy_yaml='name: test', yaml_content='name: test',
                backtest_result={'outcome': 'pass', 'metrics': {'result_class': 'SCREENING'}},
                fitness_result={'passes_filters': True, 'profit_factor': pf, 'total_trades': 20, **row['fitness_json']},
                audit_blob=row['llm_audit_json']))
        monkeypatch.setattr(generator_routes, '_storage', storage)
        app = FastAPI()
        app.include_router(generator_routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            archive = (await client.get('/api/generator/llm/runs/run/archive')).json()
            row = (await client.get('/api/generator/llm/runs/run/iterations')).json()[0]
        assert archive['cells'][0]['representative'] == {'iteration': 1, 'strategy_id': ids[0]}
        assert archive['cells'][0]['eligible'] == 2
        assert row['catalog_coverage'] == {'before': 10, 'after': 20}
        assert row['novelty']['reason'] == 'distinct'
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_cross_run_counts_are_catalog_scoped_and_ignore_replay(tmp_path):
    from backend.storage.database import Database
    from backend.generator.storage import GeneratorStorage
    from backend.generator.models import LLMRunConfig
    from backend.generator.llm_designer.diversity import choose_niche
    db = Database(str(tmp_path / 'archive.db'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        for name in ('old', 'different', 'future', 'current'):
            await storage.save_llm_run(LLMRunConfig(run_id=name, strategy_brief='test', date_from='2026-01-01',
                                                        date_to='2026-01-10', indicator_filters={'modules': ['general']}))
        conn = db._conn
        for name, created, completed in [('old', '2026-01-01', '2026-01-02'),
                                         ('different', '2026-01-01', '2026-01-02'),
                                         ('future', '2026-01-01', '2026-01-04'),
                                         ('current', '2026-01-03', None)]:
            await conn.execute('UPDATE generator_runs SET created_at=?, completed_at=? WHERE run_id=?', (created, completed, name))
        pairs = [('flow', 'scalping')]
        niche = choose_niche(pairs, 'current', [])
        for name, version in [('old', 'same'), ('different', 'other'), ('future', 'same')]:
            await storage.save_rejected_strategy(run_id=name, iteration_number=1, strategy_name='x', raw_yaml='',
                rejection_layer='parse', rejection_details='bad', outcome='fail_parse',
                audit_blob=json.dumps({'niche_v1': niche, 'catalog_version_v1': version, 'holdout_pf': 999}))
        legacy = ['flow', 'scalping', 'trend', 'partial']
        await storage.save_rejected_strategy(run_id='old', iteration_number=2, strategy_name='x', raw_yaml='',
            rejection_layer='parse', rejection_details='bad', outcome='fail_parse',
            audit_blob=json.dumps({'niche_v1': legacy, 'catalog_version_v1': 'same'}))
        counts = await storage.get_prior_niche_counts('current', 'same')
        assert counts == {tuple(niche): 1, tuple(legacy): 1}
        assert choose_niche(pairs, 'current', [], prior_counts=counts) != niche
    finally:
        await db.close()


def test_archive_keeps_legacy_and_directional_cells_separate():
    from backend.generator.llm_designer.diversity import build_archive
    legacy, directional = _row(1, 1), _row(2, 1)
    audit = json.loads(directional['llm_audit_json'])
    audit['niche_v1'] = ['orderflow_momentum', 'scalping', 'trend', 'LONG', 'partial']
    directional['llm_audit_json'] = json.dumps(audit)
    cells = build_archive('run', [legacy, directional], [])['cells']
    assert len(cells) == 2
    assert {tuple(cell['niche']) for cell in cells} == {
        ('orderflow_momentum', 'scalping', 'trend', 'partial'),
        ('orderflow_momentum', 'scalping', 'trend', 'LONG', 'partial')}


@pytest.mark.asyncio
async def test_archive_unknown_run_is_404(monkeypatch):
    storage = MagicMock()
    storage.get_run_detail = AsyncMock(return_value=None)
    monkeypatch.setattr(generator_routes, '_storage', storage)
    app = FastAPI()
    app.include_router(generator_routes.router)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
        response = await client.get('/api/generator/llm/runs/missing/archive')
    assert response.status_code == 404
