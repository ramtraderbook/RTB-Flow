import json
import pytest

from backend.generator.quality_report import build_quality_report, render_quality_markdown


def test_prompt_identity_report_and_comparison():
    from backend.generator.quality_report import compare_quality_runs
    a = {'system_prompt_version': 'v1', 'system_prompt_sha256': 'a' * 64}
    b = {'system_prompt_version': 'v2', 'system_prompt_sha256': 'b' * 64}
    report_a = build_quality_report({'config_json': json.dumps(a)}, [], [])
    report_b = build_quality_report({'config': b}, [], [])
    assert report_a['generation'] == a
    assert report_b['generation'] == b
    generation = compare_quality_runs({}, a, report_a, {}, b, report_b)['generation']
    assert generation['fields']['system_prompt_version'] == {'a': 'v1', 'b': 'v2', 'equal': False}
    assert generation['fields']['system_prompt_sha256'] == {'a': 'a' * 64, 'b': 'b' * 64, 'equal': False}
    assert generation['prompt_template_version'] == 'v1 vs v2'
    assert generation['system_prompt_identity'] == {'a': 'v1', 'b': 'v2', 'equal': False}
    assert compare_quality_runs({}, a, {}, {}, a, {})['generation']['prompt_template_version'] == 'v1'
    assert {'system_prompt_version', 'system_prompt_sha256'} <= set(generation['differences'])
    historical = compare_quality_runs({}, {}, {}, {}, {}, {})['generation']
    assert historical['prompt_template_version'] == 'unknown'
    assert historical['fields']['system_prompt_version']['equal'] is None


def test_exit_bounds_counts_as_semantic_success():
    report = build_quality_report({}, [{'outcome': 'fail_validate', 'rejection_layer': 'exit_bounds'}], [])
    assert report['funnel']['parsed'] == 1
    assert report['funnel']['semantic_ok'] == 1


def test_config_rejection_is_parsed_but_not_semantically_validated():
    rows = [{'outcome': 'fail_validate', 'rejection_layer': layer}
            for layer in ('config', 'archetype', 'fire_rate')]
    funnel = build_quality_report({}, rows, [])['funnel']
    assert funnel['parsed'] == 3
    assert funnel['semantic_ok'] == 1
from backend.generator.rejection_funnel import build_rejection_funnel


def test_historical_and_invalid_audits():
    rows = [{'outcome': 'pass', 'llm_audit_json': ''}, {'outcome': 'fail_parse', 'llm_audit_json': '{'}]
    report = build_quality_report({}, rows, [])
    assert report['funnel'] == {'planned': 'not_applicable', 'parsed': 1, 'schema_ok': 'not_applicable', 'semantic_ok': 1, 'critic_ok': 'not_applicable', 'critic_unavailable': 'not_applicable', 'cribado_eligible': 'not_applicable', 'replay_observed': 'not_applicable'}
    assert report['rejections'] == build_rejection_funnel(rows)


def test_full_report_and_financial_exclusion():
    audit = {'hypothesis_card': {'fingerprint': 'a'}, 'structured_draft': {'metrics': {'schema_success': True, 'semantic_success': True}}, 'critic_issues': [{'severity': 'warning'}]}
    rows = [{'outcome': 'pass', 'llm_audit_json': json.dumps(audit), 'cost_usd': 2, 'latency_ms': 20}, {'outcome': 'duplicate', 'llm_audit_json': json.dumps({'critic_issues': [{'severity': 'error'}], 'structured_draft': {'metrics': {'schema_success': False, 'semantic_success': False}}}), 'cost_usd': 4, 'latency_ms': 40}]
    records = [{'research': {'thesis_fingerprint': 'b'}, 'screening': {'result_class': 'SCREENING', 'eligibility': 'candidate'}, 'fresh_replay': {'result_class': 'VALIDATED', 'approval': 'APPROVED', 'yaml_binding': 'VERIFIED', 'net_profit': 3, 'profit_factor': 2}}, {'screening': {'result_class': 'SCREENING', 'eligibility': 'rejected'}, 'fresh_replay': {'result_class': 'VALIDATED', 'approval': 'APPROVED', 'yaml_binding': 'MISMATCH'}}]
    report = build_quality_report({'net_profit': 1}, rows, records)
    assert report['schema_version'] == 1
    assert report['funnel'] == {'planned': 1, 'parsed': 2, 'schema_ok': 1, 'semantic_ok': 1, 'critic_ok': 1, 'critic_unavailable': 0, 'cribado_eligible': 1, 'replay_observed': 2}
    assert report['diversity'] == {'distinct_thesis_fingerprints': 2, 'exact_duplicates': 1}
    assert report['authority']['VALIDATED'] == 2
    assert report['authority']['SCREENING'] == 2
    assert report['authority']['APPROVED'] == 1
    assert report['authority']['BINDING_UNVERIFIED'] == 1
    def scan(value):
        if isinstance(value, dict):
            for key, item in value.items():
                assert not any(word in key.lower() for word in ('pnl', 'profit', 'win_rate', 'sharpe', 'equity', 'drawdown'))
                scan(item)
        elif isinstance(value, list):
            for item in value:
                scan(item)
    scan(report)
    assert render_quality_markdown(report) == render_quality_markdown(report)


