#!/usr/bin/env python3
"""Supervisor para RTB-Flow v1.0.

Mantiene el backend FastAPI, el frontend Vite y el DepthHFRecorder corriendo
24/7 con reinicio automático del backend y protección anti-loop.

Comportamiento del frontend:
  - Se arranca UNA VEZ al inicio (si el puerto 5173 no está ocupado).
  - Si se cae, NO se reinicia automáticamente (no es crítico).
  - Logs en logs/frontend.log (overwrite en cada arranque).

Uso:
  python scripts/supervisor.py start              # Foreground (Ctrl+C para detener)
  python scripts/supervisor.py start --daemon     # Background (Windows)
  python scripts/supervisor.py status             # Estado actual
  python scripts/supervisor.py log [--lines N]    # Ver log (default 50 líneas)
  python scripts/supervisor.py stop               # Detener todo
"""
from __future__ import annotations

import argparse
import io
import json
import logging
import logging.handlers
import os
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# ── Forzar UTF-8 en stdout/stderr (Windows) ────────────────────────────────
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

try:
    import requests
except ImportError:
    print("Error: instala 'requests' → pip install requests")
    sys.exit(1)

# ── Paths ───────────────────────────────────────────────────────────────────
ROOT_DIR = Path(__file__).resolve().parent.parent
LOGS_DIR = ROOT_DIR / "logs"
LOG_PATH = LOGS_DIR / "supervisor.log"
BACKEND_LOG_PATH = LOGS_DIR / "backend.log"
FRONTEND_LOG_PATH = LOGS_DIR / "frontend.log"
STATE_PATH = LOGS_DIR / "supervisor_state.json"
FRONTEND_DIR = ROOT_DIR / "frontend"

# ── Constantes ──────────────────────────────────────────────────────────────
BASE_URL = "http://localhost:8000/api"
HEALTH_INTERVAL_S = 30       # segundos entre health checks
HEALTH_TIMEOUT_S = 5         # timeout HTTP para el health check
BACKEND_STARTUP_WAIT_S = 30  # tiempo máximo esperando que el backend arranque
RECORDER_WARM_WAIT_S = 10    # espera tras arranque (conexiones WS de Binance)
RECORDER_RETRY_COUNT = 3     # intentos para iniciar el recorder
RECORDER_RETRY_WAIT_S = 5    # segundos entre intentos del recorder
COOLDOWN_RESTARTS = 3        # número de reinicios que activa cooldown
COOLDOWN_WINDOW_S = 600      # ventana deslizante (10 min)
COOLDOWN_DURATION_S = 1800   # duración del cooldown (30 min)
STATUS_LOG_INTERVAL_S = 7200 # log de estado cada 2 horas
PORT_KILL_WAIT_S = 3         # espera tras matar proceso en puerto 8000

# Windows process creation flags
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200

# ── Logger (módulo-nivel, handlers añadidos sólo en foreground start) ───────
logger = logging.getLogger("supervisor")


def _setup_logging() -> None:
    """Configura file handler + stdout handler. Solo se llama en modo foreground."""
    LOGS_DIR.mkdir(exist_ok=True)
    logger.setLevel(logging.DEBUG)

    fmt = logging.Formatter(
        fmt="%(asctime)s UTC | %(levelname)-7s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    fmt.converter = time.gmtime  # timestamps en UTC

    fh = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)


# ── State ───────────────────────────────────────────────────────────────────
def _load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "supervisor_pid": None,
        "started_at": None,
        "backend_pid": None,
        "frontend_pid": None,
        "restart_count": 0,
        "last_restart": None,
        "restart_timestamps": [],
        "cooldown_count": 0,
        "in_cooldown": False,
        "cooldown_until": None,
    }


