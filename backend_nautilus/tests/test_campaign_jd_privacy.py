import pytest

from backend_nautilus.campaign.public_redaction import redact_reserved
from backend_nautilus.campaign.reporting import _public_details
from backend_nautilus.campaign.performance import _breakdowns


def test_reserved_redaction_rejects_bytes():
    with pytest.raises(ValueError):
        redact_reserved({'reason': b'20260501'}, '2026-05-01', '2026-05-31')


def test_nested_details_and_companions_are_opaque():
    result = _public_details({'session_snapshot_path': '/private/snapshot', 'latency': {'details': {'reason': '/private/receipt'}}, 'gate_status': '/private/status'}, 'paper', 'FAIL')
    assert '/private' not in str(result)
    for value in ['/private/path', ['secret'], {'equity': {'sha256': '/private/path'}}, {'equity': {}}]:
        result = _public_details({'companion_artifacts': value}, 'oos', 'ENGINE_ERROR')
        assert result['companion_artifacts'] == {}
    digest = 'a' * 64
    assert _public_details({'companion_artifacts': {'equity': {'sha256': digest}}}, 'oos', 'PASS')['companion_artifacts']['equity']['sha256'] == digest


def test_typed_sensitivity_projection_preserves_safe_evidence_only():
    digest = 'b' * 64
    details = {'criteria': {'dsr': {'status': 'PASS', 'value': 0.9, 'bound': 0.8,
                                    'unknown': '/private/nested'},
                            'unexpected': {'value': 999}},
               'oat': {'criterion': 'distribution-v1', 'verdict': 'PASS', 'profitable_fraction': 0.75,
                       'median_pnl': 3.5, 'points': [{'point_id': 'p0001', 'parameter': 'cooldown_seconds',
                                                     'value': 20, 'pnl': 4, 'robust': True, 'status': 'VALID',
                                                     'diagnostic': '/private/point'},
                                                    {'point_id': '/private/id', 'parameter': '/private/param',
                                                     'value': '/private/value', 'robust': 'yes', 'status': '/private/status'}]},
               'companion_artifacts': {'equity': {'sha256': digest}}}
    result = _public_details(details, 'sensitivity', 'PASS')
    assert result['criteria'] == {'dsr': {'status': 'PASS', 'value': 0.9, 'bound': 0.8}}
    assert result['oat']['profitable_fraction'] == 0.75 and result['oat']['median_pnl'] == 3.5
    assert result['oat']['points'] == [{'point_id': 'p0001', 'parameter': 'cooldown_seconds', 'value': 20,
                                        'pnl': 4, 'robust': True, 'status': 'VALID'}, {}]
    assert 'companion_artifacts' not in result and '/private' not in str(result)


def test_public_approval_links_are_typed_and_opaque():
    digest = 'c' * 64
    details = {'evidence_links': {'paper': {'id': 7, 'sha256': digest, 'verdict': 'PASS', 'path': '/private'},
                                  'replay': {'id': True, 'sha256': '/private', 'verdict': '/private'},
                                  '/private': {'id': 99}}}
    result = _public_details(details, 'approved_for_real', 'PASS')
    assert result == {'evidence_links': {'paper': {'id': 7, 'sha256': digest, 'verdict': 'PASS'}, 'replay': {}}}


def test_breakdown_drops_arbitrary_keys():
    result = _breakdowns({'by_exit_reason': {'stop_loss': {'count': 2, '/private/path': 3}}})
    assert result['by_exit_reason']['stop_loss'] == {'count': 2}
