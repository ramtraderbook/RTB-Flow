"""Exact YAML library intake; not an approval or execution path."""

from __future__ import annotations

import hashlib
import json

import yaml

from backend_nautilus.approval.bridge import project_parameters
from backend_nautilus.approval.contracts import UnsafeArtifact, sha256_bytes
from backend_nautilus.campaign.authoring import StrategyBrief, compute_params_sha256
from backend_nautilus.campaign.errors import CampaignError, StaleStateError
from backend_nautilus.campaign.store import CampaignStore


def validate_strategy_version(strategy_id: str, yaml_bytes: bytes, expected_sha256: str) -> None:
    """Validate identity, exact bytes and YAML without opening a store."""
    if not isinstance(yaml_bytes, bytes):
        raise TypeError("YAML must be bytes")
    if (not isinstance(strategy_id, str) or not strategy_id.strip()
            or strategy_id != strategy_id.strip()):
        raise ValueError("invalid strategy identity")
    if sha256_bytes(yaml_bytes) != expected_sha256:
        raise ValueError("YAML hash mismatch")
    try:
        from backend_nautilus.signals.strategy_loader import reject_duplicate_evaluation_keys
        from backend_nautilus.campaign.oos_policy import validate_strategy_parameters
        reject_duplicate_evaluation_keys(
            yaml_bytes, yaml.safe_load(yaml_bytes), source=strategy_id,
        )
        validate_strategy_parameters(project_parameters(yaml_bytes))
    except (UnsafeArtifact, yaml.YAMLError, UnicodeError, ValueError) as exc:
        raise ValueError("invalid strategy YAML") from exc


def import_strategy_version(store: CampaignStore, strategy_id: str, yaml_bytes: bytes, expected_sha256: str) -> str:
    """Validate the YAML object and hash before persisting its exact bytes."""
    validate_strategy_version(strategy_id, yaml_bytes, expected_sha256)
    return store._import_strategy_version(strategy_id, yaml_bytes, expected_sha256)


def _snapshot(brief_json: str) -> tuple[str, dict]:
    """Valida el snapshot serializado, sin aceptar numeros no finitos."""
    def reject_constant(value: str) -> None:
        raise ValueError(f"nonfinite JSON: {value}")

    from backend_nautilus.campaign.oos_policy import parse_params
    data = parse_params(brief_json, parse_constant=reject_constant)
    # Tambien detecta overflow JSON como 1e999 al convertirlo a float.
    json.dumps(data, allow_nan=False)
    snapshot = StrategyBrief(**data)
    snapshot.validate()
    return snapshot.to_json(), data


