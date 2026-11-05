#!/usr/bin/env python3
"""CLI para el DepthHFRecorder de RTB-Flow v1.0.

Comandos:
  start           Inicia grabación (requiere backend activo)
  status          Muestra estado y datos acumulados (no inicializado: exit 1)
  clean --before  Elimina archivos Parquet anteriores a una fecha

Uso:
  python scripts/depth_recorder_cli.py start
  python scripts/depth_recorder_cli.py status
  python scripts/depth_recorder_cli.py clean --before 2025-03-15
"""
from __future__ import annotations

import argparse
import io
import signal
import sys
import time

try:
    from scripts.recorder_status import uninitialized_recorder_status
except ModuleNotFoundError:  # Ejecución directa: python scripts/<comando>.py
    from recorder_status import uninitialized_recorder_status

# Forzar UTF-8 en stdout/stderr para Windows (evita UnicodeEncodeError con cp1252)
if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

try:
    import requests
except ImportError:
    print("Error: instala 'requests' → pip install requests")
    sys.exit(1)

BASE_URL = "http://localhost:8000/api"
SEPARATOR = "═" * 44


def _get(path: str) -> dict:
    try:
        r = requests.get(f"{BASE_URL}{path}", timeout=15)
        if r.status_code == 503:
            try:
                body = r.json()
            except ValueError:
                body = None
            if uninitialized_recorder_status(path, r.status_code, body) is not None:
                print("Estado: NO INICIALIZADO (DepthHFRecorder)")
                sys.exit(1)  # Conserva el exit code HTTP de versiones anteriores.
        r.raise_for_status()
        return r.json()
    except requests.ConnectionError:
        print(f"Error: Backend no disponible en localhost:8000")
        sys.exit(1)
    except requests.HTTPError as exc:
        detail = exc.response.json().get("detail", str(exc)) if exc.response else str(exc)
        print(f"Error: {detail}")
        sys.exit(1)


def _post(path: str) -> dict:
    try:
        r = requests.post(f"{BASE_URL}{path}", timeout=15)
        r.raise_for_status()
        return r.json()
    except requests.ConnectionError:
        print(f"Error: Backend no disponible en localhost:8000")
        sys.exit(1)
    except requests.HTTPError as exc:
        detail = exc.response.json().get("detail", str(exc)) if exc.response else str(exc)
        print(f"Error: {detail}")
        sys.exit(1)


def _delete(path: str) -> dict:
    try:
        r = requests.delete(f"{BASE_URL}{path}", timeout=15)
        r.raise_for_status()
        return r.json()
    except requests.ConnectionError:
        print(f"Error: Backend no disponible en localhost:8000")
        sys.exit(1)
    except requests.HTTPError as exc:
        detail = exc.response.json().get("detail", str(exc)) if exc.response else str(exc)
        print(f"Error: {detail}")
        sys.exit(1)


def _fmt_mb(mb: float) -> str:
    if mb >= 1024:
        return f"{mb / 1024:.1f} GB"
    return f"{mb:.1f} MB"


