"""Native Footprint and Sweep: ordered actor-stream parity, checkpoints, loader guards.

The Python ``FootprintCalculator`` and ``SweepDetector`` remain the oracles. The
unchanged actor methods are driven on a stand-in; every registry write is traced
in order and compared, uninterrupted and after a production checkpoint.
"""
from __future__ import annotations

import hashlib
import importlib
import io
import json
import random
from collections import deque
from types import SimpleNamespace

import pytest

from backend_nautilus.backtest import state_checkpoint as ckpt
from backend_nautilus.indicators.orderflow import footprint_actor as fa
from backend_nautilus.indicators.orderflow import sweep_actor as sa
from backend_nautilus.indicators.orderflow.footprint import FootprintCalculator, TIMEFRAMES
from backend_nautilus.indicators.orderflow.sweep import SweepDetector
from backend_nautilus.registry.adapter import RegistryAdapter
from nautilus_trader.model.enums import AggressorSide
from nautilus_trader.model.identifiers import InstrumentId

START_MS = 1767312000000  # aligned to every timeframe


class _Trace(RegistryAdapter):
    def __init__(self):
        super().__init__()
        self.digest = hashlib.sha256()
        self.count = 0
        self.sweeps = 0

    def set(self, key, value):
        super().set(key, value)
        self.sweeps += key == "sweep_detected" and bool(value)
        self.digest.update(json.dumps((key, value), separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n")
        self.count += 1


def _checkpoint(registry, state):
    buf = io.BytesIO()
    ckpt._Pickler(buf, registry=registry, actors=[], snapper=object()).dump(state)
    buf.seek(0)
    return ckpt._Unpickler(buf, registry=registry, actors=[], snapper=None).load()


def _bar(bar_type, end_ms, close):
    return SimpleNamespace(bar_type=bar_type, ts_event=end_ms * 1_000_000, ts_init=end_ms * 1_000_000, close=close)


class _FootprintStub:
    on_trade_tick = fa.FootprintActor.on_trade_tick
    _publish_live_indicators = fa.FootprintActor._publish_live_indicators
    on_bar = fa.FootprintActor.on_bar
    _open_all_periods = fa.FootprintActor._open_all_periods

    def __init__(self, calc, registry):
        self._calc, self._registry = calc, registry
        self._replay_start_ms = START_MS
        self._last_live_publish_ts_ms = -fa.FOOTPRINT_LIVE_PUBLISH_THROTTLE_MS

    def publish_data(self, data_type, snapshot):
        self._registry.set(f"__snapshot_{snapshot.tf}", snapshot.indicators)


def _footprint_stream(factory, ticks=8_000, restore=False):
    rng = random.Random(271828)
    registry = _Trace()
    actor = _FootprintStub(factory(), registry)
    actor._open_all_periods(START_MS)
    for tf in fa._ALL_TFS:
        klines = []
        for _ in range(3):
            low = 95_000.0 + rng.randrange(-300, 300)
            klines.append({"low": low, "high": low + rng.randrange(0, 120), "volume": rng.choice((0.0, 1.5, 3.25, 12.0)),
                           "taker_buy_base_vol": rng.choice((0.0, 0.5, 2.0, 20.0))})
        actor._calc.seed_live_bar_from_klines(tf, klines)
    inst = InstrumentId.from_str(fa.INSTRUMENT_ID_STR)
    bar_types = {tf: fa._make_bar_type_agg(inst, tf) for tf in fa._ALL_TFS}
    ends = {tf: START_MS + TIMEFRAMES[tf] * 1000 for tf in fa._ALL_TFS}
    ts, price = START_MS, 95_000.0
    for i in range(ticks):
        ts += rng.choice((0, 50, 400, 2_500, 30_000))
        if i % 1500 == 0 and i:
            ts += 3 * 3_600_000
        for tf in fa._ALL_TFS:
            while ts > ends[tf]:
                actor.on_bar(_bar(bar_types[tf], ends[tf], price))
                ends[tf] += TIMEFRAMES[tf] * 1000
        price = max(1.0, price + rng.randrange(-60, 61) * 0.5)
        side = AggressorSide.SELLER if rng.randrange(2) else AggressorSide.BUYER
        actor.on_trade_tick(SimpleNamespace(trade_id=f"t{i}", ts_event=ts * 1_000_000, price=price,
                                            size=rng.choice((0.001, 0.003, 0.01, 0.125, 0.5, 2.0)), aggressor_side=side))
        if restore and i == ticks // 2:
            actor._calc, actor._last_live_publish_ts_ms = _checkpoint(
                registry, (actor._calc, actor._last_live_publish_ts_ms))
    return {"writes": registry.count, "sha256": registry.digest.hexdigest()}


class _SweepStub:
    on_trade_tick = sa.SweepActor.on_trade_tick
    on_bar = sa.SweepActor.on_bar

    def __init__(self, calc, registry):
        self._calc, self._registry = calc, registry
        self._last_publish_ts_ms = -sa.SWEEP_PUBLISH_THROTTLE_MS

    def publish_data(self, data_type, snapshot):
        self._registry.set(f"__snapshot_{snapshot.tf}", snapshot.indicators)


def _sweep_stream(factory, ticks=20_000, restore=False):
    rng = random.Random(314159)
    registry = _Trace()
    actor = _SweepStub(factory(), registry)
    inst = InstrumentId.from_str(sa.INSTRUMENT_ID_STR)
    tf_ms = {"5m": 300_000, "15m": 900_000, "1h": 3_600_000}
    bar_types = {tf: sa._make_bar_type_agg(inst, tf) for tf in tf_ms}
    ends = {tf: START_MS + ms for tf, ms in tf_ms.items()}
    ts, price, burst, side = START_MS, 95_000.0, 0, AggressorSide.BUYER
    for i in range(ticks):
        if burst:
            ts += rng.choice((0, 3, 10, 25))
            price += (0.5 if side == AggressorSide.BUYER else -0.5) * rng.choice((0, 1, 2, 4))
            burst -= 1
        else:
            ts += rng.choice((0, 40, 150, 900, 4_000))
            price = max(1.0, price + rng.randrange(-20, 21) * 0.5)
            side = AggressorSide.SELLER if rng.randrange(2) else AggressorSide.BUYER
            if rng.random() < 0.05:
                burst = rng.randrange(3, 12)
        if i % 4000 == 0 and i:
            ts += 2 * 3_600_000
        for tf in tf_ms:
            while ts > ends[tf]:
                actor.on_bar(_bar(bar_types[tf], ends[tf], price))
                ends[tf] += tf_ms[tf]
        actor.on_trade_tick(SimpleNamespace(ts_event=ts * 1_000_000, price=price,
                                            size=rng.choice((0.001, 0.004, 0.02, 0.05, 0.3)), aggressor_side=side))
        if restore and i == ticks // 2:
            actor._calc, actor._last_publish_ts_ms = _checkpoint(registry, (actor._calc, actor._last_publish_ts_ms))
    return {"writes": registry.count, "sweeps": registry.sweeps, "sha256": registry.digest.hexdigest()}


def test_actors_bind_pinned_native_classes():
    for actor_module, native_name, digest_name, reference in (
        (fa, "backend_nautilus.native.footprint_native", "FOOTPRINT_NATIVE_SHA256", FootprintCalculator),
        (sa, "backend_nautilus.native.sweep_native", "SWEEP_NATIVE_SHA256", SweepDetector),
    ):
        native = importlib.import_module(native_name)
        digest = getattr(actor_module, digest_name)
        with native.PYD_PATH.open("rb") as artifact:
            assert hashlib.file_digest(artifact, "sha256").hexdigest() == digest
        assert native.PYD_PATH.parent.name == digest[:16]
    assert issubclass(fa.NativeFootprintCalculator, FootprintCalculator)
    assert issubclass(sa.NativeSweepDetector, SweepDetector)
    assert type(fa.FootprintActor(registry=RegistryAdapter())._calc) is fa.NativeFootprintCalculator
    assert type(sa.SweepActor(registry=RegistryAdapter())._calc) is sa.NativeSweepDetector


@pytest.mark.parametrize("restore", [False, True])
def test_footprint_actor_stream_matches_python(restore):
    expected = _footprint_stream(FootprintCalculator)
    assert expected["writes"] > 100_000
    assert _footprint_stream(fa.NativeFootprintCalculator, restore=restore) == expected


@pytest.mark.parametrize("restore", [False, True])
def test_sweep_actor_stream_matches_python(restore):
    expected = _sweep_stream(SweepDetector)
    assert expected["sweeps"] > 1_000
    assert _sweep_stream(sa.NativeSweepDetector, restore=restore) == expected


def test_footprint_profile_edges_match_python():
    reference, native = FootprintCalculator(), fa.NativeFootprintCalculator()
    rng = random.Random(5)
    for _ in range(3_000):
        fp = {}
        for _ in range(rng.randrange(0, 14)):
            level = 95_000.0 + 10.0 * rng.randrange(-8, 8)
            fp[level] = {"buy_vol": rng.choice((0.0, 0.1, 0.5, 1.0, 1e-9)),
                         "sell_vol": rng.choice((0.0, 0.1, 0.5, 1.0)), "trade_count": rng.randrange(0, 4)}
        assert repr(native._build_profile(fp)) == repr(reference._build_profile(fp))


def test_sweep_window_edges_match_python():
    reference, native = SweepDetector(), sa.NativeSweepDetector()
    rng = random.Random(9)
    found = 0
    for _ in range(10_000):
        side, price, window = rng.choice(("BUY", "SELL")), 95_000.0, []
        for _ in range(rng.randrange(0, 9)):
            if rng.random() < 0.3:
                side = "SELL" if side == "BUY" else "BUY"
            price += rng.choice((-1.0, -0.5, 0.0, 0.5, 1.0))
            window.append({"ts": 1, "price": price, "qty": rng.choice((0.001, 0.0125, 0.05, 0.2, 1e-9)), "side": side})
        a = reference._analyze_window(list(window), 123)
        assert repr(native._analyze_window(deque(window), 123)) == repr(a)
        found += a is not None
    assert found > 100


@pytest.mark.parametrize("module", ["footprint_native", "sweep_native"])
def test_loader_rejects_wrong_digest_before_loading(monkeypatch, tmp_path, module):
    native = importlib.import_module(f"backend_nautilus.native.{module}")
    artifact = tmp_path / "x.pyd"
    artifact.write_bytes(b"not a native module")
    monkeypatch.setattr(native, "PYD_PATH", artifact)

    def unexpected(*args, **kwargs):
        raise AssertionError("extension loading must not be attempted")

    monkeypatch.setattr(native, "ExtensionFileLoader", unexpected)
    with pytest.raises(ImportError, match="SHA-256 mismatch"):
        native.load_native("0" * 64)


def test_footprint_nonfinite_seed_preserves_oracle_bits():
    """Independent-verifier regression: NaN then +inf kline volumes via seeding."""
    import struct

    klines = [
        dict(low=95000., high=95050., volume=float("nan"), taker_buy_base_vol=0.),
        dict(low=95000., high=95050., volume=float("inf"), taker_buy_base_vol=0.25),
    ]
    outputs = []
    for cls in (FootprintCalculator, fa.NativeFootprintCalculator):
        calc = cls()
        calc.open_period("1h", START_MS)
        assert calc.seed_live_bar_from_klines("1h", klines) == 2
        live = calc.get_live_indicators("1h")
        outputs.append(struct.pack(">dd", live["footprint_live_total_vol_1h"],
                                   live["footprint_live_profile_1h"][0]["total_vol"]))
    assert outputs[0] == outputs[1]


def _same(a, b):
    """Exact equality including float bits and Python types."""
    import struct

    if isinstance(a, float) or isinstance(b, float):
        return type(a) is type(b) and struct.pack(">d", a) == struct.pack(">d", b)
    if isinstance(a, dict):
        return type(b) is dict and list(a) == list(b) and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)):
        return type(a) is type(b) and len(a) == len(b) and all(map(_same, a, b))
    return type(a) is type(b) and a == b


