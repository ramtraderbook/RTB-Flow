"""Library intake, parameter checkpoint and bounded execution; no financial approval."""
import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend_nautilus.campaign.authoring import approve_parameters, compute_params_sha256
from backend_nautilus.campaign.contracts import Verdict
from backend_nautilus.campaign.errors import CampaignError, InvalidApprovedParametersError
from backend_nautilus.campaign.states import CampaignState
from backend_nautilus.campaign.intake import add_variant, create, prepare, persist
from backend_nautilus.campaign.library import get_config_candidate_link, get_strategy_config
from backend_nautilus.campaign.library_runner import staged_strategy_name
from backend_nautilus.campaign.reporting import build_candidate_status_report
from backend_nautilus.campaign.store import CampaignStore


def status(db, config_id, campaign_id, candidate_id, staging_root=None):
    if not Path(db).is_file():
        raise ValueError('campaign database not found')
    with CampaignStore(db, read_only=True) as store, store.read_snapshot():
        link = get_config_candidate_link(store, config_id, candidate_id)
        if link is None or link['campaign_id'] != campaign_id:
            raise ValueError('campaign link not found')
        try:
            report = build_candidate_status_report(store, campaign_id=campaign_id, candidate_id=candidate_id)
            CampaignState(report.current_state)
            for stage in report.stages:
                if stage.verdict is not None:
                    Verdict(stage.verdict)
        except (OSError, ValueError, TypeError, RuntimeError, CampaignError, sqlite3.Error):
            raise ValueError('campaign status unavailable') from None
        stages = [dict(gate_id=stage.gate_id, present=stage.present, verdict=stage.verdict,
                       linked_to_transition=stage.linked_to_transition,
                       integrity_checked=stage.integrity_checked) for stage in report.stages]
        name = staged_strategy_name(config_id, campaign_id, candidate_id)
        result = dict(config_id=config_id, link_status=link['status'], campaign_id=report.campaign_id,
                      candidate_id=report.candidate_id, current_state=report.current_state, stages=stages,
                      staged_strategy_name=name, yaml_sha256=store.get_candidate_full(candidate_id)['yaml_sha256'])
        if staging_root is not None:
            directory = str(Path(staging_root).resolve())
            result['staging_dir'] = directory
            result['paper_launch_hint'] = (f'run_live_nautilus.py --strategy {name} --strategies-dir {directory} '
                                           f'--campaign-id {campaign_id} --candidate-id {candidate_id} '
                                           '(paper; Campaign never launches it)')
        return result


def approve_checkpoint(db, config_id, campaign_id, candidate_id, params_path, expected_hash, ts_ms):
    raw = Path(params_path).read_text(encoding='utf-8')
    from backend_nautilus.campaign.oos_policy import parse_params, require_policy
    params_hash = compute_params_sha256(raw)
    parsed = parse_params(raw)
    json.dumps(parsed, allow_nan=False)
    try:
        require_policy(parsed)
    except ValueError as exc:
        raise InvalidApprovedParametersError(str(exc)) from exc

    def validate(store):
        link = get_config_candidate_link(store, config_id, candidate_id)
        if link is None or link['campaign_id'] != campaign_id:
            raise ValueError('invalid link')
        config = get_strategy_config(store, config_id)
        if config is None or config['version_id'] != expected_hash:
            raise ValueError('invalid version')
        version = store.get_strategy_version(config['version_id'])
        document = yaml.safe_load(version['yaml_bytes'])
        if 'true_wfo' in parsed:
            from backend_nautilus.campaign.optimization_policy import validate_true_wfo
            validate_true_wfo(parsed['true_wfo'], parsed.get('optimization'), document)
        if isinstance(document, dict) and isinstance(document.get('parameters'), dict):
            from backend_nautilus.campaign.oos_policy import strategy_parameters, validate_strategy_parameters
            validate_strategy_parameters(document['parameters'])
            embedded = json.dumps(document['parameters'], allow_nan=False, sort_keys=True)
            projected = json.dumps(strategy_parameters(parsed), allow_nan=False, sort_keys=True)
            if compute_params_sha256(embedded) != compute_params_sha256(projected):
                raise ValueError('parameter mismatch')
        return store.get_candidate(candidate_id)['state']

    with CampaignStore(db, read_only=True) as store, store.read_snapshot():
        validate(store)
    with CampaignStore(db, create=False) as store:
        state = validate(store)
        approve_parameters(store, campaign_id=campaign_id, candidate_id=candidate_id,
                           params_json=raw, ts_ms=ts_ms)
    return dict(config_id=config_id, campaign_id=campaign_id, candidate_id=candidate_id,
                yaml_sha256=expected_hash, approved_params_sha256=params_hash, state=state)


