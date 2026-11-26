"""Per-call cost of the real _VPCalculator.compute vs. minimal marshaling proxies.

Run (cwd = rust-poc root): python -B experiments/rust_poc/phase0_kernel_micro.py [sizes...]
Deterministic synthetic profiles (seed 7). Prints ns/call and ns/level.
"""
from __future__ import annotations

import json
import random
import sys
import timeit
from pathlib import Path

sys.path.insert(0, str(Path.cwd()))
from backend_nautilus.indicators.general.volume_profile import _VPCalculator, _bucket  # noqa: E402

sizes = [int(x) for x in sys.argv[1:]] or [8, 32, 128, 512, 2048]
rng = random.Random(7)
rows = []
for n in sizes:
    calc = _VPCalculator("bench")
    base = 70000.0
    # fill exactly n distinct buckets, bell-shaped volumes
    p = base
    keys = set()
    while len(keys) < n:
        price = base + rng.gauss(0, n * 3.0)
        k = _bucket(price)
        keys.add(k)
        calc.add_trade(price, abs(rng.gauss(0.05, 0.1)) + 1e-6, rng.random() < 0.5)
    levels = calc._sorted_levels()
    reps = max(200, 200000 // n)
    t_compute = min(timeit.repeat(lambda: calc.compute(include_profile=False), number=reps, repeat=5)) / reps
    t_marshal = min(timeit.repeat(lambda: [v["vol"] for _, v in levels], number=reps, repeat=5)) / reps
    t_keys = min(timeit.repeat(lambda: [p for p, _ in levels], number=reps, repeat=5)) / reps
    rows.append({"levels": len(calc._profile), "compute_ns": t_compute * 1e9,
                 "compute_ns_per_level": t_compute * 1e9 / n,
                 "py_extract_vol_ns": t_marshal * 1e9, "py_extract_price_ns": t_keys * 1e9})
    print(json.dumps(rows[-1]))
out = Path("experiments/rust_poc/results/phase0_kernel_micro.json")
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
