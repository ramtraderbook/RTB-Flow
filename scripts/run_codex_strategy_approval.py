#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.approval.service import ApprovalService
from backend_nautilus.approval.store import ApprovalStore


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Bounded Codex strategy approval operation")
    result.add_argument("--db", required=True)
    result.add_argument("--results-root", required=True)
    commands = result.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start")
    start.add_argument("--idempotency-key", required=True)
    start.add_argument("--candidate-id", required=True)
    start.add_argument("--strategy-name", required=True)
    start.add_argument("--yaml-path", required=True)
    start.add_argument("--yaml-sha256", required=True)
    status = commands.add_parser("status")
    status.add_argument("--operation-id", required=True)
    resume = commands.add_parser("resume")
    resume.add_argument("--operation-id", required=True)
    approve = commands.add_parser("approve")
    approve.add_argument("--operation-id", required=True)
    approve.add_argument("--checkpoint-id", required=True)
    approve.add_argument("--subject-sha256", required=True)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    service = ApprovalService(ApprovalStore(args.db), args.results_root)
    if args.command == "start":
        path = Path(args.yaml_path).resolve()
        value = service.start(args.idempotency_key, args.candidate_id, args.strategy_name, path.read_bytes(), args.yaml_sha256)
    elif args.command == "approve":
        value = service.approve(args.operation_id, args.checkpoint_id, args.subject_sha256)
    else:
        value = service.status(args.operation_id)
    print(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