def test_replay_authority_distinguishes_rejection_and_unverified_bindings():
    replay = [
        {'result_class': 'VALIDATED', 'approval': 'APPROVED', 'yaml_binding': 'VERIFIED'},
        {'result_class': 'VALIDATED', 'approval': 'REJECTED', 'yaml_binding': 'VERIFIED'},
        {'result_class': 'VALIDATED', 'approval': 'APPROVED', 'yaml_binding': 'MISMATCH'},
        {'result_class': 'VALIDATED', 'approval': 'REJECTED'},
        {'result_class': 'UNKNOWN', 'yaml_binding': 'MISMATCH'},
    ]
    authority = build_quality_report({}, [], [{'fresh_replay': r} for r in replay])['authority']
    assert authority['VALIDATED'] == 4
    assert authority['APPROVED'] == 1
    assert authority['REJECTED'] == 1
    assert authority['BINDING_UNVERIFIED'] == 2


def test_cost_percentiles_and_excluded_failures():
    rows = [{'outcome': 'pass', 'cost_usd': n, 'latency_ms': n * 10} for n in range(1, 11)]
    rows += [{'outcome': 'fail_parse', 'cost_usd': 999, 'latency_ms': 999}, {'outcome': 'fail_provider', 'cost_usd': 999, 'latency_ms': 999}]
    report = build_quality_report({}, rows, [])
    assert report['cost_latency']['per_parsed_candidate']['cost_usd'] == {'mean': 5.5, 'p50': 5, 'p90': 9}
    assert report['cost_latency']['per_parsed_candidate']['latency_ms'] == {'mean': 55, 'p50': 50, 'p90': 90}
    assert build_quality_report({}, [], [])['cost_latency']['per_parsed_candidate']['cost_usd'] == {'mean': None, 'p50': None, 'p90': None}


def test_evidence_boundaries_and_attribution():
    rows = [{'outcome': outcome, 'cost_usd': 100, 'latency_ms': 100} for outcome in ('fail_provider', 'prompting', 'skipped', None)]
    rows += [{'outcome': 'fail_validate', 'rejection_layer': layer, 'cost_usd': 100} for layer in ('parse', 'provider', 'hypothesis_planner', 'schema')]
    rows += [{'outcome': 'fail_validate', 'rejection_layer': 'semantic', 'cost_usd': 2, 'latency_ms': 20},
             {'outcome': 'pass', 'cost_usd': 4, 'latency_ms': 40, 'llm_audit_json': json.dumps({'structured_draft': {'metrics': {'schema_success': False}}, 'critic_issues': [{'code': 'critic_unavailable', 'severity': 'warning'}]})},
             {'outcome': 'pass', 'cost_usd': 6, 'latency_ms': 60, 'llm_audit_json': json.dumps({'structured_draft': {'metrics': {'schema_success': True}}, 'critic_issues': []})}]
    records = [{'screening': {'eligibility': 'unknown'}, 'fresh_replay': {'result_class': 'UNKNOWN'}}]
    report = build_quality_report({'run_id': 'run1', 'provider': 'p', 'model': 'm', 'secret': 'hidden'}, rows, records)
    assert (report['run_id'], report['provider'], report['model']) == ('run1', 'p', 'm')
    assert 'secret' not in report
    # skipped (dry-run / Stop during Cribado) is reached only after parse and validation.
    assert report['funnel']['parsed'] == 4
    # A semantically rejected YAML was parsed but did not pass the validator (JD-A-001/JD-B-003).
    assert report['funnel']['semantic_ok'] == 1
    assert report['funnel']['critic_ok'] == 1
    assert report['funnel']['critic_unavailable'] == 1
    assert report['funnel']['cribado_eligible'] == report['funnel']['replay_observed'] == 'not_applicable'
    assert report['cost_latency']['per_parsed_candidate']['cost_usd'] == {'mean': 36, 'p50': 6, 'p90': 100}