def _save_state(state: dict) -> None:
    LOGS_DIR.mkdir(exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ── HTTP helpers ─────────────────────────────────────────────────────────────
def _get(path: str, timeout: float = HEALTH_TIMEOUT_S) -> dict | None:
    """GET al backend. Retorna dict de respuesta o None si no disponible."""
    try:
        r = requests.get(f"{BASE_URL}{path}", timeout=timeout)
        if r.status_code < 500:
            return r.json() if r.content else {}
    except Exception:
        pass
    return None


def _post(path: str, timeout: float = 15.0) -> tuple[int, dict | None]:
    """POST al backend. Retorna (status_code, json_body) o (0, None) si falla."""
    try:
        r = requests.post(f"{BASE_URL}{path}", timeout=timeout)
        body = r.json() if r.content else {}
        return r.status_code, body
    except Exception:
        return 0, None


# ── Process helpers ──────────────────────────────────────────────────────────
def _pid_alive(pid: int) -> bool:
    """Verifica si un PID está vivo en Windows."""
    try:
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, timeout=10,
        )
        return str(pid) in result.stdout
    except Exception:
        return False


def _kill_pid(pid: int) -> None:
    """Mata un proceso por PID (taskkill /F)."""
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/F"],
            capture_output=True, timeout=10,
        )
    except Exception:
        pass


def _get_pid_from_port(port: int) -> int | None:
    """Obtiene el PID del proceso en LISTENING en el puerto dado (sin matarlo)."""
    try:
        result = subprocess.run(
            ["netstat", "-ano"],
            capture_output=True, text=True, timeout=10,
        )
        for line in result.stdout.splitlines():
            if f":{port}" in line and "LISTENING" in line:
                parts = line.split()
                if parts:
                    try:
                        pid = int(parts[-1])
                        if pid > 4:
                            return pid
                    except ValueError:
                        pass
    except Exception:
        pass
    return None


def _kill_port(port: int) -> int | None:
    """Mata el proceso en LISTENING en el puerto dado. Retorna PID si mató, None si no."""
    pid = _get_pid_from_port(port)
    if pid:
        _kill_pid(pid)
    return pid


def _start_uvicorn() -> subprocess.Popen:
    """Lanza uvicorn como proceso hijo. Logs del backend van a logs/backend.log."""
    LOGS_DIR.mkdir(exist_ok=True)
    backend_log = open(BACKEND_LOG_PATH, "a", encoding="utf-8")
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "backend.main:app",
            "--host", "0.0.0.0", "--port", "8000",
        ],
        cwd=str(ROOT_DIR),
        stdout=backend_log,
        stderr=backend_log,
    )
    return proc


def _start_frontend() -> subprocess.Popen | None:
    """Lanza `npm run dev` desde frontend/. Logs sobreescriben logs/frontend.log.

    Retorna el Popen si arrancó, None si npm no está disponible o falló.
    """
    if not FRONTEND_DIR.exists():
        logger.warning("Frontend: directorio '%s' no encontrado — omitiendo", FRONTEND_DIR)
        return None
    LOGS_DIR.mkdir(exist_ok=True)
    try:
        frontend_log = open(FRONTEND_LOG_PATH, "w", encoding="utf-8")  # overwrite
        proc = subprocess.Popen(
            ["npm", "run", "dev"],
            cwd=str(FRONTEND_DIR),
            stdout=frontend_log,
            stderr=frontend_log,
            shell=True,  # necesario en Windows para encontrar npm en PATH
        )
        return proc
    except Exception as exc:
        logger.warning("Frontend: error al lanzar npm run dev — %s", exc)
        return None


# ── Core supervisor logic ────────────────────────────────────────────────────
def _wait_for_backend(max_wait_s: float = BACKEND_STARTUP_WAIT_S) -> bool:
    """Polling hasta que el backend responda o se agote el tiempo."""
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        if _get("/recorder/depth-hf/status") is not None:
            return True
        time.sleep(2)
    return False


