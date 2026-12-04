"""Engine selection and source binding are visible in persisted evidence."""
import json
import logging
import pytest


@pytest.mark.parametrize("selection", ["", "ohlcv,vwap_multiperiod", "delta", "extras", "velocity", "level_rejection", "trapped", "flow_confluence", "vwap", "oi_tracker", "funding", "funding,oi_tracker", "net_positions"])
def test_replay_live_and_supervisor_provenance(monkeypatch, tmp_path, caplog, selection):
    from scripts import run_backtest_nautilus as replay, run_live_nautilus as live, trading_supervisor as supervisor
    from backend_nautilus.native.engine_native import PINNED_SHA256
    monkeypatch.setenv("RTB_NATIVE_ENGINE", selection)
    expected = {"selection": ",".join(sorted(selection.split(','))) if selection else "python", "artifact_sha256": PINNED_SHA256 if selection else "python"}
    monkeypatch.setattr(replay, "_build_report_text", lambda **kwargs: "report")
    replay._save_outputs(str(tmp_path), "example", "2026-01-01", "2026-01-02", 1000, 1, 0, 0, "nautilus_trade_fill", [], {}, [])
    assert json.loads((tmp_path / "metrics.json").read_text())["indicator_engine"] == expected
    live._save_state(str(tmp_path / "live.json"), "example", 1000, None)
    assert json.loads((tmp_path / "live.json").read_text())["indicator_engine"] == expected
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    import time
    args = SimpleNamespace(strategy="example", testnet=False, mainnet_exec=False, testnet_exec=False)
    strategy = SimpleNamespace(_sim=None, _native_current_equity=1000.0, native_trades_for_metrics=lambda: [], _current_position=None, signals=[], _freshness_tracker=None, portfolio=None)
    registry = MagicMock()
    registry.get.return_value = None
    publisher = live._PublisherThread(strategy, registry, args, time.time(), 1000, str(tmp_path / "snapshot.json"), str(tmp_path / "snapshot.tmp"))
    snapshot = publisher._build_snapshot()
    live._atomic_write_json(str(tmp_path / "snapshot.json"), snapshot)
    assert json.loads((tmp_path / "snapshot.json").read_text())["indicator_engine"] == expected
    spec = supervisor.NodeSpec("test", "example", "test")
    node = supervisor.NodeSupervisor(spec, str(tmp_path), spawn_fn=lambda cmd: object())
    with caplog.at_level(logging.INFO):
        node.start(0.0)
    assert expected["selection"] in caplog.text
    assert expected["artifact_sha256"] in caplog.text


def test_pinned_source_digest_matches_committed_inputs():
    from backend_nautilus.native.engine_native import SOURCE_SHA256
    from backend_nautilus.native.engine_provenance import source_sha256
    assert source_sha256() == SOURCE_SHA256


def test_native_cache_refuses_source_digest_drift(monkeypatch):
    from backend_nautilus.backtest.cache import CacheContractError, _compute_hash_for_backend_nautilus
    from backend_nautilus.native import engine_provenance
    from backend_nautilus.native import engine_native
    monkeypatch.setenv("RTB_NATIVE_ENGINE", "ohlcv")
    original_hash = _compute_hash_for_backend_nautilus()
    monkeypatch.setattr(engine_provenance, "source_sha256", lambda *args: "0" * 64)
    with pytest.raises(CacheContractError, match="source digest mismatch"):
        _compute_hash_for_backend_nautilus()
    monkeypatch.setattr(engine_native, "SOURCE_SHA256", "0" * 64)
    assert _compute_hash_for_backend_nautilus() != original_hash
    monkeypatch.delenv("RTB_NATIVE_ENGINE")
    assert _compute_hash_for_backend_nautilus()


def test_source_digest_changes_with_rust_input(tmp_path):
    from backend_nautilus.native.engine_provenance import source_sha256
    src = tmp_path / "src"
    src.mkdir()
    (src / "lib.rs").write_text("one", encoding="utf-8")
    (tmp_path / "Cargo.toml").write_text("manifest", encoding="utf-8")
    (tmp_path / "Cargo.lock").write_text("lock", encoding="utf-8")
    before = source_sha256(tmp_path)
    (src / "lib.rs").write_text("two", encoding="utf-8")
    assert source_sha256(tmp_path) != before
