import hashlib
from dataclasses import replace

import pytest

from backend_nautilus.campaign import library
from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.errors import ReportIntegrityError
from backend_nautilus.campaign.library_views import list_library, read_library_yaml
from backend_nautilus.campaign.store import CampaignStore


@pytest.fixture
def context(tmp_path):
    path = tmp_path / 'campaign.db'
    data = b'# exact\r\nname: example\r\nparameters: {}\r\n'
    version = hashlib.sha256(data).hexdigest()
    brief = StrategyBrief(symbol='BTCUSDT', timeframe='15m', directions='both',
                          reference_capital=1000, sizing={}, execution={},
                          is_from='2026-01-01', is_to='2026-02-01',
                          oos_from='2026-02-02', oos_to='2026-03-01',
                          parameters={}, logic='private logic')
    with CampaignStore(str(path)) as store:
        store.ensure_schema()
        library.import_strategy_version(store, 'example', data, version)
        yield store, path, data, version, brief


def test_unconfigured_and_exact_export(context):
    store, _, data, version, _ = context
    result = list_library(store)
    assert result == [{'strategy_id': 'example', 'versions': [
        {'yaml_sha256': version, 'configurations': []}]}]
    assert read_library_yaml(store, strategy_id='example', yaml_sha256=version) == data
    assert library.import_strategy_version(store, 'example', data, version) == version
    assert list_library(store) == result


def test_config_links_are_safe_and_separate(context):
    store, _, _, version, brief = context
    config = library.register_strategy_config(store, version, brief)
    alternate = library.register_strategy_config(store, version, replace(brief, timeframe='1h'))
    store.create_campaign(campaign_id='campaign', candidate_id='candidate', created_at_ms=1,
                          symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
                          is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to)
    library.attach_config_to_candidate(store, config, 'campaign', 'candidate')
    result = list_library(store)
    configs = result[0]['versions'][0]['configurations']
    assert configs == [
        {'config_id': config, 'symbol': 'BTCUSDT', 'primary_timeframe': '15m',
         'entry_cadence': '5m', 'links': [{'campaign_id': 'campaign', 'candidate_id': 'candidate',
                                          'status': 'REQUESTED_UNVERIFIED'}]},
        {'config_id': alternate, 'symbol': 'BTCUSDT', 'primary_timeframe': '1h',
         'entry_cadence': '5m', 'links': []}]
    assert '2026-02-02' not in str(result) and 'private logic' not in str(result)
    assert library.get_strategy_config(store, config)['brief']['timeframe'] == '15m'
    assert library.list_config_candidate_links(store, config)[0]['status'] == 'REQUESTED_UNVERIFIED'


def test_hash_match_is_not_approval(context):
    store, _, _, version, brief = context
    config = library.register_strategy_config(store, version, brief)
    store.create_campaign(campaign_id='c', candidate_id='d', created_at_ms=1,
                          symbol=brief.symbol, brief_json=brief.to_json(), is_from=brief.is_from,
                          is_to=brief.is_to, oos_from=brief.oos_from, oos_to=brief.oos_to,
                          params_json='{}')
    # Synthetic CAS is a non-financial prerequisite, not a pipeline verdict.
    store.mint_candidate(campaign_id='c', candidate_id='d', from_state='IDEA',
                         to_state='MINTED', yaml_sha256=version, ts_ms=2, actor='fixture')
    library.attach_config_to_candidate(store, config, 'c', 'd')
    link = list_library(store)[0]['versions'][0]['configurations'][0]['links'][0]
    assert link == {'campaign_id': 'c', 'candidate_id': 'd', 'status': 'YAML_HASH_MATCH'}


def test_missing_and_refusals_preserve_public_state_and_bytes(context):
    store, path, data, version, _ = context
    before = (list_library(store), store.get_strategy_version(version), path.read_bytes(),
              path.with_name(path.name + '-wal').read_bytes())
    for identity, sha in [('other', version), ('example', '0' * 64)]:
        with pytest.raises(LookupError):
            read_library_yaml(store, strategy_id=identity, yaml_sha256=sha)
    assert (list_library(store), store.get_strategy_version(version), path.read_bytes(),
            path.with_name(path.name + '-wal').read_bytes()) == before
    assert read_library_yaml(store, strategy_id='example', yaml_sha256=version) == data


def test_corrupt_dependencies_fail_closed(context, monkeypatch):
    store, _, _, version, _ = context
    def corrupt(_):
        raise ValueError('corrupt')
    monkeypatch.setattr(store, 'get_strategy_version', corrupt)
    with pytest.raises(ReportIntegrityError):
        list_library(store)
    with pytest.raises(ReportIntegrityError):
        read_library_yaml(store, strategy_id='example', yaml_sha256=version)


def test_snapshot_and_malformed_version_fail_closed(context, monkeypatch):
    store, path, data, version, _ = context
    with CampaignStore(str(path), read_only=True) as reader:
        with reader.read_snapshot():
            assert read_library_yaml(reader, strategy_id='example', yaml_sha256=version) == data
            assert list_library(reader)[0]['strategy_id'] == 'example'
    monkeypatch.setattr(store, 'get_strategy_version', lambda _: {'strategy_id': 'example'})
    with pytest.raises(ReportIntegrityError):
        read_library_yaml(store, strategy_id='example', yaml_sha256=version)


def test_corrupt_config_and_link_are_not_silently_skipped(context, monkeypatch):
    store, _, _, version, brief = context
    config = library.register_strategy_config(store, version, brief)
    def corrupt(*args):
        raise ValueError('private details')
    monkeypatch.setattr(library, 'list_strategy_links', corrupt)
    with pytest.raises(ReportIntegrityError, match='invalid library integrity'):
        list_library(store)
    assert library.get_strategy_config(store, config)['version_id'] == version
