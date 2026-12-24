#!/usr/bin/env python3
"""Compare one paper session (snapshot + log) against a fresh Replay (S9 / T7a).

Subcommands:
  prepare-data  assemble a private Replay data dir cut to the session span
  run-replay    run a fresh Replay Nautilus with evaluation trace capture
  compare       compare paper artifacts vs Replay artifacts (+ optional run-replay)

Deterministic: output JSON/Markdown depend only on the input artifacts and the
declared tolerances; no wall-clock enters the comparison.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from backend_nautilus.analysis.paper_replay.compare import compare_sessions, render_markdown
from backend_nautilus.analysis.paper_replay.data import main as prepare_data_main
from backend_nautilus.analysis.paper_replay.paper import parse_paper_session
from backend_nautilus.analysis.paper_replay.replay_trace import run_traced_replay
from backend_nautilus.analysis.paper_replay.trace import parse_replay_session


def _replay_argv(args: argparse.Namespace) -> list[str]:
    argv = [
        "--strategy", args.replay_strategy,
        "--from", args.replay_from,
        "--to", args.replay_to,
        "--strategies-dir", args.replay_strategies_dir,
        "--data-dir", args.replay_data_dir,
        "--output", args.replay_output_dir,
        "--capital", str(args.replay_capital),
        "--leverage", str(args.replay_leverage),
        "--fees-pct", str(args.replay_fees_pct),
        "--maker-fees-pct", str(args.replay_maker_fees_pct),
        "--execution-mode", "nautilus_trade_fill",
    ]
    if args.replay_max_ticks:
        argv.extend(["--max-ticks", str(args.replay_max_ticks)])
    if args.replay_verbose:
        argv.append("--verbose")
    return argv


def _add_replay_args(p: argparse.ArgumentParser, *, include_output: bool = True) -> None:
    p.add_argument("--replay-strategy", default="paper_l2_smoke")
    p.add_argument("--replay-from", default=None)
    p.add_argument("--replay-to", default=None)
    p.add_argument("--replay-strategies-dir", default=None)
    p.add_argument("--replay-data-dir", default=None)
    if include_output:
        p.add_argument("--replay-output-dir", default=None)
    p.add_argument("--replay-capital", type=float, default=500.0)
    p.add_argument("--replay-leverage", type=int, default=5)
    p.add_argument("--replay-fees-pct", type=float, default=0.055)
    p.add_argument("--replay-maker-fees-pct", type=float, default=0.02)
    p.add_argument("--replay-max-ticks", type=int, default=0)
    p.add_argument("--replay-span-start-ms", type=int, default=None)
    p.add_argument("--replay-span-end-ms", type=int, default=None)
    p.add_argument("--replay-verbose", action="store_true")


def _cmd_compare(args: argparse.Namespace) -> int:
    if args.run_replay:
        required = {
            "--replay-from": args.replay_from,
            "--replay-to": args.replay_to,
            "--replay-strategies-dir": args.replay_strategies_dir,
            "--replay-data-dir": args.replay_data_dir,
            "--replay-output-dir": args.replay_output_dir,
            "--replay-trace": args.replay_trace,
        }
        missing = [key for key, value in required.items() if not value]
        if missing:
            print("Error: --run-replay requires " + ", ".join(missing), file=sys.stderr)
            return 2
        code = run_traced_replay(
            _replay_argv(args), args.replay_trace,
            span_start_ms=args.replay_span_start_ms,
            span_end_ms=args.replay_span_end_ms,
        )
        if code != 0:
            print(f"Error: traced Replay failed with exit code {code}", file=sys.stderr)
            return code

    if not args.replay_output_dir:
        print("Error: --replay-output-dir is required", file=sys.stderr)
        return 2
    paper = parse_paper_session(args.paper_log, args.paper_snapshot)
    replay = parse_replay_session(args.replay_output_dir, args.replay_trace)
    result = compare_sessions(
        paper, replay,
        decision_tolerance_ms=args.decision_tolerance_ms,
        trade_tolerance_ms=args.trade_tolerance_ms,
    )
    if args.output_json:
        os.makedirs(os.path.dirname(os.path.abspath(args.output_json)) or ".", exist_ok=True)
        with open(args.output_json, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=2, sort_keys=True, ensure_ascii=False)
            fh.write("\n")
    md = render_markdown(result)
    if args.output_md:
        os.makedirs(os.path.dirname(os.path.abspath(args.output_md)) or ".", exist_ok=True)
        with open(args.output_md, "w", encoding="utf-8") as fh:
            fh.write(md)
    print(md)
    return 0


def main(argv: list[str] | None = None) -> int:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(
                ctypes.windll.kernel32.GetCurrentProcess(), 0x4000,  # BELOW_NORMAL
            )
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="Paper-session vs fresh-Replay comparator")
    sub = parser.add_subparsers(dest="command", required=True)

    p_data = sub.add_parser("prepare-data", help="Assemble private Replay data cut to a span")
    p_data.add_argument("--source-data-dir", required=True)
    p_data.add_argument("--replay-data-dir", required=True)
    p_data.add_argument("--symbol", default="btcusdt")
    p_data.add_argument("--start-ms", type=int, required=True)
    p_data.add_argument("--end-ms", type=int, required=True)
    p_data.add_argument("--no-links", action="store_true")
    p_data.add_argument("--overwrite", action="store_true")

    p_run = sub.add_parser("run-replay", help="Run a fresh Replay with trace capture")
    _add_replay_args(p_run)
    p_run.add_argument("--replay-trace", required=True)

    p_cmp = sub.add_parser("compare", help="Compare paper artifacts with Replay output")
    p_cmp.add_argument("--paper-log", required=True)
    p_cmp.add_argument("--paper-snapshot", required=True)
    p_cmp.add_argument("--replay-output-dir", "--replay-dir", dest="replay_output_dir", default=None)
    p_cmp.add_argument("--replay-trace", default=None)
    p_cmp.add_argument("--output-json", default=None)
    p_cmp.add_argument("--output-md", default=None)
    p_cmp.add_argument("--decision-tolerance-ms", type=int, default=1000)
    p_cmp.add_argument("--trade-tolerance-ms", type=int, default=1000)
    p_cmp.add_argument("--run-replay", action="store_true")
    _add_replay_args(p_cmp, include_output=False)

    args = parser.parse_args(argv)
    if args.command == "prepare-data":
        data_argv = [
            "--source-data-dir", args.source_data_dir,
            "--replay-data-dir", args.replay_data_dir,
            "--symbol", args.symbol,
            "--start-ms", str(args.start_ms),
            "--end-ms", str(args.end_ms),
        ]
        if args.no_links:
            data_argv.append("--no-links")
        if args.overwrite:
            data_argv.append("--overwrite")
        return prepare_data_main(data_argv)
    if args.command == "run-replay":
        required = ["replay_from", "replay_to", "replay_strategies_dir", "replay_data_dir", "replay_output_dir"]
        missing = [name for name in required if not getattr(args, name)]
        if missing:
            print("Error: missing --" + ", --".join(x.replace("_", "-") for x in missing), file=sys.stderr)
            return 2
        return run_traced_replay(
            _replay_argv(args), args.replay_trace,
            span_start_ms=args.replay_span_start_ms,
            span_end_ms=args.replay_span_end_ms,
        )
    if args.command == "compare":
        return _cmd_compare(args)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    sys.exit(main())
