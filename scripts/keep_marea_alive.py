#!/usr/bin/env python3
"""MAREA watchdog (S14): starts MAREA again, never stops or terminates anything."""
from __future__ import annotations
import argparse, json, os, subprocess, sys, time, uuid
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path: sys.path.insert(0, str(ROOT))
from backend_nautilus.model_bot.config import ACCOUNT_IDS, BOT_ID, DEFAULT_STATE_ROOT, DISPLAY_NAME  # noqa: E402
from backend_nautilus.model_bot.state import FileLock, append_jsonl  # noqa: E402
from scripts import model_paper_supervisor as sup  # noqa: E402
DEFAULT_INTERVAL_S = 20.0
DEAD_CHECKS_REQUIRED = 2
BACKOFF_S = (20.0, 60.0, 120.0, 300.0, 600.0)
STABLE_RESET_S = 300.0
PROCESS_LOOKBACK_MS = 180_000
LOG_MAX_BYTES = 1_000_000
WATCHDOG_STOP_TIMEOUT_S = 5.0
PLAIN_DEFAULTS = {"decision_source": None, "config": None, "dry_run": False,
                  "synthetic_decisions": False, "synthetic_stage_seconds": 45.0,
                  "poll_interval": None, "log_level": "info"}
def _sup_path(state_root, bot_id, name): return sup._supervisor_dir(state_root, bot_id) / name
def _watchdog_lock_path(state_root, bot_id): return _sup_path(state_root, bot_id, "watchdog.lock")
def _watchdog_log_path(state_root, bot_id): return _sup_path(state_root, bot_id, "watchdog.log")
def _watchdog_stop_request_path(state_root, bot_id): return _sup_path(state_root, bot_id, "watchdog.stop.request")
def _falls_path(state_root, bot_id): return _sup_path(state_root, bot_id, "falls.jsonl")
def _iso(ts_s): return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts_s))
def _rotate_one(path):
    """True when the file is ready for append; False when rotation is needed but failed."""
    try:
        if not path.is_file() or path.stat().st_size < LOG_MAX_BYTES:
            return True
        os.replace(path, path.with_name(path.name + ".1"))
        return True
    except OSError:
        return False
def _safe_log(message, *args, path=None, level="WARNING"):
    """Open-append-close one line; any logging failure is ignored, drop on failed rotation."""
    try:
        if path is None: return
        target = Path(path); target.parent.mkdir(parents=True, exist_ok=True)
        if not _rotate_one(target): return
        text = message % args if args else str(message)
        with open(target, "a", encoding="utf-8") as fh: fh.write(f"{_iso(time.time())} {level} {text}\n")
    except Exception: pass
def _safe_append(path, record):
    try:
        target = Path(path); target.parent.mkdir(parents=True, exist_ok=True)
        if not _rotate_one(target): return
        append_jsonl(target, record)
    except Exception:
        _safe_log("could not append fall log %s; recovery continues", path, path=path)
def _watchdog_stop_requested(state_root, bot_id):
    try: return _watchdog_stop_request_path(state_root, bot_id).is_file()
    except OSError: return False
def _watchdog_lock_state(state_root, bot_id):
    path = _watchdog_lock_path(state_root, bot_id)
    if not path.exists(): return "free"
    try: return "held" if sup._is_locked(path) else "free"
    except Exception: return "error"
def watchdog_liveness(state_root, bot_id):
    state = _watchdog_lock_state(Path(state_root), bot_id)
    if state == "error":
        return {"running": False, "locked": None, "pid": None, "detail": "cannot verify: watchdog lock probe failed"}
    running = state == "held"
    return {"running": running, "locked": running, "pid": None,
            "detail": "alive: watchdog lock is held" if running else "down"}
def count_falls(state_root, bot_id):
    seen = set()
    falls = _falls_path(Path(state_root), bot_id)
    for path in (falls.with_name(falls.name + ".1"), falls):
        try: raw = path.read_bytes()
        except OSError: continue
        for line in raw.split(b"\n"):
            if not line.strip(): continue
            try: row = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError): continue
            if isinstance(row, dict) and row.get("fall_id"): seen.add(str(row["fall_id"]))
    return len(seen)