def _config_id(version_id: str, brief_json: str) -> str:
    payload = json.dumps([version_id, brief_json], ensure_ascii=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def register_strategy_config(store: CampaignStore, version_id: str, brief: StrategyBrief) -> str:
    """Registra un request inmutable, no una ejecucion ni aprobacion."""
    if not isinstance(brief, StrategyBrief):
        raise TypeError("brief must be a StrategyBrief")
    brief_json, _ = _snapshot(brief.to_json())
    if not isinstance(version_id, str) or store.get_strategy_version(version_id) is None:
        raise ValueError("strategy version not found")
    return store._register_strategy_config(_config_id(version_id, brief_json), version_id, brief_json)


def _verified_config(store: CampaignStore, row: dict) -> dict:
    """Revalida identidad, snapshot y version antes de exponer metadata."""
    try:
        canonical, data = _snapshot(row['brief_json'])
        if (canonical != row['brief_json']
                or _config_id(row['version_id'], canonical) != row['config_id']
                or store.get_strategy_version(row['version_id']) is None):
            raise ValueError("corrupt strategy configuration")
    except (TypeError, ValueError, KeyError, CampaignError) as exc:
        raise ValueError("corrupt strategy configuration") from exc
    return {'config_id': row['config_id'], 'version_id': row['version_id'], 'brief': data}


def get_strategy_config(store: CampaignStore, config_id: str) -> dict | None:
    """Devuelve solo metadata del request, validada al leer."""
    row = store._get_strategy_config(config_id)
    return None if row is None else _verified_config(store, row)


def list_strategy_configs(store: CampaignStore) -> list[dict]:
    """Lista requests en orden de creacion, verificando cada uno."""
    return [_verified_config(store, row) for row in store._list_strategy_configs()]


def _verified_link(store: CampaignStore, link: dict) -> dict:
    config = get_strategy_config(store, link['config_id'])
    campaign = store.get_campaign_full(link['campaign_id'])
    candidate = store.get_candidate_full(link['candidate_id'])
    if config is None or campaign is None or candidate is None:
        raise ValueError('missing strategy link reference')
    if candidate['campaign_id'] != link['campaign_id']:
        raise ValueError('candidate belongs to another campaign')
    try:
        canonical, _ = _snapshot(campaign['brief_json'])
        brief = config['brief']
        if (canonical != StrategyBrief(**brief).to_json()
                or not store._link_windows_match(link['campaign_id'], brief)):
            raise ValueError('campaign request drift')
        version = store.get_strategy_version(config['version_id'])
        candidate_hash = candidate['yaml_sha256']
        if candidate_hash is None:
            status = 'REQUESTED_UNVERIFIED'
        else:
            if candidate_hash != config['version_id']:
                raise ValueError('candidate YAML hash mismatch')
            document = yaml.safe_load(version['yaml_bytes'])
            if isinstance(document, dict) and isinstance(document.get('parameters'), dict):
                embedded = json.dumps(document['parameters'], sort_keys=True)
                from backend_nautilus.campaign.oos_policy import strategy_parameters, validate_strategy_parameters
                validate_strategy_parameters(document['parameters'])
                approved_strategy = json.dumps(strategy_parameters(json.loads(candidate['params_json'])), sort_keys=True)
                if compute_params_sha256(embedded) != compute_params_sha256(approved_strategy):
                    raise ValueError('candidate YAML parameters mismatch')
            status = 'YAML_HASH_MATCH'
    except (TypeError, KeyError, ValueError, CampaignError, yaml.YAMLError) as exc:
        raise ValueError('invalid strategy link') from exc
    return {**link, 'status': status}


def attach_config_to_candidate(store: CampaignStore, config_id: str, campaign_id: str, candidate_id: str) -> dict:
    """Associate an existing candidate with one immutable request."""
    def operation():
        link = {'config_id': config_id, 'campaign_id': campaign_id, 'candidate_id': candidate_id}
        result = _verified_link(store, link)
        store._attach_link(config_id, campaign_id, candidate_id)
        return result
    return store._link_transaction(operation, write=True)


def promote_optimized_version(store: CampaignStore, *, campaign_id: str, candidate_id: str,
                              expected_config_id: str, new_yaml_bytes: bytes,
                              new_yaml_sha256: str, expected_state: str,
                              expected_approved_params_sha256: str,
                              gate_evidence: dict | None = None) -> dict:
    """Relink a pre-mint candidate and retain its immutable base request.

    JD-A-103: when `gate_evidence` is given, the optimization PASS row is inserted in
    the SAME transaction as the relink, so a PASS can never exist without the winner
    being installed (nor the winner without its evidence)."""
    def insert_evidence():
        if gate_evidence is not None:
            cursor = store._conn.execute(
                "INSERT INTO campaign_gate_results (campaign_id, candidate_id, gate_id, verdict, "
                "artifact_path, artifact_sha256, details_json, produced_at_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (gate_evidence['campaign_id'], gate_evidence['candidate_id'], gate_evidence['gate_id'],
                 gate_evidence['verdict'], gate_evidence['artifact_path'], gate_evidence['artifact_sha256'],
                 gate_evidence['details_json'], gate_evidence['produced_at_ms']))
            store.append_event(campaign_id=gate_evidence['campaign_id'],
                candidate_id=gate_evidence['candidate_id'], kind='verdict',
                stage=gate_evidence['gate_id'],
                payload={'verdict': gate_evidence['verdict'], 'gate_result_id': cursor.lastrowid},
                at_ms=gate_evidence['produced_at_ms'])

    def operation():
        candidate = store.get_candidate(candidate_id)
        link = store._promotion_link(campaign_id, candidate_id)
        if (candidate is None or candidate['campaign_id'] != campaign_id or link is None
                or expected_state not in ('IDEA', 'GENERATED') or candidate['state'] != expected_state
                or candidate['yaml_sha256'] is not None or not expected_approved_params_sha256
                or candidate['approved_params_sha256'] != expected_approved_params_sha256):
            raise StaleStateError('optimization promotion CAS failed')
        base = store._get_strategy_config(expected_config_id)
        if base is None:
            raise StaleStateError('optimization promotion base missing')
        _verified_link(store, {'campaign_id': campaign_id, 'candidate_id': candidate_id, 'config_id': expected_config_id})
        original = store.get_strategy_version(base['version_id'])
        validate_strategy_version(original['strategy_id'], new_yaml_bytes, new_yaml_sha256)
        before, after = yaml.safe_load(original['yaml_bytes']), yaml.safe_load(new_yaml_bytes)
        if (('parameters' in before) != ('parameters' in after)
                or json.dumps(before.get('parameters'), sort_keys=True, allow_nan=False)
                != json.dumps(after.get('parameters'), sort_keys=True, allow_nan=False)):
            raise ValueError('optimization cannot change top-level parameters')
        new_config = _config_id(new_yaml_sha256, base['brief_json'])
        result = {'previous_config_id': expected_config_id, 'config_id': new_config}
        history = store._promotion_history(candidate_id)
        if (link['config_id'] == new_config and history and history[-1] == {
            'campaign_id': campaign_id, 'candidate_id': candidate_id,
            'previous_config_id': expected_config_id, 'config_id': new_config,
            'expected_state': expected_state, 'approved_params_sha256': expected_approved_params_sha256}):
            return result
        if link['config_id'] != expected_config_id:
            raise StaleStateError('optimization promotion link changed')
        store._import_strategy_version(original['strategy_id'], new_yaml_bytes, new_yaml_sha256)
        store._register_strategy_config(new_config, new_yaml_sha256, base['brief_json'])
        store._promote_link(campaign_id, candidate_id, expected_config_id, new_config,
                            expected_state, expected_approved_params_sha256)
        insert_evidence()
        return result
    return store._link_transaction(operation, write=True)


def list_optimization_promotions(store: CampaignStore, candidate_id: str) -> list[dict]:
    return store._link_transaction(lambda: store._promotion_history(candidate_id), write=False)


def get_config_candidate_link(store: CampaignStore, config_id: str, candidate_id: str) -> dict | None:
    """Read a reference in one snapshot; reject an absent candidate identity."""
    if not isinstance(candidate_id, str) or not candidate_id.strip():
        raise ValueError('invalid candidate identity')
    def operation():
        rows = store._link_rows(config_id, candidate_id)
        return _verified_link(store, rows[0]) if rows else None
    return store._link_transaction(operation, write=False)


def list_strategy_links(store: CampaignStore) -> list[dict]:
    """Validate every stored association, including orphaned references."""
    def operation():
        return [_verified_link(store, row) for row in store._all_link_rows()]
    return store._link_transaction(operation, write=False)


def list_config_candidate_links(store: CampaignStore, config_id: str) -> list[dict]:
    """Revalidate every reference; never silently discard a corrupt link."""
    def operation():
        rows = store._link_rows(config_id)
        return [_verified_link(store, row) for row in rows]
    return store._link_transaction(operation, write=False)
