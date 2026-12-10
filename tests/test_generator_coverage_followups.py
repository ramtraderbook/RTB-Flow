"""Feed coverage is also enforced when building CLI run prompts."""
import asyncio
import json
from unittest.mock import patch

import pytest

from test_llm_nautilus_dispatch import _make_minimal_run_config, _make_minimal_designer_config


def test_only_warmup_oi_gap_excludes_family(tmp_path):
    from datetime import date, datetime, timedelta, timezone
    import pandas as pd
    from backend.api.generator_routes import _feed_exclusions
    start = date(2026, 3, 1)
    folder = tmp_path / 'btcusdt' / 'oi_history'
    folder.mkdir(parents=True)
    missing = start - timedelta(days=20)
    for i in range(21):
        day = start - timedelta(days=i)
        if day == missing:
            continue
        timestamp = int(datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
        pd.DataFrame({'timestamp': [timestamp], 'sum_open_interest': [100.]}).to_parquet(folder / f'{day}.parquet')
    excluded = _feed_exclusions(tmp_path, start.isoformat(), start.isoformat())
    assert excluded['oi']['missing_count'] == 1
    assert excluded['oi']['first_missing'] == missing.isoformat()


def test_family_lookbacks_are_independent(monkeypatch, tmp_path):
    from backend.backtest import indicator_availability as availability
    calls = []
    def coverage(data_dir, start, end):
        calls.append((start, end))
        return {'oi': {'missing_days': []}, 'liquidations': {'missing_days': []}}
    monkeypatch.setattr(availability, 'generator_feed_coverage', coverage)
    assert availability.generator_feed_exclusions(tmp_path, '2026-09-02', '2026-10-12') == {}
    assert ('2026-08-13', '2026-10-12') in calls
    assert ('2026-08-03', '2026-10-12') in calls


def test_cli_builder_excludes_unavailable_feeds(tmp_path):
    from backend.generator.llm_designer.prompt_builder import PromptBuilder
    run = _make_minimal_run_config()
    run.catalog_snapshot = {}
    entries = {'general': [
        {'name': name, 'module': 'general', 'type': 'float', 'description': ''}
        for name in ('bar_stats_5m_avg_oi_change', 'delta_1h')
    ]}
    coverage = {'oi': {'covered_days': [], 'missing_days': ['2026-03-01']},
                'liquidations': {'covered_days': ['2026-03-01'], 'missing_days': []}}
    with patch('backend.generator.llm_designer.prompt_builder.build_allowed_catalog_from_registry', return_value=entries), \
         patch('backend.backtest.indicator_availability.generator_feed_coverage', return_value=coverage):
        PromptBuilder(run, _make_minimal_designer_config(), indicator_registry=object(), data_dir=tmp_path)
    assert [entry['name'] for entry in run.catalog_snapshot['allowed_catalog']['general']] == ['delta_1h']
    assert 'oi' in run.catalog_snapshot['excluded_families']


def test_start_run_prints_and_persists_coverage_filtered_catalog(tmp_path, monkeypatch, capsys):
    from scripts import llm_generator as cli
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database

    entries = [dict(name=name, module='general', role='required', available_in=['precise'])
               for name in ('oi_trend_1h', 'bar_stats_5m_avg_oi_change', 'liq_long_volume_1h', 'delta_1h')]
    monkeypatch.setattr(cli, '_get_catalog', lambda: entries)
    args = cli.build_parser().parse_args(['start-run', '--strategy-brief', 'test strategy',
        '--date-from', '2026-03-01', '--date-to', '2026-03-02', '--backtest-mode', 'precise',
        '--db', str(tmp_path / 'runs.db'), '--data-dir', str(tmp_path)])
    assert asyncio.run(cli.cmd_start_run(args)) == 0
    output = capsys.readouterr().out
    catalog_section = output.split('CATÁLOGO FILTRADO', 1)[1].split('YAML SCHEMA', 1)[0]
    assert 'delta_1h' in catalog_section
    assert all(name not in catalog_section for name in ('oi_trend_1h', 'bar_stats_5m_avg_oi_change', 'liq_long_volume_1h'))

    async def snapshot():
        db = Database(str(tmp_path / 'runs.db'))
        await db.connect()
        try:
            async with db._conn.execute('SELECT run_id FROM generator_runs') as cur:
                run_id = (await cur.fetchone())[0]
            return (await GeneratorStorage(db).get_llm_run_config(run_id)).catalog_snapshot
        finally:
            await db.close()
    snap = asyncio.run(snapshot())
    assert [entry['name'] for entry in snap['required_indicators']] == ['delta_1h']
    assert set(snap['excluded_families']) == {'oi', 'liquidations'}


@pytest.mark.parametrize('existing_catalog', [False, True])
@pytest.mark.parametrize('excluded,allowed', [({'oi': {'reason': 'stored'}}, ['liq_long_volume_1h', 'delta_1h']),
                                               ({}, ['oi_trend_1h', 'liq_long_volume_1h', 'delta_1h']),
                                               (None, ['oi_trend_1h', 'liq_long_volume_1h', 'delta_1h'])])
def test_auto_resume_uses_stored_coverage_policy(tmp_path, monkeypatch, excluded, allowed, existing_catalog):
    from scripts import llm_generator as cli
    from backend.generator.llm_designer.models import LoopSummary, StopReason
    from backend.generator.llm_designer.prompt_builder import PromptBuilder
    from backend.storage.database import Database
    from test_llm_generator_cli_resume import _seed

    monkeypatch.setenv('BINANCE_API_KEY', 'test-only')
    monkeypatch.setenv('BINANCE_API_SECRET', 'test-only')
    path = tmp_path / 'resume.db'
    entries = {'general': [dict(name=name, module='general', type='float', description='')
                           for name in ('oi_trend_1h', 'liq_long_volume_1h', 'delta_1h')]}
    asyncio.run(_seed(path))
    async def seed_snapshot():
        db = Database(str(path))
        await db.connect()
        try:
            snapshot = {} if excluded is None else {'excluded_families': excluded}
            if existing_catalog:
                snapshot['allowed_catalog'] = entries
            await db._conn.execute("UPDATE generator_runs SET catalog_snapshot=? WHERE run_id='r'", (json.dumps(snapshot),))
            await db._conn.commit()
        finally:
            await db.close()
    asyncio.run(seed_snapshot())
    seen = []
    async def run_llm(self, run_config, designer_config, storage, **kwargs):
        PromptBuilder(run_config, designer_config, indicator_registry=object(), data_dir=tmp_path)
        seen.extend(x['name'] for x in run_config.catalog_snapshot['allowed_catalog']['general'])
        return LoopSummary(run_id=run_config.run_id, stop_reason=StopReason.MAX_ITERATIONS)
    monkeypatch.setattr('backend.registry_bootstrap.build_backtest_registry', lambda: (object(), None, None))
    monkeypatch.setattr('backend.generator.engine.GeneratorEngine.run_llm', run_llm)
    monkeypatch.setattr('backend.generator.llm_designer.prompt_builder.build_allowed_catalog_from_registry', lambda **kw: entries)
    monkeypatch.setattr('backend.api.generator_routes.build_allowed_catalog_from_registry', lambda **kw: entries)
    args = cli.build_parser().parse_args(['auto-run', '--run-id', 'r', '--db', str(path), '--resume',
                                          '--data-dir', str(tmp_path), '--output-dir', str(tmp_path), '-q'])
    assert asyncio.run(cli.cmd_auto_run(args)) == 2
    if excluded is None and not existing_catalog:
        allowed = ['delta_1h']  # no stored policy or catalog: check the empty data directory
    assert seen == allowed