def _ever_started(state_root, bot_id):
    if sup._started_marker_path(state_root, bot_id).is_file(): return True
    if sup._supervisor_state_path(state_root, bot_id).is_file(): return True
    return any((sup._account_dir(state_root, bot_id, a) / "state.json").is_file() for a in ACCOUNT_IDS)
def _recent_processes(heartbeat_ms):
    if not heartbeat_ms: return []
    start_ms, end_ms, out = int(heartbeat_ms) - PROCESS_LOOKBACK_MS, int(heartbeat_ms), []
    try:
        import psutil
        for proc in psutil.process_iter():
            try:
                created = float(proc.create_time())
                if start_ms <= created * 1000.0 <= end_ms:
                    out.append({"pid": int(proc.pid), "ppid": int(proc.ppid()), "name": proc.name(), "create_time": created})
            except Exception: continue
    except Exception: return []
    out.sort(key=lambda row: (row["create_time"], row["pid"])); return out
def _capture_fall(state_root, bot_id, now):
    saved = sup._read_json(sup._supervisor_state_path(state_root, bot_id)); saved = saved if isinstance(saved, dict) else {}
    sup_pid = saved.get("pid")
    if not sup_pid:
        try: sup_pid = int(_sup_path(state_root, bot_id, "supervisor.pid").read_text().strip())
        except Exception: sup_pid = None
    heartbeats = [int(saved["heartbeat_ts"])] if isinstance(saved.get("heartbeat_ts"), (int, float)) else []
    saved_accounts = saved.get("accounts"); saved_accounts = saved_accounts if isinstance(saved_accounts, dict) else {}
    worker_pids, workers, gone = {}, {}, ([] if sup._supervisor_liveness(state_root, bot_id).get("state") == "alive" else ["supervisor"])
    for account in ACCOUNT_IDS:
        state = sup._read_account_state(state_root, bot_id, account)
        if isinstance(state, dict) and isinstance(state.get("last_heartbeat_ts"), (int, float)): heartbeats.append(int(state["last_heartbeat_ts"]))
        saved_acc = saved_accounts.get(account); saved_pid = saved_acc.get("pid") if isinstance(saved_acc, dict) else None
        record = sup._read_json(sup._account_dir(state_root, bot_id, account) / "worker.pid"); record = record if isinstance(record, dict) else {}
        kind, detail = sup._identify_worker(state_root, bot_id, account, cleanup=False)
        pid, alive = (int(detail.pid), True) if kind == "ours" else (record.get("pid") or saved_pid, False)
        worker_pids[account] = pid; workers[account] = {"alive": alive, "identity": kind, "pid": pid}
        if not alive: gone.append(account)
    last_ms = max(heartbeats) if heartbeats else None
    return {"fall_id": uuid.uuid4().hex, "detected_ts_ms": int(now * 1000), "detected_at": _iso(now),
            "last_heartbeat_ts_ms": last_ms, "last_heartbeat_at": _iso(last_ms / 1000.0) if last_ms else None,
            "supervisor_pid": sup_pid, "worker_pids": worker_pids, "workers": workers, "gone": gone,
            "processes_created_before_heartbeat": _recent_processes(last_ms)}
def _resolve_start_options(state_root, bot_id):
    saved = sup._read_json(sup._last_start_path(Path(state_root), bot_id))
    if not isinstance(saved, dict) or not saved: return None
    try:
        stage = float(saved.get("synthetic_stage_seconds", 45.0)); poll = saved.get("poll_interval")
        poll = float(poll) if poll is not None else None
    except (TypeError, ValueError): return None
    return argparse.Namespace(state_root=str(state_root), bot_id=bot_id, decision_source=saved.get("decision_source"),
        config=saved.get("config"), dry_run=bool(saved.get("dry_run", False)), synthetic_decisions=bool(saved.get("synthetic_decisions", False)),
        synthetic_stage_seconds=stage, poll_interval=poll, log_level=str(saved.get("log_level", "info")))
def _build_start_args(state_root, bot_id):
    args = _resolve_start_options(Path(state_root), bot_id)
    if args is None: raise FileNotFoundError("last_start.json is missing or unreadable")
    return args
