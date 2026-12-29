#!/usr/bin/env python3
"""Keep MAREA alive: separate, single-instance watchdog process (S14).

Commands: start (detached), stop, status and internal run.
It never trades, never edits account state and never terminates any process.
"""
from __future__ import annotations

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import sys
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
from backend_nautilus.model_bot.state import FileLock, append_jsonl  # noqa: E402
from scripts import model_paper_supervisor as sup  # noqa: E402

DEFAULT_INTERVAL_S = 20.0
DEAD_CHECKS_REQUIRED = 2
BACKOFF_S = (20.0, 60.0, 120.0, 300.0, 600.0)
STABLE_RESET_S = 300.0
PROCESS_LOOKBACK_MS = 180_000
LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 5
WATCHDOG_STOP_TIMEOUT_S = 5.0


def _watchdog_lock_path(state_root: Path, bot_id: str) -> Path:
    return sup._supervisor_dir(state_root, bot_id) / "watchdog.lock"


def _watchdog_identity_path(state_root: Path, bot_id: str) -> Path:
    return sup._supervisor_dir(state_root, bot_id) / "watchdog.identity.json"


def _watchdog_log_path(state_root: Path, bot_id: str) -> Path:
    return sup._supervisor_dir(state_root, bot_id) / "watchdog.log"


def _watchdog_stop_request_path(state_root: Path, bot_id: str) -> Path:
    return sup._supervisor_dir(state_root, bot_id) / "watchdog.stop.request"


def _falls_path(state_root: Path, bot_id: str) -> Path:
    return sup._supervisor_dir(state_root, bot_id) / "falls.jsonl"


def _safe_log(message: str, *args, level=logging.WARNING, exc_info: bool = False) -> None:
    try:
        logging.getLogger("marea_watchdog").log(
            level, message, *args, exc_info=exc_info)
    except Exception:
        pass


def _safe_append(path: Path, record: dict) -> None:
    try:
        append_jsonl(path, record)
    except Exception:
        _safe_log("could not append fall log %s; recovery continues", path, exc_info=True)


def _watchdog_stop_requested(state_root: Path, bot_id: str) -> bool:
    try:
        return _watchdog_stop_request_path(state_root, bot_id).is_file()
    except OSError:
        return False


def watchdog_liveness(state_root: Path, bot_id: str) -> dict:
    state_root = Path(state_root)
    lock_path = _watchdog_lock_path(state_root, bot_id)
    locked = sup._is_locked(lock_path) if lock_path.exists() else False
    if not locked:
        return {"running": False, "locked": False, "pid": None, "detail": "down"}
    identity = sup._read_json(_watchdog_identity_path(state_root, bot_id))
    if not identity:
        return {"running": False, "locked": True, "pid": None,
                "detail": "cannot verify: lock held without identity"}
    try:
        import psutil

        proc = psutil.Process(int(identity["pid"]))
        born = float(identity.get("create_time") or 0.0)
        alive = proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
        matches = alive and abs(proc.create_time() - born) <= 1.0
        same = (
            identity.get("bot_id") == bot_id
            and Path(identity.get("state_root") or "").resolve() == state_root.resolve()
        )
    except Exception:
        alive = False
        matches = False
        same = False
    if matches and same:
        return {"running": True, "locked": True, "pid": int(identity["pid"]),
                "detail": "verified"}
    return {"running": False, "locked": True,
            "pid": int(identity["pid"]) if alive else None,
            "detail": "cannot verify: lock held by an unverified process"}


def count_falls(state_root: Path, bot_id: str) -> int:
    seen = set()
    path = _falls_path(Path(state_root), bot_id)
    try:
        raw = path.read_bytes()
    except (OSError, FileNotFoundError):
        return 0
    for index, line in enumerate(raw.split(b"\n")):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        seen.add(str(row.get("fall_id")) if row.get("fall_id") else f"line-{index}")
    return len(seen)


