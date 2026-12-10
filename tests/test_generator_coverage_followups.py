"""Feed coverage is also enforced when building CLI run prompts."""
from unittest.mock import patch

from test_llm_nautilus_dispatch import _make_minimal_run_config, _make_minimal_designer_config


def test_only_warmup_oi_gap_excludes_family(tmp_path):
    from datetime import date, datetime, timedelta, timezone
    import pandas as pd
    from backend.api.generator_routes import _feed_exclusions
    start = date(2026, 3, 1)
    folder = tmp_path / 'btcusdt' / 'oi_history'
    folder.mkdir(parents=True)
    missing = start - timedelta(days=30)
    for i in range(61):
        day = start - timedelta(days=i)
        if day == missing:
            continue
        timestamp = int(datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
        pd.DataFrame({'timestamp': [timestamp], 'sum_open_interest': [100.]}).to_parquet(folder / f'{day}.parquet')
    excluded = _feed_exclusions(tmp_path, start.isoformat(), start.isoformat())
    assert excluded['oi']['missing_count'] == 1
    assert excluded['oi']['first_missing'] == missing.isoformat()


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
