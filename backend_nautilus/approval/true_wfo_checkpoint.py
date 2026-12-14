"""Bounded, resumable true-WFO checkpoint for a minted library candidate."""
from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

from backend_nautilus.approval.bridge import read_verified_staged_yaml, stage_validated_yaml
from backend_nautilus.approval.optimization_checkpoint import _load_strategy, plan_digest
from backend_nautilus.analysis.optimization_grid import build_grid_plan
from backend_nautilus.campaign import authoring
from backend_nautilus.campaign.contracts import GateResult, Verdict
from backend_nautilus.campaign.driver import brief_execution_argv
from backend_nautilus.campaign.machine import apply_gate_result, verify_true_wfo_gate
from backend_nautilus.campaign.oat_policy import replay_identity
from backend_nautilus.campaign.optimization_policy import validate_declaration, validate_true_wfo
from backend_nautilus.campaign.states import CampaignState

GATE_ID = 'true_wfo'
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def approved_declaration(candidate):
    raw, approved = candidate['params_json'], candidate['approved_params_sha256']
    if approved is not None and (raw is None or candidate['owner_approval_ts_ms'] is None
                                 or authoring.compute_params_sha256(raw) != approved):
        raise ValueError('true WFO approval binding invalid')
    params = json.loads(raw) if raw is not None else {}
    if not isinstance(params, dict):
        raise ValueError('invalid approved parameters')
    if 'true_wfo' not in params:
        return None
    if approved is None:
        raise ValueError('true WFO approval binding invalid')
    opt = validate_declaration({**params['optimization'], 'shortlist_k': params['optimization'].get('shortlist_k', 2)})
    return opt, validate_true_wfo(params['true_wfo'], opt)


def work_dir(results_root, campaign_id, candidate_id, digest):
    root = (Path(results_root) / '_campaign_true_wfo').resolve()
    production = (_PROJECT_ROOT / 'data').resolve()
    if root == production or production in root.parents:
        raise ValueError('output cannot be in production data')
    path = (root / hashlib.sha256(campaign_id.encode()).hexdigest()
            / hashlib.sha256(candidate_id.encode()).hexdigest() / digest[:32]).resolve()
    if not path.is_relative_to(root):
        raise ValueError('true WFO work directory escapes results root')
    return path


def _strict_economic_equal(actual, expected):
    """Compare numeric values without coercion or signed-zero loss."""
    return (type(actual) in (int, float) and type(actual) is type(expected)
            and math.isfinite(actual) and math.isfinite(expected)
            and (actual != 0 or math.copysign(1.0, actual) == math.copysign(1.0, expected))
            and actual == expected)


def _check_economics(out, evidence, brief, forward_seals, *, read_bytes=lambda path: Path(path).read_bytes()):
    """Check every persisted child receipt, including steps reused on a retry."""
    brief_execution_argv(brief, stage='replay')
    from backend_nautilus.campaign.true_wfo import brief_initial_capital, brief_trial_economics
    economics = brief_trial_economics(brief)
    expected = {'initial_capital': brief_initial_capital(brief), 'leverage': economics['leverage'],
                'fees_pct': economics['fees_pct'], 'maker_fees_pct': economics['maker_fees_pct'],
                'slippage_pct': economics['slippage_pct']}
    # The sealed stage references, not the resumable progress journal, are
    # the authoritative receipts shared by commit, recovery and reporting.
    refs = []
    for fold in evidence['folds']:
        refs.extend(fold['cribado'].values())
        refs.extend(run['metrics'] for run in fold['train'].values())
        refs.extend(fold[key]['metrics'] for key in ('legacy_train', 'forward_native', 'forward_legacy') if key in fold)
    if evidence.get('partial') is True and evidence.get('stopped_at', {}).get('stage') == 'legacy_train':
        if out is None:
            raise ValueError('missing partial forward output root')
        fold = evidence['folds'][-1]
        point = fold['selection']['winner']['point_id']
        window = '_'.join(fold['forward_window'])
        for directory, role in (('native_bracket', 'native'), ('bar_close_heuristic', 'legacy_bar_exits')):
            path = out / directory / window / point / 'metrics.json'
            seals = forward_seals[(len(evidence['folds']) - 1, role)]
            trades = read_bytes(path.with_name('trades.json'))
            if hashlib.sha256(trades).hexdigest() != seals['trades']:
                raise ValueError('child trades hash mismatch')
            refs.append({'path': str(path), 'sha256': seals['metrics']})
    if not refs:
        raise ValueError('missing child metrics')
    for ref in refs:
        raw = read_bytes(ref['path'])
        if hashlib.sha256(raw).hexdigest() != ref['sha256']:
            raise ValueError('child metrics hash mismatch')
        metrics = json.loads(raw)
        for key, value in expected.items():
            # Cribado's cache receipt does not export maker fees.
            if key == 'maker_fees_pct' and metrics.get('result_class') == 'SCREENING':
                continue
            actual = metrics.get(key)
            if not _strict_economic_equal(actual, value):
                raise ValueError(f'child economics mismatch: {key}')


