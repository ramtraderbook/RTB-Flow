#!/usr/bin/env python3
"""Wrapper cooperativo de Uvicorn para el backend RTB-Flow (CS-02a).

En Windows reintenta errores transitorios de accept sin cerrar el listener.

Protocolo de parada one-shot, local, basado en archivos (SIN endpoints HTTP
nuevos): un proceso padre (futuro supervisor) escribe en ``--control-dir`` un
pedido de parada atómico ``stop-<pid>.json`` con ``{"token": "<secreto>"}``,
donde ``<pid>`` es el PID de ESTE proceso y el token viaja por env
(RTB_BACKEND_STOP_TOKEN, aleatorio por lanzamiento, jamás en argv ni expuesto
en /health). Un watcher async in-process sondea el archivo; ante token válido
setea ``server.should_exit = True`` para que Uvicorn SEA EL DUEÑO del apagado
(lifespan, conexiones, señales). Recién después de que ``server.serve()``
retorna, y SOLO si el apagado fue cooperativo y limpio, se escribe
atómicamente el recibo ``receipt-<pid>.json`` ligando el mismo PID y token.

Garantías de seguridad:
- Comparación de token en tiempo constante (``hmac.compare_digest``).
- Parseo del archivo de control fail-closed: tamaño acotado, schema estricto,
  symlinks/reparse points rechazados, JSON inválido ignorado (no detiene).
- El token nunca se imprime ni loguea; fallas no escriben recibo.
- Prohibido ``os._exit``/taskkill/terminate/señales para detener: la única
  vía de parada es ``should_exit`` de Uvicorn.

Exit codes: 0 recibo escrito; 1 corrió sin recibo (apagado no cooperativo,
lifespan fallido o app que falló); 2 error de CLI (falta token/control-dir).

Este protocolo está diseñado para que el supervisor inicie y detenga futuros
backends; el proceso viejo ya iniciado no adquiere el watcher retroactivamente.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hmac
import json
import logging
import math
import os
import stat
import sys
import tempfile
import time
import traceback
from pathlib import Path
from datetime import datetime, timezone

import uvicorn
from uvicorn import Server

STOP_TOKEN_ENV = "RTB_BACKEND_STOP_TOKEN"

PENDING_FILE_PREFIX = "stop-"
RECEIPT_FILE_PREFIX = "receipt-"

# Límites fail-closed del archivo de control.
MAX_CONTROL_FILE_BYTES = 4096
MIN_TOKEN_LEN = 16
MAX_TOKEN_LEN = 256

# Cadencia del watcher in-process (misma escala que el main_loop de Uvicorn).
DEFAULT_POLL_INTERVAL_S = 0.1
# Uvicorn's default graceful shutdown waits FOREVER for in-flight request /
# WebSocket tasks. One never-ending task left the live backend with port 8000
# closed, the app still running, no lifespan shutdown and no receipt (incident
# 2026-11-13), and the fail-closed supervisor could never restart it. A finite
# bound makes Uvicorn cancel those tasks and STILL run the lifespan shutdown
# (recorder flush). Kept well below the supervisor's 30s cooperative-stop
# deadline so the lifespan flush fits in the remaining time.
DEFAULT_GRACEFUL_SHUTDOWN_S = 10.0

UNCLEAN_MARKER_WRITE_ATTEMPTS = 5
UNCLEAN_MARKER_RETRY_DELAY_S = 0.2

EXIT_OK = 0
EXIT_NO_RECEIPT = 1
EXIT_USAGE = 2


def pending_stop_path(control_dir: Path, pid: int) -> Path:
    """Filename del pedido de parada, ligado al PID del proceso a detener."""
    return Path(control_dir) / f"{PENDING_FILE_PREFIX}{pid}.json"


def receipt_path(control_dir: Path, pid: int) -> Path:
    """Filename del recibo de apagado cooperativo, ligado al mismo PID."""
    return Path(control_dir) / f"{RECEIPT_FILE_PREFIX}{pid}.json"


def _atomic_write_json(path: Path, payload: dict) -> None:
    """Escritura atómica (tmp en el mismo dir + os.replace) con perms 0o600."""
    data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=".tmp-coop-", suffix=".json"
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
            if hasattr(os, "fchmod"):  # POSIX: restringir perms; Windows: n/a
                with contextlib.suppress(OSError):
                    os.fchmod(fh.fileno(), 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp_path.unlink(missing_ok=True)
        raise


def write_stop_request(control_dir: Path, pid: int, token: str) -> None:
    """Escribe el pedido de parada atómico para ``pid`` (lado padre/supervisor)."""
    control_dir = Path(control_dir)
    control_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(pending_stop_path(control_dir, pid), {"token": token})


def read_stop_request(path: Path) -> str | None:
    """Parseo fail-closed del pedido de parada. Retorna el token o ``None``.

    Rechaza: symlinks/reparse points, tamaño > MAX_CONTROL_FILE_BYTES,
    JSON inválido, schema distinto de ``{"token": <str 16..256>}``. Cualquier
    excepción de I/O degrada a ``None`` (el watcher simplemente sigue sondeando;
    NUNCA se interpreta como pedido de parada).
    """
    try:
        st = path.lstat()
        if stat.S_ISLNK(st.st_mode):
            return None
        # Windows: rechazar cualquier reparse point (symlink/junction/mount).
        reparse_attr = getattr(st, "st_file_attributes", 0)
        if reparse_attr & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return None
        if st.st_size > MAX_CONTROL_FILE_BYTES:
            return None
        with open(path, "rb") as fh:
            raw = fh.read(MAX_CONTROL_FILE_BYTES + 1)
        if len(raw) > MAX_CONTROL_FILE_BYTES:
            return None
        obj = json.loads(raw.decode("utf-8"))
        if not isinstance(obj, dict) or set(obj.keys()) != {"token"}:
            return None
        token = obj["token"]
        if not isinstance(token, str):
            return None
        if not MIN_TOKEN_LEN <= len(token) <= MAX_TOKEN_LEN:
            return None
        return token
    except (OSError, ValueError, UnicodeDecodeError):
        # ValueError cubre json.JSONDecodeError.
        return None


def token_matches(expected: str, provided: str) -> bool:
    """Comparación en tiempo constante del secreto compartido."""
    return hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8"))


def token_from_env() -> str | None:
    """Lee y valida el token del env. Retorna ``None`` si falta/inválido."""
    token = os.environ.get(STOP_TOKEN_ENV)
    if not token:
        return None
    if not MIN_TOKEN_LEN <= len(token) <= MAX_TOKEN_LEN:
        return None
    # ASCII imprimible sin espacios: un token hex/random siempre cumple.
    if any(not 0x21 <= ord(ch) <= 0x7E for ch in token):
        return None
    return token


def _transient_accept_error(exc):
    return isinstance(exc, (ConnectionAbortedError, ConnectionResetError)) or (
        isinstance(exc, OSError) and getattr(exc, 'winerror', None) in {64, 1236, 10053, 10054}
    )


def make_resilient_accept(loop, original_accept, *, logger):
    """Wrap proactor accept, preserving cancellation and fatal errors."""
    last_warning = None
    suppressed = 0

    def accept(listener):
        outer = loop.create_future()
        inner = None
        timer = None
        failures = 0

        def cancelled(future):
            if future.cancelled():
                if timer is not None:
                    timer.cancel()
                if inner is not None:
                    inner.cancel()

        def failed(exc):
            nonlocal failures, last_warning, suppressed, timer
            if not _transient_accept_error(exc) or listener.fileno() == -1 or loop.is_closed():
                outer.set_exception(exc)
                return
            now = loop.time()
            if last_warning is None or now - last_warning >= 60:
                logger.warning(
                    'Transient listener accept error %r; listener kept open, retrying '
                    '(suppressed since last warning: %d)', exc, suppressed,
                )
                last_warning, suppressed = now, 0
            else:
                suppressed += 1
            failures += 1
            delay = 0 if failures == 1 else min(1.0, 0.01 * 2 ** min(failures - 2, 7))
            timer = loop.call_later(delay, attempt)

        def completed(future):
            if future.cancelled():
                if not outer.done():
                    outer.cancel()
                return
            try:
                result = future.result()
            except Exception as exc:
                if not outer.done():
                    failed(exc)
            else:
                if not outer.done():
                    outer.set_result(result)
                else:
                    # Accept completed just as the outer future was cancelled
                    # (server shutting down): nobody will own this socket.
                    conn = result[0] if isinstance(result, tuple) and result else None
                    close = getattr(conn, 'close', None)
                    if callable(close):
                        with contextlib.suppress(OSError):
                            close()

        def attempt():
            nonlocal inner, timer
            timer = None
            if outer.done():
                return
            try:
                inner = original_accept(listener)
            except Exception as exc:
                failed(exc)
            else:
                inner.add_done_callback(completed)

        outer.add_done_callback(cancelled)
        attempt()
        return outer

    return accept


if sys.platform == 'win32':
    class AcceptResilientProactorEventLoop(asyncio.ProactorEventLoop):
        def call_exception_handler(self, context):
            task = context.get('future') or context.get('task')
            coro = task.get_coro() if isinstance(task, asyncio.Task) else None
            code = getattr(coro, 'cr_code', None)
            windows_events = getattr(asyncio, 'windows_events', None)
            module_file = getattr(windows_events, '__file__', None)
            if (context.get('message') == 'Task exception was never retrieved'
                    and code is not None and module_file
                    and code.co_qualname == 'IocpProactor.accept.<locals>.accept_coro'
                    and os.path.normcase(os.path.abspath(code.co_filename)) == os.path.normcase(os.path.abspath(module_file))
                    and _transient_accept_error(context.get('exception'))):
                # The corresponding accept future is already logged by the
                # retry wrapper; this is its duplicate CPython helper task.
                return
            super().call_exception_handler(context)

        def __init__(self):
            super().__init__()
            proactor = getattr(self, '_proactor', None)
            original = getattr(proactor, 'accept', None)
            if not callable(original):
                logging.getLogger('uvicorn.error').warning('Proactor accept unavailable; using stock loop')
                return
            self._resilient_original_accept = original
            try:
                proactor.accept = make_resilient_accept(
                    self, lambda listener: self._resilient_original_accept(listener),
                    logger=logging.getLogger('uvicorn.error'),
                )
            except (AttributeError, TypeError):
                logging.getLogger('uvicorn.error').warning('Cannot wrap proactor accept; using stock loop')
else:
    AcceptResilientProactorEventLoop = None


class CooperativeUvicornServer(Server):
    """Uvicorn Server con watcher in-process del pedido de parada local.

    El watcher corre en el MISMO event loop que el server (task creada en
    ``main_loop``): al detectar un pedido válido para su propio PID setea
    ``self.should_exit = True`` y Uvicorn ejecuta su apagado nativo completo
    (lifespan shutdown incluido). No hay señales, kills ni ``os._exit``.
    """
    def __init__(
        self,
        config: uvicorn.Config,
        control_dir: Path,
        stop_token: str,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
    ) -> None:
        super().__init__(config)
        self._control_dir = Path(control_dir)
        self._stop_token = stop_token
        self._poll_interval_s = poll_interval_s
        # True SOLO cuando ESTE watcher detectó un pedido de parada válido.
        # Un apagado por señal no setea este flag y por ende no hay recibo.
        self.cooperative_stop_requested = False
        # Snapshot fail-closed: estado del lifespan AL TERMINAR shutdown().
        # Se evalúa ahí y no tras ``run()`` porque el teardown del loop puede
        # cancelar el task del lifespan (apps que quedan en ``await
        # receive()``) y setear ``error_occurred`` DESPUÉS de un shutdown OK,
        # lo que envenenaría el recibo por ruido ajeno al apagado.
        self._lifespan_shutdown_clean: bool | None = None

    def run(self, sockets=None):
        if sys.platform != 'win32':
            return super().run(sockets=sockets)
        with asyncio.Runner(loop_factory=AcceptResilientProactorEventLoop) as runner:
            return runner.run(self.serve(sockets=sockets))

    async def shutdown(self, sockets=None) -> None:
        await super().shutdown(sockets=sockets)
        self._lifespan_shutdown_clean = lifespan_shutdown_was_clean(self)

    async def main_loop(self) -> None:
        watcher = asyncio.create_task(
            self._watch_stop_request(), name="cooperative-stop-watcher"
        )
        try:
            await super().main_loop()
        finally:
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await watcher

    async def _watch_stop_request(self) -> None:
        path = pending_stop_path(self._control_dir, os.getpid())
        while not self.should_exit:
            provided = read_stop_request(path)  # fail-closed: None ante cualquier duda
            if provided is not None and token_matches(self._stop_token, provided):
                self.cooperative_stop_requested = True
                # One-shot: consumir el pedido matcheado (best-effort) y
                # entregarle el control del apagado a Uvicorn.
                with contextlib.suppress(OSError):
                    path.unlink()
                self.should_exit = True
                return
            await asyncio.sleep(self._poll_interval_s)


def lifespan_shutdown_was_clean(server: Server) -> bool:
    """True SOLO si el feature de lifespan está presente y el shutdown cerró
    con ``shutdown_failed`` y ``error_occurred`` ambos EXPLÍCITAMENTE ``False``.

    Fail-closed (fix attr): ausencia del lifespan, atributos ausentes, ``None``
    o tipos inesperados ⇒ False (sin recibo). El viejo ``getattr(..., False)``
    era fail-open: un lifespan sin los atributos (o con None/0) pasaba como
    limpio. Uvicorn inicializa ambos flags en ``LifespanOn.__init__``, así que
    el happy path real sigue produciendo recibo.
    """
    lifespan = getattr(server, "lifespan", None)
    if lifespan is None:
        return False
    shutdown_failed = getattr(lifespan, "shutdown_failed", None)
    error_occurred = getattr(lifespan, "error_occurred", None)
    if shutdown_failed is not False or error_occurred is not False:
        return False
    return True


def maybe_write_receipt(server: CooperativeUvicornServer, control_dir: Path, token: str) -> bool:
    """Escribe el recibo SOLO tras un apagado cooperativo limpio.

    Condiciones (todas obligatorias, en este orden):
    - ``server.serve()`` ya retornó (se llama después de ``server.run()``);
    - ``server.started`` True (el server llegó a escuchar);
    - el stop fue pedido por el watcher (protocolo de archivos, one-shot);
    - ``force_exit`` False (no hubo escape por doble-señal);
    - el lifespan shutdown no falló ni marcó error.
    """
    if not server.started:
        return False
    if not server.cooperative_stop_requested:
        return False
    if server.force_exit:
        return False
    if server._lifespan_shutdown_clean is not True:  # None/fail -> sin recibo
        return False
    pid = os.getpid()
    _atomic_write_json(
        receipt_path(control_dir, pid),
        {"pid": pid, "token": token, "event": "cooperative_stop"},
    )
    return True


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cooperative_backend.py",
        description=(
            "Uvicorn wrapper con protocolo de parada cooperativa one-shot "
            "basado en archivos de control locales."
        ),
    )
    parser.add_argument("--app", required=True, help="app import string, ej: backend.main:app")
    parser.add_argument("--app-dir", required=True, help="directorio raíz a insertar en sys.path")
    parser.add_argument("--host", required=True, help="host de bind (loopback o interfaz del padre)")
    parser.add_argument("--port", required=True, type=int, help="puerto de bind")
    parser.add_argument("--control-dir", required=True, help="directorio local de control (worktree-local)")
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=DEFAULT_POLL_INTERVAL_S,
        help="cadencia del watcher in-process (default: 0.1s)",
    )
    parser.add_argument(
        "--graceful-shutdown-timeout",
        type=float,
        default=DEFAULT_GRACEFUL_SHUTDOWN_S,
        help=(
            "segundos que se espera a requests/WebSockets en curso al apagar; "
            "luego se cancelan y el lifespan shutdown corre igual (default: 10s)"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    # inf would reach uvicorn as wait_for(timeout=inf): no bound at all.
    if not (math.isfinite(args.graceful_shutdown_timeout) and args.graceful_shutdown_timeout > 0):
        print("error: --graceful-shutdown-timeout must be a finite number > 0", file=sys.stderr)
        return EXIT_USAGE

    stop_token = token_from_env()
    if stop_token is None:
        print(
            f"error: missing or invalid {STOP_TOKEN_ENV} "
            "(the token is injected via environment, never on the command line)",
            file=sys.stderr,
        )
        return EXIT_USAGE

    app_dir = Path(args.app_dir).resolve()
    if not app_dir.is_dir():
        print(f"error: --app-dir does not exist: {app_dir}", file=sys.stderr)
        return EXIT_USAGE

    control_dir = Path(args.control_dir)
    control_dir.mkdir(parents=True, exist_ok=True)

    # Replicar el comportamiento del CLI de uvicorn (--app-dir): insertar el
    # directorio en sys.path ANTES de resolver el import string de la app.
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))

    config = uvicorn.Config(
        args.app,
        host=args.host,
        port=args.port,
        lifespan="on",  # fail-closed: un lifespan fallido se detecta siempre
        log_level="info",
        timeout_graceful_shutdown=args.graceful_shutdown_timeout,
        # Data's network allowlist must see the TCP peer: never let
        # X-Forwarded-For (or an inherited FORWARDED_ALLOW_IPS) rewrite it.
        proxy_headers=False,
    )
    server = CooperativeUvicornServer(
        config, control_dir, stop_token, poll_interval_s=args.poll_interval
    )
    receipt_written = False
    try:
        server.run()
        receipt_written = maybe_write_receipt(server, control_dir, stop_token)
    except (SystemExit, Exception):
        traceback.print_exc()
    finally:
        lifespan = getattr(server, 'lifespan', None)
        shutdown_failed = (getattr(server, '_lifespan_shutdown_clean', None) is False or
                           getattr(lifespan, 'shutdown_failed', False) is True)
        if not receipt_written and (getattr(server, 'cooperative_stop_requested', False) or shutdown_failed):
            reason = 'lifespan_shutdown_failed' if shutdown_failed else 'cooperative_stop_without_receipt'
            marker = {
                'pid': os.getpid(), 'event': 'unclean_stop', 'reason': reason,
                'at': datetime.now(timezone.utc).isoformat(),
            }
            # Reintentos acotados: un sharing violation transitorio de Windows
            # (antivirus/indexador) no puede borrar la única evidencia.
            for attempt in range(UNCLEAN_MARKER_WRITE_ATTEMPTS):
                try:
                    _atomic_write_json(control_dir / f'unclean-{os.getpid()}.json', marker)
                    break
                except OSError:
                    if attempt + 1 == UNCLEAN_MARKER_WRITE_ATTEMPTS:
                        logging.exception('No se pudo escribir el marcador de parada NO limpia')
                    else:
                        time.sleep(UNCLEAN_MARKER_RETRY_DELAY_S)
    return EXIT_OK if receipt_written else EXIT_NO_RECEIPT


if __name__ == "__main__":
    raise SystemExit(main())