from backend_nautilus.campaign.preflight import recommend_wfo
def _positive_int(value):
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError('must be a positive integer')
    return number


def _nonnegative_int(value):
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError('must be a nonnegative integer')
    return number


def _probability(value):
    number = float(value)
    if not 0 <= number <= 1:
        raise argparse.ArgumentTypeError('must be a finite probability between 0 and 1')
    return number


def _positive_float(value):
    number = float(value)
    if not number > 0 or number == float('inf'):
        raise argparse.ArgumentTypeError('must be a finite number > 0')
    return number


def _positive_probability(value):
    number = _probability(value)
    if number == 0:
        raise argparse.ArgumentTypeError('must be in (0, 1]')
    return number


def run_candidate(args):
    if args.ts_ms is not None and args.max_steps > 1:
        raise ValueError('--ts-ms requires --max-steps 1')
    # Lazy imports keep the existing intake/checkpoint commands independent.
    import asyncio
    from backend_nautilus.approval.library_execution import execute_library
    from backend_nautilus.campaign.driver import StageInputs
    from backend_nautilus.campaign.gates.analysis_gates import SensitivityThresholds

    def absolute(value):
        return None if value is None else str(Path(value).resolve())

    stage = StageInputs(
        testnet_min_sessions=getattr(args, 'testnet_min_sessions', None),
        testnet_max_age_days=getattr(args, 'testnet_max_age_days', None),
        cribado_results_dir=absolute(args.cribado_results_dir),
        replay_results_dir=absolute(args.replay_results_dir),
        oos_results_dir=absolute(args.oos_results_dir),
        wfo_json_path=absolute(args.wfo_json_path),
        wfo_max_fold_profit_share=getattr(args, 'wfo_max_fold_profit_share', None),
        wfo_seconds_per_day=getattr(args, 'wfo_seconds_per_day', None),
        wfo_fixed_overhead_s=getattr(args, 'wfo_fixed_overhead_s', None),
        wfo_workers=getattr(args, 'wfo_workers', None),
        robustness_json_path=absolute(args.robustness_json_path),
        sensitivity_n_trials=args.sensitivity_n_trials,
        sensitivity_thresholds=None if args.dsr_min is None else SensitivityThresholds(dsr_min=args.dsr_min),
        oat_min_robust_fraction=getattr(args, 'oat_min_robust_fraction', 0.5),
        accept_scenarios_caution=getattr(args, 'accept_scenarios_caution', False),
        results_root=absolute(args.results_root if args.scenarios_results_root is None else args.scenarios_results_root),
        latency_results_root=absolute(args.results_root if args.latency_results_root is None else args.latency_results_root))
    return asyncio.run(execute_library(
        db_path=absolute(args.db), config_id=args.config_id, campaign_id=args.campaign_id,
        candidate_id=args.candidate_id, staging_root=absolute(args.staging_root),
        results_root=absolute(args.results_root), examples_path=absolute(args.examples),
        smoke_from=args.smoke_from, smoke_to=args.smoke_to, run_timeout_s=args.run_timeout_s,
        cleanup_timeout_s=args.cleanup_timeout_s, max_steps=args.max_steps,
        now_ms=lambda: args.ts_ms if args.ts_ms is not None else int(time.time() * 1000),
        actor=args.actor, stage_inputs=stage,
        allow_real_approval_evidence=getattr(args, 'allow_real_approval_evidence', False),
        # Only forwarded when set, so an unchanged command keeps the exact previous call.
        **{key: value for key, value in (('sensitivity_timeout_s', getattr(args, 'sensitivity_timeout_s', None)),
                                         ('optimization_timeout_s', getattr(args, 'optimization_timeout_s', None)))
           if value is not None}))