def run_checkpoint(*, store, db_path, campaign_id, candidate_id, config_id, config, base_yaml,
                   staging_root, results_root, staged_name, runner, timestamp, actor, preflight,
                   claim_run, run_timeout_s):
    candidate = store.get_candidate_full(candidate_id)
    if candidate is None or candidate['state'] != CampaignState.WFO_PASSED.value:
        return None
    try:
        declarations = approved_declaration(candidate)
    except (ValueError, KeyError, TypeError) as exc:
        return {'status': 'BLOCKED', 'state': candidate['state'], 'error': str(exc)}
    if declarations is None:
        return None
    optimization, declaration = declarations
    if hashlib.sha256(base_yaml).hexdigest() != candidate['yaml_sha256'] or config['version_id'] != candidate['yaml_sha256']:
        return {'status': 'BLOCKED', 'state': candidate['state'], 'error': 'minted YAML mismatch'}
    window = tuple(store.get_in_sample_window(campaign_id))
    from backend_nautilus.campaign.true_wfo import pre_mint_base_yaml
    try:
        grid_yaml = pre_mint_base_yaml(store, campaign_id, candidate_id, base_yaml, candidate['yaml_sha256'])
    except (ValueError, KeyError, TypeError) as exc:
        return {'status': 'BLOCKED', 'state': candidate['state'], 'error': str(exc)}
    plan, _ = build_grid_plan(grid_yaml, optimization['parameters'], optimization['max_points'], load_strategy=_load_strategy)
    identity = replay_identity(*window)
    digest = plan_digest(plan['plan_sha256'], window, identity, candidate['approved_params_sha256'])
    from backend_nautilus.campaign.true_wfo import budget_admitted, estimate_budget
    projected = estimate_budget(len(plan['points']), declaration['budget_margin'])
    budget_error = f'true WFO budget exceeded: projected {projected:.1f}s exceeds --run-timeout-s {run_timeout_s}s'
    artifact = work_dir(results_root, campaign_id, candidate_id, digest) / 'true_wfo.json'
    if not artifact.exists() and not budget_admitted(len(plan['points']), declaration['budget_margin'], run_timeout_s):
        return {'status': 'BLOCKED', 'state': candidate['state'], 'error': budget_error}
    blocked = preflight()
    if blocked is not None:
        return blocked
    claim = claim_run(digest)
    if isinstance(claim, dict):
        return claim
    _, release = claim
    ok = False
    try:
        out = work_dir(results_root, campaign_id, candidate_id, digest)
        artifact = out / 'true_wfo.json'
        if artifact.exists():
            try:
                saved = artifact.read_bytes()
                evidence = json.loads(saved)
                if not isinstance(evidence, dict):
                    raise ValueError('invalid artifact')
                terminal = evidence.get('verdict') in ('PASS', 'FAIL', 'INCONCLUSIVE') and evidence.get('rule') == 'true-wfo-v1'
                if not terminal and (evidence.get('rule') == 'true-wfo-v1' or 'folds' in evidence):
                    raise ValueError('existing sealed evidence is not terminal')
                if terminal:
                    verdict = Verdict(evidence['verdict'])
                    progress = json.loads((out / 'progress.json').read_bytes())
                    if progress.get('identity') != evidence.get('progress_identity'):
                        raise ValueError('progress identity mismatch')
                    if evidence.get('replay_identity') != identity:
                        raise ValueError('replay identity mismatch')
                    gate = GateResult(gate_id=GATE_ID, campaign_id=campaign_id, candidate_id=candidate_id,
                        verdict=verdict, artifact_path=str(artifact), artifact_sha256=hashlib.sha256(saved).hexdigest(),
                        details={'plan_digest': digest, 'approved_params_sha256': candidate['approved_params_sha256'],
                                 'true_wfo_evidence': evidence}, produced_at_ms=timestamp)
                    verify_true_wfo_gate(store, gate)
                    if artifact.read_bytes() != saved:
                        raise ValueError('artifact changed during verification')
                    # A previously committed evidence-only receipt is historical:
                    # verify it, but never backfill its dispatches or duplicate it.
                    if verdict is Verdict.INCONCLUSIVE:
                        for row in store.list_gate_results(candidate_id):
                            if (row['campaign_id'] == campaign_id and row['candidate_id'] == candidate_id
                                    and row['gate_id'] == GATE_ID and row['verdict'] == verdict.value
                                    and row['artifact_path'] == str(artifact)
                                    and row['artifact_sha256'] == gate.artifact_sha256
                                    and json.loads(row['details_json']) == gate.to_plain_dict()):
                                ok = True
                                return {'status': 'BLOCKED', 'state': candidate['state'], 'error': 'true WFO: INCONCLUSIVE'}
                    gate_id = apply_gate_result(store, gate, ts_ms=timestamp)
                    row = next(row for row in store.list_gate_results(candidate_id) if row['id'] == gate_id)
                    if row['verdict'] != verdict.value:
                        raise ValueError(json.loads(row['details_json']).get('reason', 'gate verification failed'))
                    ok = True
                    if verdict is Verdict.INCONCLUSIVE:
                        return {'status': 'BLOCKED', 'state': candidate['state'], 'error': 'true WFO: INCONCLUSIVE'}
                    return {'status': 'ADVANCED', 'state': store.get_candidate_full(candidate_id)['state'], 'gate': GATE_ID}
            except Exception as exc:
                return {'status': 'BLOCKED', 'state': candidate['state'],
                        'error': f'true WFO evidence recovery failed: {exc}'}
        if not budget_admitted(len(plan['points']), declaration['budget_margin'], run_timeout_s):
            return {'status': 'BLOCKED', 'state': candidate['state'], 'error': budget_error}
        staged = stage_validated_yaml(staging_root, staged_name, base_yaml, config['version_id'])
        read_verified_staged_yaml(staged, config['version_id'])
        out.mkdir(parents=True, exist_ok=True)
        # Preserve previous evidence; an unchanged artifact cannot certify this invocation.
        previous_artifact = artifact.read_bytes() if artifact.exists() else None
        try:
            result = runner([sys.executable, str(_PROJECT_ROOT / 'scripts' / 'run_campaign_true_wfo.py'),
                '--yaml', str(staged), '--opt-json', json.dumps(optimization, sort_keys=True, separators=(',', ':')),
                '--true-wfo-json', json.dumps(declaration, sort_keys=True, separators=(',', ':')),
                '--is-from', window[0], '--is-to', window[1], '--out-dir', str(out),
                '--db-path', str(db_path or store._db_path), '--campaign-id', campaign_id,
                '--candidate-id', candidate_id, '--timestamp', str(timestamp), '--plan-digest', digest,
                '--run-timeout-s', str(run_timeout_s)], cwd=_PROJECT_ROOT, text=True, capture_output=True, check=False)
            code = result.returncode
        except subprocess.TimeoutExpired:
            code = 'timeout'
        raw = None
        details = {'plan_digest': digest, 'approved_params_sha256': candidate['approved_params_sha256']}
        verdict = Verdict.ENGINE_ERROR
        try:
            if code != 0:
                raise ValueError(f'wrapper exit {code}')
            raw = artifact.read_bytes()
            if raw == previous_artifact:
                raise ValueError('wrapper did not produce fresh evidence')
            evidence = json.loads(raw)
            verdict = Verdict(evidence['verdict'])
            if verdict in (Verdict.PASS, Verdict.FAIL, Verdict.INCONCLUSIVE) and evidence.get('rule') == 'true-wfo-v1':
                details['true_wfo_evidence'] = evidence
            else:
                details['reason'] = evidence.get('reason', 'incomplete true WFO')
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
            verdict = Verdict.ENGINE_ERROR
            details['reason'] = str(exc)
        current = store.get_candidate_full(candidate_id)
        if (current is None or current['state'] != candidate['state']
                or current['approved_params_sha256'] != candidate['approved_params_sha256']
                or current['yaml_sha256'] != candidate['yaml_sha256']):
            verdict = Verdict.ENGINE_ERROR
            details['reason'] = 'candidate changed during true WFO'
        gate = GateResult(gate_id=GATE_ID, campaign_id=campaign_id, candidate_id=candidate_id,
                          verdict=verdict, artifact_path=str(artifact) if raw is not None else None,
                          artifact_sha256=hashlib.sha256(raw).hexdigest() if raw is not None else None,
                          details=details, produced_at_ms=timestamp)
        gate_id = apply_gate_result(store, gate, ts_ms=timestamp)
        row = next(row for row in store.list_gate_results(candidate_id) if row['id'] == gate_id)
        actual = row['verdict']
        ok = actual in ('PASS', 'FAIL')
        if actual == 'INCONCLUSIVE' and 'true_wfo_evidence' in details:
            ok = True
            return {'status': 'BLOCKED', 'state': store.get_candidate_full(candidate_id)['state'], 'error': 'true WFO: INCONCLUSIVE'}
        state = store.get_candidate_full(candidate_id)['state']
        if not ok:
            return {'status': 'BLOCKED', 'state': state, 'error': f'true WFO: {actual}'}
        return {'status': 'ADVANCED', 'state': state, 'gate': GATE_ID}
    finally:
        release(ok)