def _ever_started(state_root: Path, bot_id: str) -> bool:
    sup_dir = sup._supervisor_dir(state_root, bot_id)
    if sup._started_marker_path(state_root, bot_id).is_file():
        return True
    if (sup_dir / "supervisor_state.json").is_file():
        return True
    return any((sup._account_dir(state_root, bot_id, a) / "state.json").is_file()
               for a in ACCOUNT_IDS)


def _iso(ts_s: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts_s))


def _basename(value: str | None) -> str | None:
    if not value:
        return None
    try:
        text = str(value).strip().strip("\"'")
        name = text.replace("\\", "/").rsplit("/", 1)[-1]
        return name or None
    except Exception:
        return None


_PYTHON_NAMES = {"python", "python.exe", "pythonw", "pythonw.exe", "py", "py.exe"}
_NODE_NAMES = {"node", "node.exe", "nodejs", "nodejs.exe"}
_POWERSHELL_NAMES = {"powershell", "powershell.exe", "pwsh", "pwsh.exe"}
_CMD_NAMES = {"cmd", "cmd.exe"}
_SHELL_NAMES = {"bash", "bash.exe", "sh", "sh.exe", "zsh", "zsh.exe", "dash", "dash.exe"}


def _script_name(command: list[str] | None) -> str | None:
    """Only the interpreter's real script argument, basename; never arbitrary args."""
    if not command:
        return None
    args = [str(part) for part in command]
    exe_raw = _basename(args[0]) or ""
    exe = exe_raw.lower()
    rest = args[1:]
    if exe in _PYTHON_NAMES or re.fullmatch(r"python3(?:\.\d+)?(?:\.exe)?", exe):
        i = 0
        while i < len(rest):
            token = rest[i]
            if token == "--":
                i += 1
                if i < len(rest):
                    return _basename(rest[i]) if rest[i] != "-" else None
                return None
            if token == "-c" or token.startswith("-c") and not token.startswith("--"):
                return None
            if token == "-m" or token.startswith("-m") and not token.startswith("--"):
                module = rest[i + 1] if token == "-m" and i + 1 < len(rest) else (
                    token[2:] if token.startswith("-m") and len(token) > 2 else None)
                if module and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", module) \
                        and not module.lower().endswith(".py"):
                    return module
                return None
            if token in ("-X", "-W") and i + 1 < len(rest):
                i += 2
                continue
            if token.startswith("-"):
                i += 1
                continue
            if token == "-":
                return None
            return _basename(token)
        return None
    if exe in _NODE_NAMES:
        i = 0
        while i < len(rest):
            token = rest[i]
            low = token.lower()
            if low in ("-e", "--eval", "-p", "--print") or low.startswith("--eval="):
                return None
            if token.startswith("-"):
                if low in ("-r", "--require", "--loader") and i + 1 < len(rest):
                    i += 2
                    continue
                i += 1
                continue
            return _basename(token)
        return None
    if exe in _POWERSHELL_NAMES:
        i = 0
        while i < len(rest):
            low = rest[i].lower()
            if low in ("-command", "-c", "-encodedcommand", "-enc", "-e", "-ec") \
                    or low.startswith("-command:") or low.startswith("-encodedcommand:"):
                return None
            if low in ("-file", "-f"):
                return _basename(rest[i + 1]) if i + 1 < len(rest) else None
            i += 1
        return None
    if exe in _CMD_NAMES:
        i = 0
        while i < len(rest):
            low = rest[i].lower()
            if low in ("/c", "/k"):
                if i + 1 >= len(rest):
                    return None
                token = rest[i + 1]
                parts = [p for p in re.split(r"\s+", token.strip()) if p]
                if not parts:
                    return None
                if parts[0].lower() in ("call", "start") and len(parts) > 1:
                    return _basename(parts[1])
                if parts[0].lower() in ("call", "start") and i + 2 < len(rest):
                    return _basename(rest[i + 2])
                return _basename(parts[0])
            if low.startswith("/"):
                i += 1
                continue
            return _basename(rest[i])
        return None
    if exe in _SHELL_NAMES:
        i = 0
        while i < len(rest):
            token = rest[i]
            if token == "--":
                return _basename(rest[i + 1]) if i + 1 < len(rest) else None
            if token.startswith("-") and token != "-":
                if token == "-c" or (not token.startswith("--") and "c" in token[1:]):
                    return None
                i += 1
                continue
            return _basename(token)
        return None
    return None