def _ensure_recorder(state: dict) -> bool:
    """Inicia el HFRecorder si no está corriendo. Reintenta hasta RECORDER_RETRY_COUNT veces."""
    for attempt in range(1, RECORDER_RETRY_COUNT + 1):
        data = _get("/recorder/depth-hf/status")
        if data is None:
            logger.warning(
                "HFRecorder: backend no disponible (intento %d/%d)", attempt, RECORDER_RETRY_COUNT
            )
            if attempt < RECORDER_RETRY_COUNT:
                time.sleep(RECORDER_RETRY_WAIT_S)
            continue

        if data.get("running"):
            if attempt == 1:
                logger.info("HFRecorder: ya está grabando")
            return True

        code, _ = _post("/recorder/depth-hf/start")
        if code == 200:
            logger.info("HFRecorder: iniciado exitosamente")
            return True
        elif code == 409:
            logger.info("HFRecorder: ya estaba activo (409)")
            return True
        else:
            logger.warning(
                "HFRecorder: fallo al iniciar (HTTP %d, intento %d/%d)",
                code, attempt, RECORDER_RETRY_COUNT,
            )
            if attempt < RECORDER_RETRY_COUNT:
                time.sleep(RECORDER_RETRY_WAIT_S)

    logger.error("HFRecorder: no se pudo iniciar después de %d intentos", RECORDER_RETRY_COUNT)
    return False


def _ensure_frontend(state: dict) -> None:
    """Arranca el frontend si el puerto 5173 no está ocupado.

    Solo se llama una vez al inicio. No se reinicia si se cae.
    """
    existing_pid = _get_pid_from_port(5173)
    if existing_pid:
        state["frontend_pid"] = existing_pid
        logger.info("Frontend: ya corriendo en puerto 5173 (PID %d) — no se arranca de nuevo", existing_pid)
        return

    logger.info("Frontend: arrancando npm run dev (logs en %s)...", FRONTEND_LOG_PATH.name)
    proc = _start_frontend()
    if proc:
        state["frontend_pid"] = proc.pid
        logger.info("Frontend: lanzado (PID %d) → http://localhost:5173", proc.pid)
    else:
        state["frontend_pid"] = None
        logger.warning("Frontend: no se pudo arrancar (no crítico — backend y recorder siguen activos)")


def _restart_backend(state: dict) -> bool:
    """Ciclo completo: matar → esperar → lanzar → verificar. Retorna True si el backend responde."""
    logger.info("Iniciando secuencia de reinicio del backend...")

    # Matar proceso en el puerto 8000
    killed_pid = _kill_port(8000)
    if killed_pid:
        logger.info("Proceso en puerto 8000 (PID %d) terminado", killed_pid)

    # También matar el PID rastreado si es diferente
    tracked_pid = state.get("backend_pid")
    if tracked_pid and tracked_pid != killed_pid and _pid_alive(tracked_pid):
        _kill_pid(tracked_pid)
        logger.info("Proceso backend rastreado (PID %d) terminado", tracked_pid)

    time.sleep(PORT_KILL_WAIT_S)

    # Lanzar nuevo uvicorn
    logger.info("Lanzando uvicorn (logs en %s)...", BACKEND_LOG_PATH.name)
    proc = _start_uvicorn()
    state["backend_pid"] = proc.pid
    logger.info("Uvicorn lanzado (PID %d)", proc.pid)

    # Esperar a que responda
    if not _wait_for_backend(BACKEND_STARTUP_WAIT_S):
        logger.error("Backend no respondió en %ds — reinicio fallido", BACKEND_STARTUP_WAIT_S)
        state["backend_pid"] = None
        return False

    logger.info(
        "Backend responde OK — esperando %ds para conexiones WS de Binance...",
        RECORDER_WARM_WAIT_S,
    )
    time.sleep(RECORDER_WARM_WAIT_S)
    return True


