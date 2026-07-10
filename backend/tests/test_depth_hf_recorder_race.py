"""Focused DepthHFRecorder race regression tests."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import pathlib


def _load_depth_hf_module():
    module_path = (
        pathlib.Path(__file__).resolve().parents[1]
        / "recorder"
        / "depth_hf_recorder.py"
    )
    spec = importlib.util.spec_from_file_location("depth_hf_recorder_direct", module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _FakeDOMStore:
    def get_indicators(self):
        return {"dom_levels": []}


def test_start_rejects_file_exists_race_after_stale_marker_cleanup(tmp_path, monkeypatch):
    """start() returns False if another writer recreates the marker after stale cleanup."""
    module = _load_depth_hf_module()
    DepthHFRecorder = module.DepthHFRecorder

    depth_dir = tmp_path / "btcusdt" / "depth_snapshots"
    depth_dir.mkdir(parents=True)
    marker_path = depth_dir / ".writer_lock"
    marker_path.write_text(json.dumps({"pid": 99999, "started_at": "2026-01-01T00:00:00Z"}))

    recorder = DepthHFRecorder(data_dir=str(tmp_path), symbol="btcusdt")
    recorder._dom_store = _FakeDOMStore()

    real_open = module.os.open
    real_remove = module.os.remove
    state = {"removed": False}

    def fake_remove(path):
        real_remove(path)
        if path == recorder._writer_marker_path:
            state["removed"] = True

    def fake_open(path, flags, mode=0o777):
        if state["removed"] and path == recorder._writer_marker_path:
            raise FileExistsError("marker recreated by another process")
        return real_open(path, flags, mode)

    monkeypatch.setattr(module.os, "remove", fake_remove)
    monkeypatch.setattr(module.os, "open", fake_open)
    # Sonda tri-estado compartida: False = PID confirmado muerto (habilita el
    # sweep del marker stale, que es donde vive la race bajo test).
    monkeypatch.setattr(
        "backend.utils.process_liveness.pid_liveness",
        lambda pid, timeout_s=5.0: False,
    )

    started = asyncio.run(recorder.start())
    assert started is False
