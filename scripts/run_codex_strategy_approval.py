#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.approval.bridge import validate_staging_input
from backend_nautilus.approval.contracts import UnsafeArtifact
from backend_nautilus.approval.service import ApprovalService, CandidateAdmissionError, validate_candidate_admission
from backend_nautilus.approval.store import ApprovalStore


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Bounded Codex strategy approval operation")
    result.add_argument("--db", required=True)
    result.add_argument("--results-root", required=True)
    commands = result.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start")
    start.add_argument("--idempotency-key", required=True)
    start.add_argument("--candidate-id", required=True)
    start.add_argument("--strategy-name", required=True, help="single safe filename, without the .yaml extension")
    start.add_argument("--yaml-path", required=True)
    start.add_argument("--yaml-sha256", required=True)
    status = commands.add_parser("status")
    status.add_argument("--operation-id", required=True)
    resume = commands.add_parser("resume", help="return receipt, request approval, or report missing runtime inputs")
    resume.add_argument("--operation-id", required=True)
    for option in ('staging-root', 'examples', 'smoke-from', 'smoke-to', 'actor',
                   'cribado-results-dir', 'replay-results-dir', 'oos-results-dir', 'wfo-json-path',
                   'robustness-json-path', 'scenarios-results-root', 'latency-results-root'):
        resume.add_argument('--' + option)
    resume.add_argument('--ts-ms', type=int)
    resume.add_argument('--run-timeout-s', type=float)
    resume.add_argument('--cleanup-timeout-s', type=float)
    from scripts.run_campaign import _positive_int, _probability
    resume.add_argument('--sensitivity-n-trials', type=_positive_int)
    resume.add_argument('--dsr-min', type=_probability)
    release = commands.add_parser("release-screening")
    release.add_argument("--operation-id", required=True)
    release.add_argument("--confirm-no-screening", action="store_true")
    approve = commands.add_parser("approve")
    approve.add_argument("--operation-id", required=True)
    approve.add_argument("--checkpoint-id", required=True)
    approve.add_argument("--subject-sha256", required=True)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "start":
        yaml_bytes = Path(args.yaml_path).resolve().read_bytes()
        try:
            validate_staging_input(args.results_root, args.strategy_name, yaml_bytes, args.yaml_sha256)
        except UnsafeArtifact as exc:
            print(str(exc), file=sys.stderr)
            return 2
        if not Path(args.db).is_file():
            print('campaign candidate missing or YAML hash mismatch', file=sys.stderr)
            return 2
        try:
            validate_candidate_admission(args.db, args.candidate_id, args.yaml_sha256)
        except CandidateAdmissionError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    service = ApprovalService(ApprovalStore(args.db), args.results_root)
    if args.command == "release-screening":
        try:
            stage_id = service.store.running_screening_stage(args.operation_id)
            value = service.store.operator_release_stage_run(stage_id, args.confirm_no_screening)
        except (KeyError, ValueError, sqlite3.Error) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    elif args.command == "start":
        try:
            value = service.start(args.idempotency_key, args.candidate_id, args.strategy_name, yaml_bytes, args.yaml_sha256)
        except CandidateAdmissionError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    elif args.command in {"resume", "status"}:
        try:
            def execute_step(config_id, campaign_id, candidate_id):
                from scripts.run_campaign import run_candidate
                required = ('staging_root', 'examples', 'smoke_from', 'smoke_to', 'actor',
                            'ts_ms', 'run_timeout_s', 'cleanup_timeout_s')
                if any(getattr(args, field) is None for field in required):
                    raise ValueError('resume runtime stage inputs are required')
                args.config_id, args.campaign_id, args.candidate_id = config_id, campaign_id, candidate_id
                args.max_steps = 1
                return run_candidate(args)
            value = (service.resume(args.operation_id, execute_step if any(
                        getattr(args, field) is not None for field in
                        ('staging_root', 'examples', 'smoke_from', 'smoke_to', 'actor',
                         'ts_ms', 'run_timeout_s', 'cleanup_timeout_s')) else None)
                     if args.command == "resume" else service.status(args.operation_id))
        except KeyError as exc:
            if exc.args != (args.operation_id,):
                raise
            print(f"unknown operation: {args.operation_id}", file=sys.stderr)
            return 2
        except (OSError, ValueError, RuntimeError, sqlite3.Error) as exc:
            print(str(exc), file=sys.stderr)
            return 2
    else:
        value = service.approve(args.operation_id, args.checkpoint_id, args.subject_sha256)
    print(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
    return 3 if value.get('status') == 'BUSY' else 0


if __name__ == "__main__":
    raise SystemExit(main())