def _check_and_update_cooldown(state: dict) -> tuple[bool, float]:
    """Verifica cooldown activo o si debemos activarlo.

    Retorna (in_cooldown, seconds_remaining).
    """
    now = time.time()

    # ¿Ya estamos en cooldown?
    if state.get("in_cooldown") and state.get("cooldown_until"):
        try:
            until_ts = datetime.fromisoformat(state["cooldown_until"]).timestamp()
            if now < until_ts:
                return True, until_ts - now
            # Cooldown expiró
            state["in_cooldown"] = False
            state["cooldown_until"] = None
            state["restart_timestamps"] = []
            logger.info("Cooldown terminado — reanudando operación normal")
            _save_state(state)
        except Exception:
            pass
        return False, 0.0

    # ¿Hay que activar cooldown?
    window_start = now - COOLDOWN_WINDOW_S
    recent = [ts for ts in state.get("restart_timestamps", []) if ts > window_start]
    state["restart_timestamps"] = recent  # limpiar timestamps viejos

    if len(recent) >= COOLDOWN_RESTARTS:
        state["in_cooldown"] = True
        state["cooldown_count"] = state.get("cooldown_count", 0) + 1
        until_dt = datetime.fromtimestamp(now + COOLDOWN_DURATION_S, tz=timezone.utc)
        state["cooldown_until"] = until_dt.isoformat(timespec="seconds")
        logger.warning(
            "ALERTA: Múltiples reinicios detectados (%d en últimos %d min). "
            "Backend inestable. Cooldown %d min.",
            len(recent),
            COOLDOWN_WINDOW_S // 60,
            COOLDOWN_DURATION_S // 60,
        )
        _save_state(state)
        return True, float(COOLDOWN_DURATION_S)

    return False, 0.0


