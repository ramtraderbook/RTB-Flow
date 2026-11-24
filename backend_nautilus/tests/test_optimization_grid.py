import pytest
import yaml

from backend_nautilus.analysis.optimization_grid import build_grid_plan


def load(value):
    return value


def test_grid_cross_product_base_first():
    source = b'a: 2\nb: 3\n'
    plan, files = build_grid_plan(source, {'a': {'step': 1, 'n_steps': 1}, 'b': {'step': 1, 'n_steps': 1}}, 9, load_strategy=load)
    assert len(plan['points']) == 9
    assert [(yaml.safe_load(files[p['point_id']])['a'], yaml.safe_load(files[p['point_id']])['b']) for p in plan['points']] == [(2, 3), (1, 2), (1, 3), (1, 4), (2, 2), (2, 4), (3, 2), (3, 3), (3, 4)]
    assert plan['version'] == 'grid-v1'


def test_grid_refuses_budget_bounds_and_identical():
    source = b'a: 2\n'
    with pytest.raises(ValueError):
        build_grid_plan(source, {'a': {'step': 1, 'n_steps': 1}}, 2, load_strategy=load)
    with pytest.raises(ValueError):
        build_grid_plan(source, {'a': {'step': 1, 'n_steps': 1, 'min': 2}}, 3, load_strategy=load)
    with pytest.raises(ValueError):
        build_grid_plan(source, {'a': {'step': 1, 'n_steps': 1}}, 3, load_strategy=lambda value: 1)
