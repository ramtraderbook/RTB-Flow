"""Append-only SHA-256 chained JSONL records and single-instance lock."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path

from .models import ChainError, LockError, TornRecordError

GENESIS_HASH = '0' * 64
_IN_PROCESS_LOCKS: set[str] = set()


def canonical_json(payload) -> str:
    return json.dumps(payload, sort_keys=True, separators=(',', ':'),
                      ensure_ascii=False, allow_nan=False)


def _record_hash(record: dict) -> str:
    payload = {key: value for key, value in record.items() if key != 'hash'}
    return hashlib.sha256(canonical_json(payload).encode('utf-8')).hexdigest()


@dataclass
class ChainRead:
    records: list[dict]
    issues: list[str]
    torn: bool
    valid: bool


def load_chain(path: Path) -> ChainRead:
    path = Path(path)
    if not path.is_file():
        return ChainRead([], [], False, True)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return ChainRead([], [f'cannot read records: {exc}'], False, False)
    issues: list[str] = []
    torn = False
    if raw and not raw.endswith(b'\n'):
        torn = True
        issues.append(
            f'torn last line: records file does not end with newline: {path}')
    lines = raw.split(b'\n')
    if raw.endswith(b'\n'):
        lines = lines[:-1]
    records: list[dict] = []
    prev_hash = GENESIS_HASH
    for index, line in enumerate(lines, start=1):
        if not line:
            issues.append(f'blank line at line {index}')
            continue
        try:
            text = line.decode('utf-8')
            record = json.loads(text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            if index == len(lines):
                torn = True
                issues.append(f'torn last line at line {index}: {exc}')
            else:
                issues.append(f'invalid JSON at line {index}: {exc}')
            continue
        if not isinstance(record, dict):
            issues.append(f'line {index}: record must be an object')
            continue
        if record.get('seq') != index:
            issues.append(
                f'line {index}: seq mismatch (got {record.get("seq")!r})')
        if record.get('prev_hash') != prev_hash:
            issues.append(f'line {index}: prev_hash mismatch')
        expected = record.get('hash')
        actual = _record_hash(record)
        if expected != actual:
            issues.append(f'line {index}: hash mismatch')
        prev_hash = expected if isinstance(expected, str) else actual
        records.append(record)
    return ChainRead(records, issues, torn, not issues)


class ChainWriter:
    """Tail-cached append writer built from one verified chain read."""

    def __init__(self, path: Path, *, last_seq: int = 0,
                 last_hash: str = GENESIS_HASH):
        self.path = Path(path)
        self.last_seq = int(last_seq)
        self.last_hash = str(last_hash)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_chain(cls, path: Path, chain: ChainRead) -> 'ChainWriter':
        if not chain.valid:
            if chain.torn:
                raise TornRecordError('; '.join(chain.issues))
            raise ChainError('; '.join(chain.issues))
        if chain.records:
            last = chain.records[-1]
            return cls(path, last_seq=len(chain.records),
                       last_hash=str(last['hash']))
        return cls(path, last_seq=0, last_hash=GENESIS_HASH)

    def append(self, record: dict) -> dict:
        body = dict(record)
        body.pop('hash', None)
        body.pop('prev_hash', None)
        body.pop('seq', None)
        body['seq'] = self.last_seq + 1
        body['prev_hash'] = self.last_hash
        body['hash'] = _record_hash(body)
        line = (canonical_json(body) + '\n').encode('utf-8')
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        if hasattr(os, 'O_BINARY'):
            flags |= os.O_BINARY
        fd = os.open(self.path, flags, 0o644)
        try:
            view = memoryview(line)
            total = 0
            while total < len(view):
                written = os.write(fd, view[total:])
                if written <= 0:
                    raise OSError('short write appending record')
                total += written
            os.fsync(fd)
        finally:
            os.close(fd)
        self.last_seq += 1
        self.last_hash = str(body['hash'])
        return body


def append_record(path: Path, record: dict) -> dict:
    path = Path(path)
    chain = load_chain(path)
    writer = ChainWriter.from_chain(path, chain)
    return writer.append(record)


def verify_chain(path: Path) -> list[str]:
    return load_chain(path).issues


class StateLock:
    """Single-instance lock inside the state directory."""

    def __init__(self, state_dir: Path):
        self.state_dir = Path(state_dir)
        self.lock_path = self.state_dir / '.combo_live.lock'
        self._handle = None
        self._key = str(self.lock_path.resolve())

    def __enter__(self):
        if self._key in _IN_PROCESS_LOCKS:
            raise LockError(
                f'state directory is already locked: {self.state_dir}')
        self.state_dir.mkdir(parents=True, exist_ok=True)
        handle = open(self.lock_path, 'a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b'\0')
                    handle.flush()
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise LockError(
                        f'state directory is already locked: {self.state_dir}'
                    ) from exc
            else:
                import fcntl
                try:
                    fcntl.flock(handle.fileno(),
                                fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    raise LockError(
                        f'state directory is already locked: {self.state_dir}'
                    ) from exc
        except Exception:
            handle.close()
            raise
        _IN_PROCESS_LOCKS.add(self._key)
        self._handle = handle
        return self

    def __exit__(self, exc_type, exc, tb):
        handle = self._handle
        self._handle = None
        _IN_PROCESS_LOCKS.discard(self._key)
        if handle is None:
            return False
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                import fcntl
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
        finally:
            handle.close()
        return False


__all__ = [
    'ChainRead', 'ChainWriter', 'GENESIS_HASH', 'StateLock', 'append_record',
    'canonical_json', 'load_chain', 'verify_chain',
]
