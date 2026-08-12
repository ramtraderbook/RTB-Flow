"""Tests for the paper-trade-persistence graceful-shutdown fix in
scripts/run_live_nautilus.py.

Guards the ORDERING bug: the pre-fix _PublisherThread.stop() overwrote
snapshot.json with a slim {"status": "offline"} sentinel, discarding
trade_history at the exact moment a graceful shutdown force-closes any open
position (on_stop() -> close_all_positions(), appending the final trade).

This module imports scripts/run_live_nautilus.py directly. Only the
top-level imports (stdlib) are required — nautilus_trader imports inside the
module are function-local, so this does NOT require the .venv-nautilus
interpreter to import successfully. It is still recommended to run these
tests under .venv-nautilus per docs/NAUTILUS_BACKTESTER_USAGE.md conventions.

Run:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        -m pytest backend_nautilus/tests/test_live_shutdown_persistence.py -q --tb=short
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import inspect
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import scripts.run_live_nautilus as runner


def test_loaded_strategy_keeps_original_bytes_and_hash_after_yaml_mutation(tmp_path):
    """The live authority must be the bytes loaded before any later file edit."""
    from backend_nautilus.signals.strategy_loader import load_loaded_strategy

    strategy_path = tmp_path / "candidate.yaml"
    original = (
        Path(__file__).resolve().parents[2] / "backend" / "signals" / "strategies" / "momentum_long.yaml"
    ).read_bytes()
    strategy_path.write_bytes(original)

    loaded = load_loaded_strategy(str(strategy_path))
    strategy_path.write_bytes(b"name: edited-after-load\n")

    assert loaded.raw_bytes == original
    assert loaded.sha256 == hashlib.sha256(original).hexdigest()
    assert loaded.file_stem == "candidate"


def test_live_startup_consumers_use_preloaded_strategy_without_path_rereads(tmp_path, monkeypatch):
    """Coverage and actor planning must consume the immutable loaded object."""
    from backend_nautilus.signals import strategy_loader

    strategy_path = tmp_path / "candidate.yaml"
    strategy_path.write_bytes(
        (Path(__file__).resolve().parents[2] / "backend" / "signals" / "strategies" / "momentum_long.yaml").read_bytes()
    )
    loaded = strategy_loader.load_loaded_strategy(str(strategy_path))

    def _reread_forbidden(*args, **kwargs):
        raise AssertionError("live startup reread the YAML path")

    monkeypatch.setattr(strategy_loader, "load_strategies", _reread_forbidden)
    runner._check_live_feed_coverage("candidate", str(tmp_path), loaded_strategy=loaded)
    assert isinstance(
        runner._layering_actor_needed("candidate", str(tmp_path), loaded_strategy=loaded), bool
    )


def test_snapshot_retains_candidate_provenance_on_final_write(rln, tmp_path):
    """An offline snapshot must retain the exact campaign provenance tuple."""
    snapshot_path = tmp_path / "snapshot.json"
    ledger = [{"id": 1, "pnl_net": 10.0, "duration_seconds": 60}]
    publisher = _make_publisher(rln, snapshot_path, ledger)
    publisher._args.campaign_id = "campaign-1"
    publisher._args.candidate_id = "candidate-1"
    publisher._args.strategy_yaml_sha256 = "a" * 64

    publisher.write_final_snapshot()

    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert snapshot["status"] == "offline"
    assert snapshot["campaign_id"] == "campaign-1"
    assert snapshot["candidate_id"] == "candidate-1"
    assert snapshot["strategy"] == "momentum_long"
    assert snapshot["strategy_yaml_sha256"] == "a" * 64


def test_campaign_launch_preflight_requires_paired_ids_and_matching_minted_hash():
    """Unbound sessions stay monitorable; bound ones must match the minted row."""
    from backend_nautilus.campaign.errors import CandidateNotFound

    class _Store:
        def get_campaign(self, campaign_id):
            return {"campaign_id": campaign_id} if campaign_id == "campaign-1" else None

        def get_candidate(self, candidate_id):
            if candidate_id != "candidate-1":
                return None
            return {
                "campaign_id": "campaign-1",
                "yaml_sha256": "b" * 64,
            }

    assert runner._validate_campaign_launch_identity(
        _Store(), campaign_id=None, candidate_id=None, strategy_yaml_sha256="a" * 64
    ) is None
    with pytest.raises(CandidateNotFound):
        runner._validate_campaign_launch_identity(
            _Store(), campaign_id="campaign-1", candidate_id="missing", strategy_yaml_sha256="a" * 64
        )
    with pytest.raises(ValueError, match="minted YAML hash"):
        runner._validate_campaign_launch_identity(
            _Store(), campaign_id="campaign-1", candidate_id="candidate-1", strategy_yaml_sha256="a" * 64
        )


def test_campaign_preflight_precedes_node_run():
    """Campaign identity must be resolved before the runner can start a node."""
    source = inspect.getsource(runner.main)
    node_run = source.index("# node.run() blocks until shutdown\n        node.run()")
    assert source.index("_validate_campaign_launch_identity(") < node_run


def _load_module():
    """Import scripts/run_live_nautilus.py as a standalone module.

    scripts/ is not normally a package, so we add its parent (worktree root)
    and the scripts dir itself to sys.path for the duration of the import.
    """
    repo_root = Path(__file__).resolve().parents[2]
    scripts_dir = repo_root / "scripts"
    added = []
    for p in (str(repo_root), str(scripts_dir)):
        if p not in sys.path:
            sys.path.insert(0, p)
            added.append(p)
    try:
        return importlib.import_module("run_live_nautilus")
    finally:
        for p in added:
            sys.path.remove(p)


@pytest.fixture(scope="module")
def rln():
    return _load_module()


class _FakeRegistry:
    def get(self, key):
        return None


def _make_publisher(rln_mod, snapshot_path: Path, ledger: list):
    """Build a _PublisherThread wired to a fake native-ledger strategy.

    _sim=None routes _build_snapshot() down the nautilus_trade_fill (native)
    path, reading trade_history from native_trades_for_metrics() — exactly
    the path a real paper session uses.
    """
    strategy = SimpleNamespace(
        _sim=None,
        _native_current_equity=1042.50,
        _current_position=None,
        signals=[],
        native_trades_for_metrics=lambda: list(ledger),
        is_exit_wedged=lambda: False,
    )
    args = argparse.Namespace(strategy="momentum_long", testnet=True, session_id="test_session")
    publisher = rln_mod._PublisherThread(
        strategy=strategy,
        registry=_FakeRegistry(),
        args=args,
        start_ts=time.time(),
        initial_capital=1000.0,
        snapshot_file=str(snapshot_path),
        snapshot_file_tmp=str(snapshot_path) + ".tmp",
        reconciliation=None,
    )
    return publisher


def test_stop_does_not_write_snapshot(rln, tmp_path):
    """publisher.stop() must NOT touch snapshot.json — proves the destructive
    slim-sentinel write was removed."""
    snapshot_path = tmp_path / "snapshot.json"
    ledger = [{"id": 1, "pnl_net": 10.0, "duration_seconds": 60}]
    publisher = _make_publisher(rln, snapshot_path, ledger)

    publisher.stop()

    assert not snapshot_path.exists(), (
        "stop() must not write a snapshot — write_final_snapshot() is the "
        "sole authoritative writer, called AFTER node.stop()"
    )
    assert publisher._stop_event.is_set()


def test_write_final_snapshot_after_stop_includes_trade_appended_post_stop(rln, tmp_path):
    """The final trade appended to the ledger AFTER publisher.stop() (simulating
    on_stop()'s close_all_positions()) must still land in the persisted
    offline snapshot when write_final_snapshot() runs afterwards. This is the
    ordering-bug regression guard."""
    snapshot_path = tmp_path / "snapshot.json"
    ledger = [{"id": 1, "pnl_net": 10.0, "duration_seconds": 60}]
    publisher = _make_publisher(rln, snapshot_path, ledger)

    # 1) Graceful shutdown signals stop() first — must not write anything.
    publisher.stop()
    assert not snapshot_path.exists()

    # 2) node.stop() fires on_stop() -> close_all_positions(), appending the
    #    FINAL forced-close trade to the native ledger AFTER publisher.stop().
    ledger.append({
        "id": 2,
        "pnl_net": -12.5,
        "duration_seconds": 300,
    })

    # 3) main()'s finally block calls write_final_snapshot() AFTER node.stop().
    publisher.write_final_snapshot()

    assert snapshot_path.exists()
    data = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert data["status"] == "offline"
    trade_ids = [t["id"] for t in data["trade_history"]]
    assert trade_ids == [1, 2], (
        f"Expected both trades (including the post-stop() final trade), got {trade_ids}"
    )
    assert data["trade_history"][1]["pnl_net"] == -12.5, (
        "The post-stop() final trade's pnl_net must be captured intact"
    )


def test_write_final_snapshot_never_raises_on_broken_strategy(rln, tmp_path):
    """write_final_snapshot() is best-effort: even if _build_snapshot() raises
    internally, the method itself must not propagate an exception so shutdown
    always completes."""
    snapshot_path = tmp_path / "snapshot.json"

    class _BrokenStrategy:
        _sim = None

        def native_trades_for_metrics(self):
            raise RuntimeError("boom")

    args = argparse.Namespace(strategy="momentum_long", testnet=True, session_id="test_session")
    publisher = rln._PublisherThread(
        strategy=_BrokenStrategy(),
        registry=_FakeRegistry(),
        args=args,
        start_ts=time.time(),
        initial_capital=1000.0,
        snapshot_file=str(snapshot_path),
        snapshot_file_tmp=str(snapshot_path) + ".tmp",
        reconciliation=None,
    )

    # Must not raise — _build_snapshot() catches the ledger-read exception
    # internally and falls back to an empty trade_history.
    publisher.write_final_snapshot()

    assert snapshot_path.exists()
    data = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert data["status"] == "offline"


# ── G9 (fix/live-order-lifecycle-r1) — synchronous flush-on-event ──────────
#
# Closes the "opened-but-not-yet-snapshotted" crash race: a crash in the
# up-to-500ms gap right after a position opens/closes must not leave
# persisted_position=None on restart (which would silently defeat the
# testnet-exec G1/G2 and mainnet F1 fail-closed reconcile guards).


def test_flush_now_writes_a_snapshot_synchronously(rln, tmp_path):
    """publisher.flush_now() must write a snapshot immediately — it does NOT
    wait for the 500ms timer loop (the loop thread is never started here)."""
    snapshot_path = tmp_path / "snapshot.json"
    ledger = [{"id": 1, "pnl_net": 5.0, "duration_seconds": 30}]
    publisher = _make_publisher(rln, snapshot_path, ledger)

    assert not snapshot_path.exists()
    publisher.flush_now()
    assert snapshot_path.exists()

    data = json.loads(snapshot_path.read_text(encoding="utf-8"))
    trade_ids = [t["id"] for t in data["trade_history"]]
    assert trade_ids == [1]


def test_flush_now_reflects_a_position_opened_after_construction(rln, tmp_path):
    """The whole point of G9: a position that becomes visible on the strategy
    AFTER the publisher was constructed (mirrors on_position_opened firing
    mid-session) must be captured by a flush_now() call made right after —
    proving the synchronous hook closes the crash-window gap."""
    snapshot_path = tmp_path / "snapshot.json"
    ledger: list = []
    publisher = _make_publisher(rln, snapshot_path, ledger)

    # Simulate on_position_opened setting _current_position on the strategy.
    publisher._strategy._current_position = {
        "side": "LONG", "entry_price": 50000.0, "quantity": 0.01,
    }
    publisher.flush_now()

    assert snapshot_path.exists()
    data = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert data["position"] is not None


def test_flush_now_never_raises_on_broken_strategy(rln, tmp_path):
    """Best-effort: a snapshot-build failure inside flush_now() must never
    propagate — it is called synchronously on the strategy event thread and
    must never affect order/position handling."""
    snapshot_path = tmp_path / "snapshot.json"

    class _BrokenStrategy:
        _sim = None

        def native_trades_for_metrics(self):
            raise RuntimeError("boom")

    args = argparse.Namespace(strategy="momentum_long", testnet=True, session_id="test_session")
    publisher = rln._PublisherThread(
        strategy=_BrokenStrategy(),
        registry=_FakeRegistry(),
        args=args,
        start_ts=time.time(),
        initial_capital=1000.0,
        snapshot_file=str(snapshot_path),
        snapshot_file_tmp=str(snapshot_path) + ".tmp",
        reconciliation=None,
    )

    # Must not raise.
    publisher.flush_now()


def test_strategy_config_flush_callback_wired_by_main(rln):
    """Static guard: main() must wire strategy_inst._config.live_snapshot_flush_callback
    to publisher.flush_now, right after publisher.start(), before node.run()."""
    import inspect

    source = inspect.getsource(rln.main)
    publisher_start_pos = source.index("publisher.start()")
    wiring_pos = source.index(
        "strategy_inst._config.live_snapshot_flush_callback = publisher.flush_now"
    )
    # The ACTUAL node.run() call (not one of the many docstring/comment
    # mentions of "node.run()" elsewhere in the function) is preceded by this
    # comment immediately above it.
    node_run_pos = source.index("# node.run() blocks until shutdown\n        node.run()")
    assert publisher_start_pos < wiring_pos < node_run_pos


def test_on_position_opened_calls_flush_hook():
    """Static guard: on_position_opened must call the G9 flush hook."""
    import importlib

    yss = importlib.import_module("backend_nautilus.signals.yaml_signal_strategy")
    src = __import__("inspect").getsource(yss.YAMLSignalStrategy.on_position_opened)
    assert "self._flush_live_snapshot_now()" in src


def test_on_position_closed_calls_flush_hook_on_both_return_paths():
    """Static guard: on_position_closed must call the G9 flush hook on the
    normal-close return path AND the liquidation-halt early-return path
    (which returns before reaching the end of the function)."""
    import importlib

    yss = importlib.import_module("backend_nautilus.signals.yaml_signal_strategy")
    src = __import__("inspect").getsource(yss.YAMLSignalStrategy.on_position_closed)
    assert src.count("self._flush_live_snapshot_now()") >= 2


def test_flush_live_snapshot_now_calls_callback_when_set():
    """`YAMLSignalStrategy._flush_live_snapshot_now` only reads self._config —
    exercise it directly with a minimal stand-in (no full strategy needed)."""
    import importlib
    from types import SimpleNamespace

    yss = importlib.import_module("backend_nautilus.signals.yaml_signal_strategy")
    calls = []
    fake_self = SimpleNamespace(
        _config=SimpleNamespace(live_snapshot_flush_callback=lambda: calls.append(1))
    )
    yss.YAMLSignalStrategy._flush_live_snapshot_now(fake_self)
    assert calls == [1]


def test_flush_live_snapshot_now_noop_when_callback_none():
    import importlib
    from types import SimpleNamespace

    yss = importlib.import_module("backend_nautilus.signals.yaml_signal_strategy")
    fake_self = SimpleNamespace(_config=SimpleNamespace(live_snapshot_flush_callback=None))
    # Must not raise.
    yss.YAMLSignalStrategy._flush_live_snapshot_now(fake_self)


# ── G16 (fix/live-order-lifecycle-r1) — late publisher iteration cannot
# overwrite the final offline snapshot ─────────────────────────────────────
#
# Pre-fix: main()'s shutdown does publisher.stop(); publisher.join(timeout=2.0)
# then write_final_snapshot(). If a run()-loop iteration is still inside
# _build_snapshot() when stop() fires and takes longer than the 2s join
# timeout, join() returns anyway (timed out, not joined), write_final_snapshot()
# persists status="offline" FIRST, and the still-running publisher iteration
# then finishes and writes its own (stale) status="running" snapshot LAST —
# silently discarding the authoritative final marker. The fix: run()'s loop
# re-checks `_stop_event` right after building the snapshot (which can be
# slow) and right before writing it, and skips the write if stop() already
# fired — regardless of how long the build took or whether join() already
# timed out.


def test_late_publisher_iteration_does_not_overwrite_final_snapshot(rln, tmp_path):
    """Simulates the exact G16 race: a publisher run()-loop iteration is deep
    inside a slow _build_snapshot() when stop() is called and the join()
    times out. Once the slow build finally completes, the loop's own write
    must be skipped (stop was signaled), so a subsequently-written final
    offline snapshot is never clobbered by a stale 'running' write that
    lands after it."""
    snapshot_path = tmp_path / "snapshot.json"
    ledger = [{"id": 1, "pnl_net": 10.0, "duration_seconds": 60}]
    publisher = _make_publisher(rln, snapshot_path, ledger)

    import threading as _threading

    build_started = _threading.Event()
    release_build = _threading.Event()
    real_build_snapshot = publisher._build_snapshot

    def _slow_build_snapshot():
        build_started.set()
        # Block here until the test explicitly releases it — simulates a
        # _build_snapshot() call that outlives the 2s join() timeout.
        release_build.wait(timeout=5.0)
        return real_build_snapshot()

    publisher._build_snapshot = _slow_build_snapshot

    publisher.start()
    assert build_started.wait(timeout=2.0), "publisher never entered _build_snapshot()"

    # main()'s shutdown sequence: stop() first, then a join() that (in the
    # real race) times out because the build is still blocked.
    publisher.stop()
    publisher.join(timeout=0.2)
    assert publisher.is_alive(), "test setup: publisher must still be blocked in the slow build"

    # main()'s finally block proceeds anyway and persists the authoritative
    # final snapshot — this is the "join() timed out" branch of the race.
    ledger.append({"id": 2, "pnl_net": -12.5, "duration_seconds": 300})
    publisher.write_final_snapshot()

    data = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert data["status"] == "offline"
    assert [t["id"] for t in data["trade_history"]] == [1, 2]

    # NOW let the slow, stale, in-flight run()-loop iteration finish. Before
    # the G16 fix this would _atomic_write_json a status="running" snapshot,
    # clobbering the offline one written above.
    release_build.set()
    publisher.join(timeout=5.0)
    assert not publisher.is_alive(), "publisher thread must have exited"

    final_data = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert final_data["status"] == "offline", (
        "a late/slow publisher iteration overwrote the authoritative final "
        "offline snapshot with a stale 'running' one — G16 regression"
    )
    assert [t["id"] for t in final_data["trade_history"]] == [1, 2]


def test_flush_live_snapshot_now_swallows_callback_exception():
    import importlib
    from types import SimpleNamespace

    yss = importlib.import_module("backend_nautilus.signals.yaml_signal_strategy")

    def _boom():
        raise RuntimeError("boom")

    fake_self = SimpleNamespace(_config=SimpleNamespace(live_snapshot_flush_callback=_boom))
    # Must not raise — best-effort, never affects order/position handling.
    yss.YAMLSignalStrategy._flush_live_snapshot_now(fake_self)


# ── G7 (JD RONDA 2 re-audit) — shutdown must not persist a FALSE "flat" while
# an exit order is still pending/unconfirmed ────────────────────────────────
#
# Context: `on_stop()` may deliberately SKIP re-submitting a force-close when a
# condition exit was already in flight ("preserving existing pending native
# exit" branch), or an async exit submitted by `on_stop()` itself may not be
# CONFIRMED before `main()`'s shutdown `finally` block reads state. The fix:
# right before `_save_state`, if `_pending_native_exit is not None`, (a)
# attempt one bounded best-effort `close_all_positions()` re-assertion, then
# (b) re-read state and NEVER let `position_data` collapse to `None` while
# `_pending_native_exit` is still non-None — persist an honest, minimal
# non-flat marker instead so a restart's reconcile_* function sees a non-None
# `position` and applies its existing safe policy (flat_restart /
# refuse-to-arm) instead of arming fresh over a possibly-still-open venue
# position.
#
# The G7 logic lives inline in `main()`'s shutdown `finally` block (not
# independently callable without a full TradingNode), so it is exercised two
# ways: (1) a static source-order guard proving the re-assertion + honest
# marker precede `_save_state`, mirroring this file's existing
# `test_strategy_config_flush_callback_wired_by_main` pattern; and (2) direct
# tests of the reconcile_* consumers proving the synthesized minimal dict (not
# a full `_serialize_open_position` payload) is sufficient to trip their
# existing non-None-position safe path — the actual contract this fix
# depends on.


def test_g7_shutdown_reasserts_close_and_persists_honestly_before_save_state(rln):
    """Static guard: main()'s shutdown finally block must (in this order)
    read `_pending_native_exit`, attempt a re-assertion `close_all_positions`
    call gated on it being non-None, synthesize the honest `unconfirmed_exit`
    marker when `_current_position` is still None afterward, and only THEN
    call `_save_state` — never persisting a bare `None` position while an
    exit is still pending."""
    source = inspect.getsource(rln.main)

    pending_exit_read_pos = source.index(
        'pending_exit = getattr(strategy_inst, "_pending_native_exit", None)'
    )
    reassert_pos = source.index(
        "strategy_inst.close_all_positions(strategy_inst._instrument_id)"
    )
    marker_pos = source.index('"unconfirmed_exit": True,')
    save_state_pos = source.index(
        "_save_state(_state_file, args.strategy, final_capital, position_data)"
    )

    assert pending_exit_read_pos < reassert_pos < marker_pos < save_state_pos


def test_g7_persisted_unconfirmed_exit_marker_trips_paper_flat_restart():
    """The minimal `{"unconfirmed_exit": True, ...}` marker (NOT a full
    `_serialize_open_position` payload) must still be treated as a non-None
    persisted position by `_reconcile_paper_state` — Sandbox always boots
    FLAT, so this trips the existing safe Case-3 flat_restart policy
    (discarding the phantom rather than resuming/arming over it)."""
    strategy = SimpleNamespace(
        _pending_native_exit=None,
        _pending_native_exit_reason=None,
        _current_position=None,
        _native_open_trade=None,
    )
    calls = {"flat_restart": []}
    strategy.reconcile_flat_restart = lambda persisted_capital=None: calls[
        "flat_restart"
    ].append(persisted_capital)
    strategy.reconcile_resume = lambda portfolio_position: (_ for _ in ()).throw(
        AssertionError("must not resume an unconfirmed-exit marker")
    )

    persisted_state = {
        "position": {
            "unconfirmed_exit": True,
            "exit_reason": "max_hold",
            "intended_price": 50_000.0,
            "intended_time_ms": 1_000.0,
        },
        "capital": 987.65,
    }

    outcome = runner._reconcile_paper_state(strategy, persisted_state, portfolio_position=None)

    assert outcome["outcome"] == "flat_restart"
    assert calls["flat_restart"] == [987.65]


def test_g7_persisted_unconfirmed_exit_marker_refuses_to_arm_mainnet():
    """Same minimal marker on the mainnet lane must trip
    `_reconcile_real_state`'s fail-closed refuse-to-arm policy (ANY persisted
    open position on restart) rather than silently arming fresh."""
    strategy = SimpleNamespace(
        _pending_native_exit=None,
        _pending_native_exit_reason=None,
        _current_position=None,
        _native_open_trade=None,
    )
    strategy.reconcile_flat_restart = lambda persisted_capital=None: (_ for _ in ()).throw(
        AssertionError("must not silently flat_restart a mainnet mid-trade restart")
    )
    strategy.reconcile_resume = lambda portfolio_position: (_ for _ in ()).throw(
        AssertionError("must not resume an unconfirmed-exit marker on mainnet")
    )

    persisted_state = {
        "position": {
            "unconfirmed_exit": True,
            "exit_reason": "end_of_data_force_close",
            "intended_price": 50_000.0,
            "intended_time_ms": 1_000.0,
        },
        "capital": 987.65,
    }

    with pytest.raises(runner.RealReconciliationRefusedError):
        runner._reconcile_real_state(strategy, persisted_state, portfolio_position=None)


def test_g7_persisted_unconfirmed_exit_marker_refuses_to_arm_testnet():
    """Same guard on the testnet-exec lane."""
    strategy = SimpleNamespace(
        _pending_native_exit=None,
        _pending_native_exit_reason=None,
        _current_position=None,
        _native_open_trade=None,
    )
    strategy.reconcile_flat_restart = lambda persisted_capital=None: (_ for _ in ()).throw(
        AssertionError("must not silently flat_restart a testnet mid-trade restart")
    )
    strategy.reconcile_resume = lambda portfolio_position: (_ for _ in ()).throw(
        AssertionError("must not resume an unconfirmed-exit marker on testnet")
    )

    persisted_state = {
        "position": {
            "unconfirmed_exit": True,
            "exit_reason": "take_profit_1",
            "intended_price": 50_000.0,
            "intended_time_ms": 1_000.0,
        },
        "capital": 987.65,
    }

    with pytest.raises(runner.TestnetReconciliationRefusedError):
        runner._reconcile_testnet_state(strategy, persisted_state, portfolio_position=None)
