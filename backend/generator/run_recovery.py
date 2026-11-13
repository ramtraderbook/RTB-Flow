"""Non-blocking, nonce-bound worker lease; no process is adopted or signalled."""
from __future__ import annotations

import asyncio
import errno
import os
import re
from pathlib import Path


def lease_path(db_path: str, nonce: str) -> Path:
    if not re.fullmatch(r'[0-9a-f]{32}', nonce):
        raise ValueError('invalid worker nonce')
    db = Path(db_path).resolve()
    return db.parent / (db.name + '.worker-' + nonce + '.lease')


def _lock(file):
    file.seek(0)
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def create_lease(db_path: str, nonce: str):
    """Worker creates and holds its unique lease throughout execution."""
    file = open(lease_path(db_path, nonce), 'x+b')
    try:
        file.write((' ' + nonce).encode('ascii'))
        file.flush()
        os.fsync(file.fileno())
        _lock(file)
        return file
    except BaseException:
        file.close()
        raise


def probe_worker(db_path: str, nonce: str) -> str:
    """A released verified lock proves death only after the DB handshake."""
    try:
        with open(lease_path(db_path, nonce), 'r+b') as file:
            file.seek(1)
            if file.read() != nonce.encode('ascii'):
                return 'unknown'
            try:
                _lock(file)
            except OSError as exc:
                if getattr(exc, 'winerror', None) == 33 or exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    return 'alive'
                return 'unknown'
            return 'dead'
    except (OSError, ValueError):
        return 'unknown'


def remove_dead_lease(db_path: str, nonce: str) -> bool:
    """Delete only a verified lease while exclusively holding its OS lock."""
    try:
        path = lease_path(db_path, nonce)
        if os.name == 'nt':
            import ctypes
            import msvcrt
            from ctypes import wintypes
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            kernel.CreateFileW.restype = wintypes.HANDLE
            kernel.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            kernel.SetFileInformationByHandle.restype = wintypes.BOOL
            handle = kernel.CreateFileW(str(path), 0x80000000 | 0x40000000 | 0x10000, 7, None, 3, 0x80, None)
            if handle == wintypes.HANDLE(-1).value:
                return ctypes.get_last_error() == 2  # ERROR_FILE_NOT_FOUND
            try:
                fd = msvcrt.open_osfhandle(handle, os.O_RDWR | os.O_BINARY)
            except BaseException:
                kernel.CloseHandle(handle)
                raise
            file = os.fdopen(fd, 'r+b')
        else:
            file = open(path, 'r+b')
        with file:
            file.seek(1)
            if file.read() != nonce.encode('ascii'):
                return False
            _lock(file)
            if os.name == 'nt':
                disposition = wintypes.BOOL(True)
                return bool(kernel.SetFileInformationByHandle(msvcrt.get_osfhandle(file.fileno()), 4, ctypes.byref(disposition), ctypes.sizeof(disposition)))
            if os.stat(path).st_ino != os.fstat(file.fileno()).st_ino:
                return False
            os.unlink(path)
            return True
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        return False


async def cleanup_terminal_lease(storage, run_id: str, nonce: str) -> None:
    if await asyncio.to_thread(remove_dead_lease, storage._db._path, nonce):
        await storage.clear_terminal_worker_lease(run_id, nonce)


async def reconcile_classic(storage):
    """Reconcile only classic web LLM runs; milestones retain their own owner."""
    rows = await storage.get_recoverable_classic_runs()
    unresolved = []
    for row in rows:
        nonce = row.get('worker_nonce')
        if row.get('status') in ('completed', 'stopped', 'error', 'failed', 'interrupted'):
            if nonce:
                await cleanup_terminal_lease(storage, row['run_id'], nonce)
            continue
        state = 'unknown'
        if nonce and row.get('worker_handshake'):
            state = await asyncio.to_thread(probe_worker, storage._db._path, nonce)
            if state == 'dead':
                if await storage.mark_worker_interrupted(row['run_id'], nonce):
                    await cleanup_terminal_lease(storage, row['run_id'], nonce)
                    continue
                current = await storage.get_run_detail(row['run_id'])
                if current is None or current.get('status') in ('completed', 'stopped', 'error', 'failed', 'interrupted'):
                    if current is not None and current.get('worker_nonce') == nonce:
                        await cleanup_terminal_lease(storage, row['run_id'], nonce)
                    continue
                state = 'unknown'
            elif state == 'unknown':
                # The worker may have completed and removed its lease after the
                # snapshot: re-read before reporting it as unresolved.
                current = await storage.get_run_detail(row['run_id'])
                if current is None or current.get('status') in ('completed', 'stopped', 'error', 'failed', 'interrupted'):
                    continue
        unresolved.append((row['run_id'], state))
    return unresolved
