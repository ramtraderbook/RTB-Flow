#!/usr/bin/env python
"""Run the canonical Nautilus replay for the frozen btc_multi_signal schedule (T3).

Research-only. Refuses live mode, verifies the schedule manifest/hash, refuses a
tampered table, uses sparse ticks proved identical to full ticks when requested,
and writes fills.csv, positions.csv, daily.csv, comparison.json and SUMMARY.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend_nautilus.analysis.multi_signal.funding import load_funding_events
from backend_nautilus.analysis.multi_signal.replay import (
    DEFAULT_CAPITAL,
    DEFAULT_FEES_PCT,
    DEFAULT_LEVERAGE,
    DEFAULT_MAKER_FEES_PCT,
    DEFAULT_NOTIONAL,
    EXECUTION_DELAY_MS,
    PERIOD_MS,
    analyze_and_compare,
    build_positions_rows,
    load_research_prices,
    make_replay_instrument,
    prove_sparse_equivalence,
    run_replay_window,
    utc_ms,
    write_replay_outputs,
)
from backend_nautilus.analysis.multi_signal.schedule import (
    ScheduleIntegrityError,
    load_verified_schedule,
    verify_schedule_manifest,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Nautilus replay of frozen btc_multi_signal schedule")
    parser.add_argument(
        "--manifest",
        type=Path,
        default=Path("D:/RTB-Flow/results/multi_signal/nautilus_replay_v1/schedule_manifest.json"),
    )
    parser.add_argument(
        "--agg-dir",
        type=Path,
        default=Path("D:/RTB-Flow/data/btcusdt/aggTrades"),
    )
    parser.add_argument(
        "--klines-dir",
        type=Path,
        default=Path("D:/RTB-Flow/data/btcusdt/klines_1m"),
    )
    parser.add_argument(
        "--funding",
        type=Path,
        default=Path("D:/RTB-Flow/results/research_data/btcusdt/funding_rates_2020_2026.json"),
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=Path("D:/RTB-Flow/results/multi_signal/nautilus_replay_v1"),
    )
    parser.add_argument("--from", dest="date_from", default="2025-11-01")
    parser.add_argument("--to", dest="date_to", default="2026-12-15")
    parser.add_argument("--notional", type=float, default=DEFAULT_NOTIONAL)
    parser.add_argument("--capital", type=float, default=DEFAULT_CAPITAL)
    parser.add_argument("--leverage", type=int, default=DEFAULT_LEVERAGE)
    parser.add_argument("--fees-pct", type=float, default=DEFAULT_FEES_PCT)
    parser.add_argument("--maker-fees-pct", type=float, default=DEFAULT_MAKER_FEES_PCT)
    parser.add_argument("--prove-sparse-days", type=int, default=0)
    parser.add_argument("--live", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.live:
        print("Error: multi_signal replay is research-only and refuses live mode.", file=sys.stderr)
        return 2
    if args.notional <= 0 or args.capital <= 0:
        print("Error: --notional and --capital must be positive.", file=sys.stderr)
        return 2
    if args.fees_pct < 0:
        print("Error: --fees-pct must be >= 0.", file=sys.stderr)
        return 2

    try:
        verify_schedule_manifest(args.manifest)
        schedule = load_verified_schedule(args.manifest)
    except (ScheduleIntegrityError, FileNotFoundError, ValueError) as exc:
        print(f"Error: schedule refused: {exc}", file=sys.stderr)
        return 2

    funding_events = load_funding_events(args.funding)
    instrument = make_replay_instrument(
        fees_pct=args.fees_pct, maker_fees_pct=args.maker_fees_pct
    )

    start_dec_ms = utc_ms(args.date_from)
    end_dec_ms = utc_ms(args.date_to)
    if end_dec_ms <= start_dec_ms:
        print("Error: empty date window.", file=sys.stderr)
        return 2
    decisions_ms = list(range(start_dec_ms, end_dec_ms, PERIOD_MS))
    execution_times_ms = [d + EXECUTION_DELAY_MS for d in decisions_ms]
    execution_times_ms.append(end_dec_ms + EXECUTION_DELAY_MS)
    replay_start_ms = execution_times_ms[0]

    try:
        prices = load_research_prices(execution_times_ms, klines_dir=args.klines_dir)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: research prices unavailable: {exc}", file=sys.stderr)
        return 2

    proof = None
    if args.prove_sparse_days > 0:
        try:
            proof = prove_sparse_equivalence(
                schedule,
                agg_dir=args.agg_dir,
                start_date=args.date_from,
                replay_start_ms=replay_start_ms,
                instrument=instrument,
                n_days=args.prove_sparse_days,
                notional=args.notional,
                capital=args.capital,
                leverage=args.leverage,
            )
        except Exception as exc:
            print(f"Error: sparse tick proof failed: {exc}", file=sys.stderr)
            return 2
        if not proof["identical"]:
            print(
                "Error: sparse tick proof FAILED (sparse fills differ from full tick feed).",
                file=sys.stderr,
            )
            print(
                json.dumps(
                    {
                        "days": proof["days"],
                        "sparse": proof["sparse"],
                        "full": proof["full"],
                    },
                    sort_keys=True,
                ),
                file=sys.stderr,
            )
            return 2

    try:
        replay = run_replay_window(
            schedule,
            agg_dir=args.agg_dir,
            start_date=args.date_from,
            end_date=args.date_to,
            replay_start_ms=replay_start_ms,
            instrument=instrument,
            notional=args.notional,
            capital=args.capital,
            leverage=args.leverage,
            sparse=True,
        )
    except Exception as exc:
        print(f"Error: replay failed: {exc}", file=sys.stderr)
        return 1

    compared = analyze_and_compare(
        schedule=schedule,
        replay=replay,
        funding_events=funding_events,
        prices=prices,
        decisions_ms=decisions_ms,
        execution_times_ms=execution_times_ms,
        notional=args.notional,
        fee_rate=args.fees_pct / 100.0,
        replay_start_ms=replay_start_ms,
        flatten_at_ms=replay["flatten_at_ms"],
    )
    positions_rows = build_positions_rows(
        replay,
        replay_start_ms=replay_start_ms,
        flatten_at_ms=replay["flatten_at_ms"],
    )
    write_replay_outputs(
        args.out,
        manifest_path=args.manifest,
        replay=replay,
        comparison=compared["comparison"],
        daily_rows=compared["daily"],
        positions_rows=positions_rows,
        proof=proof,
        funding_path=args.funding,
        klines_dir=args.klines_dir,
        agg_dir=args.agg_dir,
        instrument=instrument,
    )
    print(
        json.dumps(
            {
                "acceptance_all_passed": compared["comparison"]["acceptance"]["all_passed"],
                "outputs": str(args.out),
                "periods": len(decisions_ms),
                "fills": len(replay["fills"]),
                "orders": len(replay["orders"]),
                "skips": len(replay["skips"]),
                "final_net_position": replay["net_position"],
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
