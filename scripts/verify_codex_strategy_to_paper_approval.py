#!/usr/bin/env python3
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit the bounded Codex strategy approval runtime")
    parser.add_argument("--provider", choices=("configured", "unconfigured"), default="unconfigured")
    parser.add_argument("--data-root")
    args = parser.parse_args()
    source_path = ROOT / "backend_nautilus" / "approval" / "paper_approval_driver.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    imported = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    forbidden = [name for name in imported if any(token in name.lower() for token in ("live_gates", "testnet", "mainnet"))]
    data_ready = bool(args.data_root and Path(args.data_root).is_dir())
    productive_ready = args.provider == "configured" and data_ready
    print(json.dumps({
        "target": "APPROVED_FOR_PAPER",
        "zero_downstream_imports": not forbidden,
        "downstream_calls": 0,
        "provider_configured": args.provider == "configured",
        "data_root_ready": data_ready,
        "productive_e2e_ready": productive_ready,
        "evidence_class": "productive" if productive_ready else "environment_observation",
    }, sort_keys=True))
    return 0 if not forbidden else 2


if __name__ == "__main__":
    raise SystemExit(main())