def _recent_processes(heartbeat_ms: int | None) -> list[dict]:
    if not heartbeat_ms:
        return []
    start_ms = int(heartbeat_ms) - PROCESS_LOOKBACK_MS
    end_ms = int(heartbeat_ms)
    out: list[dict] = []
    try:
        import psutil

        recent = []
        for proc in psutil.process_iter():
            try:
                created = float(proc.create_time())
                created_ms = created * 1000.0
                if not (start_ms <= created_ms <= end_ms):
                    continue
                recent.append((proc, created))
            except Exception:
                continue
        for proc, created in recent:
            try:
                ppid = int(proc.ppid())
                name = proc.name()
                command = proc.cmdline()
                pid = int(proc.pid)
            except Exception:
                continue
            out.append({
                "pid": pid,
                "ppid": ppid,
                "name": name,
                "create_time": created,
                "script": _script_name(command),
            })
    except Exception:
        return []
    out.sort(key=lambda row: (row["create_time"], row["pid"]))
    return out


def _capture_fall(state_root: Path, bot_id: str, now: float) -> dict:
    now_ts = float(now)
    now_ms = int(now_ts * 1000)
    saved_sup = sup._read_json(sup._supervisor_state_path(state_root, bot_id)) or {}
    supervisor_pid = saved_sup.get("pid")
    if not supervisor_pid:
        try:
            supervisor_pid = int(
                (sup._supervisor_dir(state_root, bot_id) / "supervisor.pid").read_text(
                    encoding="utf-8").strip())
        except Exception:
            supervisor_pid = None
    heartbeats: list[int] = []
    if isinstance(saved_sup.get("heartbeat_ts"), (int, float)):
        heartbeats.append(int(saved_sup["heartbeat_ts"]))
    worker_pids: dict[str, int | None] = {}
    workers: dict[str, dict] = {}
    gone: list[str] = []
    live = sup._supervisor_liveness(state_root, bot_id)
    if not live.get("alive") or live.get("state") == "dead":
        gone.append("supervisor")
    for account in ACCOUNT_IDS:
        account_state = sup._read_account_state(state_root, bot_id, account) or {}
        if isinstance(account_state.get("last_heartbeat_ts"), (int, float)):
            heartbeats.append(int(account_state["last_heartbeat_ts"]))
        saved_pid = (((saved_sup.get("accounts") or {}).get(account) or {}).get("pid"))
        record = sup._read_json(
            sup._account_dir(state_root, bot_id, account) / "worker.pid") or {}
        kind, detail = sup._identify_worker(state_root, bot_id, account, cleanup=False)
        if kind == "ours":
            pid = int(detail.pid)
            alive = True
        else:
            pid = record.get("pid") or saved_pid
            alive = False
        worker_pids[account] = pid
        workers[account] = {"alive": alive, "identity": kind, "pid": pid}
        if not alive:
            gone.append(account)
    last_heartbeat_ms = max(heartbeats) if heartbeats else None
    return {
        "fall_id": uuid.uuid4().hex,
        "detected_ts_ms": now_ms,
        "detected_at": _iso(now_ts),
        "last_heartbeat_ts_ms": last_heartbeat_ms,
        "last_heartbeat_at": _iso(last_heartbeat_ms / 1000.0) if last_heartbeat_ms else None,
        "supervisor_pid": supervisor_pid,
        "worker_pids": worker_pids,
        "workers": workers,
        "gone": gone,
        "processes_created_before_heartbeat": _recent_processes(last_heartbeat_ms),
    }