def test_semantic_stage_counts_only_outcomes_after_the_validator():
    rows = [{'outcome': outcome} for outcome in ('pass', 'fail_fitness', 'fail_backtest', 'duplicate', 'skipped')]
    # Rejected after the validator: still a validator pass.
    rows += [{'outcome': 'fail_validate', 'rejection_layer': layer} for layer in ('critic', 'fire_rate', 'cribado_gate')]
    # Rejected by (or possibly before) the validator.
    rows += [{'outcome': 'fail_validate', 'rejection_layer': layer}
             for layer in ('semantic', 'syntactic', 'archetype', 'exit_policy', 'hypothesis_direction_mismatch')]
    funnel = build_quality_report({}, rows, [])['funnel']
    assert funnel['parsed'] == 13
    assert funnel['semantic_ok'] == 8


def test_all_attempts_cost_includes_failed_attempts():
    rows = [{'outcome': 'pass', 'cost_usd': 0.25, 'latency_ms': 10},
            {'outcome': 'fail_parse', 'cost_usd': 0.5, 'latency_ms': 30},
            {'outcome': 'fail_provider', 'cost_usd': None},
            {'outcome': 'fail_validate', 'rejection_layer': 'semantic', 'cost_usd': float('nan')},
            {'outcome': 'fail_validate', 'rejection_layer': 'semantic', 'cost_usd': -1},
            {'outcome': 'backtesting', 'cost_usd': 9}]  # in progress: not an attempt yet
    cost = build_quality_report({}, rows, [])['cost_latency']
    # Per-candidate stats stay on structurally valid candidates (plan 5.7.2).
    assert cost['per_parsed_candidate']['cost_usd'] == {'mean': 0.25, 'p50': 0.25, 'p90': 0.25}
    assert cost['all_attempts'] == {'attempts': 5, 'cost_unknown_attempts': 3, 'total_cost_usd': 0.75,
                                    'cost_usd': {'mean': 0.375, 'p50': 0.25, 'p90': 0.5},
                                    'latency_ms': {'mean': 20, 'p50': 10, 'p90': 30}}


@pytest.mark.asyncio
async def test_quality_endpoints_gated_read_only_and_non_financial(tmp_path, monkeypatch):
    import json

    import httpx
    from fastapi import FastAPI

    from backend.api import generator_routes as routes
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database

    db = Database(str(tmp_path / 'quality.sqlite'))
    await db.connect()
    try:
        storage = GeneratorStorage(db)
        await storage.initialize()
        conn = db._conn
        for run, enabled in [('on', True), ('off', False)]:
            config = {'designer': {'features': {'quality_dashboard_v1': enabled}}}
            await conn.execute("INSERT INTO generator_runs (run_id,status,mode,config_json,created_at) VALUES (?,'completed','llm',?,'now')", (run, json.dumps(config)))
            await conn.execute("INSERT INTO generator_strategies (run_id,strategy_name,direction,yaml_content,passes_filters,result_class,net_profit,profit_factor,fitness_json,created_at) VALUES (?,'s','LONG','name: s',1,'SCREENING',123.0,2.5,'{}','now')", (run,))
        await conn.commit()
        before = conn.total_changes
        monkeypatch.setattr(routes, '_storage', storage)
        app = FastAPI(); app.include_router(routes.router)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test') as client:
            for path in ('/api/generator/llm/runs/off/quality', '/api/generator/llm/runs/off/quality.md',
                         '/api/generator/llm/runs/missing/quality'):
                response = await client.get(path)
                assert (response.status_code, response.content) == (404, b'{"detail":"Not Found"}')
            response = await client.get('/api/generator/llm/runs/on/quality')
            assert response.status_code == 200
            report = response.json()
            assert report['schema_version'] == 1
            assert report['authority'].get('SCREENING', 0) == 1

            def keys(value):
                if isinstance(value, dict):
                    for key, item in value.items():
                        yield str(key).lower()
                        yield from keys(item)
                elif isinstance(value, list):
                    for item in value:
                        yield from keys(item)

            forbidden = ('pnl', 'profit', 'win_rate', 'sharpe', 'equity', 'drawdown')
            assert not [key for key in keys(report) if any(word in key for word in forbidden)]
            markdown = await client.get('/api/generator/llm/runs/on/quality.md')
            assert markdown.status_code == 200
            assert markdown.text == (await client.get('/api/generator/llm/runs/on/quality.md')).text
        assert conn.total_changes == before
    finally:
        await db.close()
