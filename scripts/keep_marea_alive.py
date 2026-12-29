#!/usr/bin/env python3
"""Keep MAREA alive: separate, single-instance watchdog process (S14).

Commands: start (detached), stop, status and internal run.
It never trades, never edits account state and never undoes a deliberate stop.
"""
from __future__ import annotations

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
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


def _watchdog_lock_path(state_root: Path, bot_id: str) -> Path:
    return sup._supervisor_dir(state_root, bot_id) / "watchdog.lock"


def _watchdog_identity_path(state_root: Path, bot_id: str) -> Path:
    return sup._supervisor_dir(state_root, bot_id) / "watchdog.identity.json"


def _watchdog_log_path(state_root: Path, bot_id: str) -> Path:
    return sup._supervisor_dir(state_root, bot_id) / "watchdog.log"


def _falls_path(state_root: Path, bot_id: str) -> Path:
    return sup._supervisor_dir(state_root, bot_id) / "falls.jsonl"


def watchdog_liveness(state_root: Path, bot_id: str) -> dict:
    state_root = Path(state_root)
    lock_path = _watchdog_lock_path(state_root, bot_id)
    locked = sup._is_locked(lock_path) if lock_path.exists() else False
    if not locked:
        return {"running": False, "locked": False, "pid": None, "detail": "down"}
    identity = sup._read_json(_watchdog_identity_path(state_root, bot_id))
    if not identity:
        return {"running": False, "locked": True, "pid": None,
                "detail": "lock held by an unverified process"}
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
            "detail": "lock held by an unverified process"}


def count_falls(state_root: Path, bot_id: str) -> int:
    seen = set()
    path = _falls_path(Path(state_root), bot_id)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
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


def _script_name(command: list[str] | None) -> str | None:
    for part in command or []:
        try:
            name = Path(str(part)).name
        except Exception:
            continue
        if name.lower().endswith(".py"):
            return name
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
        for proc in psutil.process_iter(
                attrs=["pid", "ppid", "name", "create_time"]):
            try:
                info = proc.info
                created = info.get("create_time")
                if created is None:
                    continue
                created_ms = float(created) * 1000.0
                if not (start_ms <= created_ms <= end_ms):
                    continue
                recent.append((proc, info, float(created)))
            except Exception:
                continue
        for proc, info, created in recent:
            try:
                command = proc.cmdline()
            except Exception:
                command = None
            out.append({
                "pid": int(info.get("pid") or 0),
                "ppid": int(info.get("ppid") or 0),
                "name": info.get("name"),
                "create_time": created,
                "script": _script_name(command),
            })
    except Exception:
        return []
    out.sort(key=lambda row: (row["create_time"], row["pid"]))
    return out


def _capture_fall(state_root: Path, bot_id: str, now: float) -> dict:
    now_ms = int(now * 1000)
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
    if not live.get("alive"):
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
        "detected_at": _iso(now),
        "last_heartbeat_ts_ms": last_heartbeat_ms,
        "last_heartbeat_at": _iso(last_heartbeat_ms / 1000.0) if last_heartbeat_ms else None,
        "supervisor_pid": supervisor_pid,
        "worker_pids": worker_pids,
        "workers": workers,
        "gone": gone,
        "processes_created_before_heartbeat": _recent_processes(last_heartbeat_ms),
    }


def _build_start_args(state_root: Path, bot_id: str) -> argparse.Namespace:
    saved = sup._read_json(sup._last_start_path(state_root, bot_id)) or {}
    return argparse.Namespace(
        state_root=str(state_root),
        bot_id=bot_id,
        decision_source=saved.get("decision_source"),
        config=saved.get("config"),
        dry_run=bool(saved.get("dry_run", False)),
        synthetic_decisions=bool(saved.get("synthetic_decisions", False)),
        synthetic_stage_seconds=float(saved.get("synthetic_stage_seconds", 45.0)),
        poll_interval=saved.get("poll_interval"),
        log_level=str(saved.get("log_level", "info")),
    )


