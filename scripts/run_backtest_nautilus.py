#!/usr/bin/env python3
"""CLI for RTB-Flow Nautilus backtester (single-strategy, precise mode).

Mirrors the interface of scripts/run_backtest.py but uses the Nautilus
engine (backend_nautilus/) instead of the legacy engine (backend/).

Usage:
    python scripts/run_backtest_nautilus.py \\
        --strategy 05152026_diagnostic_vwap_tap_fidelity \\
        --from 2026-03-10 --to 2026-03-10

    python scripts/run_backtest_nautilus.py \\
        --strategy 05142026_test_generator_manual_vah_position_only \\
        --from 2026-03-01 --to 2026-03-15 \\
        --capital 1000 --leverage 10 --verbose

Notes:
  - Mode is always "precise" (aggTrades tick-by-tick). fast/full not supported yet.
  - Single-strategy only. Multi-strategy concurrent runs are deferred (known debt).
  - The Nautilus venv must be on PATH or specified via PYTHON env var.
    Recommended: run directly with .venv-nautilus/Scripts/python.exe
"""

import argparse
import hashlib
import json
import logging
import math
import os
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack
from decimal import Decimal
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional



# ── Path setup ─────────────────────────────────────────────────────────────────
# Project root (RTB-Flow-v1.0)
_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(_SCRIPT_DIR)

def _fidelity_summary_path(
    project_root: str, environ: dict[str, str] | None = None
) -> str:
    env = os.environ if environ is None else environ
    return env.get(
        "RTB_FIDELITY_GATES_SUMMARY",
        os.path.join(project_root, "fidelity_gates_summary.json"),
    )


FIDELITY_GATES_SUMMARY = _fidelity_summary_path(PROJECT_ROOT)
EXPECTED_FIDELITY_GATES = ["wall_clock", "determinism", "signal_parity", "trade_parity"]
RESULT_VALIDATED = "VALIDATED"
RESULT_SCREENING = "SCREENING"
RESULT_EXPERIMENTAL = "EXPERIMENTAL"
RESULT_BLOCKED = "BLOCKED"
# ADR-2: compat_fixed_slippage (TradeSimulator) is a regression/baseline tool, not a
# promoted native run.  It must NOT report VALIDATED — COMPAT signals to all consumers
# that fills come from the legacy simulator, not from Nautilus native execution.
RESULT_COMPAT = "COMPAT"

# Gate summary older than this is considered stale → treated as "untested"
# (conservative: unknown freshness never grants VALIDATED).
_GATE_STALENESS_DAYS = 7

# Marker written on the end-of-data synthetic close row (last open position at
# end of data). Mirrors metrics.py::calculate_from_event_ledger — kept in sync so
# the persisted trades.json and the metrics computation exclude the exact same row.
_EOD_SYNTHETIC_MARKER = "native_end_of_data_synthetic"

# R2-003: fraction of in-scope funding windows that must go uncharged before
# the coverage banner downgrades from "full" to "partial". Named so both the
# production banner and its test reference the same constant instead of a
# bare 0.05 magic number.
_FUNDING_PARTIAL_COVERAGE_THRESHOLD = 0.05

logger = logging.getLogger(__name__)


def run_l2_manifest_backtest(request, *, gate_evidence):
    """Internal-only L2 seam; only a validated context reaches the coordinator."""
    from backend_nautilus.backtest.l2_manifest import ValidatedL2Context
    from backend_nautilus.backtest.l2_runner import run_l2_replay, run_validated_l2_replay
    if isinstance(request, ValidatedL2Context):
        _reject_bound_l2_value_indicator(getattr(request, "loaded_strategy", None))
        if any(value == "failed" for value in gate_evidence.values()):
            raise RuntimeError("L2 replay blocked by failed fidelity gates")
        return run_validated_l2_replay(request, gate_evidence=gate_evidence)
    return run_l2_replay(request, gate_evidence=gate_evidence)


def _reject_bound_l2_value_indicator(loaded_strategy) -> None:
    """Fail loudly before the hashed bound-L2 planner sees value_indicator.

    The bound-L2 branch in engine_runner.py computes its plan internally and
    cannot be edited (hashed surface); this unhashed CLI/seam layer blocks a
    strategy whose right operand would otherwise be silently omitted.
    """
    strategies = getattr(loaded_strategy, "strategies", None) or {}
    for strategy in strategies.values():
        conditions = list(getattr(strategy, "required_conditions", ()) or ())
        optional = getattr(strategy, "optional_conditions", None)
        if optional is not None:
            conditions.extend(getattr(optional, "conditions", ()) or ())
        for condition in conditions:
            value_indicator = getattr(condition, "value_indicator", None)
            if value_indicator is None:
                continue
            value_timeframe = getattr(condition, "value_timeframe", None)
            key = f"{value_indicator}_{value_timeframe}" if value_timeframe else value_indicator
            raise ValueError(
                "nautilus_l2_fill bound L2 replay does not support value_indicator "
                f"comparison conditions (strategy '{getattr(strategy, 'name', '?')}', "
                f"condition '{getattr(condition, 'description', '')}', registry key '{key}'): "
                "the bound-L2 planner cannot include the right-operand actor dependency."
            )


def _run_l2_cli(args: argparse.Namespace, *, gate_evidence: dict | None = None):
    """Run only an explicitly authority-bound productive L2 bundle."""
    values = (
        ("--l2-manifest-path", getattr(args, "l2_manifest_path", None)),
        ("--l2-authority-path", getattr(args, "l2_authority_path", None)),
        ("--l2-project-id", getattr(args, "l2_project_id", None)),
    )
    missing = [name for name, value in values if not value]
    if missing:
        raise ValueError("nautilus_l2_fill requires " + ", ".join(missing))
    from backend_nautilus.backtest.l2_manifest import validate_replay_bundle

    context = validate_replay_bundle(
        args.l2_manifest_path,
        args.l2_authority_path,
        project_id=args.l2_project_id,
    )
    loaded = getattr(context, "loaded_strategy", None)
    tif_offenders = [
        strategy for strategy in (getattr(loaded, "strategies", {}) or {}).values()
        if getattr(getattr(strategy, "execution", None), "uses_limit_tif_entry", False)
    ]
    if tif_offenders:
        from backend_nautilus.signals.models import IntrabarEvaluationUnsupportedError

        details = ", ".join(
            f"'{strategy.name}' (execution.entry_order={strategy.execution.entry_order})"
            for strategy in tif_offenders
        )
        raise IntrabarEvaluationUnsupportedError(
            f"Strategy/ies {details} use execution.entry_order=limit_fok/limit_ioc, "
            "which is not supported in nautilus_l2_fill; use a fresh Replay "
            "Nautilus nautilus_trade_fill."
        )
    _reject_bound_l2_value_indicator(getattr(context, "loaded_strategy", None))
    evidence = get_gate_status(_fidelity_summary_path(PROJECT_ROOT)) if gate_evidence is None else gate_evidence
    return run_l2_manifest_backtest(context, gate_evidence=evidence)

_L2_PERSIST_FAULT: str | None = None  # Test-only deterministic fault injection.