class Watchdog:
    def __init__(self, state_root, bot_id, *, interval=DEFAULT_INTERVAL_S, start_fn=None, clock=None, wall_clock=None, stop_check=None):
        self.state_root, self.bot_id, self.interval = Path(state_root), bot_id, float(interval)
        self._start_fn, self._stop_check = start_fn, stop_check
        self._mono, self._wall = clock or time.monotonic, wall_clock or time.time
        self.log_path = _watchdog_log_path(self.state_root, self.bot_id)
        self.dead_checks = self.fall_attempt = self.backoff_index = 0
        self.alive_since = self.active_fall = self._last_mono = None
        self.next_attempt = 0.0; self.missing_noted = self._unknown_logged = False
        self._intent_unreadable_logged = False
    def _reset_for_stop(self):
        self.dead_checks = self.fall_attempt = self.backoff_index = 0; self.alive_since = self.active_fall = None
        self.next_attempt = 0.0; self.missing_noted = self._unknown_logged = False
        self._intent_unreadable_logged = False
    def _start(self, args):
        if self._start_fn is not None: return int(self._start_fn(args))
        return int(sup.cmd_start(args, _operation_lock_held=True, write_intent=False, abort_check=self._stop_check))
    def _outcome_result(self, rc):
        if rc == 0: return "revived"
        if rc == 2: return "partial"
        saved = sup._read_json(sup._supervisor_state_path(self.state_root, self.bot_id))
        accounts = saved.get("accounts") if isinstance(saved, dict) else None
        if isinstance(accounts, dict) and any(isinstance(i, dict) and i.get("status") == "blocked" for i in accounts.values()):
            return "partial"
        return f"failed_rc_{rc}"
    def _append_outcome(self, attempt, result, finished, rc):
        _safe_append(_falls_path(self.state_root, self.bot_id), {
            "fall_id": self.active_fall["fall_id"], "event": "outcome", "attempt": attempt,
            "detected_ts_ms": self.active_fall.get("detected_ts_ms"), "result": result,
            "revived_ts_ms": int(finished * 1000) if rc == 0 else None, "revived_at": _iso(finished) if rc == 0 else None})
    def tick(self, now=None):
        real_tick, wall_start = now is None, float(self._wall())
        if real_tick: mono, wall = float(self._mono()), wall_start
        else:
            mono = float(now)
            if self._last_mono is not None and mono < self._last_mono: mono = self._last_mono + max(self.interval, 0.05)
            wall = float(now) if float(now) > 1_000_000_000 else wall_start
        self._last_mono = mono
        ire = sup.intent_result(self.state_root, self.bot_id, retries=sup.INTENT_RETRIES)
        if ire["state"] == "stop": return self._reset_for_stop()
        if ire["state"] == "unreadable":
            if not self._intent_unreadable_logged:
                self._intent_unreadable_logged = True
                _safe_log("%s watchdog: owner intent unreadable (%s); no action",
                          DISPLAY_NAME, ire["detail"], path=self.log_path)
            return
        if ire["state"] != "run":
            self._intent_unreadable_logged = False
            return
        self._intent_unreadable_logged = False
        if not _ever_started(self.state_root, self.bot_id): self.dead_checks, self._unknown_logged = 0, False; return
        if self._stop_check is not None:
            try:
                if self._stop_check(): return
            except Exception: pass
        op_lock = FileLock(sup._operation_lock_path(self.state_root, self.bot_id))
        try: acquired = op_lock.acquire()
        except Exception: acquired = False
        if not acquired: return
        attempted, rc = False, 1
        try:
            ire2 = sup.intent_result(self.state_root, self.bot_id, retries=sup.INTENT_RETRIES)
            if ire2["state"] == "stop": return self._reset_for_stop()
            if ire2["state"] != "run":
                if ire2["state"] == "unreadable" and not self._intent_unreadable_logged:
                    self._intent_unreadable_logged = True
                    _safe_log("%s watchdog: owner intent unreadable (%s); no action",
                              DISPLAY_NAME, ire2["detail"], path=self.log_path)
                return
            if not _ever_started(self.state_root, self.bot_id):
                self.dead_checks = 0; return
            probe = sup._probe_supervisor_lock(self.state_root, self.bot_id)
            if probe == "error":
                self.dead_checks = 0
                if not self._unknown_logged:
                    self._unknown_logged = True
                    _safe_log("%s watchdog: cannot verify supervisor lock; no action", DISPLAY_NAME, path=self.log_path)
                return
            if probe == "held":
                self._unknown_logged = self.missing_noted = False; self.dead_checks, self.active_fall = 0, None
                if self.alive_since is None: self.alive_since = mono
                if mono - self.alive_since >= STABLE_RESET_S: self.backoff_index, self.next_attempt = 0, 0.0
                return
            self._unknown_logged, self.alive_since = False, None; self.dead_checks += 1
            if self.dead_checks < DEAD_CHECKS_REQUIRED: return
            if self.active_fall is None:
                try: self.active_fall = _capture_fall(self.state_root, self.bot_id, wall)
                except Exception:
                    self.active_fall = {"fall_id": uuid.uuid4().hex, "detected_ts_ms": int(wall * 1000), "detected_at": _iso(wall),
                        "last_heartbeat_ts_ms": None, "last_heartbeat_at": None, "supervisor_pid": None, "worker_pids": {},
                        "workers": {}, "gone": ["supervisor"], "processes_created_before_heartbeat": []}
                self.fall_attempt, self.missing_noted = 0, False
                confirmed = dict(self.active_fall); confirmed["event"] = "fall"; _safe_append(_falls_path(self.state_root, self.bot_id), confirmed)
            args = _resolve_start_options(self.state_root, self.bot_id)
            if args is None:
                if not self.missing_noted:
                    self.missing_noted = True
                    _safe_log("%s watchdog: MAREA fell but last_start.json is missing or unreadable; "
                              "not reviving. Run keep_marea_alive.py adopt-defaults if MAREA was started "
                              "with plain options.", DISPLAY_NAME, path=self.log_path, level="ERROR")
                    self._append_outcome(0, "not_revived_missing_last_start", wall, 1)
                return
            if mono < self.next_attempt: return
            self.next_attempt = mono + BACKOFF_S[min(self.backoff_index, len(BACKOFF_S) - 1)]
            self.backoff_index = min(self.backoff_index + 1, len(BACKOFF_S) - 1)
            attempted = True
            try: rc = self._start(args)
            except Exception: _safe_log("MAREA watchdog start failed", path=self.log_path, level="ERROR"); rc = 99
        finally: op_lock.release()
        if not attempted: return
        self.fall_attempt += 1; finished = float(self._wall())
        self._append_outcome(self.fall_attempt, self._outcome_result(rc), finished, rc)
        if rc == 0: self.active_fall, self.missing_noted = None, False
