"""Validate a library request before opening the shared Campaign store."""

from pathlib import Path
import json

from backend_nautilus.campaign.authoring import StrategyBrief, create_campaign, compute_params_sha256
from backend_nautilus.campaign.library import (
    _snapshot, get_strategy_config, import_strategy_version, register_strategy_config, validate_strategy_version,
)
from backend_nautilus.campaign.store import CampaignStore


def prepare(strategy_id: str, yaml_bytes: bytes, expected_sha256: str, brief_bytes: bytes) -> StrategyBrief:
    validate_strategy_version(strategy_id, yaml_bytes, expected_sha256)
    try:
        _, data = _snapshot(brief_bytes.decode('utf-8'))
        brief = StrategyBrief(**data)
        # The read views project the timeframe as text; anything else would make every
        # index refuse with an integrity error after an accepted import.
        if not isinstance(brief.timeframe, str) or not brief.timeframe.strip():
            raise TypeError('timeframe must be non-blank text')
        return brief
    except TypeError as exc:
        raise ValueError('invalid brief') from exc


def persist(db: str, strategy_id: str, yaml_bytes: bytes, digest: str, brief: StrategyBrief) -> dict:
    with CampaignStore(db) as store:
        store.ensure_schema()
        version = import_strategy_version(store, strategy_id, yaml_bytes, digest)
        try:
            config = register_strategy_config(store, version, brief)
        except Exception as exc:
            raise RuntimeError(f'configuration registration failed; version exists; retry with identical inputs: {exc}') from exc
        return {'strategy_id': strategy_id, 'version_id': version, 'config_id': config}


def add_variant(db: str, config_id: str, campaign_id: str, candidate_id: str, now_ms: int) -> dict:
    if any(not isinstance(value, str) or not value.strip() or '/' in value or '\\' in value
           or value in ('.', '..') for value in (campaign_id, candidate_id)):
        raise ValueError('invalid campaign or candidate identity')
    if not Path(db).is_file():
        raise ValueError('campaign database not found')
    with CampaignStore(db, create=False) as store:
        config = get_strategy_config(store, config_id)
        if config is None:
            raise ValueError('strategy configuration not found')
        version = store.get_strategy_version(config['version_id'])
        brief = StrategyBrief(**config['brief'])
        binding = (config_id, config['version_id'], version['strategy_id'], version['yaml_bytes'], brief.to_json())
        params = json.dumps(dict(brief.parameters), sort_keys=True) if brief.parameters else None
        if params:
            from backend_nautilus.campaign.oos_policy import require_policy
            require_policy(dict(brief.parameters))
        store.add_candidate(campaign_id=campaign_id, candidate_id=candidate_id, now_ms=now_ms,
                            params_json=params, owner_approval_ts_ms=now_ms if params else None,
                            approved_params_sha256=compute_params_sha256(params) if params else None,
                            binding=binding)
        return {'campaign_id': campaign_id, 'candidate_id': candidate_id,
                'config_id': config_id, 'state': 'IDEA', 'link_status': 'REQUESTED_UNVERIFIED'}


def create(db: str, config_id: str, campaign_id: str, candidate_id: str, ts_ms: int) -> dict:
    # Path separators and dot segments cannot be addressed by the per-candidate routes.
    if any(not isinstance(value, str) or not value.strip() or '/' in value or '\\' in value
           or value in ('.', '..') for value in (campaign_id, candidate_id)):
        raise ValueError('invalid campaign or candidate identity')
    if not Path(db).is_file():
        raise ValueError('campaign database not found')
    with CampaignStore(db) as store:
        config = get_strategy_config(store, config_id)
        if config is None:
            raise ValueError('strategy configuration not found')
        version = store.get_strategy_version(config['version_id'])
        brief = StrategyBrief(**config['brief'])
        binding = (config_id, config['version_id'], version['strategy_id'],
                   version['yaml_bytes'], brief.to_json())
        kwargs = {}
        if brief.wfo_policy is not None:
            from backend_nautilus.campaign.preflight import recommend_wfo
            kwargs['wfo_recommendation'] = recommend_wfo(brief.to_dict())
        create_campaign(store, brief, campaign_id=campaign_id, candidate_id=candidate_id,
                        ts_ms=ts_ms, binding=binding, **kwargs)
        return {'campaign_id': campaign_id, 'candidate_id': candidate_id,
                'config_id': config_id, 'state': 'IDEA', 'link_status': 'REQUESTED_UNVERIFIED'}
