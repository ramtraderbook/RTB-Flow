"""Pre-mint optimization checkpoint for library-linked campaign candidates.

Design: odd/tasks/campaign-jd-and-mt5-port.md L4-L6. Runs once per plan, before
static validation: Cribado over the whole grid only to discard points, fresh
Replay of a grid-ordered shortlist, winner by Replay objective. The verified
winner replaces the candidate's parameters (new immutable library version and a
CAS relink) before anything is minted. Every executed point counts as a DSR trial.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from backend_nautilus.approval.bridge import read_verified_staged_yaml, stage_validated_yaml
from backend_nautilus.campaign import authoring
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.analysis.optimization_grid import build_grid_plan
from backend_nautilus.campaign.library import promote_optimized_version
from backend_nautilus.campaign.oat_policy import replay_identity
from backend_nautilus.campaign.optimization_policy import validate_declaration, verify_optimization_artifact
from backend_nautilus.campaign.states import CampaignState

GATE_ID = 'optimization'
_PRE_MINT = {CampaignState.IDEA.value, CampaignState.GENERATED.value}


def _load_strategy(data):
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    return parse_strategy_dict(data)


def approved_declaration(candidate) -> dict | None:
    """The owner-approved `optimization` declaration, or None when not declared.

    Raises ValueError when parameters exist but their approval binding is broken."""
    raw = candidate['params_json'] if candidate else None
    params = json.loads(raw) if raw is not None else {}
    if not isinstance(params, dict) or 'optimization' not in params:
        return None
    if (candidate['owner_approval_ts_ms'] is None or candidate['approved_params_sha256'] is None
            or authoring.compute_params_sha256(raw) != candidate['approved_params_sha256']):
        raise ValueError('optimization approval binding invalid')
    return validate_declaration(params['optimization'])


def plan_digest(plan_sha256: str, is_window: tuple[str, str], identity: str) -> str:
    return hashlib.sha256(json.dumps([plan_sha256, list(is_window), identity],
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


def work_dir(results_root: Path, campaign_id: str, candidate_id: str, digest: str) -> Path:
    root = (Path(results_root) / '_campaign_opt').resolve()
    path = (root / hashlib.sha256(campaign_id.encode('utf-8')).hexdigest()
            / hashlib.sha256(candidate_id.encode('utf-8')).hexdigest() / digest[:32]).resolve()
    if not path.is_relative_to(root):
        raise ValueError('optimization work directory escapes results root')
    return path


def _passed_for(store, candidate_id: str, digest: str, current_version: str) -> bool:
    """A PASS for this plan, or a PASS whose winner IS the current version (the
    promoted candidate must never be re-optimized around its own winner)."""
    for row in store.list_gate_results(candidate_id):
        if row['gate_id'] != GATE_ID or row['verdict'] != Verdict.PASS.value:
            continue
        try:
            details = json.loads(row['details_json'])
            if details.get('plan_digest') == digest or details.get('winner_yaml_sha256') == current_version:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _dispatches(artifact: dict, is_window: tuple[str, str]) -> list[dict]:
    out = []
    for point in artifact['points']:
        for phase, mode in (('cribado', 'compat_fixed_slippage'), ('replay', 'nautilus_trade_fill')):
            if point.get(phase) is None:
                continue
            out.append({'point_id': point['point_id'], 'phase': phase, 'yaml_sha256': point['yaml_sha256'],
                        'window_from': is_window[0], 'window_to': is_window[1],
                        'execution_config': {'execution_mode': mode}})
    return out


def run_checkpoint(*, store, db_path, campaign_id, candidate_id, config_id, config, base_yaml, staging_root, results_root,
                   staged_name, runner, timestamp, actor, preflight, claim_run):
    """Return None when nothing is pending, else an outcome dict for execute_library.

    `preflight()` returns a blocking outcome or None; `claim_run(digest)` returns
    (claim, release) or a blocking outcome dict."""
    candidate = store.get_candidate_full(candidate_id)
    if candidate is None or candidate['state'] not in _PRE_MINT:
        return None
    try:
        declaration = approved_declaration(candidate)
    except ValueError as exc:
        return {'status': 'BLOCKED', 'state': candidate['state'], 'error': str(exc)}
    if declaration is None:
        return None
    is_window = tuple(store.get_in_sample_window(campaign_id))
    plan, files = build_grid_plan(base_yaml, declaration['parameters'], declaration['max_points'],
                                  load_strategy=_load_strategy)
    identity = replay_identity(*is_window)
    digest = plan_digest(plan['plan_sha256'], is_window, identity)
    if _passed_for(store, candidate_id, digest, config['version_id']):
        return None
    blocked = preflight()
    if blocked is not None:
        return blocked
    claimed = claim_run(digest)
    if isinstance(claimed, dict):
        return claimed
    _claim, release = claimed
    ok = False
    try:
        staged = stage_validated_yaml(staging_root, staged_name, base_yaml, config['version_id'])
        read_verified_staged_yaml(staged, config['version_id'])
        out = work_dir(results_root, campaign_id, candidate_id, digest)
        out.mkdir(parents=True, exist_ok=True)
        result = runner([sys.executable, str(Path(__file__).resolve().parents[2] / 'scripts' / 'run_campaign_optimization.py'),
                         '--yaml', str(staged), '--opt-json', json.dumps(declaration, sort_keys=True, separators=(',', ':')),
                         '--is-from', is_window[0], '--is-to', is_window[1], '--out-dir', str(out)],
                        text=True, capture_output=True, check=False)
        artifact_path = out / 'optimization.json'
        verdict, summary, reason = verify_optimization_artifact(
            artifact_path, base_yaml, declaration, _load_strategy, is_window, identity)
        if verdict == Verdict.INCONCLUSIVE:
            detail = reason or 'optimization inconclusive'
            if result.returncode != 0:
                detail = f'{detail} (wrapper exit {result.returncode})'
            return {'status': 'BLOCKED', 'state': candidate['state'], 'error': f'optimization: {detail}'}
        raw = artifact_path.read_bytes()
        artifact = json.loads(raw)
        winner_info = summary.get('winner') if summary else None
        details = {'verdict': verdict.value, 'summary': summary, 'plan_digest': digest,
                   'winner_yaml_sha256': (winner_info or {}).get('yaml_sha256'),
                   'plan_sha256': plan['plan_sha256'], 'replay_identity': identity,
                   'dispatches': _dispatches(artifact, is_window), 'base_config_id': config_id}
        common = dict(campaign_id=campaign_id, candidate_id=candidate_id, gate_id=GATE_ID, verdict=verdict.value,
                      artifact_path=str(artifact_path), artifact_sha256=hashlib.sha256(raw).hexdigest(),
                      details_json=json.dumps(details, sort_keys=True, separators=(',', ':')),
                      produced_at_ms=timestamp)
        if verdict == Verdict.FAIL:
            store.apply_gate_evidence_and_transition(**common, from_state=candidate['state'],
                to_state=CampaignState.CANDIDATE_REJECTED.value, ts_ms=timestamp, actor=actor,
                reason='optimization found no profitable shortlisted point')
            ok = True
            return {'status': 'ADVANCED', 'state': CampaignState.CANDIDATE_REJECTED.value, 'gate': GATE_ID}
        winner = summary['winner']
        winner_bytes = files[winner['point_id']]
        winner_sha = hashlib.sha256(winner_bytes).hexdigest()
        if winner_sha != winner['yaml_sha256']:
            return {'status': 'BLOCKED', 'state': candidate['state'], 'error': 'optimization winner YAML mismatch'}
        store.record_gate_evidence_only(**common)
        promoted = None
        if winner['point_id'] != plan['points'][0]['point_id']:
            promoted = promote_optimized_version(
                store, campaign_id=campaign_id, candidate_id=candidate_id,
                expected_config_id=config_id, new_yaml_bytes=winner_bytes, new_yaml_sha256=winner_sha,
                expected_state=candidate['state'], expected_approved_params_sha256=candidate['approved_params_sha256'])
        ok = True
        return {'status': 'OPTIMIZED', 'state': candidate['state'], 'gate': GATE_ID,
                'winner': winner['point_id'], 'config_id': (promoted or {}).get('config_id', config_id)}
    finally:
        release(ok)
