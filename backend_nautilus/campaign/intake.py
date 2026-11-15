"""Validate a library request before opening the shared Campaign store."""

from backend_nautilus.campaign.authoring import StrategyBrief
from backend_nautilus.campaign.library import (
    _snapshot, import_strategy_version, register_strategy_config, validate_strategy_version,
)
from backend_nautilus.campaign.store import CampaignStore


def prepare(strategy_id: str, yaml_bytes: bytes, expected_sha256: str, brief_bytes: bytes) -> StrategyBrief:
    validate_strategy_version(strategy_id, yaml_bytes, expected_sha256)
    try:
        _, data = _snapshot(brief_bytes.decode('utf-8'))
        return StrategyBrief(**data)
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
