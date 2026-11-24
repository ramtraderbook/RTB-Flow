import hashlib
import json

import pytest

from backend_nautilus.campaign import library
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.errors import AcceptanceExamplesContentMismatch
from backend_nautilus.campaign.semantic_inputs import load_semantic_inputs
from backend_nautilus.campaign.store import CampaignStore


def test_optimization_wrapper_accepts_job_manager_suffix(monkeypatch):
    import sys
    from scripts import run_campaign_optimization as wrapper
    seen = []
    monkeypatch.setattr(wrapper, 'execute', lambda args: seen.append(args) or 0)
    monkeypatch.setattr(sys, 'argv', ['run_campaign_optimization.py', '--yaml', 'base.yaml',
        '--opt-json', '{}', '--is-from', '2024-01-01', '--is-to', '2024-02-01',
        '--out-dir', 'out', '--output', 'scratch.json', '--yes'])
    assert wrapper.main() == 0
    assert seen[0].out_dir == 'out'


def test_promoted_candidate_accepts_only_audited_base_examples(tmp_path):
    db = str(tmp_path / 'campaign.db')
    base = b'name: example\nparameters: {}\nstop_loss: 1\n'
    winner = base.replace(b'stop_loss: 1', b'stop_loss: 2')
    digest = lambda value: hashlib.sha256(value).hexdigest()
    brief = StrategyBrief(symbol='BTCUSDT', timeframe='5m', directions='both',
        reference_capital=1000, sizing={}, execution={}, is_from='2024-01-01',
        is_to='2024-02-01', oos_from='2024-03-01', oos_to='2024-04-01',
        parameters={}, logic='test')
    with CampaignStore(db) as store:
        store.ensure_schema()
        version = library.import_strategy_version(store, 'strategy', base, digest(base))
        config = library.register_strategy_config(store, version, brief)
        store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
            symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
            is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to,
            approved_params_sha256='approved', owner_approval_ts_ms=1)
        library.attach_config_to_candidate(store, config, 'c', 'd')
        payload = {'schema_version': 1, 'meta': {'strategy_yaml_sha256': version,
            'generated_at': '2024-01-01T00:00:00Z'}, 'examples': [{'example_id': 'e',
            'window': {'from': '2024-01-01T00:00:00Z', 'to': '2024-01-02T00:00:00Z'},
            'expectation': 'no_signal'}]}
        def load():
            return load_semantic_inputs(store, campaign_id='c', candidate_id='d',
                path='examples.json', expected_yaml_sha256=digest(winner),
                read_bytes=lambda _: json.dumps(payload).encode())
        with pytest.raises(AcceptanceExamplesContentMismatch):
            load()
        library.promote_optimized_version(store, campaign_id='c', candidate_id='d',
            expected_config_id=config, new_yaml_bytes=winner, new_yaml_sha256=digest(winner),
            expected_state='IDEA', expected_approved_params_sha256='approved')
        result = load()
        assert result.examples_file.strategy_yaml_sha256 == version
        assert result.examples_bound_to == 'base'
        assert result.promoted_from == version
        payload['meta']['strategy_yaml_sha256'] = '0' * 64
        with pytest.raises(AcceptanceExamplesContentMismatch):
            load()