class Watchdog:
    def __init__(self, state_root: Path, bot_id: str, *, interval: float = DEFAULT_INTERVAL_S,
                 start_fn=None, clock=time.time) -> None:
        self.state_root = Path(state_root)
        self.bot_id = bot_id
        self.interval = float(interval)
        self._start_fn = start_fn
        self._clock = clock
        self.dead_checks = 0
        self.alive_since: float | None = None
        self.backoff_index = 0
        self.next_attempt = 0.0
        self.active_fall: dict | None = None
        self.fall_attempt = 0

    def _start(self, args) -> int:
        if self._start_fn is not None:
            return int(self._start_fn(args))
        return int(sup.cmd_start(args, _operation_lock_held=True))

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
        real_clock = now is None
        if now is None:
            now = self._clock()

        def end_time() -> float:
            return self._clock() if real_clock else float(now)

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
        if live.get("alive"):
            self.dead_checks = 0
            self.active_fall = None
            if self.alive_since is None:
                self.alive_since = now
            if now - self.alive_since >= STABLE_RESET_S:
                self.backoff_index = 0
                self.next_attempt = 0.0
            return
        self.alive_since = None
        if live.get("locked") and not live.get("alive"):
            return
        self.dead_checks += 1
        if self.dead_checks < DEAD_CHECKS_REQUIRED:
            return
        if self.active_fall is None:
            self.active_fall = _capture_fall(self.state_root, self.bot_id, now)
            self.fall_attempt = 0
        if now < self.next_attempt:
            return

        op_lock = FileLock(op_path)
        if not op_lock.acquire():
            return
        attempted = False
        rc = 1
        try:
            if sup._stop_intent_path(self.state_root, self.bot_id).is_file():
                return
            if not _ever_started(self.state_root, self.bot_id):
                return
            if sup._supervisor_liveness(self.state_root, self.bot_id).get("alive"):
                return
            if self.active_fall is None:
                self.active_fall = _capture_fall(self.state_root, self.bot_id, now)
                self.fall_attempt = 0
            args = _build_start_args(self.state_root, self.bot_id)
            attempted = True
            try:
                rc = self._start(args)
            except Exception:
                logging.getLogger("marea_watchdog").exception("MAREA start failed")
                rc = 99
            self.fall_attempt += 1
            result = self._start_blocked_result(rc)
            finished = end_time()
            record = dict(self.active_fall)
            record.update({
                "attempt": self.fall_attempt,
                "result": result,
                "revived_ts_ms": int(finished * 1000) if rc == 0 else None,
                "revived_at": _iso(finished) if rc == 0 else None,
            })
            append_jsonl(_falls_path(self.state_root, self.bot_id), record)
            delay = BACKOFF_S[min(self.backoff_index, len(BACKOFF_S) - 1)]
            self.next_attempt = finished + delay
            self.backoff_index = min(self.backoff_index + 1, len(BACKOFF_S) - 1)
            if rc == 0:
                self.active_fall = None
        finally:
            op_lock.release()
        if not attempted:
            return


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
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    sup._rotate_log(_watchdog_log_path(state_root, bot_id))
    handler = RotatingFileHandler(
        _watchdog_log_path(state_root, bot_id), maxBytes=LOG_MAX_BYTES,
        backupCount=LOG_BACKUPS, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    try:
        import psutil

        me = psutil.Process()
        pid = int(me.pid)
        born = float(me.create_time())
    except Exception:
        pid = os.getpid()
        born = time.time()
    try:
        sup._atomic_json(_watchdog_identity_path(state_root, bot_id), {
            "pid": pid,
            "create_time": born,
            "bot_id": bot_id,
            "state_root": str(state_root.resolve()),
            "started_ts_ms": int(time.time() * 1000),
        })
        logger.info("%s watchdog starting pid=%s state_root=%s interval=%.1f",
                    DISPLAY_NAME, pid, state_root, args.interval)
        watch = Watchdog(state_root, bot_id, interval=args.interval)
        try:
            while True:
                try:
                    watch.tick()
                except Exception:
                    logger.exception("watchdog tick failed")
                time.sleep(max(0.05, float(args.interval)))
        finally:
            try:
                identity = sup._read_json(_watchdog_identity_path(state_root, bot_id)) or {}
                if identity.get("pid") == pid:
                    _watchdog_identity_path(state_root, bot_id).unlink(missing_ok=True)
            except OSError:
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
    live = watchdog_liveness(state_root, bot_id)
    if not live.get("running"):
        if live.get("locked"):
            print(f"{DISPLAY_NAME}: watchdog lock is held by an unverified process; "
                  "nothing killed", file=sys.stderr)
            return 1
        print(f"{DISPLAY_NAME}: watchdog is not running")
        return 0
    pid = int(live["pid"])
    try:
        import psutil

        proc = psutil.Process(pid)
        proc.terminate()
        try:
            proc.wait(timeout=5.0)
        except psutil.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5.0)
    except Exception as exc:
        print(f"{DISPLAY_NAME}: could not stop watchdog pid {pid}: {exc}", file=sys.stderr)
        return 1
    deadline = time.time() + 10.0
    while time.time() < deadline and watchdog_liveness(state_root, bot_id)["running"]:
        time.sleep(0.1)
    if watchdog_liveness(state_root, bot_id)["running"]:
        print(f"{DISPLAY_NAME}: watchdog did not stop within timeout", file=sys.stderr)
        return 1
    print(f"{DISPLAY_NAME}: watchdog stopped pid={pid} (MAREA keeps running)")
    return 0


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
