#!/usr/bin/env python3
"""Supervisor and manual controls for the MAREA model paper bot (simulated).

Commands: start, stop, status, pause, resume, flatten.
No Windows auto-start is registered; everything is started manually.
"""
from __future__ import annotations

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend_nautilus.model_bot.config import (  # noqa: E402
    ACCOUNT_IDS,
    BOT_ID,
    DEFAULT_STATE_ROOT,
    DISPLAY_NAME,
)
from backend_nautilus.model_bot.state import FileLock  # noqa: E402

SUPERVISOR_DIR_NAME = "_supervisor"
BACKOFF_SEQUENCE = (5.0, 15.0, 45.0, 120.0, 300.0)
STABLE_RESET_S = 120.0
POLL_S = 0.5
STOP_TIMEOUT_S = 20.0
HEARTBEAT_STALE_S = 120.0
STARTUP_GRACE_S = 60.0
FRESH_HEARTBEAT_S = 30.0
KILL_WAIT_S = 5.0
START_TIMEOUT_S = 60.0
RESET_CLOSE_TIMEOUT_S = 120.0
RESET_STOP_TIMEOUT_S = 30.0
# Longer than the longest restart backoff.
RESET_RESTART_TIMEOUT_S = BACKOFF_SEQUENCE[-1] + START_TIMEOUT_S
OP_LOCK_TIMEOUT_S = 120.0
SUPERVISOR_LOCK_RETRY_S = 5.0
INTENT_RETRIES = 4
INTENT_RETRY_DELAY_S = 0.05
LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 5


def _venv_python() -> str:
    if os.name == "nt":
        local = ROOT / ".venv-nautilus" / "Scripts" / "python.exe"
    else:
        local = ROOT / ".venv-nautilus" / "bin" / "python"
    if local.is_file():
        return str(local)
    return str(sys.executable)


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, sort_keys=True)
        fh.write("\n")
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass
    last = None
    for _ in range(30):
        try:
            os.replace(tmp, path)
            return
        except OSError as exc:
            last = exc
            time.sleep(0.02)
    if last is not None:
        raise last


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _supervisor_dir(state_root: Path, bot_id: str) -> Path:
    return Path(state_root) / bot_id / SUPERVISOR_DIR_NAME


def _account_dir(state_root: Path, bot_id: str, account: str) -> Path:
    return Path(state_root) / bot_id / account


def _rotate_log(path: Path) -> None:
    try:
        if not path.is_file() or path.stat().st_size < LOG_MAX_BYTES:
            return
        for idx in range(LOG_BACKUPS - 1, 0, -1):
            src = path.with_name(path.name + f".{idx}")
            dst = path.with_name(path.name + f".{idx + 1}")
            if src.is_file():
                try:
                    os.replace(src, dst)
                except OSError:
                    pass
        try:
            os.replace(path, path.with_name(path.name + ".1"))
        except OSError:
            pass
    except OSError:
        pass


def _is_locked(path: Path) -> bool:
    lock = FileLock(path)
    if lock.acquire():
        lock.release()
        return False
    return True


def _sanitized_env() -> dict[str, str]:
    env = {}
    for key, value in os.environ.items():
        upper = key.upper()
        if upper.startswith(("BINANCE_", "TESTNET_", "MAINNET_")):
            continue
        if "API_KEY" in upper or "API_SECRET" in upper or "TOKEN" in upper or "SECRET" in upper:
            continue
        env[key] = value
    env["PYTHONUTF8"] = "1"
    return env


def _set_low_priority() -> None:
    try:
        import psutil

        proc = psutil.Process()
        if os.name == "nt":
            proc.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
        else:
            proc.nice(10)
    except Exception:
        pass


def _spawn_detached(cmd: list[str], log_path: Path, cwd: Path) -> int:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    _rotate_log(log_path)
    out = open(log_path, "a", encoding="utf-8")
    try:
        kwargs: dict = {
            "cwd": str(cwd),
            "stdin": subprocess.DEVNULL,
            "stdout": out,
            "stderr": subprocess.STDOUT,
            "env": _sanitized_env(),
            "close_fds": True,
        }
        if os.name == "nt":
            kwargs["creationflags"] = (
                getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            )
        else:
            kwargs["start_new_session"] = True
        proc = subprocess.Popen(cmd, **kwargs)
        return int(proc.pid)
    finally:
        try:
            out.close()
        except Exception:
            pass


def _supervisor_state_path(state_root: Path, bot_id: str) -> Path:
    return _supervisor_dir(state_root, bot_id) / "supervisor_state.json"


def _stop_file(state_root: Path, bot_id: str) -> Path:
    return _supervisor_dir(state_root, bot_id) / "stop.request"


def _lock_path(state_root: Path, bot_id: str) -> Path:
    return _supervisor_dir(state_root, bot_id) / "supervisor.lock"


def _intent_path(state_root: Path, bot_id: str) -> Path:
    """Single owner intent file: last writer wins (run or stop)."""
    return _supervisor_dir(state_root, bot_id) / "intent.json"


INTENT_OPTION_FIELDS = ("decision_source", "config", "dry_run", "synthetic_decisions",
                        "synthetic_stage_seconds", "poll_interval", "log_level")


def _validate_intent_options(options) -> tuple[dict | None, str | None]:
    if not isinstance(options, dict):
        return None, "options missing or not an object"
    if not all(key in options for key in INTENT_OPTION_FIELDS):
        return None, "launch options are incomplete"
    decision_source = options.get("decision_source")
    config = options.get("config")
    dry_run = options.get("dry_run")
    synthetic = options.get("synthetic_decisions")
    stage = options.get("synthetic_stage_seconds")
    poll = options.get("poll_interval")
    log_level = options.get("log_level")
    if not (decision_source is None or isinstance(decision_source, str)):
        return None, "decision_source is invalid"
    if not (config is None or isinstance(config, str)):
        return None, "config is invalid"
    if not isinstance(dry_run, bool) or not isinstance(synthetic, bool):
        return None, "dry_run/synthetic flags are invalid"
    if isinstance(stage, bool) or not isinstance(stage, (int, float)):
        return None, "synthetic_stage_seconds is invalid"
    if not (poll is None or (not isinstance(poll, bool) and isinstance(poll, (int, float)))):
        return None, "poll_interval is invalid"
    if not isinstance(log_level, str):
        return None, "log_level is invalid"
    return {"decision_source": decision_source, "config": config, "dry_run": dry_run,
            "synthetic_decisions": synthetic, "synthetic_stage_seconds": float(stage),
            "poll_interval": float(poll) if poll is not None else None,
            "log_level": log_level}, None


def _options_dict_from_args(args) -> dict:
    return {"decision_source": args.decision_source, "config": args.config,
            "dry_run": bool(args.dry_run),
            "synthetic_decisions": bool(args.synthetic_decisions),
            "synthetic_stage_seconds": float(args.synthetic_stage_seconds),
            "poll_interval": (float(args.poll_interval)
                              if args.poll_interval is not None else None),
            "log_level": str(args.log_level)}


