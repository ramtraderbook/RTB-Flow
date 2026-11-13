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


async def reconcile_classic(storage):
    """Reconcile only classic web LLM runs; milestones retain their own owner."""
    rows = await storage.get_recoverable_classic_runs()
    unresolved = []
    for row in rows:
        nonce = row.get('worker_nonce')
        state = 'unknown'
        if nonce and row.get('worker_handshake'):
            state = await asyncio.to_thread(probe_worker, storage._db._path, nonce)
            if state == 'dead':
                if await storage.mark_worker_interrupted(row['run_id'], nonce):
                    continue
                state = 'unknown'
        unresolved.append((row['run_id'], state))
    return unresolved
