"""Durable, independently verifiable artifacts for fresh Nautilus runs."""

from __future__ import annotations

import ctypes
import hashlib
import json
import logging
import os
import time
from enum import Enum
import re
import shutil
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from backend.generator.screening_priority import canonical_yaml_sha256

FRESH_PREROLL_DAYS = 14

_SAFE_RUN_ID = re.compile(r"^naut_[A-Za-z0-9_-]+$")
_ARTIFACTS = (
    "request.json",
    "strategy.yaml",
    "run-manifest.json",
    "metrics.json",
    "fidelity-gate.json",
)


class ArtifactVerificationError(ValueError):
    pass


class FreshReplayInterrupted(ArtifactVerificationError):
    pass


class FreshFidelityAuthorityUnavailable(ArtifactVerificationError):
    """Completed replay cannot validate under stale or untested gate authority."""


class FreshDispatchOrphaned(ArtifactVerificationError):
    pass


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _sha_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _json_hash(value: Any) -> str:
    return _sha_bytes(_canonical_bytes(value))


def _scaled(value: float, scale: int, field: str) -> int:
    try:
        scaled = Decimal(str(value)) * scale
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} is not a finite decimal") from exc
    integral = scaled.to_integral_value()
    if scaled != integral:
        raise ValueError(f"{field} exceeds canonical precision")
    return int(integral)


def canonical_fresh_economics(
    *,
    capital: float,
    leverage: int,
    slippage_pct: float,
    fees_pct: float,
    maker_fees_pct: float,
) -> dict[str, int]:
    """Normalize fresh API percentage rates to fraction ppb integers."""
    return {
        "capital_e8": _scaled(capital, 100_000_000, "capital"),
        "leverage": int(leverage),
        "slippage_rate_ppb": _scaled(slippage_pct / 100, 1_000_000_000, "slippage_pct"),
        "taker_fee_rate_ppb": _scaled(fees_pct / 100, 1_000_000_000, "fees_pct"),
        "maker_fee_rate_ppb": _scaled(
            maker_fees_pct / 100, 1_000_000_000, "maker_fees_pct"
        ),
    }


def validate_fresh_launch_binding(
    expected_binding: dict[str, Any], *, date_from: str, date_to: str,
    capital: float, leverage: int, slippage_pct: float, fees_pct: float,
    maker_fees_pct: float, cache_mode: str, execution_mode: str, planner_mode: str,
    signal_start: str | None = None,
) -> None:
    """Fail before spawning when HTTP runtime controls diverge from the seal."""

    expected_to = expected_binding.get("date_to")
    if expected_binding.get("window_semantics") == "exclusive_end":
        expected_to = (date.fromisoformat(expected_to) - timedelta(days=1)).isoformat()
    sealed_start = expected_binding.get("date_from")
    try:
        valid_start = (
            date_from == sealed_start if signal_start is None else
            signal_start == sealed_start
            and date.fromisoformat(date_from) == date.fromisoformat(sealed_start) - timedelta(days=FRESH_PREROLL_DAYS)
        )
    except (TypeError, ValueError, OverflowError):
        valid_start = False
    if not valid_start or date_to != expected_to:
        raise ValueError("fresh date window mismatch")
    economics = canonical_fresh_economics(
        capital=capital, leverage=leverage, slippage_pct=slippage_pct,
        fees_pct=fees_pct, maker_fees_pct=maker_fees_pct,
    )
    if economics != expected_binding.get("economics"):
        raise ValueError("fresh economics mismatch")
    for name, value in (
        ("cache_mode", cache_mode), ("execution_mode", execution_mode),
        ("planner_mode", planner_mode),
    ):
        if expected_binding.get(name) != value:
            raise ValueError(f"fresh {name} mismatch")


def _reject_symlink(path: Path) -> None:
    current = path
    while True:
        if current.exists() and current.is_symlink():
            raise ValueError(f"artifact path contains symlink: {current}")
        if current.parent == current:
            return
        current = current.parent


def safe_run_directory(result_root: str | Path, nautilus_run_id: str) -> Path:
    if not _SAFE_RUN_ID.fullmatch(nautilus_run_id):
        raise ValueError("invalid nautilus_run_id")
    root = Path(result_root)
    _reject_symlink(root)
    root.mkdir(parents=True, exist_ok=True)
    root_resolved = root.resolve(strict=True)
    run_dir = root_resolved / nautilus_run_id
    if run_dir.parent != root_resolved:
        raise ValueError("run directory escapes result root")
    _reject_symlink(run_dir)
    return run_dir


