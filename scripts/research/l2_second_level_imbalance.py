#!/usr/bin/env python
"""Preregistered Step A streaming measurement: DOM imbalance + rolling flow.

Read-only bucketed depth_snapshots + aggTrades streamed through the real
``DepthSnapshotActor`` and ``AggressiveOrderTrackerActor``. Never touches raw
L2. ``--count-only`` and ``--smoke-minutes`` compute no forward returns and can
be used on real data; full Step A computes forward returns per design day and
writes resumable JSON plus a short Markdown summary.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import json
import math
import os
from pathlib import Path
import shlex
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_OUT = Path("D:/RTB-Flow/results/l2_second_level")
PROG = "l2_second_level_imbalance.py"


def _parse_day(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"invalid day {value!r}; expected YYYY-MM-DD") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"invalid day {value!r}; expected YYYY-MM-DD")
    return parsed


def _days(args) -> list[str]:
    if args.day:
        if args.date_from is not None or args.date_to is not None:
            raise ValueError("use either --day or --from/--to, not both")
        return [_parse_day(item).isoformat() for item in args.day]
    if args.date_from is None or args.date_to is None:
        raise ValueError("--from and --to are required unless --day is given")
    start = _parse_day(args.date_from)
    end = _parse_day(args.date_to)
    if start > end:
        raise ValueError("--from must not be after --to")
    return [(start + timedelta(days=offset)).isoformat()
            for offset in range((end - start).days + 1)]


def _atomic_write_text(path: Path, text: str) -> None:
    temp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def _prepare_out(out: Path, data_dir: Path) -> Path:
    out = out.resolve()
    data_resolved = data_dir.resolve()
    if out == data_resolved or out.is_relative_to(data_resolved):
        raise ValueError(f"output cannot be inside the data directory: {out}")
    out.mkdir(parents=True, exist_ok=True)
    return out


def _config_by_id(config_id: str):
    from backend_nautilus.analysis.l2_second_level import core
    for config in core.CONFIGURATIONS:
        if config.config_id == config_id:
            return config
    raise ValueError(f"unknown configuration id: {config_id}")


def replay_commands(summary: dict, *, data_dir: Path, out: Path) -> list[str]:
    """Exact fresh Replay commands for selected config(s) over holdout days."""
    from backend_nautilus.analysis.l2_second_level import core
    config_ids = summary.get("selected_for_step_b") or []
    if not config_ids and summary.get("event_path_check_config"):
        config_ids = [summary["event_path_check_config"]]
    commands: list[str] = []
    for config_id in config_ids:
        config = _config_by_id(config_id)
        output = (out / f"replay_{config.config_id}_holdout").resolve()
        argv = [
            sys.executable, "-B", str(ROOT / "scripts" / "run_backtest_nautilus.py"),
            "--strategy", config.yaml_name,
            "--strategies-dir", str(ROOT / "backend" / "signals" / "research_strategies"),
            "--from", core.HOLDOUT_DAYS[0],
            "--to", core.HOLDOUT_DAYS[-1],
            "--data-dir", str(data_dir),
            "--execution-mode", "nautilus_trade_fill",
            "--fees-pct", "0.05",
            "--slippage-pct", "0.01",
            "--capital", "1000",
            "--leverage", "1",
            "--output", str(output),
        ]
        label = "config" if config_id in summary.get("selected_for_step_b", []) else "event-path check only"
        commands.append(f"# {label}: {config_id}\n" + " ".join(shlex.quote(part) for part in argv))
    return commands


def _count_only(args, days: list[str], data_dir: Path) -> int:
    from backend_nautilus.analysis.edge_scan.safety import (
        MemoryGuard, lower_priority, process_rss_bytes,
    )
    from backend_nautilus.analysis.l2_second_level.stream import stream_day

    lower_priority()
    with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
        for day in days:
            started = time.perf_counter()
            peak_rss = process_rss_bytes()
            last_check = [0.0]

            def safety_check() -> None:
                nonlocal peak_rss
                now = time.monotonic()
                if now - last_check[0] < 0.25:
                    return
                last_check[0] = now
                guard.check()
                peak_rss = max(peak_rss, process_rss_bytes())

            result = stream_day(data_dir, day, safety_check=safety_check)
            wall_s = time.perf_counter() - started
            peak_rss = max(peak_rss, process_rss_bytes())
            print(
                f"counts day={day} depth_rows={result['depth_rows']} "
                f"trade_rows={result['trade_rows']} "
                f"gaps={len(result['gap_intervals'])} "
                f"raw={json.dumps(result['raw_trigger_hits'], sort_keys=True)} "
                f"admitted={json.dumps(result['admitted_counts'], sort_keys=True)} "
                f"wall_s={wall_s:.2f} peak_rss_gib={peak_rss / 1024**3:.3f}",
                flush=True,
            )
    return 0


def _run_smoke(args, day: str, data_dir: Path) -> int:
    from backend_nautilus.analysis.edge_scan.safety import (
        MemoryGuard, lower_priority, process_rss_bytes,
    )
    from backend_nautilus.analysis.l2_second_level.stream import stream_day

    lower_priority()
    started = time.perf_counter()
    peak_rss = process_rss_bytes()
    with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
        last_check = [0.0]

        def safety_check() -> None:
            nonlocal peak_rss
            now = time.monotonic()
            if now - last_check[0] < 0.25:
                return
            last_check[0] = now
            guard.check()
            peak_rss = max(peak_rss, process_rss_bytes())

        result = stream_day(
            data_dir, day, max_minutes=args.smoke_minutes,
            safety_check=safety_check,
        )
        peak_rss = max(peak_rss, process_rss_bytes())
    wall_s = time.perf_counter() - started
    print(
        f"smoke day={day} minutes={args.smoke_minutes} "
        f"depth_rows={result['depth_rows']} trade_rows={result['trade_rows']} "
        f"wall_s={wall_s:.3f} "
        f"rows_per_s={(result['depth_rows'] + result['trade_rows']) / wall_s if wall_s > 0 else 0.0:.1f} "
        f"peak_rss_gib={peak_rss / 1024**3:.3f}"
    )
    return 0


def run(args) -> int:
    from backend_nautilus.analysis.edge_scan.safety import (
        InsufficientMemory, MemoryGuard, lower_priority, process_rss_bytes,
    )
    from backend_nautilus.analysis.l2_second_level import core
    from backend_nautilus.analysis.l2_second_level.stream import (
        day_bounds_ms, stream_day,
    )

    if not math.isfinite(args.min_free_ram_gb) or args.min_free_ram_gb <= 0:
        raise ValueError("--min-free-ram-gb must be positive finite")
    if not math.isfinite(args.max_rss_gb) or args.max_rss_gb <= 0:
        raise ValueError("--max-rss-gb must be positive finite")
    data_dir = args.data_dir.resolve()
    if not data_dir.is_dir():
        raise ValueError(f"--data-dir is not a directory: {data_dir}")
    if args.replay_commands_from is not None:
        summary = json.loads(Path(args.replay_commands_from).read_text(encoding="utf-8"))
        for command in replay_commands(summary, data_dir=data_dir, out=args.out):
            print(command)
        return 0
    days = _days(args)
    if args.smoke_minutes < 0:
        raise ValueError("--smoke-minutes must be non-negative")
    if args.smoke_minutes:
        if len(days) != 1:
            raise ValueError("--smoke-minutes requires exactly one day")
        return _run_smoke(args, days[0], data_dir)
    if args.count_only:
        return _count_only(args, days, data_dir)

    out = _prepare_out(args.out, data_dir)
    lower_priority()
    reports: dict[str, dict] = {}
    with MemoryGuard(args.min_free_ram_gb, args.max_rss_gb) as guard:
        for day in days:
            day_path = out / f"{day}.json"
            if day_path.is_file() and not args.force:
                try:
                    existing = json.loads(day_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    existing = None
                if (
                    isinstance(existing, dict)
                    and existing.get("schema_version") == core.SCHEMA_VERSION
                    and existing.get("study") == core.STUDY
                    and existing.get("day") == day
                ):
                    reports[day] = existing
                    print(f"{day} skipped (existing report)")
                    continue

            started = time.perf_counter()
            peak_rss = process_rss_bytes()
            last_check = [0.0]

            def safety_check() -> None:
                nonlocal peak_rss
                now = time.monotonic()
                if now - last_check[0] < 0.25:
                    return
                last_check[0] = now
                guard.check()
                peak_rss = max(peak_rss, process_rss_bytes())

            streamed = stream_day(data_dir, day, safety_check=safety_check)
            day_start_ms, _ = day_bounds_ms(day)
            report = core.build_day_report(
                day,
                streamed["admitted_by_key"],
                streamed["trade_ts_ms"],
                streamed["trade_prices"],
                streamed["gap_intervals"],
                day_ordinal=_parse_day(day).toordinal(),
                day_start_ms=day_start_ms,
                seed=core.BASELINE_SEED,
            )
            wall_s = time.perf_counter() - started
            peak_rss = max(peak_rss, process_rss_bytes())
            report.update({
                "depth_rows": int(streamed["depth_rows"]),
                "trade_rows": int(streamed["trade_rows"]),
                "gap_intervals": int(len(streamed["gap_intervals"])),
                "raw_trigger_hits": streamed["raw_trigger_hits"],
                "admitted_counts": streamed["admitted_counts"],
                "wall_time_s": float(wall_s),
                "peak_rss_bytes": int(peak_rss),
                "peak_rss_gib": float(peak_rss / 1024**3),
                "data_dir": str(data_dir),
                "costs": {
                    "taker_fee_bps_per_side": core.TAKER_FEE_BPS_PER_SIDE,
                    "slippage_bps_per_side": core.SLIPPAGE_BPS_PER_SIDE,
                    "roundtrip_cost_bps": core.ROUNDTRIP_COST_BPS,
                },
            })
            guard.check()
            _atomic_write_text(
                day_path, json.dumps(report, indent=2, sort_keys=True) + "\n",
            )
            reports[day] = report
            print(
                f"{day} done admitted={report['admitted_events']} "
                f"raw={json.dumps(report['raw_trigger_hits'], sort_keys=True)} "
                f"admitted_counts={json.dumps(report['admitted_counts'], sort_keys=True)} "
                f"depth_rows={report['depth_rows']} trade_rows={report['trade_rows']} "
                f"gaps={report['gap_intervals']} "
                f"wall_s={wall_s:.2f} peak_rss_gib={report['peak_rss_gib']:.3f}"
            )

        summary = core.summarize_days(
            [reports[day] for day in days], seed=core.BOOTSTRAP_SEED,
        )
        summary.update({
            "design_days": list(core.DESIGN_DAYS),
            "holdout_days": list(core.HOLDOUT_DAYS),
            "preregistration": "docs/research/L2_SECOND_LEVEL_IMBALANCE.md",
        })
        commands = replay_commands(summary, data_dir=data_dir, out=out)
        summary["step_b_commands"] = commands
        guard.check()
    _atomic_write_text(
        out / "summary.json", json.dumps(summary, indent=2, sort_keys=True) + "\n",
    )
    _atomic_write_text(out / "summary.md", core.render_markdown(summary))
    if commands:
        _atomic_write_text(out / "step_b_commands.sh", "\n\n".join(commands) + "\n")
        print("Step B commands:")
        for command in commands:
            print(command)
    print(f"wrote {out / 'summary.json'}")
    print(f"wrote {out / 'summary.md'}")
    return 0


def cli_main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Preregistered Step A streaming study for DOM imbalance + "
                    "rolling aggressive flow (research only; no raw L2).",
        epilog="Exit codes: 0 report/counts written, 2 invalid inputs/IO, 3 memory abort.",
    )
    parser.add_argument("--data-dir", type=Path, default=Path("data"),
                        help="Read-only root containing btcusdt/{depth_snapshots,aggTrades}.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT,
                        help="Output directory outside the data root.")
    parser.add_argument("--day", action="append", help="UTC day YYYY-MM-DD (repeatable).")
    parser.add_argument("--from", dest="date_from", help="Inclusive UTC start day YYYY-MM-DD.")
    parser.add_argument("--to", dest="date_to", help="Inclusive UTC end day YYYY-MM-DD.")
    parser.add_argument("--count-only", action="store_true",
                        help="Stream one day at a time and print trigger counts only; "
                             "computes no forward returns and writes no files.")
    parser.add_argument("--smoke-minutes", type=int, default=0,
                        help="Smoke only: first N minutes of one day; row counts, "
                             "timing and peak memory only; no returns.")
    parser.add_argument("--force", action="store_true",
                        help="Rebuild day reports even if present.")
    parser.add_argument("--replay-commands-from", type=Path, default=None,
                        help="Print exact Step B commands from a summary.json.")
    parser.add_argument("--min-free-ram-gb", type=float, default=12.0,
                        help="Abort when available system RAM drops below this (default 12).")
    parser.add_argument("--max-rss-gb", type=float, default=8.0,
                        help="Abort when process RSS exceeds this (default 8).")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Exception as exc:
        from backend_nautilus.analysis.edge_scan.safety import InsufficientMemory
        if isinstance(exc, (InsufficientMemory, MemoryError)):
            print(f"{PROG}: {exc}", file=sys.stderr)
            return 3
        if isinstance(exc, (OSError, ValueError)):
            print(f"{PROG}: error: {exc}", file=sys.stderr)
            return 2
        raise


if __name__ == "__main__":
    raise SystemExit(cli_main())