def _parse_legacy_start_options(command: list[str] | None, state_root: Path,
                                bot_id: str) -> dict | None:
    if not command:
        return None
    script_index = None
    for index, part in enumerate(command):
        if _basename(str(part)) == "model_paper_supervisor.py":
            script_index = index
            break
    if script_index is None:
        return None
    tokens = list(command[script_index + 1:])
    if "_supervise" not in tokens:
        return None
    tokens = tokens[tokens.index("_supervise") + 1:]
    opts = {
        "bot_id": bot_id,
        "state_root": str(state_root),
        "decision_source": None,
        "config": None,
        "dry_run": False,
        "synthetic_decisions": False,
        "synthetic_stage_seconds": 45.0,
        "poll_interval": None,
        "log_level": "info",
    }
    value_opts = {
        "--decision-source", "--config", "--synthetic-stage-seconds",
        "--poll-interval", "--log-level", "--bot-id", "--state-root",
    }
    i = 0
    while i < len(tokens):
        token = str(tokens[i])
        if not token.startswith("--"):
            i += 1
            continue
        if "=" in token:
            name, value = token.split("=", 1)
            inline = True
        else:
            name, value = token, None
            inline = False
        if name == "--dry-run":
            opts["dry_run"] = True
            i += 1
            continue
        if name == "--synthetic-decisions":
            opts["synthetic_decisions"] = True
            i += 1
            continue
        if name in value_opts:
            if not inline:
                if i + 1 >= len(tokens):
                    break
                value = str(tokens[i + 1])
                i += 2
            else:
                i += 1
            if name == "--decision-source":
                opts["decision_source"] = value
            elif name == "--config":
                opts["config"] = value
            elif name == "--synthetic-stage-seconds":
                try:
                    opts["synthetic_stage_seconds"] = float(value)
                except (TypeError, ValueError):
                    pass
            elif name == "--poll-interval":
                try:
                    opts["poll_interval"] = float(value) if value is not None else None
                except (TypeError, ValueError):
                    pass
            elif name == "--log-level":
                opts["log_level"] = str(value)
            continue
        if not inline and i + 1 < len(tokens) and not str(tokens[i + 1]).startswith("--"):
            i += 2
        else:
            i += 1
    return opts


def _capture_legacy_start_options(state_root: Path, bot_id: str) -> dict | None:
    path = sup._last_start_path(state_root, bot_id)
    saved = sup._read_json(path)
    if isinstance(saved, dict) and saved:
        return saved
    live = sup._supervisor_liveness(state_root, bot_id)
    state = live.get("state") or ("alive" if live.get("alive") else "dead")
    if state != "alive" or not live.get("pid"):
        return None
    try:
        import psutil

        command = psutil.Process(int(live["pid"])).cmdline()
    except Exception:
        return None
    if not sup._cmdline_is_supervisor(command, state_root, bot_id):
        return None
    parsed = _parse_legacy_start_options(command, state_root, bot_id)
    if not parsed:
        return None
    parsed["captured_from_legacy"] = True
    parsed["captured_ts_ms"] = int(time.time() * 1000)
    try:
        sup._atomic_json(path, parsed)
    except Exception:
        _safe_log("could not save captured legacy launch options durably")
    return parsed