def _atomic_write(path: Path, content: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with temporary.open("wb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def _write_json(path: Path, value: Any) -> None:
    _atomic_write(path, _canonical_bytes(value))


def prepare_fresh_artifacts(
    *,
    result_root: str | Path,
    nautilus_run_id: str,
    expected_binding: dict[str, Any],
    yaml_content: str,
    argv: list[str],
    process_identity: dict[str, Any],
) -> Path:
    if not argv or any(not isinstance(part, str) or "\x00" in part for part in argv):
        raise ValueError("invalid subprocess argv")
    run_dir = safe_run_directory(result_root, nautilus_run_id)
    run_dir.mkdir(mode=0o700)
    yaml_hash = canonical_yaml_sha256(yaml_content)
    binding = json.loads(json.dumps(expected_binding))
    supplied_hash = binding.get("yaml_sha256")
    if supplied_hash not in (None, "", "placeholder", yaml_hash):
        raise ValueError("expected YAML identity does not match content")
    binding["yaml_sha256"] = yaml_hash
    argv_hash = _json_hash(argv)
    identity = {
        "pid": int(process_identity["pid"]),
        "started_at_ns": int(process_identity["started_at_ns"]),
        "argv_sha256": argv_hash,
    }
    request = {
        "schema_version": "1.0",
        "nautilus_run_id": nautilus_run_id,
        "yaml_sha256": yaml_hash,
        "expected_binding": binding,
        "expected_binding_sha256": _json_hash(binding),
    }
    manifest = {
        "schema_version": "1.0",
        "nautilus_run_id": nautilus_run_id,
        "argv": argv,
        "argv_sha256": argv_hash,
        "process_identity": identity,
        "expected_binding_sha256": request["expected_binding_sha256"],
    }
    _write_json(run_dir / "request.json", request)
    _atomic_write(run_dir / "strategy.yaml", yaml_content.encode("utf-8"))
    _write_json(run_dir / "run-manifest.json", manifest)
    return run_dir


def bind_fresh_process_identity(
    run_dir: str | Path, *, pid: int, started_at_ns: int, creation_ns: int | None = None
) -> None:
    """Idempotently bind identity observed by the child (parent bind is redundant)."""
    path = Path(run_dir)
    _reject_symlink(path)
    manifest = _read_json(path / "run-manifest.json", "manifest")
    requested = {
        "pid": int(pid),
        "started_at_ns": int(started_at_ns),
        "argv_sha256": manifest["argv_sha256"],
    }
    current = manifest.get("process_identity") or {}
    if int(requested["pid"]) <= 0 or int(requested["started_at_ns"]) <= 0:
        raise ArtifactVerificationError("invalid Fresh child process identity")
    if int(current.get("pid") or 0) not in (0, requested["pid"]):
        raise ArtifactVerificationError("conflicting Fresh child process identity")
    if int(current.get("started_at_ns") or 0) != requested["started_at_ns"]:
        raise ArtifactVerificationError("conflicting Fresh child start identity")
    if current.get("argv_sha256") != requested["argv_sha256"]:
        raise ArtifactVerificationError("conflicting Fresh child argv identity")
    if current == requested and (creation_ns is None or manifest.get("process_creation_ns") == creation_ns):
        return
    manifest["process_identity"] = requested
    if creation_ns is not None:
        manifest["process_creation_ns"] = creation_ns
    _write_json(path / "run-manifest.json", manifest)


def self_bind_fresh_process_identity(
    *, environ: Mapping[str, str] | None = None, pid: int | None = None
) -> bool:
    """Bind the child at its earliest entry using only inherited sealed context."""
    env = os.environ if environ is None else environ
    artifact_dir = env.get("RTB_FRESH_ARTIFACT_DIR")
    started_at = env.get("RTB_FRESH_STARTED_AT_NS")
    if not artifact_dir and not started_at:
        return False
    if not artifact_dir or not started_at:
        raise ArtifactVerificationError("incomplete Fresh child binding environment")
    child_pid = os.getpid() if pid is None else pid
    creation_ns = _process_creation_ns(child_pid) if os.name == "nt" else None
    bind_fresh_process_identity(
        artifact_dir,
        pid=child_pid,
        started_at_ns=int(started_at),
        creation_ns=creation_ns if creation_ns is not None else (0 if os.name == "nt" else None),
    )
    return True


def mark_fresh_launch_failed(run_dir: str | Path, *, error: str) -> None:
    """Prove Popen returned no child, making a pid=0 placeholder retryable."""
    path = Path(run_dir)
    manifest = _read_json(path / "run-manifest.json", "manifest")
    identity = manifest.get("process_identity") or {}
    if int(identity.get("pid") or 0) != 0:
        raise ArtifactVerificationError("cannot mark a bound Fresh child failed-to-start")
    body = {
        "schema_version": "1.0",
        "expected_binding_sha256": manifest["expected_binding_sha256"],
        "argv_sha256": manifest["argv_sha256"],
        "started_at_ns": int(identity["started_at_ns"]),
        "error": str(error),
    }
    _write_json(path / "launch-failed.json", body | {"receipt_sha256": _json_hash(body)})


class ProcessLiveness(Enum):
    ALIVE = "alive"
    DEAD = "dead"
    UNKNOWN = "unknown"


# The timestamp is captured before Popen; the manifest PID is bound by the
# Python child, which can follow a Windows venv launcher. Allow spawn latency.
_PROCESS_START_TOLERANCE_NS = 5_000_000_000
_last_unknown_warning = 0.0


def _open_windows_process(pid: int) -> tuple[int | None, int]:
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x1000, False, pid)
    return handle, 0 if handle else ctypes.get_last_error()


def _windows_creation_ns(kernel: Any, handle: int) -> int | None:
    from ctypes import wintypes

    creation, exit_time, kernel_time, user_time = (wintypes.FILETIME() for _ in range(4))
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    if not kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in (creation, exit_time, kernel_time, user_time))):
        return None
    ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
    return (ticks - 116444736000000000) * 100


