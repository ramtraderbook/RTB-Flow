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
# Debounce del HFRecorder: número de ciclos consecutivos con status no-running
# (timeout OR running=false) necesarios antes de intentar reiniciar el recorder.
# Esto evita falsos reinicios cuando el backend está temporalmente ocupado (LLM run,
# backtest pesado, lag del event loop) y el endpoint /recorder/depth-hf/status no
# responde a tiempo. Valor 2 = 2 ciclos × 30s = 60s de tolerancia mínima.
RECORDER_RESTART_CONSECUTIVE_FAILS = 2

# Windows process creation flags
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200

# ── File handles de procesos hijos (para evitar leaks en reinicios) ─────────
# Cada vez que se lanza uvicorn o npm, el handle anterior se cierra primero.
_backend_log_handle: "io.TextIOWrapper | None" = None
_frontend_log_handle: "io.TextIOWrapper | None" = None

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
            state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            # Limpiar timestamps más viejos que la ventana de cooldown al cargar.
            # Evita que crashes de una sesión anterior activen cooldown
            # prematuramente en una sesión nueva.
            window_start = time.time() - COOLDOWN_WINDOW_S
            state["restart_timestamps"] = [
                ts for ts in state.get("restart_timestamps", [])
                if ts > window_start
            ]
            state.setdefault("hot_path_degraded_count", 0)
            state.setdefault("recorder_not_running_count", 0)
            return state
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
        "hot_path_degraded_count": 0,
        "cooldown_count": 0,
        "in_cooldown": False,
        "cooldown_until": None,
        "recorder_not_running_count": 0,
    }


def _save_state(state: dict) -> None:
    """Persiste el estado del supervisor de forma atómica.

    Escribe a un archivo temporal y luego hace os.replace() que en Windows
    es atómico a nivel de sistema de archivos. Si el supervisor crashea a
    mitad de la escritura, el JSON anterior queda intacto (no se corrompe),
    preservando el estado de cooldown y evitando restart loops descontrolados.
    """
    LOGS_DIR.mkdir(exist_ok=True)
    tmp_path = STATE_PATH.with_suffix(".tmp")
    for attempt in range(3):
        try:
            tmp_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
            os.replace(tmp_path, STATE_PATH)
            return
        except PermissionError as e:
            if attempt < 2:
                time.sleep(0.05)
                continue
            logging.warning(f"[_save_state] PermissionError tras 3 intentos: {e}. Skip este save.")
            return


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ── HTTP helpers ─────────────────────────────────────────────────────────────
def _get(path: str, timeout: float = HEALTH_TIMEOUT_S) -> dict | None:
    """GET al backend. Retorna dict de respuesta o None si no disponible.

    Solo considera exitoso HTTP 200. Rechaza 4xx y 5xx explícitamente:
    - Un 404 significa que el endpoint no existe → no es señal de "backend OK".
    - Un 5xx significa error interno → tampoco es señal de salud.
    """
    try:
        r = requests.get(f"{BASE_URL}{path}", timeout=timeout)
        if r.status_code == 200:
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
    except Exception as exc:
        logger.debug("tasklist falló para PID %d: %s", pid, exc)
        return False


def _kill_pid(pid: int) -> None:
    """Mata un proceso por PID (taskkill /F)."""
    try:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/F"],
            capture_output=True, timeout=10,
        )
    except Exception as exc:
        logger.debug("taskkill falló para PID %d: %s", pid, exc)