def _args_from_options(state_root: Path, bot_id: str, options: dict) -> argparse.Namespace:
    return argparse.Namespace(state_root=str(state_root), bot_id=bot_id,
                              decision_source=options.get("decision_source"),
                              config=options.get("config"),
                              dry_run=bool(options.get("dry_run")),
                              synthetic_decisions=bool(options.get("synthetic_decisions")),
                              synthetic_stage_seconds=float(options.get("synthetic_stage_seconds")),
                              poll_interval=options.get("poll_interval"),
                              log_level=str(options.get("log_level")))


def intent_result(state_root: Path, bot_id: str, *, retries: int = 1,
                  delay: float = INTENT_RETRY_DELAY_S) -> dict:
    """Read the owner record once: run/stop, with four certain read results."""
    path = _intent_path(state_root, bot_id)
    attempts = max(1, int(retries))
    detail = None
    for attempt in range(attempts):
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return {"state": "missing", "intent": None, "detail": "missing",
                    "path": str(path), "options": None, "options_valid": False,
                    "options_error": "order is missing"}
        except OSError as exc:
            detail = str(exc)
        else:
            try:
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError) as exc:
                detail = f"invalid json: {exc}"
            else:
                if (isinstance(data, dict) and data.get("want") in ("run", "stop")
                        and isinstance(data.get("id"), str) and data.get("id")
                        and isinstance(data.get("ts_ms"), (int, float))):
                    if data["want"] == "run":
                        options, err = _validate_intent_options(data.get("options"))
                        if options is None:
                            return {"state": "run", "intent": data, "detail": err,
                                    "path": str(path), "options": None,
                                    "options_valid": False, "options_error": err}
                        return {"state": "run", "intent": data, "detail": None,
                                "path": str(path), "options": options,
                                "options_valid": True, "options_error": None}
                    return {"state": "stop", "intent": data, "detail": None,
                            "path": str(path), "options": None,
                            "options_valid": True, "options_error": None}
                detail = "invalid owner intent shape or value"
        if attempt + 1 < attempts:
            time.sleep(delay)
    return {"state": "unreadable", "intent": None, "detail": detail or "unreadable",
            "path": str(path), "options": None, "options_valid": False,
            "options_error": detail or "unreadable"}


def read_intent(state_root: Path, bot_id: str) -> dict | None:
    result = intent_result(state_root, bot_id)
    return result["intent"] if result["state"] in ("run", "stop") else None


def _intent_want(state_root: Path, bot_id: str) -> str | None:
    result = intent_result(state_root, bot_id)
    return result["state"] if result["state"] in ("run", "stop") else None


def intent_info(state_root: Path, bot_id: str) -> dict:
    result = intent_result(state_root, bot_id)
    data = result["intent"] or {}
    state = result["state"]
    order_issue = None
    if state == "missing":
        order_issue = "missing"
    elif state == "run" and not result.get("options_valid"):
        order_issue = "run without valid launch options"
    return {"present": state != "missing", "state": state,
            "want": data.get("want"), "id": data.get("id"),
            "ts_ms": data.get("ts_ms"),
            "options_valid": bool(result.get("options_valid")),
            "options_error": result.get("options_error"),
            "order_issue": order_issue,
            "unreadable": state == "unreadable",
            "detail": result["detail"]}


def _atomic_json_retry(path: Path, payload: dict, *, attempts: int = 3,
                       delay: float = 0.1) -> None:
    last = None
    for attempt in range(max(1, attempts)):
        try:
            _atomic_json(path, payload)
            return
        except OSError as exc:
            last = exc
            if attempt + 1 < attempts:
                time.sleep(delay * (attempt + 1))
    if last is not None:
        raise last


def _write_intent(state_root: Path, bot_id: str, want: str, options: dict | None = None) -> str:
    if want not in ("run", "stop"):
        raise ValueError(f"invalid owner intent: {want!r}")
    record: dict = {"want": want, "id": uuid.uuid4().hex,
                    "ts_ms": int(time.time() * 1000)}
    if want == "run":
        valid, err = _validate_intent_options(options)
        if valid is None:
            raise ValueError(err or "invalid launch options")
        record["options"] = valid
    _atomic_json_retry(_intent_path(state_root, bot_id), record)
    return record["id"]


def _operation_lock_path(state_root: Path, bot_id: str) -> Path:
    return _supervisor_dir(state_root, bot_id) / "operation.lock"


def _started_marker_path(state_root: Path, bot_id: str) -> Path:
    return _supervisor_dir(state_root, bot_id) / "started.marker"


