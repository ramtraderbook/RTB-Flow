"""Lock exclusivo inter-proceso para el reclaim del writer marker (C1, JD r2).

El compare-and-delete del reclaim (re-read → compare → remove → create O_EXCL)
son varias syscalls SIN atomicidad entre procesos: dos reclamadores pueden
re-leer el MISMO marker stale (ambos matchean el ``expected_raw``), y el
perdedor ejecutar su remove YA DECIDIDO sobre el marker FRESCO del ganador —
dos writers sobre el mismo árbol parquet (data de mercado irrecuperable).
Este lock serializa la sección crítica completa a nivel SO:

- Windows: ``msvcrt.locking(LK_NBLCK)`` sobre 1 byte del lock file.
- POSIX: ``fcntl.flock(LOCK_EX | LOCK_NB)``.

Adquisición NO bloqueante (un solo intento, sin retries): contención
significa que otro reclaim está corriendo AHORA MISMO — el caller debe
fail-closed (no reclamar, retornar False). Nunca se hace retry con sleep
porque los recorders llaman esto desde código async y bloquearía el event
loop; el supervisor reintenta el start igual.

Ciclo de vida del lock file (``.writer_lock.reclaim``): se crea con O_CREAT
(no EXCL) y NUNCA se borra — borrar un lock file habilita la carrera clásica
unlink-vs-open (un tercero puede lockear un inode ya huérfano mientras otro
crea el archivo nuevo). Un lock file residual es inocuo: los locks
flock/msvcrt los libera el SO cuando el holder muere (test:
``test_reclaim_lock_released_by_dead_holder_does_not_block_next_reclaim``),
así que jamás se convierte en un outage permanente.

NOTA de duplicación deliberada: ``scripts/supervisor.py`` mantiene su propia
copia (``_reclaim_lock``) porque es un script standalone que corre SIN el
root del repo en ``sys.path`` — no puede importar ``backend.*``. Ambas copias
DEBEN lockear el mismo path (``<marker>.reclaim``) con el mismo primitivo;
si cambiás la semántica acá, revisá también la copia del supervisor.
"""
from __future__ import annotations

import contextlib
import logging
import os
import sys
from typing import Iterator

logger = logging.getLogger(__name__)

_IS_WINDOWS = sys.platform.startswith("win") or os.name == "nt"

RECLAIM_LOCK_SUFFIX = ".reclaim"


def reclaim_lock_path(marker_path: str) -> str:
    """Path del lock file compañero de un writer marker."""
    return os.fspath(marker_path) + RECLAIM_LOCK_SUFFIX


@contextlib.contextmanager
def reclaim_lock(lock_path: str) -> Iterator[bool]:
    """Context manager del lock de reclaim. Yields True si se adquirió.

    False ⇒ el lock está ocupado por otro proceso o el intento falló — el
    caller DEBE tratarlo como fail-closed (no tocar el marker). El lock se
    libera al salir del ``with``; si el proceso muere, lo libera el SO.
    """
    fd: int | None = None
    acquired = False
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
        if _IS_WINDOWS:
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        acquired = True
    except OSError as exc:
        logger.warning(
            "reclaim lock %s NO adquirido (%s) — otro reclaim en curso; fail-closed",
            lock_path, exc,
        )
    try:
        yield acquired
    finally:
        if fd is not None:
            if acquired:
                try:
                    if _IS_WINDOWS:
                        import msvcrt
                        os.lseek(fd, 0, os.SEEK_SET)
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            os.close(fd)
