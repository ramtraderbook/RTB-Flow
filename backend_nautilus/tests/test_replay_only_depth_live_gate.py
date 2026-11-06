"""Gate público del CLI: rechazo previo a cualquier arranque, sin red ni trading."""
import sys
from unittest.mock import Mock

import pytest
import yaml

import scripts.run_live_nautilus as runner
from backend_nautilus.tests.test_run_live_layering_wiring import _LAYERING_STRATEGY_YAML


FAMILIES = [
    ('pulling_dominant', 'PullingActor'),
    ('spoofing_detected', 'SpoofingActor'),
    ('flipping_detected', 'FlippingActor'),
    ('ltht_count_bid', 'LTHTActor'),
    ('passive_absorption_active', 'PassiveAbsorptionActor'),
    ('pay_up_detected', 'PayMovementActor'),
    ('refreshing_active', 'RefreshingActor'),
]


@pytest.mark.parametrize('key,actor_name', FAMILIES)
@pytest.mark.parametrize('override', [False, True])
@pytest.mark.parametrize('lane', [[], ['--testnet-exec'], ['--real'], ['--mainnet-exec']])
def test_cli_rejects_new_detectors_before_live_startup(tmp_path, monkeypatch, capsys,
                                                     key, actor_name, override, lane):
    strategy = tmp_path / 'probe.yaml'
    strategy.write_text(_LAYERING_STRATEGY_YAML.replace('layering_signal', key), encoding='utf-8')
    before = strategy.read_bytes()
    monkeypatch.setattr(runner, '_load_dotenv', lambda root: None)
    boundary = Mock(side_effect=AssertionError('crossed live startup boundary'))
    monkeypatch.setattr(runner, '_check_live_feed_coverage', boundary)
    monkeypatch.delenv('RTB_STRICT_LIVE_FEED_COVERAGE', raising=False)
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'probe',
        '--strategies-dir', str(tmp_path), '--session-id', 'isolated-gate-probe',
        *lane, *(['--allow-screening-depth-live'] if override else [])])
    with pytest.raises(SystemExit) as failure:
        runner.main()
    assert failure.value.code == 2
    out = capsys.readouterr()
    assert out.out == ''
    family = ('PassiveAbsorption/PayMovement' if actor_name in
              ('PassiveAbsorptionActor', 'PayMovementActor') else 'Pulling/Spoofing/Flipping/LTHT')
    if actor_name == 'RefreshingActor':
        family = 'Refreshing indicators'
    assert out.err == (
        f'ERROR: replay-only depth actors cannot run live: {actor_name}. '
        f'{family} remain SCREENING-only; '
        '--allow-screening-depth-live applies to LayeringActor only.\n'
    )
    boundary.assert_not_called()
    assert strategy.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ['probe.yaml']


def test_layering_still_reaches_existing_live_preflight(tmp_path, monkeypatch):
    (tmp_path / 'probe.yaml').write_text(_LAYERING_STRATEGY_YAML, encoding='utf-8')
    monkeypatch.setattr(runner, '_load_dotenv', lambda root: None)
    boundary = Mock(side_effect=RuntimeError('existing live preflight'))
    monkeypatch.setattr(runner, '_check_live_feed_coverage', boundary)
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'probe',
        '--strategies-dir', str(tmp_path)])
    with pytest.raises(RuntimeError, match='existing live preflight'):
        runner.main()
    boundary.assert_called_once()


@pytest.mark.parametrize('key,actor_name', FAMILIES)
def test_optional_detector_cannot_use_layering_override(tmp_path, monkeypatch, capsys, key, actor_name):
    data = yaml.safe_load(_LAYERING_STRATEGY_YAML)
    raw = dict(data['required_conditions'][0], indicator=key)
    data['optional_conditions'] = {'min_required': 0, 'conditions': [raw]}
    path = tmp_path / 'probe.yaml'
    path.write_text(yaml.safe_dump(data), encoding='utf-8')
    before = path.read_bytes()
    monkeypatch.setattr(runner, '_load_dotenv', lambda root: None)
    boundary = Mock(side_effect=AssertionError('crossed live startup boundary'))
    monkeypatch.setattr(runner, '_check_live_feed_coverage', boundary)
    monkeypatch.setattr(sys, 'argv', ['run_live_nautilus.py', '--strategy', 'probe',
        '--strategies-dir', str(tmp_path), '--allow-screening-depth-live'])
    with pytest.raises(SystemExit) as failure:
        runner.main()
    assert failure.value.code == 2
    out = capsys.readouterr()
    assert out.out == ''
    family = ('PassiveAbsorption/PayMovement' if actor_name in
              ('PassiveAbsorptionActor', 'PayMovementActor') else 'Pulling/Spoofing/Flipping/LTHT')
    if actor_name == 'RefreshingActor':
        family = 'Refreshing indicators'
    assert out.err == (f'ERROR: replay-only depth actors cannot run live: {actor_name}. '
        f'{family} remain SCREENING-only; '
        '--allow-screening-depth-live applies to LayeringActor only.\n')
    boundary.assert_not_called()
    assert path.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ['probe.yaml']
