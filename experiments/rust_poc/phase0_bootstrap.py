"""Phase 0 profiling bootstrap (experimental only, never imported by production).

Usage (cwd = rust-poc worktree root):
  python -B experiments/rust_poc/phase0_bootstrap.py --timers on|off --out DIR -- <run_backtest_nautilus args>

Wraps Volume Profile / BarStats functions in-process with perf_counter_ns
accumulators (inclusive + exclusive via a depth stack), then runs
scripts/run_backtest_nautilus.py through runpy exactly like
scripts/benchmark_nautilus_replay.py child(). With --timers off nothing is
wrapped (plain wall baseline).
"""
from __future__ import annotations

import json
import runpy
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

argv = sys.argv[1:]
cut = argv.index("--")
opts, replay_args = argv[:cut], argv[cut + 1:]
timers_on = opts[opts.index("--timers") + 1] == "on"
out = Path(opts[opts.index("--out") + 1])
out.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(Path.cwd()))

STATS: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])  # calls, incl_ns, excl_ns
SIZES: dict[str, Counter] = defaultdict(Counter)
_stack: list[list[int]] = []  # each frame: [child_ns]
_now = time.perf_counter_ns


def _wrap(name, fn, size_of=None):
    st = STATS[name]

    def wrapper(*a, **k):
        if size_of is not None:
            try:
                SIZES[name][size_of(a)] += 1
            except Exception:
                pass
        frame = [0]
        _stack.append(frame)
        t0 = _now()
        try:
            return fn(*a, **k)
        finally:
            dt = _now() - t0
            _stack.pop()
            st[0] += 1
            st[1] += dt
            st[2] += dt - frame[0]
            if _stack:
                _stack[-1][0] += dt

    wrapper.__wrapped__ = fn
    return wrapper


def _bucket_size(n: int) -> int:
    # exact up to 64, then powers of two (upper bound)
    if n <= 64:
        return n
    b = 64
    while b < n:
        b *= 2
    return b


def install() -> list[str]:
    import backend_nautilus.indicators.general.volume_profile as vp
    import backend_nautilus.indicators.general.volume_profile_actor as vpa
    import backend_nautilus.indicators.general.bar_stats as bs
    import backend_nautilus.indicators.general.bar_stats_actor as bsa

    installed = []

    def patch_cls(cls, attr, label, size_of=None):
        setattr(cls, attr, _wrap(label, getattr(cls, attr), size_of))
        installed.append(label)

    def patch_mod(mod, attr, label):
        setattr(mod, attr, _wrap(label, getattr(mod, attr)))
        installed.append(label)

    def vp_size(a):
        self = a[0]
        return (self.timeframe, _bucket_size(len(self._profile)))

    patch_cls(vp._VPCalculator, "compute", "vp._VPCalculator.compute", vp_size)
    patch_cls(vp._VPCalculator, "add_trade", "vp._VPCalculator.add_trade")
    patch_cls(vp._SortedLevelsMixin, "_sorted_levels", "vp._SortedLevelsMixin._sorted_levels")
    patch_cls(vp._KlineVPCalculator, "_compute", "vp._KlineVPCalculator._compute")
    patch_cls(vp._KlineVPCalculator, "nearest_nodes", "vp._KlineVPCalculator.nearest_nodes")
    patch_cls(vp.NakedVPOCTracker, "check_touched", "vp.NakedVPOCTracker.check_touched")
    patch_cls(vp.NakedVPOCTracker, "get_nearest", "vp.NakedVPOCTracker.get_nearest")
    patch_cls(vp.VolumeProfileCalculator, "update_trade", "vp.VolumeProfileCalculator.update_trade")
    patch_cls(vp.VolumeProfileCalculator, "get_indicators", "vp.VolumeProfileCalculator.get_indicators")
    for fn in ("_find_nearest_nodes", "_scan_node_candidates", "_nearest_from_candidates", "_classify_shape"):
        patch_mod(vp, fn, f"vp.{fn}")
    patch_cls(vpa.VolumeProfileActor, "on_trade_tick", "vpa.VolumeProfileActor.on_trade_tick")
    patch_cls(bs._BarAccumulator, "add_trade", "bs._BarAccumulator.add_trade")
    patch_cls(bs._BarAccumulator, "to_dict", "bs._BarAccumulator.to_dict")
    patch_cls(bs.BarStatsCalculator, "update_trade", "bs.BarStatsCalculator.update_trade")
    patch_cls(bs.BarStatsCalculator, "_recompute_window_stats", "bs.BarStatsCalculator._recompute_window_stats")
    patch_cls(bsa.BarStatsActor, "on_trade_tick", "bsa.BarStatsActor.on_trade_tick")
    return installed


installed = install() if timers_on else []
start = time.perf_counter()
cpu = time.process_time()
code = 0
try:
    sys.argv = ["scripts/run_backtest_nautilus.py", *replay_args]
    runpy.run_path("scripts/run_backtest_nautilus.py", run_name="__main__")
except SystemExit as exc:
    code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
finally:
    wall = time.perf_counter() - start
    cpu_s = time.process_time() - cpu
    not_called = [n for n in installed if STATS[n][0] == 0]
    result = {
        "timers": timers_on,
        "exit_code": code,
        "wall_s": wall,
        "cpu_s": cpu_s,
        "installed": installed,
        "not_called": not_called,
        "stats": {k: {"calls": v[0], "incl_s": v[1] / 1e9, "excl_s": v[2] / 1e9} for k, v in STATS.items()},
        "sizes": {k: {f"{tf}|{sz}": n for (tf, sz), n in sorted(c.items())} for k, c in SIZES.items()},
    }
    (out / "timers.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"PHASE0 timers={timers_on} exit={code} wall_s={wall:.1f} cpu_s={cpu_s:.1f} not_called={not_called}")
sys.exit(code)