def _resolve_start_options(state_root: Path, bot_id: str) -> tuple[argparse.Namespace, str, bool]:
    saved = sup._read_json(sup._last_start_path(state_root, bot_id))
    source = "last_start"
    if not isinstance(saved, dict) or not saved:
        saved = _capture_legacy_start_options(state_root, bot_id)
        source = "legacy_captured"
    sup_state = sup._read_json(sup._supervisor_state_path(state_root, bot_id)) or {}
    state_dry = sup_state.get("dry_run")
    incomplete = False
    if isinstance(saved, dict) and saved:
        dry_run = bool(saved.get("dry_run", False)) or state_dry is True
        args = argparse.Namespace(
            state_root=str(state_root),
            bot_id=bot_id,
            decision_source=saved.get("decision_source"),
            config=saved.get("config"),
            dry_run=dry_run,
            synthetic_decisions=bool(saved.get("synthetic_decisions", False)),
            synthetic_stage_seconds=float(saved.get("synthetic_stage_seconds", 45.0)),
            poll_interval=saved.get("poll_interval"),
            log_level=str(saved.get("log_level", "info")),
        )
    else:
        incomplete = True
        if state_dry is True:
            dry_run = True
            source = "supervisor_state_dry_run"
        elif state_dry is False:
            dry_run = False
            source = "defaults_confirmed_by_state"
        else:
            dry_run = True
            source = "defaults_unknown_safe_dry_run"
        args = argparse.Namespace(
            state_root=str(state_root),
            bot_id=bot_id,
            decision_source=None,
            config=None,
            dry_run=dry_run,
            synthetic_decisions=False,
            synthetic_stage_seconds=45.0,
            poll_interval=None,
            log_level="info",
        )
    args._options_source = source
    args._options_incomplete = incomplete
    return args, source, incomplete


def _build_start_args(state_root: Path, bot_id: str) -> argparse.Namespace:
    args, _, _ = _resolve_start_options(Path(state_root), bot_id)
    return args


