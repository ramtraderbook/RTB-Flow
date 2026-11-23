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


def test_existing_parameters_still_hash():
    assert compute_params_sha256('{"existing": 1}') == compute_params_sha256('{ "existing": 1 }')
