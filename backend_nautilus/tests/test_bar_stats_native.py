"""Native BarStats calculator: actor-stream parity, checkpoints and loader guards.

The Python ``bar_stats.BarStatsCalculator`` remains the reference oracle. The
actor must bind the pinned native implementation, publish the same ordered
values on every tick, and survive a pickle checkpoint mid-stream.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import math
import pickle
import random
import struct
from types import SimpleNamespace

import pytest

from backend_nautilus.indicators.general import bar_stats_actor as actor_module
from backend_nautilus.indicators.general.bar_stats import BarStatsCalculator as Reference
from backend_nautilus.registry.adapter import RegistryAdapter

SEED = 316279
START_MS = 1767311100000
WINDOW_MS = 300_000
# Python reference digest over 12,000 ticks / 552,000 ordered writes.
REFERENCE_STREAM_SHA256 = "6701d0769a32d8d689bd98b7f7b7937307ddd6623dd0697408e272826d3121af"


class _TraceRegistry(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.trace = hashlib.sha256()
        self.keys: list[str] = []
        self.count = 0

    def set(self, key, value):
        super().set(key, value)
        self.keys.append(key)
        self.trace.update(json.dumps((key, value), separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode("ascii") + b"\n")
        self.count += 1


def _inputs(count):
    rng = random.Random(SEED)
    t = START_MS
    for i in range(count):
        t += 90_000_000 if i and i % 997 == 0 else rng.choice((0, 100, 3800, 31_000))
        yield t, 62_800.0 + rng.randrange(-385, 386) / 10, rng.choice(
            (0.00005, 0.00015, 0.03125, 0.09375, 0.125, 0.2, 1.23445, 2.5)
        ), actor_module.AggressorSide.SELLER if rng.randrange(2) else actor_module.AggressorSide.BUYER


def _stream(factory, count=12_000, restore=False):
    registry = _TraceRegistry()
    lookups = {"covered": 0, "missing": 0}

    def lookup(ms):
        bucket = ms // WINDOW_MS
        if bucket % 11 in (3, 4, 5):
            lookups["missing"] += 1
            return None
        lookups["covered"] += 1
        return 60000.0 + ((bucket * 17) % 303) / 16

    actor = SimpleNamespace(
        _registry=registry, _bar_stats_calc=factory(), _oi_lookup=SimpleNamespace(get=lookup),
        _tfs_by_duration=sorted(actor_module.TIMEFRAMES.items(), key=lambda it: it[1]),
        _last_ps_ms=dict.fromkeys(actor_module.TIMEFRAMES, 0), _warned_missing_oi=False)
    for i, (ts, price, qty, side) in enumerate(_inputs(count)):
        registry.keys.clear()
        actor_module.BarStatsActor.on_trade_tick(actor, SimpleNamespace(
            ts_event=ts * 1_000_000, price=price, size=qty, aggressor_side=side))
        assert len(registry.keys) == 46 and registry.keys[-1] == "bar_stats_4h_history"
        if restore and i == count // 2:
            state = pickle.dumps((actor._bar_stats_calc, actor._last_ps_ms, actor._warned_missing_oi), protocol=5)
            actor._bar_stats_calc, actor._last_ps_ms, actor._warned_missing_oi = pickle.loads(state)
    return {"writes": registry.count, "oi": lookups, "sha256": registry.trace.hexdigest()}


def test_actor_binds_pinned_native_calculator():
    native = importlib.import_module("backend_nautilus.native.barstats_native")
    assert actor_module.BarStatsCalculator is native.BarStatsCalculator
    assert actor_module.BarStatsCalculator is not Reference
    with native.PYD_PATH.open("rb") as artifact:
        assert hashlib.file_digest(artifact, "sha256").hexdigest() == actor_module.BAR_STATS_NATIVE_SHA256
    assert native.PYD_PATH.parent.name == actor_module.BAR_STATS_NATIVE_SHA256[:16]


@pytest.mark.parametrize("restore", [False, True])
def test_native_actor_stream_matches_python_reference(restore):
    expected = {"writes": 552_000, "oi": {"covered": 279, "missing": 90}, "sha256": REFERENCE_STREAM_SHA256}
    assert _stream(Reference) == expected
    assert _stream(actor_module.BarStatsCalculator, restore=restore) == expected


def test_daily_lookback_and_history_eviction_match_reference():
    """1D lookback 14 and capacity 20 are duplicated in Rust: cross both."""
    reference, candidate = Reference(), actor_module.BarStatsCalculator()
    rng = random.Random(7)
    for day in range(26):
        for k in range(3):
            oi = 60000.0 + day * 10 + k
            reference.update_oi(oi)
            candidate.update_oi(oi)
            trade = {"timestamp": START_MS + day * 86_400_000 + k * 3_600_000,
                     "price": 60000.0 + rng.randrange(-500, 500), "quantity": rng.choice((0.1, 0.5, 2.0)),
                     "is_buyer_maker": bool(rng.randrange(2))}
            assert repr(candidate.update_trade(trade)) == repr(reference.update_trade(trade))
        assert candidate.get_history("1D", 100) == reference.get_history("1D", 100)
    assert len(reference.get_history("1D", 100)) == 20


def test_boundary_history_and_checkpoint_match_reference():
    reference, candidate = Reference(), actor_module.BarStatsCalculator()
    trades = [
        {"timestamp": 1767311100000, "price": 100.0, "quantity": 0.125, "is_buyer_maker": False},
        {"timestamp": 1767311100100, "price": 101.0, "quantity": 0.2, "is_buyer_maker": True},
        {"timestamp": 1767311400000, "price": 99.0, "quantity": 1.23445, "is_buyer_maker": False},
        {"timestamp": 1767311700000, "price": 102.0, "quantity": 0.03125, "is_buyer_maker": True},
    ]
    for i, trade in enumerate(trades):
        if i in (0, 2):
            reference.update_oi(60000.0 + i)
            candidate.update_oi(60000.0 + i)
        assert candidate.update_trade(trade) == reference.update_trade(trade)
        for tf in ("5m", "15m", "1h", "4h", "1D", "unknown"):
            assert candidate.get_history(tf) == reference.get_history(tf)
        for bars in (0, 1, -1, 24):
            assert candidate.get_history("5m", bars) == reference.get_history("5m", bars)
        if i == 2:
            candidate = pickle.loads(pickle.dumps(candidate, protocol=5))


def test_decimal_rounding_bits_match_cpython():
    native = importlib.import_module("backend_nautilus.native.barstats_native")
    rng = random.Random(190714)
    binary = struct.Struct("!d")
    candidates = [0.0, -0.0, 0.125, 0.375, 0.03125, 0.09375, 2.675,
                  0.00005, 0.00015, math.ulp(0.0), 2**53 / 10000, 2**53 / 100]
    for _ in range(10_000):
        x = binary.unpack(rng.getrandbits(64).to_bytes(8, "big"))[0]
        if math.isfinite(x):
            candidates.append(x)
    for n in (2, 4):
        for i in range(-500, 501):
            middle = (i + 0.5) / (10 ** n)
            candidates.extend((middle, math.nextafter(middle, -math.inf), math.nextafter(middle, math.inf)))
        for x in candidates:
            assert binary.pack(native.round_probe(x, n)) == binary.pack(round(x, n)), (x, n)


def test_non_float_inputs_are_rejected():
    calc = actor_module.BarStatsCalculator()
    with pytest.raises(TypeError):
        calc.update_oi(1)
    with pytest.raises(ValueError):
        calc.update_trade({"timestamp": START_MS, "price": math.nan, "quantity": 1.0})
    with pytest.raises(KeyError):
        calc.update_trade({"timestamp": START_MS, "price": 1.0})


def test_nan_oi_matches_reference():
    """OILookup maps a null Parquet value to NaN; parity with Python, no abort."""
    reference, candidate = Reference(), actor_module.BarStatsCalculator()
    for calc in (reference, candidate):
        calc.update_oi(60000.0)
        calc.update_trade({"timestamp": START_MS, "price": 1.0, "quantity": 1.0, "is_buyer_maker": False})
        calc.update_oi(math.nan)
    for t in range(1, 12):
        trade = {"timestamp": START_MS + t * WINDOW_MS, "price": 1.0, "quantity": 1.0, "is_buyer_maker": False}
        assert repr(candidate.update_trade(trade)) == repr(reference.update_trade(trade))
    assert math.isnan(candidate.get_history("5m")[0]["oi_change"])


def test_nullable_oi_parquet_does_not_abort_boundary_tick(tmp_path):
    import pandas as pd
    from backend_nautilus.data.oi_lookup import OILookup

    p = tmp_path / "btcusdt" / "oi_history" / "null.parquet"
    p.parent.mkdir(parents=True)
    pd.DataFrame({
        "timestamp": [START_MS, START_MS + WINDOW_MS],
        "sum_open_interest": [60000.0, None],
    }).to_parquet(p)
    before = p.read_bytes()
    actor = SimpleNamespace(
        _registry=RegistryAdapter(),
        _bar_stats_calc=actor_module.BarStatsCalculator(),
        _oi_lookup=OILookup(tmp_path),
        _tfs_by_duration=sorted(actor_module.TIMEFRAMES.items(), key=lambda x: x[1]),
        _last_ps_ms=dict.fromkeys(actor_module.TIMEFRAMES, 0),
        _warned_missing_oi=False,
    )
    try:
        for t in (START_MS, START_MS + WINDOW_MS):
            actor_module.BarStatsActor.on_trade_tick(actor, SimpleNamespace(
                ts_event=t * 1_000_000, price=60000.0, size=0.01,
                aggressor_side=actor_module.AggressorSide.BUYER,
            ))
    finally:
        assert p.read_bytes() == before
    assert math.isnan(actor._bar_stats_calc.get_history("5m")[0]["oi_change"])


def test_pickled_calculator_loads_in_a_fresh_process():
    import subprocess
    import sys

    calc = actor_module.BarStatsCalculator()
    calc.update_trade({"timestamp": START_MS, "price": 1.0, "quantity": 1.0, "is_buyer_maker": False})
    code = ("import pickle,sys; c=pickle.loads(sys.stdin.buffer.read()); "
            "print(type(c).__module__, type(c).__name__)")
    out = subprocess.run([sys.executable, "-B", "-c", code], input=pickle.dumps(calc, protocol=5),
                         capture_output=True, check=True)
    assert out.stdout.decode().split() == ["backend_nautilus.native.barstats_native", "BarStatsCalculator"]


@pytest.mark.parametrize("bad_digest", [False, True])
def test_loader_rejects_wrong_artifact_before_extension_loading(monkeypatch, tmp_path, bad_digest):
    native = importlib.import_module("backend_nautilus.native.barstats_native")
    artifact = tmp_path / "rtb_barstats.pyd"
    artifact.write_bytes(b"not a native module")
    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    monkeypatch.setattr(native, "PYD_PATH", artifact)

    def unexpected_loader(*args, **kwargs):
        raise AssertionError("extension loading must not be attempted")

    if bad_digest:
        monkeypatch.setattr(native, "ExtensionFileLoader", unexpected_loader)
        with pytest.raises(ImportError, match="native BarStats extension unavailable or invalid: SHA-256 mismatch"):
            native.load_native("0" * 64)
    else:
        with pytest.raises(ImportError, match="native BarStats extension unavailable or invalid"):
            native.load_native(digest)


def test_loader_requires_the_actor_pinned_digest():
    native = importlib.import_module("backend_nautilus.native.barstats_native")
    with pytest.raises(ImportError, match="SHA-256 mismatch"):
        native.load_native("f" * 64)
