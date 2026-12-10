"""Feed exclusions are fixed in the admitted run snapshot."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
import yaml

import pytest_asyncio

from backend.generator.storage import GeneratorStorage
from backend.storage.database import Database
from backend.tests.generator.strategy_intent_test_helpers import request_payload
from backend.tests.generator.test_strategy_intent_api import route_client


@pytest_asyncio.fixture
async def storage(tmp_path):
    db = Database(str(tmp_path / 'runs.db'))
    await db.connect()
    instance = GeneratorStorage(db)
    await instance.initialize()
    yield instance
    await db.close()


def test_admission_snapshot_excludes_missing_families_and_reuses_identity(storage, tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path))
    client, routes = route_client(storage)
    routes._engine.data_dir = str(tmp_path)
    catalog = {'orderflow': [
        {'name': name, 'module': 'orderflow', 'type': 'float', 'description': ''}
        for name in ('oi_trend_1h', 'bar_stats_5m_avg_oi_change', 'liq_long_volume_1h', 'delta_1h')
    ]}
    coverage = {'oi': {'covered_days': [], 'missing_days': ['2026-03-01']},
                'liquidations': {'covered_days': [], 'missing_days': ['2026-03-02']}}
    payload = {'strategy_request': request_payload(mode='staged', ambiguities=['pending'])}
    with patch.object(routes, 'build_allowed_catalog_from_registry', return_value=catalog), \
         patch('backend.backtest.indicator_availability.generator_feed_coverage', return_value=coverage) as check:
        first = client.post('/api/generator/llm/runs', json=payload)
        assert first.status_code == 200, first.text
        run_id = first.json()['run_id']
        saved = asyncio.run(storage.get_llm_run_config(run_id))
        assert [x['name'] for x in saved.catalog_snapshot['allowed_catalog']['orderflow']] == ['delta_1h']
        assert set(saved.catalog_snapshot['excluded_families']) == {'oi', 'liquidations'}
        assert saved.catalog_snapshot['excluded_families']['oi']['first_missing'] == '2026-03-01'
        async def hash_for_run():
            async with storage._db._conn.execute('SELECT config_json FROM generator_runs WHERE run_id = ?', (run_id,)) as cur:
                return json.loads((await cur.fetchone())[0])['admission_sha256']
        original_hash = asyncio.run(hash_for_run())
        second = client.post('/api/generator/llm/runs', json=payload)
        assert second.status_code == 200, second.text
        assert second.json()['idempotent_replay'] is True
        assert second.json()['run_id'] == run_id
        assert asyncio.run(hash_for_run()) == original_hash
        assert check.call_count == 2
        check.return_value = {'oi': {'covered_days': ['2026-03-01'], 'missing_days': []},
                              'liquidations': coverage['liquidations']}
        third = client.post('/api/generator/llm/runs', json=payload)
        assert third.status_code == 409, third.text
        assert third.json()['detail'] == 'idempotency_key is already bound to different executable configuration'
        assert check.call_count == 3
        assert asyncio.run(hash_for_run()) == original_hash
        assert asyncio.run(storage.get_llm_run_config(run_id)).catalog_snapshot == saved.catalog_snapshot


def test_admission_handles_out_of_range_oi_timestamp(storage, tmp_path, monkeypatch):
    import pandas as pd
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path))
    folder = tmp_path / 'btcusdt' / 'oi_history'
    folder.mkdir(parents=True)
    pd.DataFrame({'timestamp': [1_772_323_200_000_000_000],
                  'sum_open_interest': [100.]}).to_parquet(folder / '2026-01-01.parquet')
    client, routes = route_client(storage)
    routes._engine.data_dir = str(tmp_path)
    with patch.object(routes, 'build_allowed_catalog_from_registry', return_value={}):
        response = client.post('/api/generator/llm/runs', json={
            'strategy_request': request_payload(mode='staged', ambiguities=['pending'])})
    assert response.status_code == 200, response.text
    saved = asyncio.run(storage.get_llm_run_config(response.json()['run_id']))
    assert saved.catalog_snapshot['excluded_families']['oi']['ranges'] == [['2025-11-02', '2026-01-10']]


def test_missing_day_summary_is_bounded():
    from backend.api.generator_routes import _feed_exclusions
    days = [f'2026-03-{day:02d}' for day in (1, 2, 4, 6, 8, 10, 12, 14)]
    with patch('backend.backtest.indicator_availability.generator_feed_coverage', return_value={
        'oi': {'covered_days': [], 'missing_days': days},
        'liquidations': {'covered_days': [], 'missing_days': []},
    }):
        result = _feed_exclusions('unused', '2026-03-01', '2026-03-14')
    summary = result['oi']
    assert summary['missing_count'] == 8
    assert summary['first_missing'] == days[0] and summary['last_missing'] == days[-1]
    assert summary['ranges'] == [['2026-03-01', '2026-03-02'], ['2026-03-04', '2026-03-04'],
                                 ['2026-03-06', '2026-03-06'], ['2026-03-08', '2026-03-08'],
                                 ['2026-03-10', '2026-03-10']]
    assert summary['ranges_truncated'] is True
    assert 'missing_days' not in summary
    assert 'liquidations' not in result


def test_prevalidation_limits_legacy_missing_day_feedback():
    from datetime import date, timedelta
    from test_llm_nautilus_dispatch import _make_iterator
    iterator = _make_iterator(use_nautilus=True)
    days = [(date(2025, 1, 1) + timedelta(days=n)).isoformat() for n in range(300)]
    iterator._run.catalog_snapshot['excluded_families'] = {'oi': {'missing_days': days, 'reason': 'faltan datos'}}
    errors = iterator._validate_strategy({'indicator': 'oi_trend_1h'})
    message = next(error for error in errors if 'familia oi excluida' in error)
    assert len(message) < 300
    assert '300' in message and days[0] in message and days[-1] in message


def test_retry_preserves_pre_upgrade_empty_exclusion_snapshot(storage, tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path))
    client, routes = route_client(storage)
    routes._engine.data_dir = str(tmp_path)
    catalog = {'orderflow': [{'name': 'delta_1h', 'module': 'orderflow', 'type': 'float', 'description': ''}]}
    coverage = {family: {'covered_days': ['2026-01-01'], 'missing_days': []}
                for family in ('oi', 'liquidations')}
    payload = {'strategy_request': request_payload(mode='staged', ambiguities=['pending'])}
    with patch.object(routes, 'build_allowed_catalog_from_registry', return_value=catalog), \
         patch('backend.backtest.indicator_availability.generator_feed_coverage', return_value=coverage):
        first = client.post('/api/generator/llm/runs', json=payload)
        assert first.status_code == 200, first.text
        run_id = first.json()['run_id']
        snapshot = asyncio.run(storage.get_llm_run_config(run_id)).catalog_snapshot
        assert snapshot['excluded_families'] == {}
        second = client.post('/api/generator/llm/runs', json=payload)
        assert second.status_code == 200, second.text
        assert second.json()['run_id'] == run_id
        assert second.json()['idempotent_replay'] is True
        coverage['oi'] = {'covered_days': [], 'missing_days': ['2025-12-01']}
        third = client.post('/api/generator/llm/runs', json=payload)
        assert third.status_code == 409, third.text
        assert asyncio.run(storage.get_llm_run_config(run_id)).catalog_snapshot == snapshot


def test_seeded_pre_upgrade_admission_ignores_new_warmup_exclusions(storage, tmp_path, monkeypatch):
    monkeypatch.setenv('RTB_LLM_LOGS_ROOT', str(tmp_path))
    client, routes = route_client(storage)
    routes._engine.data_dir = str(tmp_path)
    catalog = {'orderflow': [{'name': name, 'module': 'orderflow', 'type': 'float', 'description': ''}
                             for name in ('oi_trend_1h', 'delta_1h')]}
    payload = {'strategy_request': request_payload(mode='staged', ambiguities=['pending'])}
    original_admit = storage.admit_request_aware_llm_run
    capture = AsyncMock(side_effect=RuntimeError('capture only'))
    with patch.object(routes, 'build_allowed_catalog_from_registry', return_value=catalog), \
         patch.object(routes, '_feed_exclusions', return_value={}):
        with patch.object(storage, 'admit_request_aware_llm_run', capture):
            client.post('/api/generator/llm/runs', json=payload)
    run, intent, runtime = capture.await_args.args
    run.catalog_snapshot.pop('excluded_families', None)  # genuine pre-upgrade admission
    asyncio.run(original_admit(run, intent, runtime))
    coverage = {'oi': {'covered_days': [], 'missing_days': ['2025-12-01']},
                'liquidations': {'covered_days': ['2025-12-01'], 'missing_days': []}}
    with patch.object(routes, 'build_allowed_catalog_from_registry', return_value=catalog), \
         patch('backend.backtest.indicator_availability.generator_feed_coverage', return_value=coverage):
        replay = client.post('/api/generator/llm/runs', json=payload)
    assert replay.status_code == 200, replay.text
    assert replay.json()['run_id'] == run.run_id
    assert replay.json()['idempotent_replay'] is True


@pytest.mark.asyncio
@pytest.mark.parametrize('indicator,family', [('oi_trend_1h', 'oi'), ('bar_stats_5m_avg_oi_change', 'oi'), ('liq_long_volume_1h', 'liquidations')])
async def test_excluded_indicator_rejected_before_screening(indicator, family, tmp_path):
    from test_llm_nautilus_dispatch import _make_iterator
    from backend.generator.llm_designer.models import IterationOutcome
    from backend.llm.base import LLMResponse, LLMUsage

    iterator = _make_iterator(use_nautilus=True)
    iterator._run.catalog_snapshot['excluded_families'] = {
        family: {'missing_days': ['2026-03-01'], 'reason': 'elegí una ventana con datos'}}
    draft = {'name': 'test_strategy', 'direction': 'LONG', 'primary_timeframe': '5m',
             'required_conditions': [{'module': 'orderflow', 'indicator': indicator, 'operator': '>', 'value': 0}],
             'optional_conditions': {'min_required': 0, 'conditions': []},
             'exit_config': {'tp1_close_pct': 100, 'max_hold_seconds': 14400,
                             'stop_loss': {'type': 'pct_from_entry', 'value': 0.4}}}
    iterator._provider.generate = AsyncMock(return_value=LLMResponse(
        content=yaml.safe_dump(draft), model='mock', provider='mock',
        usage=LLMUsage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        finish_reason='stop', raw_response={}))
    iterator._provider.count_tokens.return_value = 1
    iterator._persist_iteration = AsyncMock()
    iterator._persist_rejected = AsyncMock()
    iterator._storage.find_cross_run_match = AsyncMock(return_value=None)
    iterator._storage.upsert_llm_iteration_early = AsyncMock()
    iterator._eval_via_nautilus_subprocess = AsyncMock(return_value=({}, [], 'dispatch', None))
    with patch('backend.signals.strategy_validator.autocorrect_modules_from_catalog', return_value=([], [])), \
         patch('backend.generator.llm_designer.iterator.validate_strategy_dict_strict', return_value=[]), \
         patch.object(iterator, '_detect_fire_rate_antipatterns', return_value=[]), \
         patch('backend.generator.llm_designer.iterator.find_unsupported_nautilus_indicators', return_value=[]):
        result = await iterator._run_iteration(1, None, str(tmp_path), str(tmp_path))
    assert result.outcome == IterationOutcome.FAIL_VALIDATE
    assert indicator in result.error_msg and '2026-03-01' in result.error_msg
    assert 'ventana' in result.error_msg
    assert iterator._persist_rejected.await_args.kwargs['rejection_layer'] == 'syntactic'
    iterator._eval_via_nautilus_subprocess.assert_not_awaited()