class Watchdog:
    def __init__(self, state_root: Path, bot_id: str, *, interval: float = DEFAULT_INTERVAL_S,
                 start_fn=None, clock=None, wall_clock=None, stop_check=None) -> None:
        self.state_root = Path(state_root)
        self.bot_id = bot_id
        self.interval = float(interval)
        self._start_fn = start_fn
        self._mono = clock or time.monotonic
        self._wall = wall_clock or time.time
        self._stop_check = stop_check
        self.dead_checks = 0
        self.alive_since: float | None = None
        self.backoff_index = 0
        self.next_attempt = 0.0
        self.active_fall: dict | None = None
        self.fall_attempt = 0
        self._last_mono: float | None = None

    def _start(self, args) -> int:
        if self._start_fn is not None:
            return int(self._start_fn(args))
        return int(sup.cmd_start(
            args, _operation_lock_held=True, abort_check=self._stop_check))

    def _start_blocked_result(self, rc: int) -> str:
        if rc == 0:
            return "revived"
        saved = sup._read_json(
            sup._supervisor_state_path(self.state_root, self.bot_id)) or {}
        accounts = saved.get("accounts") or {}
        if any((info or {}).get("status") == "blocked" for info in accounts.values()):
            return f"blocked_orphan (start rc={rc})"
        return f"failed_rc_{rc}"

    def tick(self, now: float | None = None) -> None:
        real_tick = now is None
        wall_start = float(self._wall())
        if real_tick:
            mono = float(self._mono())
            wall_for_record = wall_start
        else:
            mono = float(now)
            if self._last_mono is not None and mono < self._last_mono:
                # Clock stepped backwards: keep scheduling monotonic and moving.
                mono = self._last_mono + max(self.interval, 0.05)
            wall_for_record = float(now) if float(now) > 1_000_000_000 else wall_start
        self._last_mono = mono

        def record_wall() -> float:
            return float(self._wall()) if real_tick else wall_for_record

        sup_dir = sup._supervisor_dir(self.state_root, self.bot_id)
        if sup._stop_intent_path(self.state_root, self.bot_id).is_file():
            self.dead_checks = 0
            self.alive_since = None
            self.active_fall = None
            self.backoff_index = 0
            self.next_attempt = 0.0
            return
        if not _ever_started(self.state_root, self.bot_id):
            self.dead_checks = 0
            return
        op_path = sup._operation_lock_path(self.state_root, self.bot_id)
        if op_path.exists() and sup._is_locked(op_path):
            return

        live = sup._supervisor_liveness(self.state_root, self.bot_id)
        state = live.get("state") or (
            "alive" if live.get("alive") else (
                "dead" if not live.get("locked", False) else "unknown"))
        if state == "alive":
            self.dead_checks = 0
            self.active_fall = None
            try:
                _capture_legacy_start_options(self.state_root, self.bot_id)
            except Exception:
                pass
            if self.alive_since is None:
                self.alive_since = mono
            if mono - self.alive_since >= STABLE_RESET_S:
                self.backoff_index = 0
                self.next_attempt = 0.0
            return
        if state == "unknown":
            self.dead_checks = 0
            return
        self.alive_since = None
        self.dead_checks += 1
        if self.dead_checks < DEAD_CHECKS_REQUIRED:
            return
        if self.active_fall is None:
            try:
                self.active_fall = _capture_fall(
                    self.state_root, self.bot_id, record_wall())
            except Exception:
                _safe_log("could not capture full fall evidence", exc_info=True)
                now_wall = record_wall()
                self.active_fall = {
                    "fall_id": uuid.uuid4().hex,
                    "detected_ts_ms": int(now_wall * 1000),
                    "detected_at": _iso(now_wall),
                    "last_heartbeat_ts_ms": None,
                    "last_heartbeat_at": None,
                    "supervisor_pid": None,
                    "worker_pids": {},
                    "workers": {},
                    "gone": ["supervisor"],
                    "processes_created_before_heartbeat": [],
                }
            self.fall_attempt = 0
            confirmed = dict(self.active_fall)
            confirmed["event"] = "fall"
            _safe_append(_falls_path(self.state_root, self.bot_id), confirmed)
        if mono < self.next_attempt:
            return

        op_lock = FileLock(op_path)
        try:
            acquired = op_lock.acquire()
        except Exception:
            acquired = False
        if not acquired:
            return
        attempted = False
        rc = 1
        stop_after = False
        options_source = None
        options_incomplete = False
        try:
            if sup._stop_intent_path(self.state_root, self.bot_id).is_file():
                return
            if not _ever_started(self.state_root, self.bot_id):
                return
            live2 = sup._supervisor_liveness(self.state_root, self.bot_id)
            state2 = live2.get("state") or (
                "alive" if live2.get("alive") else (
                    "dead" if not live2.get("locked", False) else "unknown"))
            if state2 != "dead":
                return
            if self.active_fall is None:
                self.active_fall = _capture_fall(
                    self.state_root, self.bot_id, record_wall())
                self.fall_attempt = 0
            args, options_source, options_incomplete = _resolve_start_options(
                self.state_root, self.bot_id)
            # Backoff advances before start/log so neither can skip it.
            delay = BACKOFF_S[min(self.backoff_index, len(BACKOFF_S) - 1)]
            self.next_attempt = mono + delay
            self.backoff_index = min(self.backoff_index + 1, len(BACKOFF_S) - 1)
            if options_incomplete:
                _safe_log("fall recovery launch options incomplete; source=%s", options_source)
            attempted = True
            try:
                rc = self._start(args)
            except Exception:
                _safe_log("MAREA start failed", exc_info=True)
                rc = 99
            stop_after = sup._stop_intent_path(self.state_root, self.bot_id).is_file()
        finally:
            op_lock.release()
        if not attempted:
            return
        if stop_after:
            try:
                sup.cmd_stop(argparse.Namespace(
                    state_root=str(self.state_root), bot_id=self.bot_id))
            except Exception:
                _safe_log("could not stop MAREA after late stop intent", exc_info=True)
        self.fall_attempt += 1
        finished_wall = float(self._wall())
        if stop_after:
            result = "revived_then_stopped" if rc == 0 else f"stopped_during_start_rc_{rc}"
        else:
            result = self._start_blocked_result(rc)
        record = dict(self.active_fall)
        record.update({
            "event": "outcome",
            "attempt": self.fall_attempt,
            "result": result,
            "revived_ts_ms": int(finished_wall * 1000) if rc == 0 and not stop_after else None,
            "revived_at": _iso(finished_wall) if rc == 0 and not stop_after else None,
            "launch_options_source": options_source,
            "launch_options_incomplete": bool(options_incomplete),
        })
        _safe_append(_falls_path(self.state_root, self.bot_id), record)
        if rc == 0 and not stop_after:
            self.active_fall = None