def _acquire_operation_lock(state_root: Path, bot_id: str, timeout: float):
    path = _operation_lock_path(state_root, bot_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = FileLock(path)
    deadline = time.time() + timeout
    while True:
        if lock.acquire():
            return lock
        if time.time() >= deadline:
            return None
        time.sleep(0.05)


def _probe_supervisor_lock(state_root: Path, bot_id: str) -> str:
    """Lock-only liveness probe: held, free, or error (cannot verify)."""
    path = _lock_path(state_root, bot_id)
    if not path.exists():
        return "free"
    try:
        return "held" if _is_locked(path) else "free"
    except Exception:
        return "error"


def _supervisor_liveness(state_root: Path, bot_id: str) -> dict:
    """Three-valued liveness by the supervisor lock only."""
    probe = _probe_supervisor_lock(state_root, bot_id)
    if probe == "error":
        return {"state": "unknown", "alive": False, "locked": None, "pid": None,
                "detail": "cannot verify: supervisor lock probe failed"}
    if probe == "free":
        return {"state": "dead", "alive": False, "locked": False, "pid": None,
                "detail": "dead: supervisor lock is free"}
    pid = None
    try:
        pid = int((_supervisor_dir(state_root, bot_id) / "supervisor.pid").read_text(
            encoding="utf-8").strip())
    except (OSError, ValueError):
        pass
    return {"state": "alive", "alive": True, "locked": True, "pid": pid,
            "detail": "alive: supervisor lock is held"}

def _write_control(state_root: Path, bot_id: str, accounts, command: str) -> list[str]:
    written = []
    for account in accounts:
        control = _account_dir(state_root, bot_id, account) / "control"
        control.mkdir(parents=True, exist_ok=True)
        path = control / f"{command}.request"
        path.write_text(
            json.dumps({"command": command, "id": uuid.uuid4().hex, "ts_ms": int(time.time() * 1000)}),
            encoding="utf-8",
        )
        written.append(str(path))
    return written


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        import psutil

        proc = psutil.Process(int(pid))
        return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
    except Exception:
        return False


def _identify_worker(state_root: Path, bot_id: str, account: str, *, cleanup: bool = True):
    """("ours", process) only when the lock, pid, start time and command all agree.

    Otherwise ("stale", why) with the record removed, ("unverified", why) when the
    lock is held by someone who cannot be proved to be our worker, or ("none", "").
    """
    root = _account_dir(state_root, bot_id, account)
    record_path = root / "worker.pid"
    held = _is_locked(root / "worker.lock") if (root / "worker.lock").exists() else False
    record = _read_json(record_path)
    if record is None:
        return ("unverified", "lock held without a process record") if held else ("none", "")

    def stale(why: str):
        if cleanup:
            record_path.unlink(missing_ok=True)
        return ("unverified" if held else "stale"), why

    def blocked(why: str):
        return "blocked", why

    if not held:
        return stale("its lock is free")
    try:
        import psutil
    except Exception as exc:
        return blocked(f"cannot read process table ({exc})")
    try:
        pid = int(record["pid"])
    except (KeyError, TypeError, ValueError):
        return stale("its process record is malformed")
    try:
        process = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return stale("its process is gone")
    except psutil.AccessDenied:
        return blocked("cannot read worker process (access denied)")
    except Exception as exc:
        return blocked(f"cannot read worker process ({exc})")
    try:
        born = process.create_time()
        command = process.cmdline()
    except psutil.NoSuchProcess:
        return stale("its process is gone")
    except psutil.AccessDenied:
        return blocked("cannot read worker process (access denied)")
    except Exception as exc:
        return blocked(f"cannot read worker process ({exc})")
    try:
        recorded_born = float(record.get("create_time") or 0.0)
    except (TypeError, ValueError):
        return stale("its process record is malformed")
    if abs(born - recorded_born) > 1.0:
        return stale("the pid now belongs to a newer process")

    def option(name: str) -> str | None:
        return command[command.index(name) + 1] if name in command[:-1] else None

    try:
        ours = (
            any(Path(part).name == "run_model_paper.py" for part in command)
            and option("--account") == account
            and option("--bot-id") == bot_id
            and Path(option("--state-root") or ".").resolve() == Path(state_root).resolve()
        )
    except (OSError, ValueError):
        ours = False
    if not ours:
        return stale("its command line is not this worker")
    return "ours", process


def _clear_worker(state_root: Path, bot_id: str, account: str) -> tuple[bool, str]:
    """Stop a worker this supervisor did not start; kill only what is verified."""
    kind, detail = _identify_worker(state_root, bot_id, account)
    if kind == "none":
        return True, ""
    if kind == "stale":
        return True, f"account {account}: stale process record removed ({detail}); nothing killed"
    if kind == "unverified":
        return False, f"account {account}: not killed, {detail}"
    if kind == "blocked":
        return False, f"account {account}: blocked, not killed, {detail}"
    pid = detail.pid
    if not _kill_and_confirm(detail, []):
        return False, f"account {account}: orphan worker {pid} did not exit"
    (_account_dir(state_root, bot_id, account) / "worker.pid").unlink(missing_ok=True)
    return True, f"account {account}: orphan worker {pid} stopped"


# ── supervisor body ──────────────────────────────────────────────────────────


def _children(pid: int) -> list:
    """Processes under a worker: the venv launcher runs Python as its child."""
    try:
        import psutil

        return psutil.Process(pid).children(recursive=True)
    except Exception:
        return []


def _kill_and_confirm(proc, children: list) -> bool:
    """Kill a worker and its children; True only once all have exited."""
    for target in (proc, *children):
        try:
            target.kill()
        except Exception:
            pass
    try:
        proc.wait(timeout=KILL_WAIT_S)
    except Exception:  # subprocess or psutil timeout
        return False
    if not children:
        return True
    import psutil

    return not psutil.wait_procs(children, timeout=KILL_WAIT_S)[1]


class AccountChild:
    def __init__(self, account: str, state_root: Path, bot_id: str,
                 worker_args: list[str], log_path: Path) -> None:
        self.account = account
        self.state_root = state_root
        self.bot_id = bot_id
        self.worker_args = worker_args
        self.log_path = log_path
        self.proc: subprocess.Popen | None = None
        self.pid: int | None = None
        self.status = "starting"
        self.spawn_time = 0.0
        self.restart_due = 0.0
        self.backoff_index = 0
        self.restarts = 0
        self.last_exit_code: int | None = None
        self.last_exit_reason: str | None = None
        self.stable_since: float | None = None
        self.stopping = False
        self.heartbeat: float | None = None
        self.hung_reason: str | None = None
        self.hung_children: list = []

    def command(self) -> list[str]:
        return [
            _venv_python(), "-B", str(ROOT / "scripts" / "run_model_paper.py"),
            "--account", self.account,
            "--bot-id", self.bot_id,
            "--state-root", str(self.state_root),
            "--log-file", str(self.log_path),
            *self.worker_args,
        ]

    def _clear_orphan(self) -> bool:
        cleared, message = _clear_worker(self.state_root, self.bot_id, self.account)
        if message:
            logging.getLogger("model_paper_supervisor").warning("%s %s", DISPLAY_NAME, message)
        return cleared

    def spawn(self, now: float) -> None:
        if not self._clear_orphan():
            delay = BACKOFF_SEQUENCE[min(self.backoff_index, len(BACKOFF_SEQUENCE) - 1)]
            self.backoff_index = min(self.backoff_index + 1, len(BACKOFF_SEQUENCE) - 1)
            self.restart_due = now + delay
            self.status = "blocked"
            self.last_exit_reason = "lock_held_by_unverified_process"
            return
        _rotate_log(self.log_path)
        cmd = self.command()
        errors = self.log_path.with_name("worker.err")
        errors.parent.mkdir(parents=True, exist_ok=True)
        _rotate_log(errors)
        with open(errors, "a", encoding="utf-8") as err:
            self.proc = subprocess.Popen(
                cmd,
                cwd=str(ROOT),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=err,
                env=_sanitized_env(),
            )
        self.pid = int(self.proc.pid)
        self.spawn_time = now
        self.status = "running"
        self.restart_due = 0.0
        self.stable_since = None
        self.heartbeat = None
        self.hung_reason = None
        self.hung_children = []

    def _heartbeat_age(self, now: float) -> float:
        state = _read_json(_account_dir(self.state_root, self.bot_id, self.account) / "state.json")
        beat = (state or {}).get("last_heartbeat_ts")
        if isinstance(beat, (int, float)) and beat / 1000.0 >= self.spawn_time:
            self.heartbeat = beat / 1000.0
        since = self.heartbeat or self.spawn_time + STARTUP_GRACE_S
        return now - since

    def _stop_hung(self, now: float) -> None:
        if not _kill_and_confirm(self.proc, self.hung_children):
            self.status = "hung"
            return
        self.on_exit(now, self.hung_reason)

    def on_exit(self, now: float, reason: str) -> None:
        self.last_exit_reason = reason
        self.last_exit_code = self.proc.returncode if self.proc is not None else None
        self.proc = None
        self.pid = None
        self.hung_reason = None
        if self.stopping:
            self.status = "stopped"
            return
        delay = BACKOFF_SEQUENCE[min(self.backoff_index, len(BACKOFF_SEQUENCE) - 1)]
        self.backoff_index = min(self.backoff_index + 1, len(BACKOFF_SEQUENCE) - 1)
        self.restart_due = now + delay
        self.restarts += 1
        self.status = "restarting"
        logging.getLogger("model_paper_supervisor").warning(
            "%s account %s exited: %s; restart in %.0f s", DISPLAY_NAME, self.account, reason, delay)

    def tick(self, now: float, stop_requested: bool, allow_spawn: bool = True) -> None:
        if self.stopping:
            if self.proc is not None and self.proc.poll() is not None:
                self.on_exit(now, "stopped")
            return
        if self.proc is None:
            if stop_requested:
                self.status = "stopped"
                return
            if not allow_spawn:
                return
            if self.restart_due and now < self.restart_due:
                if self.status != "blocked":
                    self.status = "restarting"
                return
            self.spawn(now)
            return
        if self.hung_reason:
            self._stop_hung(now)
            return
        rc = self.proc.poll()
        if rc is not None:
            if stop_requested:
                self.last_exit_code = rc
                self.last_exit_reason = "stopped"
                self.proc = None
                self.pid = None
                self.status = "stopped"
            else:
                self.on_exit(now, f"crashed_exit_{rc}")
            return
        age = self._heartbeat_age(now)
        if age > HEARTBEAT_STALE_S and not stop_requested:
            self.hung_reason = f"hung_no_heartbeat_{int(age)}s"
            self.hung_children = _children(self.pid)
            logging.getLogger("model_paper_supervisor").warning(
                "%s account %s %s; killing pid %s", DISPLAY_NAME, self.account,
                self.hung_reason, self.pid)
            self._stop_hung(now)
            return
        # Backoff resets only after a stable run with fresh heartbeats.
        if self.heartbeat is None or age > FRESH_HEARTBEAT_S:
            self.stable_since = None
        elif self.stable_since is None:
            self.stable_since = now
        elif now - self.stable_since >= STABLE_RESET_S:
            self.backoff_index = 0
        self.status = "running"

    def status_dict(self) -> dict:
        return {
            "account": self.account,
            "status": self.status,
            "pid": self.pid,
            "restarts": self.restarts,
            "backoff_index": self.backoff_index,
            "restart_due_at": self.restart_due or None,
            "last_exit_code": self.last_exit_code,
            "last_exit_reason": self.last_exit_reason,
            "log": str(self.log_path),
        }


def _worker_common_args(args) -> list[str]:
    out: list[str] = []
    if args.decision_source:
        out += ["--decision-source", str(args.decision_source)]
    if args.config:
        out += ["--config", str(args.config)]
    if args.poll_interval is not None:
        out += ["--poll-interval", str(args.poll_interval)]
    if args.dry_run:
        out.append("--dry-run")
    if args.synthetic_decisions:
        out.append("--synthetic-decisions")
        out += ["--synthetic-stage-seconds", str(args.synthetic_stage_seconds)]
    out += ["--log-level", str(args.log_level)]
    return out


def _run_supervisor(args) -> int:
    state_root = Path(args.state_root)
    bot_id = args.bot_id
    sup_dir = _supervisor_dir(state_root, bot_id)
    sup_dir.mkdir(parents=True, exist_ok=True)
    lock = FileLock(_lock_path(state_root, bot_id))
    lock_deadline = time.time() + SUPERVISOR_LOCK_RETRY_S
    while not lock.acquire():
        if time.time() >= lock_deadline:
            print(f"{DISPLAY_NAME}: another supervisor is already running for {bot_id}",
                  file=sys.stderr)
            return 4
        time.sleep(0.05)
    _set_low_priority()
    logger = logging.getLogger("model_paper_supervisor")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    _rotate_log(sup_dir / "supervisor.log")
    handler = RotatingFileHandler(
        sup_dir / "supervisor.log", maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    (sup_dir / "supervisor.pid").write_text(str(os.getpid()), encoding="utf-8")

    worker_args = _worker_common_args(args)
    workers = {
        account: AccountChild(
            account,
            state_root,
            bot_id,
            worker_args,
            _account_dir(state_root, bot_id, account) / "worker.log",
        )
        for account in ACCOUNT_IDS
    }
    stop_path = _stop_file(state_root, bot_id)
    for account in ACCOUNT_IDS:
        # A stop left over from a previous run must not stop this one.
        (_account_dir(state_root, bot_id, account) / "control" / "stop.request").unlink(missing_ok=True)
    running = True
    stop_seen_at: float | None = None
    logger.info("%s supervisor starting bot_id=%s state_root=%s dry_run=%s",
                DISPLAY_NAME, bot_id, state_root, bool(args.dry_run))

    def _handle_signal(signum, frame):
        nonlocal running
        running = False

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_signal)
        except Exception:
            pass

    try:
        startup_intent = intent_result(state_root, bot_id, retries=INTENT_RETRIES)
        startup_ok = (startup_intent["state"] == "stop" or
                      (startup_intent["state"] == "run" and startup_intent.get("options_valid")))
        if not startup_ok:
            why = startup_intent["detail"] or startup_intent.get("options_error") or "not run"
            logger.error("%s cannot verify owner order/options (%s); not starting workers",
                         DISPLAY_NAME, why)
            print(f"{DISPLAY_NAME}: cannot verify owner order/options ({why}); "
                  "not starting workers", file=sys.stderr)
            return 1
        while True:
            now = time.time()
            result = intent_result(state_root, bot_id, retries=2)
            run_ok = result["state"] == "run" and bool(result.get("options_valid"))
            allow_spawn = run_ok
            if run_ok:
                stop_requested = not running
            elif result["state"] == "stop":
                stop_requested = True
            else:
                # Missing/unreadable/invalid options keeps a running supervisor
                # unchanged, but never starts new workers; an explicit legacy stop
                # request still stops it.
                stop_requested = stop_path.is_file() or not running
            if stop_seen_at is not None:
                # Once shutdown has begun it always finishes; a later start waits.
                stop_requested = True
                allow_spawn = False
            if stop_requested and stop_seen_at is None:
                stop_seen_at = now
                for account, child in workers.items():
                    child.stopping = True
                    try:
                        _write_control(state_root, bot_id, [account], "stop")
                    except Exception:
                        pass
                logger.info("%s stop requested for %s", DISPLAY_NAME, bot_id)
            for child in workers.values():
                child.tick(now, stop_requested, allow_spawn=allow_spawn)
            payload = {
                "display_name": DISPLAY_NAME,
                "bot_id": bot_id,
                "simulated": True,
                "approved_for_trading": False,
                "state_root": str(state_root),
                "dry_run": bool(args.dry_run),
                "pid": os.getpid(),
                "heartbeat_ts": int(now * 1000),
                "stopping": bool(stop_requested),
                "accounts": {a: c.status_dict() for a, c in workers.items()},
            }
            try:
                _atomic_json(_supervisor_state_path(state_root, bot_id), payload)
            except Exception:
                pass
            if stop_requested:
                all_done = all(c.proc is None for c in workers.values())
                if all_done or (stop_seen_at is not None and now - stop_seen_at > STOP_TIMEOUT_S):
                    for child in workers.values():
                        if child.proc is not None and child.proc.poll() is None:
                            # Our own handle, still running: its pid cannot be reused.
                            _kill_and_confirm(child.proc, _children(child.proc.pid))
                    break
            time.sleep(POLL_S)
        payload = {
            "display_name": DISPLAY_NAME,
            "bot_id": bot_id,
            "simulated": True,
            "approved_for_trading": False,
            "state_root": str(state_root),
            "dry_run": bool(args.dry_run),
            "pid": None,
            "heartbeat_ts": int(time.time() * 1000),
            "stopping": False,
            "stopped": True,
            "accounts": {a: c.status_dict() for a, c in workers.items()},
        }
        _atomic_json(_supervisor_state_path(state_root, bot_id), payload)
        logger.info("%s supervisor stopped", DISPLAY_NAME)
        try:
            stop_path.unlink(missing_ok=True)
        except OSError:
            pass
        return 0
    finally:
        lock.release()
        try:
            (sup_dir / "supervisor.pid").unlink(missing_ok=True)
        except OSError:
            pass


# ── CLI commands ─────────────────────────────────────────────────────────────


def _account_list(value: str | None) -> list[str]:
    if not value or value == "all":
        return list(ACCOUNT_IDS)
    accounts = [a.strip().upper() for a in str(value).split(",") if a.strip()]
    for a in accounts:
        if a not in ACCOUNT_IDS:
            raise ValueError(f"unknown account: {a}")
    return accounts


def _read_account_state(state_root: Path, bot_id: str, account: str) -> dict | None:
    return _read_json(_account_dir(state_root, bot_id, account) / "state.json")


def _current_supervisor_state(state_root: Path, bot_id: str) -> dict | None:
    """Supervisor state only when written by the current live lock holder."""
    saved = _read_json(_supervisor_state_path(state_root, bot_id))
    if not isinstance(saved, dict) or saved.get("stopped"):
        return None
    saved_pid = saved.get("pid")
    if not saved_pid:
        return None
    try:
        if not _pid_alive(int(saved_pid)):
            return None
    except (TypeError, ValueError):
        return None
    live = _supervisor_liveness(state_root, bot_id)
    if live.get("state") != "alive":
        return None
    live_pid = live.get("pid")
    if live_pid is not None and int(saved_pid) != int(live_pid):
        return None
    return saved


def _worker_start_ok(state_root: Path, bot_id: str, account: str) -> tuple[bool, str]:
    """True only when the CURRENT supervisor owns a live worker with a new heartbeat."""
    saved = _current_supervisor_state(state_root, bot_id)
    if not isinstance(saved, dict):
        return False, "supervisor state is not from the current supervisor"
    accounts = saved.get("accounts")
    acc = accounts.get(account) if isinstance(accounts, dict) else None
    if not isinstance(acc, dict) or acc.get("status") != "running" or not acc.get("pid"):
        status = acc.get("status") if isinstance(acc, dict) else "missing"
        return False, f"supervisor status {status}"
    kind, detail = _identify_worker(state_root, bot_id, account, cleanup=False)
    if kind != "ours":
        return False, f"worker {kind}"
    try:
        owned = int(detail.pid) == int(acc["pid"])
        if not owned:
            parent = detail.parent()
            owned = bool(parent and parent.pid == int(acc["pid"])
                         and parent.cmdline()[1:] == detail.cmdline()[1:])
        if not owned:
            return False, "worker pid does not match supervisor state"
        record = _read_json(_account_dir(state_root, bot_id, account) / "worker.pid")
        record = record if isinstance(record, dict) else {}
        born = float(record.get("create_time") or detail.create_time())
    except (TypeError, ValueError, OSError, KeyError):
        return False, "worker start time unreadable"
    state = _read_account_state(state_root, bot_id, account)
    beat = (state or {}).get("last_heartbeat_ts") if isinstance(state, dict) else None
    if not isinstance(beat, (int, float)) or beat <= int(born * 1000):
        return False, "heartbeat is not newer than worker start"
    return True, ""


def cmd_start(args, *, _operation_lock_held: bool = False,
              write_intent: bool = True, abort_check=None,
              _intent_snapshot: dict | None = None) -> int:
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id
    dry_run = bool(args.dry_run)
    if args.synthetic_decisions and (not dry_run or args.decision_source or args.config):
        print(f"{DISPLAY_NAME}: --synthetic-decisions needs --dry-run and no "
              "--decision-source or --config", file=sys.stderr)
        return 2
    if dry_run:
        default_resolved = DEFAULT_STATE_ROOT.resolve()
        if not args.state_root:
            state_root = Path(tempfile.mkdtemp(prefix="model_paper_dry_"))
        else:
            try:
                if state_root.resolve() == default_resolved or default_resolved in state_root.resolve().parents:
                    print(
                        f"{DISPLAY_NAME}: dry-run refuses the production paper state root; "
                        "pass a scratch --state-root",
                        file=sys.stderr,
                    )
                    return 2
            except OSError:
                pass
    if write_intent:
        try:
            _write_intent(state_root, bot_id, "run", _options_dict_from_args(args))
        except Exception as exc:
            print(f"{DISPLAY_NAME}: cannot record the start order and launch options ({exc}); "
                  "nothing launched", file=sys.stderr)
            return 1
    op_lock = None
    if not _operation_lock_held:
        op_lock = _acquire_operation_lock(state_root, bot_id, OP_LOCK_TIMEOUT_S)
        if op_lock is None:
            print(f"{DISPLAY_NAME}: another start, stop or reset-account is in progress",
                  file=sys.stderr)
            return 1
    try:
        return _cmd_start_under_lock(args, state_root, bot_id, dry_run,
                                     write_intent, abort_check,
                                     _intent_snapshot=_intent_snapshot)
    finally:
        if op_lock is not None:
            op_lock.release()


def _cmd_start_under_lock(args, state_root: Path, bot_id: str, dry_run: bool,
                          owner_start: bool, abort_check=None,
                          _intent_snapshot: dict | None = None) -> int:
    start_intent = (_intent_snapshot if _intent_snapshot is not None
                    else intent_result(state_root, bot_id, retries=INTENT_RETRIES))
    if start_intent["state"] == "stop":
        print(f"{DISPLAY_NAME}: start cancelled by a newer stop; nothing launched",
              file=sys.stderr)
        return 1
    if start_intent["state"] == "run" and not start_intent.get("options_valid"):
        print(f"{DISPLAY_NAME}: cannot start: run order has no valid launch options "
              f"({start_intent.get('options_error')}); nothing launched. "
              "Run start or keep_marea_alive.py adopt-defaults.", file=sys.stderr)
        return 1
    if start_intent["state"] != "run":
        print(f"{DISPLAY_NAME}: cannot start: owner order is {start_intent['state']} "
              f"({start_intent['detail'] or 'missing'}); nothing launched. "
              "Run keep_marea_alive.py adopt-defaults or start.", file=sys.stderr)
        return 1
    if abort_check is not None:
        try:
            if abort_check():
                print(f"{DISPLAY_NAME}: start cancelled by watchdog stop request",
                      file=sys.stderr)
                return 97
        except Exception:
            pass
    if _is_locked(_lock_path(state_root, bot_id)):
        saved = _read_json(_supervisor_state_path(state_root, bot_id)) or {}
        if saved.get("stopping"):
            wait_deadline = time.time() + STOP_TIMEOUT_S + 5.0
            while time.time() < wait_deadline and _is_locked(_lock_path(state_root, bot_id)):
                if abort_check is not None:
                    try:
                        if abort_check():
                            print(f"{DISPLAY_NAME}: start wait aborted by watchdog stop request",
                                  file=sys.stderr)
                            return 97
                    except Exception:
                        pass
                time.sleep(0.2)
        if _is_locked(_lock_path(state_root, bot_id)):
            if saved.get("stopping"):
                print(f"{DISPLAY_NAME}: supervisor is still stopping; nothing launched",
                      file=sys.stderr)
                return 1
            print(f"{DISPLAY_NAME}: supervisor already running (bot_id={bot_id})")
            return 0
    args = _args_from_options(state_root, bot_id, start_intent["options"])
    dry_run = bool(args.dry_run)
    current_check = intent_result(state_root, bot_id, retries=2)
    if current_check["state"] == "stop":
        print(f"{DISPLAY_NAME}: start cancelled by a newer stop; nothing launched",
              file=sys.stderr)
        return 1
    if current_check["state"] != "run" or not current_check.get("options_valid"):
        why = current_check.get("detail") or current_check.get("options_error") or current_check["state"]
        print(f"{DISPLAY_NAME}: cannot start: owner order changed ({why}); nothing launched. "
              "Run keep_marea_alive.py adopt-defaults or start.", file=sys.stderr)
        return 1
    if current_check["intent"].get("id") != start_intent["intent"].get("id"):
        print(f"{DISPLAY_NAME}: start cancelled: owner order changed; nothing launched",
              file=sys.stderr)
        return 1
    sup_dir = _supervisor_dir(state_root, bot_id)
    sup_dir.mkdir(parents=True, exist_ok=True)
    try:
        _stop_file(state_root, bot_id).unlink(missing_ok=True)
    except OSError:
        pass
    cmd = [
        sys.executable, "-B", str(ROOT / "scripts" / "model_paper_supervisor.py"),
        "_supervise",
        "--bot-id", bot_id,
        "--state-root", str(state_root),
        "--synthetic-stage-seconds", str(args.synthetic_stage_seconds),
        "--log-level", str(args.log_level),
    ]
    if args.decision_source:
        cmd += ["--decision-source", str(args.decision_source)]
    if args.config:
        cmd += ["--config", str(args.config)]
    if args.poll_interval is not None:
        cmd += ["--poll-interval", str(args.poll_interval)]
    if dry_run:
        cmd.append("--dry-run")
    if args.synthetic_decisions:
        cmd.append("--synthetic-decisions")
    log_path = sup_dir / "supervisor_boot.log"
    pid = _spawn_detached(cmd, log_path, ROOT)

    started_ms = int(time.time() * 1000)
    deadline = time.time() + START_TIMEOUT_S
    silent: list[str] = list(ACCOUNT_IDS)
    silent_reasons: dict[str, str] = {}
    cancelled = False
    while time.time() < deadline:
        silent = []
        silent_reasons = {}
        for account in ACCOUNT_IDS:
            ok, why = _worker_start_ok(state_root, bot_id, account)
            if not ok:
                silent.append(account)
                silent_reasons[account] = why
        if not silent:
            break
        if abort_check is not None:
            try:
                if abort_check():
                    print(f"{DISPLAY_NAME}: start wait aborted by watchdog stop request",
                          file=sys.stderr)
                    return 97
            except Exception:
                pass
        current_intent = intent_result(state_root, bot_id, retries=2)
        if current_intent["state"] == "stop":
            cancelled = True
            break
        saved_now = _current_supervisor_state(state_root, bot_id)
        accounts_now = saved_now.get("accounts") if isinstance(saved_now, dict) else None
        if isinstance(accounts_now, dict) and any(
                isinstance(v, dict) and v.get("status") == "blocked"
                for v in accounts_now.values()):
            break
        # A dead launcher pid does not mean failure: the supervisor may still be
        # starting (and a newer stop intent ends the wait promptly).
        if not _pid_alive(pid) and not _is_locked(_lock_path(state_root, bot_id)) \
                and current_intent["state"] == "stop":
            cancelled = True
            break
        time.sleep(0.2)
    if silent:
        final_intent = intent_result(state_root, bot_id, retries=2)
        if cancelled or final_intent["state"] == "stop":
            print(f"{DISPLAY_NAME}: start cancelled by a newer stop; nothing launched",
                  file=sys.stderr)
            return 1
        saved_now = _current_supervisor_state(state_root, bot_id)
        accounts_now = saved_now.get("accounts") if isinstance(saved_now, dict) else None
        partial = isinstance(accounts_now, dict) and bool(accounts_now)
        for account in silent:
            state = _read_account_state(state_root, bot_id, account)
            beat = (state or {}).get("last_heartbeat_ts") if isinstance(state, dict) else None
            if isinstance(beat, (int, float)) and beat >= started_ms:
                partial = True
            acc = accounts_now.get(account) if isinstance(accounts_now, dict) else None
            if isinstance(acc, dict) and acc.get("status") == "blocked":
                partial = True
        detail = "; ".join(f"{a}: {silent_reasons.get(a, 'no heartbeat')}" for a in silent)
        if partial:
            print(f"{DISPLAY_NAME}: did not start cleanly (partial: {detail}). See {sup_dir} "
                  "and the account logs; run stop to end the supervisor.", file=sys.stderr)
            return 2
        print(f"{DISPLAY_NAME}: did not start ({detail}). See {sup_dir} and the account logs; "
              "run stop to end the supervisor.", file=sys.stderr)
        return 1
    try:
        _atomic_json(_started_marker_path(state_root, bot_id), {"ts_ms": started_ms})
    except OSError:
        pass
    print(
        f"{DISPLAY_NAME}: started, both accounts report a heartbeat (supervisor pid={pid} "
        f"bot_id={bot_id} dry_run={dry_run} state_root={state_root})"
    )
    return 0


def cmd_stop(args) -> int:
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id
    recorded = True
    stop_id = None
    write_error = None
    try:
        stop_id = _write_intent(state_root, bot_id, "stop")
    except Exception as exc:
        recorded = False
        write_error = str(exc)
        print(f"{DISPLAY_NAME}: WARNING: stop order was not recorded ({exc}); "
              "the watchdog, if running, could start MAREA again. Sending the legacy stop request.",
              file=sys.stderr)
    stop_path = _stop_file(state_root, bot_id)
    if not recorded:
        try:
            stop_path.parent.mkdir(parents=True, exist_ok=True)
            stop_path.write_text(json.dumps({"ts_ms": int(time.time() * 1000)}), encoding="utf-8")
        except OSError as exc:
            print(f"{DISPLAY_NAME}: could not write the legacy stop request either: {exc}",
                  file=sys.stderr)
    op_lock = _acquire_operation_lock(state_root, bot_id, OP_LOCK_TIMEOUT_S)
    if op_lock is None:
        suffix = "stop intent recorded" if recorded else "stop order was not recorded"
        print(f"{DISPLAY_NAME}: another start, stop or reset-account is in progress; {suffix}",
              file=sys.stderr)
        return 1
    try:
        if recorded:
            current = intent_result(state_root, bot_id, retries=2)
            if (current["state"] == "run"
                    and current["intent"].get("id") != stop_id):
                print(f"{DISPLAY_NAME}: stop superseded by a newer start")
                return 0
        try:
            stop_path.parent.mkdir(parents=True, exist_ok=True)
            stop_path.write_text(json.dumps({"ts_ms": int(time.time() * 1000)}), encoding="utf-8")
        except OSError as exc:
            print(f"{DISPLAY_NAME}: could not write legacy stop request: {exc}", file=sys.stderr)
        locked = _is_locked(_lock_path(state_root, bot_id))
        if locked:
            deadline = time.time() + STOP_TIMEOUT_S + 5.0
            while time.time() < deadline and _is_locked(_lock_path(state_root, bot_id)):
                if recorded:
                    current = intent_result(state_root, bot_id, retries=2)
                    if (current["state"] == "run"
                            and current["intent"].get("id") != stop_id):
                        try:
                            stop_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                        print(f"{DISPLAY_NAME}: stop superseded by a newer start")
                        return 0
                time.sleep(0.25)
        if _is_locked(_lock_path(state_root, bot_id)):
            if recorded:
                current = intent_result(state_root, bot_id, retries=2)
                if current["state"] == "unreadable":
                    print(f"{DISPLAY_NAME}: supervisor did not stop within timeout; owner intent "
                          "remains unreadable so no newer start could be confirmed",
                          file=sys.stderr)
                else:
                    print(f"{DISPLAY_NAME}: supervisor did not stop within timeout",
                          file=sys.stderr)
            else:
                print(f"{DISPLAY_NAME}: supervisor did not stop within timeout; "
                      "stop order was not recorded", file=sys.stderr)
            return 1
        left = False
        for account in ACCOUNT_IDS:
            cleared, message = _clear_worker(state_root, bot_id, account)
            left = left or not cleared
            if message:
                print(f"{DISPLAY_NAME}: {message}")
        try:
            stop_path.unlink(missing_ok=True)
        except OSError:
            pass
        if not recorded:
            print(f"{DISPLAY_NAME}: stop order was not recorded ({write_error}); "
                  "the legacy stop request was sent, but the watchdog, if running, "
                  "could start MAREA again.", file=sys.stderr)
            return 1
        if left:
            print(f"{DISPLAY_NAME}: stop failed, a worker was left alone", file=sys.stderr)
            return 1
        print(f"{DISPLAY_NAME}: stopped supervisor for {bot_id} (simulated positions kept)")
        return 0
    finally:
        op_lock.release()


def cmd_status(args) -> int:
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id
    saved_sup = _read_json(_supervisor_state_path(state_root, bot_id))
    sup = saved_sup if isinstance(saved_sup, dict) else {}
    liveness = _supervisor_liveness(state_root, bot_id)
    live_state = liveness.get("state") or (
        "alive" if liveness.get("alive") else "dead")
    locked = live_state == "alive"
    intent = intent_info(state_root, bot_id)
    try:
        from scripts import keep_marea_alive as watchdog_mod

        wd_info = watchdog_mod.watchdog_liveness(state_root, bot_id)
        falls = watchdog_mod.count_falls(state_root, bot_id)
    except Exception:
        wd_info = {"running": False, "pid": None, "detail": "unavailable"}
        falls = 0
    accounts = {}
    real_workers = {}
    saved_accounts = sup.get("accounts")
    if not isinstance(saved_accounts, dict):
        saved_accounts = {}
    for account in ACCOUNT_IDS:
        state = _read_account_state(state_root, bot_id, account)
        if not isinstance(state, dict):
            state = {}
        sup_acc = saved_accounts.get(account)
        if not isinstance(sup_acc, dict):
            sup_acc = {}
        mismatch = state.get("config_mismatch")
        kind, detail = _identify_worker(state_root, bot_id, account, cleanup=False)
        if kind == "ours":
            real_worker = {"status": "running", "pid": int(detail.pid), "identity": kind}
        elif kind in ("unverified", "blocked"):
            record = _read_json(_account_dir(state_root, bot_id, account) / "worker.pid")
            if not isinstance(record, dict):
                record = {}
            real_worker = {"status": kind, "pid": record.get("pid"), "identity": kind}
        else:
            real_worker = {"status": "dead", "pid": None, "identity": kind}
        real_workers[account] = real_worker
        accounts[account] = {
            "supervisor": sup_acc,
            "state_status": "paused" if mismatch else state.get("status"),
            "equity": state.get("equity"),
            "position_qty": state.get("position_qty"),
            "last_heartbeat_ts": state.get("last_heartbeat_ts"),
            "pause_reason": f"config_mismatch: {mismatch}" if mismatch else state.get("pause_reason"),
            "end_reason": state.get("end_reason"),
            "worker": real_worker,
            "simulated": True,
        }
    payload = {
        "display_name": DISPLAY_NAME,
        "bot_id": bot_id,
        "simulated": True,
        "approved_for_trading": False,
        "supervisor_running": locked,
        "supervisor_state": live_state,
        "supervisor_detail": liveness.get("detail"),
        "supervisor": sup,
        "accounts": accounts,
        "dry_run": bool(sup.get("dry_run")),
        "state_root": str(state_root),
        "intent": intent,
        "watchdog_running": bool(wd_info.get("running")),
        "watchdog": wd_info,
        "falls": int(falls),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        if live_state == "alive":
            print(f"{DISPLAY_NAME} (bot_id={bot_id}) supervisor_running={locked} dry_run={payload['dry_run']}")
        elif live_state == "unknown":
            print(
                f"{DISPLAY_NAME} (bot_id={bot_id}) supervisor_running=unknown "
                f"(cannot verify: {liveness.get('detail')}) dry_run={payload['dry_run']}"
            )
        else:
            print(
                f"{DISPLAY_NAME} (bot_id={bot_id}) supervisor_running=False "
                f"(supervisor is dead: {liveness.get('detail')}) dry_run={payload['dry_run']}"
            )
        for account, data in accounts.items():
            print(
                f"  account {account}: state={data['state_status']} equity={data['equity']} "
                f"position={data['position_qty']} pause={data['pause_reason']} end={data['end_reason']} "
                f"simulated=true"
            )
        for account in ACCOUNT_IDS:
            saved = saved_accounts.get(account)
            if not isinstance(saved, dict):
                saved = {}
            real = real_workers[account]
            print(
                f"  worker {account}: status={real['status']} pid={real['pid']} "
                f"restarts={saved.get('restarts')} last_exit={saved.get('last_exit_reason')}"
            )
        print(
            f"  intent: want={intent.get('want')} id={intent.get('id')} "
            f"state={intent.get('state')}"
        )
        if intent.get("order_issue") == "missing":
            print("  order: missing (run keep_marea_alive.py adopt-defaults or start)")
        elif intent.get("order_issue") == "run without valid launch options":
            print(f"  order: run without valid launch options ({intent.get('options_error')}); "
                  "not started (run start or keep_marea_alive.py adopt-defaults)")
        print(
            f"  watchdog: running={bool(wd_info.get('running'))} "
            f"pid={wd_info.get('pid')} falls={int(falls)}"
        )
    return 0


def _is_flat(state: dict) -> bool:
    return (abs(float(state.get("position_qty") or 0.0)) <= 1e-9
            and state.get("open_order") is None and state.get("status") != "closing")


def cmd_reset_account(args) -> int:
    """Start one account's test again; its old folder is kept under a dated name."""
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id
    op_lock = _acquire_operation_lock(state_root, bot_id, OP_LOCK_TIMEOUT_S)
    if op_lock is None:
        print(f"{DISPLAY_NAME}: another start, stop or reset-account is in progress",
              file=sys.stderr)
        return 1
    try:
        return _cmd_reset_account_under_lock(args)
    finally:
        op_lock.release()


def _cmd_reset_account_under_lock(args) -> int:
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id
    account = str(args.account).upper()

    def fail(text: str, code: int = 1) -> int:
        print(f"{DISPLAY_NAME}: reset-account {account}: {text}", file=sys.stderr)
        return code

    if account not in ACCOUNT_IDS:
        return fail("unknown account", 2)
    if not args.confirm:
        return fail("this starts the account's test again; add --confirm", 2)
    root = _account_dir(state_root, bot_id, account)
    lock = root / "worker.lock"

    def held() -> bool:
        return lock.exists() and _is_locked(lock)

    def read() -> dict:
        return _read_account_state(state_root, bot_id, account) or {}

    if not (root / "state.json").is_file():
        return fail(f"no saved state in {root}; nothing to reset")
    state = read()
    if not state:
        return fail("its state cannot be read; nothing moved")
    if held() and not state.get("config_mismatch"):
        # Paused first, so that nothing reopens, also after a restart of the worker.
        control = root / "control"
        _write_control(state_root, bot_id, [account], "pause")
        _write_control(state_root, bot_id, [account], "flatten")
        deadline = time.time() + RESET_CLOSE_TIMEOUT_S
        while True:
            state = read()
            if (not (control / "pause.request").exists() and not (control / "flatten.request").exists()
                    and state.get("status") in ("paused", "ended") and _is_flat(state)):
                break
            if time.time() > deadline:
                return fail(f"not closed after {RESET_CLOSE_TIMEOUT_S:.0f} s (status "
                            f"{state.get('status')}, position {state.get('position_qty')}); nothing "
                            "moved. The account may be left paused: run again or resume it.")
            time.sleep(0.2)
    elif not _is_flat(state):
        return fail("it has an open position or order and no worker able to close it; nothing moved")

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    archive = root.with_name(f"{account}_archive_{stamp}")
    deadline = time.time() + RESET_STOP_TIMEOUT_S
    while True:
        if held():
            _write_control(state_root, bot_id, [account], "stop")
            while held() and time.time() < deadline:
                time.sleep(0.2)
        if not held():
            if not _is_flat(read()):
                return fail("a position appeared while stopping; nothing moved")
            try:
                os.rename(root, archive)  # fails while any process holds a file in it
                break
            except OSError:
                pass
        if time.time() > deadline:
            return fail(f"its worker did not let go of {root}; nothing moved")
        time.sleep(0.2)
    moved_ms = int(time.time() * 1000)
    print(f"{DISPLAY_NAME}: account {account} archived to {archive}")
    if not _is_locked(_lock_path(state_root, bot_id)):
        print("The supervisor is not running; run start to begin the new test.")
        return 0
    print("Waiting for the supervisor to start it again...", flush=True)
    deadline = time.time() + RESET_RESTART_TIMEOUT_S
    while time.time() < deadline:
        state = read()
        if state.get("config_mismatch"):
            return fail(f"restarted but stopped: {state['config_mismatch']}")
        if (state.get("last_heartbeat_ts") or 0) >= moved_ms:
            print(f"{DISPLAY_NAME}: account {account} started clean with "
                  f"{state.get('initial_capital'):g} USDT at {state.get('leverage')}x")
            return 0
        time.sleep(0.5)
    return fail("archived, but the new worker sent no heartbeat; see status")


def cmd_control(args, command: str) -> int:
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id
    try:
        accounts = _account_list(args.account)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    written = _write_control(state_root, bot_id, accounts, command)
    print(
        f"{DISPLAY_NAME}: {command} requested for account(s) {','.join(accounts)} "
        f"(simulated; {len(written)} control file(s))"
    )
    if command == "flatten":
        print("A running account reopens at the next decision; pause it first to stay flat.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=f"{DISPLAY_NAME} model paper bot supervisor (simulated only, no keys)"
    )
    sub = p.add_subparsers(dest="command", required=True)

    def add_common(sp):
        sp.add_argument("--bot-id", default=BOT_ID, choices=[BOT_ID])
        sp.add_argument("--state-root", default=None)
        sp.add_argument("--json", action="store_true", help=argparse.SUPPRESS)

    sp_start = sub.add_parser("start", help="Start the detached supervisor and both accounts")
    add_common(sp_start)
    sp_start.add_argument("--decision-source", default=None)
    sp_start.add_argument("--config", default=None)
    sp_start.add_argument("--dry-run", action="store_true")
    sp_start.add_argument("--synthetic-decisions", action="store_true")
    sp_start.add_argument("--synthetic-stage-seconds", type=float, default=45.0)
    sp_start.add_argument("--poll-interval", type=float, default=None)
    sp_start.add_argument("--log-level", default="info")

    sp_stop = sub.add_parser("stop", help="Stop the supervisor without flattening simulated positions")
    add_common(sp_stop)

    sp_status = sub.add_parser("status", help="Show supervisor and both account states")
    add_common(sp_status)

    for name, help_text in (
        ("pause", "Cancel resting orders and pause new orders for account(s)"),
        ("resume", "Resume from a pause (never resumes an ended test)"),
        ("flatten", "Cancel resting orders and close the simulated position"),
    ):
        sp = sub.add_parser(name, help=help_text)
        add_common(sp)
        sp.add_argument("--account", default="all")

    sp_reset = sub.add_parser(
        "reset-account",
        help="Close one account, archive its folder (never deleted) and start it again")
    add_common(sp_reset)
    sp_reset.add_argument("--account", required=True)
    sp_reset.add_argument("--confirm", action="store_true")

    sp_run = sub.add_parser("_supervise", help=argparse.SUPPRESS)
    sp_run.add_argument("--bot-id", default=BOT_ID, choices=[BOT_ID])
    sp_run.add_argument("--state-root", required=True)
    sp_run.add_argument("--decision-source", default=None)
    sp_run.add_argument("--config", default=None)
    sp_run.add_argument("--dry-run", action="store_true")
    sp_run.add_argument("--synthetic-decisions", action="store_true")
    sp_run.add_argument("--synthetic-stage-seconds", type=float, default=45.0)
    sp_run.add_argument("--poll-interval", type=float, default=None)
    sp_run.add_argument("--log-level", default="info")
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "start":
        return cmd_start(args)
    if args.command == "stop":
        return cmd_stop(args)
    if args.command == "status":
        return cmd_status(args)
    if args.command == "pause":
        return cmd_control(args, "pause")
    if args.command == "resume":
        return cmd_control(args, "resume")
    if args.command == "flatten":
        return cmd_control(args, "flatten")
    if args.command == "reset-account":
        return cmd_reset_account(args)
    if args.command == "_supervise":
        return _run_supervisor(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
