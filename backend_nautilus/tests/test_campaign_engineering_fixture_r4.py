"""Synthetic-only tests for the isolated, hindsight-labelled r4 fixture."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PATH = ROOT / 'backend_nautilus/tests/fixtures/campaign_engineering/generate_fixture_r4.py'


def generator():
    spec = importlib.util.spec_from_file_location('fixture_r4', PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def pool(fixture):
    rows = []
    for index, day in enumerate(fixture.base._dates()):
        for slot in range(5):
            stamp = index * 86400000 + slot * 3600000
            rows.append((day.isoformat(), stamp, float(50000 + index * 10 + slot), 'win', stamp + 300000))
        stamp = index * 86400000 + 7 * 3600000
        rows.append((day.isoformat(), stamp, 80000. + index, 'loss', stamp + 300000))
    return rows


def test_select_balanced_windows_and_reserves_quiet_day():
    fixture = generator()
    selected = fixture.select(pool(fixture))
    assert fixture.select(pool(fixture)) == selected
    assert all(row[3] in ('win', 'loss') for row in selected)
    assert not any(row[0] == fixture.base.WINDOW_START for row in selected)
    for kind, start, end in fixture.windows():
        rows = [row for row in selected if start <= row[0] <= end]
        assert len(rows) >= (24 if kind == 'train' else 12)
        assert len({row[0] for row in rows}) >= 3
    assert max(sum(row[0] == day.isoformat() for row in selected) for day in fixture.base._dates()) <= 6


def test_earliest_exit_and_spacing():
    fixture = generator()
    day = list(fixture.base._dates())[1].isoformat()
    rows = [r for r in pool(fixture) if not (r[0] == day and r[1] == 86400000)]
    rows += [(day, 86400000 + 100000, 70001., 'win', 86400000 + 900000),
             (day, 86400000 + 200000, 70002., 'win', 86400000 + 600000),
             (day, 86400000 + 300000, 70003., 'win', 86400000 + 600000)]
    chosen = fixture.select(rows)
    assert any(r[2] == 70003. for r in chosen)
    assert not any(r[2] in (70001., 70002.) for r in chosen)
    assert all(b[1] >= a[4] + 600000 for a, b in zip(chosen, chosen[1:]))


def test_train_losses_and_meaningful_grid():
    fixture = generator()
    rows = pool(fixture)
    selected = fixture.select(rows)
    assert all(any(start <= r[0] <= end and r[3] == 'loss' for r in selected)
               for kind, start, end in fixture.windows() if kind == 'train')
    import json
    import yaml
    from backend_nautilus.campaign.optimization_policy import validate_declaration
    from backend_nautilus.analysis.optimization_grid import build_grid_plan
    from backend_nautilus.analysis.sensitivity_oat import build_oat_plan
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    artifacts = fixture._artifacts(selected)
    doc = yaml.safe_load(artifacts[fixture.NAME + '.yaml'])
    manifest = json.loads(artifacts['input_manifest.json'])
    assert doc['take_profit']['value'] == .55 and doc['stop_loss']['value'] == .4
    assert '10 minutes' in ' '.join(manifest['limitations'])
    declaration = validate_declaration(manifest['optimization'], for_approval=True)
    for build, config in ((build_grid_plan, declaration), (build_oat_plan, manifest['oat'])):
        _, variants = build(artifacts[fixture.NAME + '.yaml'], config['parameters'], config['max_points'], load_strategy=parse_strategy_dict)
        assert sorted(yaml.safe_load(v)['take_profit']['value'] for v in variants.values()) == [.54, .55, .56]


def test_geometry_and_approved_parameters():
    fixture = generator()
    from backend_nautilus.analysis.wfo.purged_folds import generate_folds
    from backend_nautilus.campaign.true_wfo import folds
    fixed = generate_folds(fixture.base.WINDOW_START, fixture.base.WINDOW_END, k_folds=3,
                           is_days=14, oos_days=7, purge_days=1, embargo_days=1)
    true = folds(fixture.base.WINDOW_START, fixture.base.WINDOW_END, purge_days=1, embargo_days=1)
    expected = [(kind, start, end) for fold in (*fixed, *true)
                for kind, start, end in (('train', fold.is_from, fold.is_to), ('forward', fold.oos_from, fold.oos_to))]
    assert fixture.windows() == expected
    assert fixture.base.OPTIMIZATION['min_trades'] == 20
    assert fixture.base.TRUE_WFO['budget_margin'] == 0.2


def test_synthetic_generation_loaders_and_idempotence(tmp_path, monkeypatch):
    fixture = generator()
    monkeypatch.setattr(fixture.base, '_load_minutes', lambda root: None)
    monkeypatch.setattr(fixture.base, '_candidates', lambda frame: pool(fixture))
    result = fixture.generate(tmp_path)
    before = {p.name: p.read_bytes() for p in (tmp_path / fixture.OUTPUT_RELATIVE).iterdir()}
    checked = fixture.check(tmp_path)
    assert checked['yaml_sha256'] == result['yaml_sha256']
    assert len(checked['windows']) == 12
    assert 'no actual signal count' in checked['evidence']
    assert fixture.generate(tmp_path) == result
    assert before == {p.name: p.read_bytes() for p in (tmp_path / fixture.OUTPUT_RELATIVE).iterdir()}


def test_underfilled_pool_fails_closed():
    fixture = generator()
    with pytest.raises(RuntimeError, match='underfilled'):
        fixture.select(pool(fixture)[:5])


def dense_pool(fixture):
    rows = []
    for index, day in enumerate(fixture.base._dates()):
        for slot in range(8):
            stamp = index * 86400000 + slot * 7200000
            rows.append((day.isoformat(), stamp, float(50000 + index * 10 + slot), 'win', stamp + 300000))
        for slot in range(5):
            stamp = index * 86400000 + (slot * 2 + 1) * 3600000
            rows.append((day.isoformat(), stamp, float(80000 + index * 10 + slot), 'loss', stamp + 300000))
    return rows


def test_balanced_selection_and_immutable_separate_output(tmp_path, monkeypatch):
    import json
    fixture = generator()
    rows = dense_pool(fixture)
    monkeypatch.setattr(fixture.base, '_load_minutes', lambda root: None)
    monkeypatch.setattr(fixture.base, '_candidates', lambda frame: rows)
    original = fixture.generate(tmp_path)
    original_bytes = {p.name: p.read_bytes() for p in (tmp_path / fixture.OUTPUT_RELATIVE).iterdir()}
    result = fixture.generate(tmp_path, balanced=True)
    assert Path(result['yaml']).parent == tmp_path / fixture.BALANCED_OUTPUT_RELATIVE
    assert fixture.generate(tmp_path, balanced=True) == result
    assert fixture.check(tmp_path, balanced=True)['yaml_sha256'] == result['yaml_sha256']
    assert fixture.check(tmp_path)['yaml_sha256'] == original['yaml_sha256']
    assert original_bytes == {p.name: p.read_bytes() for p in (tmp_path / fixture.OUTPUT_RELATIVE).iterdir()}
    selected = fixture.select_balanced(rows)
    true = fixture.windows()[6:]
    first_train, first_forward, second_train, last_forward = true[0], true[1], true[2], true[5]
    inside = lambda row, window: window[1] <= row[0] <= window[2]
    train = [r for r in selected if inside(r, first_train)]
    assert sum(r[3] == 'win' for r in train) == 20
    assert sum(r[3] == 'loss' for r in train) == 5
    train_days = {r[0] for r in train if r[3] == 'win'}
    assert len(train_days) >= 5
    assert max(sum(r[0] == day and r[3] == 'win' for r in train) for day in train_days) - min(sum(r[0] == day and r[3] == 'win' for r in train) for day in train_days) <= 1
    assert any(r[3] == 'loss' and inside(r, second_train) for r in train)
    assert {r for r in fixture.select(rows) if r[3] == 'win' and inside(r, first_forward)} <= set(selected)
    assert len([r for r in selected if inside(r, last_forward)]) >= 30
    fixed_second, fixed_third = fixture.windows()[3], fixture.windows()[5]
    assert abs(sum(inside(r, fixed_second) for r in selected) - sum(inside(r, fixed_third) for r in selected)) <= 7
    assert all(sum(r[0] == day and r[3] == 'win' for r in selected) <= (6 if last_forward[1] <= day <= last_forward[2] else 5)
               for day in {r[0] for r in selected} if not first_forward[1] <= day <= first_forward[2])
    assert all(b[1] >= a[4] + 600000 for a, b in zip(selected, selected[1:]))
    for kind, start, end in fixture.windows():
        group = [r for r in selected if start <= r[0] <= end]
        assert len(group) >= (24 if kind == 'train' else 12)
        assert kind != 'train' or any(r[3] == 'loss' for r in group)
    manifest = json.loads(Path(result['manifest']).read_text())
    assert 'take_profit.value' in ' '.join(manifest['assumptions'])
    assert '10 minutes' in ' '.join(manifest['limitations'])
    assert 'delta_ratio' not in manifest['optimization']['parameters']
    Path(result['manifest']).write_bytes(b'changed')
    with pytest.raises(RuntimeError, match='refusing'):
        fixture.generate(tmp_path, balanced=True)
    assert Path(result['manifest']).read_bytes() == b'changed'


def test_balanced_cli_dispatch(monkeypatch, capsys):
    import sys
    fixture = generator()
    monkeypatch.setattr(fixture.base, '_checkout', lambda: Path('synthetic'))
    monkeypatch.setattr(fixture, 'generate', lambda root, *, balanced: {'mode': 'generate', 'balanced': balanced})
    monkeypatch.setattr(fixture, 'check', lambda root, *, balanced: {'mode': 'check', 'balanced': balanced})
    for args, expected in ((['--balanced'], 'generate'), (['--balanced', '--check'], 'check'), ([], 'generate')):
        monkeypatch.setattr(sys, 'argv', ['fixture'] + args)
        fixture.main()
        import json
        assert json.loads(capsys.readouterr().out) == {'mode': expected, 'balanced': '--balanced' in args}


def test_output_does_not_replace_existing_bytes(tmp_path, monkeypatch):
    fixture = generator()
    picks = fixture.select(pool(fixture))
    monkeypatch.setattr(fixture.base, '_load_minutes', lambda root: None)
    monkeypatch.setattr(fixture.base, '_candidates', lambda frame: picks)
    output = tmp_path / fixture.OUTPUT_RELATIVE
    output.mkdir(parents=True)
    existing = output / (fixture.NAME + '.yaml')
    existing.write_bytes(b'preserve me')
    with pytest.raises(RuntimeError, match='refusing'):
        fixture.generate(tmp_path)
    assert existing.read_bytes() == b'preserve me'
    assert list(output.iterdir()) == [existing]