def _process_creation_ns(pid: int) -> int | None:
    handle, _ = _open_windows_process(pid)
    if not handle:
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    from ctypes import wintypes
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    try:
        return _windows_creation_ns(kernel, handle)
    finally:
        kernel.CloseHandle(handle)


def _pid_is_alive(pid: int, started_at_ns: int | None = None, *, creation_ns: int | None = None) -> ProcessLiveness:
    if pid <= 0:
        return ProcessLiveness.DEAD
    if os.name == "nt":
        from ctypes import wintypes

        handle, error = _open_windows_process(pid)
        if not handle:
            return ProcessLiveness.DEAD if error == 87 else ProcessLiveness.UNKNOWN
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        try:
            code = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)):
                return ProcessLiveness.UNKNOWN
            if code.value != 259:
                return ProcessLiveness.DEAD
            if started_at_ns is not None:
                creation = _windows_creation_ns(kernel, handle)
                if creation is None:
                    return ProcessLiveness.UNKNOWN
                if creation_ns is not None:
                    if creation_ns == 0:
                        return ProcessLiveness.UNKNOWN
                    if creation != creation_ns:
                        return ProcessLiveness.DEAD
                elif creation > started_at_ns + _PROCESS_START_TOLERANCE_NS:
                    # Legacy manifests lack the child's actual creation time;
                    # a long pre-spawn write is indistinguishable from PID reuse.
                    return ProcessLiveness.UNKNOWN
            return ProcessLiveness.ALIVE
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return ProcessLiveness.DEAD
    except PermissionError:
        return ProcessLiveness.ALIVE
    except OSError:
        return ProcessLiveness.UNKNOWN
    return ProcessLiveness.ALIVE


def _warn_unknown_liveness(pid: int) -> None:
    global _last_unknown_warning
    now = time.monotonic()
    if now - _last_unknown_warning >= 60:
        _last_unknown_warning = now
        logging.getLogger(__name__).warning("Fresh process %s liveness unknown; retrying observation", pid)


