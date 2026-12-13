"""Owner-approved, versioned OOS acceptance policy."""
from __future__ import annotations

import json
import math

from backend_nautilus.campaign.contracts import Verdict

DEFAULT_OOS_POLICY = {'version': 1, 'min_trades': 10, 'min_total_pnl_haircut_exclusive': 0}
POLICY_KEY = 'campaign_oos_policy'


def parse_params(raw, **kwargs):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f'duplicate parameter key: {key}')
            result[key] = value
        return result
    return json.loads(raw, object_pairs_hook=unique, **kwargs)


def validate_strategy_parameters(params):
    if isinstance(params, dict) and POLICY_KEY in params:
        raise ValueError('campaign_oos_policy is reserved for campaign approval')
    return params


def validate_policy(policy):
    if (not isinstance(policy, dict) or set(policy) != set(DEFAULT_OOS_POLICY)
            or type(policy['version']) is not int or policy['version'] != 1
            or type(policy['min_trades']) is not int or policy['min_trades'] != 10
            or type(policy['min_total_pnl_haircut_exclusive']) not in (int, float)
            or policy['min_total_pnl_haircut_exclusive'] != 0):
        raise ValueError('invalid oos policy: version 1 requires min_trades=10 and min_total_pnl_haircut_exclusive=0')
    return dict(policy)


def strategy_parameters(approved_params):
    """Project approved strategy parameters without the campaign-only policy."""
    if not isinstance(approved_params, dict):
        raise ValueError('approved parameters must be an object')
    return {key: value for key, value in approved_params.items() if key != POLICY_KEY}


def require_policy(params):
    if not isinstance(params, dict) or POLICY_KEY not in params:
        raise ValueError('oos policy is required for new parameter approval')
    return validate_policy(params[POLICY_KEY])


def resolve_policy(store, campaign_id, candidate_id):
    from backend_nautilus.campaign.authoring import compute_params_sha256
    from backend_nautilus.campaign.errors import InvalidApprovedParametersError
    row = store.get_candidate_full(candidate_id)
    if row is None or row['campaign_id'] != campaign_id:
        raise ValueError('oos policy candidate unavailable')
    raw = row['params_json']
    if raw is None:
        if row['approved_params_sha256'] is not None or row['owner_approval_ts_ms'] is not None:
            raise ValueError('oos policy approval binding incomplete')
        return None
    try:
        params = parse_params(raw)
        if not isinstance(params, dict):
            raise ValueError('parameters are not an object')
        if row['owner_approval_ts_ms'] is None or compute_params_sha256(raw) != row['approved_params_sha256']:
            raise ValueError('approval hash mismatch')
        return validate_policy(params[POLICY_KEY]) if POLICY_KEY in params else None
    except (TypeError, ValueError, InvalidApprovedParametersError) as exc:
        raise ValueError(f'invalid oos policy or approval binding: {exc}') from exc


def floor_verdict(policy, metrics):
    count, pnl = metrics.get('total_trades'), metrics.get('total_pnl_haircut')
    try:
        valid = type(count) is int and count >= 0 and type(pnl) in (int, float) and math.isfinite(pnl)
    except OverflowError:
        valid = False
    if not valid:
        return Verdict.ENGINE_ERROR, 'invalid oos total_trades or total_pnl_haircut'
    if count < policy['min_trades']:
        return Verdict.INCONCLUSIVE, 'oos trade count below minimum'
    if pnl <= policy['min_total_pnl_haircut_exclusive']:
        return Verdict.FAIL, 'oos haircut pnl not positive'
    return Verdict.PASS, 'oos policy passed'
