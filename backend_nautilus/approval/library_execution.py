"""Bounded composition of the existing campaign gates and driver."""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import date
from dataclasses import replace
from pathlib import Path

from backend.signals.campaign_static_validation_adapter import validate_static
from backend_nautilus.api._subprocess_job import JobManager, PROJECT_ROOT
from backend_nautilus.approval.bounded_job_process import BoundedJobProcessFactory
from backend_nautilus.approval.bounded_subprocess import BoundedSubprocessRunner
from backend_nautilus.approval.windows_process import ProcessCleanupError
from backend_nautilus.approval.bridge import read_verified_staged_yaml, stage_validated_yaml, validate_staging_input
from backend_nautilus.approval.semantic_reproducer import NautilusReproductionRunner
from backend_nautilus.approval.contracts import ApprovalError
from backend_nautilus.campaign.authoring import StaticValidationGate, SemanticVerificationGate
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.driver import CampaignDriver, StageInputs, StageRunBusy
from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore, EvidenceRejected
from backend_nautilus.campaign.gates.backtest_gates import SmokeGate
from backend_nautilus.campaign.gates.base import engine_error_result
from backend_nautilus.campaign.library import get_config_candidate_link, get_strategy_config, validate_strategy_version
from backend_nautilus.campaign.library_runner import advance_library_step, staged_strategy_name
from backend_nautilus.campaign.semantic_inputs import load_semantic_inputs
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.store import CampaignStore
from backend_nautilus.campaign.stage_runs import StageRunStore, verified_dual_wfo
from backend_nautilus.campaign.process_identity import SystemProcessProbe, ProbeError
from backend_nautilus.campaign.preflight import run_preflight, preflight_advisories
from backend_nautilus.approval import optimization_checkpoint, true_wfo_checkpoint


