"""Tests for scripts/trading_supervisor.py — PR2b.

Change: nautilus-paper-unattended

MUST run under .venv-nautilus:
    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \\
        -m pytest backend_nautilus/tests/test_trading_supervisor.py -v

Collection isolation: pytest.ini sets testpaths = backend/tests, so this
file (under backend_nautilus/tests/) is NOT collected by a bare ``pytest``
run — no conftest exclusion needed.

Design notes
------------
- All tests use injected ``spawn_fn`` and ``read_snapshot_fn`` — no real
  ``subprocess.Popen`` calls, no file I/O for heartbeats in most tests.
- Time is passed explicitly as a float to ``tick(now)`` and ``start(now)``
  — no wall-clock sleeps.
- The ``gaveup.json`` halt tests use ``tmp_path`` to isolate disk writes.
"""
from __future__ import annotations

import ast
import json
import os
from typing import Any, Optional
from unittest.mock import MagicMock

import pytest

import scripts.trading_supervisor as ts
from scripts.trading_supervisor import (
    BACKOFF_SEQUENCE,
    CEILING_WINDOW_S,
    DEFAULT_VENV_PYTHON,
    HEARTBEAT_STALE_S,
    MAX_RESTARTS,
    STABLE_RESET_S,
    STARTUP_GRACE_S,
    NodeSpec,
    NodeState,
    NodeSupervisor,
    TradingSupervisor,
    _parse_node_arg,
    _load_config,
)

PROJECT_ROOT = ts.PROJECT_ROOT


# ── Shared helpers ────────────────────────────────────────────────────────────

def _make_spec(
    name: str = "test_node",
    strategy: str = "test_strategy",
    session_id: str = "test_session",
    venv_python: str = "/fake/venv/python",
    extra_args: Optional[list[str]] = None,
) -> NodeSpec:
    return NodeSpec(
        name=name,
        strategy=strategy,
        session_id=session_id,
        venv_python=venv_python,
        extra_args=extra_args or [],
    )


def _make_proc(*, poll_return: Optional[int] = None) -> MagicMock:
    """Mock process.  poll_return=None → alive; integer → exited with that code."""
    proc = MagicMock()
    proc.poll.return_value = poll_return
    proc.kill = MagicMock()
    return proc


def _make_node(
    spec: Optional[NodeSpec] = None,
    *,
    proc: Optional[MagicMock] = None,
    heartbeat_ts: Optional[float] = "missing",  # "missing" = return None from snapshot
    spawn_fn: Optional[Any] = None,
    read_snapshot_fn: Optional[Any] = None,
    project_root: str,
) -> tuple[NodeSupervisor, MagicMock]:
    """Build a NodeSupervisor with mock spawn + snapshot.  Returns (node, proc)."""
    _spec = spec or _make_spec()
    _proc = proc if proc is not None else _make_proc()

    _spawn_fn = spawn_fn if spawn_fn is not None else (lambda cmd: _proc)

    if read_snapshot_fn is not None:
        _read_snap_fn = read_snapshot_fn
    elif heartbeat_ts == "missing":
        _read_snap_fn = lambda path: None
    else:
        _read_snap_fn = lambda path: {"heartbeat_ts": heartbeat_ts}

    node = NodeSupervisor(
        _spec,
        project_root,
        spawn_fn=_spawn_fn,
        read_snapshot_fn=_read_snap_fn,
    )
    return node, _proc


# ── 1. No nautilus_trader import ──────────────────────────────────────────────


