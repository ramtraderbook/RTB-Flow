"""Latency stress sweep for promotion-grade Nautilus replays.

The zero-latency baseline of RTB-Flow is OPTIMISTIC: a signal fired at sim-time T
submits an order the SimulatedExchange matches at T, as if the wire had no delay
and the triggering liquidity were still there. A scalping/intraday edge that only
survives at latency 0 is a mirage that dies on real fills.

This helper re-runs ONE finalist strategy over ONE window across a sweep of base
network latencies (default 0/30/80 ms), all as fresh native ``nautilus_trade_fill``
replays with NO cache, then reports how the edge degrades versus the zero-latency
baseline. It is a promotion instrument, not a screening tool.

Fidelity invariants enforced here:
  * Never passes a cache flag — every cell is a fresh replay (``cache_source=none``).
  * Asserts each cell is ``result_class=VALIDATED`` with ``gate_status=passed``;
    a cell that is not promotable is surfaced, never silently averaged in.
  * Latency applies ONLY to the replay venue (handled by run_backtest_nautilus.py);
    the Cribado cache is never touched.

Usage:
    .venv-nautilus/Scripts/python.exe scripts/latency_stress_sweep.py \
        --strategy 05142026_test_generator_manual_vah_position_only \
        --from 2026-03-02 --to 2026-03-04 \
        --latencies 0,30,80

Output (under --output-base, default results/latency_stress/<strategy>_<from>_<to>):
    lat_<ms>/metrics.json   per-cell raw backtester output
    summary.json            machine-readable degradation table (written incrementally)
    SUMMARY.md              human-readable degradation table + promotion verdict
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# Repo root = parent of this scripts/ directory.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.campaign.maker_replay import maker_metrics, maker_replay_argv  # noqa: E402

DEFAULT_PYTHON = ROOT / ".venv-nautilus" / "Scripts" / "python.exe"
RUNNER = ROOT / "scripts" / "run_backtest_nautilus.py"
DEFAULT_STRATEGIES_DIR = ROOT / "backend" / "signals" / "strategies"


def _resolve_strategy_yaml_path(strategy_name: str, strategies_dir: Optional[Path] = None) -> Optional[Path]:
    """Return the strategy YAML path for `strategy_name`, or `None` if absent.

    Checks `.yaml` then `.yml` under `DEFAULT_STRATEGIES_DIR`, mirroring
    `run_live_nautilus.py::_find_strategy_file`'s extension-preference order.
    """
    for ext in (".yaml", ".yml"):
        candidate = (strategies_dir or DEFAULT_STRATEGIES_DIR) / f"{strategy_name}{ext}"
        if candidate.is_file():
            return candidate
    return None


def _sha256_file(path: Path) -> Optional[str]:
    """Return the hex sha256 digest of `path`'s bytes, or `None` if unreadable."""
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None

# Promotion policy (calibrated against empirical sweeps; see docs/STRATEGY_PROMOTION_WORKFLOW.md).
# A finalist FAILS the latency gate when, at the conservative latency tier, any of:
#   * net PnL flips from positive to <= 0 (sign flip), OR
#   * PnL retention drops below RETENTION_MIN of the zero-latency baseline.
CONSERVATIVE_TIER_MS = 50.0  # tier at/above which the gate is judged (interpolated to nearest run)
RETENTION_MIN = 0.50         # keep >= 50% of zero-latency net PnL at the conservative tier


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Latency stress sweep over a single finalist strategy (fresh native replay, no cache).",
    )
    p.add_argument("--strategy", required=True, help="Strategy name (YAML stem).")
    p.add_argument("--strategies-dir", default=None, help="Directory containing the strategy YAML (forwarded to Replay).")
    p.add_argument("--from", dest="date_from", required=True, help="Start date YYYY-MM-DD.")
    p.add_argument("--to", dest="date_to", required=True, help="End date YYYY-MM-DD.")
    p.add_argument(
        "--latencies",
        default="0,30,80",
        help="Comma-separated base latencies in ms. MUST include 0 (the baseline). Default: 0,30,80",
    )
    p.add_argument("--capital", type=float, default=None, help="Override capital (passthrough).")
    p.add_argument("--leverage", type=int, default=None, help="Override leverage (passthrough).")
    p.add_argument(
        "--output-base",
        default=None,
        help="Base output dir. Default: results/latency_stress/<strategy>_<from>_<to>.",
    )
    p.add_argument(
        "--python",
        default=str(DEFAULT_PYTHON),
        help="Python interpreter for the backtester (must have nautilus_trader).",
    )
    p.add_argument(
        "--skip-existing",
        action="store_true",
        help="Reuse a cell whose metrics.json already exists (idempotent reruns).",
    )
    p.add_argument(
        "--native-bracket-exits",
        dest="native_bracket_exits",
        action="store_true",
        help="Stress the native intrabar SL/TP exit path (Option A) instead of the "
             "bar_close_heuristic. Bracket exits are latency-sensitive, so this is the "
             "sweep that actually exercises the exit path. Output dir gets a _bracket suffix.",
    )
    return p.parse_args()


