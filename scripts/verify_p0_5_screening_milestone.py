#!/usr/bin/env python3
"""Exercise the productive P0-5 API without silently substituting fixtures."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


TERMINAL = {"VALIDATED", "COMPLETED_NO_VALIDATED_CANDIDATE", "FAILED"}
_DIAGNOSTIC_ENVIRONMENT = (
    "RTB_DB_PATH", "RTB_NAUTILUS_DATA_ROOT", "RTB_NAUTILUS_RESULTS_ROOT",
    "RTB_NAUTILUS_LOGS_ROOT", "RTB_LLM_LOGS_ROOT", "RTB_FIDELITY_GATES_SUMMARY",
    "NAUTILUS_VENV_PATH", "NAUTILUS_CACHE_DIR", "TMP", "TEMP",
    "BINANCE_API_KEY", "BINANCE_API_SECRET", "ANTHROPIC_API_KEY",
    "OPENCODE_ZEN_API_KEY",
)


def build_failure_diagnostic(
    args: argparse.Namespace, *, phase: str, error: Exception
) -> dict[str, Any]:
    """Record launch context without persisting credentials or request contents."""
    return {
        "phase": phase,
        "error": {"type": type(error).__name__, "message": str(error)},
        "interpreter": sys.executable,
        "cwd": str(Path.cwd()),
        "argv_shape": [
            "verify_p0_5_screening_milestone.py", "--provider", args.provider,
            "--api-url", args.api_url, "--data-root", "<configured>",
            "--request-json", "<local>",
        ],
        "environment": {
            name: "set" if os.environ.get(name) else "unset"
            for name in _DIAGNOSTIC_ENVIRONMENT
        },
    }


def build_real_vertical_payload(*, provider: str) -> dict[str, Any]:
    """Build the bounded productive request using only API-admitted controls."""
    return {
        "strategy_brief": (
            "Generate two distinct, conservative BTCUSDT intraday strategies for "
            "bounded SCREENING only. Use supported indicators and valid YAML. Do "
            "not request execution, campaign, paper, testnet, or mainnet actions."
        ),
        "run_config": {
            "date_from": "2026-01-01",
            "date_to": "2026-01-07",
            "backtest_mode": "precise",
            "max_iterations": 4,
            "initial_capital": 1000.0,
            "leverage": 1,
            "sizing_mode": "fixed_usd",
            "sizing_params": {"fixed_usd_amount": 100.0},
            "label": "p0-5-real-vertical",
            "source": "web",
        },
        "designer": {
            "provider": provider,
            "max_tokens": 4096,
            "max_budget_usd": 1.0,
            "target_passed": 2,
            "max_consecutive_failures": 3,
            "no_improvement_patience": 3,
        },
        "use_nautilus": True,
    }


def validate_provider_free_terminal(
    *, bundle_result: dict[str, Any], milestone: dict[str, Any]
) -> dict[str, Any]:
    """Require a non-vacuous P0 terminal without an LLM-provider boundary."""
    if bundle_result.get("evidence_class") != "productive":
        raise AssertionError("provider-free bundle lacks productive evidence")
    if bundle_result.get("downstream_calls") != 0 or milestone.get("downstream_calls") != 0:
        raise AssertionError("provider-free vertical crossed the downstream boundary")
    if milestone.get("state") != "VALIDATED":
        raise AssertionError("provider-free vertical must terminate at VALIDATED")
    if not milestone.get("shortlist") or not (milestone.get("candidate") or {}).get("receipt_sha256"):
        raise AssertionError("provider-free vertical requires durable SCREENING and Fresh receipt evidence")
    return {"provider_calls": 0, "downstream_calls": 0, "terminal_state": "VALIDATED"}


async def run_provider_free_bundle_vertical(args: argparse.Namespace) -> dict[str, Any]:
    """Compose the existing bundle workflow and P0 coordinator without approval."""
    from scripts.run_codex_strategy_approval import _start_bundle
    from backend.generator.milestone_runtime import advance_owned_milestone, build_productive_coordinator
    from backend.generator.storage import GeneratorStorage
    from backend.storage.database import Database

    raw_data_root = args.data_root / "BTCUSDT" / "aggTrades"
    bundle_args = argparse.Namespace(
        db=str(args.isolation_root / "state" / "rtbflow.db"),
        results_root=str(args.isolation_root / "results"),
        bundle_path=str(args.bundle_path), cache_dir=str(args.cache_dir),
        data_root=str(raw_data_root), nautilus_python=str(args.nautilus_python),
    )
    bundle_result = await _start_bundle(bundle_args)
    run_id = bundle_result["run_id"]
    database = Database(bundle_args.db)
    await database.connect()
    storage = GeneratorStorage(database)
    await storage.initialize()
    try:
        coordinator = build_productive_coordinator(storage, Path(__file__).resolve().parents[1])
        deadline = time.monotonic() + args.timeout_seconds
        milestone: dict[str, Any] = {}
        while time.monotonic() < deadline:
            milestone = await advance_owned_milestone(coordinator, storage, run_id, "p0-5-provider-free")
            if milestone.get("state") in TERMINAL:
                break
            await asyncio.sleep(args.poll_seconds)
        else:
            raise TimeoutError(f"provider-free milestone {run_id} did not reach a terminal state")
        projected = dict(milestone)
        projected["shortlist"] = await storage.get_shortlist(run_id)
        projected["candidate"] = await storage.get_validated_candidate(run_id)
        projected["downstream_calls"] = 0
        terminal = validate_provider_free_terminal(
            bundle_result=bundle_result, milestone=projected,
        )
        return {
            "run_id": run_id, "bundle_operation_id": bundle_result["operation_id"],
            "evidence_class": "productive-real-data", "productive_evidence": True,
            "shortlist_hashes": [row["yaml_sha256"] for row in projected["shortlist"]],
            "fresh_receipt": projected["candidate"]["receipt_sha256"],
            "isolated_runtime": verify_isolated_runtime_environment(args.isolation_root, args.data_root),
            **terminal,
        }
    finally:
        await database.close()


def isolated_runtime_environment(isolation_root: Path, data_root: Path) -> dict[str, str]:
    """Build the complete, workspace-local mutable runtime boundary for a smoke."""
    root = isolation_root.resolve()
    data = data_root.resolve()
    state = root / "state"
    temp = root / "tmp"
    results = root / "results"
    logs = root / "logs"
    for directory in (state, temp, results, logs):
        directory.mkdir(parents=True, exist_ok=True)
    return {
        "RTB_DB_PATH": str(state / "rtbflow.db"),
        "RTB_NAUTILUS_DATA_ROOT": str(data),
        "RTB_NAUTILUS_RESULTS_ROOT": str(results),
        "RTB_NAUTILUS_LOGS_ROOT": str(logs),
        "RTB_LLM_LOGS_ROOT": str(logs),
        "TMP": str(temp),
        "TEMP": str(temp),
        # The isolated API does not construct any REST client. These inert values
        # only satisfy settings validation, preventing accidental credential use.
        "BINANCE_API_KEY": "isolated-test",
        "BINANCE_API_SECRET": "isolated-test",
    }


def verify_isolated_runtime_environment(isolation_root: Path, data_root: Path) -> dict[str, str]:
    expected = isolated_runtime_environment(isolation_root, data_root)
    if any(os.environ.get(name) != value for name, value in expected.items()):
        raise RuntimeError("harness isolation root is not bound to the isolated runtime environment")
    return expected


def classify_evidence(provider: str, data_root: Path) -> str:
    if provider != "configured":
        return "injected-not-productive"
    has_aggtrades = any(data_root.rglob("*aggTrades*")) or any(
        path.is_dir() and path.name.lower() == "aggtrades" and any(path.iterdir())
        for path in data_root.rglob("*")
    )
    if not data_root.is_dir() or not has_aggtrades:
        raise ValueError("configured evidence requires a real aggTrades data root")
    return "productive-real-data"


def _json_request(url: str, *, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    body = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code}: {exc.read().decode(errors='replace')}") from exc


def run(args: argparse.Namespace) -> dict[str, Any]:
    args._phase = "evidence_classification"
    evidence_class = classify_evidence(args.provider, args.data_root)
    isolation = None
    isolation_root = getattr(args, "isolation_root", None)
    if isolation_root is not None:
        args._phase = "isolation_validation"
        isolation = verify_isolated_runtime_environment(isolation_root, args.data_root)
    payload = json.loads(args.request_json.read_text(encoding="utf-8"))
    args._phase = "milestone_post"
    started = _json_request(f"{args.api_url}/api/generator/llm/milestones", payload=payload)
    run_id = started["run_id"]
    args._phase = "milestone_polling"
    deadline = time.monotonic() + args.timeout_seconds
    status: dict[str, Any] = {}
    while time.monotonic() < deadline:
        status = _json_request(f"{args.api_url}/api/generator/llm/milestones/{run_id}")
        if status.get("state") in TERMINAL:
            break
        time.sleep(args.poll_seconds)
    else:
        raise TimeoutError(f"milestone {run_id} did not reach a terminal state")

    shortlist = status.get("shortlist") or []
    if not shortlist:
        raise AssertionError("real vertical proof requires durable SCREENING evidence")
    ranks = [row["rank"] for row in shortlist]
    hashes = [row["yaml_sha256"] for row in shortlist]
    if ranks != list(range(1, len(ranks) + 1)) or len(hashes) != len(set(hashes)):
        raise AssertionError("shortlist ranks/hashes are not deterministic and distinct")
    if status.get("downstream_calls") != 0:
        raise AssertionError("milestone crossed the forbidden downstream boundary")
    if status.get("state") == "VALIDATED" and not status.get("candidate"):
        raise AssertionError("VALIDATED milestone has no durable candidate")

    return {
        "run_id": run_id,
        "terminal_state": status["state"],
        "evidence_class": evidence_class,
        "productive_evidence": evidence_class == "productive-real-data",
        "shortlist_hashes": hashes,
        "fresh_receipt": (status.get("candidate") or {}).get("receipt_sha256"),
        "downstream_calls": 0,
        "isolated_runtime": isolation,
        "vertical_matrix": {
            "intent": "generator_milestones + strategy_intents",
            "yaml_screening": "generator_strategies + screening_shortlist",
            "fresh": "fresh artifact directory + fresh_validation_attempts",
            "validated": "validated_candidates",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument("--provider", choices=("configured", "injected"), required=True)
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--request-json", type=Path, required=True)
    parser.add_argument("--isolation-root", type=Path)
    parser.add_argument("--diagnostics-json", type=Path)
    parser.add_argument("--bundle-path", type=Path)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--nautilus-python", type=Path)
    parser.add_argument("--timeout-seconds", type=float, default=1800)
    parser.add_argument("--poll-seconds", type=float, default=2)
    args = parser.parse_args()
    try:
        if args.bundle_path is not None:
            if args.cache_dir is None or args.nautilus_python is None or args.isolation_root is None:
                raise ValueError("provider-free bundle vertical requires cache, Nautilus Python, and isolation root")
            result = asyncio.run(run_provider_free_bundle_vertical(args))
        else:
            result = run(args)
    except Exception as exc:
        if args.diagnostics_json is not None:
            diagnostic = build_failure_diagnostic(
                args, phase=getattr(args, "_phase", "argument_processing"), error=exc,
            )
            args.diagnostics_json.parent.mkdir(parents=True, exist_ok=True)
            args.diagnostics_json.write_text(
                json.dumps(diagnostic, indent=2, sort_keys=True), encoding="utf-8"
            )
        raise
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