def _spawn_watchdog(cmd):
    kwargs = {"cwd": str(ROOT), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
              "env": sup._sanitized_env(), "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = (getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                                   | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    else: kwargs["start_new_session"] = True
    return int(subprocess.Popen(cmd, **kwargs).pid)
def _cmd_run(args):
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id; sup._supervisor_dir(state_root, bot_id).mkdir(parents=True, exist_ok=True)
    lock = FileLock(_watchdog_lock_path(state_root, bot_id))
    if not lock.acquire():
        print(f"{DISPLAY_NAME}: another watchdog is already running for {bot_id}", file=sys.stderr); return 4
    sup._set_low_priority()
    log_path, stop_request = _watchdog_log_path(state_root, bot_id), _watchdog_stop_request_path(state_root, bot_id)
    _safe_log("%s watchdog starting pid=%s state_root=%s interval=%.1f",
              DISPLAY_NAME, os.getpid(), state_root, args.interval, path=log_path, level="INFO")
    watch = Watchdog(state_root, bot_id, interval=args.interval, stop_check=lambda: _watchdog_stop_requested(state_root, bot_id))
    try:
        while not stop_request.is_file():
            try: watch.tick()
            except SystemExit: raise
            except Exception: _safe_log("watchdog tick failed", path=log_path)
            deadline = time.monotonic() + max(0.05, float(args.interval))
            while time.monotonic() < deadline and not stop_request.is_file(): time.sleep(min(0.2, max(0.02, deadline - time.monotonic())))
    finally: lock.release()
    return 0
def _cmd_start(args):
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id; sup_dir = sup._supervisor_dir(state_root, bot_id); sup_dir.mkdir(parents=True, exist_ok=True)
    if watchdog_liveness(state_root, bot_id).get("running"):
        print(f"{DISPLAY_NAME}: watchdog is already running", file=sys.stderr); return 1
    try: _watchdog_stop_request_path(state_root, bot_id).unlink(missing_ok=True)
    except OSError: pass
    cmd = [sys.executable, "-B", str(Path(__file__).resolve()), "run", "--bot-id", bot_id,
           "--state-root", str(state_root), "--interval", str(args.interval)]
    pid = _spawn_watchdog(cmd); deadline = time.time() + 30.0
    while time.time() < deadline:
        if watchdog_liveness(state_root, bot_id).get("running"):
            print(f"{DISPLAY_NAME}: watchdog started pid={pid} state_root={state_root} interval={args.interval}"); return 0
        time.sleep(0.1)
    print(f"{DISPLAY_NAME}: watchdog did not start within timeout; see {sup_dir}", file=sys.stderr); return 1
def _cmd_stop(args):
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id; request_path = _watchdog_stop_request_path(state_root, bot_id)
    state = _watchdog_lock_state(state_root, bot_id)
    if state == "error": print(f"{DISPLAY_NAME}: cannot verify watchdog lock", file=sys.stderr); return 1
    if state == "free":
        try: request_path.unlink(missing_ok=True)
        except OSError: pass
        print(f"{DISPLAY_NAME}: watchdog is not running"); return 0
    try: sup._atomic_json(request_path, {"id": uuid.uuid4().hex, "ts_ms": int(time.time() * 1000)})
    except Exception as exc:
        print(f"{DISPLAY_NAME}: could not write watchdog stop request: {exc}", file=sys.stderr); return 1
    deadline = time.monotonic() + WATCHDOG_STOP_TIMEOUT_S
    while time.monotonic() < deadline:
        if _watchdog_lock_state(state_root, bot_id) == "free":
            try: request_path.unlink(missing_ok=True)
            except OSError: pass
            print(f"{DISPLAY_NAME}: watchdog stopped (MAREA keeps running)"); return 0
        time.sleep(0.1)
    print(f"{DISPLAY_NAME}: watchdog did not exit within {WATCHDOG_STOP_TIMEOUT_S:.0f} s; nothing was killed and the stop request remains", file=sys.stderr); return 1
def _cmd_adopt_defaults(args):
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id; probe = sup._probe_supervisor_lock(state_root, bot_id)
    if probe != "held":
        detail = "cannot verify supervisor lock" if probe == "error" else "MAREA's supervisor lock is not held"
        print(f"{DISPLAY_NAME}: adopt-defaults refused: {detail}", file=sys.stderr); return 1
    path = sup._last_start_path(state_root, bot_id)
    if path.exists(): print(f"{DISPLAY_NAME}: adopt-defaults refused: last_start.json already exists", file=sys.stderr); return 1
    ire = sup.intent_result(state_root, bot_id, retries=sup.INTENT_RETRIES)
    if ire["state"] != "missing":
        print(f"{DISPLAY_NAME}: adopt-defaults refused: owner intent is {ire['state']}"
              + (f" ({ire['detail']})" if ire["detail"] else ""), file=sys.stderr); return 1
    state = sup._read_json(sup._supervisor_state_path(state_root, bot_id))
    if isinstance(state, dict) and state.get("dry_run") is True:
        print(f"{DISPLAY_NAME}: adopt-defaults refused: saved supervisor state says dry_run", file=sys.stderr); return 1
    try:
        sup._write_intent(state_root, bot_id, "run")
        sup._atomic_json(path, {"bot_id": bot_id, "state_root": str(state_root), **PLAIN_DEFAULTS, "adopted_defaults": True, "adopted_ts_ms": int(time.time() * 1000)})
        sup._atomic_json(sup._started_marker_path(state_root, bot_id), {"ts_ms": int(time.time() * 1000)})
    except Exception as exc: print(f"{DISPLAY_NAME}: adopt-defaults failed: {exc}", file=sys.stderr); return 1
    print(f"{DISPLAY_NAME}: adopted plain default launch options for running MAREA at {state_root}"); return 0
def _worker_status_lines(state_root, bot_id):
    saved = sup._read_json(sup._supervisor_state_path(state_root, bot_id))
    saved_accounts = saved.get("accounts") if isinstance(saved, dict) else None; saved_accounts = saved_accounts if isinstance(saved_accounts, dict) else {}
    lines = []
    for account in ACCOUNT_IDS:
        kind, detail = sup._identify_worker(state_root, bot_id, account, cleanup=False)
        if kind == "ours": status, pid = "running", int(detail.pid)
        elif kind in ("unverified", "blocked"):
            record = sup._read_json(sup._account_dir(state_root, bot_id, account) / "worker.pid")
            status, pid = kind, record.get("pid") if isinstance(record, dict) else None
        else: status, pid = "dead", None
        acc = saved_accounts.get(account); acc = acc if isinstance(acc, dict) else {}
        lines.append(f"  worker {account}: status={status} pid={pid} restarts={acc.get('restarts')} last_exit={acc.get('last_exit_reason')}")
    return lines
def _cmd_status(args):
    state_root = Path(args.state_root) if args.state_root else DEFAULT_STATE_ROOT
    bot_id = args.bot_id; live, falls = watchdog_liveness(state_root, bot_id), count_falls(state_root, bot_id)
    sup_live, intent = sup._supervisor_liveness(state_root, bot_id), sup.intent_info(state_root, bot_id)
    last_missing = not sup._last_start_path(state_root, bot_id).is_file()
    payload = {"display_name": DISPLAY_NAME, "bot_id": bot_id, "state_root": str(state_root), "running": bool(live.get("running")),
               "pid": live.get("pid"), "detail": live.get("detail"), "falls": int(falls), "supervisor": sup_live,
               "intent": intent, "last_start_missing": bool(last_missing)}
    if args.json: print(json.dumps(payload, indent=2)); return 0
    print(f"{DISPLAY_NAME} watchdog (bot_id={bot_id}) running={payload['running']} "
          f"pid={payload['pid']} falls={payload['falls']} state_root={state_root}")
    print(f"  supervisor: state={sup_live.get('state')} ({sup_live.get('detail')})")
    print(f"  intent: want={intent.get('want')} id={intent.get('id')} state={intent.get('state')}")
    print(f"  watchdog: running={payload['running']}")
    print("  last_start: missing (run keep_marea_alive.py adopt-defaults)" if last_missing else "  last_start: present")
    for line in _worker_status_lines(state_root, bot_id): print(line)
    return 0
def build_parser():
    p = argparse.ArgumentParser(description=f"{DISPLAY_NAME} watchdog (starts MAREA again if it dies; no trading)")
    sub = p.add_subparsers(dest="command", required=True)
    def add_common(sp):
        sp.add_argument("--bot-id", default=BOT_ID, choices=[BOT_ID]); sp.add_argument("--state-root", default=None)
        sp.add_argument("--json", action="store_true", help=argparse.SUPPRESS)
    sp_start = sub.add_parser("start", help="Start the detached watchdog")
    add_common(sp_start); sp_start.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
    for name, text in (("stop", "Stop only the watchdog (MAREA keeps running)"), ("status", "Show watchdog, MAREA and fall state"),
                       ("adopt-defaults", "Declare that a running MAREA started by an older version used plain options")):
        add_common(sub.add_parser(name, help=text))
    sp_run = sub.add_parser("run", help=argparse.SUPPRESS)
    add_common(sp_run); sp_run.add_argument("--interval", type=float, default=DEFAULT_INTERVAL_S)
    return p
def main(argv=None):
    args = build_parser().parse_args(argv)
    return {"start": _cmd_start, "stop": _cmd_stop, "status": _cmd_status, "adopt-defaults": _cmd_adopt_defaults,
            "run": _cmd_run}.get(args.command, lambda _: 2)(args)
if __name__ == "__main__":
    raise SystemExit(main())
