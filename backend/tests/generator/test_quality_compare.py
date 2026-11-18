"""M7 §5.7.2: compare the quality of two runs only when they share corpus/snapshot."""
import json

import pytest

from backend.generator.quality_report import CORPUS_FIELDS, compare_quality_runs

BASE = {'run_id': 'a', 'strategy_brief': 'scalp order flow', 'direction': 'LONG', 'backtest_mode': 'precise',
        'date_from': '2026-01-01', 'date_to': '2026-01-10', 'trigger_timeframes': ['5m'], 'context_timeframes': ['4h'],
        'indicator_filters': {'modules': ['general']}, 'catalog_snapshot': {'allowed_catalog': {'general': [{'name': 'x'}]}},
        'enabled_archetypes': ['momentum_continuation'], 'archetype': None,
        'exit_constraints': {'max_hold_seconds': 600}, 'fitness_targets': {'min_trades': 5}}
DESIGNER = {'provider': 'openai', 'model': 'gpt-6.1-terra', 'planner_mode': 'off', 'temperature': 0.7,
            'response_format': 'yaml_strategy', 'semantic_repair_attempts': 1,
            'features': {'quality_dashboard_v1': True, 'exploration_progress_v1': True}}
REPORT = {'schema_version': 1, 'funnel': {'parsed': 1}}


def compare(run_b=None, designer_b=None, run_a=None, designer_a=None):
    a = {**BASE, **(run_a or {})}
    b = {**BASE, 'run_id': 'b', **(run_b or {})}
    return compare_quality_runs(a, {'designer': designer_a or DESIGNER}, REPORT,
                                b, {'designer': designer_b or DESIGNER}, {**REPORT, 'funnel': {'parsed': 2}})


def test_same_corpus_is_comparable_and_reports_both_sides():
    result = compare()
    assert result['schema_version'] == 1
    assert result['corpus']['comparable'] is True
    assert result['corpus']['differences'] == [] and result['corpus']['missing'] == []
    assert (result['a']['run_id'], result['b']['run_id']) == ('a', 'b')
    assert (result['a']['report']['funnel'], result['b']['report']['funnel']) == ({'parsed': 1}, {'parsed': 2})
    assert result['generation']['differences'] == []
    # Prompt template versions are not persisted: declared unknown, never assumed equal.
    assert result['generation']['prompt_template_version'] == 'unknown'


@pytest.mark.parametrize('field, value', [
    ('strategy_brief', 'other brief'), ('date_to', '2026-01-11'), ('backtest_mode', 'fast'),
    ('catalog_snapshot', {'allowed_catalog': {'general': [{'name': 'y'}]}}), ('indicator_filters', {'modules': ['orderflow']}),
    ('enabled_archetypes', ['breakout_confirmation']), ('direction', 'SHORT'),
])
def test_any_corpus_difference_makes_runs_not_comparable(field, value):
    result = compare(run_b={field: value})
    assert result['corpus']['comparable'] is False
    assert result['corpus']['differences'] == [field]
    entry = result['corpus']['fields'][field]
    assert entry['equal'] is False and entry['a'] != entry['b']


def test_missing_corpus_evidence_is_unknown_not_equal():
    result = compare(run_b={'catalog_snapshot': None}, run_a={'catalog_snapshot': None})
    assert result['corpus']['comparable'] == 'unknown'
    assert result['corpus']['missing'] == ['catalog_snapshot']


def test_large_or_textual_corpus_values_are_hashed_not_echoed():
    result = compare()
    for field in ('strategy_brief', 'catalog_snapshot', 'indicator_filters'):
        assert len(result['corpus']['fields'][field]['a']) == 64  # keyed sha256 hex
        assert result['corpus']['fields'][field]['a'] == result['corpus']['fields'][field]['b']
    assert 'scalp order flow' not in json.dumps(result['corpus'])
    assert set(result['corpus']['fields']) == set(CORPUS_FIELDS)
    # Digests are salted per response: equal within one comparison, not a stable fingerprint.
    assert compare()['corpus']['fields']['strategy_brief']['a'] != result['corpus']['fields']['strategy_brief']['a']


def test_generation_differences_list_prompt_and_model_changes():
    designer_b = {**DESIGNER, 'model': 'gpt-6-luna', 'planner_mode': 'embedded',
                  'features': {**DESIGNER['features'], 'structured_strategy_draft_v1': True}}
    result = compare(designer_b=designer_b)
    assert result['corpus']['comparable'] is True  # generation changes are what is being compared
    assert result['generation']['differences'] == ['features_enabled', 'model', 'planner_mode']
    assert result['generation']['fields']['model'] == {'a': 'gpt-6.1-terra', 'b': 'gpt-6-luna', 'equal': False}


