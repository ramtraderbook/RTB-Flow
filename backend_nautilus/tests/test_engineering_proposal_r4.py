import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

from backend_nautilus.campaign.authoring import StrategyBrief, compute_params_sha256
from backend_nautilus.campaign.library import _config_id
from backend_nautilus.tests import _engineering_proposal_r4 as proposal


def inputs():
    path = Path(__file__).parent / 'fixtures/campaign_engineering/generate_fixture_r4.py'
    spec = importlib.util.spec_from_file_location('synthetic_r4', path)
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    raw = fixture.base._yaml([('2026-07-26', 1785024000000, 50000.0, 'win', 1785024300000)])
    axis = {'take_profit.value': {'step': .01, 'n_steps': 1, 'min': .54, 'max': .56}}
    manifest = {'yaml_sha256': hashlib.sha256(raw).hexdigest(), 'fixture': fixture.NAME,
                'promotable': False, 'optimization': {'parameters': axis, 'max_points': 3, 'shortlist_k': 2, 'min_trades': 20},
                'oat': {'parameters': axis, 'max_points': 3}}
    params = {'optimization': {'old': 1}, 'oat': {'old': 2}, 'other': {'unchanged': 3}}
    brief = dict(symbol='BTCUSDT', timeframe='5m', directions='long', reference_capital=1000,
                 sizing={}, execution={}, is_from='2026-07-25', is_to='2026-08-31',
                 oos_from='2026-09-01', oos_to='2026-09-30', parameters={}, logic='old')
    return params, brief, manifest, raw


def test_construct_grid_hashes_and_preservation():
    params, brief, manifest, raw = inputs()
    originals = copy.deepcopy((params, brief, manifest))
    result = proposal.construct(params, brief, manifest, raw)
    assert (params, brief, manifest) == originals
    assert result['params'] == {**params, 'optimization': manifest['optimization'], 'oat': manifest['oat']}
    assert {k: v for k, v in result['brief'].items() if k != 'logic'} == {k: v for k, v in brief.items() if k != 'logic'}
    assert result['brief']['logic'].startswith('[b12-engineering; NON-PROMOTABLE]')
    assert [yaml.safe_load(result['variants'][p])['take_profit']['value'] for p in ('p0000', 'p0001', 'p0002')] == [.55, .54, .56]
    assert result['hashes']['yaml_sha256'] == hashlib.sha256(raw).hexdigest()
    assert result['hashes']['params_sha256'] == compute_params_sha256(json.dumps(result['params']))
    assert result['hashes']['config_id'] == _config_id(result['hashes']['yaml_sha256'], StrategyBrief(**result['brief']).to_json())


def test_refuses_bad_bindings_and_nonempty_parameters():
    params, brief, manifest, raw = inputs()
    for bad_brief, bad_manifest in [({**brief, 'parameters': {'x': 1}}, manifest), (brief, {**manifest, 'yaml_sha256': '0' * 64}), (brief, {**manifest, 'promotable': True})]:
        with pytest.raises(ValueError):
            proposal.construct(params, bad_brief, bad_manifest, raw)


def test_write_new_only_and_preserve_existing(tmp_path):
    params, brief, manifest, raw = inputs()
    result = proposal.construct(params, brief, manifest, raw)
    proposal.write_proposal(tmp_path, result)
    before = {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    assert {p.as_posix() for p in before} == {'params.json', 'brief.json', 'p0001/engineering_fixture_b12_r4_nonpromotable.yaml', 'p0002/engineering_fixture_b12_r4_nonpromotable.yaml'}
    with pytest.raises(FileExistsError):
        proposal.write_proposal(tmp_path, result)
    assert before == {p.relative_to(tmp_path): p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
