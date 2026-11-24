import json

import pytest

from backend_nautilus.campaign.authoring import compute_params_sha256
from backend_nautilus.campaign.errors import InvalidApprovedParametersError


@pytest.mark.parametrize('oat', [None, {}, {'parameters': {}},
    {'parameters': {'x': {'step': 0, 'n_steps': 1}}},
    {'parameters': {'x': {'step': 1, 'n_steps': True}}},
    {'parameters': {'x': {'step': 1, 'n_steps': 1, 'extra': 2}}},
    {'parameters': {'x': {'step': 1, 'n_steps': 1}}, 'max_points': 0}])
def test_malformed_oat_rejected(oat):
    with pytest.raises(InvalidApprovedParametersError):
        compute_params_sha256(json.dumps({'oat': oat}))


@pytest.mark.parametrize('criterion,extra,valid', [
    ('distribution-v1', {}, True),
    ('distribution-v1', {'min_profitable_fraction': 0.8, 'min_median_retention': 0.5}, True),
    ('distribution-v1', {'min_profitable_fraction': True}, False),
    ('distribution-v1', {'min_median_retention': 1.1}, False),
    ('retention-v1', {'min_median_retention': 0.5}, False),
    ('unknown', {}, False),
])
def test_distribution_declaration(criterion, extra, valid):
    declaration = {'parameters': {'x': {'step': 1, 'n_steps': 1}}, 'criterion': criterion, **extra}
    if valid:
        assert compute_params_sha256(json.dumps({'oat': declaration}))
    else:
        with pytest.raises(InvalidApprovedParametersError):
            compute_params_sha256(json.dumps({'oat': declaration}))


@pytest.mark.parametrize('axis', ['parameters', 'parameters.x', 'parameters.0.value'])
def test_optimization_must_not_change_approved_parameters(axis):
    declaration = {'parameters': {axis: {'step': 1, 'n_steps': 1}}}
    with pytest.raises(InvalidApprovedParametersError):
        compute_params_sha256(json.dumps({'optimization': declaration}))


def test_optimization_declaration_validated():
    with pytest.raises(InvalidApprovedParametersError):
        compute_params_sha256(json.dumps({'optimization': {'parameters': {'stop_loss.value': {'step': 0, 'n_steps': 1}}}}))
    assert compute_params_sha256(json.dumps({'optimization': {'parameters': {'stop_loss.value': {'step': 1, 'n_steps': 1}}}}))


def test_existing_parameters_still_hash():
    assert compute_params_sha256('{"existing": 1}') == compute_params_sha256('{ "existing": 1 }')