def _maker_cell_argv(args: argparse.Namespace) -> list[str]:
    strategies_dir = getattr(args, 'strategies_dir', None)
    path = _resolve_strategy_yaml_path(args.strategy, Path(strategies_dir) if strategies_dir else None)
    return maker_replay_argv(path.read_bytes()) if path is not None else []


def _maker_cell_mismatch(args, metrics):
    if not (flags := _maker_cell_argv(args)):
        return None
    if metrics.get('limit_fill_rule') != flags[-1]:
        return f"limit_fill_rule must be {flags[-1]} for maker latency sweep"
    latency = metrics.get('latency_model_ms')
    if not isinstance(latency, dict) or latency.get('insert') != 0 or latency.get('cancel') != 0:
        return 'maker latency sweep requires common base latency with zero extra insert/cancel delay'
    return None


def _run_cell(args: argparse.Namespace, latency_ms: float, out_dir: Path) -> None:
    """Run one fresh native replay at the given base latency. No cache, ever."""
    cmd = [
        args.python,
        str(RUNNER),
        "--strategy", args.strategy,
        "--from", args.date_from,
        "--to", args.date_to,
        "--execution-mode", "nautilus_trade_fill",
        "--latency-ms", str(latency_ms),
        "--output", str(out_dir),
    ]
    # ADR-0008 flip: the CLI now defaults to native_bracket_exits=True (tick-level
    # intrabar SL/TP fills) unless --legacy-bar-exits is passed. This sweep's
    # baseline arm (args.native_bracket_exits=False) is meant to stress the OLD
    # bar_close_heuristic exit path — passing no flags post-flip would silently
    # run the bracket path instead and desync from `expected_exit` below. Make
    # both arms explicit: bracket arm affirms --native-bracket-exits (no-op vs.
    # the default, kept for clarity/back-compat), heuristic arm opts OUT via
    # --legacy-bar-exits so it actually gets bar_close_heuristic fills.
    if args.native_bracket_exits:
        cmd.append("--native-bracket-exits")
    else:
        cmd.append("--legacy-bar-exits")
    if getattr(args, "strategies_dir", None) is not None:
        cmd += ["--strategies-dir", args.strategies_dir]
    if args.capital is not None:
        cmd += ["--capital", str(args.capital)]
    if args.leverage is not None:
        cmd += ["--leverage", str(args.leverage)]
    # --latency-ms applies symmetrically; no extra insert/cancel delays.
    cmd += _maker_cell_argv(args)

    print(f"[sweep] latency={latency_ms}ms -> {out_dir}", flush=True)
    # Inherit stdout/stderr so the operator sees backtester progress live.
    result = subprocess.run(cmd, cwd=str(ROOT))
    if result.returncode != 0:
        raise RuntimeError(f"backtester exited {result.returncode} for latency {latency_ms}ms")


def _lat_dir_name(lm: float) -> str:
    """Directory-safe, LOSSLESS name for a latency cell.

    Integer latencies keep the historical ``lat_<ms>`` form (e.g. 30 -> ``lat_30``).
    Fractional latencies (e.g. 30.1 vs 30.9) must not collapse to the same directory
    via ``int()`` truncation, or one cell silently overwrites/reuses the other. The
    dot is replaced with an underscore so the name stays filesystem-safe while
    remaining a lossless, round-trippable encoding of the requested latency.
    """
    if lm == int(lm):
        return f"lat_{int(lm)}"
    s = f"{lm:g}".replace(".", "_").replace("-", "neg")
    return f"lat_{s}"