def compute_stage_budgets(run_timeout_s, approved_params_json, sensitivity_override=None, optimization_override=None):
    """Budgets for declared long wrappers; absent declarations preserve old behavior."""
    params = json.loads(approved_params_json) if approved_params_json else {}
    sensitivity = optimization = run_timeout_s
    oat = params.get('oat')
    if isinstance(oat, dict) and isinstance(oat.get('parameters'), dict):
        points = sum(2 * spec.get('n_steps', 2) for spec in oat['parameters'].values())
        sensitivity = sensitivity_override if sensitivity_override is not None else run_timeout_s * (points + 1)
    opt = params.get('optimization')
    if isinstance(opt, dict) and isinstance(opt.get('parameters'), dict):
        points = 1
        for spec in opt['parameters'].values():
            points *= 2 * spec.get('n_steps', 2) + 1
        optimization = (optimization_override if optimization_override is not None else
                        run_timeout_s * (opt.get('shortlist_k', 3) + 1 + (points + 9) // 10))
    return sensitivity, optimization


async def execute_library(**kwargs):
    advisories = []
    result = await _execute_library(**kwargs, _advisories=advisories)
    return {**result, 'advisories': advisories}


async def _execute_library(*, db_path, config_id, campaign_id, candidate_id, staging_root,
                          results_root, examples_path, smoke_from, smoke_to, run_timeout_s,
                          cleanup_timeout_s, max_steps, now_ms, actor, stage_inputs=None, clock=None,
                          preflight_providers=None, allow_real_approval_evidence=False,
                          sensitivity_timeout_s=None, optimization_timeout_s=None, _advisories=None):
    """Advance at most max_steps, evaluating post-paper evidence only.

    Time is supplied by the caller; budgets apply per process, not globally.
    """
    def collect_preflight(*args, **kwargs):
        report = run_preflight(*args, **kwargs)
        for advisory in preflight_advisories({**report, 'items': report.get('items', [])}):
            if advisory not in _advisories:
                _advisories.append(advisory)
        return report

    if isinstance(max_steps, bool) or not isinstance(max_steps, int) or max_steps < 1:
        raise ValueError('max_steps must be a positive integer')
    factory = BoundedJobProcessFactory(run_timeout_s=run_timeout_s, cleanup_timeout_s=cleanup_timeout_s)
    for override in (sensitivity_timeout_s, optimization_timeout_s):
        if override is not None:
            BoundedJobProcessFactory(run_timeout_s=override, cleanup_timeout_s=cleanup_timeout_s)
    bounded_runner = BoundedSubprocessRunner(run_timeout_s=run_timeout_s, cleanup_timeout_s=cleanup_timeout_s)
    cleanup_proven = [True]
    active_blocking = {}

    def run_bounded(selected_runner, *args, **kwargs):
        if active_blocking:
            runs, run_id = active_blocking['runs'], active_blocking['run_id']
            if active_blocking.get('spawned'):
                runs.prepare_next_child(run_id, owner_id)
            def on_spawn(pid):
                identity = runs.probe.identity(pid)
                if not identity.alive or identity.created_at is None:
                    raise ValueError('blocking child identity unavailable')
                runs.mark_spawned(run_id, owner_id, pid, identity.created_at)
                active_blocking['spawned'] = True
            kwargs.update(on_spawn=on_spawn, on_heartbeat=lambda: runs.heartbeat(run_id, owner_id, 60_000))
        cleanup_proven[0] = False
        try:
            result = selected_runner(*args, **kwargs)
        except BaseException as exc:
            # Cleanup errors may be wrapped by a runner or context manager. A dead
            # wrapper alone is not proof that its descendants are gone.
            pending, seen, uncertain = [exc], set(), False
            while pending:
                current = pending.pop()
                if current is None or id(current) in seen:
                    continue
                seen.add(id(current))
                uncertain |= isinstance(current, ProcessCleanupError)
                pending.extend((current.__cause__, current.__context__))
                pending.extend(getattr(current, 'exceptions', ()))
            if uncertain:
                if active_blocking:
                    runs.mark_cleanup_unconfirmed(run_id, owner_id)
                if not isinstance(exc, ProcessCleanupError):
                    raise ProcessCleanupError('owned process cleanup unconfirmed') from exc
            elif isinstance(exc, subprocess.TimeoutExpired):
                # The bounded runner raises this only after confirming tree cleanup.
                cleanup_proven[0] = True
            raise
        cleanup_proven[0] = True
        return result

    def runner(*args, **kwargs):
        return run_bounded(bounded_runner, *args, **kwargs)

    for value in (smoke_from, smoke_to):
        if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
            raise ValueError('smoke dates must be ISO UTC days')
    if smoke_from > smoke_to:
        raise ValueError('smoke window is reversed')
    if not Path(db_path).is_file():
        raise ValueError('existing database required')
    if not callable(now_ms) or not isinstance(actor, str) or not actor:
        raise ValueError('caller clock and actor required')
    timestamp = now_ms()
    if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0:
        raise ValueError('clock must return nonnegative integer milliseconds')
    results_root, staging_root = Path(results_root), Path(staging_root)
    if stage_inputs is None:
        stage_inputs = StageInputs(results_root=str(results_root), latency_results_root=str(results_root))
    elif isinstance(stage_inputs, StageInputs):
        stage_inputs = replace(stage_inputs,
            results_root=str(results_root) if stage_inputs.results_root == 'results' else stage_inputs.results_root,
            latency_results_root=str(results_root) if stage_inputs.latency_results_root == 'results/latency_stress' else stage_inputs.latency_results_root)
    else:
        raise ValueError('stage_inputs must be StageInputs')
    with CampaignStore(str(db_path), read_only=True) as check:
        link = get_config_candidate_link(check, config_id, candidate_id)
        config = get_strategy_config(check, config_id)
        candidate = check.get_candidate_full(candidate_id)
        if link is None or link['campaign_id'] != campaign_id or config is None or candidate is None or candidate['campaign_id'] != campaign_id:
            raise ValueError('campaign/config/candidate binding mismatch')
        version = check.get_strategy_version(config['version_id'])
        if version is None:
            raise ValueError('version missing')
        data = version['yaml_bytes']
        validate_strategy_version(version['strategy_id'], data, config['version_id'])
        if candidate['yaml_sha256'] is not None and candidate['yaml_sha256'] != config['version_id']:
            raise ValueError('minted YAML does not match library version')
        check.assert_window_is_in_sample(campaign_id=campaign_id, window_from=smoke_from, window_to=smoke_to)
        semantic = load_semantic_inputs(check, campaign_id=campaign_id, candidate_id=candidate_id, path=str(examples_path),
                                        expected_yaml_sha256=config['version_id'], read_bytes=lambda p: Path(p).read_bytes())
    # This is the stable name established by advance_library_step; the stage
    # writer and verifier remain the existing authorities.
    name = staged_strategy_name(config_id, campaign_id, candidate_id)
    validate_staging_input(staging_root, name, data, config['version_id'])
    owner_id = 'library:' + uuid.uuid4().hex
    stage_clock = clock or (lambda: time.time_ns() // 1_000_000)
    jobs = JobManager(job_id_prefix='campaign', results_root=results_root,
                      logs_dir=results_root / 'logs', scratch_dirname='_campaign_jobs', process_factory=factory)
    # This manager uses the bounded Windows process contract: successful
    # termination confirms the whole tree, not merely the wrapper process.
    jobs.confirms_tree_cleanup = True

    class FreshSmoke:
        def evaluate(self, ctx, *, results_dir):
            try:
                results_root.mkdir(parents=True, exist_ok=True)
                output = Path(tempfile.mkdtemp(prefix='smoke-', dir=results_root))
                from backend_nautilus.campaign.maker_replay import maker_replay_argv
                result = runner([str(sys.executable), str(PROJECT_ROOT / 'scripts/run_backtest_nautilus.py'),
                                 '--strategy', ctx.strategy_name, '--strategies-dir', ctx.results_root,
                                 '--from', smoke_from, '--to', smoke_to, *maker_replay_argv(data),
                                 '--output', str(output), '--yes'],
                                cwd=PROJECT_ROOT, text=True, capture_output=True, check=False)
                metrics = list(output.rglob('metrics.json'))
                if result.returncode != 0 or len(metrics) != 1:
                    raise RuntimeError('smoke replay failed or lacks unique metrics')
                receipt = json.loads(metrics[0].read_text(encoding='utf-8'))
                if not isinstance(receipt, dict) or (receipt.get('date_from'), receipt.get('date_to')) != (smoke_from, smoke_to):
                    raise RuntimeError('smoke replay window mismatch')
                return SmokeGate(store).evaluate(ctx, results_dir=str(metrics[0].parent))
            except Exception as exc:
                # str(TimeoutExpired) repeats the command line; record only that it expired.
                reason = 'smoke replay timed out' if isinstance(exc, subprocess.TimeoutExpired) else str(exc)
                return engine_error_result(gate_id='smoke', ctx=ctx, artifact_path=None,
                                           artifact_sha256=None, reason=reason)

    class Semantic:
        def evaluate(self, **kwargs):
            staged = staging_root / (name + '.yaml')
            reproduce = NautilusReproductionRunner(project_root=PROJECT_ROOT, staged_yaml=staged,
                strategy_name=name, output_root=results_root, run_process=runner, semantic_inputs=semantic)
            result = SemanticVerificationGate(reproduce).evaluate(**kwargs)
            if semantic.examples_bound_to == 'base':
                result = replace(result, details={**result.to_plain_dict(), 'examples_bound_to': 'base',
                                                  'promoted_from': semantic.promoted_from})
            return result

    with CampaignStore(str(db_path), create=False) as store:
        # Recheck the actual writable connection before staging or spawning.
        actual_link = get_config_candidate_link(store, config_id, candidate_id)
        actual_config = get_strategy_config(store, config_id)
        actual_candidate = store.get_candidate_full(candidate_id)
        if (actual_link is None or actual_link['campaign_id'] != campaign_id
                or actual_config is None or actual_config['version_id'] != config['version_id']
                or actual_candidate is None or actual_candidate['campaign_id'] != campaign_id):
            raise ValueError('campaign/config/candidate binding changed')
        actual_version = store.get_strategy_version(actual_config['version_id'])
        if actual_version is None:
            raise ValueError('version missing')
        validate_strategy_version(actual_version['strategy_id'], actual_version['yaml_bytes'], actual_config['version_id'])
        if actual_version['yaml_bytes'] != data or (actual_candidate['yaml_sha256'] is not None
                                                    and actual_candidate['yaml_sha256'] != actual_config['version_id']):
            raise ValueError('campaign YAML binding changed')
        store.assert_window_is_in_sample(campaign_id=campaign_id, window_from=smoke_from, window_to=smoke_to)
        semantic = load_semantic_inputs(store, campaign_id=campaign_id, candidate_id=candidate_id, path=str(examples_path),
                                        expected_yaml_sha256=actual_config['version_id'], read_bytes=lambda p: Path(p).read_bytes())
        steps = 0
        initial_real_opt_in = (allow_real_approval_evidence and
                               candidate['state'] == CampaignState.TESTNET_PASSED.value)
        try:
            while steps < max_steps:
                row = store.get_candidate_full(candidate_id)
                state = CampaignState(row['state'])
                try:
                    sensitivity_budget, optimization_budget = compute_stage_budgets(
                        run_timeout_s, row['params_json'], sensitivity_timeout_s, optimization_timeout_s)
                except (ValueError, TypeError, AttributeError, OverflowError):
                    # Existing declaration validation remains the authority for malformed plans.
                    sensitivity_budget = optimization_budget = run_timeout_s
                if state in {CampaignState.APPROVED_FOR_REAL, CampaignState.CANDIDATE_REJECTED}:
                    return {'status': 'STOPPED', 'state': state.value, 'steps': steps}
                if state == CampaignState.TESTNET_PASSED and not initial_real_opt_in:
                    return {'status': 'AWAITING_OWNER', 'state': state.value, 'steps': steps,
                            'next_action': 'review evidence; rerun with --allow-real-approval-evidence to record APPROVED_FOR_REAL evidence (never arms mainnet)'}
                stage_for_gate = stage_inputs
                paper_evidence_id = None
                if state in {CampaignState.APPROVED_FOR_PAPER, CampaignState.PAPER_PASSED}:
                    evidence = EvidenceIngestStore(db_path)
                    kind = 'paper' if state == CampaignState.APPROVED_FOR_PAPER else 'testnet'
                    records = evidence.records(campaign_id, candidate_id, kind)
                    if not records:
                        return {'status': 'AWAITING_EVIDENCE', 'kind': kind, 'state': state.value,
                                'steps': steps, 'next_action': f'run_campaign.py ingest-evidence --kind {kind} ...'}
                    if kind == 'paper':
                        active = [record for record in records if record.get('superseded_by') is None]
                        if len(active) != 1:
                            return {'status': 'BLOCKED', 'state': state.value, 'steps': steps, 'error': 'paper evidence unavailable or ambiguous'}
                        paper_evidence_id = active[0]['evidence_id']
                        try:
                            snapshot, replay = evidence.verified_paper_inputs(campaign_id, candidate_id)
                        except EvidenceRejected as exc:
                            return {'status': 'BLOCKED', 'state': state.value, 'steps': steps, 'error': str(exc)}
                        stage_for_gate = replace(stage_inputs, paper_session_snapshot_path=snapshot,
                                                 paper_replay_results_dir=replay)
                    else:
                        missing = [flag for flag, value in (('--testnet-min-sessions', stage_inputs.testnet_min_sessions),
                                   ('--testnet-max-age-days', stage_inputs.testnet_max_age_days)) if value is None]
                        if missing:
                            raise ValueError('required to evaluate testnet gate: ' + ', '.join(missing))
                        try:
                            path, root = evidence.testnet_evidence_file(campaign_id, candidate_id, results_root)
                        except EvidenceRejected as exc:
                            return {'status': 'BLOCKED', 'state': state.value, 'steps': steps, 'error': str(exc)}
                        stage_for_gate = replace(stage_inputs, candidate_evidence_path=path, sessions_root=root)
                if steps:
                    timestamp = now_ms()
                    if isinstance(timestamp, bool) or not isinstance(timestamp, int) or timestamp < 0:
                        raise ValueError('clock must return nonnegative integer milliseconds')
                if state in {CampaignState.IDEA, CampaignState.GENERATED}:
                    # Pre-mint optimization (L4-L6): runs before static validation and
                    # only when the approved parameters declare it.
                    def opt_preflight():
                        # JD-A-113: the wrapper runs both Cribado and fresh Replay, so both
                        # preflights (incl. Replay fidelity freshness and IS OI coverage) gate it.
                        for stage_name in ('cribado', 'replay'):
                            report = collect_preflight(db_path, campaign_id, candidate_id, stage=stage_name,
                                                   providers=preflight_providers)
                            if not report['ok']:
                                return {'status': 'PREFLIGHT_BLOCKED', 'report': report}
                        return None

                    def opt_claim(digest):
                        opt_runs = StageRunStore(db_path, stage_clock, SystemProcessProbe())
                        attempt = opt_runs.claim(campaign_id, candidate_id, 'optimization', digest,
                            config['version_id'], owner_id, 60_000,
                            stage_clock() + int((optimization_budget + cleanup_timeout_s) * 1000),
                            expected_state=state.value)
                        if not attempt.acquired:
                            return {'status': 'BUSY', 'reason': attempt.reason,
                                    'run_id': (attempt.run or {}).get('run_id'), 'stage': 'optimization'}

                        active_blocking.update(runs=opt_runs, run_id=attempt.run['run_id'])
                        def release(ok):
                            active_blocking.clear()
                            if not cleanup_proven[0]:
                                return
                            if ok:
                                opt_runs.complete(attempt.run['run_id'], owner_id)
                            else:
                                opt_runs.fail(attempt.run['run_id'], owner_id)
                        return attempt, release

                    cleanup_proven[0] = True
                    optimization_runner = BoundedSubprocessRunner(run_timeout_s=optimization_budget, cleanup_timeout_s=cleanup_timeout_s)
                    def run_optimization(*args, **kwargs):
                        return run_bounded(optimization_runner, *args, **kwargs)
                    try:
                        optimized = optimization_checkpoint.run_checkpoint(
                            store=store, db_path=db_path, campaign_id=campaign_id, candidate_id=candidate_id,
                            config_id=config_id, config=config, base_yaml=data, staging_root=staging_root,
                            results_root=results_root, staged_name=name, runner=run_optimization, timestamp=timestamp,
                            actor=actor, preflight=opt_preflight, claim_run=opt_claim)
                    except subprocess.TimeoutExpired:
                        return {'status': 'BLOCKED', 'state': state.value, 'steps': steps,
                                'error': 'optimization timed out'}
                    except (OSError, ValueError, RuntimeError, ApprovalError) as exc:
                        return {'status': 'BLOCKED', 'state': state.value, 'steps': steps,
                                'error': f'optimization: {exc}'}
                    if optimized is not None:
                        optimized = {**optimized, 'steps': steps + 1}
                        if optimized['status'] != 'OPTIMIZED':
                            return optimized
                        remaining = max_steps - steps - 1
                        if remaining < 1:
                            return {**optimized, 'next_action': f"rerun with --config-id {optimized['config_id']}"}
                        return await _execute_library(
                            _advisories=_advisories, db_path=db_path, config_id=optimized['config_id'], campaign_id=campaign_id,
                            candidate_id=candidate_id, staging_root=staging_root, results_root=results_root,
                            examples_path=examples_path, smoke_from=smoke_from, smoke_to=smoke_to,
                            run_timeout_s=run_timeout_s, cleanup_timeout_s=cleanup_timeout_s, max_steps=remaining,
                            now_ms=now_ms, actor=actor, stage_inputs=stage_inputs, clock=clock,
                            preflight_providers=preflight_providers,
                            allow_real_approval_evidence=allow_real_approval_evidence,
                            sensitivity_timeout_s=sensitivity_timeout_s, optimization_timeout_s=optimization_timeout_s)
                if state in {CampaignState.IDEA, CampaignState.GENERATED, CampaignState.STATIC_VALIDATED,
                             CampaignState.SMOKE_PASSED, CampaignState.SEMANTIC_VERIFIED}:
                    claim = None
                    runs = None
                    def claim_for(dispatched_state):
                        nonlocal claim, runs
                        stage = 'smoke' if dispatched_state == CampaignState.STATIC_VALIDATED else 'semantic_verification'
                        from backend_nautilus.campaign.preflight import _coverage
                        providers = dict(preflight_providers or {})
                        coverage = providers.get('aggtrades_coverage_is', _coverage)
                        windows = ([(smoke_from, smoke_to)] if stage == 'smoke' else
                                   [(w.date_from, w.date_to) for w in semantic.day_windows])
                        def selected_coverage(_start, _end):
                            results = [coverage(start, end) for start, end in windows]
                            if any(not isinstance(r['complete'], bool) for r in results):
                                raise ValueError('invalid coverage')
                            return {'complete': all(r['complete'] for r in results),
                                    'missing_days': [day for r in results for day in r['missing_days']]}
                        providers['aggtrades_coverage_is'] = selected_coverage
                        report = collect_preflight(db_path, campaign_id, candidate_id, stage='replay', providers=providers,
                                               smoke_from=smoke_from, smoke_to=smoke_to)
                        if not report['ok']:
                            return {'status': 'PREFLIGHT_BLOCKED', 'report': report}
                        runs = StageRunStore(db_path, stage_clock, SystemProcessProbe())
                        plan = hashlib.sha256(json.dumps([stage, config['version_id'], smoke_from, smoke_to,
                            semantic.examples_file], sort_keys=True, default=str).encode()).hexdigest()
                        attempt = runs.claim(campaign_id, candidate_id, stage, plan, config['version_id'],
                            owner_id, 60_000, stage_clock() + int((run_timeout_s + cleanup_timeout_s) * 1000),
                            expected_state=dispatched_state.value)
                        if not attempt.acquired:
                            return {'status': 'BUSY', 'reason': attempt.reason,
                                    'run_id': (attempt.run or {}).get('run_id'), 'stage': stage}
                        claim = attempt
                        active_blocking.update(runs=runs, run_id=attempt.run['run_id'])
                        return None
                    cleanup_proven[0] = True
                    try:
                        outcome = advance_library_step(store, config_id=config_id, campaign_id=campaign_id,
                            candidate_id=candidate_id, staging_root=staging_root, now_ms=timestamp, actor=actor,
                            smoke_results_dir='', acceptance_examples=semantic.examples_file,
                            static_gate=StaticValidationGate(validate_static), smoke_gate=FreshSmoke(), semantic_gate=Semantic(),
                            claim_for=claim_for)
                    except subprocess.TimeoutExpired:
                        # Its text repeats the command line; report only that the budget expired.
                        if claim and cleanup_proven[0]:
                            runs.fail(claim.run['run_id'], owner_id)
                        return {'status': 'BLOCKED', 'state': state.value, 'steps': steps, 'error': 'step timed out'}
                    except (OSError, RuntimeError, ApprovalError) as exc:
                        if claim and cleanup_proven[0]:
                            runs.fail(claim.run['run_id'], owner_id)
                        return {'status': 'BLOCKED', 'state': state.value, 'steps': steps, 'error': str(exc)}
                    # A returned bounded runner has confirmed containment cleanup.
                    # An exception during the runner leaves child absence unknown,
                    # so retain SPAWNING for conservative operator recovery.
                    active_blocking.clear()
                    if claim and cleanup_proven[0]:
                        if outcome['status'] == 'ADVANCED':
                            runs.complete(claim.run['run_id'], owner_id)
                        else:
                            runs.fail(claim.run['run_id'], owner_id)
                    steps += 1
                    if outcome['status'] != 'ADVANCED':
                        return {**outcome, 'steps': steps}
                else:
                    spawning = {
                        CampaignState.MINTED: ('cribado', stage_inputs.cribado_results_dir),
                        CampaignState.CRIBADO_PASSED: ('replay', stage_inputs.replay_results_dir),
                        CampaignState.REPLAY_PASSED: ('wfo', stage_inputs.wfo_json_path),
                        CampaignState.WFO_PASSED: ('sensitivity', stage_inputs.robustness_json_path),
                        CampaignState.TRUE_WFO_PASSED: ('sensitivity', stage_inputs.robustness_json_path),
                        CampaignState.LATENCY_PASSED: ('oos', stage_inputs.oos_results_dir),
                    }
                    planned = spawning.get(state)
                    try:
                        params = json.loads(row['params_json']) if row['params_json'] else {}
                    except (ValueError, TypeError):
                        params = {}
                    true_wfo = (state == CampaignState.WFO_PASSED and isinstance(params, dict)
                                and 'true_wfo' in params)
                    if true_wfo:
                        try:
                            if not verified_dual_wfo(store, campaign_id, candidate_id):
                                StageRunStore(db_path, stage_clock, SystemProcessProbe()).recover_committed(
                                    campaign_id, candidate_id, 'wfo')
                            if not verified_dual_wfo(store, campaign_id, candidate_id):
                                return {'status': 'BLOCKED', 'state': state.value, 'steps': steps,
                                        'error': 'dual_wfo_required'}
                        except (OSError, ValueError, RuntimeError) as exc:
                            return {'status': 'BLOCKED', 'state': state.value, 'steps': steps,
                                    'error': f'dual_wfo_required: {exc}'}
                        for stage_name in ('cribado', 'replay'):
                            report = collect_preflight(db_path, campaign_id, candidate_id, stage=stage_name,
                                                   providers=preflight_providers)
                            if not report['ok']:
                                return {'status': 'PREFLIGHT_BLOCKED', 'report': report}
                        def true_wfo_claim(digest):
                            runs = StageRunStore(db_path, stage_clock, SystemProcessProbe())
                            attempt = runs.claim(campaign_id, candidate_id, 'true_wfo', digest,
                                config['version_id'], owner_id, 60_000,
                                stage_clock() + int((run_timeout_s + cleanup_timeout_s) * 1000),
                                expected_state=state.value)
                            if not attempt.acquired:
                                return {'status': 'BUSY', 'reason': attempt.reason,
                                        'run_id': (attempt.run or {}).get('run_id'), 'stage': 'true_wfo'}
                            active_blocking.update(runs=runs, run_id=attempt.run['run_id'])
                            def release(ok):
                                active_blocking.clear()
                                if cleanup_proven[0]:
                                    if ok:
                                        runs.complete(attempt.run['run_id'], owner_id)
                                    else:
                                        runs.fail(attempt.run['run_id'], owner_id)
                            return attempt, release

                        def true_wfo_runner(*args, **kwargs):
                            return run_bounded(bounded_runner, *args, **kwargs)

                        cleanup_proven[0] = True
                        try:
                            outcome = true_wfo_checkpoint.run_checkpoint(
                                store=store, db_path=db_path, campaign_id=campaign_id, candidate_id=candidate_id,
                                config_id=config_id, config=config, base_yaml=data, staging_root=staging_root,
                                results_root=results_root, staged_name=name, runner=true_wfo_runner, timestamp=timestamp,
                                actor=actor, preflight=lambda: None, claim_run=true_wfo_claim,
                                run_timeout_s=run_timeout_s)
                        except (OSError, ValueError, RuntimeError, ApprovalError) as exc:
                            return {'status': 'BLOCKED', 'state': state.value, 'steps': steps,
                                    'error': f'true WFO: {exc}'}
                        if outcome is not None:
                            if outcome['status'] != 'ADVANCED':
                                return {**outcome, 'steps': steps + (outcome['status'] == 'BLOCKED')}
                            steps += 1
                            continue
                    if planned and (planned[1] is None or planned[0] == 'cribado'):
                        report = collect_preflight(db_path, campaign_id, candidate_id, stage=planned[0],
                                               providers=preflight_providers)
                        if planned[1] is None:
                            blocked = not report['ok']
                        else:
                            blocked = any(item['id'] == 'depth_routing' and item['status'] != 'pass'
                                          for item in report['items'])
                        if blocked:
                            return {'status': 'PREFLIGHT_BLOCKED', 'report': report}
                    staged = stage_validated_yaml(staging_root, name, data, config['version_id'])
                    read_verified_staged_yaml(staged, config['version_id'])
                    class StateChanged(Exception):
                        pass

                    class CheckedStageRuns(StageRunStore):
                        def claim(self, *args, **kwargs):
                            if kwargs.get('expected_state') != state.value:
                                raise StateChanged()
                            return super().claim(*args, **kwargs)

                    class EvidenceChanged(Exception):
                        pass

                    class CheckedDriver(CampaignDriver):
                        async def _evaluate_stage(self, gate_id, ctx, inputs, poll_interval_s):
                            result = await super()._evaluate_stage(gate_id, ctx, inputs, poll_interval_s)
                            if gate_id == 'paper' and paper_evidence_id is not None:
                                active = [r['evidence_id'] for r in evidence.records(campaign_id, candidate_id, 'paper')
                                          if r.get('superseded_by') is None]
                                if active != [paper_evidence_id]:
                                    raise EvidenceChanged()
                                result = replace(result, details={**result.to_plain_dict(), 'evidence_id': paper_evidence_id})
                            return result

                    paper_claim = None
                    paper_runs = None
                    if paper_evidence_id is not None:
                        paper_runs = StageRunStore(db_path, stage_clock, SystemProcessProbe())
                        plan = hashlib.sha256(json.dumps(['paper', paper_evidence_id]).encode()).hexdigest()
                        paper_claim = paper_runs.claim(campaign_id, candidate_id, 'paper', plan,
                            config['version_id'], owner_id, 60_000,
                            stage_clock() + int((run_timeout_s + cleanup_timeout_s) * 1000), expected_state=state.value)
                        if not paper_claim.acquired:
                            return {'status': 'BUSY', 'reason': paper_claim.reason,
                                    'run_id': (paper_claim.run or {}).get('run_id'), 'stage': 'paper'}

                    stage_budget = sensitivity_budget if state in {CampaignState.WFO_PASSED, CampaignState.TRUE_WFO_PASSED} else run_timeout_s
                    factory.run_timeout_s = BoundedJobProcessFactory(
                        run_timeout_s=stage_budget, cleanup_timeout_s=cleanup_timeout_s).run_timeout_s
                    driver = CheckedDriver(store, campaign_id=campaign_id, candidate_id=candidate_id,
                        strategy_name=name, strategies_dir=str(staging_root), results_root=str(results_root),
                        logs_dir=str(results_root / 'logs'), job_manager=jobs,
                        owner_id=owner_id, clock=stage_clock,
                        stage_runs=CheckedStageRuns(db_path, stage_clock, SystemProcessProbe()),
                        stage_deadline_ms=stage_clock() + int((stage_budget + cleanup_timeout_s) * 1000),
                        run_timeout_s=run_timeout_s, defer_job_cleanup=True)
                    paper_finished = False
                    try:
                        approval_option = {'allow_approved_for_real': True} if initial_real_opt_in else {}
                        outcome = await driver.resume(now_ms=timestamp, actor=actor,
                            stage_inputs=stage_for_gate, **approval_option)
                        paper_finished = outcome.verdict in {Verdict.PASS, Verdict.FAIL}
                    except EvidenceChanged:
                        return {'status': 'BLOCKED', 'state': state.value, 'steps': steps,
                                'error': 'evidence superseded during evaluation'}
                    except StateChanged:
                        return {'status': 'BUSY', 'reason': 'state_changed'}
                    except StageRunBusy as exc:
                        if exc.reason == 'owner_opt_in_required':
                            return {'status': 'AWAITING_OWNER', 'state': CampaignState.TESTNET_PASSED.value,
                                    'steps': steps, 'next_action': 'review evidence; rerun with --allow-real-approval-evidence (never arms mainnet)'}
                        return {'status': 'BUSY', 'reason': exc.reason,
                                'run_id': exc.run.get('run_id'), 'stage': exc.run.get('stage')}
                    finally:
                        if paper_claim is not None:
                            if paper_finished:
                                paper_runs.complete(paper_claim.run['run_id'], owner_id, paper_evidence_id)
                            else:
                                paper_runs.fail(paper_claim.run['run_id'], owner_id)
                    steps += 1
                    if outcome.verdict in {Verdict.ENGINE_ERROR, Verdict.INCONCLUSIVE}:
                        return {'status': 'BLOCKED', 'state': store.get_candidate(candidate_id)['state'], 'steps': steps}
                after = store.get_candidate(candidate_id)['state']
                if after == state.value:
                    return {'status': 'NO_PROGRESS', 'state': after, 'steps': steps}
            return {'status': 'STEP_LIMIT', 'state': store.get_candidate(candidate_id)['state'], 'steps': steps}
        finally:
            if getattr(jobs, '_containment_failed', False):
                runs = StageRunStore(db_path, stage_clock, SystemProcessProbe())
                for run in runs.list_runs(candidate_id):
                    if run['owner_id'] == owner_id and run['status'] in ('SPAWNING', 'RUNNING'):
                        runs.mark_cleanup_unconfirmed(run['run_id'], owner_id)
                raise RuntimeError('owned job cleanup unconfirmed')
            cancelled = False
            tree_confirmed = False
            for job in jobs.jobs.values():
                if job.status == 'running':
                    try:
                        result = jobs.cancel(job.job_id)
                    except Exception:
                        result = {'status': 'error'}
                    if result['status'] != 'cancelled':
                        runs = StageRunStore(db_path, stage_clock, SystemProcessProbe())
                        for run in runs.list_runs(candidate_id):
                            if run['owner_id'] == owner_id and run['status'] in ('SPAWNING', 'RUNNING'):
                                runs.mark_cleanup_unconfirmed(run['run_id'], owner_id)
                        raise RuntimeError('owned job cleanup unconfirmed')
                    cancelled = True
                    tree_confirmed = tree_confirmed or getattr(job, 'proc', None) is not None
            if cancelled:
                probe = SystemProcessProbe()
                runs = StageRunStore(db_path, stage_clock, probe)
                for run in runs.list_runs(candidate_id):
                    if run['owner_id'] != owner_id or run['status'] not in ('SPAWNING', 'RUNNING'):
                        continue
                    if tree_confirmed:
                        runs.fail(run['run_id'], owner_id)
                        continue
                    if run['status'] != 'RUNNING':
                        continue
                    try:
                        identity = probe.identity(run['child_pid'])
                        gone = not identity.alive or (identity.created_at is not None
                                and identity.created_at != run['child_created_at'])
                        if gone:
                            runs.fail(run['run_id'], owner_id)
                    except ProbeError:
                        # Unknown child identity must remain active for recovery.
                        pass