def _find_rtb_backend_pids(exclude_pid: int | None = None) -> list[int]:
    """Detecta TODOS los python.exe corriendo `uvicorn backend.main:app`.

    Resuelve el problema del "doble backend": cuando una sesión anterior dejó
    un python.exe corriendo el uvicorn pero perdió el puerto 8000 (porque otra
    instancia se lo tomó), su DepthRecorder sigue grabando snapshots a la misma
    DB en paralelo. El supervisor solo mira el puerto, así que no lo detecta.

    Args:
        exclude_pid: opcionalmente excluye un PID (típicamente el propio del
                     supervisor, para no auto-matarse).

    Returns:
        Lista de PIDs de procesos uvicorn backend.main encontrados.
    """
    pids: list[int] = []
    # Usamos PowerShell + Get-CimInstance porque `wmic` está deprecado en Win11.
    # El output viene como JSON: lista (o objeto) con {ProcessId, CommandLine}.
    ps_script = (
        "Get-CimInstance Win32_Process -Filter "
        "\"Name='python.exe' OR Name='python3.exe' OR Name='pythonw.exe'\" "
        "| Where-Object { $_.CommandLine -like '*uvicorn*' "
        "-and $_.CommandLine -like '*backend.main*' } "
        "| Select-Object ProcessId,CommandLine "
        "| ConvertTo-Json -Compress"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True, text=True, timeout=20,
        )
        out = (result.stdout or "").strip()
        if not out:
            return pids
        data = json.loads(out)
        # ConvertTo-Json devuelve objeto si es 1 resultado, lista si son varios
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                pid = int(item.get("ProcessId", 0))
            except (ValueError, TypeError):
                continue
            if pid > 0 and pid != exclude_pid:
                pids.append(pid)
    except Exception as exc:
        logger.debug("Get-CimInstance falló detectando uvicorn: %s", exc)
    return pids


def _kill_all_rtb_backends(exclude_pid: int | None = None) -> int:
    """Mata todos los procesos uvicorn backend.main detectados.

    Returns:
        Cantidad de PIDs terminados.
    """
    pids = _find_rtb_backend_pids(exclude_pid=exclude_pid)
    for pid in pids:
        logger.warning("Backend uvicorn huérfano detectado (PID %d) — matando", pid)
        _kill_pid(pid)
    return len(pids)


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
    except Exception as exc:
        logger.debug("netstat falló buscando puerto %d: %s", port, exc)
    return None


def _kill_port(port: int) -> int | None:
    """Mata el proceso en LISTENING en el puerto dado. Retorna PID si mató, None si no."""
    pid = _get_pid_from_port(port)
    if pid:
        _kill_pid(pid)
    return pid


def _record_successful_restart(state: dict) -> None:
    """Actualiza el estado del supervisor tras un reinicio exitoso del backend."""
    state["restart_count"] = state.get("restart_count", 0) + 1
    timestamps = state.get("restart_timestamps", [])
    timestamps = timestamps + [time.time()]
    state["restart_timestamps"] = timestamps
    state["last_restart"] = _now_iso()
    _save_state(state)


BACKEND_LOG_MAX_BYTES = 10 * 1024 * 1024  # 10 MB por archivo de log del backend
BACKEND_LOG_BACKUPS  = 3                  # mantener backend.log + 3 rotaciones


def _rotate_backend_log() -> None:
    """Rota backend.log si supera BACKEND_LOG_MAX_BYTES.

    Hace: backend.log.2 → backend.log.3 (borra), .1 → .2, .log → .1
    Solo rota si el archivo existe y supera el tamaño límite.
    """
    if not BACKEND_LOG_PATH.exists():
        return
    if BACKEND_LOG_PATH.stat().st_size < BACKEND_LOG_MAX_BYTES:
        return
    # Rotar backups (del más antiguo al más reciente)
    for i in range(BACKEND_LOG_BACKUPS, 0, -1):
        src = BACKEND_LOG_PATH.with_suffix(f".log.{i}")
        dst = BACKEND_LOG_PATH.with_suffix(f".log.{i + 1}")
        if src.exists():
            if i == BACKEND_LOG_BACKUPS:
                src.unlink()   # borrar el más antiguo
            else:
                src.rename(dst)
    # Mover .log → .log.1
    backup = BACKEND_LOG_PATH.with_suffix(".log.1")
    try:
        BACKEND_LOG_PATH.rename(backup)
    except Exception as exc:
        # Si la rotación falla el log sigue creciendo — al menos loguearlo
        logger.warning("No se pudo rotar backend.log → %s: %s — continuando con append", backup.name, exc)