def _fmt_snapshots(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def _print_status(data: dict) -> None:
    running = data.get("running", False)
    status_icon = "🟢" if running else "🔴"
    status_txt  = "GRABANDO" if running else "DETENIDO"

    print(SEPARATOR)
    print("DepthRecorder HF — Estado")
    print("─" * 44)

    if running:
        since = data.get("recording_since", "")[:19].replace("T", " ") if data.get("recording_since") else "—"
        dur = data.get("current_session_duration_minutes", 0)
        hours, mins = int(dur // 60), int(dur % 60)
        dur_str = f"{hours}h {mins:02d}min" if hours else f"{mins}min"
        session_snaps = data.get("current_session_snapshots", 0)
        print(f"Estado: {status_icon} {status_txt} desde {since} UTC ({dur_str})")
        print(f"Sesión actual: {_fmt_snapshots(session_snaps)} snapshots")
    else:
        print(f"Estado: {status_icon} {status_txt}")

    print("─" * 44)

    data_dir   = data.get("data_dir", "—")
    date_range = data.get("date_range")
    total_days = data.get("total_days", 0)
    total_snap = data.get("total_snapshots", 0)
    total_mb   = data.get("total_size_mb", 0.0)

    print(f"Directorio: {data_dir}")
    if date_range:
        print(f"Rango disponible: {date_range['from']} → {date_range['to']}")
    else:
        print("Rango disponible: (sin datos)")
    print(f"Días con datos: {total_days}")
    print(f"Total snapshots: {_fmt_snapshots(total_snap)}")
    print(f"Tamaño total: {_fmt_mb(total_mb)}")

    files = data.get("files", [])
    if files:
        print()
        print("Archivos:")
        for f in files:
            line = (
                f"  {f['date']}.parquet"
                f"  {_fmt_snapshots(f['snapshots'])} snapshots"
                f"  {_fmt_mb(f['size_mb'])}"
            )
            print(line)

    print(SEPARATOR)


def cmd_start() -> None:
    """Inicia grabación y espera Ctrl+C para detener."""
    # Verificar si ya está corriendo
    data = _get("/recorder/depth-hf/status")
    if data.get("running"):
        since = data.get("recording_since", "")[:19].replace("T", " ") if data.get("recording_since") else "—"
        print(f"El recorder ya está activo desde {since} UTC")
        print("Para detenerlo: Ctrl+C o python scripts/depth_recorder_cli.py status")
        return

    # Iniciar
    _post("/recorder/depth-hf/start")
    print(SEPARATOR)
    print("DepthRecorder HF — Sesión iniciada")
    print("─" * 44)
    print("Grabando 1 snapshot/segundo del orderbook...")
    print("Presiona Ctrl+C para detener.")
    print(SEPARATOR)

    # Handler de Ctrl+C
    def _on_stop(signum, frame):
        print("\n")
        print("Deteniendo grabación...")
        try:
            summary = _post("/recorder/depth-hf/stop")
            dur = summary.get("session_duration_minutes", 0)
            hours, mins = int(dur // 60), int(dur % 60)
            dur_str = f"{hours}h {mins:02d}min" if hours else f"{mins}min"
            snaps = summary.get("session_snapshots", 0)
            data_dir = summary.get("data_dir", "—")
            date_range = summary.get("date_range") or {}
            total_files = summary.get("total_files", 0)
            total_mb = summary.get("total_size_mb", 0.0)

            print(SEPARATOR)
            print("DepthRecorder HF — Sesión finalizada")
            print("─" * 44)
            print(f"Datos guardados en: {data_dir}")
            if date_range:
                print(f"Rango: {date_range.get('from', '?')} → {date_range.get('to', '?')}")
            print(f"Snapshots esta sesión: {_fmt_snapshots(snaps)}")
            print(f"Duración: {dur_str}")
            print("─" * 44)
            print(f"Total acumulado: {total_files} días | {_fmt_mb(total_mb)}")
            print(SEPARATOR)
        except Exception as exc:
            print(f"Error al detener: {exc}")
        sys.exit(0)

    signal.signal(signal.SIGINT, _on_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_stop)

    # Bucle de espera (actualiza contador cada 30s)
    session_start = time.time()
    try:
        while True:
            time.sleep(30)
            elapsed = int(time.time() - session_start)
            hours, rem = divmod(elapsed, 3600)
            mins = rem // 60
            dur_str = f"{hours}h {mins:02d}min" if hours else f"{mins}min"
            try:
                data = _get("/recorder/depth-hf/status")
                snaps = data.get("current_session_snapshots", 0)
                print(f"  [{dur_str}] {_fmt_snapshots(snaps)} snapshots grabados", flush=True)
            except SystemExit:
                raise
            except Exception:
                print(f"  [{dur_str}] (backend no disponible temporalmente, reintentando...)", flush=True)
    except SystemExit:
        pass


def cmd_status() -> None:
    """Muestra estado y datos acumulados."""
    data = _get("/recorder/depth-hf/status")
    _print_status(data)


def cmd_clean(before_date: str) -> None:
    """Elimina archivos anteriores a before_date con confirmación."""
    # Verificar qué se va a borrar
    data = _get("/recorder/depth-hf/status")
    files = data.get("files", [])
    to_delete = [f for f in files if f["date"] < before_date]

    if not to_delete:
        print(f"No hay archivos anteriores a {before_date} para eliminar.")
        return

    total_mb = sum(f["size_mb"] for f in to_delete)
    print(
        f"¿Eliminar {len(to_delete)} archivos ({_fmt_mb(total_mb)}) "
        f"anteriores a {before_date}? [s/N] ",
        end="",
        flush=True,
    )
    answer = input().strip().lower()
    if answer not in ("s", "si", "sí", "y", "yes"):
        print("Operación cancelada.")
        return

    result = _delete(f"/recorder/depth-hf/clean?before={before_date}")
    deleted = result.get("deleted_files", 0)
    freed   = result.get("freed_mb", 0.0)
    remaining = result.get("remaining_files", 0)
    print(f"Eliminados {deleted} archivos. Liberados {_fmt_mb(freed)}. Quedan {remaining} archivos.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="CLI para el DepthHFRecorder de RTB-Flow v1.0",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("start", help="Inicia grabación (Ctrl+C para detener)")
    subparsers.add_parser("status", help="Muestra estado y datos acumulados; no inicializado: exit 1")

    clean_parser = subparsers.add_parser("clean", help="Elimina archivos anteriores a una fecha")
    clean_parser.add_argument(
        "--before",
        required=True,
        metavar="YYYY-MM-DD",
        help="Eliminar archivos anteriores a esta fecha",
    )

    args = parser.parse_args()

    if args.command == "start":
        cmd_start()
    elif args.command == "status":
        cmd_status()
    elif args.command == "clean":
        cmd_clean(args.before)


if __name__ == "__main__":
    main()
