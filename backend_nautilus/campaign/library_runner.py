"""One library-bound pre-mint step; no execution lease or post-mint work."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable

import yaml

from backend_nautilus.approval.bridge import (
    read_verified_staged_yaml, stage_validated_yaml, validate_staging_input,
)
from backend_nautilus.campaign.authoring import compute_params_sha256
from backend_nautilus.campaign.library import (
    get_config_candidate_link, get_strategy_config, validate_strategy_version,
)
from backend_nautilus.campaign.pre_mint import advance_pre_mint_step
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore


def staged_strategy_name(config_id: str, campaign_id: str, candidate_id: str) -> str:
    """Derive the stable, path-safe staging name for a linked candidate."""
    return 'campaign_' + hashlib.sha256(
        json.dumps([config_id, campaign_id, candidate_id], ensure_ascii=True).encode('utf-8')
    ).hexdigest()


def advance_library_step(
    store: CampaignStore, *, config_id: str, campaign_id: str, candidate_id: str,
    staging_root: str | Path, now_ms: int, actor: str, smoke_results_dir: str,
    acceptance_examples: Any, static_gate: Any, smoke_gate: Any, semantic_gate: Any,
    driver_factory: Callable[..., Any] | None = None,
    claim_for: Callable[[CampaignState], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Resolve an existing association and advance at most one pre-mint step."""
    link = get_config_candidate_link(store, config_id, candidate_id)
    if link is None or link['campaign_id'] != campaign_id:
        raise ValueError('candidate is not linked to the requested campaign and configuration')
    config = get_strategy_config(store, config_id)
    if config is None:
        raise ValueError('configuration not found')
    version = store.get_strategy_version(config['version_id'])
    if version is None:
        raise ValueError('version not found')
    data = version['yaml_bytes']
    validate_strategy_version(version['strategy_id'], data, config['version_id'])
    document = yaml.safe_load(data)
    candidate = store.get_candidate_full(candidate_id)
    if candidate is None or candidate['campaign_id'] != campaign_id:
        raise ValueError('candidate identity mismatch')
    state = CampaignState(candidate['state'])
    active = {CampaignState.IDEA, CampaignState.GENERATED,
              CampaignState.STATIC_VALIDATED, CampaignState.SMOKE_PASSED,
              CampaignState.SEMANTIC_VERIFIED}
    if state not in active:
        return {'status': 'CONTROL', 'state': state.value, 'downstream_calls': 0}

    if state == CampaignState.SEMANTIC_VERIFIED:
        params = candidate['params_json']
        approved = candidate['approved_params_sha256']
        timestamp = candidate['owner_approval_ts_ms']
        if approved is None and timestamp is None and params is None:
            return {'status': 'AWAITING_APPROVAL', 'state': state.value, 'downstream_calls': 0}
        if approved is None or timestamp is None or params is None:
            raise ValueError('incomplete owner checkpoint')
        if compute_params_sha256(params) != approved:
            raise ValueError('owner checkpoint hash mismatch')
        if isinstance(document.get('parameters'), dict):
            from backend_nautilus.campaign.oos_policy import strategy_parameters, validate_strategy_parameters
            validate_strategy_parameters(document['parameters'])
            if json.dumps(document['parameters'], sort_keys=True) != json.dumps(strategy_parameters(json.loads(params)), sort_keys=True):
                raise ValueError('YAML parameters mismatch')

    # IDs are opaque; only a fixed prefix and a hexadecimal digest reach a path.
    name = staged_strategy_name(config_id, campaign_id, candidate_id)
    validate_staging_input(staging_root, name, data, config['version_id'])
    staged = stage_validated_yaml(staging_root, name, data, config['version_id'])
    verified = read_verified_staged_yaml(staged, config['version_id'])
    document = yaml.safe_load(verified)
    if state != CampaignState.SEMANTIC_VERIFIED:
        if claim_for is not None and state in {CampaignState.STATIC_VALIDATED, CampaignState.SMOKE_PASSED}:
            busy = claim_for(state)
            if busy is not None:
                return busy
        return advance_pre_mint_step(
            store, state=state, campaign_id=campaign_id, candidate_id=candidate_id,
            yaml_dict=document, staged_yaml=staged, now_ms=now_ms,
            smoke_results_dir=smoke_results_dir, acceptance_examples=acceptance_examples,
            static_gate=static_gate, smoke_gate=smoke_gate, semantic_gate=semantic_gate,
            actor=actor,
        )
    if driver_factory is None:
        from backend_nautilus.campaign.driver import CampaignDriver
        driver_factory = CampaignDriver
    driver = driver_factory(store=store, campaign_id=campaign_id, candidate_id=candidate_id,
                            strategy_name=name, strategies_dir=str(staged.parent))
    driver.mint_candidate(from_state=state, yaml_bytes=verified, params_json=params,
                          ts_ms=now_ms, actor=actor)
    return {'status': 'ADVANCED', 'state': CampaignState.MINTED.value, 'downstream_calls': 0}