def recover_fresh_dispatch(
    result_root: str | Path,
    nautilus_run_id: str,
    expected_binding: dict[str, Any],
    *,
    pid_is_alive: Callable[[int], bool | ProcessLiveness] | None = None,
    active_pid_is_alive: Callable[[int], bool] | None = None,
) -> dict[str, Any] | None:
    """Recover a content-bound launch without ever spawning it twice.

    A pid=0 manifest is ambiguous unless Popen durably recorded that it returned
    no child. A bound live process or completed artifact is reused. A
    dead bound process without completion is an orphan and must be superseded
    through the coordinator rather than silently relaunched under one identity.
    """
    run_dir = safe_run_directory(result_root, nautilus_run_id)
    if not run_dir.exists():
        return None
    request = _read_json(run_dir / "request.json", "request")
    manifest = _read_json(run_dir / "run-manifest.json", "manifest")
    if (
        request.get("nautilus_run_id") != nautilus_run_id
        or manifest.get("nautilus_run_id") != nautilus_run_id
        or manifest.get("argv_sha256") != _json_hash(manifest.get("argv"))
    ):
        raise ArtifactVerificationError("Fresh dispatch argv or run identity mismatch")
    strategy_path = run_dir / "strategy.yaml"
    if (
        not strategy_path.is_file()
        or canonical_yaml_sha256(strategy_path.read_text(encoding="utf-8"))
        != request.get("yaml_sha256")
    ):
        raise ArtifactVerificationError("Fresh dispatch strategy artifact mismatch")
    if (
        request.get("expected_binding") != expected_binding
        or request.get("expected_binding_sha256") != _json_hash(expected_binding)
        or manifest.get("expected_binding_sha256")
        != request.get("expected_binding_sha256")
    ):
        raise ArtifactVerificationError("Fresh dispatch binding mismatch")
    identity = manifest.get("process_identity") or {}
    pid = int(identity.get("pid") or 0)
    if pid == 0:
        failed_path = run_dir / "launch-failed.json"
        if not failed_path.is_file():
            observed = pid_is_alive(0) if pid_is_alive else False
            if observed is True or observed is ProcessLiveness.ALIVE or (
                active_pid_is_alive and active_pid_is_alive(0)
            ):
                return {
                    "nautilus_run_id": nautilus_run_id,
                    "artifact_dir": str(run_dir),
                    "recovered": True,
                }
            raise FreshDispatchOrphaned(
                "Fresh dispatch pid=0 is ambiguous; child startup may still exist"
            )
        failed = _read_json(failed_path, "launch failure")
        supplied = failed.pop("receipt_sha256", None)
        if (
            supplied != _json_hash(failed)
            or failed.get("expected_binding_sha256")
            != manifest.get("expected_binding_sha256")
            or failed.get("argv_sha256") != manifest.get("argv_sha256")
            or int(failed.get("started_at_ns") or 0)
            != int(identity.get("started_at_ns") or 0)
        ):
            raise ArtifactVerificationError("Fresh failed-launch proof mismatch")
        shutil.rmtree(run_dir)
        return None
    if (
        identity.get("argv_sha256") != manifest.get("argv_sha256")
        or int(identity.get("started_at_ns") or 0) <= 0
    ):
        raise ArtifactVerificationError("Fresh process identity mismatch")
    if (run_dir / "completion.json").is_file():
        liveness = ProcessLiveness.ALIVE
    elif active_pid_is_alive and active_pid_is_alive(pid):
        liveness = ProcessLiveness.ALIVE
    elif pid_is_alive is not None:
        observed = pid_is_alive(pid)
        liveness = observed if isinstance(observed, ProcessLiveness) else (
            ProcessLiveness.ALIVE if observed else ProcessLiveness.DEAD
        )
    else:
        creation_ns = manifest.get("process_creation_ns")
        if creation_ns is None:
            liveness = _pid_is_alive(pid, int(identity["started_at_ns"]))
        else:
            liveness = _pid_is_alive(pid, int(identity["started_at_ns"]), creation_ns=int(creation_ns))
    if liveness is ProcessLiveness.UNKNOWN:
        _warn_unknown_liveness(pid)
    if liveness is not ProcessLiveness.DEAD:
        return {
            "nautilus_run_id": nautilus_run_id,
            "artifact_dir": str(run_dir),
            "recovered": True,
        }
    raise FreshDispatchOrphaned(
        "Fresh dispatch process is no longer active and has no completion artifact"
    )


def append_fresh_daily_checkpoint(
    run_dir: str | Path, *, generation_id: str, day_index: int,
    interval_from: str, interval_to: str, progress: dict[str, Any],
    previous_sha256: str | None = None,
) -> dict[str, Any]:
    """Append observational progress; this is deliberately not engine state."""
    path = Path(run_dir)
    _reject_symlink(path)
    checkpoint_path = path / "daily-checkpoints.json"
    checkpoints: list[dict[str, Any]] = []
    if checkpoint_path.exists():
        value = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        if not isinstance(value, list):
            raise ValueError("invalid Fresh checkpoint chain")
        checkpoints = value
    expected_index = len(checkpoints)
    expected_previous = checkpoints[-1]["checkpoint_sha256"] if checkpoints else None
    if day_index != expected_index or previous_sha256 != expected_previous:
        raise ValueError("Fresh checkpoint previous hash or day index mismatch")
    body = {
        "generation_id": generation_id, "day_index": int(day_index),
        "interval_from": interval_from, "interval_to": interval_to,
        "progress": progress, "previous_sha256": previous_sha256,
    }
    checkpoint = body | {"checkpoint_sha256": _json_hash(body)}
    checkpoints.append(checkpoint)
    _write_json(checkpoint_path, checkpoints)
    return checkpoint