def _log_periodic_status(state: dict) -> None:
    """Log de estado compacto cada STATUS_LOG_INTERVAL_S segundos."""
    data = _get("/recorder/depth-hf/status", timeout=10)
    if data is None:
        logger.info("[STATUS] Backend no disponible")
        return

    running = data.get("running", False)
    if running:
        dur = data.get("current_session_duration_minutes", 0)
        h, m = int(dur // 60), int(dur % 60)
        dur_str = f"{h}h {m:02d}min" if h else f"{m}min"
        session_snaps = data.get("current_session_snapshots", 0)
    else:
        dur_str = "—"
        session_snaps = 0

    total_snaps = data.get("total_snapshots", 0)
    total_mb = data.get("total_size_mb", 0.0)
    fe_pid = state.get("frontend_pid")
    fe_alive = fe_pid and _pid_alive(fe_pid)

    logger.info(
        "[STATUS] Recorder: %s | Sesión: %s (%d snaps) | Total: %d snaps (%.1f MB) | "
        "Frontend: %s | Reinicios: %d",
        "GRABANDO" if running else "DETENIDO",
        dur_str,
        session_snaps,
        total_snaps,
        total_mb,
        f"PID {fe_pid}" if fe_alive else "no disponible",
        state.get("restart_count", 0),
    )


# ── Supervisor loop ──────────────────────────────────────────────────────────
_stop_flag = False


def _on_stop_signal(signum: int, frame: object) -> None:
    global _stop_flag
    logger.info("Señal de stop recibida (%d) — iniciando apagado limpio...", signum)
    _stop_flag = True


def _graceful_shutdown(state: dict) -> None:
    """Flush del recorder → kill frontend → kill backend."""
    logger.info("Flusheando HFRecorder...")
    code, body = _post("/recorder/depth-hf/stop", timeout=30)
    if code == 200:
        snaps = (body or {}).get("session_snapshots", 0)
        logger.info("HFRecorder detenido — %d snapshots guardados", snaps)
    elif code in (404, 409):
        logger.info("HFRecorder no estaba activo")
    else:
        logger.warning("HFRecorder stop: HTTP %d", code)

    time.sleep(5)

    # Kill frontend
    fe_pid = state.get("frontend_pid")
    if fe_pid and _pid_alive(fe_pid):
        _kill_pid(fe_pid)
        logger.info("Frontend (PID %d) terminado", fe_pid)
    killed_fe = _kill_port(5173)
    if killed_fe and killed_fe != fe_pid:
        logger.info("Proceso residual en puerto 5173 (PID %d) terminado", killed_fe)

    # Kill backend
    backend_pid = state.get("backend_pid")
    if backend_pid and _pid_alive(backend_pid):
        _kill_pid(backend_pid)
        logger.info("Backend (PID %d) terminado", backend_pid)
    killed_be = _kill_port(8000)
    if killed_be and killed_be != backend_pid:
        logger.info("Proceso residual en puerto 8000 (PID %d) terminado", killed_be)

    state["backend_pid"] = None
    state["frontend_pid"] = None
    state["in_cooldown"] = False
    state["cooldown_until"] = None
    _save_state(state)


def _run_supervisor_loop() -> None:
    """Bucle principal: health check cada 30s, reinicio automático, cooldown."""
    global _stop_flag

    signal.signal(signal.SIGINT, _on_stop_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_stop_signal)

    state = _load_state()
    state["supervisor_pid"] = os.getpid()
    state["started_at"] = _now_iso()
    _save_state(state)

    logger.info("=" * 52)
    logger.info("RTB-Flow Supervisor iniciado (PID %d)", os.getpid())
    logger.info("Directorio raíz: %s", ROOT_DIR)
    logger.info("=" * 52)

    last_status_log_ts = time.time()
    frontend_started = False  # el frontend solo se arranca una vez

    # ── Verificación / arranque inicial ──
    logger.info("Verificando estado inicial del backend...")
    data = _get("/recorder/depth-hf/status")
    if data is not None:
        backend_pid = _get_pid_from_port(8000)
        if backend_pid:
            state["backend_pid"] = backend_pid
            _save_state(state)
        logger.info("Backend ya corriendo (PID %s) — no se necesita reinicio", state.get("backend_pid"))
        _ensure_recorder(state)
    else:
        logger.info("Backend no disponible — arrancando...")
        if _restart_backend(state):
            state["restart_count"] = state.get("restart_count", 0) + 1
            state["restart_timestamps"] = state.get("restart_timestamps", []) + [time.time()]
            state["last_restart"] = _now_iso()
            _save_state(state)
            _ensure_recorder(state)
        else:
            logger.error("No se pudo iniciar el backend en el arranque — se reintentará en el próximo ciclo")

    # Arrancar frontend una sola vez (después del backend)
    _ensure_frontend(state)
    _save_state(state)
    frontend_started = True

    # ── Bucle principal ──
    while not _stop_flag:
        # Dormir en fragmentos de 1s para responder rápido a Ctrl+C
        for _ in range(HEALTH_INTERVAL_S):
            if _stop_flag:
                break
            time.sleep(1)

        if _stop_flag:
            break

        state = _load_state()

        # Verificar / activar cooldown
        in_cooldown, remaining = _check_and_update_cooldown(state)
        if in_cooldown:
            logger.info("En cooldown — %d min restantes", int(remaining // 60))
            continue

        # Health check
        data = _get("/recorder/depth-hf/status")
        now = time.time()

        if data is not None:
            # Backend OK — verificar recorder
            if not data.get("running"):
                logger.warning("HFRecorder detenido — reiniciando...")
                _ensure_recorder(state)

            # Log periódico de status
            if now - last_status_log_ts >= STATUS_LOG_INTERVAL_S:
                _log_periodic_status(state)
                last_status_log_ts = now
        else:
            # Backend caído
            logger.warning("Health check falló — backend no disponible")

            if _restart_backend(state):
                state["restart_count"] = state.get("restart_count", 0) + 1
                state["restart_timestamps"] = state.get("restart_timestamps", []) + [time.time()]
                state["last_restart"] = _now_iso()
                _save_state(state)
                logger.info(
                    "Backend reiniciado exitosamente (reinicio #%d)", state["restart_count"]
                )
                _ensure_recorder(state)
            else:
                logger.error("Reinicio del backend fallido — se reintentará en el siguiente ciclo")
                state["restart_timestamps"] = state.get("restart_timestamps", []) + [time.time()]
                _save_state(state)

    # Apagado limpio
    logger.info("Iniciando apagado limpio...")
    state = _load_state()
    _graceful_shutdown(state)
    logger.info("Supervisor detenido.")


# ── CLI Commands ─────────────────────────────────────────────────────────────
def cmd_start(daemon: bool) -> None:
    if daemon:
        state = _load_state()
        sup_pid = state.get("supervisor_pid")
        if sup_pid and _pid_alive(sup_pid):
            print(f"El supervisor ya está corriendo (PID {sup_pid}).")
            print("Usa 'python scripts/supervisor.py stop' para detenerlo primero.")
            sys.exit(1)

        LOGS_DIR.mkdir(exist_ok=True)
        proc = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "start"],
            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=str(ROOT_DIR),
        )
        state["supervisor_pid"] = proc.pid
        state["started_at"] = _now_iso()
        _save_state(state)
        print(f"Supervisor iniciado en background (PID {proc.pid})")
        print(f"Log:    {LOG_PATH}")
        print(f"Estado: python scripts/supervisor.py status")
        return

    # Modo foreground
    state = _load_state()
    sup_pid = state.get("supervisor_pid")
    if sup_pid and _pid_alive(sup_pid) and sup_pid != os.getpid():
        print(f"Advertencia: El supervisor ya parece estar corriendo (PID {sup_pid}).")
        print("Usa 'stop' para detenerlo o ignora esta advertencia si es incorrecto.")

    _setup_logging()
    _run_supervisor_loop()


def _fmt_n(n: int) -> str:
    """Formato europeo para enteros: punto como separador de miles."""
    return f"{n:,}".replace(",", ".")


def _fmt_mb(mb: float) -> str:
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    return f"{mb:.1f} MB"


def cmd_status() -> None:
    state = _load_state()
    sep = "═" * 44

    print(sep)
    print(" RTB-Flow Supervisor — Estado")
    print("─" * 44)

    # Supervisor
    sup_pid = state.get("supervisor_pid")
    started_at = (state.get("started_at") or "—").replace("T", " ")
    if sup_pid and _pid_alive(sup_pid):
        print(f" Supervisor:  🟢 Activo desde {started_at}")
    elif sup_pid:
        print(f" Supervisor:  🔴 PID {sup_pid} no encontrado (detenido)")
    else:
        print(" Supervisor:  ⚫ No iniciado")

    # Backend
    backend_pid = state.get("backend_pid")
    data = _get("/recorder/depth-hf/status", timeout=5)
    if data is not None:
        pid_str = f"(PID {backend_pid})" if backend_pid else ""
        print(f" Backend:     🟢 Corriendo {pid_str}".rstrip())
    else:
        if backend_pid:
            print(f" Backend:     🔴 CAÍDO (último PID: {backend_pid})")
        else:
            print(" Backend:     🔴 CAÍDO")

    # Frontend
    fe_pid = state.get("frontend_pid")
    if fe_pid and _pid_alive(fe_pid):
        print(f" Frontend:    🟢 Corriendo (PID {fe_pid}) → http://localhost:5173")
    else:
        port_pid = _get_pid_from_port(5173)
        if port_pid:
            print(f" Frontend:    🟢 Corriendo (PID {port_pid}) → http://localhost:5173")
        elif fe_pid:
            print(f" Frontend:    🔴 CAÍDO (último PID: {fe_pid})")
        else:
            print(" Frontend:    ⚫ No iniciado")

    # HFRecorder
    if data is not None:
        running = data.get("running", False)
        if running:
            dur = data.get("current_session_duration_minutes", 0)
            h, m = int(dur // 60), int(dur % 60)
            dur_str = f"{h}h {m:02d}min" if h else f"{m}min"
            session_snaps = data.get("current_session_snapshots", 0)
            total_snaps = data.get("total_snapshots", 0)
            total_mb = data.get("total_size_mb", 0.0)
            print(f" HFRecorder:  🟢 GRABANDO — {dur_str} continuas")
            print(f"              Snapshots sesión: {_fmt_n(session_snaps)}")
            print(f"              Total acumulado: {_fmt_n(total_snaps)} ({_fmt_mb(total_mb)})")
        else:
            print(" HFRecorder:  🔴 DETENIDO")
    else:
        print(" HFRecorder:  ⚠️  Desconocido (backend no disponible)")

    # Reinicios
    restarts = state.get("restart_count", 0)
    last_restart = (state.get("last_restart") or "—").replace("T", " ")
    if restarts > 0:
        print(f" Reinicios:   {restarts} (último: {last_restart})")
    else:
        print(" Reinicios:   0")

    # Cooldowns
    cooldowns = state.get("cooldown_count", 0)
    in_cooldown = state.get("in_cooldown", False)
    cooldown_str = str(cooldowns)
    if in_cooldown:
        until = (state.get("cooldown_until") or "—").replace("T", " ")
        cooldown_str += f" (ACTIVO hasta {until})"
    print(f" Cooldowns:   {cooldown_str}")

    print(sep)


def cmd_log(lines: int) -> None:
    if not LOG_PATH.exists():
        print(f"No hay log todavía: {LOG_PATH}")
        return
    with open(LOG_PATH, encoding="utf-8", errors="replace") as f:
        all_lines = f.readlines()
    tail = all_lines[-lines:] if len(all_lines) > lines else all_lines
    sys.stdout.write("".join(tail))


def cmd_stop() -> None:
    state = _load_state()
    print("Deteniendo RTB-Flow...")

    # Flush recorder
    print("  Flusheando HFRecorder (puede tardar hasta 30s)...")
    code, body = _post("/recorder/depth-hf/stop", timeout=35)
    if code == 200:
        snaps = (body or {}).get("session_snapshots", 0)
        print(f"  HFRecorder detenido — {_fmt_n(snaps)} snapshots guardados.")
    elif code in (404, 409):
        print("  HFRecorder no estaba activo.")
    elif code == 0:
        print("  Backend no disponible — no se pudo flushear el recorder.")
    else:
        print(f"  HFRecorder stop: HTTP {code}")

    time.sleep(5)

    # Kill frontend
    fe_pid = state.get("frontend_pid")
    if fe_pid and _pid_alive(fe_pid):
        _kill_pid(fe_pid)
        print(f"  Frontend (PID {fe_pid}) terminado.")
    killed_fe = _kill_port(5173)
    if killed_fe and killed_fe != fe_pid:
        print(f"  Proceso en puerto 5173 (PID {killed_fe}) terminado.")
    if not fe_pid and killed_fe is None:
        print("  Frontend no encontrado (ya estaba detenido o no se usaba).")

    # Kill backend
    backend_pid = state.get("backend_pid")
    if backend_pid and _pid_alive(backend_pid):
        _kill_pid(backend_pid)
        print(f"  Backend (PID {backend_pid}) terminado.")
    killed_be = _kill_port(8000)
    if killed_be and killed_be != backend_pid:
        print(f"  Proceso residual en puerto 8000 (PID {killed_be}) terminado.")
    if not backend_pid and killed_be is None:
        print("  Backend no encontrado (ya estaba detenido).")

    # Kill supervisor
    sup_pid = state.get("supervisor_pid")
    if sup_pid and sup_pid != os.getpid() and _pid_alive(sup_pid):
        _kill_pid(sup_pid)
        print(f"  Supervisor (PID {sup_pid}) terminado.")
    elif sup_pid and not _pid_alive(sup_pid):
        print("  Supervisor ya estaba detenido.")

    # Limpiar estado
    state["backend_pid"] = None
    state["frontend_pid"] = None
    state["supervisor_pid"] = None
    state["in_cooldown"] = False
    state["cooldown_until"] = None
    _save_state(state)

    print("Todo detenido.")


# ── Entry point ───────────────────────────────────────────────────────────────
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Supervisor RTB-Flow v1.0 — mantiene backend, frontend y HFRecorder 24/7",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    start_p = sub.add_parser("start", help="Inicia el supervisor")
    start_p.add_argument(
        "--daemon", action="store_true",
        help="Ejecutar en background (proceso desacoplado, Windows)"
    )

    sub.add_parser("status", help="Estado del supervisor, backend, frontend y recorder")

    log_p = sub.add_parser("log", help="Ver las últimas N líneas del log")
    log_p.add_argument("--lines", type=int, default=50, metavar="N")

    sub.add_parser("stop", help="Detener todo: flush recorder + frontend + backend + supervisor")

    args = parser.parse_args()

    if args.command == "start":
        cmd_start(daemon=getattr(args, "daemon", False))
    elif args.command == "status":
        cmd_status()
    elif args.command == "log":
        cmd_log(lines=args.lines)
    elif args.command == "stop":
        cmd_stop()


if __name__ == "__main__":
    main()
