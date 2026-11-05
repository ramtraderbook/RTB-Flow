#!/usr/bin/env python
"""Read-only health snapshot of the RTB-Flow supervisor and backend.

Purpose
-------
Capture a point-in-time health snapshot of the running supervisor stack
(supervisor + uvicorn backend + recorders + frontend) WITHOUT perturbing it.
Designed to be run on a schedule (e.g. hourly) to build a timeline that can
be aggregated into a diagnostic report.

Safety contract (INVIOLABLE)
----------------------------
* Only HTTP GET requests, and only against an explicit allowlist of read-only
  endpoints. It NEVER issues POST/DELETE, never starts/stops recorders, never
  restarts anything, never kills a process.
* The only filesystem writes are inside the monitoring output directory
  (``tmp/health_monitor`` by default). It reads logs and the supervisor state
  file; it never mutates them.
* Log files are read incrementally by byte offset (state kept in the monitor
  dir) so repeated runs are cheap. On rotation (RotatingFileHandler renames the
  live file) it makes a BEST-EFFORT drain of the just-rotated ``.1`` tail; a
  burst that both rotates and regrows past the prior offset within one interval
  can still skip lines — this is a sampling tool, not an audit log.

Usage
-----
    python scripts/supervisor_healthcheck.py               # one snapshot
    python scripts/supervisor_healthcheck.py --report      # aggregate timeline
    python scripts/supervisor_healthcheck.py --root <path> --out <dir>

Thresholds mirrored from backend/api/routes.py:157-186 (health verdict) and
scripts/supervisor.py restart/cooldown constants, so a snapshot can be read
against the same numbers the supervisor itself uses.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess

CREATE_NO_WINDOW = 0x08000000  # evita que cada sonda abra una consola en Windows
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    from scripts.recorder_status import uninitialized_recorder_status
except ModuleNotFoundError:  # Ejecución directa: python scripts/<comando>.py
    from recorder_status import uninitialized_recorder_status

# ── Health thresholds the backend uses to build issues[] (routes.py:157-186) ──
TH_EVENTLOOP_LAG_MS = 5000.0
TH_SCHEDULER_STALE_S = 10.0
TH_AGGTRADE_STALE_MS = 15000.0
TH_QUEUE_DROP_PCT = 10.0
# ── Supervisor reaction constants (supervisor.py) ──
SUP_DEGRADED_RESTART_CYCLES = 3       # 3 consecutive degraded → restart backend
SUP_RECORDER_RESTART_FAILS = 2        # 2 consecutive recorder status fails → restart
SUP_HEALTH_INTERVAL_S = 30

API_BASE = "http://localhost:8000/api"
# GET-only, side-effect-free endpoints. Do NOT add any mutating route here.
READ_ENDPOINTS = {
    "hot_path": "/health/hot-path",
    "scheduler": "/scheduler/stats",
    "recorder_hf": "/recorder/depth-hf/status",
    "recorder_l2": "/recorder/depth-l2-raw/status",
    "telemetry": "/telemetry?limit=1",
    "freshness": "/freshness/health",
    "signals": "/signals/health",
}

# ── Log line patterns (supervisor.log; format: "TS UTC | LEVEL | message") ──
LOG_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) UTC \| (\w+)\s+\| (.*)$"
)
LAG_RE = re.compile(r"Event loop lag: ([\d.]+)ms")
STALE_RE = re.compile(r"Scheduler stale: ([\d.]+)s")

# substring → counter key (case-insensitive) for per-interval event counts.
# Wording verified against scripts/supervisor.py log strings. Some events emit
# two distinct lines; patterns are chosen so each real occurrence maps once.
EVENT_PATTERNS = {
    # only the periodic "(N/3)" lines, NOT the "3 veces seguidas" trigger line,
    # so a degraded-restart is not double-counted as a degraded tick.
    "hot path degradado (": "hot_path_degraded",
    "3 veces seguidas": "degraded_restart_triggered",
    "timeout en status check": "recorder_status_timeout",
    "reiniciando recorder": "recorder_restart",            # restart por timeout
    "consecutivos) — reiniciando": "recorder_restart",     # restart por running=false
    "backend no responde (": "backend_no_response_wait",
    "declarado muerto": "backend_declared_dead",           # backoff-ceiling → dead
    "declarado caído": "backend_declared_dead",            # puerto libre → crash inmediato
    "reiniciado exitosamente": "backend_restarted",
    "reinicio fallido": "backend_restart_failed",          # cold-start >30s
    "reinicio del backend fallido": "backend_restart_failed",  # confirm_stop abort → restart falla
    "múltiples reinicios detectados": "cooldown_alert",
    "huérfano detectado": "orphan_backend_killed",
    "huérfanos": "orphan_cleanup",
    "writer marker stale": "writer_marker_stale",
    "abortando teardown destructivo": "confirm_stop_abort",   # path shutdown
    "abortando reinicio destructivo": "confirm_stop_abort",   # path restart (24/7)
    "lifecycle blocked": "lifecycle_blocked",
    "startup blocked": "startup_blocked",
}

# backend.log is free-form (uvicorn/app); keyword counting only.
BACKEND_KEYWORDS = {
    "traceback": "tracebacks",
    "error": "error_lines",
    "critical": "critical_lines",
    "reconnect": "ws_reconnect_mentions",
    "reconect": "ws_reconnect_mentions",
    "disconnect": "ws_disconnect_mentions",
    "desconect": "ws_disconnect_mentions",
}


def _now():
    return datetime.now(timezone.utc)


def http_get_json(path: str, timeout: float = 6.0):
    """GET a read-only endpoint. Returns (data, error). Never raises."""
    url = API_BASE + path
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            code = resp.getcode()
        try:
            return {"http": code, "data": json.loads(raw)}, None
        except json.JSONDecodeError:
            return {"http": code, "raw": raw[:2000]}, None
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", errors="replace")[:500]
        except Exception:  # noqa: BLE001
            pass
        result = {"http": e.code, "body": body}
        try:
            state = uninitialized_recorder_status(path, e.code, json.loads(body))
        except (ValueError, TypeError):
            state = None
        if state is not None:
            result["data"] = state
        # El estado aclaratorio NO oculta el error HTTP del diagnóstico.
        return result, f"HTTP {e.code}"
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return None, f"unreachable: {e}"
    except Exception as e:  # noqa: BLE001 — a torn read must never abort the snapshot
        return None, f"error: {type(e).__name__}: {e}"


def read_state_file(root: Path):
    p = root / "logs" / "supervisor_state.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8", errors="replace"))
    except Exception as e:  # noqa: BLE001
        return {"_error": f"{e}"}
    if not isinstance(data, dict):  # corrupt-but-valid JSON (null/list/scalar)
        return {"_error": f"unexpected shape: {type(data).__name__}"}
    return data


def incremental_read(log_path: Path, offsets: dict):
    """Read bytes appended since the last snapshot; best-effort across rotation.

    RotatingFileHandler rotates by RENAME (``<log>`` → ``<log>.1``) and opens a
    fresh empty ``<log>``. The tail written to the old file between our last
    offset and the rollover then lives only in ``<log>.1`` — so on a detected
    rotation we drain that backup first, then read the new file from 0. The
    stored offset is bytes actually consumed (not ``stat()``), so an append
    racing our read is not double-counted on the next run.
    """
    key = str(log_path)
    prev = offsets.get(key, {})
    prev_off = prev.get("offset", 0)
    prev_size = prev.get("size", 0)
    try:
        size = log_path.stat().st_size
    except OSError as e:
        return [], {"error": f"{e}"}

    rotated = size < prev_size or prev_off > size  # shrank/truncated → rotated
    lines: list[str] = []
    drained = 0
    if rotated:
        rolled = log_path.with_name(log_path.name + ".1")
        try:
            if rolled.exists():
                with open(rolled, "rb") as f:
                    f.seek(min(prev_off, rolled.stat().st_size))
                    tail = f.read()
                drained = len(tail)
                lines.extend(tail.decode("utf-8", errors="replace").splitlines())
        except OSError:
            pass  # best-effort; a missing/locked backup is not fatal
        start = 0
    else:
        start = prev_off

    try:
        with open(log_path, "rb") as f:
            f.seek(start)
            chunk = f.read()
    except OSError as e:
        return [], {"error": f"{e}"}
    new_off = start + len(chunk)
    offsets[key] = {"offset": new_off, "size": new_off}
    lines.extend(chunk.decode("utf-8", errors="replace").splitlines())
    return lines, {"rotated": rotated, "bytes_read": len(chunk) + drained,
                   "from": start, "to": new_off, "first_sample": prev_off == 0}


def parse_supervisor_lines(lines):
    counters = {v: 0 for v in EVENT_PATTERNS.values()}
    levels = {"WARNING": 0, "ERROR": 0, "DEBUG": 0, "INFO": 0}
    lags, stales = [], []
    samples = {"errors": [], "warnings": []}
    for ln in lines:
        m = LOG_LINE_RE.match(ln)
        if m:
            lvl = m.group(2)
            levels[lvl] = levels.get(lvl, 0) + 1
            msg = m.group(3)
            if lvl == "ERROR" and len(samples["errors"]) < 15:
                samples["errors"].append(f"{m.group(1)} | {msg}")
            elif lvl == "WARNING" and len(samples["warnings"]) < 15:
                samples["warnings"].append(f"{m.group(1)} | {msg}")
        low = ln.lower()
        for sub, key in EVENT_PATTERNS.items():
            if sub in low:
                counters[key] += 1
        mm = LAG_RE.search(ln)
        if mm:
            lags.append(float(mm.group(1)))
        ms = STALE_RE.search(ln)
        if ms:
            stales.append(float(ms.group(1)))
    return {
        "counters": counters,
        "levels": levels,
        "event_loop_lag_ms": {
            "count": len(lags), "max": max(lags) if lags else None,
            "over_threshold": sum(1 for x in lags if x > TH_EVENTLOOP_LAG_MS),
            "values": lags,
        },
        "scheduler_stale_s": {
            "count": len(stales), "max": max(stales) if stales else None,
            "over_threshold": sum(1 for x in stales if x > TH_SCHEDULER_STALE_S),
            "values": stales,
        },
        "samples": samples,
    }


def parse_backend_lines(lines):
    counters = {v: 0 for v in BACKEND_KEYWORDS.values()}
    err_samples = []
    for ln in lines:
        low = ln.lower()
        for sub, key in BACKEND_KEYWORDS.items():
            if sub in low:
                counters[key] += 1
        if ("error" in low or "traceback" in low) and len(err_samples) < 15:
            err_samples.append(ln[:300])
    return {"counters": counters, "line_count": len(lines),
            "error_samples": err_samples}


def process_metrics():
    """python + node process RSS/CPU via PowerShell. Read-only enumeration."""
    ps = (
        "$ErrorActionPreference='SilentlyContinue';"
        "$cim = Get-CimInstance Win32_Process -Filter "
        "\"Name='python.exe' OR Name='pythonw.exe' OR Name='node.exe'\";"
        "$out = foreach ($p in $cim) {"
        "  $proc = Get-Process -Id $p.ProcessId -ErrorAction SilentlyContinue;"
        "  [pscustomobject]@{"
        "    pid=$p.ProcessId; name=$p.Name;"
        "    rss_mb=[math]::Round($p.WorkingSetSize/1MB,1);"
        "    cpu_s=if($proc){[math]::Round($proc.CPU,1)}else{$null};"
        "    is_backend=([bool]($p.CommandLine -match 'backend.main:app'))"
        "  }"
        "};"
        "$out | ConvertTo-Json -Compress -Depth 3"
    )
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=45,
            creationflags=CREATE_NO_WINDOW,
        )
        if r.returncode != 0:
            return {"error": f"powershell rc={r.returncode}: "
                             f"{(r.stderr or '').strip()[:200]}"}
        # ConvertTo-Json of a single object → dict; of an empty pipeline → "null".
        data = json.loads(r.stdout) if r.stdout.strip() else []
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):  # "null"/scalar when no proc matched
            data = []
    except Exception as e:  # noqa: BLE001
        return {"error": f"{e}"}
    py = [p for p in data if p.get("name", "").startswith("python")]
    node = [p for p in data if p.get("name") == "node.exe"]
    backend = next((p for p in py if p.get("is_backend")), None)
    return {
        "backend": backend,
        "python_count": len(py),
        "node_count": len(node),
        "node_total_rss_mb": round(sum(p.get("rss_mb") or 0 for p in node), 1),
        "node_busy": sorted(
            [p for p in node if (p.get("cpu_s") or 0) > 30],
            key=lambda p: p.get("cpu_s") or 0, reverse=True,
        )[:10],
        "python_all": py,
    }


def disk_and_data(root: Path):
    out = {}
    try:
        import shutil
        du = shutil.disk_usage(str(root))
        out["disk_free_gb"] = round(du.free / 1e9, 1)
        out["disk_total_gb"] = round(du.total / 1e9, 1)
        out["disk_used_pct"] = round(100 * du.used / du.total, 1)
    except Exception as e:  # noqa: BLE001
        out["disk_error"] = f"{e}"

    def dir_size_mb(p: Path):
        try:
            total = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
            return round(total / 1e6, 1)
        except Exception:  # noqa: BLE001
            return None

    data = root / "data" / "btcusdt"
    out["l2_raw_mb"] = dir_size_mb(data / "depth_l2_raw")
    out["depth_snapshots_mb"] = dir_size_mb(data / "depth_snapshots")
    return out


def build_snapshot(root: Path, offsets: dict):
    now = _now()
    endpoints = {}
    errors = {}
    for name, path in READ_ENDPOINTS.items():
        data, err = http_get_json(path)
        endpoints[name] = data
        if err:
            errors[name] = err

    # distilled health verdict
    hp = (endpoints.get("hot_path") or {}).get("data") or {}
    if not isinstance(hp, dict):  # non-dict JSON (list/scalar) → treat as empty
        hp = {}
    health = {
        "reachable": "hot_path" not in errors,
        "healthy": hp.get("healthy"),
        "status": hp.get("status"),
        "reason": hp.get("reason"),
        "issues": hp.get("issues"),
        "eventloop_lag_ms": (hp.get("eventloop") or {}).get("current_lag_ms"),
        "eventloop_running": (hp.get("eventloop") or {}).get("running"),
        "scheduler_age_s": (hp.get("scheduler") or {}).get("last_cycle_age_s")
        if isinstance(hp.get("scheduler"), dict) else None,
        "aggtrade_age_ms": hp.get("aggtrade_age_ms"),
        "ws": hp.get("websocket"),
        "broadcast_queue": hp.get("broadcast_queue"),
        "write_queue": hp.get("write_queue"),
    }

    sup_lines, sup_meta = incremental_read(root / "logs" / "supervisor.log", offsets)
    be_lines, be_meta = incremental_read(root / "logs" / "backend.log", offsets)

    l2 = (endpoints.get("recorder_l2") or {}).get("data") or {}
    l2_cfg = (l2.get("config") or {}) if isinstance(l2, dict) else {}

    snapshot = {
        "stamp": now.strftime("%Y%m%dT%H%M%SZ"),
        "wall_utc": now.isoformat(),
        "health": health,
        "scheduler": (endpoints.get("scheduler") or {}).get("data"),
        "recorder_hf": (endpoints.get("recorder_hf") or {}).get("data"),
        "recorder_l2": l2,
        "l2_checkpoint_interval_s": l2_cfg.get("checkpoint_interval_s"),
        "supervisor_state": read_state_file(root),
        "supervisor_log": {**parse_supervisor_lines(sup_lines), "_meta": sup_meta},
        "backend_log": {**parse_backend_lines(be_lines), "_meta": be_meta},
        "processes": process_metrics(),
        "disk": disk_and_data(root),
        "endpoint_errors": errors,
        "thresholds": {
            "eventloop_lag_ms": TH_EVENTLOOP_LAG_MS,
            "scheduler_stale_s": TH_SCHEDULER_STALE_S,
            "aggtrade_stale_ms": TH_AGGTRADE_STALE_MS,
            "queue_drop_pct": TH_QUEUE_DROP_PCT,
            "l2_checkpoint_expected_s": 5.0,
        },
    }
    return snapshot


def timeline_row(snap: dict):
    """Compact single-line record appended to timeline.jsonl for aggregation."""
    h = snap["health"]
    st = snap.get("supervisor_state", {})
    sl = snap["supervisor_log"]
    procs = snap.get("processes", {})
    be = (procs or {}).get("backend") or {}
    return {
        "stamp": snap["stamp"],
        "wall_utc": snap["wall_utc"],
        # first run reads the WHOLE log → its "ev" counts are history, not one
        # interval; cmd_report excludes these rows from event aggregation.
        "first_sample": snap["supervisor_log"]["_meta"].get("first_sample"),
        "reachable": h["reachable"],
        "healthy": h["healthy"],
        "issues": h["issues"],
        "eventloop_lag_ms": h["eventloop_lag_ms"],
        "scheduler_age_s": h["scheduler_age_s"],
        "ws_connected": (h.get("ws") or {}).get("connected")
        if isinstance(h.get("ws"), dict) else None,
        "restart_count": st.get("restart_count"),
        "cooldown_count": st.get("cooldown_count"),
        "last_restart_reason": st.get("last_restart_reason"),
        "backend_rss_mb": be.get("rss_mb"),
        "node_count": procs.get("node_count"),
        "l2_checkpoint_interval_s": snap.get("l2_checkpoint_interval_s"),
        "log_lag_max_ms": sl["event_loop_lag_ms"]["max"],
        "log_stale_max_s": sl["scheduler_stale_s"]["max"],
        "ev": sl["counters"],
        "lvl": sl["levels"],
        "disk_free_gb": (snap.get("disk") or {}).get("disk_free_gb"),
        "l2_raw_mb": (snap.get("disk") or {}).get("l2_raw_mb"),
    }


def human_summary(snap: dict, prev_row: dict | None):
    h = snap["health"]
    sl = snap["supervisor_log"]
    procs = snap.get("processes", {})
    be = (procs or {}).get("backend") or {}
    lines = []
    lines.append(f"── Snapshot {snap['stamp']} ─────────────────────────")
    if not h["reachable"]:
        lines.append("  ⚠️  BACKEND NO ALCANZABLE (puerto 8000 sin respuesta)")
    else:
        flag = "🟢" if h["healthy"] else "🔴"
        lines.append(f"  {flag} healthy={h['healthy']} status={h['status']} "
                     f"reason={h['reason']}")
        if h["issues"]:
            lines.append(f"     issues: {h['issues']}")
        lines.append(f"  event-loop lag: {h['eventloop_lag_ms']}ms "
                     f"(umbral {TH_EVENTLOOP_LAG_MS}) · "
                     f"scheduler age: {h['scheduler_age_s']}s "
                     f"(umbral {TH_SCHEDULER_STALE_S})")
        ws = h.get("ws") if isinstance(h.get("ws"), dict) else {}
        lines.append(f"  WS connected: {ws.get('connected')} · "
                     f"aggTrade age: {h['aggtrade_age_ms']}ms")
    st = snap.get("supervisor_state", {})
    lines.append(f"  reinicios(persistidos)={st.get('restart_count')} "
                 f"cooldowns={st.get('cooldown_count')} "
                 f"last_reason={st.get('last_restart_reason')}")
    lines.append(f"  backend RSS={be.get('rss_mb')}MB cpu={be.get('cpu_s')}s · "
                 f"node procs={procs.get('node_count')} "
                 f"(RSS total {procs.get('node_total_rss_mb')}MB)")
    lines.append(f"  L2 checkpoint interval={snap.get('l2_checkpoint_interval_s')}s "
                 f"(esperado 5.0)")
    ev = {k: v for k, v in sl["counters"].items() if v}
    lines.append(f"  eventos supervisor.log (este intervalo): {ev or 'ninguno'}")
    lines.append(f"     lag max={sl['event_loop_lag_ms']['max']}ms "
                 f"stale max={sl['scheduler_stale_s']['max']}s "
                 f"WARN={sl['levels'].get('WARNING')} ERR={sl['levels'].get('ERROR')}")
    disk = snap.get("disk", {})
    lines.append(f"  disco libre={disk.get('disk_free_gb')}GB · "
                 f"L2 raw={disk.get('l2_raw_mb')}MB · "
                 f"snapshots={disk.get('depth_snapshots_mb')}MB")
    if prev_row and st.get("restart_count") is not None:
        d = (st.get("restart_count") or 0) - (prev_row.get("restart_count") or 0)
        if d:
            lines.append(f"  ⚠️  Δ reinicios vs snapshot previo: {d:+d}")
    return "\n".join(lines)


def _atomic_write(path: Path, text: str):
    """Write via temp+replace so a crash can't leave a truncated file."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def cmd_snapshot(root: Path, out: Path):
    try:
        out.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"No se pudo crear el dir de salida {out}: {e}", file=sys.stderr)
        return 2
    off_path = out / "_offsets.json"
    try:
        offsets = json.loads(off_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        offsets = {}
    tl_path = out / "timeline.jsonl"
    prev_row = None
    if tl_path.exists():
        try:
            last = tl_path.read_text(encoding="utf-8").strip().splitlines()[-1]
            prev_row = json.loads(last)
        except Exception:  # noqa: BLE001
            prev_row = None

    snap = build_snapshot(root, offsets)
    snap_path = out / f"snapshot_{snap['stamp']}.json"
    snap_path.write_text(json.dumps(snap, indent=2, ensure_ascii=False),
                         encoding="utf-8")
    row = timeline_row(snap)
    with open(tl_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    # Advance offsets LAST and atomically: if we die mid-run the worst case is
    # re-reading a slice next time (harmless dup), never skipping lines.
    _atomic_write(off_path, json.dumps(offsets, indent=2))
    print(human_summary(snap, prev_row))
    print(f"\n  → {snap_path}")
    return 0


def cmd_report(out: Path):
    tl_path = out / "timeline.jsonl"
    if not tl_path.exists():
        print("No hay timeline.jsonl todavía.")
        return 1
    rows = []
    for l in tl_path.read_text(encoding="utf-8").splitlines():
        if not l.strip():
            continue
        try:
            rows.append(json.loads(l))
        except json.JSONDecodeError:
            continue  # skip a torn/partial line instead of aborting the report
    if not rows:
        print("timeline vacío.")
        return 1

    def series(key):
        return [r.get(key) for r in rows if r.get(key) is not None]

    lags = series("eventloop_lag_ms")
    ages = series("scheduler_age_s")
    rss = series("backend_rss_mb")
    nodes = series("node_count")
    unhealthy = [r for r in rows if r.get("healthy") is False]
    unreachable = [r for r in rows if r.get("reachable") is False]
    restarts_first = rows[0].get("restart_count")
    restarts_last = rows[-1].get("restart_count")
    agg_ev = {}
    skipped_first = 0
    for r in rows:
        if r.get("first_sample"):  # whole-log read, not one interval
            skipped_first += 1
            continue
        for k, v in (r.get("ev") or {}).items():
            agg_ev[k] = agg_ev.get(k, 0) + (v or 0)

    print("═══ REPORTE AGREGADO — monitoreo supervisor ═══")
    print(f"snapshots: {len(rows)}  ({rows[0]['wall_utc']} → {rows[-1]['wall_utc']})")
    print(f"reinicios persistidos: {restarts_first} → {restarts_last} "
          f"(Δ {(restarts_last or 0) - (restarts_first or 0)})")
    print(f"snapshots unhealthy: {len(unhealthy)} · unreachable: {len(unreachable)}")
    if lags:
        print(f"event-loop lag (health): min={min(lags)} max={max(lags)} "
              f"avg={round(sum(lags)/len(lags),1)}ms")
    if ages:
        print(f"scheduler age (health): min={min(ages)} max={max(ages)} "
              f"avg={round(sum(ages)/len(ages),2)}s")
    if rss:
        print(f"backend RSS: min={min(rss)} max={max(rss)} "
              f"first={rss[0]} last={rss[-1]}MB (Δ {round(rss[-1]-rss[0],1)})")
    if nodes:
        print(f"node procs: min={min(nodes)} max={max(nodes)} last={nodes[-1]}")
    print(f"checkpoint interval visto: "
          f"{sorted(set(series('l2_checkpoint_interval_s')))}")
    print(f"eventos por-intervalo supervisor.log "
          f"(excluye {skipped_first} snapshot(s) de primer-lectura): "
          f"{ {k: v for k, v in agg_ev.items() if v} }")
    return 0


def main(argv=None):
    # Emoji in the summary would raise UnicodeEncodeError under a cp1252 console
    # when stdout is redirected (e.g. a scheduled task) → exit != 0 despite the
    # files being written. Force UTF-8 so scheduled runs report success.
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — older/odd streams: leave as-is
        pass
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default=r"C:\Users\ramir\Desktop\RTB-Flow-v1.0",
                    help="Repo root (donde viven logs/ y data/).")
    ap.add_argument("--out", default=None,
                    help="Dir de salida (default <root>/tmp/health_monitor).")
    ap.add_argument("--report", action="store_true",
                    help="Agregar el timeline en vez de tomar un snapshot.")
    args = ap.parse_args(argv)
    root = Path(args.root)
    out = Path(args.out) if args.out else root / "tmp" / "health_monitor"
    if args.report:
        return cmd_report(out)
    return cmd_snapshot(root, out)


if __name__ == "__main__":
    sys.exit(main())