def request_fresh_interruption(
    run_dir: str | Path, *, generation_id: str, process_id: int, reason: str
) -> dict[str, Any]:
    """Durably request a controlled stop after at least one observed day.

    The marker is evidence of an operator-requested recovery exercise, not a
    replay checkpoint.  Finalization content-binds it and classifies a
    subsequently terminated process as interrupted rather than failed.
    """
    path = Path(run_dir)
    _reject_symlink(path)
    if (path / "completion.json").exists():
        raise ValueError("Fresh replay is already complete")
    request = _read_json(path / "request.json", "request")
    manifest = _read_json(path / "run-manifest.json", "manifest")
    expected = request.get("expected_binding") or {}
    if expected.get("generation_id") != generation_id:
        raise ValueError("Fresh interruption generation mismatch")
    if int((manifest.get("process_identity") or {}).get("pid") or 0) != int(process_id):
        raise ValueError("Fresh interruption process mismatch")
    checkpoints = _read_json_list(path / "daily-checkpoints.json", "daily checkpoints")
    if not checkpoints or checkpoints[-1].get("generation_id") != generation_id:
        raise ValueError("Fresh interruption requires an observed generation checkpoint")
    normalized_reason = reason.strip()
    if not normalized_reason or len(normalized_reason) > 128:
        raise ValueError("invalid Fresh interruption reason")
    marker = {
        "schema_version": "1.0",
        "generation_id": generation_id,
        "process_id": int(process_id),
        "reason": normalized_reason,
        "last_checkpoint_sha256": checkpoints[-1]["checkpoint_sha256"],
    }
    _write_json(path / "interruption-request.json", marker)
    return marker


def finalize_fresh_artifacts(
    run_dir: str | Path,
    *,
    status: str,
    metrics: dict[str, Any],
    fidelity_gate: dict[str, Any],
    process_identity: dict[str, Any],
) -> None:
    path = Path(run_dir)
    _reject_symlink(path)
    manifest = json.loads((path / "run-manifest.json").read_text(encoding="utf-8"))
    # Encode only known unbounded ratios; all other nonfinite values remain
    # subject to strict JSON rejection. Never modify the caller's metrics.
    metrics = dict(metrics)
    for key in ("profit_factor", "profit_factor_haircut", "sortino_ratio", "sortino",
                "sortino_ratio_compound", "calmar_ratio"):
        if metrics.get(key) == float("inf"):
            metrics[key] = "Infinity"
    _write_json(path / "metrics.json", metrics)
    _write_json(path / "fidelity-gate.json", fidelity_gate)
    artifacts = list(_ARTIFACTS)
    if (path / "daily-checkpoints.json").is_file():
        artifacts.append("daily-checkpoints.json")
    interruption = path / "interruption-request.json"
    if interruption.is_file():
        marker = _read_json(interruption, "interruption request")
        request = _read_json(path / "request.json", "request")
        checkpoints = _read_json_list(path / "daily-checkpoints.json", "daily checkpoints")
        expected = request.get("expected_binding") or {}
        if (
            not checkpoints
            or marker.get("generation_id") != expected.get("generation_id")
            or marker.get("process_id") != int(process_identity["pid"])
            or marker.get("last_checkpoint_sha256") != checkpoints[-1].get("checkpoint_sha256")
        ):
            raise ValueError("invalid Fresh interruption request")
        artifacts.append("interruption-request.json")
        if status != "done":
            status = "interrupted"
    artifact_hashes = {
        name: _sha_bytes((path / name).read_bytes())
        for name in artifacts
        if name != "metrics.json" and name != "fidelity-gate.json"
    }
    artifact_hashes["metrics.json"] = _sha_bytes((path / "metrics.json").read_bytes())
    artifact_hashes["fidelity-gate.json"] = _sha_bytes(
        (path / "fidelity-gate.json").read_bytes()
    )
    identity = {
        "pid": int(process_identity["pid"]),
        "started_at_ns": int(process_identity["started_at_ns"]),
        "argv_sha256": manifest["argv_sha256"],
    }
    _write_json(
        path / "completion.json",
        {
            "schema_version": "1.0",
            "status": status,
            "process_identity": identity,
            "artifact_hashes": artifact_hashes,
        },
    )


def publish_fresh_completion_from_output(
    run_dir: str | Path,
    output_dir: str | Path,
    *,
    fidelity_gate: dict[str, Any],
) -> None:
    """Let the self-bound Fresh child publish its own terminal receipt.

    The route watcher is only an observer and can disappear with its host
    process.  The child owns the output bytes and the bound process identity,
    so it is the only process allowed to turn a completed output into the
    content-bound completion artifact.
    """
    path = Path(run_dir)
    output = Path(output_dir)
    _reject_symlink(path)
    _reject_symlink(output)
    if not output.is_dir():
        raise ArtifactVerificationError("Fresh output directory is unavailable")
    request = _read_json(path / "request.json", "request")
    manifest = _read_json(path / "run-manifest.json", "manifest")
    identity = manifest.get("process_identity") or {}
    if int(identity.get("pid") or 0) <= 0 or int(identity.get("started_at_ns") or 0) <= 0:
        raise ArtifactVerificationError("Fresh child process identity is unavailable")
    metrics = _read_json(output / "metrics.json", "Nautilus output metrics")
    expected = request.get("expected_binding") or {}
    if canonical_yaml_sha256((path / "strategy.yaml").read_text(encoding="utf-8")) != expected.get("yaml_sha256"):
        raise ArtifactVerificationError("Fresh output binding YAML mismatch")
    finalize_fresh_artifacts(
        path,
        status="done",
        metrics=metrics,
        fidelity_gate=fidelity_gate,
        process_identity=identity,
    )


