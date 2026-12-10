"""Pre-mint optimization checkpoint for library-linked campaign candidates.

Design: odd/tasks/campaign-jd-and-mt5-port.md L4-L7. Runs once per plan, before
static validation: Cribado over the whole grid only to discard points, fresh
Replay of a grid-ordered shortlist, winner by Replay objective. The verified
winner replaces the candidate's parameters (new immutable library version and a
CAS relink, atomically with the PASS evidence) before anything is minted. Every
executed point counts as a DSR trial, including inconclusive runs.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from backend_nautilus.approval.bridge import read_verified_staged_yaml, stage_validated_yaml
from backend_nautilus.campaign import authoring
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.analysis.optimization_grid import build_grid_plan
from backend_nautilus.campaign.library import get_strategy_config, promote_optimized_version
from backend_nautilus.campaign.oat_policy import replay_identity
from backend_nautilus.campaign.optimization_policy import validate_declaration, verify_optimization_artifact
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.search_cost import IDENTITY_VERSION, execution_config_from_metrics

GATE_ID = 'optimization'
_PRE_MINT = {CampaignState.IDEA.value, CampaignState.GENERATED.value}
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _load_strategy(data):
    from backend_nautilus.signals.strategy_loader import parse_strategy_dict
    return parse_strategy_dict(data)


def approved_declaration(candidate) -> dict | None:
    """The owner-approved `optimization` declaration, or None when not declared.

    JD-A-109: the approval binding is checked BEFORE concluding "not declared", so
    removing the key from an approved row cannot skip the search."""
    raw = candidate['params_json'] if candidate else None
    approved = candidate['approved_params_sha256'] if candidate else None
    if approved is not None and (raw is None or candidate['owner_approval_ts_ms'] is None
                                 or authoring.compute_params_sha256(raw) != approved):
        raise ValueError('optimization approval binding invalid')
    params = json.loads(raw) if raw is not None else {}
    if not isinstance(params, dict) or 'optimization' not in params:
        return None
    if approved is None:
        raise ValueError('optimization approval binding invalid')
    return validate_declaration(params['optimization'])


def plan_digest(plan_sha256: str, is_window: tuple[str, str], identity: str,
                approved_params_sha256: str | None = None) -> str:
    """Identity of one optimization run. The approval hash is part of it (post-JD
    follow-up to JD-A-105) so re-approving thresholds starts a fresh, claimable run."""
    payload = [plan_sha256, list(is_window), identity]
    if approved_params_sha256 is not None:
        payload.append(approved_params_sha256)
    return hashlib.sha256(json.dumps(payload, separators=(',', ':')).encode('utf-8')).hexdigest()


def work_dir(results_root: Path, campaign_id: str, candidate_id: str, digest: str) -> Path:
    root = (Path(results_root) / '_campaign_opt').resolve()
    path = (root / hashlib.sha256(campaign_id.encode('utf-8')).hexdigest()
            / hashlib.sha256(candidate_id.encode('utf-8')).hexdigest() / digest[:32]).resolve()
    if not path.is_relative_to(root):
        raise ValueError('optimization work directory escapes results root')
    return path


def _dispatches(artifact: dict, is_window: tuple[str, str], *, legacy=False) -> list[dict]:
    out = []
    for point in artifact['points']:
        for phase, mode in (('cribado', 'compat_fixed_slippage'), ('replay', 'nautilus_trade_fill')):
            if point.get(phase) is None:
                continue
            dispatch = {'point_id': point['point_id'], 'phase': phase, 'yaml_sha256': point['yaml_sha256'],
                        'window_from': is_window[0], 'window_to': is_window[1],
                        'execution_config': {'execution_mode': mode}}
            if not legacy:
                _attach_verified_config(dispatch, point[phase], is_window, mode)
            out.append(dispatch)
    return out


def _attach_verified_config(dispatch, entry, is_window, mode):
    """Use only hash-bound metrics; incomplete or interrupted runs remain conservative."""
    try:
        raw = (Path(entry['result_dir']) / 'metrics.json').read_bytes()
        metrics = json.loads(raw)
        if (hashlib.sha256(raw).hexdigest() != entry['metrics_sha256']
                or metrics.get('strategy_yaml_sha256') != dispatch['yaml_sha256']
                or (metrics.get('date_from'), metrics.get('date_to')) != is_window
                or metrics.get('execution_mode') != mode):
            return
        config = execution_config_from_metrics(metrics)
        if all(config.get(key) is not None for key in ('capital', 'leverage', 'slippage_pct', 'fees_pct')):
            dispatch.update(identity_version=IDENTITY_VERSION, execution_config=config, config_complete=True)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return


def _progress_dispatches(out: Path, is_window: tuple[str, str]) -> list[dict]:
    """JD-A-106: points the wrapper actually executed, from its progress file."""
    try:
        progress = json.loads((out / 'progress.json').read_bytes())
        points = progress.get('points') if isinstance(progress, dict) else None
        dispatched = progress.get('dispatched') if isinstance(progress, dict) else None
    except (OSError, ValueError):
        return []
    executed = {}
    for key, value in (dispatched or {}).items():
        if isinstance(value, str) and value:
            executed[key] = value
    for key, value in (points or {}).items():
        if isinstance(value, dict) and value.get('yaml_sha256'):
            executed[key] = value['yaml_sha256']
    rows = []
    for key, yaml_sha in sorted(executed.items()):
        phase, _, point_id = key.partition('/')
        if phase not in ('cribado', 'replay'):
            continue
        value = {'yaml_sha256': yaml_sha}
        mode = 'compat_fixed_slippage' if phase == 'cribado' else 'nautilus_trade_fill'
        dispatch = {'point_id': point_id, 'phase': phase, 'yaml_sha256': value['yaml_sha256'],
                     'window_from': is_window[0], 'window_to': is_window[1],
                     'execution_config': {'execution_mode': mode}}
        previous = (points or {}).get(key)
        if isinstance(previous, dict):
            _attach_verified_config(dispatch, {'result_dir': str(out / phase / point_id),
                                               'metrics_sha256': previous.get('metrics_sha256')}, is_window, mode)
        rows.append(dispatch)
    return rows


def _latest_pass(store, candidate_id: str, approved_params_sha256: str):
    """JD-A-105: only a PASS recorded under the CURRENT approval can authorize a skip;
    a re-approval (e.g. stricter min_trades) triggers a fresh search instead."""
    rows = []
    for row in store.list_gate_results(candidate_id):
        if row['gate_id'] != GATE_ID or row['verdict'] != Verdict.PASS.value:
            continue
        try:
            if json.loads(row['details_json']).get('approved_params_sha256') == approved_params_sha256:
                rows.append(row)
        except (TypeError, ValueError):
            continue
    return rows[-1] if rows else None


def _verify_recorded_pass(store, row, *, campaign_id, candidate, config_id, declaration, is_window):
    """JD-A-104/105: a recorded PASS authorizes skipping only if its evidence still
    verifies against the BASE version, the current approval, and the installed winner."""
    details = json.loads(row['details_json'])
    if details.get('approved_params_sha256') != candidate['approved_params_sha256']:
        raise ValueError('optimization PASS was recorded under another approval')
    base = get_strategy_config(store, details['base_config_id'])
    base_yaml = store.get_strategy_version(base['version_id'])['yaml_bytes']
    raw = Path(row['artifact_path']).read_bytes()
    if hashlib.sha256(raw).hexdigest() != row['artifact_sha256']:
        raise ValueError('optimization artifact changed since it was recorded')
    verdict, summary, reason = verify_optimization_artifact(
        row['artifact_path'], base_yaml, declaration, _load_strategy, is_window,
        details['replay_identity'], artifact_bytes=raw)
    if verdict != Verdict.PASS or reason is not None or summary != details.get('summary'):
        raise ValueError(f'optimization evidence no longer verifies: {reason}')
    if details.get('winner_config_id') != config_id:
        raise ValueError('optimization winner is not the installed configuration')


def run_checkpoint(*, store, db_path, campaign_id, candidate_id, config_id, config, base_yaml, staging_root,
                   results_root, staged_name, runner, timestamp, actor, preflight, claim_run):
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
    prior = _latest_pass(store, candidate_id, candidate['approved_params_sha256'])
    if prior is not None:
        try:
            _verify_recorded_pass(store, prior, campaign_id=campaign_id, candidate=candidate,
                                  config_id=config_id, declaration=declaration, is_window=is_window)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            return {'status': 'BLOCKED', 'state': candidate['state'], 'error': f'optimization: {exc}'}
        return None
    plan, files = build_grid_plan(base_yaml, declaration['parameters'], declaration['max_points'],
                                  load_strategy=_load_strategy)
    identity = replay_identity(*is_window)
    digest = plan_digest(plan['plan_sha256'], is_window, identity, candidate['approved_params_sha256'])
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
        artifact_path = out / 'optimization.json'
        # JD-A-111: a previous artifact can never stand in for this invocation.
        if artifact_path.exists():
            artifact_path.unlink()
        prior_dispatch_ids = {row['dispatch_id'] for row in store.list_dispatches(campaign_id)}

        def finalize_dispatches(outcome):
            # The gate write must have returned successfully before this runs.
            # Only rows created by this invocation belong to this checkpoint.
            for row in store.list_dispatches(campaign_id):
                if (row['dispatch_id'] not in prior_dispatch_ids and row['candidate_id'] == candidate_id
                        and row['stage'] == GATE_ID and row['outcome'] is None):
                    store.record_dispatch_outcome(row['dispatch_id'], outcome, timestamp)

        try:
            result = runner([sys.executable, str(_PROJECT_ROOT / 'scripts' / 'run_campaign_optimization.py'),
                             '--yaml', str(staged), '--opt-json', json.dumps(declaration, sort_keys=True, separators=(',', ':')),
                             '--is-from', is_window[0], '--is-to', is_window[1], '--out-dir', str(out),
                             '--db-path', str(db_path or store._db_path), '--campaign-id', campaign_id,
                             '--candidate-id', candidate_id, '--timestamp', str(timestamp), '--plan-digest', digest],
                            cwd=_PROJECT_ROOT, text=True, capture_output=True, check=False)
            returncode = result.returncode
        except subprocess.TimeoutExpired:
            # The bounded runner raises only after confirming tree cleanup; record the
            # executed points as trials before reporting the timeout (JD-B-104).
            returncode = 'timeout'
        raw = artifact_path.read_bytes() if (returncode == 0 and artifact_path.exists()) else None
        verdict, summary, reason = (Verdict.INCONCLUSIVE, None, f'wrapper exit {returncode}')
        if raw is not None:
            verdict, summary, reason = verify_optimization_artifact(
                artifact_path, base_yaml, declaration, _load_strategy, is_window, identity, artifact_bytes=raw)
        common = dict(campaign_id=campaign_id, candidate_id=candidate_id, gate_id=GATE_ID, produced_at_ms=timestamp)
        if verdict == Verdict.INCONCLUSIVE:
            # JD-A-106: executed points still count as DSR trials.
            details = {'verdict': verdict.value, 'reason': reason, 'plan_digest': digest,
                       'replay_identity': identity, 'base_config_id': config_id,
                       'dispatches': _progress_dispatches(out, is_window)}
            store.record_gate_evidence_only(**common, verdict=verdict.value, artifact_path=None, artifact_sha256=None,
                                            details_json=json.dumps(details, sort_keys=True, separators=(',', ':')))
            finalize_dispatches('ENGINE_ERROR')
            # JD-A-106/B-104: the claim is FAILED (not completed) so the same plan can retry.
            return {'status': 'BLOCKED', 'state': candidate['state'], 'error': f'optimization: {reason}'}
        artifact = json.loads(raw)
        winner = summary.get('winner') if summary else None
        details = {'verdict': verdict.value, 'summary': summary, 'plan_digest': digest,
                   'plan_sha256': plan['plan_sha256'], 'replay_identity': identity,
                   'winner_yaml_sha256': (winner or {}).get('yaml_sha256'),
                   'approved_params_sha256': candidate['approved_params_sha256'],
                   'dispatches': _dispatches(artifact, is_window), 'base_config_id': config_id}
        evidence = dict(common, verdict=verdict.value, artifact_path=str(artifact_path),
                        artifact_sha256=hashlib.sha256(raw).hexdigest())
        # JD-A-112: the run's approval and link must still be current before any write.
        current = store.get_candidate_full(candidate_id)
        if (current is None or current['state'] != candidate['state']
                or current['approved_params_sha256'] != candidate['approved_params_sha256']):
            stale = {'verdict': Verdict.INCONCLUSIVE.value, 'reason': 'approval or state changed during the run',
                     'plan_digest': digest, 'replay_identity': identity, 'base_config_id': config_id,
                     'dispatches': _dispatches(artifact, is_window)}
            store.record_gate_evidence_only(**common, verdict=Verdict.INCONCLUSIVE.value, artifact_path=None,
                                            artifact_sha256=None,
                                            details_json=json.dumps(stale, sort_keys=True, separators=(',', ':')))
            finalize_dispatches('ENGINE_ERROR')
            return {'status': 'BLOCKED', 'state': candidate['state'],
                    'error': 'optimization: approval or state changed during the run'}
        if verdict == Verdict.FAIL:
            from backend_nautilus.campaign.errors import StaleStateError
            try:
                store.apply_gate_evidence_and_transition(
                    **evidence, details_json=json.dumps(details, sort_keys=True, separators=(',', ':')),
                    from_state=candidate['state'], to_state=CampaignState.CANDIDATE_REJECTED.value,
                    ts_ms=timestamp, actor=actor, reason='optimization found no profitable shortlisted point',
                    expected_approved_params_sha256=candidate['approved_params_sha256'], expected_config_id=config_id)
            except StaleStateError:
                # The run's state/approval/link changed underneath it: record the executed
                # points as trials and stop without a terminal decision (JD-B-405).
                stale = {'verdict': Verdict.INCONCLUSIVE.value, 'reason': 'candidate changed during the run',
                         'plan_digest': digest, 'replay_identity': identity, 'base_config_id': config_id,
                         'dispatches': _dispatches(artifact, is_window)}
                store.record_gate_evidence_only(**common, verdict=Verdict.INCONCLUSIVE.value, artifact_path=None,
                                                artifact_sha256=None,
                                                details_json=json.dumps(stale, sort_keys=True, separators=(',', ':')))
                finalize_dispatches('ENGINE_ERROR')
                return {'status': 'BLOCKED', 'state': candidate['state'],
                        'error': 'optimization: candidate changed during the run'}
            finalize_dispatches('PASS')
            ok = True
            return {'status': 'ADVANCED', 'state': CampaignState.CANDIDATE_REJECTED.value, 'gate': GATE_ID}
        winner_bytes = files[winner['point_id']]
        winner_sha = hashlib.sha256(winner_bytes).hexdigest()
        if winner_sha != winner['yaml_sha256']:
            return {'status': 'BLOCKED', 'state': candidate['state'], 'error': 'optimization winner YAML mismatch'}
        if winner['point_id'] == plan['points'][0]['point_id']:
            details['winner_config_id'] = config_id
            store.record_gate_evidence_only(**evidence, details_json=json.dumps(details, sort_keys=True, separators=(',', ':')))
            new_config = config_id
        else:
            from backend_nautilus.campaign.library import _config_id  # same derivation as the promotion
            details['winner_config_id'] = _config_id(winner_sha, store._get_strategy_config(config_id)['brief_json'])
            # JD-A-103: PASS evidence and relink commit together.
            promoted = promote_optimized_version(
                store, campaign_id=campaign_id, candidate_id=candidate_id,
                expected_config_id=config_id, new_yaml_bytes=winner_bytes, new_yaml_sha256=winner_sha,
                expected_state=candidate['state'], expected_approved_params_sha256=candidate['approved_params_sha256'],
                gate_evidence=dict(evidence, details_json=json.dumps(details, sort_keys=True, separators=(',', ':'))))
            new_config = promoted['config_id']
        finalize_dispatches('PASS')
        ok = True
        return {'status': 'OPTIMIZED', 'state': candidate['state'], 'gate': GATE_ID,
                'winner': winner['point_id'], 'config_id': new_config}
    finally:
        release(ok)
