"""Ordered OHLCV writes must match the Python calculator at boundaries."""
import pickle

from backend_nautilus.indicators.general.ohlcv import OHLCVCalculator
import importlib.util


def test_trade_writes_and_checkpoint_match_python():
    assert importlib.util.find_spec("backend_nautilus.native.engine_native") is not None, "native engine is unavailable"
    from backend_nautilus.native.engine_native import IndicatorEngine
    oracle = OHLCVCalculator()
    native = IndicatorEngine()
    keys = native.key_table()
    trades = [(0, 100.0, 0.00005), (299999, 101.0, 0.0001),
              (300000, 98.0, 0.00005), (900000, 99.0, 1.23445),
              (86400000, 102.0, 2.0)]
    for i, (ts, price, qty) in enumerate(trades):
        expected = [(key, value) for fields in oracle.update(
            {"timestamp": ts, "price": price, "quantity": qty}).values()
                    for key, value in fields.items()]
        actual = [(keys[key], value) for key, value in native.on_trade(ts * 1000000, price, qty, False)]
        assert actual == expected
        assert native.history_lengths() == [len(oracle.get_history(tf)) for tf in ("5m", "15m", "1h", "4h", "1D")]
        if i == 2:
            native = pickle.loads(pickle.dumps(native))
    for tf in ("5m", "15m", "1h", "4h", "1D"):
        assert native.get_history(tf) == oracle.get_history(tf)
        assert native.on_period_close(tf) == oracle.on_period_close(tf)


def test_history_lengths_cap_and_checkpoint():
    from backend_nautilus.native.engine_native import IndicatorEngine
    engine = IndicatorEngine()
    for i in range(105):
        engine.on_trade(i * 300_000_000_000, 100.0, 1.0, False)
    restored = pickle.loads(pickle.dumps(engine))
    assert engine.history_lengths() == restored.history_lengths() == [100, 34, 8, 2, 0]
    assert engine.get_history("5m") == restored.get_history("5m")


def test_bar_writes_match_actor_order_and_guards():
    from backend_nautilus.native.engine_native import IndicatorEngine
    engine = IndicatorEngine()
    keys = engine.key_table()
    writes = engine.on_bar("5m", 300000000000, 99.0, 105.0, 98.0, 101.0, 0.0)
    assert [(keys[k], v) for k, v in writes] == [
        ("ohlcv_close", 101.0), ("ohlcv_5m_high", 105.0),
        ("ohlcv_5m_low", 98.0), ("ohlcv_5m_open", 99.0),
        ("ohlcv_5m_close", 101.0), ("ohlcv_5m_volume", 0.0),
    ]
    assert engine.on_bar("5m", 0, 0.0, -1.0, 0.0, -1.0, -1.0) == []
    assert engine.on_bar("unknown", 0, 1.0, 1.0, 1.0, 1.0, 1.0) == []


def test_actor_selection_and_cache_identity(monkeypatch, tmp_path):
    from backend_nautilus.backtest.engine_runner import _make_ohlcv_actor
    from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus
    from backend_nautilus.registry.adapter import RegistryAdapter
    monkeypatch.delenv("RTB_NATIVE_ENGINE", raising=False)
    off = _make_ohlcv_actor(RegistryAdapter(), tmp_path)
    off_hash = _compute_hash_for_backend_nautilus()
    assert type(off).__name__ == "OHLCVActor"
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "ohlcv")
    on = _make_ohlcv_actor(RegistryAdapter(), tmp_path)
    assert type(on).__name__ == "NativeEngineActor"
    assert _compute_hash_for_backend_nautilus() != off_hash


def test_native_hash_binds_artifact_and_host(monkeypatch, tmp_path):
    import shutil
    import pytest
    from pathlib import Path
    from backend_nautilus.backtest.cache import CacheContractError, _compute_hash_for_backend_nautilus
    from backend_nautilus.indicators.native_engine_actor import NATIVE_ENGINE_SHA256
    root = Path(__file__).resolve().parents[2]
    relative = ["backend_nautilus/indicators/native_engine_actor.py",
                "backend_nautilus/native/engine_native.py",
                "backend_nautilus/native/footprint_native.py",
                f"backend_nautilus/native/artifacts/{NATIVE_ENGINE_SHA256[:16]}/rtb_indicator_engine.pyd"]
    for name in relative:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / name, target)
    shutil.copytree(root / "backend_nautilus/native/engine/src", tmp_path / "backend_nautilus/native/engine/src")
    for name in ("Cargo.toml", "Cargo.lock"):
        shutil.copyfile(root / "backend_nautilus/native/engine" / name, tmp_path / "backend_nautilus/native/engine" / name)
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "ohlcv")
    initial = _compute_hash_for_backend_nautilus(tmp_path)
    host = tmp_path / relative[0]
    host.write_bytes(host.read_bytes() + b"\n# changed\n")
    assert _compute_hash_for_backend_nautilus(tmp_path) != initial
    artifact = tmp_path / relative[-1]
    artifact.write_bytes(artifact.read_bytes() + b"x")
    with pytest.raises(CacheContractError, match="digest mismatch"):
        _compute_hash_for_backend_nautilus(tmp_path)
