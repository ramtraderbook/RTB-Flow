"""VolumeProfileCalculator oracle: Python vs native per-timeframe blocks.

Synthetic trades across 4h/1D/1W boundaries (including Monday rollovers),
periodic 1h/1D kline refreshes for 1M/6M/1Y, prices oscillating around the
value area so taps fire, publication every 3 trades, and a mid-stream
checkpoint through the production state_checkpoint pickler. Every published
dict and the tap state are compared exactly (repr) after each publication.
"""
from __future__ import annotations

import argparse, hashlib, io, json, random, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend_nautilus.backtest import state_checkpoint as ckpt
from backend_nautilus.indicators.general.volume_profile import VolumeProfileCalculator

SEED = 161803
START_MS = 1767225600000 + 3 * 86_400_000  # 2026-01-04 00:00 UTC (Sunday) -> Monday rollover soon


def klines(rng, n, step_ms, end_ms):
    out, price = [], 95_000.0
    for i in range(n):
        price = max(1000.0, price + rng.randrange(-400, 401))
        lo, hi = price - rng.randrange(0, 300), price + rng.randrange(0, 300)
        out.append({"timestamp": end_ms - (n - i) * step_ms, "high": hi, "low": lo,
                    "close": price, "volume": rng.choice((0.0, 5.0, 12.5, 40.0))})
    return out


def run(factory, trades, restore, *, timing=False):
    rng = random.Random(SEED)
    calc = factory()
    digest, publishes = hashlib.sha256(), 0
    ts, price = START_MS, 95_000.0
    t0 = time.perf_counter()
    for i in range(trades):
        ts += rng.choice((0, 200, 5_000, 60_000, 400_000))
        if i % 3000 == 0:
            calc.update_from_klines_1h(klines(rng, 760, 3_600_000, ts))
            calc.update_from_klines_1d(klines(rng, 400, 86_400_000, ts))
        price = max(1000.0, price + rng.choice((-15.0, -5.0, -2.5, 0.0, 2.5, 5.0, 15.0)))
        calc.update_trade({"timestamp": ts, "price": price, "quantity": rng.choice((0.001, 0.05, 0.3, 1.25)),
                           "is_buyer_maker": bool(rng.randrange(2))})
        if i % 3 == 0:
            out = calc.get_indicators()
            if not timing:
                digest.update(repr(out).encode() + repr(sorted(calc._tap._last_tap_time.items())).encode())
            publishes += 1
        if restore and i == trades // 2:
            buf = io.BytesIO()
            ckpt._Pickler(buf, registry=object(), actors=[], snapper=object()).dump(calc)
            buf.seek(0)
            calc = ckpt._Unpickler(buf, registry=None, actors=[], snapper=None).load()
    return {"trades": trades, "publishes": publishes, "taps": len(calc._tap._last_tap_time),
            "sha256": digest.hexdigest(), "wall_s": time.perf_counter() - t0}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--trades", type=int, default=30_000)
    p.add_argument("--timing", action="store_true")
    a = p.parse_args()
    from vp_glue_native import NativeVolumeProfileCalculator as Native
    strip = lambda r: {k: v for k, v in r.items() if k != "wall_s"}
    ref = strip(run(VolumeProfileCalculator, a.trades, False))
    report = {"python": ref, "python_checkpoint": strip(run(VolumeProfileCalculator, a.trades, True)),
              "native": strip(run(Native, a.trades, False)), "native_checkpoint": strip(run(Native, a.trades, True))}
    report["exact"] = ref == report["native"] == report["native_checkpoint"] == report["python_checkpoint"] and ref["taps"] > 0
    if a.timing:
        walls = {"python": [], "native": []}
        for order in (("python", "native"), ("native", "python"), ("python", "native")):
            for lane in order:
                walls[lane].append(run(VolumeProfileCalculator if lane == "python" else Native, a.trades, False, timing=True)["wall_s"])
        med = {k: sorted(v)[1] for k, v in walls.items()}
        report["timing"] = {"medians": med, "reduction_pct": 100 * (1 - med["native"] / med["python"])}
    print(json.dumps(report, indent=2))
    return 0 if report["exact"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
