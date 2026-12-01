import random
from collections import deque

from backend_nautilus.indicators.orderflow.sweep import SweepDetector


def _window(rng):
    side = rng.choice(("BUY", "SELL"))
    price, out = 95_000.0, []
    for _ in range(rng.randrange(0, 9)):
        if rng.random() < 0.3:
            side = "SELL" if side == "BUY" else "BUY"
        price += rng.choice((-1.0, -0.5, 0.0, 0.5, 1.0))
        out.append({"ts": 1, "price": price, "qty": rng.choice((0.001, 0.01, 0.0125, 0.05, 0.2, 1e-9)), "side": side})
    return out


def test_helpers_match_reference():
    from sweep_probe_native import NativeSweepDetector

    rng = random.Random(9)
    ref, native = SweepDetector(), NativeSweepDetector()
    found = 0
    for _ in range(20_000):
        win = _window(rng)
        a = ref._analyze_window(list(win), 123)
        b = native._analyze_window(deque(win), 123)
        assert repr(a) == repr(b), (win, a, b)
        found += a is not None
    assert found > 100
    entries = [{"ts": k, "direction": rng.choice(("BUY", "SELL")), "score": round(rng.random() * 50, 4)}
               for k in range(40)]
    for calc in (ref, native):
        for entry in entries:
            calc._window_5m.append(entry)
            calc._window_15m.append(entry)
            calc._window_1h.append(entry)
    rng2 = random.Random(3)
    for n in range(12):
        snap = {"ts": n, "count": rng2.randrange(0, 50), "buy_count": 0, "sell_count": 0,
                "max_score": round(rng2.random() * 60, 4), "avg_score": 0.0}
        for calc in (ref, native):
            for tf in ("5m", "15m", "1h"):
                calc._snap_history[tf].append(dict(snap))
        for tf in ("5m", "15m", "1h"):
            assert repr(native._get_percentile_stats(tf)) == repr(ref._get_percentile_stats(tf))
            attr = f"_window_{tf}"
            assert native._get_window_stats(attr, 0, 0) == ref._get_window_stats(attr, 0, 0)