def _start_uvicorn() -> subprocess.Popen:
    """Lanza uvicorn como proceso hijo. Logs del backend van a logs/backend.log.

    Rota el log si supera 10 MB antes de cada reinicio, y cierra el handle
    anterior para evitar acumular file descriptors muertos.
    """
    global _backend_log_handle
    LOGS_DIR.mkdir(exist_ok=True)

    # Cerrar handle anterior si existe (del restart previo)
    if _backend_log_handle is not None:
        try:
            _backend_log_handle.close()
        except Exception:
            pass
        _backend_log_handle = None

    # Rotar si el log creció demasiado
    _rotate_backend_log()

    _backend_log_handle = open(BACKEND_LOG_PATH, "a", encoding="utf-8")
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "backend.main:app",
            "--host", "0.0.0.0", "--port", "8000",
        ],
        cwd=str(ROOT_DIR),
        stdout=_backend_log_handle,
        stderr=_backend_log_handle,
    )
    return proc


def _start_frontend() -> subprocess.Popen | None:
    """Lanza `npm run dev` desde frontend/. Logs sobreescriben logs/frontend.log.

    Retorna el Popen si arrancó, None si npm no está disponible o falló.
    Cierra el handle anterior para evitar file descriptor leaks.
    """
    global _frontend_log_handle
    if not FRONTEND_DIR.exists():
        logger.warning("Frontend: directorio '%s' no encontrado — omitiendo", FRONTEND_DIR)
        return None
    LOGS_DIR.mkdir(exist_ok=True)

    # Cerrar handle anterior si existe
    if _frontend_log_handle is not None:
        try:
            _frontend_log_handle.close()
        except Exception:
            pass
        _frontend_log_handle = None

    try:
        _frontend_log_handle = open(FRONTEND_LOG_PATH, "w", encoding="utf-8")  # overwrite
        proc = subprocess.Popen(
            ["npm", "run", "dev"],
            cwd=str(FRONTEND_DIR),
            stdout=_frontend_log_handle,
            stderr=_frontend_log_handle,
            shell=True,  # necesario en Windows: npm es un .cmd, no un ejecutable
        )
        return proc
    except Exception as exc:
        logger.warning("Frontend: error al lanzar npm run dev — %s", exc)
        if _frontend_log_handle is not None:
            try:
                _frontend_log_handle.close()
            except Exception:
                pass
            _frontend_log_handle = None
        return None


# ── Core supervisor logic ────────────────────────────────────────────────────
def _wait_for_backend(max_wait_s: float = BACKEND_STARTUP_WAIT_S) -> bool:
    """Polling hasta que el backend responda en /health o se agote el tiempo.

    Usa /health/hot-path (200 = backend listo) en lugar de un endpoint de módulo
    específico para no confundir "recorder activo" con "backend levantado".
    """
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        if _get("/health/hot-path") is not None:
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

    # Cazar uvicorn huérfanos (procesos zombie que perdieron el puerto pero siguen
    # corriendo el DepthRecorder y corrompiendo la DB con escrituras paralelas).
    orphans_killed = _kill_all_rtb_backends(exclude_pid=os.getpid())
    if orphans_killed:
        logger.warning(
            "Se eliminaron %d backends huérfanos antes del reinicio", orphans_killed
        )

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

    scheduler_data = _get("/scheduler/stats", timeout=5)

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
    scheduler_status = "N/A"
    if scheduler_data and scheduler_data.get("running"):
        scheduler_status = (
            f"avg={float(scheduler_data.get('avg_cycle_ms', 0.0)):.1f}ms "
            f"max={float(scheduler_data.get('max_cycle_ms', 0.0)):.1f}ms "
            f"cycles={int(scheduler_data.get('cycles_total', 0))}"
        )

    logger.info(
        "[STATUS] Recorder: %s | Sesión: %s (%d snaps) | Total: %d snaps (%.1f MB) | "
        "Frontend: %s | Scheduler: %s | Reinicios: %d",
        "GRABANDO" if running else "DETENIDO",
        dur_str,
        session_snaps,
        total_snaps,
        total_mb,
        f"PID {fe_pid}" if fe_alive else "no disponible",
        scheduler_status,
        state.get("restart_count", 0),
    )