@pytest.mark.parametrize("fp", [
    {float("nan"): {"buy_vol": 1.0, "sell_vol": 0.0, "trade_count": 1},
     1.0: {"buy_vol": 1.0, "sell_vol": 0.0, "trade_count": 1}},
    {2**53 + 1: {"buy_vol": 1.0, "sell_vol": 0.0, "trade_count": 1},
     2**53: {"buy_vol": 1.0, "sell_vol": 0.0, "trade_count": 1}},
    {95000.0: {"buy_vol": 1, "sell_vol": 2, "trade_count": 1},
     95010.0: {"buy_vol": 0.5, "sell_vol": 0.0, "trade_count": 1}},
    {95000.0: {"buy_vol": float("inf"), "sell_vol": float("-inf"), "trade_count": 1},
     95010.0: {"buy_vol": 0.5, "sell_vol": float("nan"), "trade_count": 1}},
])
def test_footprint_irregular_buckets_use_python(fp):
    assert _same(fa.NativeFootprintCalculator()._build_profile(dict(fp)),
                 FootprintCalculator()._build_profile(dict(fp)))


@pytest.mark.parametrize("window", [
    [{"ts": 1, "qty": 0.001, "side": "BUY"}],
    [{"ts": 1, "price": 1.0, "qty": 0.2, "side": None}, {"ts": 1, "price": 2.0, "qty": 0.2, "side": "BUY"}],
    [{"ts": 1, "price": p, "qty": 0.2, "side": "BUY"} for p in (2**53, 2**53 + 1, 2**53 + 2)],
    [{"ts": 1, "price": p, "qty": 0.2, "side": "BUY"} for p in (5, 6, 7)],
    [{"ts": 1, "price": p, "qty": 0.2, "side": "BUY"} for p in (1.0, float("nan"), 2.0, 3.0)],
])
def test_sweep_irregular_windows_use_python(window):
    expected = SweepDetector()._analyze_window(list(window), 123)
    assert _same(sa.NativeSweepDetector()._analyze_window(deque(window), 123), expected)


def test_sweep_percentiles_tolerate_missing_score():
    ref, native = SweepDetector(), sa.NativeSweepDetector()
    for calc in (ref, native):
        for n in range(6):
            calc._snap_history["5m"].append({"ts": n, "count": n, "buy_count": 0, "sell_count": 0,
                                              "max_score": float(n), "avg_score": 0.0})
        calc._window_5m.append({"ts": 1, "direction": "BUY"})
    assert _same(native._get_percentile_stats("5m"), ref._get_percentile_stats("5m"))


def test_sweep_dense_window_is_not_quadratic():
    import time

    window = deque({"ts": 1, "price": 95_000.0 + i * 0.5, "qty": 0.01, "side": "BUY"} for i in range(5_000))
    ref, native = SweepDetector(), sa.NativeSweepDetector()
    t = time.perf_counter(); expected = ref._analyze_window(list(window), 1); py = time.perf_counter() - t
    t = time.perf_counter(); got = native._analyze_window(window, 1); nat = time.perf_counter() - t
    assert _same(got, expected)
    assert nat < py, (nat, py)