def _cmd_run(args) -> int:
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id
    sup_dir = sup._supervisor_dir(state_root, bot_id)
    sup_dir.mkdir(parents=True, exist_ok=True)
    lock = FileLock(_watchdog_lock_path(state_root, bot_id))
    if not lock.acquire():
        print(f"{DISPLAY_NAME}: another watchdog is already running for {bot_id}",
              file=sys.stderr)
        return 4
    sup._set_low_priority()
    logger = logging.getLogger("marea_watchdog")
    try:
        logger.setLevel(logging.INFO)
        logger.handlers.clear()
        try:
            sup._rotate_log(_watchdog_log_path(state_root, bot_id))
            handler = RotatingFileHandler(
                _watchdog_log_path(state_root, bot_id), maxBytes=LOG_MAX_BYTES,
                backupCount=LOG_BACKUPS, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            logger.addHandler(handler)
        except Exception:
            logger.handlers.clear()
            logger.addHandler(logging.NullHandler())
        logger.propagate = False
    except Exception:
        pass
    try:
        import psutil

        me = psutil.Process()
        pid = int(me.pid)
        born = float(me.create_time())
    except Exception:
        pid = os.getpid()
        born = time.time()
    try:
        try:
            sup._atomic_json(_watchdog_identity_path(state_root, bot_id), {
                "pid": pid,
                "create_time": born,
                "bot_id": bot_id,
                "state_root": str(state_root.resolve()),
                "started_ts_ms": int(time.time() * 1000),
            })
        except Exception:
            _safe_log("could not write watchdog identity", exc_info=True)
        _safe_log("%s watchdog starting pid=%s state_root=%s interval=%.1f",
                  DISPLAY_NAME, pid, state_root, args.interval, level=logging.INFO)
        stop_request = _watchdog_stop_request_path(state_root, bot_id)
        watch = Watchdog(
            state_root, bot_id, interval=args.interval,
            stop_check=lambda: _watchdog_stop_requested(state_root, bot_id))
        try:
            while True:
                if stop_request.is_file():
                    break
                try:
                    watch.tick()
                except SystemExit:
                    raise
                except Exception:
                    _safe_log("watchdog tick failed", exc_info=True)
                deadline = time.monotonic() + max(0.05, float(args.interval))
                while time.monotonic() < deadline:
                    if stop_request.is_file():
                        break
                    time.sleep(min(0.2, max(0.02, deadline - time.monotonic())))
        finally:
            try:
                identity = sup._read_json(_watchdog_identity_path(state_root, bot_id)) or {}
                if identity.get("pid") == pid:
                    _watchdog_identity_path(state_root, bot_id).unlink(missing_ok=True)
            except Exception:
                pass
            lock.release()
    except Exception:
        lock.release()
        raise
    return 0


def _cmd_start(args) -> int:
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id
    sup_dir = sup._supervisor_dir(state_root, bot_id)
    sup_dir.mkdir(parents=True, exist_ok=True)
    live = watchdog_liveness(state_root, bot_id)
    if live.get("running") or live.get("locked"):
        print(f"{DISPLAY_NAME}: watchdog is already running (pid={live.get('pid')})",
              file=sys.stderr)
        return 1
    try:
        _watchdog_stop_request_path(state_root, bot_id).unlink(missing_ok=True)
    except OSError:
        pass
    cmd = [
        sys.executable, "-B", str(Path(__file__).resolve()), "run",
        "--bot-id", bot_id, "--state-root", str(state_root),
        "--interval", str(args.interval),
    ]
    pid = sup._spawn_detached(cmd, _watchdog_log_path(state_root, bot_id), ROOT)
    deadline = time.time() + 10.0
    while time.time() < deadline:
        live = watchdog_liveness(state_root, bot_id)
        if live.get("running"):
            print(f"{DISPLAY_NAME}: watchdog started pid={live.get('pid')} "
                  f"state_root={state_root} interval={args.interval}")
            return 0
        if not sup._pid_alive(pid):
            live = watchdog_liveness(state_root, bot_id)
            if live.get("running"):
                print(f"{DISPLAY_NAME}: watchdog already running (pid={live.get('pid')})",
                      file=sys.stderr)
                return 1
            print(f"{DISPLAY_NAME}: watchdog did not start; see {sup_dir}", file=sys.stderr)
            return 1
        time.sleep(0.1)
    print(f"{DISPLAY_NAME}: watchdog did not start within timeout; see {sup_dir}",
          file=sys.stderr)
    return 1


def _cmd_stop(args) -> int:
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id
    lock_path = _watchdog_lock_path(state_root, bot_id)
    request_path = _watchdog_stop_request_path(state_root, bot_id)
    if not (lock_path.exists() and sup._is_locked(lock_path)):
        try:
            request_path.unlink(missing_ok=True)
        except OSError:
            pass
        print(f"{DISPLAY_NAME}: watchdog is not running")
        return 0
    try:
        sup._atomic_json(request_path, {
            "id": uuid.uuid4().hex,
            "ts_ms": int(time.time() * 1000),
        })
    except Exception as exc:
        print(f"{DISPLAY_NAME}: could not write watchdog stop request: {exc}",
              file=sys.stderr)
        return 1
    deadline = time.monotonic() + WATCHDOG_STOP_TIMEOUT_S
    while time.monotonic() < deadline:
        if not (lock_path.exists() and sup._is_locked(lock_path)):
            try:
                request_path.unlink(missing_ok=True)
            except OSError:
                pass
            print(f"{DISPLAY_NAME}: watchdog stopped (MAREA keeps running)")
            return 0
        time.sleep(0.1)
    print(
        f"{DISPLAY_NAME}: watchdog did not exit within {WATCHDOG_STOP_TIMEOUT_S:.0f} s; "
        "nothing was killed and the stop request remains",
        file=sys.stderr,
    )
    return 1


def _cmd_status(args) -> int:
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id
    live = watchdog_liveness(state_root, bot_id)
    falls = count_falls(state_root, bot_id)
    payload = {
        "display_name": DISPLAY_NAME,
        "bot_id": bot_id,
        "state_root": str(state_root),
        "running": bool(live.get("running")),
        "pid": live.get("pid"),
        "detail": live.get("detail"),
        "falls": int(falls),
    }
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(f"{DISPLAY_NAME} watchdog (bot_id={bot_id}) running={payload['running']} "
              f"pid={payload['pid']} falls={payload['falls']} state_root={state_root}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=f"{DISPLAY_NAME} watchdog (starts MAREA again if it dies; no trading)")
    sub = p.add_subparsers(dest="command", required=True)

    def add_common(sp):
        sp.add_argument("--bot-id", default=BOT_ID, choices=[BOT_ID])
        sp.add_argument("--state-root", default=None)
        sp.add_argument("--json", action="store_true", help=argparse.SUPPRESS)

    sp_start = sub.add_parser("start", help="Start the detached watchdog")
    add_common(sp_start)
    sp_start.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)

    sp_stop = sub.add_parser("stop", help="Stop only the watchdog (MAREA keeps running)")
    add_common(sp_stop)

    sp_status = sub.add_parser("status", help="Show watchdog state and fall count")
    add_common(sp_status)

    sp_run = sub.add_parser("run", help=argparse.SUPPRESS)
    add_common(sp_run)
    sp_run.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "start":
        return _cmd_start(args)
    if args.command == "stop":
        return _cmd_stop(args)
    if args.command == "status":
        return _cmd_status(args)
    if args.command == "run":
        return _cmd_run(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
