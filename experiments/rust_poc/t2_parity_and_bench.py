"""T2: exact differential parity (Python oracle @ba68cf0c vs Rust core) + microbenchmark.

Run (cwd = rust-poc root):
  python -B experiments/rust_poc/t2_parity_and_bench.py [--real-ticks N]
Writes experiments/rust_poc/results/t2_parity.json and t2_bench.json.
Exit 0 only on PARITY_EXACT_PASS.
"""
from __future__ import annotations

import json
import math
import random
import struct
import sys
import timeit
from collections import defaultdict
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "experiments" / "rust_poc"))
import rust_vp_adapter as ad  # noqa: E402
from backend_nautilus.indicators.general.volume_profile import _VPCalculator  # noqa: E402

ORIG = ad._ORIGINAL_COMPUTE
RUST = ad.rust_compute
CORE = ad.rtb_rust_poc
RES = ROOT / "experiments" / "rust_poc" / "results"
RES.mkdir(parents=True, exist_ok=True)

stats = {"cases": 0, "compares": 0, "first_diff": None}


def bits(x):
    return struct.pack("<d", x) if isinstance(x, float) else x


def same(a, b, path="r"):
    """Exact structural equality: types, float bits, key order, identity of price keys."""
    if type(a) is not type(b):
        return f"{path}: type {type(a).__name__} != {type(b).__name__}"
    if isinstance(a, dict):
        if list(a.keys()) != list(b.keys()):
            return f"{path}: keys {list(a)} != {list(b)}"
        for k in a:
            d = same(a[k], b[k], f"{path}[{k!r}]")
            if d:
                return d
        return None
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: len {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            d = same(x, y, f"{path}[{i}]")
            if d:
                return d
        return None
    if isinstance(a, float):
        if bits(a) != bits(b) and not (math.isnan(a) and math.isnan(b)):
            return f"{path}: {a!r} != {b!r}"
        return None
    return None if a == b else f"{path}: {a!r} != {b!r}"


def check(calc, label):
    for inc in (False, True):
        cache_before = calc._levels_cache
        o = ORIG(calc, inc)
        cache_o = calc._levels_cache
        calc._levels_cache = cache_before
        r = RUST(calc, inc)
        stats["compares"] += 1
        d = same(o, r)
        if not d and o:
            for k in ("vpoc", "vah", "val"):
                if o[k] is not r[k]:
                    d = f"identity of {k}"
        if not d and (calc._levels_cache is None) != (cache_o is None):
            d = "levels cache side effect differs"
        if d:
            stats["first_diff"] = stats["first_diff"] or f"{label} include_profile={inc}: {d}"
            return False
    return True


def calc_from(pairs):
    c = _VPCalculator("t")
    for price, qty, maker in pairs:
        c.add_trade(price, qty, maker)
    return c


def unit_cases():
    cases = {}
    cases["empty"] = _VPCalculator("t")
    cases["single"] = calc_from([(70000.0, 0.5, False)])
    cases["two_tie_max"] = calc_from([(70000.0, 1.0, False), (70010.0, 1.0, True)])
    cases["tie_up_down"] = calc_from([(69990.0, 1.0, 0), (70000.0, 3.0, 0), (70010.0, 1.0, 0)])
    cases["multi_max_ties"] = calc_from([(70000.0 + 10 * i, 2.0 if i % 3 == 0 else 1.0, 0) for i in range(30)])
    cases["gaps"] = calc_from([(60000.0, 1.0, 0), (70000.0, 5.0, 1), (80000.0, 1.0, 0)])
    cases["tiny"] = calc_from([(70000.0 + i, 1e-12 * (i + 1), 0) for i in range(50)])
    cases["huge"] = calc_from([(70000.0 + i, 1e12 / (i + 1), 0) for i in range(50)])
    cases["cancel_mix"] = calc_from([(70000.0 + i, (1e16 if i == 3 else 1.0), 0) for i in range(20)])
    z = calc_from([(70000.0, 1.0, 0), (70010.0, 0.0, 0), (70020.0, 0.0, 0), (69990.0, 0.0, 0)])
    cases["zero_vol_levels"] = z
    allzero = calc_from([(70000.0, 0.0, 0), (70010.0, 0.0, 0)])
    cases["total_zero"] = allzero
    neg0 = calc_from([(70000.0, -0.0, 0), (70010.0, 1.0, 0)])
    cases["neg_zero_first"] = neg0
    # insertion order != price order (sum order matters)
    cases["unsorted_insert"] = calc_from([(70100.0, 0.1, 0), (69900.0, 1e15, 0), (70000.0, 0.3, 1), (69950.0, 0.7, 0), (70200.0, 3e-17, 0)])
    return cases


def random_cases(n, seed=11):
    rng = random.Random(seed)
    for i in range(n):
        levels = rng.choice([1, 2, 3, 5, 8, 20, 64, 128, 300, 700, 1024])
        c = _VPCalculator("t")
        base = 60000 + rng.random() * 40000
        for _ in range(levels * rng.choice([1, 3, 10])):
            px = base + rng.randint(-levels, levels) * rng.choice([1.0, 10.0])
            qty = rng.choice([0.001, 0.002, 0.01, 0.5, rng.random() * 3, round(rng.random(), 3), 1e-9, 25.0])
            c.add_trade(px, qty, rng.random() < 0.5)
        yield f"rand{i}", c


def real_sequence(max_ticks, every):
    import pandas as pd
    df = pd.read_parquet("C:/Users/Administrator/Desktop/RTB-Flow-v1.0/data/btcusdt/aggTrades/2026-03-09.parquet")
    df = df.sort_values("timestamp", kind="mergesort").head(max_ticks)
    calcs = {"4h": _VPCalculator("4h"), "1D": _VPCalculator("1D")}
    cols = {c.lower(): c for c in df.columns}
    pc, qc = cols.get("price"), cols.get("quantity") or cols.get("qty")
    mc = cols.get("is_buyer_maker") or cols.get("m")
    ok = True
    n = 0
    for price, qty, maker in zip(df[pc].astype(float), df[qc].astype(float), df[mc].astype(bool)):
        n += 1
        for c in calcs.values():
            c.add_trade(float(price), float(qty), bool(maker))
        if n % 4096 == 0:  # simulated 4h bar close: reset 4h profile like on_bar_close
            ok &= check(calcs["4h"], f"real4h@{n}")
            calcs["4h"].on_bar_close()
        if n % every == 0:
            for tf, c in calcs.items():
                ok &= check(c, f"real{tf}@{n}")
                stats["cases"] += 1
        if not ok:
            break
    return ok, n


def sum_fuzz(n, seed=5):
    rng = random.Random(seed)
    specials = [0.0, -0.0, 1e308, -1e308, 1e-308, 5e-324, 1e16, -1e16, 1.0, float("inf"), float("-inf")]
    for i in range(n):
        k = rng.randint(1, 40)
        vals = [rng.choice(specials) if rng.random() < 0.2 else rng.uniform(-1, 1) * 10 ** rng.randint(-20, 20) for _ in range(k)]
        a = sum(v for v in vals)
        b = CORE.cpython_sum(vals)
        if not (bits(a) == bits(b) or (math.isnan(a) and math.isnan(b))):
            return f"sum mismatch {vals!r}: {a!r} vs {b!r}"
    return None


def main():
    real_ticks = int(sys.argv[sys.argv.index("--real-ticks") + 1]) if "--real-ticks" in sys.argv else 300000
    ok = True
    sd = sum_fuzz(200000)
    if sd:
        stats["first_diff"] = sd
        ok = False
    for label, c in unit_cases().items():
        stats["cases"] += 1
        ok &= check(c, label)
    for label, c in random_cases(3000):
        stats["cases"] += 1
        ok &= check(c, label)
    real_ok, real_n = real_sequence(real_ticks, 997)
    ok &= real_ok
    # determinism: repeat a sample twice
    rep = [RUST(c, True) for _, c in random_cases(50, seed=99)]
    rep2 = [RUST(c, True) for _, c in random_cases(50, seed=99)]
    det = all(same(a, b) is None for a, b in zip(rep, rep2))
    ok &= det
    verdict = "PARITY_EXACT_PASS" if ok and ad.FALLBACKS[0] == 0 else "PARITY_FAIL"
    parity = {"verdict": verdict, **stats, "real_ticks": real_n, "fallbacks": ad.FALLBACKS[0], "deterministic": det}
    (RES / "t2_parity.json").write_text(json.dumps(parity, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(parity))
    if verdict != "PARITY_EXACT_PASS":
        return 1

    # ---- microbenchmark (include_profile=False is the publication path) ----
    rng = random.Random(7)
    rows = []
    for n in (8, 128, 256, 512, 1024):
        c = _VPCalculator("b")
        base = 70000.0
        while len(c._profile) < n:
            c.add_trade(base + rng.gauss(0, n * 3.0), abs(rng.gauss(0.05, 0.1)) + 1e-6, rng.random() < 0.5)
        lv = c._sorted_levels()
        reps = max(300, 300000 // n)
        def t(fn):
            return min(timeit.repeat(fn, number=reps, repeat=7)) / reps * 1e9
        py_ns = t(lambda: ORIG(c, False))
        rs_ns = t(lambda: RUST(c, False))
        core_ns = t(lambda: CORE.vp_compute_core(c._profile, lv, 0.7))
        rows.append({"levels": n, "python_compute_ns": py_ns, "rust_adapter_ns": rs_ns,
                     "rust_core_call_ns": core_ns, "adapter_glue_ns": rs_ns - core_ns,
                     "speedup_adapter": py_ns / rs_ns})
        print(json.dumps(rows[-1]))
    # weighted by the Phase-0 size mix (4h/1D/1W calls ~equal; p50 sizes 128/256/1024)
    (RES / "t2_bench.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