class _CampaignArgumentParser(argparse.ArgumentParser):
    def _get_option_tuples(self, option_string):
        matches = super()._get_option_tuples(option_string)
        # Exclude only the new safety opt-in from abbreviation matching, so
        # existing options retain their previous unique and ambiguous prefixes.
        if option_string.partition('=')[0] != '--accept-scenarios-caution':
            return [match for match in matches if match[1] != '--accept-scenarios-caution']
        return matches


def main():
    parser = argparse.ArgumentParser(description='Campaign library intake, explicit parameter checkpoint and bounded execution (no financial approval or live arming).')
    commands = parser.add_subparsers(dest='command', required=True, parser_class=_CampaignArgumentParser)
    recommend = commands.add_parser('recommend-wfo', description='Read-only fixed WFO recommendation; never executes or approves.')
    source = recommend.add_mutually_exclusive_group(required=True)
    source.add_argument('--brief', help='JSON brief containing timeframe, is_from and is_to.')
    source.add_argument('--campaign-id', help='Campaign whose frozen brief supplies the IS window.')
    source.add_argument('--config-id', help='Configuration whose brief supplies the IS window.')
    recommend.add_argument('--db', help='Existing database; required for campaign or config.')
    intake = commands.add_parser('import-yaml', description=(
        'Registers a library request only; does not create or advance a Campaign, '
        'mint, evaluate, or grant approval.'))
    for option in ('yaml', 'expected-sha256', 'strategy-id', 'brief', 'db'):
        intake.add_argument('--' + option, required=True)
    create_parser = commands.add_parser('create', description=(
        'Create an IDEA and an unverified request link; no mint, evaluation or financial approval.'))
    for option in ('config-id', 'campaign-id', 'candidate-id', 'db'):
        create_parser.add_argument('--' + option, required=True)
    create_parser.add_argument('--ts-ms', type=int, required=True)
    variant = commands.add_parser('add-variant', description='Add an IDEA variant before OOS reservation and funnel freeze.')
    for option in ('db', 'campaign-id', 'candidate-id', 'config-id'):
        variant.add_argument('--' + option, required=True)
    variant.add_argument('--ts-ms', type=int, default=None, help='Caller timestamp in milliseconds; defaults to current time.')
    status_parser = commands.add_parser('status', description=(
        'Read persisted campaign progress only; no execution or approval.'))
    for option in ('db', 'config-id', 'campaign-id', 'candidate-id'):
        status_parser.add_argument('--' + option, required=True)
    status_parser.add_argument('--staging-root', help='Staging directory for the read-only paper launch hint.')
    approval = commands.add_parser('approve-parameters', description=(
        'Explicit operator parameter checkpoint; orchestration stops and waits. '
        'Not financial approval, execution, promotion or arming.'))
    for option in ('db', 'config-id', 'campaign-id', 'candidate-id', 'params', 'expected-yaml-sha256'):
        approval.add_argument('--' + option, required=True)
    approval.add_argument('--ts-ms', type=int, required=True)
    run = commands.add_parser('run', description=(
        'Start or resume a linked candidate from persisted state; no implicit parameter approval. '
        'Exit 3 means a stage run is BUSY. Exit 0 means normal completion, 2 error, 4 preflight blocked, 5 awaiting evidence or owner approval. '
        'Stops at checkpoints or failures; evaluates ingested evidence only after paper approval. Never executes paper/testnet/real.'))
    for option in ('db', 'config-id', 'campaign-id', 'candidate-id', 'staging-root',
                   'examples', 'smoke-from', 'smoke-to', 'actor'):
        run.add_argument('--' + option, required=True)
    default_results = str(Path(__file__).resolve().parents[1] / 'results')
    run.add_argument('--results-root', default=default_results, help='Defaults to repository results; pass the identical non-default root to ingest-evidence --evidence-root.')
    run.add_argument('--ts-ms', type=int, help='Fixed metadata timestamp for testing only; requires --max-steps 1. Otherwise read wall clock per step (not exchange sim-time).')
    run.add_argument('--run-timeout-s', type=float, required=True, help='Finite positive per-process run budget; not a global deadline.')
    run.add_argument('--cleanup-timeout-s', type=float, required=True, help='Finite positive per-process cleanup budget.')
    run.add_argument('--sensitivity-timeout-s', type=_positive_float, help='Override the OAT sensitivity wrapper budget in seconds.')
    run.add_argument('--optimization-timeout-s', type=_positive_float, help='Override the optimization wrapper budget in seconds.')
    run.add_argument('--max-steps', type=int, required=True, help='Positive maximum number of persisted advancement attempts.')
    for option in ('cribado-results-dir', 'replay-results-dir', 'oos-results-dir', 'wfo-json-path',
                   'robustness-json-path', 'scenarios-results-root', 'latency-results-root'):
        run.add_argument('--' + option, help='Existing stage evidence path; supplying it does not generate a fresh run.')
    run.add_argument('--sensitivity-n-trials', type=_positive_int, help='Research trial count override (minimum 2 and current ledger count); omitted uses the ledger with a floor of 2.')
    run.add_argument('--dsr-min', type=_probability, help='Explicit DSR probability floor [0,1]; no financial default.')
    run.add_argument('--oat-min-robust-fraction', type=_probability, default=0.5, help='Minimum OAT robust fraction [0,1] (default 0.5).')
    run.add_argument('--wfo-max-fold-profit-share', type=_positive_probability, help='Optional maximum profitable-fold share (0,1]; RTB-MT5 reference 0.65, no default applied.')
    run.add_argument('--wfo-seconds-per-day', type=_positive_float, help='Optional WFO replay timeout basis (seconds per replay day) passed to run_wfo_nautilus.py; default: its own (161). Timeout only, never a verdict input.')
    run.add_argument('--wfo-fixed-overhead-s', type=_positive_float, help='Optional fixed per-replay overhead (seconds) for the WFO replay timeout; default: run_wfo_nautilus.py own (600).')
    run.add_argument('--wfo-workers', type=_positive_int, help='Optional maximum concurrent WFO segments; omitted uses the WFO default (1).')
    policy_help = 'required to evaluate the testnet gate; project policy suggests 20 / 30 (MAINNET_MIN_TESTNET_SESSIONS / MAINNET_EVIDENCE_MAX_AGE_DAYS)'
    run.add_argument('--testnet-min-sessions', type=_positive_int, help=policy_help)
    run.add_argument('--testnet-max-age-days', type=_nonnegative_int, help=policy_help)
    run.add_argument('--accept-scenarios-caution', action='store_true', help='Explicitly accept a bound fresh scenarios CAUTION (full flag spelling required); repeat when scenarios are re-evaluated. Does not change thresholds.')
    run.add_argument('--allow-real-approval-evidence', action='store_true', help='records APPROVED_FOR_REAL evidence only; never arms mainnet')
    preflight = commands.add_parser('preflight', description='Read-only readiness report. Exit 0 if ready, 4 if blocked; OOS coverage is deferred.')
    for option in ('db', 'campaign-id', 'candidate-id'):
        preflight.add_argument('--' + option, required=True)
    preflight.add_argument('--smoke-from', help='Optional inclusive smoke start day; requires --smoke-to.')
    preflight.add_argument('--smoke-to', help='Optional inclusive smoke end day; requires --smoke-from.')
    preflight.add_argument('--stage', choices=('cribado', 'replay', 'wfo', 'sensitivity', 'scenarios', 'latency', 'oos', 'approved_for_paper'))
    funnel = commands.add_parser('funnel', description='Manage a frozen Replay shortlist; no financial approval.')
    funnel_commands = funnel.add_subparsers(dest='funnel_command', required=True)
    for name in ('open', 'freeze', 'status', 'discard'):
        sub = funnel_commands.add_parser(name, description=f'{name.capitalize()} the campaign funnel.')
        sub.add_argument('--db', required=True)
        sub.add_argument('--campaign-id', required=True)
        if name == 'open':
            sub.add_argument('--k', type=_positive_int, default=2, help='Maximum shortlist size (default 2).')
        elif name == 'discard':
            sub.add_argument('--candidate-id', required=True)
            sub.add_argument('--reason', required=True)
    ingest = commands.add_parser('ingest-evidence', description='Copy offline paper or testnet evidence; never launch a session.')
    for option in ('db', 'campaign-id', 'candidate-id', 'session-dir'):
        ingest.add_argument('--' + option, required=True)
    ingest.add_argument('--kind', choices=('paper', 'testnet'), required=True)
    ingest.add_argument('--replay-dir')
    ingest.add_argument('--supersede', metavar='EVIDENCE_ID', help='Replace the active paper evidence before its verdict.')
    ingest.add_argument('--supersede-reason', metavar='TEXT', help='Required reason for replacing paper evidence.')
    ingest.add_argument('--evidence-root', default=default_results, help='Defaults to repository results; pass the identical non-default root to run --results-root.')
    ingest.add_argument('--ts-ms', type=int)
    evidence = commands.add_parser('evidence', description='Inspect ingested evidence.')
    evidence_commands = evidence.add_subparsers(dest='evidence_command', required=True)
    listing = evidence_commands.add_parser('list', description='List ingested evidence.')
    for option in ('db', 'campaign-id', 'candidate-id'):
        listing.add_argument('--' + option, required=True)
    listing.add_argument('--kind', choices=('paper', 'testnet'))
    watchdog = commands.add_parser('watchdog', description='On-demand diagnostics only; never recovers or relaunches. Alerts do not change exit status.')
    watchdog.add_argument('--db', required=True)
    watchdog.add_argument('--campaign-id')
    watchdog.add_argument('--now-ms', type=int, help='Injected UTC milliseconds; defaults to current time.')
    watchdog.add_argument('--dry-run', action='store_true', help='Read alerts without recording episodes.')
    events = commands.add_parser('events', description='Read campaign event history; earlier history may be incomplete.')
    events.add_argument('--db', required=True)
    events.add_argument('--campaign-id', required=True)
    jobs = commands.add_parser('jobs', description='List durable stage runs.')
    jobs.add_argument('--db', required=True)
    jobs.add_argument('--candidate-id')
    release = commands.add_parser('release-run', description='Release an abandoned run after confirming no child remains.')
    release.add_argument('--db', required=True)
    release.add_argument('--run-id', required=True)
    release.add_argument('--confirm-no-child', action='store_true', required=True)
    args = parser.parse_args()
    if args.command == 'run' and args.wfo_json_path is not None and args.wfo_workers is not None:
        run.error('--wfo-json-path cannot be combined with --wfo-workers')
    try:
        if args.command == 'recommend-wfo':
            if args.brief:
                brief = json.loads(Path(args.brief).read_text(encoding='utf-8'))
            else:
                if not args.db or not Path(args.db).is_file():
                    raise ValueError('existing campaign database required')
                with CampaignStore(args.db, read_only=True, sidecar_free=True) as store, store.read_snapshot():
                    if args.campaign_id:
                        campaign = store.get_campaign_full(args.campaign_id)
                        if campaign is None:
                            raise ValueError('campaign not found')
                        brief = json.loads(campaign['brief_json'])
                    else:
                        config = get_strategy_config(store, args.config_id)
                        if config is None:
                            raise ValueError('config not found')
                        brief = config['brief']
            result = recommend_wfo(brief)
        elif args.command in ('ingest-evidence', 'evidence'):
            if not Path(args.db).is_file():
                raise ValueError('campaign database not found')
            from backend_nautilus.campaign.evidence_ingest import EvidenceIngestStore
            store = EvidenceIngestStore(args.db)
            if args.command == 'ingest-evidence':
                result = store.ingest(args.kind, args.campaign_id, args.candidate_id,
                                      args.session_dir, args.ts_ms if args.ts_ms is not None else int(time.time() * 1000),
                                      replay_dir=args.replay_dir, evidence_root=args.evidence_root,
                                      supersede=args.supersede, supersede_reason=args.supersede_reason)
            else:
                result = store.records(args.campaign_id, args.candidate_id, args.kind)
        elif args.command == 'funnel':
            if not Path(args.db).is_file():
                raise ValueError('campaign database not found')
            from backend_nautilus.campaign.funnel import FunnelStore
            funnels = FunnelStore(args.db)
            if args.funnel_command == 'open':
                funnels.open_funnel(args.campaign_id, args.k)
            elif args.funnel_command == 'freeze':
                funnels.freeze(args.campaign_id, int(time.time() * 1000))
            elif args.funnel_command == 'discard':
                funnels.discard(args.campaign_id, args.candidate_id, args.reason, int(time.time() * 1000))
            result = funnels.status(args.campaign_id)
            if result['funnel'] is None:
                raise ValueError('campaign funnel not found')
        elif args.command in ('watchdog', 'events'):
            if not Path(args.db).is_file():
                raise ValueError('campaign database not found')
            with CampaignStore(args.db, read_only=True, create=False, sidecar_free=True) as reader:
                has_events = reader._has_events_table()
            recording = args.command == 'watchdog' and has_events and not args.dry_run
            with CampaignStore(args.db, read_only=not recording, create=False, sidecar_free=not recording) as store:
                if args.command == 'events':
                    result = store.list_events(args.campaign_id) if has_events else []
                else:
                    from backend_nautilus.campaign.watchdog import evaluate
                    result = evaluate(store, now_ms=args.now_ms if args.now_ms is not None else int(time.time() * 1000),
                                      heartbeat_ms=None, budgets={}, campaign_id=args.campaign_id, record=recording)
                from backend_nautilus.api.campaign_routes import _redact_items
                result = _redact_items(store, result)
                if not has_events:
                    note = 'absent (database predates campaign events)'
                    result = ({'events': result, 'events_table': note} if args.command == 'events' else
                              {'alerts': result, 'recorded': False, 'events_table': note})
        elif args.command in ('jobs', 'release-run'):
            if not Path(args.db).is_file():
                raise ValueError('campaign database not found')
            from backend_nautilus.campaign.stage_runs import StageRunStore
            from backend_nautilus.campaign.process_identity import SystemProcessProbe
            runs = StageRunStore(args.db, lambda: int(time.time() * 1000), SystemProcessProbe())
            if args.command == 'jobs':
                now = int(time.time() * 1000)
                fields = ('run_id', 'candidate_id', 'stage', 'status', 'attempt', 'owner_pid', 'child_pid', 'deadline_at_ms')
                result = [{**{key: row[key] for key in fields}, 'heartbeat_age_ms': max(0, now - row['heartbeat_at_ms'])} for row in runs.list_runs(args.candidate_id)]
            else:
                runs.operator_release(args.run_id, args.confirm_no_child)
                result = {'run_id': args.run_id, 'status': 'ABANDONED'}
        elif args.command == 'run':
            result = run_candidate(args)
        elif args.command == 'preflight':
            from backend_nautilus.campaign.preflight import run_preflight
            result = run_preflight(args.db, args.campaign_id, args.candidate_id, stage=args.stage,
                                   smoke_from=args.smoke_from, smoke_to=args.smoke_to)
        elif args.command == 'approve-parameters':
            try:
                result = approve_checkpoint(args.db, args.config_id, args.campaign_id,
                    args.candidate_id, args.params, args.expected_yaml_sha256, args.ts_ms)
            except InvalidApprovedParametersError as exc:
                if str(exc).startswith(('oos policy', 'invalid oos policy')):
                    raise ValueError(str(exc)) from None
                raise ValueError('parameter approval unavailable') from None
            except (OSError, ValueError, TypeError, RuntimeError, CampaignError, sqlite3.Error, yaml.YAMLError):
                raise ValueError('parameter approval unavailable') from None
        elif args.command == 'add-variant':
            result = add_variant(args.db, args.config_id, args.campaign_id, args.candidate_id,
                                 args.ts_ms if args.ts_ms is not None else int(time.time() * 1000))
        elif args.command == 'create':
            result = create(args.db, args.config_id, args.campaign_id, args.candidate_id, args.ts_ms)
        elif args.command == 'status':
            result = status(args.db, args.config_id, args.campaign_id, args.candidate_id, args.staging_root)
        else:
            yaml_bytes = Path(args.yaml).read_bytes()
            brief_bytes = Path(args.brief).read_bytes()
            brief = prepare(args.strategy_id, yaml_bytes, args.expected_sha256, brief_bytes)
            result = persist(args.db, args.strategy_id, yaml_bytes, args.expected_sha256, brief)
    except (OSError, ValueError, TypeError, RuntimeError, KeyError, CampaignError, sqlite3.Error) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(',', ':')))
    if isinstance(result, dict) and result.get('status') == 'BUSY':
        return 3
    if (args.command == 'preflight' and not result['ok']) or (isinstance(result, dict) and result.get('status') == 'PREFLIGHT_BLOCKED'):
        return 4
    if args.command == 'run' and result.get('status') in {'AWAITING_EVIDENCE', 'AWAITING_OWNER', 'AWAITING_APPROVAL'}:
        return 5
    return 0


if __name__ == '__main__':
    sys.exit(main())