# ── Supervisor loop ──────────────────────────────────────────────────────────
_stop_flag = False


def _on_stop_signal(signum: int, frame: object) -> None:
    global _stop_flag
    logger.info("Señal de stop recibida (%d) — iniciando apagado limpio...", signum)
    _stop_flag = True


def _wait_for_recorder_stopped(max_wait_s: float = 30) -> None:
    """Polling hasta confirmar que el HFRecorder dejó de grabar o se agota el tiempo.

    Evita el sleep fijo de 5s que no garantiza que el flush completó.
    Cada poll cada 2s; si el backend no responde o el recorder ya está
    detenido, retorna inmediatamente.
    """
    deadline = time.time() + max_wait_s
    while time.time() < deadline:
        data = _get("/recorder/depth-hf/status", timeout=5)
        if data is None:
            # Backend ya no responde — no hay más que esperar
            return
        if not data.get("running", True):
            # Recorder confirmó que está detenido
            logger.info("HFRecorder confirmó estado detenido")
            return
        time.sleep(2)
    logger.warning("HFRecorder no confirmó parada en %ds — continuando apagado", int(max_wait_s))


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

    # Esperar a que el recorder confirme que terminó, hasta 30s.
    # El sleep fijo de 5s no garantiza que el flush haya completado
    # si el buffer es grande o el disco está lento.
    _wait_for_recorder_stopped(max_wait_s=30)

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

    # Cerrar file handles de logs de procesos hijos
    for handle in (_backend_log_handle, _frontend_log_handle):
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass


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

    # ── Verificación / arranque inicial ──
    logger.info("Verificando estado inicial del backend...")

    # Antes que nada: cazar uvicorn huérfanos. Si hay backends ya corriendo
    # de sesiones previas no rastreadas (o un manual `python -m uvicorn`),
    # los matamos para evitar el "doble backend" que corrompe la DB.
    listening_pid = _get_pid_from_port(8000)
    all_backend_pids = _find_rtb_backend_pids(exclude_pid=os.getpid())
    orphans = [pid for pid in all_backend_pids if pid != listening_pid]
    if orphans:
        logger.warning(
            "Detectados %d backend(s) uvicorn huérfanos al arranque: %s — matando",
            len(orphans), orphans,
        )
        for pid in orphans:
            _kill_pid(pid)
        time.sleep(PORT_KILL_WAIT_S)
        # Tras matar los huérfanos, re-verificar el estado del backend válido
        listening_pid = _get_pid_from_port(8000)

    data = _get("/health/hot-path")
    if data is not None and data.get("healthy", False):
        if listening_pid:
            state["backend_pid"] = listening_pid
            _save_state(state)
        logger.info("Backend ya corriendo (PID %s) — no se necesita reinicio", state.get("backend_pid"))
        _ensure_recorder(state)
    elif data is not None:
        issues = data.get("issues") or ["sin detalles"]
        logger.warning(
            "Backend responde pero hot path está degradado al inicio — reiniciando (%s)",
            "; ".join(issues),
        )
        if _restart_backend(state):
            state["last_restart"] = _now_iso()
            _save_state(state)
            _ensure_recorder(state)
        else:
            logger.error(
                "No se pudo reiniciar el backend degradado en el arranque — se reintentará en el próximo ciclo"
            )
    else:
        logger.info("Backend no disponible — arrancando...")
        # El arranque inicial NO cuenta como restart para el cooldown:
        # el cooldown mide inestabilidad del backend, no el arranque del supervisor.
        if _restart_backend(state):
            state["last_restart"] = _now_iso()
            _save_state(state)
            _ensure_recorder(state)
        else:
            logger.error("No se pudo iniciar el backend en el arranque — se reintentará en el próximo ciclo")

    # Arrancar frontend una sola vez (después del backend)
    _ensure_frontend(state)
    _save_state(state)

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

        # Health check — usa /health/hot-path (200 = backend OK, cualquier otro = caído)
        data = _get("/health/hot-path")
        now = time.time()

        if data is not None:
            healthy = data.get("healthy", False)
            if healthy:
                state["hot_path_degraded_count"] = 0
                _save_state(state)
                rec_data = _get("/recorder/depth-hf/status", timeout=3)
                if rec_data is not None and rec_data.get("running"):
                    # Recorder confirma que está grabando — resetear contador de fallos
                    if state.get("recorder_not_running_count", 0) > 0:
                        state["recorder_not_running_count"] = 0
                        _save_state(state)
                elif rec_data is None:
                    # Timeout del endpoint — backend busy (LLM run, backtest, lag de event loop)
                    # NO contar como fallo real: es un falso positivo frecuente bajo carga
                    fails = state.get("recorder_not_running_count", 0) + 1
                    state["recorder_not_running_count"] = fails
                    _save_state(state)
                    logger.debug(
                        "HFRecorder: timeout en status check (%d/%d) — backend ocupado, no se reinicia",
                        fails, RECORDER_RESTART_CONSECUTIVE_FAILS,
                    )
                    if fails >= RECORDER_RESTART_CONSECUTIVE_FAILS:
                        logger.warning(
                            "HFRecorder: timeout en %d ciclos consecutivos — reiniciando recorder",
                            fails,
                        )
                        state["recorder_not_running_count"] = 0
                        _save_state(state)
                        _ensure_recorder(state)
                else:
                    # rec_data disponible pero running=False — recorder realmente detenido
                    fails = state.get("recorder_not_running_count", 0) + 1
                    state["recorder_not_running_count"] = fails
                    _save_state(state)
                    if fails >= RECORDER_RESTART_CONSECUTIVE_FAILS:
                        logger.warning(
                            "HFRecorder detenido (%d ciclos consecutivos) — reiniciando...",
                            fails,
                        )
                        state["recorder_not_running_count"] = 0
                        _save_state(state)
                        _ensure_recorder(state)
                    else:
                        logger.info(
                            "HFRecorder: running=false (ciclo %d/%d) — esperando confirmación antes de reiniciar",
                            fails, RECORDER_RESTART_CONSECUTIVE_FAILS,
                        )

                if now - last_status_log_ts >= STATUS_LOG_INTERVAL_S:
                    _log_periodic_status(state)
                    last_status_log_ts = now
            else:
                issues = data.get("issues") or []
                issue_summary = "; ".join(issues) if issues else "sin detalles"
                degraded = state.get("hot_path_degraded_count", 0) + 1
                state["hot_path_degraded_count"] = degraded
                _save_state(state)
                logger.warning(
                    "Hot path degradado (%d/3) — %s",
                    degraded,
                    issue_summary,
                )
                if degraded >= 3:
                    logger.warning("Hot path degradado 3 veces seguidas — reiniciando backend")
                    state["hot_path_degraded_count"] = 0
                    _save_state(state)
                    if _restart_backend(state):
                        _record_successful_restart(state)
                        logger.info(
                            "Backend reiniciado exitosamente (reinicio #%d)", state["restart_count"]
                        )
                        _ensure_recorder(state)
                    else:
                        logger.error("Reinicio del backend fallido — se reintentará en el siguiente ciclo")
                        _save_state(state)
                continue
        else:
            logger.warning("Health check falló — backend no disponible")
            state["hot_path_degraded_count"] = 0
            _save_state(state)

            if _restart_backend(state):
                _record_successful_restart(state)
                logger.info(
                    "Backend reiniciado exitosamente (reinicio #%d)", state["restart_count"]
                )
                _ensure_recorder(state)
            else:
                logger.error("Reinicio del backend fallido — se reintentará en el siguiente ciclo")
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
        print(f"Error: ya hay un supervisor corriendo (PID {sup_pid}).")
        print("Usá 'python scripts/supervisor.py stop' primero.")
        sys.exit(1)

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

    # Polling hasta confirmar parada del recorder (máx 30s) en vez de sleep fijo
    _wait_for_recorder_stopped(max_wait_s=30)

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
