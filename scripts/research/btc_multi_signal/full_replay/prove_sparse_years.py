"""Prove sparse tick selection == full tick feed on three full days per year."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[4]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend_nautilus.analysis.multi_signal.replay import (
    EXECUTION_DELAY_MS,
    make_replay_instrument,
    prove_sparse_equivalence,
    utc_ms,
)
from backend_nautilus.analysis.multi_signal.schedule import load_verified_schedule

YEARS = {
    "P1": [2021, 2022, 2023],
    "P2": [2024, 2025, 2026],
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", required=True, choices=["P1", "P2"])
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--agg-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)

    schedule = load_verified_schedule(args.manifest)
    instrument = make_replay_instrument()
    by_year = {}
    all_identical = True
    for year in YEARS[args.version]:
        start_date = f"{year:04d}-01-01"
        proof = prove_sparse_equivalence(
            schedule,
            agg_dir=args.agg_dir,
            start_date=start_date,
            replay_start_ms=utc_ms(start_date) + EXECUTION_DELAY_MS,
            instrument=instrument,
            n_days=3,
        )
        by_year[str(year)] = {
            "days": proof["days"],
            "identical": bool(proof["identical"]),
            "fills_count": int(proof["fills_count"]),
            "orders_count": int(proof["orders_count"]),
            "skips_count": int(proof["skips_count"]),
        }
        all_identical = all_identical and bool(proof["identical"])
    payload = {
        "version": args.version,
        "definition": (
            "existing replay.sparse selector (first tick >= execution time plus 4x "
            "notional*max_delta/min_price volume window + last tick) vs feeding every "
            "tick of the same full day files, three full days per year"
        ),
        "years": by_year,
        "all_identical": bool(all_identical),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    tmp = args.out.with_name(args.out.name + ".tmp")
    tmp.write_text(json.dumps(payload, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    tmp.replace(args.out)
    print(json.dumps(payload, sort_keys=True))
    return 0 if all_identical else 1


if __name__ == "__main__":
    raise SystemExit(main())
