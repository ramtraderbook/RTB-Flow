"""Durable observations for generator Replay runs, not an execution engine.

A terminal receipt is written only by the original process watcher. A missing
receipt cannot distinguish an orphan from a live subprocess after host restart.
Hashes detect accidental changes, not a malicious writer with filesystem access.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any


_RECEIPT_LOCK = threading.Lock()


class TrackingError(ValueError):
    pass


def _run_dir(root: Path, run_id: str) -> Path:
    if not re.fullmatch(r"naut_[A-Za-z0-9_-]+", run_id):
        raise TrackingError("invalid run id")
    path = root / run_id
    if root.is_symlink() or path.is_symlink():
        raise TrackingError("symlink in tracking path")
    return path


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _encoded(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _read(path: Path) -> dict:
    try:
        if path.is_symlink():
            raise ValueError("symlink")
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict):
            raise ValueError("not an object")
        return value
    except (OSError, ValueError, TypeError) as exc:
        raise TrackingError("missing or corrupt tracking evidence") from exc


def _strategy_key(strategy: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]+", strategy):
        return strategy
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", strategy).strip('_')[:48] or 'strategy'
    return f"{slug}_{_digest(strategy.encode('utf-8'))[:12]}"


def create(root: Path, run_id: str, context: dict, output: Path, strategy: str, *, supersedes: str | None = None, artifact_key: str | None = None) -> None:
    directory = _run_dir(root, run_id)
    if not isinstance(strategy, str) or not strategy or (artifact_key is not None and artifact_key != _strategy_key(strategy)):
        raise TrackingError("invalid strategy")
    root.mkdir(parents=True, exist_ok=True)
    if output.is_symlink() or output.resolve().parent != root.resolve().parent:
        raise TrackingError("invalid output directory")
    directory.mkdir()
    record = {"version": 1, "run_id": run_id, "context": context,
              "output": output.name, "strategy": strategy, "started_at": time.time()}
    if _strategy_key(strategy) != strategy:
        record['strategy_key'] = _strategy_key(strategy)
    if artifact_key is not None and artifact_key != strategy:
        record['artifact_key'] = artifact_key
    if supersedes is not None:
        record["supersedes"] = supersedes
    with (directory / "launch.json").open("xb") as handle:
        handle.write(_encoded(record))


def launch_context(root: Path, run_id: str) -> dict:
    """Read identity before validating the rest of a historical record."""
    record = _read(_run_dir(root, run_id) / "launch.json")
    context = record.get("context")
    if not isinstance(context, dict):
        raise TrackingError("missing launch context")
    return context


def load(root: Path, run_id: str, expected: dict | None = None, *, materialize: bool = False) -> dict | None:
    directory = _run_dir(root, run_id)
    if not directory.exists():
        return None
    record = _read(directory / "launch.json")
    if record.get("version") != 1 or record.get("run_id") != run_id:
        raise TrackingError("invalid tracking identity")
    context = record.get("context")
    if not isinstance(context, dict) or (expected is not None and context != expected):
        raise TrackingError("context mismatch")
    name = record.get("output")
    strategy = record.get("strategy")
    if (not isinstance(name, str) or Path(name).name != name or name in ("", ".", "..")
            or not isinstance(strategy, str) or not strategy
            or record.get('strategy_key', strategy) != _strategy_key(strategy)
            or ('artifact_key' in record and record['artifact_key'] != _strategy_key(strategy))
            or ('artifact_key' not in record and (Path(strategy).name != strategy or strategy in ('.', '..') or '/' in strategy or '\\' in strategy))):
        raise TrackingError("invalid output identity")
    output = root.parent / name
    if output.is_symlink() or not output.is_dir():
        raise TrackingError("invalid output directory")
    receipt_path = directory / "terminal.json"
    artifact_bytes = {}
    status = "interrupted"
    if receipt_path.exists():
        receipt = _read(receipt_path)
        if receipt.get("launch_sha256") != _digest(_encoded(record)):
            raise TrackingError("tracking launch mismatch")
        status = receipt.get("status")
        if status not in ("done", "error", "cancelled"):
            raise TrackingError("invalid terminal status")
        if status == "done":
            expected_files = ("metrics.json", "equity.json", "trades.json", f"{record.get('artifact_key', strategy)}.yaml")
            hashes = receipt.get("artifacts")
            if not isinstance(hashes, dict) or set(hashes) != set(expected_files):
                raise TrackingError("invalid artifact receipt")
            for filename in expected_files:
                path = output / filename
                try:
                    if path.is_symlink():
                        raise TrackingError("artifact mismatch")
                    data = path.read_bytes()
                    if _digest(data) != hashes[filename]:
                        raise TrackingError("artifact mismatch")
                    if materialize:
                        artifact_bytes[filename] = data
                except OSError as exc:
                    raise TrackingError("artifact unavailable") from exc
    return {**record, "status": status, "output_path": output, "artifact_bytes": artifact_bytes}


def finish(root: Path, run_id: str, status: str) -> None:
    if status not in ("done", "error", "cancelled"):
        raise TrackingError("invalid terminal status")
    record = load(root, run_id)
    if record is None:
        raise TrackingError("tracking run missing")
    output = record.pop("output_path")
    record.pop("status")
    record.pop("artifact_bytes")
    hashes = {}
    if status == "done":
        for name in ("metrics.json", "equity.json", "trades.json", f"{record.get('artifact_key', record['strategy'])}.yaml"):
            path = output / name
            if path.is_symlink() or not path.is_file():
                raise TrackingError("artifact unavailable")
            hashes[name] = _digest(path.read_bytes())
    receipt = {"launch_sha256": _digest(_encoded(record)), "status": status, "artifacts": hashes}
    directory = _run_dir(root, run_id)
    target = directory / 'terminal.json'
    with _RECEIPT_LOCK:
        if target.exists() or target.is_symlink():
            if _read(target) == receipt:
                return
            raise TrackingError('conflicting terminal receipt')
        temporary = directory / f'.terminal.{uuid.uuid4().hex}.tmp'
        with temporary.open('xb') as handle:
            handle.write(_encoded(receipt))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