def _load_metrics(out_dir: Path) -> dict[str, Any]:
    return json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))


def _fingerprint_mismatch(args: argparse.Namespace, latency_ms: float, m: dict[str, Any]) -> Optional[str]:
    """Validate a reused (--skip-existing) metrics.json actually matches the requested cell.

    Everything recorded that could silently make a stale cell look valid (latency
    tier, execution mode, exit model, requested window length, exact date window,
    strategy, capital, leverage) IS checked. Fields that older metrics.json files may
    not have recorded (strategy/capital/date_from/date_to/leverage) are checked only
    when present, so a missing field is skipped gracefully instead of raising. Returns
    a human-readable mismatch reason, or None if OK.
    """
    lat = m.get("latency_model_ms") or {}
    got_latency = lat.get("base")
    if got_latency is None or float(got_latency) != float(latency_ms):
        return f"latency_model_ms.base={got_latency!r} != requested {latency_ms}ms"

    expected_exec = "nautilus_trade_fill"
    got_exec = m.get("execution_mode")
    if got_exec != expected_exec:
        return f"execution_mode={got_exec!r} != expected {expected_exec!r}"

    expected_exit = "native_bracket" if args.native_bracket_exits else "bar_close_heuristic"
    got_exit = m.get("exit_model")
    if got_exit != expected_exit:
        return f"exit_model={got_exit!r} != expected {expected_exit!r}"

    days_requested = m.get("days_requested")
    if days_requested is not None:
        expected_days = len(_date_span(args.date_from, args.date_to))
        if int(days_requested) != expected_days:
            return f"days_requested={days_requested!r} != expected {expected_days} (window {args.date_from}..{args.date_to})"

    # strategy name — checked when present (older metrics.json files may predate this field).
    got_strategy = m.get("strategy")
    if got_strategy is not None and got_strategy != args.strategy:
        return f"strategy={got_strategy!r} != requested {args.strategy!r}"

    # exact date window — checked when present. days_requested alone only catches a
    # window of a DIFFERENT LENGTH; a shifted window of the same length (e.g.
    # 2026-03-01..02 reused for a request of 2026-03-05..06) would pass that check
    # silently, so the exact bounds are validated too when recorded.
    got_date_from = m.get("date_from")
    got_date_to = m.get("date_to")
    if got_date_from is not None and got_date_from != args.date_from:
        return f"date_from={got_date_from!r} != requested {args.date_from!r}"
    if got_date_to is not None and got_date_to != args.date_to:
        return f"date_to={got_date_to!r} != requested {args.date_to!r}"

    # capital — checked when present and when the caller requested an explicit capital.
    got_capital = m.get("capital")
    if got_capital is not None and args.capital is not None:
        if float(got_capital) != float(args.capital):
            return f"capital={got_capital!r} != requested {args.capital}"

    # leverage is not recorded by every metrics.json today; only check it when present
    # so old/valid reuses without the field don't spuriously fail.
    got_leverage = m.get("leverage")
    if got_leverage is not None and args.leverage is not None:
        if int(got_leverage) != int(args.leverage):
            return f"leverage={got_leverage!r} != requested {args.leverage}"

    return _maker_cell_mismatch(args, m)


def _date_span(date_from: str, date_to: str) -> list[str]:
    """Inclusive list of ISO date strings between date_from and date_to."""
    from datetime import date, timedelta

    start = date.fromisoformat(date_from)
    end = date.fromisoformat(date_to)
    out: list[str] = []
    d = start
    while d <= end:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _cell_view(latency_ms: float, m: dict[str, Any]) -> dict[str, Any]:
    """Extract the promotion-relevant fields plus fidelity guardrails from a cell."""
    eq = m.get("execution_quality", {}) or {}
    lat = m.get("latency_model_ms", {}) or {}
    return {
        "latency_ms": latency_ms,
        "latency_applied": lat.get("base", 0.0),
        "total_pnl": m.get("total_pnl"),
        "total_pnl_pct": m.get("total_pnl_pct"),
        "total_trades": m.get("total_trades"),
        "win_rate": m.get("win_rate"),
        "profit_factor": m.get("profit_factor"),
        "sharpe_ratio": m.get("sharpe_ratio"),
        "max_drawdown_pct": m.get("max_drawdown_pct"),
        "avg_roundtrip_slippage_bps": eq.get("avg_roundtrip_slippage_bps"),
        # Fidelity guardrails — a cell that fails these is NOT promotable evidence.
        "result_class": m.get("result_class"),
        "cache_source": m.get("cache_source"),
        "gate_status": m.get("gate_status"),
        **maker_metrics(m),
    }