def _l2_fsync_directory(directory: Path) -> None:
    """Durably record a replacement on platforms that permit directory fsync."""
    try:
        descriptor = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _l2_write_fsynced(path: Path, content: bytes) -> None:
    with open(path, "xb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def _l2_replace(source: Path, destination: Path) -> None:
    """Retry transient Windows sharing failures without weakening atomic replacement."""
    for attempt in range(3):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if attempt == 2:
                raise
            time.sleep(0.02 * (attempt + 1))


def _persist_l2_metrics(target: Path, normalized_audit: bytes) -> str:
    """Atomically persist one canonical L2 envelope and return its byte identity."""
    try:
        audit = json.loads(normalized_audit.decode("utf-8"))
        if not isinstance(audit, dict):
            raise ValueError("audit must be an object")
        if (
            audit.get("result_class") != "EXPERIMENTAL"
            or audit.get("promotion_allowed") is not False
            or audit.get("scope") != "backtest_only"
        ):
            raise ValueError("audit is not sealed experimental backtest evidence")
        envelope = {
            "execution_mode": "nautilus_l2_fill",
            "l2_audit_sha256": hashlib.sha256(normalized_audit).hexdigest(),
            "l2_experimental_audit": audit,
            "promotion_allowed": False,
            "result_class": "EXPERIMENTAL",
            "scope": "backtest_only",
        }
        content = json.dumps(envelope, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
    except (UnicodeDecodeError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise OSError("L2 audit persistence rejected noncanonical audit") from exc

    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    nonce = uuid.uuid4().hex
    temporary = target.parent / f".{target.name}.l2-{nonce}.tmp"
    backup = target.parent / f".{target.name}.l2-{nonce}.bak"
    had_target = target.exists()
    replaced = False
    try:
        if had_target:
            _l2_write_fsynced(backup, target.read_bytes())
            _l2_fsync_directory(target.parent)
        if _L2_PERSIST_FAULT == "write":
            raise OSError("injected write failure")
        _l2_write_fsynced(temporary, content)
        if _L2_PERSIST_FAULT == "fsync":
            raise OSError("injected fsync failure")
        if temporary.read_bytes() != content:
            raise OSError("temporary readback mismatch")
        if _L2_PERSIST_FAULT == "replace":
            raise OSError("injected replace failure")
        _l2_replace(temporary, target)
        replaced = True
        _l2_fsync_directory(target.parent)
        if _L2_PERSIST_FAULT == "readback" or target.read_bytes() != content:
            raise OSError("target readback mismatch")
        backup.unlink(missing_ok=True)
        _l2_fsync_directory(target.parent)
        return hashlib.sha256(content).hexdigest()
    except Exception as exc:
        try:
            if replaced:
                if had_target:
                    _l2_replace(backup, target)
                    _l2_fsync_directory(target.parent)
                else:
                    target.unlink(missing_ok=True)
                    _l2_fsync_directory(target.parent)
            backup.unlink(missing_ok=True)
            temporary.unlink(missing_ok=True)
        except Exception as restore_exc:
            raise OSError("L2 audit persistence restore failed") from restore_exc
        raise OSError("L2 audit persistence failed") from exc


def _should_warn_zero_slippage_native(execution_mode: str, slippage_pct: float) -> bool:
    """L1 (fill-fidelity R2): pure predicate — True when a native
    (nautilus_trade_fill) run has its post-hoc execution haircut disabled via
    --slippage-pct <= 0. Extracted as a standalone function so it is
    unit-testable without exercising the full CLI (cache resolution, plan,
    fidelity gates).

    R3-004: unified to `<= 0` (matches run_wfo_nautilus.py's predicate) rather
    than a strict `== 0` -- 0 is a legitimate compat value (cost-blind for
    native, still worth a warning) and a NEGATIVE slippage_pct is rejected
    outright at input validation (see `_validate_slippage_pct`), so this
    predicate only ever sees 0 or positive values in practice, but stays
    `<= 0` for defense-in-depth / consistency for direct callers."""
    return execution_mode == "nautilus_trade_fill" and slippage_pct <= 0


def _validate_slippage_pct(slippage_pct: float) -> None:
    """R3-004: fail loud on a NEGATIVE --slippage-pct. A negative execution
    cost is meaningless and silently INFLATES PnL (a negative haircut) with
    no warning on the CLI/API surfaces -- unlike 0, which is a legitimate
    (if cost-blind) compat value and only warrants a warning.

    R3 round 2: also fail loud on a non-finite --slippage-pct (NaN/inf).
    `nan < 0` is False in Python, so a NaN would otherwise pass this check
    silently and poison the downstream haircut cost (NaN/inf PnL). Keep this
    byte-identical to `run_wfo_nautilus.py::_validate_slippage_pct`."""
    if not math.isfinite(slippage_pct):
        raise ValueError(
            f"--slippage-pct must be a finite number (got {slippage_pct!r}) — "
            "NaN/inf would poison the execution haircut cost."
        )
    if slippage_pct < 0:
        raise ValueError(
            f"--slippage-pct must be >= 0 (got {slippage_pct!r}) — a negative "
            "execution cost is meaningless and would silently INFLATE PnL."
        )

# Prefer this checkout; third-party packages come from the active interpreter.
if PROJECT_ROOT in sys.path:
    sys.path.remove(PROJECT_ROOT)
sys.path.insert(0, PROJECT_ROOT)

from backend_nautilus.signals.models import MACRO_ENTRY_DECISION_ABSENT, MacroEntryDecision

# A Fresh child owns its process identity. Bind before argument parsing, data
# loading, or engine initialization so a parent crash after Popen cannot leave
# a live child behind a pid=0 placeholder.
from backend_nautilus.api.fresh_run_artifacts import (  # noqa: E402
    publish_fresh_completion_from_output,
    self_bind_fresh_process_identity,
)

self_bind_fresh_process_identity()


def _native_fill_evidence(ledger, roles) -> dict:
    """Export callback-ordered fills with submission-time order intent."""
    from backend_nautilus.signals.yaml_signal_strategy import YAMLSignalStrategy

    fills = []
    for seq, event in enumerate(ledger.order_events, 1):
        direction = YAMLSignalStrategy._native_direction_from_side(event.get("order_side"))
        cid = event.get("client_order_id")
        if direction is None or not cid or roles.get(str(cid)) not in ("entry", "exit"):
            raise ValueError("native fill sin lado o intención de orden")
        fills.append({"ts_ms": int(event["ts_event"]) // 1_000_000,
                      "side": "BUY" if direction == "LONG" else "SELL",
                      "seq": seq, "client_order_id": str(cid), "role": roles[str(cid)]})
    return {"native_fills": fills, "native_fill_count": len(fills)}


def _window_result_inputs(args, execution_mode: str, equity_curve: list) -> tuple[list, dict]:
    """Select the measured equity window and its optional replay provenance."""
    if args.signal_start is None:
        return equity_curve, {}
    start = _parse_date(args.signal_start)
    start_ms = int(start.timestamp() * 1000)
    threshold = start_ms * (1_000_000 if execution_mode == "nautilus_trade_fill" else 1)
    return (
        [point for point in equity_curve if point["timestamp"] >= threshold],
        {
            "signal_start": args.signal_start,
            "preroll_from": args.date_from,
            "preroll_days": (start - _parse_date(args.date_from)).days,
        },
    )


class _SingleDepthProvider(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if getattr(namespace, self.dest) is not None:
            raise argparse.ArgumentError(self, "may only be specified once")
        setattr(namespace, self.dest, values)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments. Accepts optional argv for test injection."""
    from backend.recorder.depth_l2_providers import (
        DEFAULT_DEPTH_LEVELS, DEPTH_PROFILES, MAX_DEPTH_LEVELS, PROVIDER_LABELS,
    )

    parser = argparse.ArgumentParser(
        description="RTB-Flow v1.0 — Nautilus Backtester (precise mode, single-strategy)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Run diagnostic strategy for one day
  python scripts/run_backtest_nautilus.py \\
      --strategy 05152026_diagnostic_vwap_tap_fidelity \\
      --from 2026-03-10 --to 2026-03-10

  # Run with custom capital/leverage over a week
  python scripts/run_backtest_nautilus.py \\
      --strategy 05142026_test_generator_manual_vah_position_only \\
      --from 2026-03-10 --to 2026-03-15 \\
      --capital 1000 --leverage 10 --verbose

  # Save output to a custom directory
  python scripts/run_backtest_nautilus.py \\
      --strategy momentum_long \\
      --from 2026-03-01 --to 2026-03-31 \\
      --output results/my_run/

NOTE: Must be run with .venv-nautilus Python:
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
      scripts/run_backtest_nautilus.py ...
        """,
    )

    parser.add_argument(
        "--strategy",
        required=False,
        help="Strategy YAML name (without extension). Required unless --info is used.",
    )
    parser.add_argument(
        "--from", dest="date_from", required=False,
        help="Start date YYYY-MM-DD (inclusive). Required unless --info is used.",
    )
    parser.add_argument(
        "--to", dest="date_to", required=False,
        help="End date YYYY-MM-DD (inclusive). Required unless --info is used.",
    )
    parser.add_argument(
        "--signal-start", default=None, metavar="YYYY-MM-DD",
        help="Start entries at 00:00 UTC on this date; earlier replay is warmup only.",
    )
    parser.add_argument(
        "--mode", choices=["precise"], default="precise",
        help="Backtest mode. Only 'precise' (aggTrades) supported. Default: precise.",
    )
    parser.add_argument(
        "--capital", type=float, default=500.0,
        help="Initial capital in USDT. Default: 500.",
    )
    parser.add_argument(
        "--leverage", type=int, default=5,
        help="Leverage. Default: 5.",
    )
    parser.add_argument(
        "--slippage-pct", type=float, default=0.01,
        help="Slippage percentage per trade. Default: 0.01.",
    )
    parser.add_argument(
        "--fees-pct", type=float, default=0.055,
        help="Taker fee percentage. Default: 0.055 (Binance futures taker).",
    )
    parser.add_argument(
        "--maker-fees-pct", type=float, default=0.02,
        help="Maker fee percentage. Default: 0.02 (Binance futures maker). Only "
             "matters in native bracket mode, where a resting TP LIMIT fills as MAKER "
             "(cheaper) while SL STOP_MARKET fills as TAKER — Nautilus charges the "
             "actual liquidity side per fill. Non-bracket exits are all market (taker).",
    )
    parser.add_argument(
        "--symbol", default="btcusdt",
        help="Symbol in lowercase. Default: btcusdt.",
    )
    parser.add_argument(
        "--data-dir", default=os.path.join(PROJECT_ROOT, "data"),
        help="Historical data directory. Default: <project_root>/data.",
    )
    parser.add_argument(
        "--depth-provider", choices=PROVIDER_LABELS, action=_SingleDepthProvider,
        help="Select once: raw-L2 source for standalone BTCUSDT Replay only. Omit to keep the live/default "
             "source under --data-dir. Explicit live uses <project_root>/data; "
             "cryptohftdata is separate research history (fidelity not certified).",
    )
    # Keep the existing unique argparse abbreviations of --depth-provider.
    parser.add_argument(
        "--l2-depth-profile", dest="depth_profile", choices=DEPTH_PROFILES, action=_SingleDepthProvider,
        help="Raw-L2 book depth (default: full; not used by nautilus_l2_fill). "
             "live-like is an approximation and requires --depth-provider.",
    )
    parser.add_argument(
        "--l2-depth-levels", dest="depth_levels", type=int, action=_SingleDepthProvider,
        help=(
            f"Levels per side for the intrabar raw-L2 book view "
            f"(1..{MAX_DEPTH_LEVELS}; default: {DEFAULT_DEPTH_LEVELS}), and for "
            "--l2-depth-profile live-like. Same option/name as live."
        ),
    )
    parser.add_argument(
        "--data-quality-report", default=None,
        help="Optional data_quality.json for replay evidence only; does not gate the run.",
    )
    parser.add_argument(
        "--strategies-dir",
        default=os.path.join(PROJECT_ROOT, "backend", "signals", "strategies"),
        help="YAML strategies directory. Default: backend/signals/strategies/.",
    )
    parser.add_argument(
        "--output", default=None,
        help="Output directory (default: results/nautilus_<timestamp>/). With --depth-provider, "
             "must be outside the live raw-L2 directory and the historical provider root.",
    )
    parser.add_argument(
        "--verbose", "-v", action="store_true",
        help="Enable detailed logging and progress output.",
    )
    parser.add_argument(
        "--progress", action="store_true",
        help="Print compact progress lines without enabling DEBUG logging.",
    )
    parser.add_argument(
        "--yes", "-y", action="store_true",
        help="No-op accepted for argv-contract parity with run_wfo_nautilus.py / "
             "run_scenarios_nautilus.py (both use it to skip an interactive "
             "confirmation prompt). This CLI has no such prompt, so the flag is "
             "parsed and otherwise ignored -- it exists so JobManager.spawn() "
             "(backend_nautilus/api/_subprocess_job.py), which unconditionally "
             "appends '--yes' to every spawned command, does not fail argparse.",
    )
    parser.add_argument(
        "--execution-mode",
        default="nautilus_trade_fill",
        choices=["compat_fixed_slippage", "nautilus_trade_fill", "nautilus_l2_fill"],
        help="Execution mode. nautilus_trade_fill uses native Nautilus fills (default, canonical). "
             "compat_fixed_slippage uses TradeSimulator (fallback/baseline). "
             "nautilus_l2_fill requires an explicit validated producer bundle. Default: nautilus_trade_fill.",
    )
    parser.add_argument(
        "--limit-fill-rule",
        choices=["cross", "touch"],
        default=None,
        help="Fresh Replay Nautilus only: for maker execution, cross (default) "
             "requires a trade through the resting price; touch uses the legacy "
             "fill-on-touch model. Run both; a result that only wins on touch "
             "is not trustworthy. Ignored for market-only strategies and in Cribado.",
    )
    parser.add_argument(
        "--l2-manifest-path", default=None,
        help="Producer-native L2 replay bundle path (required for nautilus_l2_fill).",
    )
    parser.add_argument(
        "--l2-authority-path", default=None,
        help="Operator authority path for the L2 bundle (required for nautilus_l2_fill).",
    )
    parser.add_argument(
        "--l2-project-id", default=None,
        help="Approved project identity for the L2 bundle (required for nautilus_l2_fill).",
    )
    parser.add_argument(
        "--force-native",
        action="store_true",
        help="(No-op, retained for backward compatibility) Native is now the default execution mode.",
    )
    parser.add_argument(
        "--parity-report",
        action="store_true",
        help="Add native-vs-compat parity diagnostics to metrics output when available.",
    )
    parser.add_argument(
        "--latency-ms",
        type=float,
        default=0.0,
        help="Base network latency (ms) modeled on the replay venue (recv->send). "
             "Default 0.0 = zero-latency fidelity baseline (current behavior). "
             "Opt-in only; applies to the fresh replay venue, NEVER to the Cribado cache. "
             "Try ~30-80ms to gauge how optimistic zero-latency entries are.",
    )
    parser.add_argument(
        "--insert-latency-ms",
        type=float,
        default=0.0,
        help="Extra latency (ms) added to submissions, on top of --latency-ms. Default 0.0. "
             "Maker replay requires the same value as --cancel-latency-ms.",
    )
    parser.add_argument(
        "--cancel-latency-ms",
        type=float,
        default=0.0,
        help="Extra latency (ms) added to cancellations, on top of --latency-ms. Default 0.0. "
             "Maker replay requires the same value as --insert-latency-ms.",
    )
    parser.add_argument(
        "--prob-fill-on-limit",
        type=float,
        default=None,
        help="(WU4/H1, opt-in) Probability [0-1] that a resting LIMIT order "
             "(native bracket TP1/TP2) fills when the market touches its price. "
             "Nautilus default (no FillModel attached) is 1.0 -- certain fill, "
             "no queue-position model, optimistic on the exit leg. Setting this "
             "attaches a nautilus_trader FillModel to the replay venue. "
             "Default None = unset, bit-identical to current behavior. "
             "For maker execution, must agree with the limit fill rule "
             "(0 for cross, 1 for touch). "
             "Stress-only diagnostic -- never a promotion credential.",
    )
    parser.add_argument(
        "--prob-slippage",
        type=float,
        default=None,
        help="(WU4/H1, opt-in) Probability [0-1] that a fill slips one tick "
             "against the order, per the nautilus_trader FillModel. Default "
             "None = unset (0.0 if only --prob-fill-on-limit is given).",
    )
    parser.add_argument(
        "--fill-model-seed",
        type=int,
        default=42,
        help="(WU4) Random seed for the opt-in FillModel (deterministic fills "
             "per seed). Used by cross or when --prob-fill-on-limit or "
             "--prob-slippage is set. Default 42.",
    )
    parser.add_argument(
        "--native-bracket-exits",
        action="store_true",
        help="(Option A) Submit SL/TP as native reduce-only bracket orders "
             "(STOP_MARKET + LIMIT, OCO) to the SimulatedExchange so they fill "
             "intrabar in real tick order, instead of the 5m bar-close low->high->close "
             "heuristic. This is now the DEFAULT (ADR-0009 flip) — this flag is kept "
             "for backward compatibility as an explicit affirm/no-op of the default. "
             "Only affects nautilus_trade_fill. Never touches the Cribado cache.",
    )
    parser.add_argument(
        "--legacy-bar-exits",
        action="store_true",
        help="Opt OUT of native intrabar bracket exits; use the legacy 5m bar-close "
             "SL/TP heuristic (low->high->close) instead. Escape hatch for the "
             "ADR-0009 default flip (deprecated, one-release removal window). "
             "Only affects nautilus_trade_fill. Maker post-only TP still rests intrabar. "
             "Never touches the Cribado cache.",
    )
    parser.add_argument(
        "--no-liquidation-halt",
        action="store_true",
        help="Disable the bar-close maintenance-margin liquidation halt (native "
             "lane, nautilus_trade_fill only; v1, on by default). Rollback/debug "
             "escape hatch — see "
             "openspec/changes/2026-07-12-nautilus-liquidation-halt/design.md.",
    )
    parser.add_argument(
        "--no-funding-settlement",
        action="store_true",
        help="Disable real funding-settlement modeling (native lane, "
             "nautilus_trade_fill only; v1 bar-close accrual, on by default "
             "when a funding table is provisioned). Rollback/debug escape "
             "hatch — see "
             "openspec/changes/2026-07-12-nautilus-funding-settlement/design.md.",
    )
    parser.add_argument(
        "--max-ticks",
        type=int,
        default=0,
        help="Limit trade ticks per day for smoke tests. Default 0 = no limit.",
    )
    parser.add_argument(
        "--info", action="store_true",
        help="Show available aggTrades data and exit.",
    )
    parser.add_argument(
        "--use-catalog", action="store_true",
        help="Load pre-converted TradeTicks + Bars from ParquetDataCatalog instead of pandas.",
    )
    parser.add_argument(
        "--use-nautilus-cache", action="store_true",
        help="Use Nautilus-native indicator cache with compat_fixed_slippage "
             "(SCREENING only; maker signals only, no maker PnL). Fresh replay required for validation.",
    )
    parser.add_argument(
        "--imbalance-warmup-days",
        type=int,
        default=0,
        help=(
            "Opt-in Imbalance aggTrades pre-start warmup lookback in UTC days. "
            "For cache screening, must match the cache build setting. Default 0 keeps cold behavior."
        ),
    )
    parser.add_argument(
        "--cache-dir",
        default=os.path.join(PROJECT_ROOT, "data", "nautilus_indicator_cache", "btcusdt_precise"),
        help="Nautilus-native cache directory for --use-nautilus-cache. Default: data/nautilus_indicator_cache/btcusdt_precise.",
    )
    parser.add_argument(
        "--catalog-dir",
        default=os.path.join(PROJECT_ROOT, "data", "nautilus_catalog", "btcusdt"),
        help="Catalog directory for --use-catalog. Default: data/nautilus_catalog/btcusdt/.",
    )
    parser.add_argument(
        "--planner-mode",
        default="warn",
        choices=["strict", "warn", "compat"],
        help="Actor planner gate mode. strict: block if unsupported indicators exist. "
             "warn (default): allow but mark result WARNING. "
             "compat: full canonical plan with advisory warnings.",
    )

    args = parser.parse_args(argv)
    if args.depth_levels is not None:
        if not 1 <= args.depth_levels <= MAX_DEPTH_LEVELS:
            parser.error(f"--l2-depth-levels must be between 1 and {MAX_DEPTH_LEVELS}")
        if args.depth_profile is not None and args.depth_profile != "live-like":
            parser.error(
                "--l2-depth-levels requires --l2-depth-profile live-like or intrabar evaluation"
            )
    if args.depth_profile == "live-like":
        if args.depth_provider is None:
            parser.error("--l2-depth-profile live-like requires --depth-provider")
        if args.depth_levels is None:
            args.depth_levels = DEFAULT_DEPTH_LEVELS
    nonstandalone = args.info or args.use_nautilus_cache or args.use_catalog or args.parity_report
    if args.depth_provider is not None and (nonstandalone or args.execution_mode == "nautilus_l2_fill"):
        parser.error("--depth-provider requires a standalone raw-L2 Replay without cache, catalog, or parity report")
    if args.depth_provider is not None and args.symbol != "btcusdt":
        parser.error("--depth-provider is only supported for --symbol btcusdt")
    if args.depth_profile is not None:
        if args.execution_mode == "nautilus_l2_fill":
            parser.error("--l2-depth-profile is not supported with nautilus_l2_fill")
        if nonstandalone or os.environ.get("RTB_FRESH_ARTIFACT_DIR"):
            parser.error("--l2-depth-profile requires a standalone Replay without cache, catalog, or parity report")
    args.depth_profile_explicit = args.depth_profile is not None
    args.depth_profile = args.depth_profile or "full"
    if args.signal_start is not None:
        if args.use_nautilus_cache:
            parser.error("--signal-start no es compatible con --use-nautilus-cache")
        if args.execution_mode == "nautilus_l2_fill":
            parser.error("--signal-start no es compatible con nautilus_l2_fill")
        try:
            dates = [datetime.strptime(value, "%Y-%m-%d").date() for value in
                     (args.date_from, args.signal_start, args.date_to)]
            if any(day.isoformat() != value for day, value in zip(
                dates, (args.date_from, args.signal_start, args.date_to)
            )) or not dates[0] < dates[1] <= dates[2]:
                raise ValueError
        except (ValueError, TypeError):
            parser.error("--signal-start requiere fechas YYYY-MM-DD y --from < --signal-start <= --to")
    return args


def parse_args() -> argparse.Namespace:
    """Public entry point — parses sys.argv (used by main())."""
    return _parse_args(argv=None)


def _append_observational_day_checkpoint(day_index: int, day_str: str, strategy) -> None:
    """Write progress only; recovery must replay the full sealed window."""
    artifact_dir = os.environ.get("RTB_FRESH_ARTIFACT_DIR")
    generation_id = os.environ.get("RTB_FRESH_GENERATION_ID")
    if not artifact_dir and not generation_id:
        return
    if not artifact_dir or not generation_id:
        raise RuntimeError("incomplete Fresh checkpoint environment binding")
    from backend_nautilus.api.fresh_run_artifacts import append_fresh_daily_checkpoint

    path = Path(artifact_dir)
    checkpoint_path = path / "daily-checkpoints.json"
    previous = None
    if checkpoint_path.is_file():
        existing = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        previous = existing[-1]["checkpoint_sha256"] if existing else None
    start = datetime.strptime(day_str, "%Y-%m-%d").date()
    trades = (
        strategy._sim.trade_history
        if strategy._sim is not None
        else strategy.native_trade_history
    )
    append_fresh_daily_checkpoint(
        path, generation_id=generation_id, day_index=day_index,
        interval_from=start.isoformat(), interval_to=(start + timedelta(days=1)).isoformat(),
        progress={"completed_day_count": day_index + 1, "observed_trade_count": len(trades)},
        previous_sha256=previous,
    )


def _publish_fresh_child_completion(output_dir: str, fidelity_hash: str = "", fidelity_passed: bool = False) -> None:
    """Publish the child-owned completion before its short-lived host can exit."""
    artifact_dir = os.environ.get("RTB_FRESH_ARTIFACT_DIR")
    if not artifact_dir:
        return
    from backend_nautilus.api.fresh_run_artifacts import _read_json

    binding = _read_json(Path(artifact_dir) / "request.json", "request").get(
        "expected_binding", {}
    )
    publish_fresh_completion_from_output(
        artifact_dir,
        output_dir,
        fidelity_gate={
            "sha256": fidelity_hash,
            "status": "passed" if fidelity_passed and fidelity_hash == binding.get("fidelity_gate_sha256") else "failed",
        },
    )


def _gate_metadata_fields(data: dict) -> dict:
    """Keep environment metadata from fidelity gate summaries for auditability."""
    keys = (
        "python_executable",
        "python_version",
        "nautilus_trader_available",
        "nautilus_trader_version",
        "generated_at_utc",
        "cwd",
        "command",
        "returncode",
    )
    return {key: data[key] for key in keys if key in data}


def _same_python_environment(recorded: object) -> bool:
    """Return whether a gate summary was produced by this exact interpreter."""
    if not isinstance(recorded, str) or not recorded:
        return False
    try:
        return Path(recorded).resolve() == Path(sys.executable).resolve()
    except OSError:
        return False


def get_gate_status(summary_path: str | os.PathLike = FIDELITY_GATES_SUMMARY, *, summary_bytes: bytes | None = None) -> dict:
    """Return native fidelity gate state from the gate summary file.

    Missing, unreadable, legacy, or wrong-environment summaries are `untested`:
    native mode can run with explicit metadata, but cannot claim promotion.
    """
    path = Path(summary_path)
    if summary_bytes is None and not path.exists():
        return {
            "gate_status": "untested",
            "failed_gates": [],
            "untested_gates": EXPECTED_FIDELITY_GATES.copy(),
        }
    try:
        data = json.loads(summary_bytes.decode("utf-8") if summary_bytes is not None else path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {
            "gate_status": "untested",
            "failed_gates": [],
            "untested_gates": ["fidelity_gates_summary"],
            "error": str(exc),
        }

    env_metadata = _gate_metadata_fields(data)
    if "nautilus_trader_available" not in data:
        return {
            "gate_status": "untested",
            "failed_gates": [],
            "untested_gates": EXPECTED_FIDELITY_GATES.copy(),
            "warning": "summary_missing_environment_metadata",
            **env_metadata,
        }
    if data.get("nautilus_trader_available") is not True:
        return {
            "gate_status": "untested",
            "failed_gates": [],
            "untested_gates": EXPECTED_FIDELITY_GATES.copy(),
            "warning": "summary_generated_without_nautilus_trader",
            **env_metadata,
        }
    if not _same_python_environment(data.get("python_executable")):
        return {
            "gate_status": "untested",
            "failed_gates": [],
            "untested_gates": EXPECTED_FIDELITY_GATES.copy(),
            "warning": "summary_environment_mismatch",
            **env_metadata,
        }

    # ── Freshness guard (FIX #1) ──────────────────────────────────────────────
    # A stale gate summary cannot grant VALIDATED. If we cannot confirm the summary
    # is recent, treat as "untested" (conservative: less confidence, never more).
    generated_at = data.get("generated_at_utc")
    if not generated_at:
        return {
            "gate_status": "untested",
            "failed_gates": [],
            "untested_gates": EXPECTED_FIDELITY_GATES.copy(),
            "warning": "gate_summary_missing_timestamp",
            **env_metadata,
        }
    try:
        gate_ts = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
        gate_age = datetime.now(timezone.utc) - gate_ts
        if gate_age < timedelta(0):
            return {
                "gate_status": "untested",
                "failed_gates": [],
                "untested_gates": EXPECTED_FIDELITY_GATES.copy(),
                "warning": "gate_summary_from_future",
                **env_metadata,
            }
        if gate_age.days > _GATE_STALENESS_DAYS:
            return {
                "gate_status": "untested",
                "failed_gates": [],
                "untested_gates": EXPECTED_FIDELITY_GATES.copy(),
                "warning": (
                    f"gate_summary_stale: generated {gate_age.days}d ago "
                    f"(limit {_GATE_STALENESS_DAYS}d — re-run scripts/run_fidelity_gates.py)"
                ),
                **env_metadata,
            }
    except Exception:
        return {
            "gate_status": "untested",
            "failed_gates": [],
            "untested_gates": EXPECTED_FIDELITY_GATES.copy(),
            "warning": "gate_summary_timestamp_unparseable",
            **env_metadata,
        }

    failed = list(data.get("failed_gates") or [])
    untested = list(data.get("untested_gates") or [])
    status = str(data.get("gate_status") or data.get("status") or "untested").lower()
    if failed:
        status = "failed"
    elif status not in {"passed", "failed", "untested"}:
        status = "untested"
    return {
        "gate_status": status,
        "failed_gates": failed,
        "untested_gates": untested,
        **env_metadata,
    }


def _native_reconciliation_metadata(gate_status: dict) -> dict:
    """Metrics contract for native execution gate state."""
    return {
        "gate_status": gate_status["gate_status"],
        "failed_gates": gate_status.get("failed_gates", []),
        "untested_gates": gate_status.get("untested_gates", []),
    }


def _classify_result(
    *, execution_mode: str, used_cache: bool, gate_status: dict,
    validation_status: str | None = None,
    days_missing: list[str] | None = None,
    max_ticks: int = 0,
    is_promotable: bool | None = None,
) -> str:
    """Classify how a backtest result may be used by humans and tools.

    Conservative rules:
    - ``used_cache=True`` → always SCREENING (never promoted via cache path).
    - ``compat_fixed_slippage`` → RESULT_COMPAT (ADR-2: TradeSimulator ≠ VALIDATED).
    - ``nautilus_trade_fill`` + gate passed → VALIDATED, unless any of:
        * validation_status == "WARNING" (FIX #8: approximated indicators)
        * days_missing is non-empty (WS-B.1: incomplete coverage)
        * max_ticks > 0 (WS-B.1: truncated replay)
        * is_promotable is False (PR2/B1: coverage-VALIDATED but SCREENING-tier
          actors are in the plan — e.g. bucketed-DOM depth actors. Coverage
          honesty ("all indicators mapped") is NOT the same as fidelity
          honesty ("safe to promote to paper/real"). See
          ``ActorPlan.is_promotable``.)
      In those cases → EXPERIMENTAL (never overstates confidence).
    """
    if used_cache:
        return RESULT_SCREENING
    if execution_mode == "nautilus_trade_fill":
        if gate_status.get("gate_status") == "passed":
            # Demote if planner reported approximated/unmapped indicators (FIX #8).
            if validation_status == "WARNING":
                return RESULT_EXPERIMENTAL
            # WS-B.1: binary demotion for incomplete or truncated replays.
            if days_missing:
                return RESULT_EXPERIMENTAL
            if max_ticks and max_ticks > 0:
                return RESULT_EXPERIMENTAL
            # PR2/B1: promotion honesty — a coverage-VALIDATED plan built only
            # from SCREENING-tier actors (depth bucketed-DOM) must never be
            # reported as promotable VALIDATED.
            if is_promotable is False:
                return RESULT_EXPERIMENTAL
            return RESULT_VALIDATED
        return RESULT_EXPERIMENTAL
    if execution_mode == "compat_fixed_slippage":
        # ADR-2: compat uses TradeSimulator fills — honest label, NOT VALIDATED.
        return RESULT_COMPAT
    return RESULT_BLOCKED


def _apply_parity_report_override(
    metrics: dict,
    *,
    execution_mode: str,
    parity_report_requested: bool,
) -> None:
    """Demote result_class to BLOCKED on native parity structural failure.

    Scoped to nautilus_trade_fill only: compat runs set parity_report status
    "skipped_not_native_mode" which must not trigger a demotion.

    status "warning" is informational (win_rate/PnL fill-model gap) and MUST
    NOT demote a VALIDATED native result. True failures ("error",
    "baseline_failed", incomplete comparison) still demote to BLOCKED.
    """
    if not parity_report_requested:
        return
    if execution_mode != "nautilus_trade_fill":
        return
    status = metrics.get("parity_report", {}).get("status")
    if status not in (None, "pass", "warning"):
        metrics["result_class"] = RESULT_BLOCKED
    if status == "baseline_failed":
        metrics["parity_report"]["classification"] = "infrastructure_blocked"


def _coverage_validation_status(
    strategy_validation_status: str,
    historical_feed_coverage: dict,
    *,
    liquidations_required: bool,
) -> str:
    """Reuse the existing WARNING → EXPERIMENTAL seam for raw-feed gaps."""
    feeds = historical_feed_coverage["feeds"]
    if feeds["oi_history"]["missing_dates"]:
        return "WARNING"
    if liquidations_required and feeds["liquidations"]["missing_dates"]:
        return "WARNING"
    return strategy_validation_status


def _print_historical_feed_coverage_warning(
    historical_feed_coverage: dict, *, liquidations_required: bool
) -> None:
    """Print the fresh-replay preflight disclosure for incomplete auxiliary feeds."""
    feeds = historical_feed_coverage["feeds"]
    requested = len(historical_feed_coverage["requested_dates"])
    oi_missing = len(feeds["oi_history"]["missing_dates"])
    liq_missing = len(feeds["liquidations"]["missing_dates"])
    if not (oi_missing or liq_missing):
        return
    print(
        "[HISTORICAL FEED COVERAGE WARNING] "
        f"oi_history missing {oi_missing}/{requested}; "
        f"liquidations missing {liq_missing}/{requested}. "
        "Missing OI prevents VALIDATED; "
        + (
            "liq_* is required, so missing liquidations prevent VALIDATED."
            if liquidations_required
            else "liq_* is not required, so liquidation gaps are disclosure-only."
        ),
        file=sys.stderr,
    )


def _annotate_result_class(
    metrics: dict,
    *,
    execution_mode: str,
    used_cache: bool,
    cache_source: str,
    gate_status: dict,
    validation_status: str | None = None,
    days_missing: list[str] | None = None,
    max_ticks: int = 0,
    is_promotable: bool | None = None,
) -> None:
    """Attach result classification and source metadata before writing outputs.

    ``days_missing`` and ``max_ticks`` thread the WS-B.1 demotion params into
    ``_classify_result``.  Cache call sites pass ``used_cache=True`` so the
    demotion is a no-op there (SCREENING gate fires first). ``is_promotable``
    threads the PR2/B1 promotion-honesty signal (``ActorPlan.is_promotable``)
    so a coverage-VALIDATED, SCREENING-tier-only plan (depth actors) cannot
    be reported as promotable VALIDATED.
    """
    metrics["result_class"] = _classify_result(
        execution_mode=execution_mode,
        used_cache=used_cache,
        gate_status=gate_status,
        validation_status=validation_status,
        days_missing=days_missing,
        max_ticks=max_ticks,
        is_promotable=is_promotable,
    )
    metrics["gate_status"] = gate_status.get("gate_status")
    metrics["gate_metadata"] = dict(gate_status)
    metrics["cache_source"] = cache_source


# ── Validation helpers ─────────────────────────────────────────────────────────

def _find_strategy_file(strategies_dir: str, name: str) -> str:
    """Return path to YAML file for strategy name, or exit with error."""
    for ext in (".yaml", ".yml"):
        path = os.path.join(strategies_dir, f"{name}{ext}")
        if os.path.exists(path):
            return path
    # List available
    available = sorted(
        f.replace(".yaml", "").replace(".yml", "")
        for f in os.listdir(strategies_dir)
        if f.endswith((".yaml", ".yml"))
    )
    print(f"Error: strategy '{name}' not found in {strategies_dir}")
    print(f"Available: {available}")
    sys.exit(1)


def _resolve_strategy_yaml_path(strategies_dir: str, name: str) -> str | None:
    """Return the path to `name`'s YAML under `strategies_dir` (.yaml or .yml),
    or `None` if neither exists. CLI-layer helper only — mirrors
    `_find_strategy_file` above without its `sys.exit` side effect (this is
    called AFTER the backtest already ran, at output-stamping time; a `None`
    here just means `metrics.json`'s `strategy_yaml_sha256` field is omitted
    rather than aborting a completed run). Exact mirror of
    `run_scenarios_nautilus.py::_resolve_strategy_yaml_path` (same pattern
    already used for `scenarios.json`'s `meta.strategy_yaml_sha256`)."""
    for ext in (".yaml", ".yml"):
        candidate = os.path.join(strategies_dir, f"{name}{ext}")
        if os.path.isfile(candidate):
            return candidate
    return None


def _sha256_file(path: str) -> str | None:
    """Return the hex sha256 digest of `path`'s bytes, or `None` if unreadable.
    Exact mirror of `run_scenarios_nautilus.py::_sha256_file`."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def _parse_date(s: str) -> datetime:
    try:
        return datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        print(f"Error: invalid date '{s}'. Use YYYY-MM-DD format.")
        sys.exit(1)


def _date_range_ms(date_from: str, date_to: str) -> list[tuple[str, int]]:
    """Return list of (YYYY-MM-DD, replay_start_ms) for each day in [from, to]."""
    from datetime import timedelta
    dt = _parse_date(date_from)
    dt_end = _parse_date(date_to)
    result = []
    while dt <= dt_end:
        day_str = dt.strftime("%Y-%m-%d")
        start_ms = int(dt.timestamp() * 1000)
        result.append((day_str, start_ms))
        dt += timedelta(days=1)
    return result


def _filter_catalog_day_boundary(
    items: list, end_ns: int, is_last_day: bool, *, keep_final_day_boundary: bool = True,
    use_init_timestamp: bool = False,
) -> list:
    """G2 fix: make a day-boundary tick/bar belong to exactly ONE day.

    ASSUMES the caller's `days` sequence is chronologically sorted ascending
    (so `is_last_day` correctly identifies the final calendar day of the
    requested range, not merely the last item processed).

    `ParquetDataCatalog.trade_ticks()`/`.bars()` are inclusive on BOTH ends,
    and bars are timestamped at their CLOSE (period_start + duration_ms), so
    the last bar (or a tick exactly at midnight) of day N sits on the same
    instant as the `start` of day N+1's query — and would otherwise be
    delivered TWICE, once per adjacent day's per-day loop iteration.

    The catalog queries by ts_init. Bars must use `use_init_timestamp=True`:
    a close-1ns bar belongs to the preceding query, whereas an older bar
    with ts_init equal to close is picked up by the next inclusive query.
    Ticks use ts_event. On the final day a true closing bar at end_ns is
    retained because there is no next query.

    FIX E — the final-day exemption is TYPE-AWARE, not type-blind: a `Bar` at
    `end_ns` is a true closing bar (period_start + duration_ms lands exactly
    at midnight-after) and belongs to this day, so it must be KEPT
    (`keep_final_day_boundary=True`, the default — used for the `bars` call
    site). A `TradeTick` at exactly `end_ns` on the final day is midnight of
    the day AFTER `--to` — out of the requested range entirely, and the
    default pandas replay path would never feed it — so it must be DROPPED
    even on the final day (`keep_final_day_boundary=False`, used for the
    `ticks` call site).
    """
    if is_last_day and keep_final_day_boundary:
        return items
    # Catalog queries use ts_init. Bars must be partitioned on the same
    # clock: old bars close at end_ns, newer bars dispatch at end_ns - 1.
    # Trade ticks remain partitioned by their exchange event timestamp.
    return [item for item in items
            if int(item.ts_init if use_init_timestamp else item.ts_event) < end_ns]


def _record_processed_tick_days(days: set[str] | None, ticks, start_ns: int, end_ns: int) -> None:
    """Record only exchange timestamps in the requested half-open UTC window."""
    if days is None:
        return
    day_ns = 86_400_000_000_000
    day_numbers = {int(t.ts_event) // day_ns for t in ticks
                   if start_ns <= int(t.ts_event) < end_ns}
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    days.update((epoch + timedelta(days=n)).date().isoformat() for n in day_numbers)


def _run_day_chunked_by_subwindow(
    *,
    engine: Any,
    instrument: Any,
    df,
    day_str: str,
    day_start_ms: int,
    feed_bracket_quotes: bool,
    depth_active: bool,
    raw_l2_active: bool,
    data_dir: str,
    symbol: str,
    last_tick_price: Optional[float],
    last_tick_ts_ns: Optional[int],
    bar_carry: Any = None,
    truncated: bool = False,
    processed_days: set[str] | None = None,
    replay_start_ns: int = 0,
    replay_end_ns: int = 0,
    raw_l2_data_dir: str | None = None,
    maker_strategy=None,
    intrabar_strategy=None,
    raw_l2_view_levels: int | None = None,
) -> tuple:
    """JD round1 dayloop fix — sub-window chunked replay for ONE day.

    Only called when `depth_active or raw_l2_active` (heavy-feed backtests):
    bounds the Nautilus `BacktestEngine`'s OWN internal accumulation to one
    <=20min sub-window at a time (`engine.add_data()` for that sub-window's
    slice of ticks/bars/depth/raw-L2, then `engine.sort_data()` +
    `engine.run(streaming=True)` + `engine.clear_data()`) instead of the
    whole day. Closes the empirically-measured ~28GB/day CRITICAL 2 residual
    for a ~1000-level/side REST-seeded book (see engram topic
    "sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round1-dayloop" for the
    STEP 1 empirical continuity proof this design relies on: actor state,
    open positions/working orders, and the sim-clock all survive a
    run()/clear_data() cycle boundary bit-identically to a single-shot run,
    as long as sub-windows are fed in strictly ascending, non-overlapping
    order — exactly what this function does).

    Bars are the one exception to "slice everything by sub-window": a 4h/1D
    bar spans more than one 20min sub-window, so `bars_from_df` is run ONCE
    on the WHOLE day's `df` (correct OHLCV aggregation), and the resulting
    bar list is then sliced per sub-window by its own close `ts_event` —
    never re-aggregated from a sliced df (that would silently corrupt every
    multi-sub-window bar).

    Depth (5min-grain, ~288 rows/day) is loaded ONCE for the whole day (cheap
    — never the OOM driver) and sliced per sub-window by `ts_init`. Raw-L2 is
    pulled one `_RAW_L2_ENGINE_BATCH_MS` batch per sub-window directly from
    `iter_raw_l2_engine_batches()` — the SAME 20min grid `iter_raw_l2()`
    already chunks internally, so batch N corresponds exactly to sub-window N
    with no drift (asserted at the end of the loop, fail-loud not silent).

    JD round2 fix W4(b) — the depth path gets the SAME fail-loud completeness
    check as raw-L2: every `BucketedDepthSnapshot` fed across all sub-windows
    is tallied and compared against `len(depths_day)` after the loop. Without
    this, a depth snapshot whose `ts_init` falls outside every sub-window's
    `[window_start_ns, window_end_ns)` bound (e.g. recorder clock skew placing
    it outside `[day_start, day_end]`) would be silently dropped by
    `add_depth_snapshots_window_to_engine`'s per-window filter — never added,
    never reported. A count mismatch now raises `RuntimeError` instead.

    The final sub-window of the day uses INCLUSIVE upper bounds for
    bars/depth (mirrors `_filter_catalog_day_boundary`'s day-boundary
    handling) and takes every remaining df row for ticks — so a full day's
    total ticks/bars/depth fed across all sub-windows is always exactly
    identical to what the unchunked path would have fed in one shot; nothing
    is ever dropped or duplicated by the windowing itself.

    A sub-window that ends up with nothing to add (can happen with
    `--max-ticks` smoke truncation) skips its `run()`/`clear_data()` cycle
    entirely — calling `engine.run()` with zero newly-loaded data is not
    exercised here.

    Returns the updated `(last_tick_price, last_tick_ts_ns)` tuple (mirrors
    the unchunked path's tracking of the day's final tick, used for the
    end-of-replay synthetic close).
    """
    from nautilus_trader.model.identifiers import ClientId

    from backend_nautilus.backtest.data_loader import DataLoader
    from backend_nautilus.backtest.engine_runner import (
        _RAW_L2_ENGINE_BATCH_MS,
        add_depth_snapshots_window_to_engine,
        iter_raw_l2_engine_batches,
    )
    from backend_nautilus.data.catalog_helpers import (
        bars_from_df,
        trade_ticks_from_df,
    )

    day_end_ms = day_start_ms + 86_400_000
    sub_ms = _RAW_L2_ENGINE_BATCH_MS  # 20min — same grid iter_raw_l2() uses internally

    # Bars need the FULL day to aggregate correctly (see docstring) — computed
    # once, sliced by close ts_event below.
    bars_day = (bars_from_df(df, instrument, carry=bar_carry,
                             window_end_ms=None if truncated else day_end_ms)
                if bar_carry is not None else bars_from_df(df, instrument))
    depths_day = (
        DataLoader(data_dir=str(data_dir)).load_depth(day_str, day_str, symbol=symbol)
        if depth_active
        else []
    )
    raw_l2_batches = (
        iter_raw_l2_engine_batches(
            str(data_dir if raw_l2_data_dir is None else raw_l2_data_dir), symbol, day_str, day_str,
        )
        if raw_l2_active
        else iter(())
    )
    client_id = ClientId("BINANCE")
    ts_ms = df["timestamp"]

    window_start_ms = day_start_ms
    window_count = 0
    _depth_fed_total = 0
    while window_start_ms < day_end_ms:
        window_count += 1
        window_end_ms = min(window_start_ms + sub_ms, day_end_ms)
        is_last_window = window_end_ms >= day_end_ms
        window_start_ns = window_start_ms * 1_000_000
        window_end_ns = window_end_ms * 1_000_000

        lo = int(ts_ms.searchsorted(window_start_ms, side="left"))
        # Last window: take every remaining df row — never drop a trailing
        # tick to an off-by-one in the ms boundary math.
        hi = len(df) if is_last_window else int(ts_ms.searchsorted(window_end_ms, side="left"))
        df_window = df.iloc[lo:hi]

        added_anything = False
        ticks_window = []

        if not df_window.empty:
            ticks_window = trade_ticks_from_df(df_window, instrument)
            if ticks_window:
                last_tick_price = float(ticks_window[-1].price)
                last_tick_ts_ns = int(ticks_window[-1].ts_event)
                _add_replay_trade_batch(
                    engine, instrument, ticks_window,
                    feed_bracket_quotes=feed_bracket_quotes,
                    maker_strategy=maker_strategy,
                    intrabar_strategy=intrabar_strategy,
                )
                added_anything = True

        if is_last_window:
            bars_window = [
                b for b in bars_day if window_start_ns <= int(b.ts_event) <= window_end_ns
            ]
        else:
            bars_window = [
                b for b in bars_day if window_start_ns <= int(b.ts_event) < window_end_ns
            ]
        if bars_window:
            engine.add_data(bars_window, sort=False)
            added_anything = True

        if depth_active:
            n_depth = add_depth_snapshots_window_to_engine(
                engine, depths_day, window_start_ns, window_end_ns,
                inclusive_end=is_last_window,
            )
            _depth_fed_total += n_depth
            added_anything = added_anything or n_depth > 0

        if raw_l2_active:
            batch = next(raw_l2_batches, None)
            if batch:
                if raw_l2_view_levels is not None:
                    from backend_nautilus.indicators.depth.book_view import apply_book_view

                    for item in batch:
                        snapshot = getattr(item, "data", None)
                        if snapshot is not None:
                            apply_book_view(
                                snapshot, raw_l2_view_levels, inplace=True,
                                assume_ordered=True,
                            )
                engine.add_data(batch, client_id=client_id, sort=False)
                added_anything = True
            # After clear_data(), the previous batch must not overlap the next
            # one while the iterator reconstructs it.
            del batch

        if added_anything:
            engine.sort_data()
            engine.run(streaming=True)
            _record_processed_tick_days(processed_days, ticks_window, replay_start_ns, replay_end_ns)
            engine.clear_data()

        window_start_ms = window_end_ms

    if depth_active:
        _depth_expected = len(depths_day)
        if _depth_fed_total != _depth_expected:
            raise RuntimeError(
                f"[Nautilus] day {day_str}: depth-snapshot completeness check "
                f"failed — fed {_depth_fed_total} of {_depth_expected} "
                f"BucketedDepthSnapshot(s) across {window_count} sub-window(s). "
                "A depth snapshot whose ts_init falls outside every "
                "sub-window's [window_start, window_end) bound (e.g. recorder "
                "clock skew placing it outside [day_start, day_end]) would "
                "otherwise be silently dropped."
            )

    if raw_l2_active:
        residual_count = 0
        for batch in raw_l2_batches:
            residual_count += 1
            del batch
        if residual_count:
            raise RuntimeError(
                f"[Nautilus] day {day_str}: {residual_count} raw-L2 engine "
                f"batch(es) left unconsumed after {window_count} sub-window(s) "
                "— the sub-window grid and iter_raw_l2()'s internal 20min "
                "grid drifted out of alignment (expected an exact 1:1 "
                "correspondence)."
            )

    return last_tick_price, last_tick_ts_ns


def _check_data_available(data_dir: str, symbol: str, days: list[tuple]) -> list[str]:
    """Return list of days that are missing aggTrades parquet files."""
    missing = []
    for day_str, _ in days:
        path = os.path.join(data_dir, symbol, "aggTrades", f"{day_str}.parquet")
        if not os.path.exists(path):
            missing.append(day_str)
    return missing


def _show_info(data_dir: str, symbol: str) -> None:
    """Print available aggTrades date range."""
    agg_dir = os.path.join(data_dir, symbol, "aggTrades")
    if not os.path.isdir(agg_dir):
        print(f"No aggTrades directory found at: {agg_dir}")
        return
    files = sorted(
        f.replace(".parquet", "")
        for f in os.listdir(agg_dir)
        if f.endswith(".parquet")
    )
    if not files:
        print(f"No aggTrades parquet files found in: {agg_dir}")
        return
    total_mb = sum(
        os.path.getsize(os.path.join(agg_dir, f"{d}.parquet")) / 1024 / 1024
        for d in files
        if os.path.exists(os.path.join(agg_dir, f"{d}.parquet"))
    )
    print(f"\nAggTrades available for {symbol.upper()}:")
    print(f"  Range: {files[0]} -> {files[-1]}")
    print(f"  Days:  {len(files)}")
    print(f"  Size:  {total_mb:.1f} MB")
    print()


# ── Output helpers ─────────────────────────────────────────────────────────────

def _check_replay_output(output: str) -> None:
    from backend.recorder.depth_l2_providers import require_external_output

    try:
        require_external_output(output)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)


def _make_output_dir(
    output_arg: Optional[str], strategy_name: str, *, protect_depth_provider: bool = False,
) -> str:
    if output_arg:
        out_dir = output_arg
    else:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        safe = strategy_name.replace(" ", "_").lower()
        out_dir = os.path.join(PROJECT_ROOT, "results", f"nautilus_{ts}_{safe}")
    if protect_depth_provider:
        _check_replay_output(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    return out_dir


def _persistable_trades(trades: list) -> list:
    """Return the trades to persist in trades.json.

    Excludes ONLY the end-of-data synthetic close row — i.e. the row that BOTH
    carries the ``native_end_of_data_synthetic`` marker AND has ``pnl_net`` None.
    That row has no realized PnL and exists only to represent the last open-at-EOD
    position in the ledger; it is NOT written to trades.json (its entry fee is still
    counted in metrics.total_fees, and the open position stays represented via
    metrics.json::native_open_trades). metrics.py::calculate_from_event_ledger drops
    it from every trade stat with the exact same predicate.

    A NON-EOD null-pnl row is NOT dropped: it survives into trades.json so the
    robustness loader's fail-loud guard (loader.py::_parse_trade raises
    RobustnessInputError on a null/non-finite pnl_net) still fires on a genuinely
    malformed ledger. Such a row is logged as a warning here so a future
    malformed-ledger bug is visible at write time.
    """
    persisted: list = []
    for t in trades:
        pnl = t.get("pnl_net", t.get("realized_pnl"))
        is_eod_marker = t.get("exit_source") == _EOD_SYNTHETIC_MARKER
        if is_eod_marker and pnl is None:
            continue  # the EOD synthetic close — excluded by design
        if pnl is None:
            logger.warning(
                "Persisting a trade with pnl_net=None that is NOT the EOD-synthetic "
                "close (id=%r, exit_source=%r) — possible malformed ledger; the "
                "robustness loader will reject this run.",
                t.get("id"),
                t.get("exit_source"),
            )
        persisted.append(t)
    return persisted


def _save_outputs(
    out_dir: str,
    strategy_name: str,
    date_from: str,
    date_to: str,
    capital: float,
    leverage: int,
    slippage_pct: float,
    fees_pct: float,
    execution_mode: str,
    trades: list,
    metrics: dict,
    equity_curve: list,
    strategies_dir: str | None = None,
    strategy_yaml_sha256: str | None = None,
    signal_strategy=None,
) -> None:
    """Persist trades.json, metrics.json, equity.json, report.txt.

    `strategies_dir` (optional, back-compat default `None`) is the ONLY new
    parameter task 4.0 added — additive metadata, never a computation/fill/
    ordering change (task 4.0 prerequisite: the campaign-gate-contract's
    content-bind rule content-binds every gate downstream of `MINTED`
    against `metrics.json["strategy_yaml_sha256"]`, which this CLI never
    stamped before — grep-verified zero matches; see
    `campaign/gates/backtest_gates.py`'s module docstring "Content-bind --
    limitacion conocida").

    `strategy_yaml_sha256` (judgment-day round 1, GRUPO E -- WARNING, TOCTOU
    fix): PREFERRED over the `strategies_dir` re-resolve path below. The
    caller (`main()`) now hashes the YAML at strategy-LOAD time (right
    before/after `load_strategies()` opens it) and passes that value in
    here directly — this closes the multi-hour TOCTOU window an
    end-of-run re-hash left open (a YAML edited-then-reverted DURING a long
    replay used to stamp a hash for content the CLI never actually loaded).
    When `strategy_yaml_sha256` is provided (not `None`), `strategies_dir`
    is IGNORED for hashing purposes -- no re-read from disk happens here at
    all. Only when `strategy_yaml_sha256` is `None` (any caller that has not
    been updated to capture it at load time) does this function fall back to
    the OLD behavior: resolve and hash the CURRENT strategy YAML the same
    way `run_scenarios_nautilus.py::_build_receipt_meta` does for
    `scenarios.json`'s `meta.strategy_yaml_sha256` -- same helper names
    (`_resolve_strategy_yaml_path`/`_sha256_file`), same fail-soft-to-`None`
    behavior on a missing/unreadable file (never aborts an already-completed
    backtest run over a stamping detail). `None` end-to-end is also the
    exact value old callers/tests implicitly produced by omitting both
    fields entirely -- the gates' `assert_content_bound` already treats an
    absent/`None` field as a refusal, which is the INTENDED fail-closed
    behavior for an unbound artifact, not a regression this task should
    paper over."""

    persisted_trades = _persistable_trades(trades)
    trades_bytes = json.dumps(persisted_trades, indent=2, default=str).encode('utf-8')

    # metrics.json — include execution_mode + run metadata for auditability and for
    # downstream --skip-existing fingerprint checks (e.g. scripts/latency_stress_sweep.py)
    # that reuse a cell's metrics.json and must be able to detect a stale/mismatched
    # cell (strategy, capital, leverage, date window). Metadata-only — no PnL/fill logic.
    from backend_nautilus.native.engine_provenance import engine_provenance
    metrics["indicator_engine"] = engine_provenance()
    metrics["execution_mode"] = execution_mode
    evaluation_metadata_fn = getattr(signal_strategy, "evaluation_result_metadata", None)
    if callable(evaluation_metadata_fn):
        metrics.update(evaluation_metadata_fn())
    entry_execution_metadata_fn = getattr(
        signal_strategy, "entry_execution_result_metadata", None
    )
    if callable(entry_execution_metadata_fn):
        metrics.update(entry_execution_metadata_fn())
    metrics["strategy"] = strategy_name
    metrics["capital"] = capital
    metrics["leverage"] = leverage
    metrics["date_from"] = date_from
    metrics["date_to"] = date_to
    # Snapshot the strategy's actual final bar, not the requested calendar end.
    final_bar = getattr(signal_strategy, '_last_bar_close_ms', None)
    if (execution_mode == 'nautilus_trade_fill' and type(final_bar) in (int, float)
            and math.isfinite(final_bar) and final_bar > 0 and final_bar == int(final_bar)):
        metrics['replay_end_decision_ms'] = int(final_bar)
    # Task 4.0 (campaign-governance-layer): content-bind hash for the
    # CRIBADO/REPLAY/OOS gates (campaign/gates/backtest_gates.py), same field
    # name/mechanism `scenarios.json`'s `meta.strategy_yaml_sha256` already
    # uses (design.md D-5) -- top-level here (not nested under `meta`),
    # matching exactly what `assert_content_bound`/`WfoGate`/`backtest_gates.py`
    # already read via `payload.get("strategy_yaml_sha256")`. Additive-only:
    # no PnL/fill/ordering logic reads or depends on this field.
    #
    # GRUPO E fix: `strategy_yaml_sha256` provided by the caller (hashed at
    # strategy-load time) always wins -- the `strategies_dir` re-resolve path
    # below only runs as a fallback for callers that have not been updated to
    # capture the hash at load time (see docstring above).
    if strategy_yaml_sha256 is None and strategies_dir is not None:
        _yaml_path = _resolve_strategy_yaml_path(strategies_dir, strategy_name)
        if _yaml_path is not None:
            strategy_yaml_sha256 = _sha256_file(_yaml_path)
    metrics["strategy_yaml_sha256"] = strategy_yaml_sha256
    if signal_strategy is not None and strategy_yaml_sha256 is not None:
        from backend_nautilus.signals.signal_observations import serialize_entry_signals

        signal_receipt = serialize_entry_signals(signal_strategy, strategy_yaml_sha256)
        metrics["entry_signal_count"] = signal_receipt["count"]
        metrics["entry_signal_observations"] = signal_receipt
    # WU1/WU2 (C1/H4/H5/M1/M5): persist the requested slippage/fees so a WFO/scenario
    # read-back of this metrics.json can cross-check the artifact was produced with
    # the SAME cost assumptions the caller requested — closes the stale-artifact
    # caveat that let a cached/mismatched cell silently no-op the slippage stress.
    metrics["slippage_pct"] = slippage_pct
    metrics["fees_pct"] = fees_pct

    # equity.json
    # F8: seed a t=0 baseline point (equity == initial capital) so the exported
    # curve anchors the reconciliation equity[-1]-equity[0] == total_pnl. The
    # native ledger only starts snapshotting at the first position event, so
    # equity[0] was the equity AFTER the first trade, not the starting capital.
    # Export-only (the in-memory curve metrics consume is untouched → no metric
    # or determinism change); skipped if a baseline is already present.
    equity_out = list(equity_curve)
    if equity_out and _safe_float(equity_out[0].get("equity")) != capital:
        # Use a STRICTLY EARLIER timestamp than the first real point so the curve
        # stays monotonic (RONDA 2: avoid two adjacent points sharing a timestamp,
        # which would break any consumer that diffs/sorts by ts). Null-safe.
        _first_ts = equity_out[0].get("timestamp")
        _base_ts = (_first_ts - 1) if isinstance(_first_ts, (int, float)) else _first_ts
        baseline = {
            "timestamp": _base_ts,
            "equity": capital,
            "peak": capital,
            "drawdown_pct": 0.0,
        }
        equity_out = [baseline, *equity_out]
    equity_bytes = json.dumps(equity_out, indent=2, default=str).encode('utf-8')

    # Seal the serialized bytes, never a competing writer's replacement.
    companions = {'trades': trades_bytes, 'equity': equity_bytes}
    for name, data in companions.items():
        target = Path(out_dir) / f'{name}.json'
        temp_name = None
        try:
            with tempfile.NamedTemporaryFile(dir=out_dir, prefix=f'.{name}-', suffix='.tmp', delete=False) as f:
                temp_name = f.name
                f.write(data)
            os.replace(temp_name, target)
            temp_name = None
        finally:
            if temp_name is not None:
                os.unlink(temp_name)
    if any((Path(out_dir) / f'{name}.json').read_bytes() != data for name, data in companions.items()):
        raise RuntimeError('companion changed before sealing')
    metrics["companion_sha256"] = {
        name: hashlib.sha256(data).hexdigest() for name, data in companions.items()
    }
    with open(os.path.join(out_dir, "metrics.json"), "w", encoding="utf-8") as f:
        # B4 (intentional): metrics.json may contain the literal `Infinity` token
        # (invalid strict JSON) for profit_factor/sortino_ratio when a strategy has
        # zero losses/zero downside — that is the BEST case, not missing data. This
        # file's only consumers are Python (WFO/loader via json.load, which accepts
        # Infinity, and the optimizer.py degenerate-fitness guard, which handles it
        # explicitly). Do NOT sanitize inf->null here — that re-introduces the WFO
        # float(None) crash on best-case folds. The API->UI path is a SEPARATE concern
        # (Pydantic would null inf and the UI would mis-color it) and is sanitized to a
        # finite sentinel at the HTTP boundary (generator_routes.py, FIX B1), never here.
        json.dump(metrics, f, indent=2, default=str)

    # report.txt
    report = _build_report_text(
        strategy_name=strategy_name,
        date_from=date_from,
        date_to=date_to,
        capital=capital,
        leverage=leverage,
        slippage_pct=slippage_pct,
        fees_pct=fees_pct,
        execution_mode=execution_mode,
        metrics=metrics,
        trades=trades,
    )
    with open(os.path.join(out_dir, "report.txt"), "w", encoding="utf-8") as f:
        f.write(report)


def _build_report_text(
    strategy_name: str,
    date_from: str,
    date_to: str,
    capital: float,
    leverage: int,
    slippage_pct: float,
    fees_pct: float,
    execution_mode: str,
    metrics: dict,
    trades: list,
) -> str:
    """Build human-readable report text."""

    def fmt_pct(v, sign=False):
        if v is None:
            return "N/A"
        s = "+" if sign and v >= 0 else ("-" if v < 0 else "")
        return f"{s}{abs(v):.2f}%"

    def fmt_ratio(v):
        if v is None or v == 0:
            return "0.00"
        if v == float("inf"):
            return "inf"
        return f"{v:.2f}"

    def fmt_signed_number_or_na(value) -> str:
        if value is None:
            return "N/A"
        return f"{value:+.2f}"

    m = metrics
    _native_hc = m.get("execution_haircut") if execution_mode == "nautilus_trade_fill" else None
    if execution_mode == "compat_fixed_slippage":
        slippage_label = f"{slippage_pct:.3f}%"
    elif execution_mode == "nautilus_trade_fill" and _native_hc:
        # WU1: native fills ignore --slippage-pct (SimulatedExchange matching, not a
        # fixed-slippage model). Show the post-hoc fitness-only haircut instead of a
        # bare "N/A" so the report never implies the stress had zero effect.
        slippage_label = (
            f"haircut {_native_hc['per_side_pct']:.3f}%/side "
            f"({_native_hc['roundtrip_bps']:.1f} bps RT, fitness) -- "
            f"cost ${_native_hc['cost_usdt']:,.2f} -> "
            f"fitness PnL ${m.get('total_pnl_haircut', 0):+,.2f}"
        )
    else:
        slippage_label = "N/A (native market matching)"
    # FIX #2: surface partial coverage in the report when days were missing.
    days_requested = m.get("days_requested")
    days_covered = m.get("days_covered")
    days_missing = m.get("days_missing") or []
    coverage_line = (
        f"Coverage:   {days_covered}/{days_requested} day(s) "
        f"(PARTIAL — {len(days_missing)} day(s) missing)"
        if days_missing
        else None
    )
    if m.get("execution_ignored") == "maker":
        return "\n".join([
            "=" * 60,
            "RTB-Flow v1.0 -- Nautilus Backtester Report",
            "=" * 60,
            f"Strategy:   {strategy_name}",
            f"Period:     {date_from} -> {date_to}",
            *(["[WARNING] " + coverage_line] if coverage_line else []),
            "Mode:       SCREENING (approximate, signals only)",
            "Engine:     backend_nautilus (NautilusTrader)",
            "-" * 30 + " RESULT " + "-" * 22,
            m["execution_note"],
            f"Entry signals:  {m['entry_signal_count']}",
            "PnL Total:      N/A",
            "Win Rate:       N/A",
            "",
        ])

    # A1: the Mode line must NOT hardcode PRECISE — a Cribado (cache) run is
    # SCREENING (5m bar-close), and reporting it as tick-by-tick PRECISE lies.
    # Derive from the result classification (cache runs carry result_class
    # "SCREENING" and cache_source != "none").
    is_screening = (m.get("result_class") == RESULT_SCREENING) or (
        m.get("cache_source") not in (None, "none")
    )
    mode_line = (
        "Mode:       SCREENING (5m bar-close — PnL/WR APPROXIMATE, signals only)"
        if is_screening
        else "Mode:       PRECISE (aggTrades tick-by-tick)"
    )
    # A2: prominent warning at the very top of the RESULT block on SCREENING runs.
    screening_warning = (
        "[WARNING] SCREENING result — PnL/WR are APPROXIMATE (5m bar-close). "
        "Do NOT rank or promote on these numbers."
    )
    depth_provider = m.get("depth_provider")
    lines = [
        "=" * 60,
        "RTB-Flow v1.0 -- Nautilus Backtester Report",
        "=" * 60,
        f"Strategy:   {strategy_name}",
        f"Period:     {date_from} -> {date_to}",
        *(["[WARNING] " + coverage_line] if coverage_line else []),
        mode_line,
        f"Engine:     backend_nautilus (NautilusTrader)",
        f"Execution:  {execution_mode}",
        *([f"Depth provider: {_depth_provider_description(depth_provider)} "
           f"({depth_provider['root']})"] if depth_provider else []),
        *([_describe_depth_profile(m)] if "depth_profile" in m else []),
        *([f"Limit fills: {m['limit_fill_rule']}"] if "limit_fill_rule" in m else []),
        f"Capital:    ${capital:,.2f} USDT | Leverage: {leverage}x",
        f"Fees:       Taker {fees_pct:.3f}%"
        + (f" / Maker {m['maker_fees_pct']:.3f}%" if m.get("maker_fees_pct") is not None else "")
        + f" | Slippage: {slippage_label}",
        "-" * 30 + " RESULT " + "-" * 22,
        *([screening_warning] if is_screening else []),
        *(["[LIQUIDATED] Account wiped out -- Max Drawdown/DD$ are floor-capped "
           "at -100%; see PnL Total for the true unfloored loss."]
          if m.get("liquidated") else []),
        # F3: equity dipped below 0 mid-run and recovered — the floor masked part
        # of the excursion, so the headline PnL below is the honest unfloored figure
        # (which may be a smaller loss or even a profit on a recover-above run).
        *(["[FLOOR-MASKED] Equity hit 0 mid-run and recovered; PnL Total shows the "
           "true (unfloored) figure. Without a liquidation model this run may be "
           "physically unreachable on the venue -- treat with caution."]
          if m.get("equity_floor_masked") and not m.get("liquidated") else []),
        # F9: never let a silent PnL desync ship. If the independent trade-ledger
        # reconciliation failed, shout it right in the result block.
        *([f"[RECONCILIATION WARNING] 3-way PnL mismatch of "
           f"${m['reconciliation']['max_abs_diff']:,.4f} -- numbers below may not "
           f"be internally consistent; audit before trusting."]
          if isinstance(m.get("reconciliation"), dict)
          and not m["reconciliation"].get("ok", True) else []),
        f"Final capital:  ${m.get('final_capital', capital):,.2f}",
        f"PnL Total:      ${m.get('total_pnl', 0):+,.2f}  ({fmt_pct(m.get('total_pnl_pct', 0), sign=True)})",
        f"Total trades:   {m.get('total_trades', 0)}",
        f"Total fees:     ${m.get('total_fees', 0):,.2f}",
        # Real funding-settlement modeling (v1, native lane only): disclose
        # per-run whether funding was actually modeled, and how many windows.
        *([f"Funding:        MODELED ({m.get('funding_windows_charged', 0)} window(s), "
           f"total ${m.get('funding_total', 0):+,.2f} USDT"
           + (f", {m.get('funding_windows_missing', 0)} missing" if m.get('funding_windows_missing', 0) else "")
           + (f", {m.get('funding_windows_skipped_inflight', 0)} skipped in-flight" if m.get('funding_windows_skipped_inflight', 0) else "")
           # R4-002: these three were computed but never surfaced in the
           # human-readable report — the JSON key alone is not disclosure.
           + (f", {m.get('funding_windows_skipped_no_qty', 0)} skipped no-qty" if m.get('funding_windows_skipped_no_qty', 0) else "")
           + (f", {m.get('funding_ambiguous_charged', 0)} ambiguous-bracket charged" if m.get('funding_ambiguous_charged', 0) else "")
           + ")"]
          if m.get("funding_modeled") else
          ["Funding:        NOT MODELED (perp funding excluded -- PnL optimistic "
           "on holds crossing 8h settlement)"
           + (f" [{m.get('funding_table_error')}]" if m.get("funding_table_error") else "")]),
        # JA-011: loud partial-coverage banner, mirrors the OI under-seed
        # disclosure posture — a gap in the funding table biases PnL
        # optimistic for holds in the uncovered ranges. Denominator mirrors
        # the R4-001 fix: includes skipped-no-qty windows (genuinely
        # in-scope, uncharged), excludes skipped-inflight (out of scope).
        *([f"[FUNDING: PARTIAL COVERAGE] {m.get('funding_windows_missing', 0) + m.get('funding_windows_skipped_no_qty', 0)} of "
           f"{m.get('funding_windows_charged', 0) + m.get('funding_windows_missing', 0) + m.get('funding_windows_skipped_no_qty', 0)} "
           f"settlement window(s) uncharged (missing rate or no usable quantity) -- "
           f"PnL optimistic for holds in uncovered ranges."]
          if m.get("funding_coverage") == "partial" else []),
        # liq_guard_skips_funding_depleted (JA-008): documented as "a blind
        # spot that must not be silent" — a funding-driven wb<=0 means the
        # real account was likely liquidated while this backtest rides on.
        # Needs human-readable visibility, not just a log line + JSON key.
        *([f"[FUNDING-DRIVEN LIQ-GUARD SKIP] {m.get('liq_guard_skips_funding_depleted', 0)} "
           f"bar(s) had wallet balance <= 0 (after accrued funding) but the "
           f"liquidation-halt guard skipped the check -- the real account was "
           f"likely already liquidated while this backtest rides on."]
          if m.get("liq_guard_skips_funding_depleted", 0) > 0 else []),
        # F-3: no execution-layer liquidation model (equity floored at 0, no
        # maintenance-margin halt). Disclose per-run.
        *(["Liquidation:    NOT MODELED (equity floored at 0; no maintenance-margin "
           "halt -- a margin breach mid-hold is not enforced)"]
          if m.get("liquidation_modeled") is False else []),
        # Event-based halt signal (D-003): liquidation_halts stays independent
        # of the depletion `liquidated` flag (a cross liquidation leaves
        # residual equity > 0). OR it into the halt disclosure without
        # overwriting `liquidated`'s depletion meaning.
        *([f"[LIQUIDATION HALT] {m.get('liquidation_halts', 0)} position(s) "
           f"force-closed at the computed maintenance-margin liquidation price "
           f"this run (bar-close v1, native lane)."]
          if m.get("liquidation_halts", 0) > 0 else []),
        *([f"[BREACH-BUT-ESCAPED] {m.get('breach_but_escaped', 0)} bar(s) breached "
           f"the liquidation price but escaped via a non-liquidation path "
           f"(TP/SL/condition exit, in-flight-exit stand-down, or entry-bar "
           f"restriction) -- disclosed bar-close model blind spot, no ledger effect."]
          if m.get("breach_but_escaped", 0) > 0 else []),
        # H3 (R1-001/R4-004): MMR table provenance disclosure whenever the
        # halt was modeled this run.
        *([f"[LIQUIDATION MMR] table version={m.get('mmr_table_version')} -- "
           f"{'UNVERIFIED' if m.get('mmr_table_unverified') else 'verified'} "
           f"against the live Binance schedule."]
          if m.get("liquidation_modeled") and m.get("mmr_table_version") is not None
          else []),
        # H1 (R4-003): a non-flat SimulatedExchange after a liquidation halt
        # is a hard signal, not a footnote -- surface it prominently.
        *([f"[LIQUIDATION FLATTEN FAILED] {m.get('liquidation_flatten_failed', 0)} "
           f"reduce-only flatten(s) failed to build/submit after a liquidation "
           f"halt -- the ledger row was closed but the SimulatedExchange net "
           f"position may remain NON-FLAT. Audit before trusting this run."]
          if m.get("liquidation_flatten_failed", 0) > 0 else []),
        # A4/H3: the halt was disabled gracefully because the MMR table
        # failed to load/validate this run.
        *([f"[LIQUIDATION HALT DISABLED] MMR table invalid -- halt disabled "
           f"for this run: {m.get('liq_table_error')}"]
          if m.get("liq_table_error") else []),
        *(["[MARGIN-BREACH] Intra-trade MTM drawdown >= initial capital: this run "
           "likely could NOT have happened on the venue (real liquidation would "
           "have closed the position). Treat PnL as fiction."]
          if m.get("mtm_liquidation_breach") else []),
        # WU3 (H2): a VALIDATED result at zero-latency is a baseline, not a
        # promotion credential -- the Step 2b latency sweep is mandatory before
        # promoting past this run.
        *(["[LATENCY] zero-latency baseline -- optimistic; the Step 2b latency "
           "sweep (docs/STRATEGY_PROMOTION_WORKFLOW.md) is MANDATORY before "
           "promotion."]
          if execution_mode == "nautilus_trade_fill" and m.get("zero_latency_baseline") else []),
        "-" * 30 + " WIN/LOSS " + "-" * 20,
        f"Win Rate:       {m.get('win_rate', 0):.1f}%",
        f"Winners:        {m.get('winners', 0)} | Losers: {m.get('losers', 0)}",
        f"Profit Factor:  {fmt_ratio(m.get('profit_factor', 0))}",
        f"Avg Win:        ${m.get('avg_win', 0):+,.2f}",
        f"Avg Loss:       ${m.get('avg_loss', 0):,.2f}",
        f"Expectancy:     ${m.get('expectancy', 0):+,.2f} per trade",
        f"Avg R:R:        {m.get('avg_rr', 0):.2f}",
        "-" * 30 + " RISK " + "-" * 24,
        # Value column aligned across the whole RISK block: the two "Max DD $"
        # labels are the widest, so the shorter siblings pad up to that column
        # (labels are 20 chars + 1 space; value starts at col 22) instead of the
        # DD$ lines jutting past everything else. Purely cosmetic — no values change.
        f"Max Drawdown:        {fmt_pct(-m.get('max_drawdown_pct', 0))} (realized/closed-trade)",
        # B2: max_drawdown_abs is the $ gap AT the worst-% point; max_drawdown_abs_peak
        # is the deepest $ dip anywhere on the curve (may be at a higher peak / smaller %).
        f"Max DD $ (@worst %): ${m.get('max_drawdown_abs', 0):,.2f}",
        f"Max DD $ (peak):     ${m.get('max_drawdown_abs_peak', 0):,.2f}",
        # R5-2: intra-trade MTM drawdown (5m granularity) — the unrealized excursion
        # COMPONENT the realized (closed-trade) curve above cannot see. NOTE it is NOT
        # a strict superset of the realized DD: it samples only intra-bar (bar.low/high)
        # while a position is open and excludes exit fees, so on a run whose deepest
        # dip comes from a SEQUENCE of small closed losses it can read LOWER than the
        # realized DD. Read the two together, not one as a bound on the other. Shown
        # only when the native lane computed it (present + non-zero).
        *([f"Max DD (MTM 5m):     {fmt_pct(-m.get('max_drawdown_pct_mtm', 0))} "
           f"(-${m.get('max_drawdown_abs_mtm', 0):,.2f}) intra-trade excursion"]
          if m.get("max_drawdown_pct_mtm") else []),
        f"Max wins consec.:    {m.get('max_consecutive_wins', 0)}",
        f"Max loss consec.:    {m.get('max_consecutive_losses', 0)}",
        "-" * 30 + " RATIOS " + "-" * 22,
        f"Sharpe:  {fmt_ratio(m.get('sharpe_ratio', 0))}",
        f"Sortino: {fmt_ratio(m.get('sortino_ratio', 0))}",
        f"SQN:     {fmt_ratio(m.get('sqn', 0))}",
        f"Calmar:  {fmt_ratio(m.get('calmar_ratio', 0))}",
    ]

    # Execution quality — ATIT (avg+median), direction-aware adverse slippage (bps),
    # and the latency assumption. A median ATIT far below the mean flags that the
    # strategy captures delayed momentum on a few long holds, not the short flow it
    # claims. Latency 0ms is the optimistic baseline, not a checked-and-fine result.
    atit_avg = m.get("avg_duration_seconds") or 0
    atit_med = m.get("median_duration_seconds") or 0
    eq = m.get("execution_quality")
    lat = m.get("latency_model_ms")
    if atit_avg or atit_med or eq or lat is not None:
        lines.append("-" * 30 + " EXECUTION " + "-" * 19)
    if atit_avg or atit_med:
        lines.append(f"ATIT (avg/med):  {atit_avg:,.0f}s / {atit_med:,.0f}s")
    if eq and eq.get("trades_with_slippage"):
        lines.append(
            f"Adverse slip (bps): entry {eq['avg_entry_slippage_bps']:+.2f} | "
            f"exit {eq['avg_exit_slippage_bps']:+.2f} | "
            f"roundtrip {eq['avg_roundtrip_slippage_bps']:+.2f}"
        )
        lines.append(
            f"Worst entry: {eq['worst_entry_slippage_bps']:+.2f} bps | "
            f"Partial exits: {eq['partial_exit_rate_pct']:.0f}%"
        )
    if lat is not None:
        base = lat.get("base", 0) or 0
        note = "optimistic baseline (0ms)" if base == 0 else "modeled"
        lines.append(f"Latency:         {base:.0f}ms ({note})")
    sbt = m.get("same_bar_sl_tp")
    if sbt and sbt.get("exit_check_bars"):
        lines.append(
            f"Same-bar SL+TP:  {sbt['ambiguous_bars']}/{sbt['exit_check_bars']} bars "
            f"({sbt['ambiguous_pct']:.1f}%) -> intrabar-exit ambiguity"
        )

    # By exit reason
    by_exit = m.get("by_exit_reason", {})
    if by_exit:
        lines.append("-" * 28 + " BY EXIT REASON " + "-" * 16)
        for reason, data in sorted(by_exit.items()):
            lines.append(
                f"  {reason:<20} {data['count']:3d} trades | "
                f"WR {data['win_rate']:.0f}% | PnL ${data['total_pnl']:+,.2f}"
            )

    # By market mode
    by_mode = m.get("by_market_mode", {})
    if by_mode:
        lines.append("-" * 28 + " BY MARKET MODE " + "-" * 16)
        for mode, data in sorted(by_mode.items()):
            lines.append(
                f"  {mode:<20} {data['trades']:3d} trades | "
                f"WR {data['win_rate']:.0f}% | PnL ${data['total_pnl']:+,.2f}"
            )

    actor_plan = m.get("actor_plan")
    if isinstance(actor_plan, dict):
        lines.append("-" * 26 + " ACTOR PLAN " + "-" * 22)
        lines.append(f"  Runtime plan:  {actor_plan.get('runtime_plan', 'unknown')}")
        lines.append(f"  Plan source:   {actor_plan.get('plan_source', 'unknown')}")
        lines.append(f"  Experimental:  {str(actor_plan.get('is_experimental', False)).upper()}")
        is_promotable = actor_plan.get("is_promotable")
        if is_promotable is not None:
            promo_label = "YES" if is_promotable else "NO — SCREENING-tier actor(s) in plan"
            lines.append(f"  Promotable:    {promo_label}")

        warning = actor_plan.get("warning")
        if warning:
            lines.append(f"  WARNING: {warning}")

        plan_meta = actor_plan.get("plan")
        if isinstance(plan_meta, dict):
            actor_names = plan_meta.get("actors") or []
            lines.append(f"  Actors ({len(actor_names)}): {', '.join(actor_names)}")

        # ── Advisory dependency plan ─────────────────────────────────────────
        advisory_plan = actor_plan.get("advisory_plan")
        if isinstance(advisory_plan, dict):
            lines.append("-" * 26 + " ADVISORY PLAN " + "-" * 19)
            advisory_actors = advisory_plan.get("actors") or []
            lines.append(f"  Advisory actors ({len(advisory_actors)}): {', '.join(advisory_actors) if advisory_actors else '(none)'}")
            lines.append(f"  Implicit actors: {len(advisory_plan.get('implicit_actors', []))}")

            unsupported_count = actor_plan.get("advisory_unsupported_count", 0)
            unsupported_indicators = actor_plan.get("advisory_unsupported_indicators") or []
            if unsupported_count > 0:
                lines.append(f"  UNSUPPORTED ({unsupported_count}): {', '.join(unsupported_indicators)}")
                lines.append(
                    "  DEPENDENCY-PLAN PROMOTION BLOCKED: advisory plan has "
                    "unmapped indicators. Full canonical plan still executes — "
                    "no runtime impact."
                )

        advisory_unsupported = actor_plan.get("advisory_unsupported_indicators") or []
        if advisory_unsupported:
            lines.append("")
            lines.append("  â•”â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•—")
            lines.append("  ║  ADVISORY WARNING — UNSUPPORTED INDICATORS   ║")
            lines.append("  â• â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•£")
            lines.append(
                f"  ║  Strategy references {len(advisory_unsupported)} indicator(s) with no       ║"
            )
            lines.append("  ║  Nautilus actor mapping (e.g. liq_*).        ║")
            lines.append("  ║  Execution uses FULL canonical plan —         ║")
            lines.append("  ║  no runtime impact. Dependency-plan           ║")
            lines.append("  ║  promotion blocked until all indicators       ║")
            lines.append("  ║  are mapped to Nautilus actors.               ║")
            for indicator in advisory_unsupported[:5]:
                pad = indicator.ljust(35)
                lines.append(f"  ║  ─ {pad} ║")
            if len(advisory_unsupported) > 5:
                lines.append(f"  ║  ─ ... and {len(advisory_unsupported) - 5} more {'':25} ║")
            lines.append("  â•šâ•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•")

    # ── Execution mode + classification badge ────────────────────────────
    result_class = m.get("result_class")
    gate_status = m.get("gate_status")
    if result_class:
        lines.append(f"  Result class:  {result_class}")
    if gate_status:
        lines.append(f"  Gate status:   {gate_status}")
    if m.get("cache_source") and m["cache_source"] != "none":
        lines.append(f"  Cache source:  {m['cache_source']}")

    lines.append("=" * 60)
    return "\n".join(lines)


def _safe_float(value) -> float:
    """Convert numeric-ish values (including Nautilus Money strings) to float."""
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        try:
            return float(str(value).split()[0])
        except (TypeError, ValueError, IndexError):
            return 0.0


def _avg_existing(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _annotate_native_execution_metrics(
    metrics: dict,
    all_trades: list[dict],
    closed_trades_for_metrics: int,
    strategy=None,
) -> None:
    """Add native execution diagnostics to metrics (B1: no experimental classification)."""
    from backend_nautilus.backtest.metrics import BacktestMetrics

    entry_deltas = [
        _safe_float(t.get("entry_fill_delta"))
        for t in all_trades
        if t.get("entry_fill_delta") is not None
    ]
    exit_deltas = [
        _safe_float(t.get("exit_fill_delta"))
        for t in all_trades
        if t.get("exit_fill_delta") is not None
    ]
    # B1 promotion: native_experimental, native_warning, native_parity_status REMOVED.
    # Classification is now via result_class + gate_status, not native-specific fields.
    metrics["native_fill_model"] = "nautilus_market_matching"
    metrics["native_fee_model"] = "instrument_fee_from_cli_config"
    metrics["native_avg_entry_fill_delta"] = _avg_existing(entry_deltas)
    metrics["native_avg_exit_fill_delta"] = _avg_existing(exit_deltas)
    # Direction-aware adverse slippage (bps) + partial-exit rate. Supersedes the
    # sign-naive USD averages above for fidelity reads; those are kept for back-compat.
    metrics["execution_quality"] = BacktestMetrics.execution_quality(all_trades)
    metrics["native_total_trades_exported"] = len(all_trades)
    metrics["native_closed_trades_for_metrics"] = closed_trades_for_metrics
    metrics["native_open_trades"] = len(all_trades) - closed_trades_for_metrics
    # R5-2: intra-trade mark-to-market drawdown (5m-bar granularity), a RISK
    # disclosure the realized/closed-trade max_drawdown is blind to. It captures the
    # unrealized excursion of an OPEN position, so it can exceed the realized DD when
    # a position dips mid-hold and recovers — but it is NOT a strict superset: a run
    # whose deepest dip comes from a sequence of small CLOSED losses can show a LOWER
    # MTM DD than realized. Read the two together. Separate figure — total_pnl untouched.
    metrics["max_drawdown_pct_mtm"] = _safe_float(
        getattr(strategy, "_native_max_mtm_drawdown_pct", 0.0)
    )
    metrics["max_drawdown_abs_mtm"] = _safe_float(
        getattr(strategy, "_native_max_mtm_drawdown_abs", 0.0)
    )
    # Fidelity diagnostic: how often SL and TP coexisted inside the same 5m bar
    # (the intrabar-exit ambiguity native bracket orders resolve). A high pct means
    # the bar-level exit heuristic is deciding many outcomes that real tick ordering
    # would decide — i.e. the PnL is more sensitive to the pending intrabar fix.
    same_bar = int(getattr(strategy, "_same_bar_sl_tp_bars", 0) or 0)
    exit_bars = int(getattr(strategy, "_exit_check_bars", 0) or 0)
    metrics["same_bar_sl_tp"] = {
        "ambiguous_bars": same_bar,
        "exit_check_bars": exit_bars,
        "ambiguous_pct": (same_bar / exit_bars * 100.0) if exit_bars else 0.0,
    }
    # A2 fidelity diagnostic: how many entries opened in the SAME 5m bar as a
    # just-closed position. In backtest the inline synchronous close reopens the
    # re-entry gate within the bar; in live the gate waits for the async
    # on_position_closed — so a positive count is exactly the backtest↔live
    # trade-count divergence (backtest can produce MORE trades than live).
    # Behavior is unchanged; this only measures the gap.
    metrics["same_bar_reentries"] = int(getattr(strategy, "_same_bar_reentries", 0) or 0)
    # R2-001b / R3-001: bars where the worst intrabar price breached the
    # bar-start liquidation price but no halt fired (SL/TP/condition escape,
    # in-flight-exit stand-down, or entry-bar restriction) — a transparency
    # counter for the bar-close model's disclosed residual blind spots. Pure
    # pass-through of strategy state; no derivation logic here (R2-001b).
    metrics["breach_but_escaped"] = int(getattr(strategy, "breach_but_escaped", 0) or 0)
    # H1 (R4-003): pass through the flatten-failure counter so a non-flat
    # SimulatedExchange after a liquidation halt is visible in the report,
    # not silent.
    metrics["liquidation_flatten_failed"] = int(
        getattr(strategy, "liquidation_flatten_failed", 0) or 0
    )
    # H3 (R1-001/R4-004): disclose whether the MMR table failed to
    # load/validate this run (A4) — the halt is disabled gracefully in that
    # case, and the report must say so rather than silently show zero halts.
    metrics["liq_table_error"] = getattr(strategy, "_liq_table_error", None)
    # JA2-002 / JD-B-001: `liquidation_modeled` was computed BEFORE this
    # function runs (it only knows nautilus_trade_fill + liquidation_halt_
    # enabled at that point — `_liq_table_error` isn't populated until here,
    # since it is read from strategy state). A table load/validation failure
    # means the halt was NOT actually enforced this run even though those two
    # flags were true — downgrade the metric so the report doesn't claim
    # liquidation was modeled when it silently disabled itself. The
    # `liq_table_error` string + banner already explain why.
    if metrics["liq_table_error"] and metrics.get("liquidation_modeled"):
        metrics["liquidation_modeled"] = False
    ledger = getattr(strategy, "_native_ledger", None) if strategy is not None else None
    metrics["native_fills_count"] = len(getattr(ledger, "order_events", [])) if ledger else 0
    metrics["commission_events_total"] = len(getattr(ledger, "commission_events", [])) if ledger else 0
    entry_metrics = getattr(strategy, "limit_entry_metrics", None)
    if entry_metrics is not None and (limit_entry := entry_metrics()) is not None:
        metrics["limit_entry"] = limit_entry
    limit_metrics = getattr(strategy, "limit_execution_metrics", None)
    if limit_metrics is not None and (limit_execution := limit_metrics()) is not None:
        metrics["limit_execution"] = limit_execution
    metrics.setdefault("parity_warnings", [])


def _compute_funding_coverage(
    *,
    funding_modeled: bool,
    funding_windows_charged: int,
    funding_windows_missing: int,
    funding_windows_skipped_no_qty: int,
) -> str:
    """PURE helper (R4-001/R2-003, mutation-proof): the funding-coverage
    tri-state banner input, mirrors the OI under-seed disclosure posture.

    >``_FUNDING_PARTIAL_COVERAGE_THRESHOLD`` uncharged (of windows that were
    IN SCOPE — a position was open at the boundary — but not charged, either
    because the rate was missing OR because no usable quantity was found)
    -> "partial" — PnL optimistic for holds in the uncovered ranges.

    R4-001: the denominator previously excluded
    `funding_windows_skipped_no_qty`, which could report "full" coverage on a
    run that was mostly silently skipped for lack of a usable quantity.
    `funding_windows_skipped_inflight` is intentionally EXCLUDED from both —
    those windows were genuinely out of scope (the position drained intrabar
    strictly before the settlement instant), not a coverage gap.

    Factored out of `main()` (same rationale as `_augment_native_metrics`)
    so `test_funding_coverage_banner.py` can call this directly instead of
    re-implementing its math in the test body.
    """
    if not funding_modeled:
        return "none"
    uncharged = funding_windows_missing + funding_windows_skipped_no_qty
    in_scope = funding_windows_charged + uncharged
    if in_scope == 0 or uncharged == 0:
        return "full"
    if (uncharged / in_scope) > _FUNDING_PARTIAL_COVERAGE_THRESHOLD:
        return "partial"
    return "full"


def _reconcile_funding_tallies(
    funding_counter: float, all_trades: list[dict],
) -> tuple[float, float, float, bool]:
    """PURE helper (F8 extraction, JD PROMPT B R3 follow-up): reconciles the
    TWO independent funding tallies — the strategy's per-window counter
    (``funding_counter`` == ``metrics["funding_total"]``) vs the ledger sum of
    per-row ``accrued_funding`` over ALL trades (open + closed).

    Every accrued window lands on exactly one live row (partials carry it to
    the remainder leg), so these must agree up to float re-association noise.
    A larger gap means funding was lost or double-counted between the
    counter and the ledger — surface it instead of silently trusting either
    number. Deterministic (pure function of its inputs), so it stays
    bit-exact across identical runs.

    RONDA 2 (JD PROMPT B F8): reconciles against the sum over ALL rows,
    including any still-OPEN row. ``metrics["total_funding"]`` sums only the
    OPEN-filtered ``metrics_input_trades``, but the counter accrues on the
    live (open) holder too — so if a position is stuck OPEN at end of data
    (no EOD synthetic close), comparing against the filtered sum would flag
    a spurious mismatch. Summing over ``all_trades`` matches the counter's
    basis exactly; in the normal case (position closed/synthesized at EOD)
    it equals ``total_funding``, so this is a no-op there.

    Factored out of ``main()`` (same rationale as ``_compute_funding_coverage``
    / ``_augment_native_metrics``) so a behavioral unit test can drive this
    directly instead of pinning `main()`'s source text (the prior F8 lock was
    a source-substring assertion — brittle to any cosmetic refactor of
    `main()`, and not actually exercising the formula).

    Returns ``(funding_ledger, funding_recon_delta, funding_recon_tol,
    funding_reconciled)``. Metric keys and the WARNING log message at the
    call site are UNCHANGED — this extraction is purely a relocation of the
    arithmetic, byte-identical output.
    """
    funding_ledger = sum(_safe_float(t.get("accrued_funding")) for t in all_trades)
    funding_recon_delta = funding_counter - funding_ledger
    funding_recon_tol = 1e-6 + 1e-6 * abs(funding_counter)
    funding_reconciled = abs(funding_recon_delta) <= funding_recon_tol
    return funding_ledger, funding_recon_delta, funding_recon_tol, funding_reconciled


def _augment_native_metrics(
    metrics: dict,
    trades: list[dict],
    args,
    capital: float,
    execution_mode: str,
    limit_fill_rule: str | None = None,
) -> None:
    """PURE helper (judgment-day round 1, FIX 4) -- the exact WU3/WU4/WU1
    native-metrics wiring, factored out of `main()` so it is mutation-proof:
    `test_run_backtest_nautilus_native_metrics.py` calls THIS function
    directly rather than re-implementing its math in the test body, so
    deleting/breaking this wiring in `main()` trips the test.

    Sets (mutates `metrics` in place):
      zero_latency_baseline  -- always (any execution_mode)
      fill_model              -- only for nautilus_trade_fill (FIX 8: recording
                                  the FillModel knob on a compat run is a
                                  zero-effect anti-pattern -- TradeSimulator
                                  ignores it)
      execution_haircut / total_pnl_haircut / total_pnl_pct_haircut
                               -- only for nautilus_trade_fill (native mode
                                  ignores --slippage-pct on fills entirely, so
                                  this metrics-layer haircut is what makes the
                                  slippage_5x stress actually move fitness PnL)

    `capital` is passed explicitly (rather than reading `args.capital`) so
    tests can exercise it independently of a full argparse Namespace.
    """
    # WU3 (H2): machine-readable flag for the zero-latency fidelity baseline. This
    # does NOT demote result_class (the WFO/scenario pipeline runs at latency 0 by
    # design and fold_runner.py hard-requires validation_status=="VALIDATED") — it
    # only annotates the run so the mandatory Step 2b latency-sweep promotion gate
    # (docs/STRATEGY_PROMOTION_WORKFLOW.md) can be enforced/read downstream.
    metrics["zero_latency_baseline"] = (
        args.latency_ms == 0 and args.insert_latency_ms == 0 and args.cancel_latency_ms == 0
    )
    # WU4 (H1): record the opt-in FillModel decision for auditability. Default
    # (both knobs unset) -> the literal "default_certain_fill" -- honest label for
    # the current default (no queue-position model, 100% fill on touch).
    #
    # judgment-day round 1, FIX 8: only record for nautilus_trade_fill --
    # `compat_fixed_slippage` runs via TradeSimulator, which ignores the venue
    # FillModel entirely, so recording it there is a knob with zero effect.
    if execution_mode == "nautilus_trade_fill":
        from backend_nautilus.backtest.fill_model import fill_model_metrics

        metrics["fill_model"] = fill_model_metrics(
            _effective_limit_probability(args, limit_fill_rule),
            args.prob_slippage,
            args.fill_model_seed,
        )
        if limit_fill_rule is not None:
            metrics["limit_fill_rule"] = limit_fill_rule
    else:
        metrics["fill_model"] = "n/a_compat_mode"
    # WU1 (C1/H4/H5/M1/M5): native (nautilus_trade_fill) mode ignores
    # --slippage-pct entirely (fills come from the SimulatedExchange, not a fixed
    # slippage model) — that made the slippage_5x robustness stress a NO-OP for
    # native runs. Apply a metrics-layer post-hoc execution haircut so the fitness
    # PnL used for ranking/WFO/scenarios actually moves with slippage_pct. The raw
    # total_pnl/total_pnl_pct stay UNTOUCHED (venue-faithful, 3-way reconciliation
    # unaffected) — only the new *_haircut keys carry the adjusted figures.
    if execution_mode == "nautilus_trade_fill":
        from backend_nautilus.backtest.metrics import BacktestMetrics

        _hc = BacktestMetrics.execution_haircut(trades, args.slippage_pct, capital)
        metrics["execution_haircut"] = _hc
        metrics["total_pnl_haircut"] = metrics["total_pnl"] - _hc["cost_usdt"]
        # Same percentage basis as total_pnl_pct (calculate()'s A8 guard: 0.0 on a
        # non-positive capital base instead of dividing by zero).
        metrics["total_pnl_pct_haircut"] = (
            (metrics["total_pnl_haircut"] / capital * 100) if capital > 0 else 0.0
        )

        # WU1 fill-fidelity-r4: per-trade haircut cost annotation + ADDITIVE
        # haircut-adjusted ratio metrics (profit_factor_haircut/win_rate_haircut/
        # sharpe_ratio_haircut/sortino_ratio_haircut). Foundation for haircut-aware
        # ranking consumers landing later -- this round only EMITS the keys, never
        # mutates pnl_net/total_pnl/equity/any existing key.
        _per_trade = BacktestMetrics.execution_haircut_per_trade(trades, args.slippage_pct)
        # Annotate EVERY input row in place with its own cost (additive key,
        # dicts are the SAME objects later persisted by `_save_outputs` ->
        # `_persistable_trades`; only the EOD-synthetic row is dropped there).
        for _row, _pt in zip(trades, _per_trade):
            _row["haircut_cost_usdt"] = _pt["cost_usdt"]

        if args.slippage_pct > 0:
            # Mirror calculate_from_event_ledger's scored-row filter exactly
            # (metrics.py ~line 81-85): excludes the EOD-synthetic close (no
            # realized PnL) and any row with a None pnl. LIQ-synthetic rows DO
            # have a real pnl (booked at the liquidation price) so they stay
            # scored here, same as in calculate_from_event_ledger.
            _scored_idx = [
                i
                for i, t in enumerate(trades)
                if t.get("exit_source") != _EOD_SYNTHETIC_MARKER
                and t.get("pnl_net", t.get("realized_pnl")) is not None
            ]
            _sf = BacktestMetrics._safe_float
            adj_pnls = [
                _sf(trades[i].get("pnl_net", trades[i].get("realized_pnl")))
                - _per_trade[i]["cost_usdt"]
                for i in _scored_idx
            ]

            if adj_pnls:
                _wins = [p for p in adj_pnls if p > 0]
                _losses = [p for p in adj_pnls if p <= 0]
                _gross_profit = sum(_wins) if _wins else 0.0
                _gross_loss = abs(sum(_losses)) if _losses else 0.0
                # Same zero-guard/inf convention as BacktestMetrics.calculate's
                # profit_factor (metrics.py ~line 370).
                metrics["profit_factor_haircut"] = (
                    _gross_profit / _gross_loss
                    if _gross_loss > 0
                    else (float("inf") if _gross_profit > 0 else 0)
                )
                _n = len(adj_pnls)
                _win_count = len(_wins)
                metrics["win_rate_haircut"] = (
                    _win_count / _n * 100 if _n > 0 else 0
                )

                if capital > 0:
                    _returns = [p / capital for p in adj_pnls]
                else:
                    _returns = [0.0 for _ in adj_pnls]
                _avg_return = sum(_returns) / len(_returns) if _returns else 0
                if len(_returns) > 1:
                    _variance = sum((r - _avg_return) ** 2 for r in _returns) / (
                        len(_returns) - 1
                    )
                    _std_return = math.sqrt(_variance)
                else:
                    _std_return = 0
                _annual_factor = math.sqrt(365)
                metrics["sharpe_ratio_haircut"] = (
                    (_avg_return / _std_return) * _annual_factor
                    if _std_return > 0
                    else 0
                )
                _negative_returns = [r for r in _returns if r < 0]
                if _negative_returns:
                    _downside_variance = sum(r ** 2 for r in _negative_returns) / len(
                        _returns
                    )
                    _downside_std = math.sqrt(_downside_variance)
                    metrics["sortino_ratio_haircut"] = (
                        (_avg_return / _downside_std) * _annual_factor
                        if _downside_std > 0
                        else 0
                    )
                else:
                    metrics["sortino_ratio_haircut"] = (
                        float("inf") if _avg_return > 0 else 0
                    )


def _annotate_parity_report(metrics: dict, execution_mode: str, requested: bool) -> None:
    """Record explicit parity-report status without silently claiming approval."""
    if not requested:
        return
    if execution_mode != "nautilus_trade_fill":
        metrics["parity_report"] = {
            "requested": True,
            "status": "skipped_not_native_mode",
        }
        return
    metrics["parity_report"] = {
        "requested": True,
        "status": "native_metrics_recorded_no_compat_rerun",
        "fields": ["total_trades", "total_pnl", "win_rate", "total_fees"],
        "tolerances": {
            "trade_count": "exact",
            "pnl_pct": 1.0,
            "win_rate_pp": 0.5,
            "fees_usdt_per_trade": 0.01,
        },
    }
    metrics.setdefault("parity_warnings", []).append(
        "--parity-report recorded native metrics only; compat rerun gate remains Phase 4."
    )


def _compare_parity_metrics(native_metrics: dict, compat_metrics: dict) -> dict:
    """Compare native and compat metrics for the trade_parity fidelity gate.

    AGGREGATE gate — checks trade_count + win_rate (count-based) + fees ONLY.
    Per-trade exit_reason parity is enforced ONLY in the full-day integration
    test (test_compat_vs_native_parity_full_day), NOT in this function.

    Structural checks (determine pass/fail status):
      - trade_count: must be exact (PRIMARY -- same signals, same trade count)
      - win_rate: count-based -- up to k marginal trade flips (k scales with sample
        size, floor 1) since two different fill models legitimately flip borderline
        trades; see inline rationale. NOT a flat percentage-point tolerance.
        Below 4 trades, exact match required (tiny-N guard: any whole-trade flip
        is total divergence at that scale).
      - total_fees: within 5% relative (with a 0.01/trade absolute floor)

    Informational checks (computed and included in report, do NOT affect status):
      - total_pnl: native fills at real Nautilus aggTrade prices; compat fills
        at a fixed 0.01% slippage on signal_price.  These are fundamentally
        different fill-price models -- they naturally produce different absolute
        PnL values.  Native is the MORE faithful fill model.  Forcing PnL
        equality would degrade native to compat's crude slippage model, which
        is architecturally wrong.  PnL is logged for transparency only.

    D-010 (liquidation halt, native lane only): on a wide-excursion fixture
    where the native lane's bar-close maintenance-margin halt fires
    (liquidation_halts > 0), native and compat trade_count/exit_reason
    sequences WILL diverge by design -- the compat lane (TradeSimulator) has
    no liquidation halt yet (deferred fast-follow mirror). This is an
    EXPECTED, documented divergence, not a fidelity regression; any parity
    fixture that intentionally exercises a liquidating excursion should be
    excluded from strict trade_count/win_rate parity assertions pending that
    fast-follow. See
    openspec/changes/2026-07-12-nautilus-liquidation-halt/design.md "Parity".
    """
    # I1 fix (JD-B-004/R3-010): make the D-010 exclusion PROGRAMMATIC, not
    # just a docstring note. When the native-lane run reports
    # liquidation_halts > 0, the compat lane (no halt yet) is EXPECTED to
    # diverge on trade_count/win_rate by design -- exclude this comparison
    # from the STRICT structural gate and log why, rather than silently (or
    # falsely) failing/passing a by-design divergence.
    native_liquidation_halts = int(native_metrics.get("liquidation_halts", 0) or 0)
    if native_liquidation_halts > 0:
        logger.info(
            "[parity] native lane fired %d liquidation halt(s) this run -- "
            "excluding trade_count/win_rate/exit_reason from strict parity "
            "(compat lane has no liquidation halt yet, D-010 by-design "
            "divergence).",
            native_liquidation_halts,
        )
        return {
            "status": "excluded",
            "excluded_reason": (
                f"native lane fired {native_liquidation_halts} liquidation "
                "halt(s) -- compat lane has no halt (D-010 by-design "
                "divergence); strict trade_count/win_rate/exit_reason parity "
                "not applicable this run."
            ),
            "checks": {},
        }

    native_trades = int(native_metrics.get("total_trades", 0) or 0)
    compat_trades = int(compat_metrics.get("total_trades", 0) or 0)
    native_pnl = _safe_float(native_metrics.get("total_pnl"))
    compat_pnl = _safe_float(compat_metrics.get("total_pnl"))
    native_wr = _safe_float(native_metrics.get("win_rate"))
    compat_wr = _safe_float(compat_metrics.get("win_rate"))
    native_fees = _safe_float(native_metrics.get("total_fees"))
    compat_fees = _safe_float(compat_metrics.get("total_fees"))

    if native_trades == 0 and compat_trades == 0:
        return {
            "status": "warning",
            "checks": {
                "execution_observed": {
                    "native": native_trades,
                    "compat": compat_trades,
                    "ok": False,
                    "reason": "zero-trade parity cannot prove execution fidelity",
                }
            },
        }

    trade_count_ok = native_trades == compat_trades
    # win_rate divergence is only meaningful in WHOLE-TRADE units. A single marginal
    # trade flipping win<->loss between two DIFFERENT fill models (native real
    # aggTrade fills vs compat fixed slippage) is the SAME by-design phenomenon as
    # PnL divergence — win_rate is just sign(pnl) aggregated. A flat 0.5pp tolerance
    # is statistically meaningless at low trade counts (1 flip in 7 trades = 14.3pp).
    # Allow up to k trades to flip, k scaling with sample size (5%, floor 1),
    # converted back to percentage points. Systematic divergence (>k flips) still
    # fails. Per-trade exit_reason parity is checked separately in the full-day
    # integration test (test_compat_vs_native_parity_full_day), not in this function.
    wr_n = max(compat_trades, native_trades)
    # FIX A2/B2: cap at 2 to prevent systematic divergence from being hidden at
    # large N (<=2 marginal flips allowed regardless of sample size).
    # Tiny-N guard (FIX R1): below 4 trades, require exact win_rate match so a
    # 1-trade sample cannot silently pass 0% vs 100% win_rate divergence.
    if wr_n < 4:
        allowed_flips = 0  # tiny sample: any whole-trade flip is total divergence
    else:
        allowed_flips = min(max(1, (5 * wr_n + 99) // 100), 2)
    win_rate_tol_pp = (allowed_flips / max(wr_n, 1)) * 100.0
    win_rate_ok = abs(native_wr - compat_wr) <= win_rate_tol_pp + 1e-9
    # Fees scale with fill-price notional. Native fills at real aggTrade prices,
    # compat at fixed slippage, so fees differ by the same by-design fill-price
    # margin as PnL. Use a relative tolerance (5%) with a per-trade absolute floor:
    # absorbs fill-price noise but still catches a gross fee/sizing mismatch.
    fee_tol = max(abs(compat_fees) * 0.05, max(compat_trades, 1) * 0.01)
    fees_ok = abs(native_fees - compat_fees) <= fee_tol

    # PnL is informational only -- see docstring above.
    pnl_tol = max(abs(compat_pnl) * 0.01, 0.01)
    pnl_ok = abs(native_pnl - compat_pnl) <= pnl_tol

    checks = {
        "trade_count": {
            "native": native_trades,
            "compat": compat_trades,
            "ok": trade_count_ok,
        },
        "win_rate": {
            "native": native_wr,
            "compat": compat_wr,
            "tolerance_pp": win_rate_tol_pp,
            "allowed_trade_flips": allowed_flips,
            "ok": win_rate_ok,
        },
        "total_fees": {
            "native": native_fees,
            "compat": compat_fees,
            "tolerance": fee_tol,
            "ok": fees_ok,
            "informational_only": True,
        },
        "total_pnl": {
            "native": native_pnl,
            "compat": compat_pnl,
            "tolerance": pnl_tol,
            "ok": pnl_ok,
            # Informational: does NOT affect gate status.
            # native real fills vs compat fixed slippage -- different by design.
            "informational_only": True,
        },
    }
    # Structural gate: fee and PnL values compare different execution models
    # and remain diagnostic only. Semantic fidelity is trade count + win rate.
    structural_passed = trade_count_ok and win_rate_ok
    return {"status": "pass" if structural_passed else "warning", "checks": checks}


def _compat_baseline_env(source: dict[str, str] | None = None) -> dict[str, str]:
    """Isolate the compat parity subprocess from the Fresh checkpoint writer."""
    env = dict(os.environ if source is None else source)
    env.pop("RTB_FRESH_ARTIFACT_DIR", None)
    env.pop("RTB_FRESH_GENERATION_ID", None)
    env.pop("RTB_FRESH_STARTED_AT_NS", None)
    return env


def _parity_baseline_timeout(args: argparse.Namespace) -> float:
    """Budget the full inclusive UTC replay window, including preroll."""
    days = (datetime.strptime(args.date_to, "%Y-%m-%d").date() - datetime.strptime(args.date_from, "%Y-%m-%d").date()).days + 1
    timeout = max(3600, days * 600)
    override = os.environ.get("RTB_PARITY_BASELINE_TIMEOUT_S")
    if override is not None:
        try:
            value = float(override)
            if not math.isfinite(value) or value <= 0:
                raise ValueError
            timeout = value
        except ValueError:
            logger.warning("Invalid RTB_PARITY_BASELINE_TIMEOUT_S; using calculated timeout")
    logger.info("Compat parity baseline timeout: %s seconds (%s UTC replay days)", timeout, days)
    return timeout


def _parity_output_tail(output: bytes | str | None) -> str:
    if isinstance(output, bytes):
        output = output.decode("utf-8", errors="replace")
    return (output or "")[-1000:]


def _run_compat_baseline_for_parity(args: argparse.Namespace) -> dict:
    """Run the same CLI in compat mode and return its metrics.json."""
    with tempfile.TemporaryDirectory(prefix="rtb_nautilus_parity_") as tmp_dir:
        cmd = [
            sys.executable,
            os.path.abspath(__file__),
            "--strategy", args.strategy,
            "--from", args.date_from,
            "--to", args.date_to,
            "--mode", args.mode,
            "--capital", str(args.capital),
            "--leverage", str(args.leverage),
            "--slippage-pct", str(args.slippage_pct),
            "--fees-pct", str(args.fees_pct),
            "--symbol", args.symbol,
            "--data-dir", args.data_dir,
            "--strategies-dir", args.strategies_dir,
            "--output", tmp_dir,
            "--execution-mode", "compat_fixed_slippage",
        ]
        if args.signal_start is not None:
            cmd.extend(["--signal-start", args.signal_start])
        if args.max_ticks and args.max_ticks > 0:
            cmd.extend(["--max-ticks", str(args.max_ticks)])
        if args.use_catalog:
            cmd.append("--use-catalog")
            cmd.extend(["--catalog-dir", args.catalog_dir])
        timeout = _parity_baseline_timeout(args)
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout,
                env=_compat_baseline_env(),
            )
        except subprocess.TimeoutExpired as exc:
            # subprocess.run kills and waits for the direct child before raising.
            return {
                "_parity_baseline_error": "timeout",
                "timeout_s": timeout,
                "stdout_tail": _parity_output_tail(exc.stdout),
                "stderr_tail": _parity_output_tail(exc.stderr),
            }
        if result.returncode != 0:
            return {
                "_parity_baseline_error": result.returncode,
                "stdout_tail": result.stdout[-1000:],
                "stderr_tail": result.stderr[-1000:],
            }
        metrics_path = os.path.join(tmp_dir, "metrics.json")
        with open(metrics_path, encoding="utf-8") as f:
            return json.load(f)


def _synthetic_close_aggressor_side(open_trade: dict, aggressor_side_enum):
    """Choose aggressor side for the bounded-smoke synthetic close tick.

    The synthetic tick exists only to let Nautilus match an already-submitted
    market close in short bounded smoke runs. Use the close direction instead of
    hardcoding BUYER so LONG and SHORT smoke closes are directionally coherent.
    """
    side = str(open_trade.get("entry_side") or open_trade.get("direction") or "").upper()
    is_long = side in {"1", "BUY", "LONG"} or side.endswith(".BUY") or "BUY" in side
    is_short = side in {"2", "SELL", "SHORT"} or side.endswith(".SELL") or "SELL" in side
    if is_long:
        return aggressor_side_enum.SELLER
    if is_short:
        return aggressor_side_enum.BUYER
    return aggressor_side_enum.BUYER


def _finish_replay(engine, strat, instrument, last_tick_price, last_tick_ts_ns, *, maker_enabled, latency_args):
    """Stop maker replay on the real tape; retain the historical MARKET smoke close."""
    # The stop-time lifecycle cancels and reconciles maker orders without
    # exposing resting orders to a fabricated trade.
    # Native experimental: if a smoke run ends with an open native position,
    # request a reduce-only close and feed one final tick so Nautilus can match it.
    # This keeps bounded smoke outputs useful without changing compat behavior.
    open_native_trade = getattr(strat, "_native_open_trade", None)
    if not maker_enabled and strat._sim is None and open_native_trade is not None:
        from nautilus_trader.model.data import TradeTick
        from nautilus_trader.model.enums import AggressorSide
        from nautilus_trader.model.identifiers import TradeId

        if last_tick_price is not None and last_tick_ts_ns is not None:
            strat._mark_native_replay_eod_close()
            strat.close_all_positions(instrument.id)
            close_ts_ns = last_tick_ts_ns + 1_000_000
            close_aggressor = _synthetic_close_aggressor_side(open_native_trade, AggressorSide)
            engine.add_data([
                TradeTick(
                    instrument_id=instrument.id,
                    price=instrument.make_price(last_tick_price),
                    size=instrument.make_qty(0.01),
                    aggressor_side=close_aggressor,
                    trade_id=TradeId(f"NATIVE-CLOSE-{close_ts_ns}"),
                    ts_event=close_ts_ns,
                    ts_init=close_ts_ns,
                )
            ], sort=False)
            engine.sort_data()
            engine.run(streaming=True)
            engine.clear_data()

    if maker_enabled:
        from backend_nautilus.backtest.latency import latency_nanos_from_ms
        from backend_nautilus.signals.execution_config import MAX_CLOCK_NS

        latency = latency_nanos_from_ms(
            base_ms=latency_args.latency_ms, insert_ms=latency_args.insert_latency_ms,
            cancel_ms=latency_args.cancel_latency_ms,
        )
        if latency is not None and engine.kernel.trader.is_running:
            # Run the existing stop hook at tape time so the EOF close retains
            # its unscored ledger semantics. Nautilus 1.231.0 settles venues in
            # an empty streaming batch. Stop market-data timers first so the
            # extra settlement interval cannot publish bars or run strategies.
            delay_ns = latency["base_latency_nanos"] + max(
                latency["insert_latency_nanos"], latency["cancel_latency_nanos"],
            )
            settle_ns = engine.kernel.clock.timestamp_ns() + delay_ns
            if settle_ns > MAX_CLOCK_NS:
                raise RuntimeError("Maker EOF latency exceeds the simulation clock range")
            engine.kernel.trader.stop()
            engine.kernel.data_engine.stop()
            engine.run(start=settle_ns, end=settle_ns, streaming=True)

    # Finalize the Nautilus engine exactly once after all streaming batches.
    engine.end()


def _resolve_actor_plan_metadata(
    strategies_dir: str,
    strategy_name: str,
    *,
    dependency_plan_active: bool = False,
    validation_status: str | None = None,
    is_promotable: bool | None = None,
) -> dict:
    """Return auditable actor-plan metadata without changing execution behavior.

    ``runtime_plan`` reflects WHAT ACTUALLY EXECUTED, driven by the caller's
    ``dependency_plan_active`` flag (the same boolean that gates the engine's
    actor_plan), so the audit metadata can never disagree with execution:
      - ``"dependency"``        — reduced/dependency actor plan ran (VALIDATED + non-COMPAT).
      - ``"full_canonical"``    — full 19-actor plan ran (WARNING fallback or COMPAT).
      - ``"vah_minimal_experimental"`` — experimental env gate (not parity-approved).

    ``advisory_plan`` always reports what plan_for_strategies would propose
    (including unsupported/unmapped indicators) for auditability.
    """
    from backend_nautilus.backtest.actor_planner import full_actor_plan
    from backend_nautilus.signals.planning import plan_with_indicator_operands
    from backend_nautilus.backtest.engine_runner import (
        _experimental_minimal_plan_enabled,
        _is_vah_minimal_candidate,
    )
    from backend_nautilus.signals.strategy_loader import load_strategies

    loaded = load_strategies(strategies_dir, strategy_name=strategy_name)
    condition_indicators = {
        cond.indicator
        for strat in loaded.values()
        for group in (
            strat.required_conditions,
            strat.exit_conditions,
            (strat.optional_conditions.conditions if strat.optional_conditions else []),
        )
        for cond in group
    }

    minimal_candidate = _is_vah_minimal_candidate(condition_indicators)
    minimal_enabled = _experimental_minimal_plan_enabled()
    is_experimental = minimal_enabled and minimal_candidate

    advisory_dep_plan = plan_with_indicator_operands(list(loaded.values()), mode="precise", include_context=True)
    advisory_unsupported = advisory_dep_plan.unsupported
    advisory_unsupported_indicators = [ref.key for ref in advisory_unsupported]

    warning = None
    runtime_plan = "full_canonical"
    if is_experimental:
        runtime_plan = "vah_minimal_experimental"
        warning = (
            "EXPERIMENTAL actor plan active (RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN). "
            "Not parity-approved for final edge validation."
        )
    elif dependency_plan_active:
        runtime_plan = "dependency"
    elif advisory_unsupported:
        warning = (
            "ADVISORY UNSUPPORTED INDICATORS: The strategy references indicators "
            "that have no Nautilus actor mapping (e.g. liq_*). The VALIDATED guard "
            "kept execution on the FULL canonical actor plan (the reduced/dependency "
            "plan runs only for VALIDATED strategies) — this is a dependency-plan "
            "advisory gap, not a runtime error. Dependency-plan promotion stays "
            "blocked for this strategy until all its indicators are mapped."
        )

    # The executed plan reference reflects what actually ran (reduced vs full).
    executed_plan_meta = (
        advisory_dep_plan.to_metadata()
        if runtime_plan == "dependency"
        else full_actor_plan().to_metadata()
    )

    return {
        "runtime_plan": runtime_plan,
        "plan_source": "actor_planner.full_actor_plan",
        "validation_status": validation_status,
        "is_promotable": is_promotable,
        "dependency_plan_active": dependency_plan_active,
        "is_experimental": is_experimental,
        "experimental_env_enabled": minimal_enabled,
        "experimental_candidate": minimal_candidate,
        "warning": warning,
        "plan": executed_plan_meta,
        "advisory_plan": advisory_dep_plan.to_metadata(),
        "advisory_unsupported_count": len(advisory_unsupported),
        "advisory_unsupported_indicators": advisory_unsupported_indicators,
    }


def _abort_if_cache_depth_conflict(plan: Any, use_nautilus_cache: bool) -> None:
    """Fail-closed guard (PR1, B5): the Cribado (cache) evaluator
    (`nautilus_cache_evaluator.py`) has NO depth data feed — it builds an
    isolated `RegistryBridge` with `depth_active` always False by design (the
    5m indicator cache snapshots carry no `BucketedDepthSnapshot` data). If a
    strategy's plan pulled in a SCREENING-tier depth actor
    (`DepthSnapshotActor`/`WallActor`/`StackingActor`/`ExhaustionActor` — see
    `ActorPlan.depth_actor_trust_tiers`) AND `--use-nautilus-cache` was requested,
    silently running would either (a) leave `dom_*`/wall/stacking/exhaustion
    registry keys `None` for the whole run (pre-PR1 behavior) or (b), after
    A1's depth-aware bridge activation elsewhere, raise
    `BacktestInvalidStrategyError` deep inside the evaluator with no
    actionable context. Abort HERE, before any cache evaluation starts, with a
    clear, specific error. Never builds a depth cache — that is out of scope
    (design D2/D6; only a fresh Replay Nautilus is fidelity-correct for depth
    today).

    Checked independently of `dependency_plan_active`/planner mode: the plan's
    `depth_actor_trust_tiers` reflects what the STRATEGY needs, not which actor
    set a given run mode happens to construct — a COMPAT-mode run of a
    depth-referencing strategy still needs this guard.

    Uses `depth_actor_trust_tiers` (depth-only subset), NOT the general
    `actor_trust_tiers` — a changepoint-only plan is SCREENING-tier (never
    self-promotable, see `is_promotable`) but needs no depth feed at all, so
    it must never trip this guard (Round-2 Judgment-Day regression fix).
    """
    if not use_nautilus_cache:
        return
    if not plan.depth_actor_trust_tiers:
        return
    depth_actors = sorted(plan.depth_actor_trust_tiers)
    print(
        "\nError: --use-nautilus-cache does not support depth-dependent strategies.\n"
        f"  Depth actor(s) required by this strategy's plan: {', '.join(depth_actors)}\n"
        "  The Cribado (cache) evaluator has no depth data feed (no depth cache\n"
        "  exists yet — design gap, not a bug). Options:\n"
        "    1. Drop --use-nautilus-cache and run a fresh Replay Nautilus instead.\n"
        "    2. Remove depth-dependent conditions from the strategy for screening.\n"
    )
    sys.exit(1)


def _abort_if_catalog_depth_conflict(
    use_catalog: bool, depth_active: bool, raw_l2_active: bool
) -> None:
    """Fail-closed guard (JD round2 fix W5): `--use-catalog`'s day-loop is NOT
    routed through `_run_day_chunked_by_subwindow()` — it still feeds a WHOLE
    DAY of ticks/bars/depth/raw-L2 via one `engine.add_data()` call followed by
    a single `engine.sort_data()` + `engine.run(streaming=True)` +
    `engine.clear_data()` cycle (see the `if use_catalog:` branch above). For a
    raw-L2/LayeringActor plan this reproduces the SAME empirically-measured
    ~28GB/day engine-side accumulation the non-catalog loop's sub-window
    chunking closes (JD round1 dayloop fix — see
    `test_raw_l2_day_scale_load.py::TestListPathEngineFeedRAMBound`); for a
    bucketed-depth plan the depth stream itself is cheap (5min-grain, ~288
    rows/day) but the engine's own per-day accumulation is still unbounded for
    the SAME reason `_run_day_chunked_by_subwindow`'s docstring documents.

    Rather than silently leaving that OOM open on this less-common/
    experimental lane (no raw-L2/layering testing goes through
    `--use-catalog` — JD round1 dayloop fix's own scope note), abort loudly
    with a clear operator error pointing at the default (non-catalog) path,
    which IS chunked. See engram topic
    "sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round2-backtest".
    """
    if not use_catalog:
        return
    if not (depth_active or raw_l2_active):
        return
    print(
        "\nError: --use-catalog does not support depth/raw-L2-dependent strategies.\n"
        "  The --use-catalog day-loop still feeds a WHOLE DAY of ticks/bars/depth/\n"
        "  raw-L2 data before a single run()/clear_data() cycle — for a\n"
        "  ~1000-level/side book this reproduces the same multi-GB/day\n"
        "  engine-side accumulation the default (non-catalog) day-loop's\n"
        "  sub-window chunking closes (_run_day_chunked_by_subwindow). This is\n"
        "  not yet ported to the catalog lane.\n"
        "  Options:\n"
        "    1. Drop --use-catalog and run the default (non-catalog) day-loop,\n"
        "       which chunks depth/raw-L2 feeds into <=20min sub-windows\n"
        "       automatically.\n"
        "    2. Remove depth/raw-L2-dependent conditions from the strategy.\n"
    )
    sys.exit(1)


def _abort_if_compat_drops_depth(plan: Any, dependency_plan_active: bool) -> None:
    """Fail-fast guard (PR4, B4): COMPAT mode (or a non-VALIDATED plan) must
    never silently drop depth actors.

    `dependency_plan_active` drives `actor_plan=plan if dependency_plan_active
    else None`. When `actor_plan=None`, `engine_runner.py::_build_actors()`
    constructs the FULL canonical actor set — but depth actors
    (`DepthSnapshotActor`/`WallActor`/`StackingActor`/`ExhaustionActor`) are
    opt-in ONLY via an explicit `actor_plan` (never via the
    "actor_plan is None -> use all actors" fallback, by design — see
    engine_runner.py ~:1047-1080). So `--planner-mode compat` (or any run
    whose plan didn't reach `validation_status == "VALIDATED"`) on a
    depth-referencing strategy would silently build zero depth actors,
    leaving `dom_*`/wall/stacking/exhaustion registry keys `None` for the
    whole run with no signal at all — consistent with A1's depth-aware
    activation, that must be a hard, loud failure instead.

    Checked independently of the cache guard (`_abort_if_cache_depth_conflict`)
    — this fires for ANY run (cache or fresh Replay Nautilus) where the
    dependency plan isn't the one actually driving actor construction.

    Uses `depth_actor_trust_tiers` (depth-only subset), NOT the general
    `actor_trust_tiers` — a changepoint-only plan needs no depth actor at all
    (only `DeltaActor`), so it must never trip this guard even though it is
    SCREENING-tier for promotion-honesty purposes (Round-2 regression fix).
    """
    if dependency_plan_active:
        return
    if not plan.depth_actor_trust_tiers:
        return
    depth_actors = sorted(plan.depth_actor_trust_tiers)
    print(
        "\nError: this strategy requires depth actor(s), but the run would\n"
        "not build them — depth actors are opt-in ONLY via the dependency\n"
        "actor plan, which is inactive here (--planner-mode compat, or the\n"
        "plan's validation_status is not VALIDATED).\n"
        f"  Depth actor(s) required by this strategy's plan: {', '.join(depth_actors)}\n"
        "  Options:\n"
        "    1. Drop --planner-mode compat (use the default 'warn' mode) so the\n"
        "       dependency plan — and its depth actors — is used when VALIDATED.\n"
        "    2. Remove depth-dependent conditions from the strategy.\n"
    )
    sys.exit(1)


def _abort_if_intrabar_evaluation_unsupported(
    strategies,
    *,
    legacy_bar_exits: bool,
    use_nautilus_cache: bool = False,
    execution_mode: str = "nautilus_trade_fill",
) -> None:
    """Fail-closed S6/S38 scope limits for intrabar (interval/on_change) evaluation before the run starts."""
    for strategy in strategies:
        ev = getattr(strategy, "evaluation", None)
        mode = getattr(ev, "mode", "bar_close")
        if mode not in ("interval", "on_change"):
            continue
        name = getattr(strategy, "name", "?")
        from backend_nautilus.signals.strategy_validator import (
            validate_intrabar_comparison_support,
        )

        try:
            validate_intrabar_comparison_support(strategy)
        except ValueError as exc:
            print(f"\nError: {exc}", file=sys.stderr)
            sys.exit(2)
        execution = getattr(strategy, "execution", None)
        if getattr(execution, "uses_limit_tif_entry", False):
            entry_order = getattr(execution, "entry_order", "?")
            if use_nautilus_cache:
                print(
                    "\nError: --use-nautilus-cache (Cribado) does not support "
                    f"execution.entry_order={entry_order} for strategy '{name}' "
                    f"(evaluation.mode={mode}).\n"
                    "  Run a fresh Replay Nautilus without --use-nautilus-cache "
                    "or use entry_order=market.",
                    file=sys.stderr,
                )
                sys.exit(2)
            if execution_mode != "nautilus_trade_fill":
                print(
                    "\nError: execution.entry_order="
                    f"{entry_order} does not support execution mode "
                    f"'{execution_mode}' for strategy '{name}' "
                    f"(evaluation.mode={mode}).\n"
                    "  Use --execution-mode nautilus_trade_fill; compat_fixed_slippage "
                    "and nautilus_l2_fill are rejected.",
                    file=sys.stderr,
                )
                sys.exit(2)
        if use_nautilus_cache:
            if mode == "interval":
                print(
                    "\nError: --use-nautilus-cache does not support interval evaluation "
                    f"(strategy '{name}', evaluation.mode=interval).\n"
                    "  Cribado evaluates 5m snapshots only at bar close; run a fresh "
                    "Replay Nautilus (without --use-nautilus-cache) or use "
                    "evaluation.mode=bar_close.",
                    file=sys.stderr,
                )
            else:
                print(
                    "\nError: --use-nautilus-cache does not support on_change evaluation "
                    f"(strategy '{name}', evaluation.mode=on_change).\n"
                    "  Cribado evaluates 5m snapshots only at bar close; run a fresh "
                    "Replay Nautilus (without --use-nautilus-cache) or use "
                    "evaluation.mode=bar_close.",
                    file=sys.stderr,
                )
            sys.exit(2)
        if execution_mode != "nautilus_trade_fill":
            if mode == "interval":
                print(
                    "\nError: interval evaluation does not support execution mode "
                    f"'{execution_mode}' for strategy '{name}' "
                    "(evaluation.mode=interval).\n"
                    "  Only --execution-mode nautilus_trade_fill supports interval "
                    "evaluation; compat_fixed_slippage and nautilus_l2_fill are rejected.",
                    file=sys.stderr,
                )
            else:
                print(
                    "\nError: on_change evaluation does not support execution mode "
                    f"'{execution_mode}' for strategy '{name}' "
                    "(evaluation.mode=on_change).\n"
                    "  Only --execution-mode nautilus_trade_fill supports on_change "
                    "evaluation; compat_fixed_slippage and nautilus_l2_fill are rejected.",
                    file=sys.stderr,
                )
            sys.exit(2)
        if legacy_bar_exits:
            if mode == "interval":
                print(
                    "\nError: interval evaluation requires native bracket exits; "
                    f"--legacy-bar-exits is not supported for strategy '{name}'.\n"
                    "  Remove --legacy-bar-exits (or use evaluation.mode=bar_close).",
                    file=sys.stderr,
                )
            else:
                print(
                    "\nError: on_change evaluation requires native bracket exits; "
                    f"--legacy-bar-exits is not supported for strategy '{name}'.\n"
                    "  Remove --legacy-bar-exits (or use evaluation.mode=bar_close).",
                    file=sys.stderr,
                )
            sys.exit(2)
        execution = getattr(strategy, "execution", None)
        if getattr(execution, "uses_maker_execution", False):
            features = []
            if getattr(execution, "entry_order", None) == "limit":
                features.append("execution.entry_order=limit")
            if getattr(execution, "tp_order", None) == "limit_post_only":
                features.append("execution.tp_order=limit_post_only")
            if mode == "interval":
                print(
                    "\nError: interval evaluation does not support maker execution "
                    f"for strategy '{name}' ({', '.join(features)}).\n"
                    "  Use MARKET entry execution (execution.entry_order=market) with "
                    "evaluation.mode=interval.",
                    file=sys.stderr,
                )
            else:
                print(
                    "\nError: on_change evaluation does not support maker execution "
                    f"for strategy '{name}' ({', '.join(features)}).\n"
                    "  Use MARKET entry execution (execution.entry_order=market) with "
                    "evaluation.mode=on_change.",
                    file=sys.stderr,
                )
            sys.exit(2)


def _strategy_uses_limit_tif(strategy) -> bool:
    if strategy is None:
        return False
    cached = getattr(strategy, "_limit_tif_feed_enabled", None)
    if cached is not None:
        return bool(cached)
    strategies = getattr(strategy, "_strategies", {}) or {}
    if not strategies:
        cfg = getattr(strategy, "_config", None)
        preloaded = getattr(cfg, "preloaded_strategies", None) if cfg is not None else None
        if preloaded:
            strategies = preloaded
        elif (
            cfg is not None
            and getattr(cfg, "strategies_dir", None)
            and getattr(cfg, "strategy_name", None)
        ):
            try:
                from backend_nautilus.signals.strategy_loader import load_strategies

                strategies = load_strategies(
                    str(cfg.strategies_dir), strategy_name=cfg.strategy_name,
                )
            except Exception:
                strategies = {}
    enabled = bool(
        getattr(getattr(strategy, "execution", None), "uses_limit_tif_entry", False)
    ) or any(
        getattr(getattr(item, "execution", None), "uses_limit_tif_entry", False)
        for item in strategies.values()
    )
    try:
        strategy._limit_tif_feed_enabled = enabled
    except Exception:
        pass
    return enabled


def _quotes_for_replay(ticks, instrument, *, enlarge_quote_size: bool):
    """Paired synthetic quotes; enlarge only for FOK/IOC runs (unhashed code)."""
    from backend_nautilus.data.catalog_helpers import quotes_from_trade_ticks

    quotes = quotes_from_trade_ticks(ticks, instrument)
    if not enlarge_quote_size:
        return quotes
    from nautilus_trader.model.data import QuoteTick

    full_size = getattr(instrument, "max_quantity", None)
    if full_size is None:
        return quotes
    full_float = float(full_size)
    enlarged = []
    for quote in quotes:
        bid_size = quote.bid_size if float(quote.bid_size) >= full_float else full_size
        ask_size = quote.ask_size if float(quote.ask_size) >= full_float else full_size
        enlarged.append(
            QuoteTick(
                instrument_id=quote.instrument_id,
                bid_price=quote.bid_price,
                ask_price=quote.ask_price,
                bid_size=bid_size,
                ask_size=ask_size,
                ts_event=quote.ts_event,
                ts_init=quote.ts_init,
            )
        )
    return enlarged


def _add_replay_trade_batch(engine, instrument, ticks, *, feed_bracket_quotes,
                            maker_strategy=None, intrabar_strategy=None):
    """Add the trades (and optional quotes) to an empty replay batch."""
    from backend_nautilus.signals.execution_config import MakerExecutionUnsupportedError
    from backend_nautilus.signals.models import IntrabarEvaluationUnsupportedError

    enlarge_quote_size = (
        _strategy_uses_limit_tif(maker_strategy)
        or _strategy_uses_limit_tif(intrabar_strategy)
    )
    if maker_strategy is None and intrabar_strategy is None:
        engine.add_data(ticks, sort=False)
        if feed_bracket_quotes:
            engine.add_data(
                _quotes_for_replay(
                    ticks, instrument, enlarge_quote_size=enlarge_quote_size,
                ),
                sort=False,
            )
        return

    if maker_strategy is not None and not feed_bracket_quotes:
        raise MakerExecutionUnsupportedError("Maker execution requires the synthetic Replay quote feed.")
    if maker_strategy is None and intrabar_strategy is not None and not feed_bracket_quotes:
        raise IntrabarEvaluationUnsupportedError(
            "Intrabar evaluation requires the paired Replay quote feed."
        )
    # Quote-only matching for maker: otherwise a trade can match on the prior
    # quote before its own quote arrives. Intrabar evaluation uses the same
    # [quote, trade] order so the venue never holds a quote older than the last
    # processed trade (S33). Alternate pairs so equal-ms trades cannot reorder
    # book updates. Trades still drive signals and the LAST price.
    quotes = _quotes_for_replay(
        ticks, instrument, enlarge_quote_size=enlarge_quote_size,
    )
    batch = [event for pair in zip(quotes, ticks, strict=True) for event in pair]
    engine.add_data(batch, sort=False)
    # Confirm the engine accepted the paired feed, not just a config flag.
    if maker_strategy is not None:
        if engine.data != batch:
            raise MakerExecutionUnsupportedError(
                "Maker execution requires the synthetic Replay quote feed."
            )
        maker_strategy._maker_replay_quotes_loaded = True
    else:
        if len(engine.data) < len(batch) or engine.data[-len(batch):] != batch:
            raise IntrabarEvaluationUnsupportedError(
                "Intrabar evaluation requires the paired Replay quote feed."
            )
        intrabar_strategy._intrabar_replay_quotes_loaded = True


def _resolve_limit_fill_rule(args, strategies) -> str | None:
    if not any(strategy.execution.uses_maker_execution for strategy in strategies):
        return None

    # NautilusTrader 1.231.0 inserts into a heap but drains with pop(0);
    # asymmetric cancels can block a replacement stop behind a future command.
    if args.insert_latency_ms != args.cancel_latency_ms:
        print(
            "Error: maker execution requires equal --insert-latency-ms and --cancel-latency-ms.",
            file=sys.stderr,
        )
        sys.exit(2)

    rule = args.limit_fill_rule or "cross"
    probability = 0.0 if rule == "cross" else 1.0
    if args.prob_fill_on_limit is not None and args.prob_fill_on_limit != probability:
        print(
            f"Error: --limit-fill-rule {rule} requires "
            f"--prob-fill-on-limit {probability:g} or leaving it unset.",
            file=sys.stderr,
        )
        sys.exit(2)
    return rule


def _effective_limit_probability(args, limit_fill_rule: str | None) -> float | None:
    return 0.0 if limit_fill_rule == "cross" else args.prob_fill_on_limit


def _build_replay_venue_kwargs(args, limit_fill_rule: str | None) -> dict:
    """Assemble fresh replay venue options without changing market-only defaults."""
    from nautilus_trader.model.currencies import USDT
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.identifiers import Venue
    from nautilus_trader.model.objects import Money

    from backend_nautilus.backtest.fill_model import fill_model_kwargs_from_probs
    from backend_nautilus.backtest.latency import latency_nanos_from_ms

    # Opt-in network latency on the REPLAY venue only (never the Cribado cache
    # venues). Default 0.0 → latency_nanos is None → no LatencyModel attached →
    # identical to the zero-latency baseline, so golden/determinism tests are
    # untouched. See backend_nautilus/backtest/latency.py.
    latency_nanos = latency_nanos_from_ms(
        base_ms=args.latency_ms,
        insert_ms=args.insert_latency_ms,
        cancel_ms=args.cancel_latency_ms,
    )
    venue_kwargs: dict = dict(
        venue=Venue("BINANCE"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        base_currency=USDT,
        starting_balances=[Money(args.capital, USDT)],
        default_leverage=Decimal(str(args.leverage)),
        # FIDELITY (backtest ↔ paper): match the paper Sandbox venue exactly.
        # The paper SandboxExecutionClientConfig sets bar_execution=False,
        # trade_execution=True (scripts/run_live_nautilus.py) so MARKET entries
        # fill against real TRADE ticks. Without these, the backtest replay venue
        # inherits Nautilus's default (bar_execution=True) and can fill a MARKET
        # entry against the just-closed BAR (≈ the signal price) — an optimistic
        # look-ahead divergence vs paper/real. The backtest feeds TradeTicks to
        # the exchange (engine.add_data(ticks)), so trade-based matching is
        # available. See the FIDELITY rule in CLAUDE.md.
        bar_execution=False,
        # Maker matching uses the paired quote, not the TradeTick's L1
        # aggressor-side update. MARKET-only runs retain their original venue.
        trade_execution=limit_fill_rule is None,
    )
    if latency_nanos is not None:
        from nautilus_trader.backtest.models import LatencyModel

        venue_kwargs["latency_model"] = LatencyModel(**latency_nanos)
        if args.verbose:
            print(
                f"[latency] base={args.latency_ms}ms insert={args.insert_latency_ms}ms "
                f"cancel={args.cancel_latency_ms}ms applied to replay venue"
            )
    if limit_fill_rule is not None:
        # Both maker rules consume the quote once. Without consumption a
        # protection update can rematch the entry on the same thin quote.
        # Acknowledge MARKET orders so they can drain at an exhausted L1 level.
        venue_kwargs.update(liquidity_consumption=True, use_market_order_acks=True)
    if limit_fill_rule == "cross":
        venue_kwargs["queue_position"] = True

    # Compat fills via TradeSimulator and ignores the venue FillModel.
    _fill_model_kwargs = (
        fill_model_kwargs_from_probs(
            _effective_limit_probability(args, limit_fill_rule),
            args.prob_slippage,
            args.fill_model_seed,
        )
        if args.execution_mode == "nautilus_trade_fill"
        else None
    )
    if _fill_model_kwargs is not None:
        from nautilus_trader.backtest.models import FillModel

        venue_kwargs["fill_model"] = FillModel(**_fill_model_kwargs)
        if args.verbose:
            print(
                f"[fill_model] prob_fill_on_limit={_fill_model_kwargs['prob_fill_on_limit']} "
                f"prob_slippage={_fill_model_kwargs['prob_slippage']} "
                f"seed={_fill_model_kwargs['random_seed']} applied to replay venue"
            )
    return venue_kwargs


# ── Main ───────────────────────────────────────────────────────────────────────

def _depth_provider_description(provenance: dict[str, str]) -> str:
    if provenance["provider"] == "cryptohftdata":
        return "CryptoHFTData is research/backtest only; fidelity not certified; not promotion evidence."
    return "live (native)"


def _describe_depth_profile(metadata: dict) -> str:
    if metadata["depth_profile"] == "full":
        return "Depth profile: full (all levels)"
    return (
        f"Depth profile: live-like ({metadata['depth_levels']} levels per side) "
        f"· {metadata['depth_profile_label']}"
    )


def main() -> None:
    # Force UTF-8 stdout/stderr so summary glyphs (e.g. the warning sign in the
    # non-VALIDATED validation line) don't crash the run on cp1252 consoles (Windows).
    # Does not affect compared output: metrics/trades are written to UTF-8 JSON files.
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    args = parse_args()
    with ExitStack() as replay_scope:
        _run(args, replay_scope)


def _run(args: argparse.Namespace, replay_scope: ExitStack) -> None:
    from backend.recorder.depth_l2_providers import depth_profile_metadata

    depth_metadata = depth_profile_metadata(
        args.depth_profile if getattr(args, "depth_profile_explicit", False) else None,
        getattr(args, "depth_levels", None),
    )
    live_like = depth_metadata.get("depth_profile") == "live-like"
    provider_label = getattr(args, "depth_provider", None)
    if provider_label is not None and getattr(args, "output", None):
        _check_replay_output(args.output)
    show_progress = args.verbose or args.progress

    # Productive L2 has its own authority-bound source contract.  It must not
    # touch legacy strategy/date/data discovery or legacy output projection.
    if args.execution_mode == "nautilus_l2_fill":
        from backend_nautilus.signals.models import IntrabarEvaluationUnsupportedError

        try:
            result = _run_l2_cli(args)
        except IntrabarEvaluationUnsupportedError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(2)
        except (RuntimeError, ValueError) as exc:
            print(f"Error: {exc}")
            sys.exit(1)
        output = getattr(args, "output", None)
        if output:
            artifact_hash = _persist_l2_metrics(Path(output) / "metrics.json", result.normalized_bytes)
            print(json.dumps({"metrics_sha256": artifact_hash, "l2_experimental_audit": json.loads(result.normalized_bytes)}, sort_keys=True, separators=(",", ":")))
        else:  # Compatibility for programmatic test seams; parsed CLI arguments always set --output.
            print(result.normalized_bytes.decode("utf-8"))
        return

    # ── Info mode ─────────────────────────────────────────────────────────────
    if args.info:
        _show_info(args.data_dir, args.symbol)
        sys.exit(0)

    missing_required = [
        name for name, value in (
            ("--strategy", args.strategy),
            ("--from", args.date_from),
            ("--to", args.date_to),
        )
        if not value
    ]
    if missing_required:
        print(
            "Error: missing required argument(s): "
            + ", ".join(missing_required)
            + ". Use --info without strategy/date args to inspect available data."
        )
        sys.exit(2)

    # A8: --capital must be strictly positive. A zero/negative capital would cause a
    # ZeroDivisionError deep in metrics (total_pnl_pct, per-trade returns) and makes
    # every pct-based metric meaningless. Fail loud and early with a clear message.
    if args.capital is None or args.capital <= 0:
        print(
            f"Error: --capital must be > 0 (got {args.capital}). "
            "Initial capital is the denominator for pct returns and sizing."
        )
        sys.exit(2)

    # R3-004: --slippage-pct must never be negative -- a negative execution
    # cost is meaningless and would silently INFLATE PnL (a negative
    # haircut) with no warning. Fail loud, same pattern as --capital above.
    try:
        _validate_slippage_pct(args.slippage_pct)
    except ValueError as exc:
        print(f"Error: {exc}")
        sys.exit(2)

    # ── Logging ───────────────────────────────────────────────────────────────
    log_level = logging.DEBUG if args.verbose else logging.WARNING
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    # ── Validate strategy ─────────────────────────────────────────────────────
    _strategy_yaml_path = _find_strategy_file(args.strategies_dir, args.strategy)  # exits if not found

    # TOCTOU fix (judgment-day round 1, GRUPO E -- WARNING): hash the YAML
    # bytes HERE, immediately adjacent to strategy-load time (`load_strategies`
    # a few lines below opens this exact same resolved path), instead of
    # re-reading the file from disk hours later inside `_save_outputs` — AFTER
    # the (possibly long) replay already completed. Before this fix, an
    # edit-during-run-then-revert on the YAML would leave the artifact
    # carrying a hash for content the CLI never actually loaded, while the
    # results came from the ORIGINAL content -- and this stamp is exactly the
    # credential the CRIBADO/REPLAY/OOS/WFO campaign gates PASS on
    # (`assert_content_bound`, `campaign/gates/backtest_gates.py`). A
    # sub-millisecond residual gap remains between this hash and the actual
    # `open()` inside `load_strategies`/`_load_from_file`
    # (backend_nautilus/signals/strategy_loader.py) -- that shared loader is
    # used by other callers (live engine, Cribado batch loop) and is out of
    # scope to instrument for this CLI-only fix (hard rule: only
    # run_backtest_nautilus.py/run_wfo_nautilus.py may be touched, additive
    # only). Documented explicitly, not hidden.
    #
    # KNOWN FOLLOW-UP, not fixed (judgment-day round 2, judge A SUGGESTION):
    # `main()` below passes BOTH `strategy_yaml_sha256=_strategy_yaml_sha256_
    # at_load` AND `strategies_dir=args.strategies_dir` into `_save_outputs`.
    # `_save_outputs`'s own fallback (`if strategy_yaml_sha256 is None and
    # strategies_dir is not None: ...re-hash from strategies_dir`) only
    # triggers when the value computed HERE is `None` -- which happens if
    # this `_sha256_file()` call hits a TRANSIENT failure (e.g. a momentary
    # lock/permission blip) rather than a genuinely missing file. In that
    # case `_save_outputs` silently falls back to re-hashing the YAML from
    # `strategies_dir` at END-OF-RUN, reopening the exact multi-hour TOCTOU
    # window this fix was meant to close (a YAML edited-then-reverted DURING
    # the run would then stamp a hash for content the CLI never actually
    # loaded). Left as a follow-up: closing it fully would mean `_save_
    # outputs` distinguishing "hashed successfully as None-at-load-time-
    # caller-never-updated" from "hashing was attempted and transiently
    # failed" (e.g. a sentinel distinct from `None`), which is a
    # `_save_outputs` signature change out of scope for this fix round.
    _strategy_yaml_sha256_at_load = _sha256_file(_strategy_yaml_path)

    # ── Actor Planner Gate ────────────────────────────────────────────────────
    from backend_nautilus.backtest.actor_planner import (
        RAW_L2_ACTORS,
        _BUCKETED_DEPTH_ACTORS,
        PlannerMode,
    )
    from backend_nautilus.signals.planning import plan_with_indicator_operands
    from backend_nautilus.signals.strategy_loader import load_strategies
    from backend_nautilus.signals.strategy_validator import StrategyValidationError

    # SINGLE-RUN fail-closed: strict=True so a malformed/broken REQUESTED strategy
    # fails loud here instead of resolving to {} and running the backtest with 0
    # signals (indistinguishable from "no edge"). The Cribado BATCH evaluator
    # loads with the tolerant default (strict=False) and is unaffected — one bad
    # candidate must not abort a 100-1000 strategy screen.
    #
    # strict=True re-raises ValueError (generic build error: yaml syntax, etc.)
    # or StrategyValidationError (structural config error: bad operator, base_pct
    # <=0, ...). Present it as a clean, actionable message + exit(1), consistent
    # with the other CLI error paths (BLOCKED gate below), instead of dumping a
    # raw traceback.
    try:
        strategies_for_plan = load_strategies(
            args.strategies_dir, strategy_name=args.strategy, strict=True
        )
    except (ValueError, StrategyValidationError) as exc:
        print(f"\n{'='*60}")
        print("BACKTEST BLOCKED — invalid strategy")
        print(f"{'='*60}")
        print(f"  Strategy:  {args.strategy}")
        print(f"  Reason:    {exc}")
        print("\n  Fix the YAML (or pick a valid --strategy) and re-run.")
        print(f"{'='*60}\n")
        sys.exit(1)
    _abort_if_intrabar_evaluation_unsupported(
        strategies_for_plan.values(),
        legacy_bar_exits=bool(args.legacy_bar_exits),
        use_nautilus_cache=bool(args.use_nautilus_cache),
        execution_mode=args.execution_mode,
    )
    if not args.use_nautilus_cache and args.execution_mode != "nautilus_trade_fill":
        from backend_nautilus.signals.execution_config import (
            MakerExecutionUnsupportedError,
            require_replay_for_maker_execution,
        )

        try:
            require_replay_for_maker_execution(
                strategies_for_plan.values(),
                lane=args.execution_mode,
            )
        except MakerExecutionUnsupportedError:
            print(
                "Error: limit execution requires fresh Replay Nautilus "
                "(--execution-mode nautilus_trade_fill without --use-nautilus-cache).",
                file=sys.stderr,
            )
            sys.exit(2)

    maker_cache = args.use_nautilus_cache and any(
        strategy.execution.uses_maker_execution for strategy in strategies_for_plan.values()
    )
    limit_fill_rule = (
        None if args.use_nautilus_cache else _resolve_limit_fill_rule(args, strategies_for_plan.values())
    )
    planner_mode = PlannerMode(args.planner_mode)
    plan = plan_with_indicator_operands(
        strategies_for_plan.values(),
        mode=args.mode,
        planner_mode=planner_mode,
    )
    coverage = plan.coverage_summary()

    if plan.validation_status == "BLOCKED":
        unsupported_keys = [ref.key for ref in plan.unsupported]
        print(f"\n{'='*60}")
        print("BACKTEST BLOCKED — unsupported indicators detected")
        print(f"{'='*60}")
        print(f"  Planner mode:  {planner_mode.value}")
        print(f"  Unsupported:   {len(plan.unsupported)} indicator(s)")
        for key in unsupported_keys:
            print(f"    - {key}")
        print(f"\n  This strategy cannot run in Nautilus because required")
        print(f"  indicators have not been ported yet:")
        print(f"    • Módulo 3.2 (depth) — pulling/spoofing/layering/flipping: not ported to")
        print(f"      Nautilus (legacy-only, needs BookTracker + raw L2 book). dom_*/wall/")
        print(f"      stacking/exhaustion keys ARE supported (SCREENING-tier) — this")
        print(f"      strategy references a key outside that ported set.")
        print(f"    • liq_* indicators: requires LiquidationActor (not yet ported)")
        print(f"    • funding_* / net_*: forward-only data, not yet ported")
        print(f"\n  Options:")
        print(f"    1. Use --planner-mode warn to run but accept non-validable results")
        print(f"    2. Use --planner-mode compat to run with full canonical plan (advisory)")
        print(f"    3. Remove unsupported indicators from the YAML strategy")
        print(f"{'='*60}\n")
        sys.exit(1)

    if plan.unsupported and show_progress:
        print(f"\n[Nautilus] ⚠ Actor Plan Gate: {plan.validation_status}")
        print(f"  Coverage:  {coverage['coverage_pct']}% ({coverage['mapped']}/{coverage['total_required']} mapped)")
        for ref in plan.unsupported:
            print(f"  ⚠ Unsupported: {ref.key} (module={ref.module})")
        print(f"  Mode: {planner_mode.value} — results will be marked as {plan.validation_status}")
        print()

    # PR2/B1: promotion honesty — coverage VALIDATED does NOT imply promotable.
    # A plan built only from SCREENING-tier actors (bucketed-DOM depth) is
    # coverage-complete but must never be promoted to paper/real.
    if show_progress and not plan.is_promotable:
        print(
            f"[Nautilus] Promotable: NO — SCREENING-tier actor(s) in plan "
            f"({', '.join(plan.actor_trust_tiers) or 'coverage not VALIDATED'}). "
            f"Never promote this result to paper/real."
        )

    # ── Dependency-plan execution guard (formalizes the already-live default) ─────
    # The reduced/dependency actor plan executes ONLY when the planner is not in
    # COMPAT mode AND the strategy is fully supported (validation_status ==
    # "VALIDATED"). WARNING strategies (unmapped liq_*/depth indicators) and COMPAT
    # mode fall back to the FULL canonical plan — conservative + reversible
    # (--planner-mode compat). Parity is proven byte-exact for VALIDATED strategies
    # (criterion-4 nightly matrix). This single boolean drives BOTH the actor_plan
    # passed to the engine and the audit metadata, so they can never disagree.
    dependency_plan_active = (
        planner_mode != PlannerMode.COMPAT and plan.validation_status == "VALIDATED"
    )

    # Depth feed gate (PR1, Task 1.3/1.4; split Phase 3, raw-L2 depth feed
    # pilot): true only when the dependency plan is the one actually driving
    # actor construction (see `actor_plan=plan if dependency_plan_active
    # else None` below) AND that plan contains at least one BUCKETED depth
    # actor (DepthSnapshotActor/WallActor/StackingActor/ExhaustionActor).
    # Computed once here so both run loops (catalog + non-catalog) share the
    # identical predicate — feeding `feed_depth_for_day_if_active()` per
    # day, never re-derived per loop.
    #
    # `_BUCKETED_DEPTH_ACTORS` (= `DEPTH_ACTORS - RAW_L2_ACTORS`), NOT the
    # general `depth_actor_trust_tiers`/`DEPTH_ACTORS` — a layering-only
    # plan must never activate the BUCKETED feed (design "feed-routing
    # split"; mirrors the Round-2 changepoint-only regression fix pattern
    # one level down: general depth-tier membership is not the same
    # question as "does THIS feed need to fire").
    _depth_actor_active = dependency_plan_active and bool(
        set(plan.actors) & _BUCKETED_DEPTH_ACTORS
    )

    # Raw-L2 feed gate (Phase 3, Task 3.2): the sibling predicate for the new
    # per-price `RawL2Snapshot` feed — true only when the dependency plan is
    # active AND it contains a `RAW_L2_ACTORS` member (currently
    # `LayeringActor` only). Disjoint from `_depth_actor_active` by
    # construction (`RAW_L2_ACTORS` and `_BUCKETED_DEPTH_ACTORS` partition
    # `DEPTH_ACTORS`), so a layering-only plan feeds RawL2Snapshot and NEVER
    # the bucketed snapshot, and vice versa for a dom/wall/stacking/
    # exhaustion-only plan (HARD INVARIANT scenario (b)).
    _raw_l2_actor_active = dependency_plan_active and bool(
        set(plan.actors) & RAW_L2_ACTORS
    )

    _intrabar_evaluation_active = any(
        getattr(getattr(strategy, "evaluation", None), "mode", "bar_close")
        in ("interval", "on_change")
        for strategy in strategies_for_plan.values()
    )
    raw_l2_book_view_levels = None
    if _intrabar_evaluation_active and _raw_l2_actor_active:
        from backend_nautilus.indicators.depth.book_view import (
            DEFAULT_BOOK_VIEW_LEVELS,
            validate_book_view_levels,
        )

        raw_l2_book_view_levels = validate_book_view_levels(
            DEFAULT_BOOK_VIEW_LEVELS
            if args.depth_levels is None else args.depth_levels
        )
    elif args.depth_levels is not None and args.depth_profile != "live-like":
        print(
            "Error: --l2-depth-levels requires --l2-depth-profile live-like "
            "or an intrabar raw-L2 Replay",
            file=sys.stderr,
        )
        sys.exit(2)

    # Fail-closed --use-catalog/depth guard (JD round2 fix W5) — must run
    # BEFORE the catalog-vs-non-catalog branch below; the catalog lane is not
    # chunked, so it must never silently run a heavy depth/raw-L2 backtest.
    _abort_if_catalog_depth_conflict(
        args.use_catalog, _depth_actor_active, _raw_l2_actor_active
    )

    # Fail-fast COMPAT/non-VALIDATED depth-drop guard (PR4, B4) — must run
    # BEFORE any evaluation, cache or fresh Replay Nautilus alike.
    _abort_if_compat_drops_depth(plan, dependency_plan_active)

    # Fail-closed cache guard (PR1, B5) — must run BEFORE any cache evaluation.
    _abort_if_cache_depth_conflict(plan, args.use_nautilus_cache)

    raw_l2_data_dir = args.data_dir
    depth_provider = None
    if provider_label is not None:
        from backend.recorder.depth_l2_providers import resolve

        try:
            if not _raw_l2_actor_active or os.environ.get("RTB_FRESH_ARTIFACT_DIR"):
                raise ValueError("--depth-provider requires a standalone Replay with an active raw-L2 actor")
            root, depth_provider = resolve(provider_label)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(2)
        raw_l2_data_dir = str(root)
        if depth_provider["fidelity"] == "uncertified":
            print(f"WARNING: {_depth_provider_description(depth_provider)}", file=sys.stderr)
        if live_like:
            from backend.recorder.depth_l2_reconstructor import replay_depth_projection

            replay_scope.enter_context(replay_depth_projection(root, depth_metadata["depth_levels"]))
            print(f"WARNING: {_describe_depth_profile(depth_metadata)}; not promotion evidence.", file=sys.stderr)

    # ── Validate dates ─────────────────────────────────────────────────────────
    days = _date_range_ms(args.date_from, args.date_to)
    if not days:
        print(f"Error: date range [{args.date_from}, {args.date_to}] is empty.")
        sys.exit(1)

    # ── Check data availability ────────────────────────────────────────────────
    # Filename-only raw-feed preflight applies only to fresh replay: cache
    # screening cannot consume these raw auxiliary feeds.
    if not args.use_nautilus_cache:
        from backend_nautilus.backtest.data_coverage import historical_feed_coverage

        _historical_feed_coverage = historical_feed_coverage(
            args.data_dir, args.symbol, args.date_from, args.date_to
        )
        _liquidations_required = any(
            ref.key.startswith("liq_") for ref in plan.indicator_refs
        )
        _print_historical_feed_coverage_warning(
            _historical_feed_coverage,
            liquidations_required=_liquidations_required,
        )
        _coverage_validation = _coverage_validation_status(
            plan.validation_status,
            _historical_feed_coverage,
            liquidations_required=_liquidations_required,
        )

    _days_requested_total = len(days)  # FIX #2: snapshot before filtering
    missing = _check_data_available(args.data_dir, args.symbol, days)
    if missing:
        # Skip missing days but warn — don't abort (partial range might be intentional)
        print(
            f"Warning: {len(missing)} day(s) missing aggTrades: {missing[:5]}"
            + ("..." if len(missing) > 5 else "")
        )
        available_days = [(d, ms) for d, ms in days if d not in missing]
        if not available_days:
            print("Error: no aggTrades data available for the requested range.")
            print(f"Run: python scripts/run_backtest_nautilus.py --info")
            sys.exit(1)
        days = available_days
    # FIX #2: honest coverage tracking — record actual vs. requested range.
    _days_missing_list: list[str] = missing
    _days_covered_count: int = len(days)

    # ── Nautilus imports ───────────────────────────────────────────────────────
    try:
        from nautilus_trader.backtest.config import BacktestEngineConfig
        from nautilus_trader.backtest.engine import BacktestEngine
        from nautilus_trader.common.config import LoggingConfig
        from nautilus_trader.model.identifiers import InstrumentId, TraderId
        from nautilus_trader.test_kit.providers import TestInstrumentProvider
        from backend_nautilus.backtest.config import BacktestConfig
        from backend_nautilus.backtest.engine_runner import (
            build_raw_actors_and_strategy,
            feed_depth_for_day_if_active,
            feed_raw_l2_for_day_if_active,
        )
        from backend_nautilus.backtest.metrics import BacktestMetrics
        from backend_nautilus.registry.adapter import RegistryAdapter
    except ImportError as exc:
        print(f"Error: cannot import Nautilus dependencies: {exc}")
        print(
            "Make sure you are running with the Nautilus venv:\n"
            "  C:/Users/ramir/Desktop/RTB-Flow-v1.0/"
            ".venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py ..."
        )
        sys.exit(1)

    INSTRUMENT_ID = InstrumentId.from_str("BTCUSDT-PERP.BINANCE")
    DATA_DIR = Path(args.data_dir)

    # ── Resolve native_bracket_exits (ADR-0009 default flip) ────────────────────
    # Default (no flags) -> True (native intrabar bracket exits).
    # --legacy-bar-exits  -> False (escape hatch, wins if both flags are passed).
    # --native-bracket-exits -> True (explicit affirm of the default; kept for
    #   backward compatibility, no-op unless combined with --legacy-bar-exits).
    if args.legacy_bar_exits and args.native_bracket_exits:
        print(
            "Warning: both --native-bracket-exits and --legacy-bar-exits were passed; "
            "--legacy-bar-exits takes precedence (legacy bar-close heuristic will be used).",
            file=sys.stderr,
        )
    native_bracket_exits = not args.legacy_bar_exits

    # ── BacktestConfig ─────────────────────────────────────────────────────────
    config = BacktestConfig(
        strategy_file=args.strategies_dir,
        strategy_name=args.strategy,
        date_from=args.date_from,
        date_to=args.date_to,
        mode=args.mode,
        execution_mode=args.execution_mode,
        native_bracket_exits=native_bracket_exits,
        liquidation_halt_enabled=not args.no_liquidation_halt,
        funding_settlement_enabled=not args.no_funding_settlement,
        initial_capital=args.capital,
        leverage=args.leverage,
        slippage_pct=args.slippage_pct,
        taker_fee=args.fees_pct / 100.0,
        # F6: sync the maker fee too. Only taker was wired here, so a CLI
        # --maker-fees-pct override was a silent no-op for anything reading
        # BacktestConfig.maker_fee (the compat TradeSimulator's maker fills), even
        # though the native instrument already got it. Keep both in lockstep.
        maker_fee=args.maker_fees_pct / 100.0,
        data_dir=str(DATA_DIR),
        verbose=args.verbose,
        imbalance_warmup_enabled=args.imbalance_warmup_days > 0,
        imbalance_warmup_lookback_days=args.imbalance_warmup_days,
    )


    if args.use_nautilus_cache and config.execution_mode != "compat_fixed_slippage":
        print(
            "\nError: Nautilus-native cache screening supports only "
            "--execution-mode compat_fixed_slippage.\n"
            f"Requested execution mode: {config.execution_mode}\n"
            "Use --execution-mode compat_fixed_slippage with cache, or "
            "run fresh Nautilus replay without cache for native fills.\n"
        )
        sys.exit(1)

    # Snapshot the same bytes used for classification before refresh can replace them.
    fresh_fidelity_hash = ""
    summary_bytes = None
    if os.environ.get("RTB_FRESH_ARTIFACT_DIR"):
        try:
            summary_bytes = Path(_fidelity_summary_path(PROJECT_ROOT)).read_bytes()
            fresh_fidelity_hash = hashlib.sha256(summary_bytes).hexdigest()
        except OSError:
            summary_bytes = b""
    native_gate_status = get_gate_status(_fidelity_summary_path(PROJECT_ROOT), summary_bytes=summary_bytes)
    if config.execution_mode == "nautilus_trade_fill" and native_gate_status["gate_status"] == "failed":
        failed = ", ".join(native_gate_status.get("failed_gates") or ["unknown"])
        print(
            f"\nError: execution_mode 'nautilus_trade_fill' blocked by failed fidelity gates.\n"
            f"Failed gates: {failed}\n"
            f"Run scripts/run_fidelity_gates.py and fix failures before native promotion.\n"
        )
        sys.exit(1)

    if (
        config.execution_mode == "nautilus_trade_fill"
        and native_gate_status["gate_status"] == "untested"
    ):
        # Native is now default — untested gates allow the run to proceed
        # with EXPERIMENTAL classification. No interactive warning needed.
        # Gate status is recorded in metrics for auditability.
        pass

    if show_progress:
        print(f"\n[Nautilus] Strategy:  {args.strategy}")
        print(f"[Nautilus] Period:    {args.date_from} -> {args.date_to} ({len(days)} day(s))")
        print(f"[Nautilus] Capital:   ${args.capital:,.2f} | Leverage: {args.leverage}x")
        _slip_suffix = (
            " (post-hoc fitness haircut only -- native fills ignore --slippage-pct)"
            if config.execution_mode == "nautilus_trade_fill"
            else ""
        )
        print(f"[Nautilus] Fees:      {args.fees_pct:.3f}% taker / {args.maker_fees_pct:.3f}% maker | Slippage: {args.slippage_pct:.3f}%{_slip_suffix}")
        print(f"[Nautilus] Execution: {config.execution_mode}")
        if _should_warn_zero_slippage_native(config.execution_mode, args.slippage_pct):
            print(
                "[Nautilus] WARNING: execution haircut disabled (--slippage-pct 0) "
                "-- VALIDATED verdicts will be execution-cost-blind.",
                file=sys.stderr,
            )
        if plan.unsupported:
            print(f"[Nautilus] Validation: {plan.validation_status} ({len(plan.unsupported)} unsupported)")
        print()

    # â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
    # FAST PATH: Nautilus-native indicator cache
    # â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
    if args.use_nautilus_cache:
        from backend_nautilus.backtest.nautilus_cache_evaluator import evaluate_from_nautilus_cache

        print(f"\n[Nautilus] Cache mode: NAUTILUS-NATIVE (indicators from Nautilus actors)")
        print(f"[Nautilus] Fidelity: only the indicator/registry VALUES are bit-equal to a full engine replay (NOT trades/PnL — see note)")
        if maker_cache:
            print("[Nautilus] NOTE: SCREENING (approximate, signals only).")
            if args.limit_fill_rule is not None:
                print(f"Note: --limit-fill-rule {args.limit_fill_rule} ignored in Cribado (signals only).",
                      file=sys.stderr)
        else:
            print(f"[Nautilus] NOTE: SCREENING only — trades/PnL are simulated from 5m OHLC bars, not tick-by-tick. Re-run finalists with a fresh replay (drop --use-nautilus-cache).")

        import time as _t
        t_start = _t.monotonic()

        all_trades, metrics, strategy = evaluate_from_nautilus_cache(
            strategy_name=args.strategy,
            date_from=args.date_from,
            date_to=args.date_to,
            initial_capital=args.capital,
            leverage=args.leverage,
            fees_pct=args.fees_pct,
            slippage_pct=args.slippage_pct,
            strategies_dir=args.strategies_dir,
            cache_dir=args.cache_dir,
            execution_mode=config.execution_mode,
            symbol=args.symbol,
            imbalance_warmup_enabled=config.imbalance_warmup_enabled,
            imbalance_warmup_lookback_days=config.imbalance_warmup_lookback_days,
            verbose=show_progress,
        )

        elapsed = _t.monotonic() - t_start
        all_equity = strategy._sim.equity_curve if strategy._sim is not None else []

        # R5-6: wire the 3-way reconciliation control into the Cribado
        # (cache/screening) lane too, so a PnL desync never ships silently on ANY
        # lane. Screening PnL is approximate by design (5m bar-close), but the
        # ledger→equity→report arithmetic should still reconcile internally.
        if metrics.get("execution_ignored") != "maker":
            _cache_trades = [t for t in all_trades if t.get("status") != "OPEN"]
            metrics["reconciliation"] = BacktestMetrics.reconcile_three_way(
                metrics, _cache_trades, args.capital
            )
            if not metrics["reconciliation"]["ok"]:
                logger.warning(
                    "[RECONCILIATION][cribado] 3-way PnL mismatch (diff=%.8f): %s",
                    metrics["reconciliation"]["max_abs_diff"],
                    metrics["reconciliation"],
                )

        # FIX #4: cache was always built with the full canonical actor plan.
        # Passing dependency_plan_active=False ensures runtime_plan="full_canonical"
        # in the audit metadata — which accurately reflects what the cache contains.
        metrics["actor_plan"] = _resolve_actor_plan_metadata(
            args.strategies_dir,
            args.strategy,
            dependency_plan_active=False,
            validation_status=plan.validation_status,
            is_promotable=plan.is_promotable,
        )
        metrics["indicator_coverage"] = coverage
        metrics["validation_status"] = plan.validation_status
        metrics["is_promotable"] = plan.is_promotable
        metrics["execution_mode"] = config.execution_mode
        metrics.update(depth_metadata)
        cache_stats = dict(metrics.get("cache_stats") or {})
        cache_stats["elapsed_s"] = round(elapsed, 1)
        cache_stats["fidelity"] = "nautilus_actors"
        metrics["cache_stats"] = cache_stats
        # FIX #2: honest coverage — requested vs. actually covered days.
        metrics["days_requested"] = _days_requested_total
        metrics["days_covered"] = _days_covered_count
        metrics["days_missing"] = _days_missing_list
        # FIX #8: thread validation_status so WARNING strategies cannot be VALIDATED.
        # WS-B.1: days_missing/max_ticks threaded for completeness; used_cache=True
        # means SCREENING fires first so the demotion gate is a no-op here.
        # PR2/B1: is_promotable threaded for completeness — same no-op reason.
        _annotate_result_class(
            metrics,
            execution_mode=config.execution_mode,
            used_cache=True,
            cache_source="nautilus_native",
            gate_status=native_gate_status,
            validation_status=plan.validation_status,
            days_missing=_days_missing_list,
            max_ticks=args.max_ticks,
            is_promotable=plan.is_promotable,
        )

        out_dir = _make_output_dir(args.output, args.strategy)
        _save_outputs(out_dir=out_dir, strategy_name=args.strategy,
                      date_from=args.date_from, date_to=args.date_to,
                      capital=args.capital, leverage=args.leverage,
                      slippage_pct=args.slippage_pct, fees_pct=args.fees_pct,
                      execution_mode=config.execution_mode,
                      trades=all_trades, metrics=metrics, equity_curve=all_equity,
                      strategies_dir=args.strategies_dir,
                      strategy_yaml_sha256=_strategy_yaml_sha256_at_load,
                      signal_strategy=strategy)
        _publish_fresh_child_completion(out_dir, fresh_fidelity_hash, native_gate_status["gate_status"] == "passed" and not native_gate_status.get("untested_gates") and not native_gate_status.get("failed_gates"))

        m = metrics
        days_n = len(days)
        print(f"\n{'='*60}")
        print(f"RTB-Flow Nautilus Backtester — Result (NAUTILUS CACHE)")
        print(f"{'='*60}")
        print(f"  Strategy:      {args.strategy}")
        print(f"  Period:        {args.date_from} -> {args.date_to}")
        print(f"  Execution:     {config.execution_mode}")
        if depth_metadata:
            print(f"  {_describe_depth_profile(depth_metadata)}")
        print(f"  Speed:         {days_n} days in {elapsed:.1f}s ({elapsed/days_n:.1f}s/day)")
        if _days_missing_list:
            print(
                f"  Coverage:      {_days_covered_count}/{_days_requested_total} day(s) "
                f"(PARTIAL — {len(_days_missing_list)} day(s) missing)"
            )
        if m.get("execution_ignored") == "maker":
            print(f"  {m['execution_note']}")
            print(f"  Entry signals: {m['entry_signal_count']}")
            print("  Win Rate:      N/A")
            print("  PnL Net:       N/A")
        else:
            print(f"  Trades:        {m.get('total_trades', 0)}")
            print(f"  Win Rate:      {m.get('win_rate', 0):.1f}%")
            print(f"  PnL Net:       ${m.get('total_pnl', 0):+,.2f}  ({m.get('total_pnl_pct', 0):+.1f}%)")
        validation = m.get("validation_status", plan.validation_status)
        if validation != "VALIDATED":
            print(f"  Validation:    {validation}")
        if m.get("is_promotable", plan.is_promotable) is False:
            print(f"  Promotable:    NO — SCREENING (cache path is never promotable)")
        print(f"\n  Output:        {out_dir}")
        print(f"{'='*60}\n")
        return

    # â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
    # FULL PATH: Nautilus BacktestEngine streaming replay
    # â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•â•
    # Use Nautilus' real backtest kernel for event dispatch and lifecycle. Daily
    # parquet files are fed as streaming batches to avoid loading the full range
    # into memory while preserving one continuous engine timeline.
    first_replay_start_ms = days[0][1]

    from backend_nautilus.data.catalog_helpers import (
        BAR_SPECS,
        BarCarry,
        make_instrument,
        canonical_sort_bars,
        trade_ticks_from_df,
        bars_from_df,
    )
    # Native brackets need quotes for STOP_MARKET; maker in either lane needs
    # paired size-bearing quotes for LIMIT matching.
    _feed_bracket_quotes = config.native_bracket_exits or limit_fill_rule is not None
    instrument = make_instrument(
        taker_fee=args.fees_pct / 100.0,
        # Distinct maker fee (5.1): a resting TP LIMIT in bracket mode fills as MAKER
        # and is charged this (cheaper) rate by Nautilus; SL/market fills stay taker.
        maker_fee=args.maker_fees_pct / 100.0,
    )
    registry = RegistryAdapter()
    actors, strat = build_raw_actors_and_strategy(
        registry=registry,
        data_dir=DATA_DIR,
        instrument_id=INSTRUMENT_ID,
        replay_start_ms=first_replay_start_ms,
        strategies_dir=args.strategies_dir,
        backtest_config=config,
        live_mode=False,
        verbose=args.verbose,
        actor_plan=plan if dependency_plan_active else None,
    )

    engine = BacktestEngine(
        BacktestEngineConfig(
            trader_id=TraderId("RTB-BACKTEST-001"),
            logging=LoggingConfig(log_level="DEBUG" if args.verbose else "ERROR"),
        )
    )
    maker_strategy = strat if limit_fill_rule is not None else None
    intrabar_strategy = (
        strat if any(
            getattr(getattr(strategy, "evaluation", None), "mode", "bar_close")
            in ("interval", "on_change")
            for strategy in strategies_for_plan.values()
        ) else None
    )
    strat._limit_tif_feed_enabled = any(
        getattr(getattr(strategy, "execution", None), "uses_limit_tif_entry", False)
        for strategy in strategies_for_plan.values()
    )
    if raw_l2_book_view_levels is not None:
        from backend_nautilus.indicators.depth.book_view import book_view_declaration

        strat._raw_l2_book_view_metadata = book_view_declaration(
            raw_l2_book_view_levels
        )
    engine.add_venue(**_build_replay_venue_kwargs(args, limit_fill_rule))
    engine.add_instrument(instrument)

    for actor in actors:
        engine.add_actor(actor)
    if args.signal_start is not None:
        strat.set_signal_start_ms(int(_parse_date(args.signal_start).timestamp() * 1000))
        strat.set_signal_end_ms(int((_parse_date(args.date_to) + timedelta(days=1)).timestamp() * 1000))
    engine.add_strategy(strat)

    use_catalog = args.use_catalog
    processed_days = set() if config.execution_mode == "nautilus_trade_fill" else None
    replay_start_ns = int(_parse_date(args.date_from).timestamp()) * 1_000_000_000
    replay_end_ns = int((_parse_date(args.date_to) + timedelta(days=1)).timestamp()) * 1_000_000_000
    last_tick_price: float | None = None
    last_tick_ts_ns: int | None = None

    if use_catalog:
        try:
            from nautilus_trader.persistence.catalog import ParquetDataCatalog
        except ImportError as exc:
            print(f"Error: --use-catalog requires nautilus_trader.persistence: {exc}")
            sys.exit(1)

        catalog_dir = Path(args.catalog_dir)
        if not catalog_dir.exists():
            print(f"Error: catalog directory not found: {catalog_dir}")
            print("Run: python scripts/convert_aggTrades_to_catalog.py --from <date> --to <date>")
            sys.exit(1)

        from scripts.convert_aggTrades_to_catalog import assert_catalog_current
        try:
            assert_catalog_current(str(catalog_dir), days[0][0], days[-1][0], args.symbol, args.data_dir)
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(2)
        catalog = ParquetDataCatalog(str(catalog_dir))

        for day_idx, (day_str, _replay_start_ms) in enumerate(days):
            if show_progress:
                print(f"[Nautilus] Day {day_idx+1}/{len(days)}: {day_str}  [catalog]", flush=True)

            dt = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            dt_next = dt + timedelta(days=1)
            start_ns = int(dt.timestamp()) * 1_000_000_000
            end_ns = int(dt_next.timestamp()) * 1_000_000_000
            is_last_day = day_idx == len(days) - 1

            try:
                ticks = catalog.trade_ticks(
                    instrument_ids=[INSTRUMENT_ID.value],
                    start=start_ns,
                    end=end_ns,
                )
                bars = catalog.bars(
                    instrument_ids=[INSTRUMENT_ID.value],
                    start=start_ns,
                    end=end_ns,
                )
            except Exception as exc:
                print(f"  [{day_str}] Error querying catalog: {exc}")
                sys.exit(1)

            # G2 fix — see _filter_catalog_day_boundary() docstring.
            # FIX E: ticks at end_ns on the final day are midnight of the day
            # AFTER --to (out of range) — drop them even on the last day. Bars
            # at end_ns on the final day are the true closing bar — keep them
            # (default keep_final_day_boundary=True).
            ticks = _filter_catalog_day_boundary(
                ticks, end_ns, is_last_day, keep_final_day_boundary=False
            )
            bars = canonical_sort_bars(_filter_catalog_day_boundary(bars, end_ns, is_last_day, use_init_timestamp=True))

            if not ticks and not bars:
                print(f"  [{day_str}] No data in catalog. Run:")
                print(f"    python scripts/convert_aggTrades_to_catalog.py --from {day_str} --to {day_str}")
                sys.exit(1)

            if args.max_ticks and args.max_ticks > 0:
                ticks = ticks[:args.max_ticks]
                # Keep bars disabled in bounded smoke mode: partial-day bar sets
                # can trigger misleading late evaluations. Tick-only is enough
                # for native order/fill path smoke tests.
                bars = []

            if args.verbose:
                print(f"[Nautilus]   Loaded {len(ticks):,} ticks, {len(bars):,} bars", flush=True)

            if ticks:
                last_tick_price = float(ticks[-1].price)
                last_tick_ts_ns = int(ticks[-1].ts_event)

            try:
                trades_before = len(strat._sim.trade_history) if strat._sim is not None else len(strat.native_trade_history)
                if ticks:
                    _add_replay_trade_batch(
                        engine, instrument, ticks,
                        feed_bracket_quotes=_feed_bracket_quotes,
                        maker_strategy=maker_strategy,
                        intrabar_strategy=intrabar_strategy,
                    )
                if bars:
                    engine.add_data(bars, sort=False)
                feed_depth_for_day_if_active(
                    engine=engine,
                    depth_active=_depth_actor_active,
                    data_dir=args.data_dir,
                    symbol=args.symbol,
                    day_str=day_str,
                )
                feed_raw_l2_for_day_if_active(
                    engine=engine,
                    raw_l2_active=_raw_l2_actor_active,
                    data_dir=raw_l2_data_dir,
                    symbol=args.symbol,
                    day_str=day_str,
                )
                engine.sort_data()
                engine.run(streaming=True)
                _record_processed_tick_days(processed_days, ticks, replay_start_ns, replay_end_ns)
                engine.clear_data()

            except Exception as exc:
                print(f"[Nautilus] ERROR on day {day_str}: {exc}")
                if args.verbose:
                    import traceback
                    traceback.print_exc()
                sys.exit(1)

            if show_progress:
                all_trade_dicts = [t.to_dict() for t in strat._sim.trade_history] if strat._sim is not None else strat.native_trades_for_metrics()
                day_trades = all_trade_dicts[trades_before:]
                day_pnl = sum(_safe_float(t.get("pnl_net")) for t in day_trades)
                capital_now = strat._sim.capital if strat._sim is not None else args.capital + sum(_safe_float(t.get("pnl_net")) for t in all_trade_dicts)
                print(
                    f"[Nautilus]   {day_str}: {len(day_trades)} trades | "
                    f"PnL ${day_pnl:+,.2f} | Capital ${capital_now:,.2f}",
                    flush=True,
                )
            _append_observational_day_checkpoint(day_idx, day_str, strat)
    else:
        import pandas as pd

        # JD round1 dayloop fix — CRITICAL 2 residual: only heavy depth/raw-L2
        # backtests need engine-internal accumulation bounded BELOW a whole
        # day (empirically ~28GB/day for a ~1000-level/side book, see engram
        # topic "sdd/nautilus-l2-depth-feed-layering-pilot/jd-fix-round1-
        # dayloop"). Every other strategy (no depth/raw-L2 actors in the
        # plan) keeps the EXACT existing single add_data()+run()+clear_data()
        # per-day code path below — untouched, byte-identical — so this fix
        # carries zero behavior risk for the vast majority of backtests.
        _chunk_heavy_feed_active = _depth_actor_active or _raw_l2_actor_active
        bar_carry = BarCarry()

        for day_idx, (day_str, replay_start_ms) in enumerate(days):
            agg_path = DATA_DIR / args.symbol / "aggTrades" / f"{day_str}.parquet"

            if show_progress:
                print(f"[Nautilus] Day {day_idx+1}/{len(days)}: {day_str}", flush=True)

            df = pd.read_parquet(str(agg_path))
            df = df.sort_values("timestamp", kind="mergesort").reset_index(drop=True)
            truncated = bool(args.max_ticks and args.max_ticks > 0 and len(df) > args.max_ticks)
            if args.max_ticks and args.max_ticks > 0:
                df = df.head(args.max_ticks).copy()

            if args.verbose:
                print(f"[Nautilus]   Loaded {len(df):,} trades", flush=True)

            try:
                trades_before = len(strat._sim.trade_history) if strat._sim is not None else len(strat.native_trade_history)

                if not _chunk_heavy_feed_active:
                    # ── Unchanged path: single run()/clear_data() per day ──
                    ticks = trade_ticks_from_df(df, instrument)
                    # A prefix ends at each timeframe's last observed bucket;
                    # filling to midnight would invent unobserved market inactivity.
                    bars = bars_from_df(df, instrument, carry=bar_carry,
                                        window_end_ms=None if truncated else replay_start_ms + 86_400_000)
                    if ticks:
                        last_tick_price = float(ticks[-1].price)
                        last_tick_ts_ns = int(ticks[-1].ts_event)
                    if ticks:
                        _add_replay_trade_batch(
                            engine, instrument, ticks,
                            feed_bracket_quotes=_feed_bracket_quotes,
                            maker_strategy=maker_strategy,
                            intrabar_strategy=intrabar_strategy,
                        )
                    if bars:
                        engine.add_data(bars, sort=False)
                    feed_depth_for_day_if_active(
                        engine=engine,
                        depth_active=_depth_actor_active,
                        data_dir=args.data_dir,
                        symbol=args.symbol,
                        day_str=day_str,
                    )
                    feed_raw_l2_for_day_if_active(
                        engine=engine,
                        raw_l2_active=_raw_l2_actor_active,
                        data_dir=raw_l2_data_dir,
                        symbol=args.symbol,
                        day_str=day_str,
                    )
                    if ticks or bars:
                        engine.sort_data()
                        engine.run(streaming=True)
                        _record_processed_tick_days(processed_days, ticks, replay_start_ns, replay_end_ns)
                        engine.clear_data()
                else:
                    last_tick_price, last_tick_ts_ns = _run_day_chunked_by_subwindow(
                        engine=engine,
                        instrument=instrument,
                        df=df,
                        day_str=day_str,
                        day_start_ms=replay_start_ms,
                        feed_bracket_quotes=_feed_bracket_quotes,
                        depth_active=_depth_actor_active,
                        raw_l2_active=_raw_l2_actor_active,
                        data_dir=args.data_dir,
                        raw_l2_data_dir=raw_l2_data_dir,
                        symbol=args.symbol,
                        last_tick_price=last_tick_price,
                        last_tick_ts_ns=last_tick_ts_ns,
                        bar_carry=bar_carry,
                        truncated=truncated,
                        processed_days=processed_days,
                        replay_start_ns=replay_start_ns,
                        replay_end_ns=replay_end_ns,
                        maker_strategy=maker_strategy,
                        intrabar_strategy=intrabar_strategy,
                        raw_l2_view_levels=raw_l2_book_view_levels,
                    )
                if truncated:
                    # The unobserved remainder cannot seed a later day's empty bars.
                    bar_carry = BarCarry()

            except Exception as exc:
                print(f"[Nautilus] ERROR on day {day_str}: {exc}")
                if args.verbose:
                    import traceback
                    traceback.print_exc()
                sys.exit(1)

            if show_progress:
                all_trade_dicts = [t.to_dict() for t in strat._sim.trade_history] if strat._sim is not None else strat.native_trades_for_metrics()
                day_trades = all_trade_dicts[trades_before:]
                day_pnl = sum(_safe_float(t.get("pnl_net")) for t in day_trades)
                capital_now = strat._sim.capital if strat._sim is not None else args.capital + sum(_safe_float(t.get("pnl_net")) for t in all_trade_dicts)
                print(
                    f"[Nautilus]   {day_str}: {len(day_trades)} trades | "
                    f"PnL ${day_pnl:+,.2f} | Capital ${capital_now:,.2f}",
                    flush=True,
                )
            _append_observational_day_checkpoint(day_idx, day_str, strat)

    _finish_replay(
        engine, strat, instrument, last_tick_price, last_tick_ts_ns,
        maker_enabled=limit_fill_rule is not None, latency_args=args,
    )
    if strat._sim is not None:
        all_trades = [t.to_dict() for t in strat._sim.trade_history]
        all_equity = strat._sim.equity_curve
        final_capital = strat._sim.capital
    else:
        all_trades = strat.native_trades_for_metrics()
        all_equity = list(getattr(strat._native_ledger, "equity_snapshots", []))
        final_capital = (
            all_equity[-1]["equity"]
            if all_equity
            else args.capital + sum(_safe_float(t.get("pnl_net")) for t in all_trades)
        )

    # ── Metrics ───────────────────────────────────────────────────────────────
    # BacktestMetrics.calculate() expects SimulatedTrade objects with .is_winner,
    # .pnl_net, etc. We have dicts — build a lightweight proxy.
    class _TProxy:
        """Lightweight SimulatedTrade proxy from dict for BacktestMetrics."""
        __slots__ = (
            "pnl_net", "is_winner", "entry_fee", "exit_fee",
            "convergence_score", "market_mode", "exit_reason",
            "macro_entry_decision",
            "duration_seconds", "capital_at_entry",
        )

        def __init__(self, d: dict):
            self.pnl_net = _safe_float(d.get("pnl_net"))
            self.is_winner = self.pnl_net > 0
            self.entry_fee = _safe_float(d.get("entry_fee"))
            self.exit_fee = _safe_float(d.get("exit_fee"))
            self.convergence_score = d.get("convergence_score", 0) or 0
            self.market_mode = d.get("market_mode") or ""
            macro_entry_decision = d.get(
                "macro_entry_decision", MACRO_ENTRY_DECISION_ABSENT
            )
            if isinstance(macro_entry_decision, str):
                macro_entry_decision = MacroEntryDecision(macro_entry_decision)
            self.macro_entry_decision = macro_entry_decision
            self.exit_reason = d.get("exit_reason") or ""
            self.duration_seconds = d.get("duration_seconds")
            # follow-up #2: per-trade compounding base (None → metrics uses initial_capital)
            _cae = d.get("capital_at_entry")
            self.capital_at_entry = _safe_float(_cae) if _cae is not None else None

    all_equity, window_metadata = _window_result_inputs(args, config.execution_mode, all_equity)
    metrics_input_trades = [t for t in all_trades if t.get("status") != "OPEN"]
    if config.execution_mode == "nautilus_trade_fill":
        metrics = BacktestMetrics.calculate_from_event_ledger(
            trades=metrics_input_trades,
            initial_capital=args.capital,
            equity_curve=all_equity,
        )
    else:
        # R5-6: exclude EOD-synthetic rows here too (defensive parity with
        # the native calculate_from_event_ledger path). A row with pnl_net=None would
        # otherwise be coerced to a phantom $0 LOSING trade by _TProxy, contaminating
        # WR/count/avg_loss. Harmless when there are none (compat/TradeSimulator never
        # emits the native EOD marker), but keeps the two lanes consistent.
        proxies = [
            _TProxy(t)
            for t in metrics_input_trades
            if t.get("exit_source") != "native_end_of_data_synthetic"
            and t.get("pnl_net", t.get("realized_pnl")) is not None
        ]
        metrics = BacktestMetrics.calculate(
            trades=proxies,
            initial_capital=args.capital,
            equity_curve=all_equity,
        )
    metrics.update(window_metadata)
    if processed_days is not None:
        # Bounded smoke replays are never full-window evidence, even when the
        # limit happens to include every tick in a particular source day.
        metrics["processed_aggtrade_days_utc"] = (
            [] if args.max_ticks and args.max_ticks > 0 else sorted(processed_days)
        )
    # B4: preserve calculate()'s unfloored final_capital on a liquidated run; the
    # producer-side final_capital is floored at 0 and would hide the true wipeout.
    metrics["final_capital"] = BacktestMetrics.reconcile_final_capital(
        metrics, final_capital
    )
    observation = getattr(strat, "macro_evaluation_observation", None)
    metrics.update(
        observation() if callable(observation) else {
            "macro_evaluation_decision_counts": None,
            "last_macro_evaluation_decision": None,
        }
    )
    # Record the latency assumption so the result is auditable: a zero here means
    # the optimistic zero-latency baseline, not "latency was checked and is fine".
    metrics["latency_model_ms"] = {
        "base": args.latency_ms,
        "insert": args.insert_latency_ms,
        "cancel": args.cancel_latency_ms,
    }
    # WU3/WU4/WU1 native-metrics augmentation (execution_haircut,
    # total_pnl_haircut, total_pnl_pct_haircut, zero_latency_baseline,
    # fill_model) — factored into a PURE helper (judgment-day round 1, FIX 4)
    # so the wiring is mutation-proof: `test_run_backtest_nautilus_native_metrics.py`
    # calls THIS SAME function rather than re-implementing its math, so deleting
    # the wiring here trips the test instead of silently losing the haircut on
    # a plain CLI run (WFO/scenario paths are separately runtime-guarded, but a
    # bare CLI run was not).
    _augment_native_metrics(
        metrics, metrics_input_trades, args, args.capital, config.execution_mode,
        limit_fill_rule=limit_fill_rule,
    )
    # Auditable: which exit-decision model produced these fills. "native_bracket"
    # only when bracket exits are on AND native fills are used; otherwise the
    # current 5m bar-close low->high->close heuristic.
    metrics["exit_model"] = (
        "native_bracket"
        if config.native_bracket_exits and config.execution_mode == "nautilus_trade_fill"
        else "bar_close_heuristic"
    )
    # 5.1: record both fee rates. In bracket mode a resting TP LIMIT fills MAKER
    # (charged this rate by Nautilus per the fill's liquidity side); SL/market = taker.
    metrics["maker_fees_pct"] = args.maker_fees_pct
    # Real funding-settlement modeling (v1, native lane only — see
    # openspec/changes/2026-07-12-nautilus-funding-settlement/design.md).
    # `funding_modeled` is a POST-RUN re-check (JA2-002 pattern, mirrors
    # `liquidation_modeled`'s downgrade below): the flag/lane must be
    # enabled AND a funding table must have actually loaded AND no
    # FundingTableError must have been observed during the run. Absent flag,
    # absent table, or a table failure ⇒ False (same disclosure line as
    # before — PnL optimistic on holds crossing an 8h settlement boundary).
    _funding_enabled_cfg = bool(getattr(config, "funding_settlement_enabled", True))
    _funding_lane_ok = config.execution_mode == "nautilus_trade_fill"
    _funding_table_meta = None
    if _funding_enabled_cfg and _funding_lane_ok:
        try:
            from backend_nautilus.backtest import funding_rates as _funding_rates

            _funding_table_meta = _funding_rates.table_meta()
        except Exception:
            _funding_table_meta = None
    _funding_table_error = getattr(strat, "_funding_table_error", None)
    metrics["funding_modeled"] = bool(
        _funding_enabled_cfg
        and _funding_lane_ok
        and _funding_table_meta is not None
        and _funding_table_error is None
    )
    if metrics["funding_modeled"]:
        metrics["funding_table_retrieved_at"] = _funding_table_meta.get("retrieved_at_utc")
    metrics["funding_windows_charged"] = int(getattr(strat, "funding_windows_charged", 0) or 0)
    metrics["funding_windows_missing"] = int(getattr(strat, "funding_windows_missing", 0) or 0)
    metrics["funding_windows_skipped_inflight"] = int(
        getattr(strat, "funding_windows_skipped_inflight", 0) or 0
    )
    metrics["funding_windows_skipped_no_qty"] = int(
        getattr(strat, "funding_windows_skipped_no_qty", 0) or 0
    )
    metrics["funding_ambiguous_charged"] = int(
        getattr(strat, "funding_ambiguous_charged", 0) or 0
    )
    metrics["funding_total"] = _safe_float(getattr(strat, "funding_total", 0.0))
    # JD PROMPT B F8: automatic reconciliation of the TWO independent funding
    # tallies — the strategy's per-window counter (`funding_total`) vs the
    # ledger sum of per-row `accrued_funding` (`total_funding`, computed in
    # BacktestMetrics.calculate). Every accrued window lands on exactly one
    # live row (partials carry it to the remainder leg), so these must agree up
    # to float re-association noise. A larger gap means funding was lost or
    # double-counted between the counter and the ledger — surface it instead of
    # silently trusting either number. Deterministic (pure function of the two
    # tallies), so it stays bit-exact across identical runs.
    # RONDA 2 (JD PROMPT B F8): reconcile against the sum over ALL rows,
    # including any still-OPEN row — see `_reconcile_funding_tallies`'s
    # docstring for the full rationale. Extracted into that PURE helper (JD
    # PROMPT B R3) so the reconciliation formula is unit-testable directly
    # instead of pinned via a source-substring lock on `main()`.
    _funding_counter = metrics["funding_total"]
    _funding_ledger, _funding_recon_delta, _funding_recon_tol, _funding_reconciled = (
        _reconcile_funding_tallies(_funding_counter, all_trades)
    )
    metrics["funding_recon_delta"] = _funding_recon_delta
    metrics["funding_reconciled"] = _funding_reconciled
    if metrics["funding_modeled"] and not metrics["funding_reconciled"]:
        logger.warning(
            "[funding][reconcile] counter funding_total=%.8f vs ledger "
            "total_funding=%.8f diverge by %.8f (> tol %.2e) — funding may be "
            "lost/double-counted between the strategy counter and the trade "
            "ledger; investigate before trusting this run's PnL.",
            _funding_counter, _funding_ledger, _funding_recon_delta,
            _funding_recon_tol,
        )
    metrics["liq_guard_skips_funding_depleted"] = int(
        getattr(strat, "liq_guard_skips_funding_depleted", 0) or 0
    )
    metrics["funding_table_error"] = _funding_table_error
    metrics["funding_coverage"] = _compute_funding_coverage(
        funding_modeled=metrics["funding_modeled"],
        funding_windows_charged=metrics["funding_windows_charged"],
        funding_windows_missing=metrics["funding_windows_missing"],
        funding_windows_skipped_no_qty=metrics["funding_windows_skipped_no_qty"],
    )
    # As of the bar-close liquidation halt (v1, native lane only — see
    # openspec/changes/2026-07-12-nautilus-liquidation-halt/design.md), the
    # venue DOES enforce a maintenance-margin breach check on every 5m bar
    # (position-still-open, AFTER SL/TP/condition exit processing). This is a
    # best-effort CONSERVATIVE bar-close model, not a full intrabar
    # SimulatedExchange liquidation-order rewrite (deferred fast-follow) — see
    # `breach_but_escaped` below for the disclosed residual intrabar-ordering
    # blind spots (TP-escape, entry-bar dip). liquidation_modeled reflects
    # whether the halt path was actually enabled for this run, not merely
    # whether the native lane was selected.
    metrics["liquidation_modeled"] = (
        config.execution_mode == "nautilus_trade_fill"
        and bool(getattr(config, "liquidation_halt_enabled", True))
    )
    # H3 (R1-001/R4-004): disclose the MMR table's provenance whenever the
    # halt is modeled — the seed table is still UNVERIFIED against the live
    # Binance schedule (A3). Best-effort: never let a table-load failure at
    # this point crash the report itself.
    if metrics["liquidation_modeled"]:
        try:
            from backend_nautilus.backtest import margin_tiers as _margin_tiers

            _table = _margin_tiers.get_table()
            metrics["mmr_table_version"] = _table.version
            # True = still UNVERIFIED against the live Binance schedule
            # (the disclosing default — see A3/A1).
            metrics["mmr_table_unverified"] = bool(_table.verify_against_live_binance)
        except Exception:
            metrics["mmr_table_version"] = None
            metrics["mmr_table_unverified"] = None
    # NOTE: mtm_liquidation_breach is computed AFTER _annotate_native_execution_metrics
    # below, which is what populates max_drawdown_abs_mtm (RONDA 2 fix RA-A-001/RA-B-001:
    # computing it here read the key before it existed → always False / dead banner).
    # F9: 3-way reconciliation control (WARN-ONLY). Recomputes final_capital from
    # the INDEPENDENT trade ledger and flags any silent divergence from the
    # equity-derived figure (the exact failure mode F1/F3 address). It does NOT
    # abort the run or degrade result_class today — it logs a WARNING and the report
    # shows a banner; gating promotion on reconciliation.ok is a separate follow-up.
    # Stored in metrics['reconciliation'] for auditability.
    metrics["reconciliation"] = BacktestMetrics.reconcile_three_way(
        metrics, metrics_input_trades, args.capital
    )
    if not metrics["reconciliation"]["ok"]:
        logger.warning(
            "[RECONCILIATION] 3-way PnL mismatch (diff=%.8f > tol=%.0e): %s",
            metrics["reconciliation"]["max_abs_diff"],
            metrics["reconciliation"]["tolerance"],
            metrics["reconciliation"],
        )
    if config.execution_mode == "nautilus_trade_fill":
        # JA2-002 / JD-B-001: _annotate_native_execution_metrics downgrades
        # metrics["liquidation_modeled"] to False when it finds a
        # strategy._liq_table_error, since liq_table_error is only known
        # once this call reads strategy state (after liquidation_modeled
        # was first computed above from static config flags).
        _annotate_native_execution_metrics(
            metrics=metrics,
            all_trades=all_trades,
            closed_trades_for_metrics=len(metrics_input_trades),
            strategy=strat,
        )
        if args.signal_start is not None:
            metrics.update(_native_fill_evidence(strat._native_ledger, strat._fresh_order_roles))
    # F-3 / RA-A-001: compute the MTM-liquidation breach flag HERE — after
    # _annotate_native_execution_metrics populated max_drawdown_abs_mtm (F-2).
    # COARSE heuristic (RA-B-004): compares the intra-trade MTM $ dip against the
    # FULL initial capital, not the specific position's allocated margin, so it
    # UNDER-detects breaches for strategies that risk a fraction of capital per
    # trade. It is a conservative "this run is likely venue-unreachable" tell, not
    # a precise per-position liquidation model (that is the deferred SDD follow-up).
    _mtm_dd_abs = _safe_float(metrics.get("max_drawdown_abs_mtm"))
    metrics["mtm_liquidation_breach"] = bool(
        _mtm_dd_abs > 0.0 and _mtm_dd_abs >= float(args.capital)
    )
    if args.parity_report and config.execution_mode == "nautilus_trade_fill":
        compat_metrics = _run_compat_baseline_for_parity(args)
        if "_parity_baseline_error" in compat_metrics:
            metrics["parity_report"] = {
                "requested": True,
                "status": "baseline_failed",
                "baseline_error": compat_metrics,
            }
            metrics.setdefault("parity_warnings", []).append(
                "Compat baseline rerun failed; native parity not approved."
            )
        else:
            report = _compare_parity_metrics(metrics, compat_metrics)
            report["requested"] = True
            report["baseline_execution_mode"] = "compat_fixed_slippage"
            metrics["parity_report"] = report
            if report["status"] == "excluded":
                # I1: D-010 by-design divergence (native liquidation halt
                # fired) -- not a tolerance failure, do not warn as one.
                metrics.setdefault("parity_warnings", []).append(
                    report.get("excluded_reason", "Parity excluded (liquidation halt fired).")
                )
            elif report["status"] != "pass":
                metrics.setdefault("parity_warnings", []).append(
                    "Compat-vs-native parity comparison exceeded tolerance."
                )
    else:
        _annotate_parity_report(metrics, config.execution_mode, args.parity_report)
    metrics["actor_plan"] = _resolve_actor_plan_metadata(
        args.strategies_dir,
        args.strategy,
        dependency_plan_active=dependency_plan_active,
        validation_status=plan.validation_status,
        is_promotable=plan.is_promotable,
    )
    metrics["indicator_coverage"] = coverage
    uncertified_depth = depth_provider is not None and depth_provider["fidelity"] == "uncertified"
    depth_warning = uncertified_depth or live_like
    metrics["validation_status"] = "WARNING" if depth_warning else plan.validation_status
    metrics["historical_feed_coverage"] = _historical_feed_coverage
    metrics["historical_feed_coverage_validation_status"] = _coverage_validation
    metrics["liquidations_required"] = _liquidations_required
    is_promotable = plan.is_promotable if not depth_warning else False
    if depth_provider is not None:
        metrics["depth_provider"] = depth_provider
    metrics.update(depth_metadata)
    metrics["is_promotable"] = is_promotable
    # FIX #2: honest coverage — requested vs. actually replayed days.
    metrics["days_requested"] = _days_requested_total
    metrics["days_covered"] = _days_covered_count
    metrics["days_missing"] = _days_missing_list
    # B1 promotion: reconciliation metadata removed — native is the default.
    # Gate status and result_class are the authoritative classification fields.
    # FIX #8: thread validation_status so WARNING strategies cannot be VALIDATED.
    # WS-B.1: wire days_missing/max_ticks — incomplete or truncated replays are
    # EXPERIMENTAL even with a passing gate (binary demotion per ADR-3).
    # PR2/B1: wire is_promotable — a coverage-VALIDATED, SCREENING-tier-only
    # plan (depth actors) must never gate as promotable VALIDATED.
    _annotate_result_class(
        metrics,
        execution_mode=config.execution_mode,
        used_cache=False,
        cache_source="none",
        gate_status=native_gate_status,
        validation_status="WARNING" if depth_warning else _coverage_validation,
        days_missing=_days_missing_list,
        max_ticks=args.max_ticks,
        is_promotable=is_promotable,
    )
    if live_like:
        metrics["result_class"] = RESULT_EXPERIMENTAL
    # Structural parity divergence overrides the classification to BLOCKED.
    # _annotate_result_class runs first (normal classification), then this
    # guard demotes any VALIDATED label when parity has failed — applied AFTER
    # _annotate_result_class so it is not overwritten.
    _apply_parity_report_override(
        metrics,
        execution_mode=config.execution_mode,
        parity_report_requested=bool(args.parity_report),
    )

    # ── Output ────────────────────────────────────────────────────────────────
    out_dir = _make_output_dir(
        args.output, args.strategy, protect_depth_provider=depth_provider is not None,
    )
    _save_outputs(
        out_dir=out_dir,
        strategy_name=args.strategy,
        date_from=args.date_from,
        date_to=args.date_to,
        capital=args.capital,
        leverage=args.leverage,
        slippage_pct=args.slippage_pct,
        fees_pct=args.fees_pct,
        execution_mode=config.execution_mode,
        trades=all_trades,
        metrics=metrics,
        equity_curve=all_equity,
        strategies_dir=args.strategies_dir,
        strategy_yaml_sha256=_strategy_yaml_sha256_at_load,
        signal_strategy=strat,
    )
    try:
        from backend_nautilus.audit.execution_evidence import (
            build_execution_evidence, read_data_quality_report, write_execution_evidence,
        )
        try:
            git_sha = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=PROJECT_ROOT, capture_output=True,
                text=True, check=True, timeout=5,
            ).stdout.strip() or None
        except (OSError, subprocess.SubprocessError):
            git_sha = None
        evidence = build_execution_evidence(
            metrics=metrics, lane=config.execution_mode, date_from=args.date_from,
            date_to=args.date_to, data_dir=args.data_dir, git_sha=git_sha,
            strategy_yaml_sha256=_strategy_yaml_sha256_at_load,
            feed_bracket_quotes=_feed_bracket_quotes,
            prob_fill_on_limit=_effective_limit_probability(args, limit_fill_rule),
            prob_slippage=args.prob_slippage,
            fill_model_seed=args.fill_model_seed, latency_ms=args.latency_ms,
            insert_latency_ms=args.insert_latency_ms, cancel_latency_ms=args.cancel_latency_ms,
            slippage_pct=args.slippage_pct, maker_fees_pct=args.maker_fees_pct,
            fees_pct=args.fees_pct, data_quality=read_data_quality_report(args.data_quality_report),
        )
        if depth_provider is not None:
            evidence["depth_provider"] = depth_provider
        evidence.update(depth_metadata)
        write_execution_evidence(out_dir, evidence)
    except Exception as exc:
        logger.warning("Could not write execution evidence: %s", exc)
    _publish_fresh_child_completion(out_dir, fresh_fidelity_hash, native_gate_status["gate_status"] == "passed" and not native_gate_status.get("untested_gates") and not native_gate_status.get("failed_gates"))

    # ── Summary ───────────────────────────────────────────────────────────────
    m = metrics
    print(f"\n{'='*60}")
    print(f"RTB-Flow Nautilus Backtester — Result")
    print(f"{'='*60}")
    print(f"  Strategy:      {args.strategy}")
    print(f"  Period:        {args.date_from} -> {args.date_to}")
    print(f"  Execution:     {config.execution_mode}")
    if depth_provider is not None:
        print(f"  Depth provider: {_depth_provider_description(depth_provider)}")
    if depth_metadata:
        print(f"  {_describe_depth_profile(depth_metadata)}")
    if _days_missing_list:
        print(
            f"  Coverage:      {_days_covered_count}/{_days_requested_total} day(s) "
            f"(PARTIAL — {len(_days_missing_list)} day(s) missing: "
            f"{_days_missing_list[:3]}{'...' if len(_days_missing_list) > 3 else ''})"
        )
    print(f"  Trades:        {m.get('total_trades', 0)}")
    print(f"  Win Rate:      {m.get('win_rate', 0):.1f}%")
    print(f"  Profit Factor: {m.get('profit_factor', 0):.2f}")
    pnl = m.get("total_pnl", 0)
    pnl_pct = m.get("total_pnl_pct", 0)
    print(f"  PnL Net:       ${pnl:+,.2f}  ({pnl_pct:+.1f}%)")
    _hc = m.get("execution_haircut") if config.execution_mode == "nautilus_trade_fill" else None
    if _hc:
        print(
            f"  PnL (haircut): ${m.get('total_pnl_haircut', pnl):+,.2f}  "
            f"({m.get('total_pnl_pct_haircut', pnl_pct):+.1f}%) -- "
            f"{_hc['per_side_pct']:.3f}%/side ({_hc['roundtrip_bps']:.1f} bps RT) "
            f"cost ${_hc['cost_usdt']:,.2f} [fitness/ranking only]"
        )
    max_dd = m.get("max_drawdown_pct", 0)
    sharpe = m.get("sharpe_ratio", 0)
    print(f"  Max Drawdown:  {max_dd:.1f}%")
    print(f"  Sharpe:        {sharpe:.2f}")
    validation = m.get("validation_status", plan.validation_status)
    if validation != "VALIDATED":
        print(f"  Validation:    ⚠ {validation}")
    if m.get("is_promotable", plan.is_promotable) is False:
        trust_tiers = ", ".join(plan.actor_trust_tiers) or "coverage not VALIDATED"
        print(f"  Promotable:    ⚠ NO — SCREENING-tier actor(s): {trust_tiers}")
    coverage_data = m.get("indicator_coverage", {})
    if coverage_data.get("unsupported_indicators"):
        print(f"  Unsupported:   {', '.join(coverage_data['unsupported_indicators'])}")
    print(f"\n  Output:        {out_dir}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    main()