def test_comparison_contains_no_financial_keys():
    result = compare()
    text = json.dumps(result).lower()
    for word in ('pnl', 'profit', 'win_rate', 'sharpe', 'equity', 'drawdown'):
        assert word not in text


@pytest.mark.asyncio
async def test_compare_endpoint_requires_the_dashboard_on_both_runs(tmp_path, monkeypatch):
    import httpx
    from fastapi import FastAPI

    from backend.api import generator_routes as routes
    from backend.generator.models import LLMRunConfig
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database

    db = Database(str(tmp_path / 'compare.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        for run_id, enabled, brief in [('a', True, 'same'), ('b', True, 'same'), ('c', True, 'different'), ('off', False, 'same')]:
            await storage.save_llm_run(LLMRunConfig(run_id=run_id, strategy_brief=brief, date_from='2026-01-01', date_to='2026-01-10',
                                                    indicator_filters={'modules': ['general']},
                                                    catalog_snapshot={'allowed_catalog': {'general': []}}))
            config = await storage.get_run_config_dict(run_id)
            config['designer'] = {**DESIGNER, 'features': {'quality_dashboard_v1': enabled}}
            await db._conn.execute('UPDATE generator_runs SET config_json=? WHERE run_id=?', (json.dumps(config), run_id))
        await db._conn.commit()
        before = db._conn.total_changes
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI(); app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            for path in ('/api/generator/llm/runs/a/quality/compare/off', '/api/generator/llm/runs/off/quality/compare/a',
                         '/api/generator/llm/runs/a/quality/compare/missing'):
                response = await client.get(path)
                assert (response.status_code, response.json()) == (404, {'detail': 'Not Found'})
            response = await client.get('/api/generator/llm/runs/a/quality/compare/a')
            assert response.status_code == 422
            assert (await client.get('/api/generator/llm/runs/a/quality')).json()['schema_version'] == 1
            same = (await client.get('/api/generator/llm/runs/a/quality/compare/b')).json()
            assert same['corpus']['comparable'] is True
            assert same['a']['report']['schema_version'] == same['b']['report']['schema_version'] == 1
            other = (await client.get('/api/generator/llm/runs/a/quality/compare/c')).json()
            assert other['corpus']['comparable'] is False and other['corpus']['differences'] == ['strategy_brief']
        assert db._conn.total_changes == before  # read-only
    finally:
        await db.close()


@pytest.mark.parametrize('run_b', [
    {'trigger_timeframes': ['5m'], 'indicator_filters': {'modules': ['general']}},
    {'enabled_archetypes': ['momentum_continuation']},
    {'strategy_brief': '  scalp order flow  '},
    {'fitness_targets': {'min_trades': 5.0}},
])
def test_semantically_equal_corpora_stay_comparable(run_b):
    assert compare(run_b=run_b)['corpus']['comparable'] is True


def test_order_none_and_numeric_forms_are_equivalent():
    result = compare(run_a={'indicator_filters': {'modules': ['general', 'orderflow']}, 'enabled_archetypes': None,
                            'trigger_timeframes': ['5m', '15m']},
                     run_b={'indicator_filters': {'modules': ['orderflow', 'general']}, 'enabled_archetypes': [],
                            'trigger_timeframes': ['15m', '5m']})
    assert result['corpus']['comparable'] is True


def test_empty_indicator_filters_is_a_legitimate_value():
    result = compare(run_a={'indicator_filters': {}}, run_b={'indicator_filters': {}})
    assert result['corpus']['comparable'] is True and result['corpus']['missing'] == []


@pytest.mark.parametrize('field, value', [
    ('screening_gates', {'min_trades_per_day': 3}), ('use_memory', True), ('memory_mode', 'both'),
    ('max_iterations', 99), ('leverage', 20), ('strategy_request', {'intent': 'other'}),
])
def test_evaluation_policy_and_prompt_memory_are_part_of_the_corpus(field, value):
    result = compare(run_b={field: value})
    assert result['corpus']['comparable'] is False and result['corpus']['differences'] == [field]


def test_generation_defaults_and_prompt_affecting_settings():
    absent = {k: v for k, v in DESIGNER.items() if k != 'planner_mode'}
    assert compare(designer_a=absent)['generation']['differences'] == []  # absent planner_mode runs as 'off'
    result = compare(designer_b={**DESIGNER, 'temperature_override': True, 'max_tokens': 2048})
    assert result['generation']['differences'] == ['max_tokens', 'temperature_override']
    assert 'semantic_repair_attempts' not in result['generation']['fields']  # not persisted per run


def test_catalog_drift_names_the_dynamic_indicators():
    a = {'allowed_catalog': {'orderflow': [{'name': n} for n in ('delta', 'cvd', 'zone_live_5m')], 'general': [{'name': 'vwap'}]}}
    b = {'allowed_catalog': {'orderflow': [{'name': n} for n in ('delta', 'cvd')], 'general': [{'name': 'vwap'}]}}
    result = compare(run_a={'catalog_snapshot': a}, run_b={'catalog_snapshot': b})
    assert result['corpus']['comparable'] is False and result['corpus']['differences'] == ['catalog_snapshot']
    assert result['corpus']['catalog_drift'] == {'orderflow': {'only_a': ['zone_live_5m'], 'only_b': [], 'only_a_count': 1,
                                                               'only_b_count': 0, 'shared_count': 2}}
    assert compare()['corpus']['catalog_drift'] == {}


def _catalog(names, **modules):
    snap = {'allowed_catalog': {'orderflow': [{'name': n, 'description': 'd'} for n in names],
                                **{m: [{'name': n, 'description': 'd'} for n in v] for m, v in modules.items()}},
            'allowed_modules': ['orderflow'], 'backtest_mode': 'precise'}
    return snap


SHARED = [f'ind_{i}' for i in range(577)]
ZONES = [f'imbalance_stacked_{side}_zone{live}_{tf}' for side in ('sell', 'buy') for live in ('', '_live')
         for tf in ('5m', '15m', '1h', '4h', '1D')]


@pytest.mark.parametrize('extra_a, extra_b', [(ZONES[:10], []), (ZONES[:10], ZONES[10:])])
def test_known_live_catalog_keys_are_comparable_with_a_caveat(extra_a, extra_b):
    corpus = compare(run_a={'catalog_snapshot': _catalog(SHARED + extra_a, general=['vwap'])},
                     run_b={'catalog_snapshot': _catalog(SHARED + extra_b, general=['vwap'])})['corpus']
    assert corpus['comparable'] == 'catalog_drift' and corpus['differences'] == ['catalog_snapshot']
    changed = len(set(extra_a) ^ set(extra_b))
    assert corpus['catalog_drift_fraction'] == pytest.approx(changed / (577 + 1 + len(set(extra_a) | set(extra_b))))


def _changed_description():
    snap = _catalog(SHARED + ZONES[:1])
    snap['allowed_catalog']['orderflow'][0]['description'] = 'changed'
    return snap


@pytest.mark.parametrize('run_a, run_b', [
    ({'catalog_snapshot': _catalog(SHARED + ['core_indicator'])}, {'catalog_snapshot': _catalog(SHARED)}),
    ({'catalog_snapshot': _changed_description()}, {'catalog_snapshot': _catalog(SHARED)}),
    ({'catalog_snapshot': _catalog(SHARED + ZONES[:1], depth=['wall'])}, {'catalog_snapshot': _catalog(SHARED)}),
    ({'catalog_snapshot': {**_catalog(SHARED + ZONES[:1]), 'allowed_modules': ['orderflow', 'general']}},
     {'catalog_snapshot': _catalog(SHARED)}),
    ({'catalog_snapshot': _catalog(SHARED + ZONES[:1])}, {'catalog_snapshot': _catalog(SHARED), 'date_to': '2026-01-11'}),
])
def test_any_other_catalog_change_stays_not_comparable(run_a, run_b):
    assert compare(run_a=run_a, run_b=run_b)['corpus']['comparable'] is False


def test_runtime_inferred_type_drift_is_live_drift_but_description_is_not():
    a, b = _catalog(SHARED + ZONES[:1]), _catalog(SHARED)
    a['allowed_catalog']['orderflow'][3]['type'] = 'float'
    b['allowed_catalog']['orderflow'][3]['type'] = 'str'
    corpus = compare(run_a={'catalog_snapshot': a}, run_b={'catalog_snapshot': b})['corpus']
    assert corpus['comparable'] == 'catalog_drift' and corpus['catalog_type_changes'] == 1