class TestNoNautilusImport:
    """trading_supervisor must be importable without nautilus_trader."""

    def test_no_nautilus_trader_in_source(self) -> None:
        """The module source must not import from nautilus_trader."""
        import inspect

        source = inspect.getsource(ts)
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("nautilus_trader"), (
                        f"Found forbidden import: {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.module.startswith("nautilus_trader"):
                    pytest.fail(
                        f"Found forbidden from-import: from {node.module} import ..."
                    )

    def test_module_importable_without_nautilus_venv(self) -> None:
        """The module's top-level namespace must have no nautilus_trader attributes."""
        attrs = dir(ts)
        for attr in attrs:
            assert not attr.startswith("nautilus"), (
                f"Unexpected nautilus attribute at module top-level: {attr}"
            )


# ── 2. Command construction ───────────────────────────────────────────────────


class TestCommandConstruction:
    def test_venv_python_in_cmd(self, tmp_path: Any) -> None:
        """The venv python from NodeSpec is the first element of the command."""
        spawned_cmds: list[list[str]] = []

        def capture_spawn(cmd: list[str]) -> MagicMock:
            spawned_cmds.append(cmd)
            return _make_proc()

        spec = _make_spec(venv_python="/my/venv/python")
        node, _ = _make_node(spec, spawn_fn=capture_spawn, project_root=str(tmp_path))
        node.start(0.0)

        assert len(spawned_cmds) == 1
        assert spawned_cmds[0][0] == "/my/venv/python"
        # Startup marker: session dir created under tmp_path, not real PROJECT_ROOT
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()

    def test_session_id_passed_to_node(self, tmp_path: Any) -> None:
        """``--session-id <id>`` appears in the command."""
        spawned_cmds: list[list[str]] = []

        def capture_spawn(cmd: list[str]) -> MagicMock:
            spawned_cmds.append(cmd)
            return _make_proc()

        spec = _make_spec(session_id="my_session_42")
        node, _ = _make_node(spec, spawn_fn=capture_spawn, project_root=str(tmp_path))
        node.start(0.0)

        joined = " ".join(spawned_cmds[0])
        assert "--session-id" in joined
        assert "my_session_42" in joined
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()

    def test_compat_slippage_never_in_cmd(self, tmp_path: Any) -> None:
        """compat_fixed_slippage must NEVER appear in the spawned command."""
        spawned_cmds: list[list[str]] = []

        def capture_spawn(cmd: list[str]) -> MagicMock:
            spawned_cmds.append(cmd)
            return _make_proc()

        spec = _make_spec()
        node, _ = _make_node(spec, spawn_fn=capture_spawn, project_root=str(tmp_path))
        node.start(0.0)

        joined = " ".join(spawned_cmds[0])
        assert "compat_fixed_slippage" not in joined
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()

    def test_compat_slippage_stripped_from_extra_args(self, tmp_path: Any) -> None:
        """If extra_args contains --execution-mode compat_fixed_slippage, it is removed."""
        spawned_cmds: list[list[str]] = []

        def capture_spawn(cmd: list[str]) -> MagicMock:
            spawned_cmds.append(cmd)
            return _make_proc()

        spec = _make_spec(
            extra_args=["--execution-mode", "compat_fixed_slippage"]
        )
        node, _ = _make_node(spec, spawn_fn=capture_spawn, project_root=str(tmp_path))
        node.start(0.0)

        joined = " ".join(spawned_cmds[0])
        assert "compat_fixed_slippage" not in joined
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()

    def test_strategy_name_in_cmd(self, tmp_path: Any) -> None:
        """``--strategy <name>`` appears in the command."""
        spawned_cmds: list[list[str]] = []

        def capture_spawn(cmd: list[str]) -> MagicMock:
            spawned_cmds.append(cmd)
            return _make_proc()

        spec = _make_spec(strategy="momentum_long")
        node, _ = _make_node(spec, spawn_fn=capture_spawn, project_root=str(tmp_path))
        node.start(0.0)

        joined = " ".join(spawned_cmds[0])
        assert "--strategy" in joined
        assert "momentum_long" in joined
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()

    def test_extra_args_forwarded(self, tmp_path: Any) -> None:
        """Safe extra_args (not compat) are forwarded to the child command."""
        spawned_cmds: list[list[str]] = []

        def capture_spawn(cmd: list[str]) -> MagicMock:
            spawned_cmds.append(cmd)
            return _make_proc()

        spec = _make_spec(extra_args=["--capital", "500", "--leverage", "10"])
        node, _ = _make_node(spec, spawn_fn=capture_spawn, project_root=str(tmp_path))
        node.start(0.0)

        joined = " ".join(spawned_cmds[0])
        assert "--capital" in joined
        assert "500" in joined
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()


# ── 3. Hard crash → restart after backoff[0] ─────────────────────────────────


class TestHardCrash:
    def test_hard_crash_detected(self, tmp_path: Any) -> None:
        """child.poll() not None + no stop-file → state becomes RESTARTING."""
        proc = _make_proc(poll_return=1)
        node, _ = _make_node(proc=proc, heartbeat_ts=None, project_root=str(tmp_path))
        node.start(now=0.0)

        node.tick(now=35.0)  # after grace period (30s), poll returns non-None
        assert node.state == NodeState.RESTARTING
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

    def test_hard_crash_restarts_after_backoff(self, tmp_path: Any) -> None:
        """After crash + backoff[0] delay, tick spawns the child again."""
        spawn_count = [0]

        def counting_spawn(cmd: list[str]) -> MagicMock:
            spawn_count[0] += 1
            return _make_proc(poll_return=None)  # next proc is alive

        proc = _make_proc(poll_return=1)  # first proc: dead
        node, _ = _make_node(
            proc=proc,
            heartbeat_ts=None,
            spawn_fn=lambda cmd: proc if spawn_count[0] == 0 else _make_proc(),
            project_root=str(tmp_path),
        )
        # Patch spawn_fn after construction to count restarts
        calls: list[list[str]] = []

        def tracked_spawn(cmd: list[str]) -> MagicMock:
            calls.append(cmd)
            return _make_proc(poll_return=None)

        node._spawn_fn = tracked_spawn
        node.start(now=0.0)  # first spawn: calls tracked_spawn
        calls.clear()  # reset after initial start

        # First proc is dead
        node._process = _make_proc(poll_return=1)
        node.tick(now=35.0)  # crash detected → RESTARTING, backoff=5s

        assert node.state == NodeState.RESTARTING
        assert node._restart_due_at == pytest.approx(35.0 + BACKOFF_SEQUENCE[0])

        # Before delay elapses
        node.tick(now=35.0 + BACKOFF_SEQUENCE[0] - 1.0)
        assert node.state == NodeState.RESTARTING
        assert len(calls) == 0  # no restart yet

        # After delay elapses → restart fired
        node.tick(now=35.0 + BACKOFF_SEQUENCE[0] + 1.0)
        assert node.state == NodeState.STARTING
        assert len(calls) == 1
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

    def test_exit_code_recorded(self, tmp_path: Any) -> None:
        """Exit code of crashed process is recorded in _crash_exit_codes."""
        proc = _make_proc(poll_return=42)
        node, _ = _make_node(proc=proc, heartbeat_ts=None, project_root=str(tmp_path))
        node.start(now=0.0)
        node.tick(now=35.0)

        assert node._crash_exit_codes == [42]
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()


# ── 4. Hang detection ─────────────────────────────────────────────────────────


class TestHangDetection:
    def test_hang_stale_heartbeat_kills_and_restarts(self, tmp_path: Any) -> None:
        """Stale heartbeat > HEARTBEAT_STALE_S → kill child and enter RESTARTING."""
        proc = _make_proc(poll_return=None)  # alive
        spawn_time = 0.0
        # Heartbeat written at spawn_time; tick at spawn_time + HEARTBEAT_STALE_S + 1
        # so age = HEARTBEAT_STALE_S + 1 > threshold.  Since first_heartbeat_seen=True,
        # the startup grace check is bypassed.
        stale_ts = spawn_time
        now_crash = spawn_time + HEARTBEAT_STALE_S + 1.0

        def stale_snapshot(path: str) -> dict:
            return {"heartbeat_ts": stale_ts}

        node, _ = _make_node(
            proc=proc,
            read_snapshot_fn=stale_snapshot,
            project_root=str(tmp_path),
        )
        node.start(now=spawn_time)
        # Manually set first_heartbeat_seen so we skip startup grace path
        node._first_heartbeat_seen = True
        node.tick(now=now_crash)

        proc.kill.assert_called_once()
        assert node.state == NodeState.RESTARTING
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

    def test_startup_grace_respected(self, tmp_path: Any) -> None:
        """Within STARTUP_GRACE_S, missing snapshot does NOT trigger hang detection."""
        proc = _make_proc(poll_return=None)  # alive
        node, _ = _make_node(proc=proc, heartbeat_ts=None, project_root=str(tmp_path))  # no snapshot
        node.start(now=0.0)

        # Within grace period
        node.tick(now=STARTUP_GRACE_S - 1.0)
        assert node.state == NodeState.STARTING  # still starting, not crashed
        proc.kill.assert_not_called()
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

    def test_hang_after_grace_expired_no_snapshot(self, tmp_path: Any) -> None:
        """Missing snapshot after grace period expires → crash detected."""
        proc = _make_proc(poll_return=None)  # alive
        node, _ = _make_node(proc=proc, heartbeat_ts=None, project_root=str(tmp_path))
        node.start(now=0.0)

        node.tick(now=STARTUP_GRACE_S + 1.0)
        assert node.state == NodeState.RESTARTING
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()


# ── 5. Per-node stop-file ─────────────────────────────────────────────────────


class TestStopFile:
    def test_stop_file_prevents_restart(self, tmp_path: Any) -> None:
        """When stop.request exists, live nodes enter STOPPING and are not restarted."""
        session_id = "stopped_session"
        session_dir = tmp_path / "logs" / "sessions" / session_id
        session_dir.mkdir(parents=True)
        (session_dir / "stop.request").touch()

        spec = _make_spec(session_id=session_id)
        node, proc = _make_node(spec, heartbeat_ts=1000.0, project_root=str(tmp_path))
        node.start(now=0.0)

        # node is alive; fresh heartbeat; but stop-file exists
        node._read_snapshot_fn = lambda path: {"heartbeat_ts": 1.0}  # almost stale but...
        # actually let's set it so we hit stop-file check before crash check
        node._process = _make_proc(poll_return=None)  # alive

        node.tick(now=2.0)
        assert node.state == NodeState.STOPPING

    def test_other_nodes_unaffected_by_stop_file(self, tmp_path: Any) -> None:
        """Stop-file on node A does not affect node B."""
        # Node A: has stop-file
        sid_a = "session_a"
        (tmp_path / "logs" / "sessions" / sid_a).mkdir(parents=True)
        (tmp_path / "logs" / "sessions" / sid_a / "stop.request").touch()

        # Node B: healthy
        sid_b = "session_b"
        (tmp_path / "logs" / "sessions" / sid_b).mkdir(parents=True)

        spec_a = _make_spec(name="a", session_id=sid_a)
        spec_b = _make_spec(name="b", session_id=sid_b)

        node_a, _ = _make_node(spec_a, heartbeat_ts=None, project_root=str(tmp_path))
        node_a.start(now=0.0)
        node_a._process = _make_proc(poll_return=None)

        now = 1.0
        node_b, _ = _make_node(spec_b, project_root=str(tmp_path))
        node_b._read_snapshot_fn = lambda path: {"heartbeat_ts": now - 1.0}
        node_b.start(now=0.0)
        node_b._process = _make_proc(poll_return=None)

        node_a.tick(now=now)
        node_b.tick(now=now)

        assert node_a.state == NodeState.STOPPING
        assert node_b.state in (NodeState.STARTING, NodeState.RUNNING)

    def test_stopping_child_exit_after_stop_file_removed_marks_stopped(self, tmp_path: Any) -> None:
        session_id = "stopping_removed_stop_file"
        session_dir = tmp_path / "logs" / "sessions" / session_id
        session_dir.mkdir(parents=True)
        stop_file = session_dir / "stop.request"
        stop_file.touch()

        spec = _make_spec(session_id=session_id)
        node, _ = _make_node(spec, heartbeat_ts=1_000_000.0, project_root=str(tmp_path))
        node.start(now=100.0)
        node._process = _make_proc(poll_return=None)
        node.tick(now=101.0)
        assert node.state == NodeState.STOPPING

        stop_file.unlink()
        node._process = _make_proc(poll_return=0)
        node.tick(now=102.0)

        assert node.state == NodeState.STOPPED
        assert node._restart_due_at is None

    def test_stopping_live_child_after_stop_file_removed_keeps_waiting_then_kills(self, tmp_path: Any) -> None:
        session_id = "stopping_removed_live_child"
        session_dir = tmp_path / "logs" / "sessions" / session_id
        session_dir.mkdir(parents=True)
        stop_file = session_dir / "stop.request"
        stop_file.touch()

        spec = _make_spec(session_id=session_id)
        proc = _make_proc(poll_return=None)
        node, _ = _make_node(spec, proc=proc, heartbeat_ts=1_000_000.0, project_root=str(tmp_path))
        node.start(now=100.0)
        node.tick(now=101.0)
        assert node.state == NodeState.STOPPING

        stop_file.unlink()
        node.tick(now=102.0)
        assert node.state == NodeState.STOPPING
        assert node._restart_due_at is None
        proc.kill.assert_not_called()

        node.tick(now=101.0 + ts.GRACEFUL_STOP_TIMEOUT_S + 0.1)
        assert node.state == NodeState.STOPPING
        proc.kill.assert_called_once()

    def test_successful_new_spawn_clears_stale_gaveup_json(self, tmp_path: Any) -> None:
        session_id = "stale_gaveup_session"
        session_dir = tmp_path / "logs" / "sessions" / session_id
        session_dir.mkdir(parents=True)
        gaveup = session_dir / "gaveup.json"
        gaveup.write_text(json.dumps({"status": "halted"}), encoding="utf-8")

        node, _ = _make_node(
            _make_spec(session_id=session_id),
            heartbeat_ts=1_000_000.0,
            project_root=str(tmp_path),
        )

        node.start(now=100.0)

        assert not gaveup.exists()
        assert node.state == NodeState.STARTING


# ── 6. Per-node backoff sequence ──────────────────────────────────────────────


class TestBackoffSequence:
    def _crash_node(self, node: NodeSupervisor, now: float) -> float:
        """Inject a hard crash and return the now+backoff time."""
        node._process = _make_proc(poll_return=1)
        node.tick(now=now)
        assert node.state == NodeState.RESTARTING
        return node._restart_due_at  # type: ignore[return-value]

    def _restart_node(self, node: NodeSupervisor, due_at: float) -> None:
        """Fire the restart by ticking past due_at."""
        node.tick(now=due_at + 0.1)
        assert node.state == NodeState.STARTING
        # Manually replace proc so next crash works
        node._process = None

    def test_backoff_sequence_5_15_45_120_300(self, tmp_path: Any) -> None:
        """Each crash advances the backoff to the next entry in BACKOFF_SEQUENCE."""
        node, _ = _make_node(heartbeat_ts=None, project_root=str(tmp_path))
        base = 100.0
        spawn_count = [0]

        # Separate spawn function so restarts succeed
        def spawn(cmd: list[str]) -> MagicMock:
            spawn_count[0] += 1
            return _make_proc(poll_return=None)

        node._spawn_fn = spawn
        node.start(now=base)
        assert node.state == NodeState.STARTING
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

        expected_delays = list(BACKOFF_SEQUENCE)
        t = base + STARTUP_GRACE_S + 1.0  # past grace

        for idx, expected_delay in enumerate(expected_delays[:-1]):  # stop before ceiling
            node._process = _make_proc(poll_return=1)
            node.tick(now=t)
            assert node.state == NodeState.RESTARTING
            due = node._restart_due_at
            assert due == pytest.approx(t + expected_delay, abs=0.1), (
                f"Crash {idx + 1}: expected backoff {expected_delay}, "
                f"got {due - t:.1f}"
            )
            # Fire restart
            t = due + 0.1
            node.tick(now=t)
            assert node.state == NodeState.STARTING
            t += 0.1

    def test_backoff_capped_at_300(self, tmp_path: Any) -> None:
        """After exhausting the sequence, backoff stays at the last value (300 s)."""
        node, _ = _make_node(heartbeat_ts=None, project_root=str(tmp_path))

        def spawn(cmd: list[str]) -> MagicMock:
            return _make_proc(poll_return=None)

        node._spawn_fn = spawn
        base = 0.0
        node.start(now=base)
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

        # Exhaust the sequence (4 crashes so we hit index 4, which is BACKOFF_SEQUENCE[4]=300)
        t = base + STARTUP_GRACE_S + 1.0
        for _ in range(len(BACKOFF_SEQUENCE) - 1):  # 4 crashes → index reaches 4
            node._process = _make_proc(poll_return=1)
            node.tick(now=t)
            assert node.state == NodeState.RESTARTING
            t = node._restart_due_at + 0.1  # type: ignore[operator]
            node.tick(now=t)
            assert node.state == NodeState.STARTING
            t += 0.1

        # 5th crash → would HALT (ceiling=5); so do 4 then check cap before ceiling
        # Actually at index=4, next delay = BACKOFF_SEQUENCE[4] = 300.
        # Let's verify the backoff index is capped:
        # After 4 crashes, backoff_index should be min(4, 4) = 4
        assert node._backoff_index == len(BACKOFF_SEQUENCE) - 1


# ── 7. Per-node stable-window reset ──────────────────────────────────────────


class TestStableWindowReset:
    def test_stable_120s_resets_backoff(self, tmp_path: Any) -> None:
        """After 120 s of fresh heartbeats, backoff_index and crash_timestamps reset.

        Heartbeat values in snapshots are in MILLISECONDS (as written by the
        real publisher).  _get_heartbeat_ts divides by 1000 before comparing
        against _spawn_time and ``now`` (both in seconds).
        """
        node, _ = _make_node(heartbeat_ts=None, project_root=str(tmp_path))

        def spawn(cmd: list[str]) -> MagicMock:
            return _make_proc(poll_return=None)

        node._spawn_fn = spawn
        base = 0.0
        node.start(now=base)
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

        # Cause one crash to advance backoff_index to 1
        node._process = _make_proc(poll_return=1)
        node.tick(now=base + STARTUP_GRACE_S + 1.0)
        assert node.state == NodeState.RESTARTING
        assert node._backoff_index == 1

        # Fire restart
        due = node._restart_due_at
        node.tick(now=due + 0.1)  # type: ignore[operator]
        assert node.state == NodeState.STARTING

        # Simulate stable heartbeats for STABLE_RESET_S.
        # Store heartbeat_ts in MILLISECONDS (publisher format).
        stable_start = due + 0.1
        node._first_heartbeat_seen = True  # skip startup grace path
        node._state = NodeState.RUNNING
        node._process = _make_proc(poll_return=None)  # still alive

        # Tick at stable_start → starts stable window
        node._read_snapshot_fn = lambda path: {"heartbeat_ts": stable_start * 1000}
        node.tick(now=stable_start)
        assert node._stable_since == pytest.approx(stable_start)

        # Tick just before STABLE_RESET_S
        node._read_snapshot_fn = lambda path: {
            "heartbeat_ts": (stable_start + STABLE_RESET_S - 1.0) * 1000
        }
        node.tick(now=stable_start + STABLE_RESET_S - 1.0)
        assert node._backoff_index == 1  # not yet reset

        # Tick at STABLE_RESET_S → reset triggered
        node._read_snapshot_fn = lambda path: {
            "heartbeat_ts": (stable_start + STABLE_RESET_S) * 1000
        }
        node.tick(now=stable_start + STABLE_RESET_S)
        assert node._backoff_index == 0
        assert node._crash_timestamps == []


# ── 8. Per-node ceiling → HALTED, others keep running ─────────────────────────


class TestCeilingAndHalt:
    def test_ceiling_halts_node(self, tmp_path: Any) -> None:
        """After MAX_RESTARTS crashes in the window, node enters HALTED."""
        session_id = "ceiling_session"
        node_spec = _make_spec(session_id=session_id)
        node, _ = _make_node(node_spec, heartbeat_ts=None, project_root=str(tmp_path))

        def spawn(cmd: list[str]) -> MagicMock:
            return _make_proc(poll_return=None)

        node._spawn_fn = spawn
        base = 0.0
        node.start(now=base)

        t = base + STARTUP_GRACE_S + 1.0
        for i in range(MAX_RESTARTS):
            node._process = _make_proc(poll_return=1)
            node.tick(now=t)
            if i < MAX_RESTARTS - 1:
                assert node.state == NodeState.RESTARTING, (
                    f"Expected RESTARTING after crash {i + 1}"
                )
                t = node._restart_due_at + 0.1  # type: ignore[operator]
                node.tick(now=t)
                assert node.state == NodeState.STARTING
                t += 0.1
            else:
                # Last crash → HALTED
                assert node.state == NodeState.HALTED

    def test_gaveup_json_written_on_halt(self, tmp_path: Any) -> None:
        """gaveup.json is written in logs/sessions/<id>/ when a node halts."""
        session_id = "gaveup_session"
        node_spec = _make_spec(session_id=session_id)
        node, _ = _make_node(node_spec, heartbeat_ts=None, project_root=str(tmp_path))

        def spawn(cmd: list[str]) -> MagicMock:
            return _make_proc(poll_return=None)

        node._spawn_fn = spawn
        base = 0.0
        node.start(now=base)

        t = base + STARTUP_GRACE_S + 1.0
        for i in range(MAX_RESTARTS):
            node._process = _make_proc(poll_return=1)
            node.tick(now=t)
            if i < MAX_RESTARTS - 1:
                t = node._restart_due_at + 0.1  # type: ignore[operator]
                node.tick(now=t)
                t += 0.1

        assert node.state == NodeState.HALTED
        gaveup_path = tmp_path / "logs" / "sessions" / session_id / "gaveup.json"
        assert gaveup_path.exists(), "gaveup.json not written"
        data = json.loads(gaveup_path.read_text(encoding="utf-8"))
        assert data["node"] == node_spec.name
        assert data["restarts"] == MAX_RESTARTS
        assert "halted_at" in data

    def test_other_nodes_keep_running_when_one_halts(self, tmp_path: Any) -> None:
        """Halting one node does NOT affect sibling nodes."""
        # Node A will be driven to HALTED
        sid_a = "halted_node"
        spec_a = _make_spec(name="a", session_id=sid_a)
        node_a, _ = _make_node(spec_a, heartbeat_ts=None, project_root=str(tmp_path))

        def spawn_a(cmd: list[str]) -> MagicMock:
            return _make_proc(poll_return=None)

        node_a._spawn_fn = spawn_a

        # Node B: healthy throughout
        sid_b = "healthy_node"
        spec_b = _make_spec(name="b", session_id=sid_b)
        t_ref = 0.0
        node_b, _ = _make_node(spec_b, project_root=str(tmp_path))
        node_b._read_snapshot_fn = lambda path: {"heartbeat_ts": t_ref * 1000}
        node_b._spawn_fn = lambda cmd: _make_proc(poll_return=None)

        base = 0.0
        node_a.start(now=base)
        node_b.start(now=base)
        node_b._first_heartbeat_seen = True
        node_b._state = NodeState.RUNNING
        node_b._process = _make_proc(poll_return=None)

        # Drive node_a to HALTED
        t = base + STARTUP_GRACE_S + 1.0
        for i in range(MAX_RESTARTS):
            node_a._process = _make_proc(poll_return=1)
            node_a.tick(now=t)
            t_ref = t  # keep node_b heartbeat fresh
            node_b.tick(now=t)
            if i < MAX_RESTARTS - 1:
                assert node_a.state == NodeState.RESTARTING
                t = node_a._restart_due_at + 0.1  # type: ignore[operator]
                node_a.tick(now=t)
                node_b.tick(now=t)
                t += 0.1

        assert node_a.state == NodeState.HALTED
        assert node_b.state == NodeState.RUNNING  # unaffected

    def test_supervisor_does_not_exit_while_one_node_runs(self, tmp_path: Any) -> None:
        """TradingSupervisor.all_terminal() is False while any node is still RUNNING."""
        sid_a = "halted_a"
        spec_a = _make_spec(name="a", session_id=sid_a)
        node_a, _ = _make_node(spec_a, heartbeat_ts=None, project_root=str(tmp_path))
        node_a._spawn_fn = lambda cmd: _make_proc(poll_return=None)

        spec_b = _make_spec(name="b", session_id="running_b")
        node_b, _ = _make_node(spec_b, project_root=str(tmp_path))
        node_b._read_snapshot_fn = lambda path: {"heartbeat_ts": 0.0}
        node_b._spawn_fn = lambda cmd: _make_proc(poll_return=None)

        sup = TradingSupervisor([node_a, node_b])
        base = 0.0
        sup.start_all(now=base)
        node_b._first_heartbeat_seen = True
        node_b._state = NodeState.RUNNING
        node_b._process = _make_proc(poll_return=None)

        # Drive node_a to HALTED
        t = base + STARTUP_GRACE_S + 1.0
        for i in range(MAX_RESTARTS):
            node_a._process = _make_proc(poll_return=1)
            node_a.tick(now=t)
            if i < MAX_RESTARTS - 1:
                t = node_a._restart_due_at + 0.1  # type: ignore[operator]
                node_a.tick(now=t)
                t += 0.1

        assert node_a.state == NodeState.HALTED
        assert not sup.all_terminal()  # node_b still RUNNING


# ── 9. N-node isolation test ──────────────────────────────────────────────────


class TestNNodeIsolation:
    def test_one_crash_restarts_in_isolation(self, tmp_path: Any) -> None:
        """One node crash + restart cycle does NOT affect sibling nodes."""
        proc_a = _make_proc(poll_return=None)  # alive throughout
        proc_b = _make_proc(poll_return=None)  # will crash once

        # Node A: healthy; fresh heartbeat at all times
        def snap_a(path: str) -> dict:
            return {"heartbeat_ts": current_now[0] - 1.0}

        # Node B: first alive, then crash
        def spawn_b(cmd: list[str]) -> MagicMock:
            return _make_proc(poll_return=None)

        current_now: list[float] = [0.0]

        spec_a = _make_spec(name="a", session_id="sid_a")
        node_a, _ = _make_node(spec_a, read_snapshot_fn=snap_a, project_root=str(tmp_path))
        node_a._spawn_fn = lambda cmd: proc_a

        spec_b = _make_spec(name="b", session_id="sid_b")
        node_b, _ = _make_node(spec_b, heartbeat_ts=None, project_root=str(tmp_path))
        node_b._spawn_fn = spawn_b

        sup = TradingSupervisor([node_a, node_b])
        base = 0.0
        sup.start_all(now=base)
        assert (tmp_path / "logs" / "sessions" / "sid_a").is_dir()
        assert (tmp_path / "logs" / "sessions" / "sid_b").is_dir()
        node_a._first_heartbeat_seen = True
        node_a._state = NodeState.RUNNING
        node_a._process = proc_a

        # Tick both: A healthy, B in STARTING (within grace)
        current_now[0] = base + 5.0
        sup.tick_all(now=current_now[0])
        assert node_a.state == NodeState.RUNNING
        assert node_b.state == NodeState.STARTING

        # Crash node B
        node_b._process = _make_proc(poll_return=1)
        current_now[0] = base + STARTUP_GRACE_S + 1.0
        sup.tick_all(now=current_now[0])

        # A is RUNNING, B is RESTARTING — isolation confirmed
        assert node_a.state == NodeState.RUNNING
        assert node_b.state == NodeState.RESTARTING

        # Fire B restart
        current_now[0] = node_b._restart_due_at + 0.1  # type: ignore[operator]
        sup.tick_all(now=current_now[0])

        # A still RUNNING; B back to STARTING
        assert node_a.state == NodeState.RUNNING
        assert node_b.state == NodeState.STARTING


# ── 10. CLI and config parsing ────────────────────────────────────────────────


class TestCLIParsing:
    def test_parse_node_arg_strategy_only(self) -> None:
        """--node strategy=foo sets name=foo, session_id=foo."""
        spec = _parse_node_arg("strategy=foo")
        assert spec.strategy == "foo"
        assert spec.name == "foo"
        assert spec.session_id == "foo"

    def test_parse_node_arg_full(self) -> None:
        """--node with strategy, session_id, name, and arg."""
        spec = _parse_node_arg(
            "strategy=momentum_long,session_id=ml_01,name=ml,arg=--capital,arg=500"
        )
        assert spec.strategy == "momentum_long"
        assert spec.session_id == "ml_01"
        assert spec.name == "ml"
        assert spec.extra_args == ["--capital", "500"]

    def test_parse_node_arg_missing_strategy_raises(self) -> None:
        """--node without strategy= raises ValueError."""
        with pytest.raises(ValueError, match="strategy"):
            _parse_node_arg("session_id=only")

    def test_load_config_json(self, tmp_path: Any) -> None:
        """_load_config parses a JSON file with a 'nodes' list."""
        config = {
            "nodes": [
                {"strategy": "squeeze", "session_id": "sq_01", "extra_args": []},
                {"strategy": "absorption", "extra_args": ["--capital", "1000"]},
            ]
        }
        p = tmp_path / "nodes.json"
        p.write_text(json.dumps(config), encoding="utf-8")

        specs = _load_config(str(p))
        assert len(specs) == 2
        assert specs[0].strategy == "squeeze"
        assert specs[0].session_id == "sq_01"
        assert specs[1].strategy == "absorption"
        assert specs[1].session_id == "absorption"  # defaulted to strategy
        assert specs[1].extra_args == ["--capital", "1000"]

    def test_load_config_yaml(self, tmp_path: Any) -> None:
        """_load_config parses a YAML file (if PyYAML available, else skip)."""
        yaml = pytest.importorskip("yaml")
        config_yaml = "nodes:\n  - strategy: momentum_long\n    session_id: ml_001\n"
        p = tmp_path / "nodes.yaml"
        p.write_text(config_yaml, encoding="utf-8")

        specs = _load_config(str(p))
        assert len(specs) == 1
        assert specs[0].strategy == "momentum_long"
        assert specs[0].session_id == "ml_001"


# ── 10b. P1 config validation — explicit operator-friendly errors ──────────────


class TestConfigValidation:
    """P1 hardening: _load_config raises explicit, operator-friendly errors."""

    def test_missing_pyyaml_with_yaml_extension(self, tmp_path: Any, monkeypatch: Any) -> None:
        """.yaml extension + PyYAML unavailable → ImportError (never falls back to JSON)."""
        import builtins
        _orig_import = builtins.__import__

        def _block_yaml(name, *args, **kwargs):
            if name == "yaml":
                raise ImportError("No module named yaml")
            return _orig_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", _block_yaml)

        p = tmp_path / "nodes.yaml"
        p.write_text("nodes:\n  - strategy: foo\n", encoding="utf-8")

        with pytest.raises(ImportError, match="PyYAML is required"):
            _load_config(str(p))

    def test_malformed_json(self, tmp_path: Any) -> None:
        """Malformed JSON → JSONDecodeError includes path."""
        p = tmp_path / "nodes.json"
        p.write_text("{nodes: [", encoding="utf-8")  # invalid JSON

        with pytest.raises(json.JSONDecodeError, match="Failed to parse JSON"):
            _load_config(str(p))

    def test_malformed_yaml(self, tmp_path: Any) -> None:
        """Malformed YAML → ValueError includes path and format."""
        yaml = pytest.importorskip("yaml")
        p = tmp_path / "nodes.yaml"
        p.write_text("nodes:\n  -: strategy: foo\n", encoding="utf-8")

        with pytest.raises(ValueError, match="Failed to parse YAML"):
            _load_config(str(p))

    def test_root_not_a_mapping(self, tmp_path: Any) -> None:
        """Root must be a mapping/object, not a list or scalar."""
        p = tmp_path / "nodes.json"
        p.write_text(json.dumps(["not", "a", "mapping"]), encoding="utf-8")

        with pytest.raises(ValueError, match="root must be a mapping"):
            _load_config(str(p))

    def test_missing_nodes_key(self, tmp_path: Any) -> None:
        """Root mapping must contain a 'nodes' key."""
        p = tmp_path / "nodes.json"
        p.write_text(json.dumps({"not_nodes": []}), encoding="utf-8")

        with pytest.raises(ValueError, match="missing required 'nodes'"):
            _load_config(str(p))

    def test_nodes_not_a_list(self, tmp_path: Any) -> None:
        """'nodes' must be a list, not a scalar or dict."""
        p = tmp_path / "nodes.json"
        p.write_text(json.dumps({"nodes": "not_a_list"}), encoding="utf-8")

        with pytest.raises(ValueError, match="'nodes' must be a list"):
            _load_config(str(p))

    def test_node_not_a_mapping(self, tmp_path: Any) -> None:
        """Each node entry must be a mapping/object."""
        p = tmp_path / "nodes.json"
        p.write_text(json.dumps({"nodes": ["not_a_mapping"]}), encoding="utf-8")

        with pytest.raises(ValueError, match=r"nodes\[0\] must be a mapping"):
            _load_config(str(p))

    def test_node_missing_strategy(self, tmp_path: Any) -> None:
        """Node without 'strategy' raises ValueError."""
        p = tmp_path / "nodes.json"
        p.write_text(json.dumps({"nodes": [{"session_id": "s1"}]}), encoding="utf-8")

        with pytest.raises(ValueError, match="missing or invalid.*strategy"):
            _load_config(str(p))

    def test_node_empty_strategy(self, tmp_path: Any) -> None:
        """Node with empty string strategy raises ValueError."""
        p = tmp_path / "nodes.json"
        p.write_text(json.dumps({"nodes": [{"strategy": ""}]}), encoding="utf-8")

        with pytest.raises(ValueError, match="missing or invalid.*strategy"):
            _load_config(str(p))

    def test_extra_args_not_a_list(self, tmp_path: Any) -> None:
        """Optional 'extra_args' must be a list if present."""
        p = tmp_path / "nodes.json"
        p.write_text(
            json.dumps({
                "nodes": [{"strategy": "s", "extra_args": "not_a_list"}]
            }),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="'extra_args' must be a list"):
            _load_config(str(p))

    def test_extra_args_element_not_a_string(self, tmp_path: Any) -> None:
        """extra_args containing a non-string element raises ValueError."""
        p = tmp_path / "nodes.json"
        p.write_text(
            json.dumps({
                "nodes": [{"strategy": "s", "extra_args": ["--capital", 42]}]
            }),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="extra_args.*must be a string"):
            _load_config(str(p))

    def test_invalid_name_type(self, tmp_path: Any) -> None:
        """name field explicitly set to a non-string raises ValueError."""
        p = tmp_path / "nodes.json"
        p.write_text(
            json.dumps({
                "nodes": [{"strategy": "s", "name": 123}]
            }),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="'name'.*non-empty string"):
            _load_config(str(p))

    def test_invalid_session_id_type(self, tmp_path: Any) -> None:
        """session_id field explicitly set to a non-string raises ValueError."""
        p = tmp_path / "nodes.json"
        p.write_text(
            json.dumps({
                "nodes": [{"strategy": "s", "session_id": 999}]
            }),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="'session_id'.*non-empty string"):
            _load_config(str(p))

    def test_invalid_venv_python_type(self, tmp_path: Any) -> None:
        """venv_python field explicitly set to a non-string raises ValueError."""
        p = tmp_path / "nodes.json"
        p.write_text(
            json.dumps({
                "nodes": [{"strategy": "s", "venv_python": ["not", "a", "string"]}]
            }),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="'venv_python'.*non-empty string"):
            _load_config(str(p))

    def test_empty_name_rejected(self, tmp_path: Any) -> None:
        """name field explicitly set to empty string raises ValueError."""
        p = tmp_path / "nodes.json"
        p.write_text(
            json.dumps({
                "nodes": [{"strategy": "s", "name": ""}]
            }),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="'name'.*non-empty string"):
            _load_config(str(p))

    def test_empty_session_id_rejected(self, tmp_path: Any) -> None:
        """session_id field explicitly set to empty string raises ValueError."""
        p = tmp_path / "nodes.json"
        p.write_text(
            json.dumps({
                "nodes": [{"strategy": "s", "session_id": "  "}]
            }),
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="'session_id'.*non-empty string"):
            _load_config(str(p))

    def test_happy_path_still_works(self, tmp_path: Any) -> None:
        """Existing valid configs still parse correctly."""
        p = tmp_path / "nodes.json"
        p.write_text(
            json.dumps({
                "nodes": [
                    {"strategy": "squeeze", "session_id": "sq_01"},
                    {"strategy": "absorption", "extra_args": ["--capital", "1000"]},
                ]
            }),
            encoding="utf-8",
        )

        specs = _load_config(str(p))
        assert len(specs) == 2
        assert specs[0].strategy == "squeeze"
        assert specs[1].strategy == "absorption"
        assert specs[1].extra_args == ["--capital", "1000"]


# ── 11. FIX 1: spawn exception isolation ──────────────────────────────────────


class TestSpawnExceptionIsolation:
    """FIX 1: spawn failures must be caught and routed through crash path.

    The supervision loop for all sibling nodes must continue even when one
    node's spawn_fn raises (FileNotFoundError, PermissionError, OSError).
    """

    def test_spawn_filenotfound_does_not_raise(self, tmp_path: Any) -> None:
        """spawn_fn raising FileNotFoundError must not propagate out of start()."""
        def bad_spawn(cmd: list[str]) -> Any:
            raise FileNotFoundError("fake venv python not found")

        spec = _make_spec(name="bad_node", session_id="sid_bad_fnf")
        node = NodeSupervisor(spec, str(tmp_path), spawn_fn=bad_spawn)
        # Must not raise; crash path must have been entered
        node.start(now=0.0)
        assert node.state in (NodeState.RESTARTING, NodeState.HALTED)
        # Session dir still created (os.makedirs before spawn)
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()

    def test_spawn_oserror_routes_to_restarting(self, tmp_path: Any) -> None:
        """spawn_fn raising OSError routes node to RESTARTING on first failure."""
        def bad_spawn(cmd: list[str]) -> Any:
            raise OSError("permission denied")

        spec = _make_spec(name="bad_node", session_id="sid_bad_oserr")
        node = NodeSupervisor(spec, str(tmp_path), spawn_fn=bad_spawn)
        node.start(now=0.0)
        assert node.state == NodeState.RESTARTING
        assert node._restart_due_at is not None
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()

    def test_spawn_failure_sibling_nodes_keep_running(self, tmp_path: Any) -> None:
        """spawn_fn raising for one node must not prevent sibling nodes from spawning."""
        def bad_spawn(cmd: list[str]) -> Any:
            raise FileNotFoundError("bad venv path")

        good_proc = _make_proc(poll_return=None)

        spec_bad = _make_spec(name="bad", session_id="sid_bad_sib")
        spec_good = _make_spec(name="good", session_id="sid_good_sib")

        node_bad = NodeSupervisor(spec_bad, str(tmp_path), spawn_fn=bad_spawn)
        node_good, _ = _make_node(spec_good, proc=good_proc, project_root=str(tmp_path))

        sup = TradingSupervisor([node_bad, node_good])
        # start_all must not raise even though bad node's spawn raises
        sup.start_all(now=0.0)

        assert node_bad.state in (NodeState.RESTARTING, NodeState.HALTED)
        # good node spawned successfully → STARTING
        assert node_good.state == NodeState.STARTING
        assert (tmp_path / "logs" / "sessions" / spec_good.session_id).is_dir()

    def test_tick_exception_does_not_stop_sibling_ticks(self, tmp_path: Any) -> None:
        """Unexpected exception inside one node's tick() must not prevent sibling ticks."""
        good_tick_called = [False]

        class GoodNode(NodeSupervisor):
            def tick(self, now: float) -> None:
                good_tick_called[0] = True

        class BadNode(NodeSupervisor):
            def tick(self, now: float) -> None:
                raise RuntimeError("unexpected bug in tick")

        spec_bad = _make_spec(name="bad_tick", session_id="sid_bad_tick")
        spec_good = _make_spec(name="good_tick", session_id="sid_good_tick")

        bad_node = BadNode(spec_bad, str(tmp_path), spawn_fn=lambda cmd: _make_proc())
        good_node = GoodNode(spec_good, str(tmp_path), spawn_fn=lambda cmd: _make_proc())

        sup = TradingSupervisor([bad_node, good_node])
        # tick_all must not raise despite bad_node.tick() raising
        sup.tick_all(now=10.0)

        assert good_tick_called[0], (
            "good node's tick was not called — sibling isolation broken by exception"
        )


# ── 12. FIX 2: stale leftover snapshot heartbeat on restart ──────────────────


class TestStaleLeftoverHeartbeat:
    """FIX 2: heartbeat_ts that predates _spawn_time is a leftover from the
    previous session and must be treated as 'no heartbeat yet from THIS process'.

    This prevents a restart-kill loop when auto-restart finds a stale
    snapshot.json from the previous session.
    """

    def test_leftover_heartbeat_does_not_kill_during_grace(self, tmp_path: Any) -> None:
        """heartbeat_ts < spawn_time is ignored; node stays in STARTING during grace.

        The snapshot stores heartbeat_ts in MILLISECONDS.  The leftover is from
        the previous session, so its ms value converts to a second value that
        is still < spawn_time (seconds).
        """
        proc = _make_proc(poll_return=None)  # alive
        spawn_time = 1000.0
        # Leftover: belongs to previous session — in ms, converts to < spawn_time
        old_heartbeat_ms = (spawn_time - 10.0) * 1000  # 990_000 ms → 990.0 s < 1000.0

        node, _ = _make_node(proc=proc, heartbeat_ts=old_heartbeat_ms, project_root=str(tmp_path))
        node.start(now=spawn_time)

        node.tick(now=spawn_time + STARTUP_GRACE_S - 1.0)
        assert node.state == NodeState.STARTING
        proc.kill.assert_not_called()
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

    def test_leftover_heartbeat_triggers_hang_after_grace_expires(self, tmp_path: Any) -> None:
        """After grace expires with only a leftover heartbeat, treated as hang."""
        proc = _make_proc(poll_return=None)  # alive
        spawn_time = 1000.0
        # Leftover in ms: converts to previous session's timestamp in seconds
        old_heartbeat_ms = (spawn_time - 10.0) * 1000

        node, _ = _make_node(proc=proc, heartbeat_ts=old_heartbeat_ms, project_root=str(tmp_path))
        node.start(now=spawn_time)

        # Grace expired and still no fresh heartbeat from this process
        node.tick(now=spawn_time + STARTUP_GRACE_S + 1.0)
        assert node.state == NodeState.RESTARTING
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

    def test_fresh_session_heartbeat_restores_normal_liveness(self, tmp_path: Any) -> None:
        """Once heartbeat_ts (in ms) converts to >= spawn_time (s), node goes RUNNING.

        The snapshot must store ms values.  The leftover is < spawn_time after
        ms→s conversion; the fresh heartbeat is >= spawn_time after conversion.
        """
        proc = _make_proc(poll_return=None)
        spawn_time = 1000.0
        # Start with a leftover (ms → s is still < spawn_time)
        current_ts_ms = [(spawn_time - 10.0) * 1000]  # 990_000 ms → 990.0 s

        node, _ = _make_node(
            proc=proc,
            read_snapshot_fn=lambda p: {"heartbeat_ts": current_ts_ms[0]},
            project_root=str(tmp_path),
        )
        node.start(now=spawn_time)

        # Within grace with leftover: stays STARTING
        node.tick(now=spawn_time + STARTUP_GRACE_S - 5.0)
        assert node.state == NodeState.STARTING

        # Fresh heartbeat from THIS process: ms value converts to >= spawn_time
        fresh_ts_ms = (spawn_time + STARTUP_GRACE_S - 4.0) * 1000  # 1026_000 ms → 1026.0 s
        current_ts_ms[0] = fresh_ts_ms
        node.tick(now=spawn_time + STARTUP_GRACE_S - 3.0)
        assert node.state == NodeState.RUNNING
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

    def test_genuinely_stale_fresh_session_heartbeat_detected_as_hang(self, tmp_path: Any) -> None:
        """A heartbeat from THIS session (ms→s >= spawn_time) but age > STALE_S → hang.

        Heartbeat in snapshot is in MILLISECONDS.  After ms→s conversion the
        value must be >= spawn_time (so it is NOT treated as a leftover) but
        the age must exceed HEARTBEAT_STALE_S.
        """
        proc = _make_proc(poll_return=None)
        spawn_time = 1000.0
        # Heartbeat from THIS session: ms value converts to 1001.0 s >= spawn_time=1000.0
        fresh_session_hb_ms = (spawn_time + 1.0) * 1000  # 1001_000 ms → 1001.0 s
        fresh_session_hb_s = spawn_time + 1.0             # 1001.0 s (for now_check calc)

        node, _ = _make_node(proc=proc, heartbeat_ts=fresh_session_hb_ms, project_root=str(tmp_path))
        node.start(now=spawn_time)
        node._first_heartbeat_seen = True  # pretend first HB was seen
        node._state = NodeState.RUNNING

        # Tick at a time where age = HEARTBEAT_STALE_S + 1 → real hang
        now_check = fresh_session_hb_s + HEARTBEAT_STALE_S + 1.0
        node.tick(now=now_check)
        assert node.state == NodeState.RESTARTING
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()


# ── 13. FIX 1 (JD-R1): heartbeat ms-scale unit tests ─────────────────────────


class TestHeartbeatMsConversion:
    """Verify _get_heartbeat_ts converts ms→s correctly with realistic ms values.

    The real publisher writes ``heartbeat_ts = int(time.time() * 1000)``, so
    values look like 1_750_000_000_000 (≈ year 2025).  All comparisons in
    ``tick()`` use wall-clock seconds, so the conversion must be exact.
    """

    def test_fresh_ms_heartbeat_within_stale_window_not_stale(self, tmp_path: Any) -> None:
        """A fresh ms heartbeat written 1 s ago is NOT detected as stale."""
        proc = _make_proc(poll_return=None)
        now_s = 1_750_000_000.0           # realistic wall-clock seconds
        spawn_time = now_s - 10.0         # spawned 10 s ago

        # Heartbeat written 1 s ago — within the stale window
        hb_ms = (now_s - 1.0) * 1000     # realistic ms timestamp

        node, _ = _make_node(proc=proc, heartbeat_ts=hb_ms, project_root=str(tmp_path))
        node.start(now=spawn_time)
        node._first_heartbeat_seen = True
        node._state = NodeState.RUNNING

        node.tick(now=now_s)
        assert node.state == NodeState.RUNNING
        proc.kill.assert_not_called()
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

    def test_ms_heartbeat_older_than_stale_threshold_triggers_hang(self, tmp_path: Any) -> None:
        """An ms heartbeat older than HEARTBEAT_STALE_S → hang → kill + restart."""
        proc = _make_proc(poll_return=None)
        now_s = 1_750_000_000.0
        spawn_time = now_s - 100.0        # spawned 100 s ago

        # Heartbeat written HEARTBEAT_STALE_S + 5 seconds ago → stale
        hb_ms = (now_s - HEARTBEAT_STALE_S - 5.0) * 1000

        node, _ = _make_node(proc=proc, heartbeat_ts=hb_ms, project_root=str(tmp_path))
        node.start(now=spawn_time)
        node._first_heartbeat_seen = True
        node._state = NodeState.RUNNING

        node.tick(now=now_s)

        proc.kill.assert_called_once()
        assert node.state == NodeState.RESTARTING
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()

    def test_leftover_ms_heartbeat_from_before_spawn_treated_as_absent(self, tmp_path: Any) -> None:
        """A leftover ms heartbeat from the previous session is treated as absent.

        This means startup-grace applies (not the stale-hang path) so the new
        process is NOT killed on the first tick.
        """
        proc = _make_proc(poll_return=None)
        now_s = 1_750_000_000.0
        spawn_time = now_s               # just spawned

        # Leftover: written 60 s before this process spawned
        hb_ms = (spawn_time - 60.0) * 1000   # ms → s is 60 s before spawn_time

        node, _ = _make_node(proc=proc, heartbeat_ts=hb_ms, project_root=str(tmp_path))
        node.start(now=spawn_time)

        # First tick within startup grace — leftover must not trigger a kill
        node.tick(now=spawn_time + 5.0)
        assert node.state == NodeState.STARTING   # grace period active
        proc.kill.assert_not_called()
        assert (tmp_path / "logs" / "sessions" / node.spec.session_id).is_dir()


# ── 14. FIX 4 (JD-R1): single-token compat bypass guard ─────────────────────


class TestCompatSingleTokenGuard:
    """FIX 4: --execution-mode=compat_fixed_slippage (single-token form) must
    be stripped from extra_args just like the two-token form.
    """

    def test_single_token_compat_stripped(self, tmp_path: Any) -> None:
        """--execution-mode=compat_fixed_slippage is never forwarded to the child."""
        spawned_cmds: list[list[str]] = []

        def capture_spawn(cmd: list[str]) -> MagicMock:
            spawned_cmds.append(cmd)
            return _make_proc()

        spec = _make_spec(extra_args=["--execution-mode=compat_fixed_slippage"])
        node, _ = _make_node(spec, spawn_fn=capture_spawn, project_root=str(tmp_path))
        node.start(0.0)

        joined = " ".join(spawned_cmds[0])
        assert "compat_fixed_slippage" not in joined
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()

    def test_two_token_compat_still_stripped(self, tmp_path: Any) -> None:
        """The original two-token form still works (regression guard)."""
        spawned_cmds: list[list[str]] = []

        def capture_spawn(cmd: list[str]) -> MagicMock:
            spawned_cmds.append(cmd)
            return _make_proc()

        spec = _make_spec(extra_args=["--execution-mode", "compat_fixed_slippage"])
        node, _ = _make_node(spec, spawn_fn=capture_spawn, project_root=str(tmp_path))
        node.start(0.0)

        joined = " ".join(spawned_cmds[0])
        assert "compat_fixed_slippage" not in joined
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()

    def test_other_execution_mode_single_token_passes_through(self, tmp_path: Any) -> None:
        """--execution-mode=nautilus_l2_fill (not compat) is forwarded unchanged."""
        spawned_cmds: list[list[str]] = []

        def capture_spawn(cmd: list[str]) -> MagicMock:
            spawned_cmds.append(cmd)
            return _make_proc()

        spec = _make_spec(extra_args=["--execution-mode=nautilus_l2_fill"])
        node, _ = _make_node(spec, spawn_fn=capture_spawn, project_root=str(tmp_path))
        node.start(0.0)

        joined = " ".join(spawned_cmds[0])
        assert "--execution-mode=nautilus_l2_fill" in joined
        assert (tmp_path / "logs" / "sessions" / spec.session_id).is_dir()


# ── 15. FIX 5 (JD-R1): bootstrap isolation in start_all ────────────────────


class TestBootstrapIsolation:
    """FIX 5: a non-spawn exception escaping start() must not prevent siblings
    from starting.  start_all wraps each ns.start() in its own try/except.
    """

    def test_start_raising_unexpectedly_siblings_still_start(self, tmp_path: Any) -> None:
        """If one node's start() raises outside the spawn try/except, siblings start."""
        started = []

        class BootstrapBadNode(NodeSupervisor):
            def start(self, now: float) -> None:
                raise RuntimeError("unexpected bootstrap error escaping start()")

        class GoodNode(NodeSupervisor):
            def start(self, now: float) -> None:
                started.append(self.spec.name)

        spec_bad = _make_spec(name="bad_bs", session_id="sid_bad_bs")
        spec_good = _make_spec(name="good_bs", session_id="sid_good_bs")

        bad_node = BootstrapBadNode(spec_bad, str(tmp_path), spawn_fn=lambda cmd: _make_proc())
        good_node = GoodNode(spec_good, str(tmp_path), spawn_fn=lambda cmd: _make_proc())

        sup = TradingSupervisor([bad_node, good_node])
        # Must not raise despite bad_node.start() raising
        sup.start_all(now=0.0)

        assert "good_bs" in started, (
            "good node was not started — bootstrap isolation broken"
        )

    def test_start_all_does_not_propagate_exception(self, tmp_path: Any) -> None:
        """start_all itself must not raise even when a node's start() raises."""
        class AlwaysRaisesNode(NodeSupervisor):
            def start(self, now: float) -> None:
                raise ValueError("always bad")

        spec = _make_spec(name="always_bad", session_id="sid_always_bad")
        node = AlwaysRaisesNode(spec, str(tmp_path), spawn_fn=lambda cmd: _make_proc())
        sup = TradingSupervisor([node])

        try:
            sup.start_all(now=0.0)
        except Exception as exc:
            pytest.fail(
                f"start_all raised unexpectedly: {type(exc).__name__}: {exc}"
            )


class TestSupervisorSessionContainment:
    @pytest.mark.parametrize("bad_session_id", ["../escape", "..\\escape", "/absolute", "", ".", "..", "nested/session"])
    def test_invalid_session_id_rejected_before_supervisor_write_paths(self, bad_session_id: str, tmp_path: Any) -> None:
        """Supervisor must reject malformed or escaping session ids before path use."""
        spec = _make_spec(session_id=bad_session_id)

        with pytest.raises(ValueError, match="session_id"):
            NodeSupervisor(spec, str(tmp_path), spawn_fn=lambda cmd: _make_proc())

    def test_halt_writes_gaveup_json_atomically(self, tmp_path: Any, monkeypatch: Any) -> None:
        """gaveup.json writes should use the same atomic JSON contract."""
        calls: list[tuple[str, dict]] = []

        def fake_atomic_write(path: str, payload: dict) -> None:
            calls.append((path, payload))

        monkeypatch.setattr(ts, "_atomic_write_json", fake_atomic_write)
        spec = _make_spec(name="halt_me", strategy="paper", session_id="safe_session")
        node = NodeSupervisor(spec, str(tmp_path), spawn_fn=lambda cmd: _make_proc())
        node._crash_timestamps = [1.0, 2.0]
        node._crash_exit_codes = [1, 2]

        node._halt(now=3.0)

        assert calls[0][0].endswith(os.path.join("logs", "sessions", "safe_session", "gaveup.json"))
        assert calls[0][1]["session_id"] == "safe_session"
        assert calls[0][1]["last_exit_code"] == 2


class TestGracefulKeyboardInterrupt:
    def test_keyboard_interrupt_writes_stop_requests_before_kill(self, tmp_path: Any, monkeypatch: Any) -> None:
        """Ctrl+C should request per-session stops and avoid kill when nodes stop within the bounded wait."""
        spec_a = _make_spec(name="node_a", session_id="sid_a")
        spec_b = _make_spec(name="node_b", session_id="sid_b")
        proc_a = _make_proc(poll_return=None)
        proc_b = _make_proc(poll_return=None)
        proc_a.poll.side_effect = [None, 0, 0]
        proc_b.poll.side_effect = [None, 0, 0]
        node_a, _ = _make_node(spec_a, proc=proc_a, heartbeat_ts=1_000_000.0, project_root=str(tmp_path))
        node_b, _ = _make_node(spec_b, proc=proc_b, heartbeat_ts=1_000_000.0, project_root=str(tmp_path))
        supervisor = TradingSupervisor([node_a, node_b])

        times = iter([100.0, 100.0, 100.5])
        monkeypatch.setattr(ts.time, "time", lambda: next(times, 100.5))

        interrupted = False

        def interrupt_once(seconds: float) -> None:
            nonlocal interrupted
            if not interrupted:
                interrupted = True
                raise KeyboardInterrupt

        monkeypatch.setattr(ts.time, "sleep", interrupt_once)
        monkeypatch.setattr(ts, "_setup_logging", lambda project_root: None)

        supervisor.run()

        assert (tmp_path / "logs" / "sessions" / "sid_a" / "stop.request").read_text(encoding="utf-8") == "stop\n"
        assert (tmp_path / "logs" / "sessions" / "sid_b" / "stop.request").read_text(encoding="utf-8") == "stop\n"
        proc_a.kill.assert_not_called()
        proc_b.kill.assert_not_called()
        assert node_a.state == NodeState.STOPPED
        assert node_b.state == NodeState.STOPPED

    def test_stop_requested_live_child_is_not_terminal_and_is_killed_after_timeout(self, tmp_path: Any, monkeypatch: Any) -> None:
        """A live child with stop.request remains non-terminal until poll() confirms exit."""
        spec = _make_spec(name="node_a", session_id="sid_a")
        proc = _make_proc(poll_return=None)
        node, _ = _make_node(spec, proc=proc, heartbeat_ts=1_000_000.0, project_root=str(tmp_path))
        supervisor = TradingSupervisor([node])

        node.start(100.0)
        supervisor.request_stop_all()
        node.tick(100.0)

        assert node.state == NodeState.STOPPING
        assert supervisor.all_terminal() is False

        monkeypatch.setattr(ts.time, "time", lambda: 100.0)
        supervisor.wait_for_graceful_stop(timeout_s=0.0)
        supervisor.kill_live_processes()

        proc.kill.assert_called_once()
        assert node.state == NodeState.STOPPING


class TestStopRequestDuringNormalLoop:
    def test_stopping_child_is_killed_after_grace_timeout_during_tick(self, tmp_path: Any) -> None:
        spec = _make_spec(name="node_a", session_id="sid_a")
        proc = _make_proc(poll_return=None)
        node, _ = _make_node(spec, proc=proc, heartbeat_ts=1_000_000.0, project_root=str(tmp_path))

        node.start(100.0)
        node.request_stop()
        node.tick(100.0)
        node.tick(100.0 + ts.GRACEFUL_STOP_TIMEOUT_S + 0.1)

        assert node.state == NodeState.STOPPING
        proc.kill.assert_called_once()

    def test_stop_request_during_restarting_backoff_prevents_restart(self, tmp_path: Any) -> None:
        spec = _make_spec(name="node_a", session_id="sid_a")
        spawn_calls: list[list[str]] = []

        def spawn(cmd: list[str]) -> MagicMock:
            spawn_calls.append(cmd)
            return _make_proc(poll_return=1)

        node, _ = _make_node(spec, proc=None, heartbeat_ts="missing", project_root=str(tmp_path), spawn_fn=spawn)
        node.start(100.0)
        node.tick(101.0)
        assert node.state == NodeState.RESTARTING
        assert len(spawn_calls) == 1

        node.request_stop()
        node.tick(100.0 + BACKOFF_SEQUENCE[0] + 1.0)

        assert node.state == NodeState.STOPPED
        assert len(spawn_calls) == 1


# ── Fleet control: D2 (state publisher) ────────────────────────────────────────


class TestFleetStatePublisher:
    """docs/MULTIBOT_FLEET_DASHBOARD_DESIGN.md D2."""

    def test_to_fleet_dict_schema(self, tmp_path: Any) -> None:
        """Per-node fleet entry carries the exact fields the design specifies."""
        spec = _make_spec(name="node_a", strategy="momentum_long", session_id="sid_a")
        node, _ = _make_node(spec, project_root=str(tmp_path))

        entry = node.to_fleet_dict()

        assert entry == {
            "name": "node_a",
            "strategy": "momentum_long",
            "session_id": "sid_a",
            "state": NodeState.STARTING.value,
            "restarts_in_window": 0,
            "backoff_index": 0,
            "restart_due_at": None,
            "last_exit_code": None,
            "heartbeat_ts": None,
            "possible_open_position": None,
            "died_with_position": False,
            "unconfirmed_flat": False,
            "flatten_command": None,
            "protection_fault_count": None,
            "safety_net_count": None,
            "data_delay_entry_hold": None,
            "unproved_in_a_row": None,
            "kill_switch_tripped": None,
            "flatten_failure": None,
            "daily_loss_used_usdt": None,
            "daily_loss_limit_usdt": None,
        }

    def test_to_fleet_dict_carries_per_node_heartbeat_ts(self, tmp_path: Any) -> None:
        """FIX 1 (JD): the fleet dict must carry a per-NODE heartbeat, distinct
        from the supervisor-level heartbeat_ts published at the top of the
        fleet state payload — otherwise the fleet UI's AGE column has no
        field to read and renders '—' forever.

        The snapshot stores heartbeat_ts in MILLISECONDS (publisher format);
        to_fleet_dict must expose it converted to SECONDS via
        _get_heartbeat_ts(), matching the unit used elsewhere in this module.
        """
        spec = _make_spec(name="node_a", strategy="momentum_long", session_id="sid_a")
        node, _ = _make_node(spec, heartbeat_ts=1_700_000_000_000.0, project_root=str(tmp_path))

        entry = node.to_fleet_dict()

        assert entry["heartbeat_ts"] == 1_700_000_000.0

    def test_to_fleet_dict_heartbeat_ts_none_when_no_snapshot(self, tmp_path: Any) -> None:
        """No snapshot written yet (e.g. fresh STARTING node) -> None, not KeyError/crash."""
        spec = _make_spec(name="node_a", strategy="momentum_long", session_id="sid_a")
        node, _ = _make_node(spec, heartbeat_ts=None, project_root=str(tmp_path))

        entry = node.to_fleet_dict()

        assert entry["heartbeat_ts"] is None

    def test_to_fleet_dict_reflects_crash_history(self, tmp_path: Any) -> None:
        spec = _make_spec(session_id="sid_a")
        node, _ = _make_node(spec, project_root=str(tmp_path))
        node._crash_timestamps = [1.0, 2.0]
        node._crash_exit_codes = [1, 137]
        node._backoff_index = 2
        node._restart_due_at = 42.0
        node._state = NodeState.RESTARTING

        entry = node.to_fleet_dict()

        assert entry["state"] == "RESTARTING"
        assert entry["restarts_in_window"] == 2
        assert entry["backoff_index"] == 2
        assert entry["restart_due_at"] == 42.0
        assert entry["last_exit_code"] == 137

    def test_write_fleet_state_creates_expected_file(self, tmp_path: Any) -> None:
        spec_a = _make_spec(name="a", session_id="sid_a")
        spec_b = _make_spec(name="b", session_id="sid_b")
        node_a, _ = _make_node(spec_a, project_root=str(tmp_path))
        node_b, _ = _make_node(spec_b, project_root=str(tmp_path))
        sup = TradingSupervisor([node_a, node_b])

        sup.write_fleet_state(now=123.0)

        fleet_file = tmp_path / "logs" / "fleet" / "supervisor_state.json"
        assert fleet_file.exists()
        data = json.loads(fleet_file.read_text(encoding="utf-8"))
        assert data["heartbeat_ts"] == 123.0
        assert "supervisor_pid" in data
        assert {n["session_id"] for n in data["nodes"]} == {"sid_a", "sid_b"}

    def test_tick_all_publishes_fleet_state(self, tmp_path: Any) -> None:
        """Fleet state is written every tick, not only via an explicit call."""
        spec = _make_spec(session_id="sid_a")
        node, _ = _make_node(spec, heartbeat_ts=1000.0, project_root=str(tmp_path))
        sup = TradingSupervisor([node])

        sup.tick_all(now=1.0)

        fleet_file = tmp_path / "logs" / "fleet" / "supervisor_state.json"
        assert fleet_file.exists()

    def test_write_fleet_state_failure_does_not_raise(self, tmp_path: Any, monkeypatch: Any) -> None:
        """A best-effort write: an I/O error must not crash supervision."""
        spec = _make_spec(session_id="sid_a")
        node, _ = _make_node(spec, project_root=str(tmp_path))
        sup = TradingSupervisor([node])

        def boom(path: str, payload: dict) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(ts, "_atomic_write_json", boom)

        sup.write_fleet_state(now=1.0)  # must not raise


# ── Fleet control: D3 (start.request) ──────────────────────────────────────────


class TestStartRequest:
    """docs/MULTIBOT_FLEET_DASHBOARD_DESIGN.md D3."""

    def _drive_to_stopped(self, node: NodeSupervisor, now: float) -> None:
        """Helper: request_stop + tick with an exited process → STOPPED."""
        node._process = _make_proc(poll_return=0)
        node.request_stop()
        node.tick(now)
        assert node.state == NodeState.STOPPED

    def test_start_request_respawns_stopped_node(self, tmp_path: Any) -> None:
        spawn_calls: list[list[str]] = []

        def spawn(cmd: list[str]) -> MagicMock:
            spawn_calls.append(cmd)
            return _make_proc(poll_return=None)

        spec = _make_spec(name="node_a", session_id="sid_a")
        node, _ = _make_node(spec, project_root=str(tmp_path), spawn_fn=spawn)
        node.start(now=0.0)
        assert len(spawn_calls) == 1

        self._drive_to_stopped(node, now=1.0)
        # A prior stop.request is stale evidence, not an active intentional
        # stop — mirrors what the fleet API's /start endpoint does before
        # writing start.request (clears stop-wins from a PRIOR stop, per D3).
        os.unlink(node._stop_file)

        # Operator writes start.request (content is ignored by design).
        with open(node._start_file, "w", encoding="utf-8") as fh:
            fh.write("anything, ignored")

        node.tick(now=2.0)

        assert node.state == NodeState.STARTING
        assert len(spawn_calls) == 2
        assert not os.path.exists(node._start_file), "start.request must be consumed"

    def test_start_request_respawns_halted_node_and_clears_ceiling(self, tmp_path: Any) -> None:
        """A start.request on a HALTED node is an explicit operator override (D3/D5)."""
        session_id = "halt_and_restart"
        spec = _make_spec(session_id=session_id)
        node, _ = _make_node(spec, heartbeat_ts=None, project_root=str(tmp_path))

        def spawn(cmd: list[str]) -> MagicMock:
            return _make_proc(poll_return=None)

        node._spawn_fn = spawn
        base = 0.0
        node.start(now=base)

        t = base + STARTUP_GRACE_S + 1.0
        for i in range(MAX_RESTARTS):
            node._process = _make_proc(poll_return=1)
            node.tick(now=t)
            if i < MAX_RESTARTS - 1:
                t = node._restart_due_at + 0.1  # type: ignore[operator]
                node.tick(now=t)
                t += 0.1

        assert node.state == NodeState.HALTED
        gaveup_path = tmp_path / "logs" / "sessions" / session_id / "gaveup.json"
        assert gaveup_path.exists()

        with open(node._start_file, "w", encoding="utf-8") as fh:
            fh.write("start")

        node.tick(now=t + 10.0)

        assert node.state == NodeState.STARTING
        assert node._backoff_index == 0
        assert node._crash_timestamps == []
        assert not gaveup_path.exists(), "gaveup.json must be cleared on respawn"

    def test_start_request_stop_wins_precedence(self, tmp_path: Any) -> None:
        """If stop.request coexists, start.request is discarded; node stays STOPPED."""
        spawn_calls: list[list[str]] = []

        def spawn(cmd: list[str]) -> MagicMock:
            spawn_calls.append(cmd)
            return _make_proc(poll_return=None)

        spec = _make_spec(session_id="sid_race")
        node, _ = _make_node(spec, project_root=str(tmp_path), spawn_fn=spawn)
        node.start(now=0.0)
        self._drive_to_stopped(node, now=1.0)
        assert len(spawn_calls) == 1

        # Both files coexist — stop.request already present from request_stop().
        with open(node._start_file, "w", encoding="utf-8") as fh:
            fh.write("start")
        assert os.path.exists(node._stop_file)

        node.tick(now=2.0)

        assert node.state == NodeState.STOPPED, "stop must win over start"
        assert len(spawn_calls) == 1, "must NOT respawn"
        assert not os.path.exists(node._start_file), "start.request is discarded"
        assert os.path.exists(node._stop_file), "stop.request must survive stop-wins"

    def test_start_request_content_ignored_uses_declared_spec_only(self, tmp_path: Any) -> None:
        """The respawn command reflects ONLY the declared NodeSpec, never file content."""
        spawn_calls: list[list[str]] = []

        def spawn(cmd: list[str]) -> MagicMock:
            spawn_calls.append(cmd)
            return _make_proc(poll_return=None)

        spec = _make_spec(
            name="node_a", strategy="momentum_long", session_id="sid_a",
            venv_python=DEFAULT_VENV_PYTHON,
        )
        node, _ = _make_node(spec, project_root=str(tmp_path), spawn_fn=spawn)
        node.start(now=0.0)
        self._drive_to_stopped(node, now=1.0)
        os.unlink(node._stop_file)

        # Payload contains a would-be argv-injection attempt — must be ignored.
        with open(node._start_file, "w", encoding="utf-8") as fh:
            fh.write("--real --mainnet-exec --confirm-mainnet FAKE_TOKEN")

        node.tick(now=2.0)

        assert len(spawn_calls) == 2
        respawn_cmd = spawn_calls[-1]
        assert "--real" not in respawn_cmd
        assert "--mainnet-exec" not in respawn_cmd
        assert "--confirm-mainnet" not in respawn_cmd
        assert respawn_cmd == [
            DEFAULT_VENV_PYTHON,
            os.path.join(str(tmp_path), "scripts", "run_live_nautilus.py"),
            "--strategy", "momentum_long",
            "--session-id", "sid_a",
        ]

    def test_start_request_no_effect_while_running(self, tmp_path: Any) -> None:
        """A start.request sitting next to a RUNNING node's session dir is a no-op
        (only consumed from the STOPPED/HALTED branch of tick()) AND is
        actively discarded — it must not be allowed to survive into a LATER
        terminal transition (time-bomb guard, see TestStaleStartRequestTimeBomb)."""
        spec = _make_spec(session_id="sid_running")
        node, _ = _make_node(spec, heartbeat_ts=1000.0, project_root=str(tmp_path))
        node.start(now=0.0)
        node._process = _make_proc(poll_return=None)
        node.tick(now=1.0)
        assert node.state == NodeState.RUNNING

        os.makedirs(node._session_dir, exist_ok=True)
        with open(node._start_file, "w", encoding="utf-8") as fh:
            fh.write("start")

        node.tick(now=2.0)

        assert node.state == NodeState.RUNNING
        assert not os.path.exists(node._start_file), (
            "stale start.request observed while non-terminal must be discarded, "
            "not left to survive into a later terminal transition"
        )


class TestStaleStartRequestTimeBomb:
    """Regression for the CRITICAL time-bomb: a start.request deposited while
    a node is NOT terminal must never be auto-consumed after the node LATER
    reaches HALTED via the crash ceiling — that would clear the ceiling and
    respawn the node with no fresh operator intent, defeating the halt
    fail-safe. Mutation-proof: fails if either defense-in-depth half
    (supervisor discard while non-terminal, OR API 409 on non-terminal) is
    removed — this test targets the supervisor half directly.
    """

    def test_stale_start_request_discarded_before_later_halt(self, tmp_path: Any) -> None:
        session_id = "time_bomb_node"
        spec = _make_spec(session_id=session_id)
        node, _ = _make_node(
            spec, heartbeat_ts=1000.0, project_root=str(tmp_path)
        )

        def spawn(cmd: list[str]) -> MagicMock:
            return _make_proc(poll_return=None)

        node._spawn_fn = spawn
        base = 0.0
        node.start(now=base)

        # Node is RUNNING (non-terminal) when the stale start.request lands —
        # simulates a double-click / retried POST /start against a live node.
        node._process = _make_proc(poll_return=None)
        node.tick(now=base + 1.0)
        assert node.state == NodeState.RUNNING
        os.makedirs(node._session_dir, exist_ok=True)
        with open(node._start_file, "w", encoding="utf-8") as fh:
            fh.write("stale — deposited while node was RUNNING")

        # The very next tick (still RUNNING) must discard it immediately —
        # it must NOT survive to be reinterpreted later.
        node.tick(now=base + 2.0)
        assert node.state == NodeState.RUNNING
        assert not os.path.exists(node._start_file), (
            "stale start.request must be discarded while non-terminal, "
            "before any later terminal transition can consume it"
        )

        # From here on the injected snapshot (fixed heartbeat_ts=1000.0)
        # goes stale relative to advancing `now`, which the hard-crash loop
        # below overrides directly via poll_return anyway.

        # Now drive the node to HALTED via the crash ceiling (MAX_RESTARTS
        # crashes within CEILING_WINDOW_S) — a real safety gate that by
        # design requires explicit operator action to override.
        t = base + STARTUP_GRACE_S + 3.0
        for i in range(MAX_RESTARTS):
            node._process = _make_proc(poll_return=1)
            node.tick(now=t)
            if i < MAX_RESTARTS - 1:
                t = node._restart_due_at + 0.1  # type: ignore[operator]
                node.tick(now=t)
                t += 0.1

        assert node.state == NodeState.HALTED
        gaveup_path = tmp_path / "logs" / "sessions" / session_id / "gaveup.json"
        assert gaveup_path.exists(), "crash ceiling must still halt normally"

        # The stale start.request (discarded long ago) must NOT have been
        # sitting around to auto-consume on this HALT transition. One more
        # tick in the HALTED state must NOT respawn the node or clear the
        # ceiling — because there is no start.request left to consume.
        node.tick(now=t + 10.0)
        assert node.state == NodeState.HALTED, (
            "the halt fail-safe must not be silently defeated by a stale "
            "start.request that predates the halt"
        )
        assert gaveup_path.exists(), "gaveup.json / crash ceiling must remain intact"


# ── Fleet control: D4 (--hold) ──────────────────────────────────────────────────


class TestHoldFlag:
    """docs/MULTIBOT_FLEET_DASHBOARD_DESIGN.md D4."""

    def test_default_hold_false_matches_historical_exit_behavior(self, tmp_path: Any) -> None:
        spec = _make_spec(session_id="sid_a")
        node, _ = _make_node(spec, project_root=str(tmp_path))
        node._state = NodeState.STOPPED
        sup = TradingSupervisor([node])

        assert sup.all_terminal() is True
        assert sup._loop_should_continue(hold=False) is False

    def test_hold_true_keeps_looping_when_all_terminal(self, tmp_path: Any) -> None:
        spec = _make_spec(session_id="sid_a")
        node, _ = _make_node(spec, project_root=str(tmp_path))
        node._state = NodeState.STOPPED
        sup = TradingSupervisor([node])

        assert sup.all_terminal() is True
        assert sup._loop_should_continue(hold=True) is True

    def test_hold_true_still_continues_while_running(self, tmp_path: Any) -> None:
        spec = _make_spec(session_id="sid_a")
        node, _ = _make_node(spec, project_root=str(tmp_path))
        node._state = NodeState.RUNNING
        sup = TradingSupervisor([node])

        assert sup._loop_should_continue(hold=True) is True
        assert sup._loop_should_continue(hold=False) is True

    def test_cli_hold_flag_parsed(self) -> None:
        """--hold is parsed as a boolean flag by the REAL CLI parser, default False."""
        parser = ts._build_arg_parser()

        args_default = parser.parse_args(["--node", "strategy=x"])
        assert args_default.hold is False

        args_hold = parser.parse_args(["--node", "strategy=x", "--hold"])
        assert args_hold.hold is True


class TestSupervisorFlagValidation:
    @pytest.mark.parametrize("flag", [
        "--real", "--mainnet-exec", "--mainnet", "--rea", "--mainnet-e", "--r",
    ])
    def test_mainnet_abbreviations_are_refused_before_spawn(self, tmp_path, flag):
        from backend_nautilus.tests.test_intrabar_evaluation import _write_yaml

        _write_yaml(
            tmp_path, "sup_mainnet_interval_probe",
            evaluation={"mode": "interval", "interval_seconds": 0.5},
        )
        spawned = []
        spec = _make_spec(
            name="sup_abbrev_probe", strategy="sup_mainnet_interval_probe",
            session_id="sup_abbrev_s",
            extra_args=["--strategies-dir", str(tmp_path), flag],
        )
        node = NodeSupervisor(
            spec, str(tmp_path),
            spawn_fn=lambda cmd: spawned.append(cmd),
            read_snapshot_fn=lambda path: None,
        )
        with pytest.raises(ValueError) as exc:
            node.start(0.0)
        assert spawned == []
        assert "mainnet" in str(exc.value).lower()
        assert "sup_mainnet_interval_probe" in str(exc.value)

    @pytest.mark.parametrize("dup_args", [
        ["--strategy", "other"],
        ["--strategy=other"],
        ["--strat", "other"],
    ])
    def test_duplicate_strategy_in_extra_args_refused_before_spawn(
        self, tmp_path, dup_args,
    ):
        spawned = []
        spec = _make_spec(
            name="sup_dup_strategy", strategy="momentum_long",
            session_id="sup_dup_s", extra_args=list(dup_args),
        )
        node = NodeSupervisor(
            spec, str(tmp_path),
            spawn_fn=lambda cmd: spawned.append(cmd),
            read_snapshot_fn=lambda path: None,
        )
        with pytest.raises(ValueError) as exc:
            node.start(0.0)
        assert spawned == []
        assert "--strategy" in str(exc.value) or "strategy" in str(exc.value)
