#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.approval.bridge import validate_staging_input
from backend_nautilus.approval.contracts import UnsafeArtifact
from backend_nautilus.approval.service import ApprovalService, CandidateAdmissionError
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
    service = ApprovalService(ApprovalStore(args.db), args.results_root)
    if args.command == "start":
        try:
            value = service.start(args.idempotency_key, args.candidate_id, args.strategy_name, yaml_bytes, args.yaml_sha256)
        except CandidateAdmissionError as exc:
            print(str(exc), file=sys.stderr)
            return 2
    elif args.command in {"resume", "status"}:
        try:
            value = (service.resume(args.operation_id) if args.command == "resume"
                     else service.status(args.operation_id))
        except KeyError as exc:
            if exc.args != (args.operation_id,):
                raise
            print(f"unknown operation: {args.operation_id}", file=sys.stderr)
            return 2
    else:
        value = service.approve(args.operation_id, args.checkpoint_id, args.subject_sha256)
    print(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
