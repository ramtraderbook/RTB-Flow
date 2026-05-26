"""A/B comparison — Step 3.

Compares _signals_old.json vs _signals_new.json.
Match criteria: (strategy, direction, |delta_ts| <= 5000ms)
Reports: old_count, new_count, matched, unmatched_old, unmatched_new.
"""
from __future__ import annotations

import json
import os
import sys

STRAT_NAME = "05152026_diagnostic_vwap_tap_fidelity"
HERE = os.path.dirname(__file__)
OLD_FILE = os.path.join(HERE, "_signals_old.json")
NEW_FILE = os.path.join(HERE, "_signals_new.json")
TOLERANCE_MS = 5_000


def load(path: str, strategy_filter: str | None = None) -> list[dict]:
    with open(path) as f:
        data = json.load(f)
    if strategy_filter:
        data = [s for s in data if s.get("strategy") == strategy_filter]
    return data


def compare(old: list[dict], new: list[dict], tolerance_ms: int = TOLERANCE_MS) -> dict:
    """Match old signals to new signals greedily by (strategy, direction, |delta_ts|<=tol)."""
    matched_pairs = []
    unmatched_old = []
    used_new = set()

    for oi, o in enumerate(old):
        best_match = None
        best_delta = tolerance_ms + 1
        for ni, n in enumerate(new):
            if ni in used_new:
                continue
            if n["strategy"] != o["strategy"]:
                continue
            if n["direction"] != o["direction"]:
                continue
            delta = abs(n["timestamp_ms"] - o["timestamp_ms"])
            if delta <= tolerance_ms and delta < best_delta:
                best_delta = delta
                best_match = ni
        if best_match is not None:
            matched_pairs.append((oi, best_match, best_delta))
            used_new.add(best_match)
        else:
            unmatched_old.append(o)

    unmatched_new = [n for ni, n in enumerate(new) if ni not in used_new]

    return {
        "matched": matched_pairs,
        "unmatched_old": unmatched_old,
        "unmatched_new": unmatched_new,
    }


def main() -> None:
    for path, label in [(OLD_FILE, "OLD"), (NEW_FILE, "NEW")]:
        if not os.path.exists(path):
            print(f"ERROR: {label} file missing: {path}", flush=True)
            sys.exit(1)

    all_old = load(OLD_FILE)
    all_new = load(NEW_FILE)
    old = load(OLD_FILE, STRAT_NAME)
    new = load(NEW_FILE, STRAT_NAME)

    print(f"\n=== A/B Signal Parity Report ===")
    print(f"Strategy filtered: {STRAT_NAME}")
    print(f"Tolerance: ±{TOLERANCE_MS}ms")
    print(f"OLD total signals (all strategies): {len(all_old)}")
    print(f"NEW total signals (all strategies): {len(all_new)}")
    print(f"OLD signals for diagnostic YAML: {len(old)}")
    print(f"NEW signals for diagnostic YAML: {len(new)}")

    if not old and not new:
        print("\nBOTH SIDES: 0 signals. If 0 VWAP taps expected for this day, this is PASS.")
        print("If non-zero expected: DIVERGENCE — both sides blocked signal generation.")
        return

    result = compare(old, new)
    matched = result["matched"]
    unmatched_old = result["unmatched_old"]
    unmatched_new = result["unmatched_new"]

    old_count = len(old)
    new_count = len(new)
    matched_count = len(matched)
    unmatched_old_count = len(unmatched_old)
    unmatched_new_count = len(unmatched_new)

    mismatch_rate = unmatched_old_count / old_count if old_count > 0 else 0.0

    print(f"\nMatched: {matched_count}")
    print(f"Unmatched OLD (master signals with no new match): {unmatched_old_count}")
    print(f"Unmatched NEW (new signals with no old match): {unmatched_new_count}")
    print(f"Mismatch rate: {mismatch_rate:.4f} ({mismatch_rate*100:.2f}%)")
    print(f"NFR-SP-1 threshold: <= 1.0%")

    if matched_count > 0:
        deltas = [p[2] for p in matched]
        avg_delta = sum(deltas) / len(deltas)
        max_delta = max(deltas)
        print(f"\nMatched signal timing: avg_delta={avg_delta:.0f}ms, max_delta={max_delta}ms")
        print("\nFirst 5 matched pairs:")
        for oi, ni, delta in matched[:5]:
            o = old[oi]; n = new[ni]
            print(f"  OLD ts={o['timestamp_ms']} | NEW ts={n['timestamp_ms']} | delta={delta}ms")

    if unmatched_old[:5]:
        print("\nUnmatched OLD (first 5):")
        for s in unmatched_old[:5]:
            print(f"  {s}")

    if unmatched_new[:5]:
        print("\nUnmatched NEW (first 5):")
        for s in unmatched_new[:5]:
            print(f"  {s}")

    print("\n=== VERDICT ===")
    if old_count == 0 and new_count == 0:
        print("BOTH ZERO: inconclusive — no VWAP taps on this day in either engine.")
    elif mismatch_rate <= 0.01:
        print(f"PASS — NFR-SP-1 satisfied (mismatch {mismatch_rate*100:.2f}% <= 1.0%)")
    else:
        print(f"FAIL — NFR-SP-1 violated (mismatch {mismatch_rate*100:.2f}% > 1.0%)")
        print("CRITICAL: real signal parity NOT proven. Further investigation required.")


if __name__ == "__main__":
    main()
