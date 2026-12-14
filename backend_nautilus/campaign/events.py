"""Allowlisted operational event payloads; never persist arbitrary output."""

from backend_nautilus.campaign.states import CampaignState

_FIELDS = {
    'campaign_started': {'version'},
    'stage_started': {'attempt'},
    'stage_transition': {'from_state', 'to_state'},
    'verdict': {'verdict', 'gate_result_id'},
    'engine_error': {'verdict', 'gate_result_id'},
    'stall_detected': {'attempt', 'status', 'reasons', 'uncertainty', 'policy_version'},
    'stall_cleared': {'attempt', 'cause', 'policy_version'},
}
_DIAGNOSTICS = {'lease_expired', 'heartbeat_expired', 'deadline_exceeded', 'stage_budget_exceeded',
                'invalid_created_at_ms', 'invalid_heartbeat_at_ms', 'invalid_lease_expires_at_ms',
                'invalid_deadline_at_ms', 'clock_or_timestamp_in_future',
                'heartbeat_policy_missing', 'stage_budget_missing'}


def project_payload(kind, payload):
    """Project legacy payloads field-by-field; never return unknown values."""
    if kind not in _FIELDS or not isinstance(payload, dict):
        return {}
    result = {}
    for key in _FIELDS[kind] & payload.keys():
        value = payload[key]
        try:
            validate_payload(kind, {key: value})
        except (ValueError, TypeError):
            continue
        result[key] = value
    return result


def validate_payload(kind, payload):
    if kind not in _FIELDS or not isinstance(payload, dict) or set(payload) - _FIELDS[kind]:
        raise ValueError('invalid event payload')
    states = {state.value for state in CampaignState}
    for key, value in payload.items():
        if key in ('attempt', 'version', 'policy_version', 'gate_result_id'):
            if type(value) is not int or value < 0:
                raise ValueError('invalid event payload')
        elif key in ('from_state', 'to_state'):
            if value not in states:
                raise ValueError('invalid event payload')
        elif key == 'verdict':
            if value not in ('PASS', 'FAIL', 'INCONCLUSIVE', 'ENGINE_ERROR', 'UNKNOWN'):
                raise ValueError('invalid event payload')
        elif key in ('reasons', 'uncertainty'):
            if not isinstance(value, list) or any(v not in _DIAGNOSTICS for v in value):
                raise ValueError('invalid event payload')
        elif key == 'status':
            if value not in ('stalled', 'uncertain'):
                raise ValueError('invalid event payload')
        elif key == 'cause':
            if value not in ('run_finished', 'conditions_absent'):
                raise ValueError('invalid event payload')