def _is_promotable(cell: dict[str, Any]) -> bool:
    return (
        cell.get("result_class") == "VALIDATED"
        and cell.get("cache_source") == "none"
        and cell.get("gate_status") == "passed"
    )


def _degradation(base: dict[str, Any], cell: dict[str, Any]) -> dict[str, Any]:
    """Degradation of a latency cell versus the zero-latency baseline."""
    base_pnl = base.get("total_pnl") or 0.0
    cell_pnl = cell.get("total_pnl") or 0.0
    retention = (cell_pnl / base_pnl) if base_pnl not in (0, 0.0) else None
    return {
        "pnl_pct_points_delta": _sub(cell.get("total_pnl_pct"), base.get("total_pnl_pct")),
        "pnl_retention": retention,
        "win_rate_delta": _sub(cell.get("win_rate"), base.get("win_rate")),
        "trade_count_delta": _sub(cell.get("total_trades"), base.get("total_trades")),
        "sharpe_delta": _sub(cell.get("sharpe_ratio"), base.get("sharpe_ratio")),
        "pf_delta": _sub(cell.get("profit_factor"), base.get("profit_factor")),
        "sign_flip": (base_pnl > 0) and (cell_pnl <= 0),
    }


def _sub(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None:
        return None
    return a - b


def _verdict(base: dict[str, Any], cells: list[dict[str, Any]], degr: dict[float, dict[str, Any]]) -> dict[str, Any]:
    """Promotion verdict judged at the conservative tier (nearest run >= CONSERVATIVE_TIER_MS)."""
    # Zero-trade baseline: there is no edge to stress, so the sweep is INCONCLUSIVE.
    # Reporting a PASS here would be a lie — a strategy that never fires cannot be
    # "latency-robust". The caller must pick a window/strategy that actually trades.
    if not (base.get("total_trades") or 0):
        return {
            "judged_tier_ms": None,
            "note": "baseline produced 0 trades — sweep is INCONCLUSIVE (no edge to stress)",
            "retention_min_policy": RETENTION_MIN,
            "passes_latency_gate": None,
            "inconclusive": True,
            "fail_reasons": ["zero baseline trades — choose a window/strategy that trades"],
        }

    # Non-positive baseline (breakeven or negative net PnL, even with trades): PnL
    # retention is undefined/meaningless when there is no positive edge to retain.
    # Reporting a PASS here would be a lie — there is nothing to degrade FROM.
    base_pnl = base.get("total_pnl") or 0.0
    if base_pnl <= 0:
        return {
            "judged_tier_ms": None,
            "note": f"baseline net PnL is <= 0 ({base_pnl}) — sweep is INCONCLUSIVE (no positive edge to stress)",
            "retention_min_policy": RETENTION_MIN,
            "passes_latency_gate": None,
            "inconclusive": True,
            "fail_reasons": ["non-positive baseline PnL — choose a window/strategy with a positive zero-latency edge"],
        }

    tiers = sorted(c["latency_ms"] for c in cells if c["latency_ms"] >= CONSERVATIVE_TIER_MS)
    if not tiers:
        # No cell at/above the conservative tier — judge at the highest available latency.
        non_zero = sorted(c["latency_ms"] for c in cells if c["latency_ms"] > 0)
        tier = non_zero[-1] if non_zero else 0.0
        note = f"no cell >= {CONSERVATIVE_TIER_MS}ms; judged at highest run ({tier}ms)"
    else:
        tier = tiers[0]
        note = f"judged at conservative tier {tier}ms"

    d = degr.get(tier, {})
    reasons: list[str] = []
    if d.get("sign_flip"):
        reasons.append(f"net PnL flips to <= 0 at {tier}ms")
    retention = d.get("pnl_retention")
    if retention is not None and retention < RETENTION_MIN:
        reasons.append(f"PnL retention {retention:.2%} < {RETENTION_MIN:.0%} at {tier}ms")

    not_promotable = [c["latency_ms"] for c in cells if not _is_promotable(c)]
    if not_promotable:
        reasons.append(f"non-promotable cells (result_class/gate/cache): {not_promotable}")

    return {
        "judged_tier_ms": tier,
        "note": note,
        "retention_min_policy": RETENTION_MIN,
        "passes_latency_gate": len(reasons) == 0,
        "inconclusive": False,
        "fail_reasons": reasons,
    }


def _write_summary(base_dir: Path, meta: dict[str, Any], cells: list[dict[str, Any]],
                   degr: dict[float, dict[str, Any]], verdict: Optional[dict[str, Any]],
                   *, atomic: bool = False) -> None:
    summary = {"meta": meta, "cells": cells, "degradation": {str(k): v for k, v in degr.items()}, "verdict": verdict}
    if atomic:
        # Publish the gate-visible file last; a failed markdown write must not
        # leave a receipt behind. The temporary name is not a gate glob match.
        (base_dir / "SUMMARY.md").write_text(_render_md(meta, cells, degr, verdict), encoding="utf-8")
        temporary = base_dir / "summary.json.tmp"
        try:
            temporary.write_text(json.dumps(summary, indent=2), encoding="utf-8")
            temporary.replace(base_dir / "summary.json")
        finally:
            temporary.unlink(missing_ok=True)
    else:
        (base_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        (base_dir / "SUMMARY.md").write_text(_render_md(meta, cells, degr, verdict), encoding="utf-8")


def _fmt(v: Any, spec: str = "") -> str:
    if v is None:
        return "—"
    if spec:
        try:
            return format(v, spec)
        except (ValueError, TypeError):
            return str(v)
    return str(v)


def _render_md(meta: dict[str, Any], cells: list[dict[str, Any]],
               degr: dict[float, dict[str, Any]], verdict: Optional[dict[str, Any]]) -> str:
    lines = [
        f"# Latency Stress Sweep — {meta['strategy']}",
        "",
        f"- Window: {meta['date_from']} → {meta['date_to']}",
        f"- Execution: nautilus_trade_fill (fresh replay, no cache)",
        f"- Exit model: {meta.get('exit_model', 'bar_close_heuristic')}",
        f"- Latencies (ms): {meta['latencies']}",
        "",
        "## Absolute metrics per latency",
        "",
        "| latency (ms) | trades | PnL % | win rate % | PF | Sharpe | maxDD % | roundtrip slip (bps) | promotable |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for c in cells:
        lines.append(
            f"| {_fmt(c['latency_ms'], '.0f')} | {_fmt(c['total_trades'])} | "
            f"{_fmt(c['total_pnl_pct'], '.2f')} | {_fmt(c['win_rate'], '.1f')} | "
            f"{_fmt(c['profit_factor'], '.2f')} | {_fmt(c['sharpe_ratio'], '.2f')} | "
            f"{_fmt(c['max_drawdown_pct'], '.2f')} | {_fmt(c['avg_roundtrip_slippage_bps'], '.2f')} | "
            f"{'yes' if _is_promotable(c) else 'NO'} |"
        )
    lines += [
        "",
        "## Degradation vs zero-latency baseline",
        "",
        "| latency (ms) | ΔPnL (pp) | PnL retention | Δwin rate (pp) | Δtrades | ΔSharpe | sign flip |",
        "|---|---|---|---|---|---|---|",
    ]
    for c in cells:
        lm = c["latency_ms"]
        if lm == 0:
            continue
        d = degr.get(lm, {})
        ret = d.get("pnl_retention")
        lines.append(
            f"| {_fmt(lm, '.0f')} | {_fmt(d.get('pnl_pct_points_delta'), '+.2f')} | "
            f"{(format(ret, '.1%') if ret is not None else '—')} | "
            f"{_fmt(d.get('win_rate_delta'), '+.1f')} | {_fmt(d.get('trade_count_delta'), '+.0f')} | "
            f"{_fmt(d.get('sharpe_delta'), '+.2f')} | {'YES' if d.get('sign_flip') else 'no'} |"
        )
    if verdict is not None:
        passes = verdict["passes_latency_gate"]
        gate_label = "INCONCLUSIVE" if passes is None else ("YES" if passes else "NO")
        lines += [
            "",
            "## Promotion verdict",
            "",
            f"- {verdict['note']}",
            f"- Policy: keep ≥ {verdict['retention_min_policy']:.0%} of zero-latency net PnL and no sign flip.",
            f"- **Passes latency gate: {gate_label}**",
        ]
        for r in verdict["fail_reasons"]:
            lines.append(f"  - ✗ {r}")
    lines.append("")
    return "\n".join(lines)


def _exit_code_for_verdict(verdict: Optional[dict[str, Any]]) -> int:
    """Map a promotion verdict to the process exit code: PASS=0, FAIL=1, INCONCLUSIVE=3."""
    passes = verdict.get("passes_latency_gate") if verdict is not None else None
    if passes is None:
        return 3
    if passes is False:
        return 1
    return 0


def main() -> int:
    # Windows consoles default to cp1252; the SUMMARY.md echo contains non-ASCII
    # (→, ≥). Force UTF-8 stdout so the final print never crashes after the runs.
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    args = _parse_args()
    if args.strategies_dir and not Path(args.strategies_dir).is_dir():
        print(f"ERROR: --strategies-dir is not a directory: {args.strategies_dir}", file=sys.stderr)
        return 2
    if args.strategies_dir and (args.skip_existing or not _resolve_strategy_yaml_path(args.strategy, Path(args.strategies_dir))):
        print("ERROR: --strategies-dir requires an existing YAML and cannot be combined with --skip-existing.", file=sys.stderr)
        return 2
    latencies = [float(x.strip()) for x in args.latencies.split(",") if x.strip() != ""]
    if 0.0 not in latencies:
        print("ERROR: --latencies must include 0 (the zero-latency baseline).", file=sys.stderr)
        return 2
    if not any(lm > 0.0 for lm in latencies):
        print(
            "ERROR: --latencies must include at least one latency > 0 — a sweep with "
            "only 0 tests no latency and cannot emit a promotion verdict.",
            file=sys.stderr,
        )
        return 2
    if not any(lm >= CONSERVATIVE_TIER_MS for lm in latencies):
        # JD Round 3 G1.2: without this, e.g. --latencies 0,30 would silently
        # judge the verdict at 30ms ("no cell >= 50ms; judged at highest run")
        # and could emit a PASS on evidence weaker than the conservative tier
        # policy actually requires. Fail loud instead of judging at a lower
        # tier — a promotion-grade PASS must never be quietly downgraded.
        print(
            f"ERROR: --latencies must include at least one latency >= "
            f"{CONSERVATIVE_TIER_MS:.0f}ms (CONSERVATIVE_TIER_MS) — a sweep judged "
            "entirely below the conservative tier cannot emit a trustworthy "
            "promotion verdict.",
            file=sys.stderr,
        )
        return 2
    latencies = sorted(set(latencies))

    if args.strategies_dir:
        args.strategies_dir = str(Path(args.strategies_dir).resolve())

    suffix = "_bracket" if args.native_bracket_exits else ""
    base_dir = Path(args.output_base) if args.output_base else (
        ROOT / "results" / "latency_stress" / f"{args.strategy}_{args.date_from}_{args.date_to}{suffix}"
    )
    base_dir.mkdir(parents=True, exist_ok=True)

    _strategy_yaml_path = _resolve_strategy_yaml_path(args.strategy, Path(args.strategies_dir) if args.strategies_dir else None)
    meta = {
        "strategy": args.strategy,
        "date_from": args.date_from,
        "date_to": args.date_to,
        "latencies": latencies,
        "execution_mode": "nautilus_trade_fill",
        "exit_model": "native_bracket" if args.native_bracket_exits else "bar_close_heuristic",
        "cache": "none",
        # R3 hardening: wall-clock "receipt produced at" timestamp, consumed by
        # run_live_nautilus.py::_check_latency_receipt for the paper-lane expiry
        # gate (preferred over the file's mtime, which is trivially reset by
        # touch/git checkout/copy). This is an analysis/receipt artifact, NOT a
        # backtest golden -- a wall-clock value here carries no determinism risk.
        "generated_at": datetime.now(timezone.utc).isoformat(),
        # R4 hardening (R-05): content-binds this receipt to the EXACT strategy
        # YAML bytes it was run against, consumed by
        # run_live_nautilus.py::_check_latency_receipt to reject a receipt whose
        # strategy was edited after the sweep ran (post-sweep YAML edits used to
        # silently keep validating under the OLD, unedited config). `None` when
        # the YAML could not be found/read at sweep time -- the gate treats a
        # missing hash the same as a pre-R4 receipt (back-compat, no rejection).
        "strategy_yaml_sha256": _sha256_file(_strategy_yaml_path) if _strategy_yaml_path else None,
    }

    if args.strategies_dir and not meta["strategy_yaml_sha256"]:
        print("ERROR: staged strategy YAML unavailable.", file=sys.stderr)
        return 2
    if args.strategies_dir:
        (base_dir / "summary.json").unlink(missing_ok=True)

    cells: list[dict[str, Any]] = []
    raw_by_lat: dict[float, dict[str, Any]] = {}
    for lm in latencies:
        out_dir = base_dir / _lat_dir_name(lm)
        metrics_path = out_dir / "metrics.json"
        reused = False
        if args.skip_existing and metrics_path.exists():
            existing = _load_metrics(out_dir)
            mismatch = _fingerprint_mismatch(args, lm, existing)
            if mismatch is None:
                print(f"[sweep] latency={lm}ms — reusing existing {metrics_path}", flush=True)
                reused = True
            else:
                print(
                    f"[sweep] latency={lm}ms — existing {metrics_path} does NOT match "
                    f"requested run ({mismatch}); re-running instead of reusing.",
                    flush=True,
                )
        if not reused:
            out_dir.mkdir(parents=True, exist_ok=True)
            _run_cell(args, lm, out_dir)
        if args.strategies_dir and _sha256_file(_strategy_yaml_path) != meta["strategy_yaml_sha256"]:
            print("ERROR: staged strategy YAML changed during the sweep; receipt not written.", file=sys.stderr)
            return 2
        m = _load_metrics(out_dir)
        if mismatch := _maker_cell_mismatch(args, m):
            print(f"ERROR: {mismatch}; receipt not written.", file=sys.stderr)
            return 2
        if args.strategies_dir and m.get("strategy_yaml_sha256") != meta["strategy_yaml_sha256"]:
            print("ERROR: replay strategy digest mismatch; receipt not written.", file=sys.stderr)
            return 2
        raw_by_lat[lm] = m
        cell = _cell_view(lm, m)
        cells.append(cell)
        if not _is_promotable(cell):
            print(f"[sweep] WARNING latency={lm}ms cell is NOT promotable "
                  f"(result_class={cell['result_class']}, cache_source={cell['cache_source']}, "
                  f"gate_status={cell['gate_status']})", flush=True)
        # Incremental summary write so an interrupted sweep keeps completed cells.
        base_cell = _cell_view(0.0, raw_by_lat[0.0]) if 0.0 in raw_by_lat else None
        degr = {c["latency_ms"]: _degradation(base_cell, c) for c in cells if c["latency_ms"] != 0} if base_cell else {}
        if not args.strategies_dir:
            _write_summary(base_dir, meta, cells, degr, None)

    base_cell = _cell_view(0.0, raw_by_lat[0.0])
    degr = {c["latency_ms"]: _degradation(base_cell, c) for c in cells if c["latency_ms"] != 0}
    verdict = _verdict(base_cell, cells, degr)
    if args.strategies_dir and any(not _is_promotable(c) for c in cells):
        verdict["passes_latency_gate"] = False
        verdict["inconclusive"] = False
        verdict["fail_reasons"].append("non-promotable replay cells")
    if args.strategies_dir:
        _write_summary(base_dir, meta, cells, degr, verdict, atomic=True)
    else:
        _write_summary(base_dir, meta, cells, degr, verdict)

    print("\n" + (base_dir / "SUMMARY.md").read_text(encoding="utf-8"), flush=True)
    print(f"[sweep] summary -> {base_dir / 'summary.json'}", flush=True)

    # Exit code reflects the promotion gate so CI/automation can trust it without
    # parsing SUMMARY.md: PASS=0, FAIL=1, INCONCLUSIVE=3.
    return _exit_code_for_verdict(verdict)


if __name__ == "__main__":
    raise SystemExit(main())