def _read_json(path: Path, label: str) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ArtifactVerificationError(f"missing or corrupt {label}") from exc
    if not isinstance(value, dict):
        raise ArtifactVerificationError(f"invalid {label}")
    return value


def verify_fresh_artifacts(
    run_dir: str | Path, expected_binding: dict[str, Any]
) -> dict[str, Any]:
    path = Path(run_dir)
    try:
        _reject_symlink(path)
    except ValueError as exc:
        raise ArtifactVerificationError(str(exc)) from exc
    def decode_json(content: bytes, label: str, expected_type: type) -> Any:
        def reject_constant(value: str) -> None:
            raise ValueError(f"non-standard JSON constant: {value}")

        try:
            value = json.loads(content.decode("utf-8"), parse_constant=reject_constant)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ArtifactVerificationError(f"missing or corrupt {label}") from exc
        if not isinstance(value, expected_type):
            raise ArtifactVerificationError(f"invalid {label}")
        return value

    def read_content(name: str) -> bytes:
        artifact = path / name
        try:
            if not artifact.is_file():
                raise OSError("not a file")
            return artifact.read_bytes()
        except OSError as exc:
            raise ArtifactVerificationError(f"missing or corrupt {name}") from exc

    completion = decode_json(read_content("completion.json"), "completion", dict)
    hashes = completion.get("artifact_hashes") or {}
    if not isinstance(hashes, dict):
        raise ArtifactVerificationError("invalid artifact hashes")
    artifacts = list(_ARTIFACTS)
    if "daily-checkpoints.json" in hashes:
        artifacts.append("daily-checkpoints.json")
    if "interruption-request.json" in hashes:
        artifacts.append("interruption-request.json")
    snapshot = {}
    for name in artifacts:
        try:
            content = read_content(name)
        except ArtifactVerificationError as exc:
            raise ArtifactVerificationError(f"artifact hash mismatch: {name}") from exc
        if hashes.get(name) != _sha_bytes(content):
            raise ArtifactVerificationError(f"artifact hash mismatch: {name}")
        snapshot[name] = content

    request = decode_json(snapshot["request.json"], "request", dict)
    manifest = decode_json(snapshot["run-manifest.json"], "manifest", dict)
    metrics = decode_json(snapshot["metrics.json"], "metrics", dict)
    fidelity = decode_json(snapshot["fidelity-gate.json"], "fidelity gate", dict)

    if request.get("expected_binding") != expected_binding:
        raise ArtifactVerificationError("expected binding mismatch")
    if request.get("expected_binding_sha256") != _json_hash(expected_binding):
        raise ArtifactVerificationError("expected binding hash mismatch")
    if manifest.get("expected_binding_sha256") != request["expected_binding_sha256"]:
        raise ArtifactVerificationError("manifest binding mismatch")
    if manifest.get("process_identity") != completion.get("process_identity"):
        raise ArtifactVerificationError("process identity mismatch")
    if completion.get("status") in {"cancelled", "interrupted"}:
        raise FreshReplayInterrupted("fresh replay generation was interrupted")
    if completion.get("status") == "running":
        raise FreshReplayInterrupted(
            "fresh replay generation did not reach terminal completion"
        )
    if completion.get("status") != "done":
        raise ArtifactVerificationError("fresh run did not complete")
    if metrics.get("result_class") != "VALIDATED":
        warning = str((metrics.get("gate_metadata") or {}).get("warning") or "")
        if (metrics.get("gate_status") == "untested"
            or (metrics.get("gate_metadata") or {}).get("gate_status") == "untested"
            or warning.startswith("gate_summary_stale:")):
            raise FreshFidelityAuthorityUnavailable(
                "fresh fidelity authority stale or untested; refresh gates and start a new milestone"
            )
        if (metrics.get("parity_report") or {}).get("classification") == "infrastructure_blocked":
            raise FreshReplayInterrupted(
                "fresh parity baseline infrastructure is unavailable; replay is required"
            )
        raise ArtifactVerificationError("fresh result is not VALIDATED")
    if fidelity.get("status") != "passed" or fidelity.get("sha256") != expected_binding.get(
        "fidelity_gate_sha256"
    ):
        raise ArtifactVerificationError("fidelity gate mismatch")
    if canonical_yaml_sha256(snapshot["strategy.yaml"].decode("utf-8")) != expected_binding.get(
        "yaml_sha256"
    ):
        raise ArtifactVerificationError("YAML identity mismatch")

    purpose = expected_binding.get("purpose")
    preroll = None
    if purpose == "BOUNDED_EXECUTABILITY_FIDELITY":
        argv = manifest.get("argv")
        if not isinstance(argv, list) or manifest.get("argv_sha256") != _json_hash(argv):
            raise ArtifactVerificationError("Fresh manifest argv mismatch")
        if "--signal-start" in argv:
            try:
                def arg_value(flag: str) -> str:
                    if argv.count(flag) != 1:
                        raise ValueError(flag)
                    return argv[argv.index(flag) + 1]
                sealed_start = date.fromisoformat(expected_binding["date_from"])
                sealed_end = date.fromisoformat(expected_binding["date_to"])
                if expected_binding.get("window_semantics") != "exclusive_end":
                    sealed_end += timedelta(days=1)
                first = sealed_start - timedelta(days=FRESH_PREROLL_DAYS)
                preroll = {"signal_start": sealed_start.isoformat(),
                           "preroll_from": first.isoformat(), "preroll_days": FRESH_PREROLL_DAYS}
                if (arg_value("--signal-start") != preroll["signal_start"]
                    or arg_value("--from") != preroll["preroll_from"]
                    or arg_value("--to") != (sealed_end - timedelta(days=1)).isoformat()
                    or any(metrics.get(k) != v for k, v in preroll.items())
                    or type(metrics.get("preroll_days")) is not int):
                    raise ValueError("preroll binding")
                days = [(first + timedelta(days=i)).isoformat() for i in range((sealed_end - first).days)]
                if metrics.get("processed_aggtrade_days_utc") != days:
                    raise ValueError("processed days")
                boundary = int(datetime.combine(sealed_start, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
                end_boundary = int(datetime.combine(sealed_end, datetime.min.time(), tzinfo=timezone.utc).timestamp() * 1000)
                fills = metrics.get("native_fills")
                count = metrics.get("native_fill_count")
                trades = metrics.get("total_trades")
                if (not isinstance(fills, list) or type(count) is not int or count != len(fills)
                    or type(trades) is not int or trades < 0 or count < trades):
                    raise ValueError("native fill count")
                previous_ts = boundary
                previous_seq = -1
                for fill in fills:
                    if (not isinstance(fill, dict) or type(fill.get("ts_ms")) is not int
                        or fill["ts_ms"] <= boundary or fill["ts_ms"] < previous_ts or fill["ts_ms"] >= end_boundary
                        or fill.get("side") not in ("BUY", "SELL")
                        or type(fill.get("seq")) is not int or fill["seq"] <= previous_seq
                        or fill.get("role") not in ("entry", "exit")
                        or not isinstance(fill.get("client_order_id"), str) or not fill["client_order_id"].strip()):
                        raise ValueError("native fill")
                    previous_ts = fill["ts_ms"]
                    previous_seq = fill["seq"]
                if fills and fills[0]["role"] != "entry":
                    raise ValueError("first fill is not an entry")
                ledger = metrics.get("entry_signal_observations")
                if not isinstance(ledger, dict) or not isinstance(ledger.get("observations"), list):
                    raise ValueError("entry observations")
                observations = ledger["observations"]
                if type(ledger.get("count")) is not int or ledger["count"] != len(observations):
                    raise ValueError("entry observation count")
                for observation in observations:
                    if (not isinstance(observation, dict) or type(observation.get("timestamp_ms")) is not int
                        or not boundary < observation["timestamp_ms"] < end_boundary
                        or observation.get("side") not in ("LONG", "SHORT")):
                        raise ValueError("entry observation")
                # Bar-close nanoseconds may project the signal one millisecond
                # after its fill. A boundary fill cannot be explained this way:
                # evaluation at the start boundary is explicitly suppressed.
                if fills:
                    first = fills[0]
                    for entry in (fill for fill in fills if fill['role'] == 'entry'
                                  and fill['ts_ms'] == first['ts_ms']):
                        side = 'LONG' if entry['side'] == 'BUY' else 'SHORT'
                        if not any(
                            obs['side'] == side and (
                                obs['timestamp_ms'] <= entry['ts_ms']
                                or (obs['timestamp_ms'] == entry['ts_ms'] + 1
                                    and obs['timestamp_ms'] % 300_000 == 0)
                            ) for obs in observations
                        ):
                            raise ValueError("first fill lacks a qualifying entry observation")
            except (ValueError, TypeError, KeyError, IndexError, OverflowError) as exc:
                raise ArtifactVerificationError("invalid Fresh preroll evidence") from exc
        selector = expected_binding.get("selector")
        if selector == "admission-holdout-7d/v1":
            holdout = expected_binding.get("holdout_window")
            sealed = expected_binding.get("sealed_window") or {}
            try:
                end = (date.fromisoformat(holdout["date_to"]) + timedelta(days=1)).isoformat()
                valid = (holdout["date_from"] == expected_binding.get("date_from") == sealed.get("date_from")
                         and end == expected_binding.get("date_to") == sealed.get("date_to")
                         and date.fromisoformat(end) - date.fromisoformat(holdout["date_from"]) == timedelta(days=7)
                         and sealed.get("selector") == selector
                         and sealed.get("sealed_window_sha256") == expected_binding.get("sealed_binding_sha256")
                         and _json_hash({k: v for k, v in sealed.items() if k != "sealed_window_sha256"}) == sealed.get("sealed_window_sha256"))
            except (TypeError, KeyError, ValueError):
                valid = False
            if not valid:
                raise ArtifactVerificationError("bounded Fresh holdout binding mismatch")
        elif selector != "screening-signal-trailing-7d/v1":
            raise ArtifactVerificationError("bounded Fresh selector mismatch")
        expected_metrics_to = str(expected_binding.get("date_to") or "")
        if expected_binding.get("window_semantics") == "exclusive_end":
            expected_metrics_to = (
                date.fromisoformat(expected_metrics_to) - timedelta(days=1)
            ).isoformat()
        if (
            metrics.get("date_from") != (preroll["preroll_from"] if preroll else expected_binding.get("date_from"))
            or metrics.get("date_to") != expected_metrics_to
        ):
            raise ArtifactVerificationError("metrics date window mismatch")
        if "daily-checkpoints.json" not in snapshot:
            raise ArtifactVerificationError("artifact hash mismatch: daily-checkpoints.json")
        checkpoints = decode_json(snapshot["daily-checkpoints.json"], "daily checkpoints", list)
        if any(not isinstance(item, dict) for item in checkpoints):
            raise ArtifactVerificationError("invalid daily checkpoints")
        expected_start = preroll["preroll_from"] if preroll else expected_binding.get("date_from")
        if preroll and len(checkpoints) != len(days):
            raise ArtifactVerificationError("invalid Fresh preroll daily checkpoints")
        previous = None
        for index, checkpoint in enumerate(checkpoints):
            body = {key: value for key, value in checkpoint.items() if key != "checkpoint_sha256"}
            if (
                checkpoint.get("generation_id") != expected_binding.get("generation_id")
                or checkpoint.get("day_index") != index
                or checkpoint.get("previous_sha256") != previous
                or checkpoint.get("checkpoint_sha256") != _json_hash(body)
                or checkpoint.get("interval_from") != expected_start
            ):
                raise ArtifactVerificationError("daily checkpoint hash chain mismatch")
            if preroll:
                expected_end = (date.fromisoformat(days[index]) + timedelta(days=1)).isoformat()
                progress = checkpoint.get("progress")
                if (checkpoint.get("interval_from") != days[index]
                    or checkpoint.get("interval_to") != expected_end
                    or (index < FRESH_PREROLL_DAYS and (
                        not isinstance(progress, dict)
                        or type(progress.get("observed_trade_count")) is not int
                        or progress["observed_trade_count"] != 0))):
                    raise ArtifactVerificationError("invalid Fresh preroll daily checkpoints")
            expected_start = checkpoint.get("interval_to")
            previous = checkpoint.get("checkpoint_sha256")
        if not checkpoints or expected_start != expected_binding.get("date_to"):
            raise ArtifactVerificationError("daily checkpoints do not cover sealed window")
        if (
            metrics.get("execution_mode") != "nautilus_trade_fill"
            or int(metrics.get("total_trades") or 0) < 1
        ):
            raise ArtifactVerificationError("bounded Fresh lacks an in-window native fill")

    receipt = {
        "schema_version": "1.0",
        "accepted": True,
        "result_class": "VALIDATED",
        "expected_binding_sha256": request["expected_binding_sha256"],
        "artifact_hashes": hashes,
        "process_identity": manifest["process_identity"],
        "metrics": {key: metrics[key] for key in ("profit_factor", "profit_factor_haircut", "total_trades") if key in metrics},
    }
    if purpose:
        receipt["purpose"] = purpose
        receipt["selector"] = expected_binding.get("selector")
        receipt["generation_id"] = expected_binding.get("generation_id")
        receipt["checkpoint_count"] = len(checkpoints)
        receipt["checkpoints"] = checkpoints
    if preroll is not None:
        receipt["preroll"] = preroll
    receipt["receipt_sha256"] = _json_hash(receipt)
    return receipt


def _read_json_list(path: Path, label: str) -> list[dict[str, Any]]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ArtifactVerificationError(f"missing or corrupt {label}") from exc
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise ArtifactVerificationError(f"invalid {label}")
    return value
