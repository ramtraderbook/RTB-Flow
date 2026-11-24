"""Detached per-user authentication for campaign session snapshots."""
from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import logging
import os
import stat
import re
import tempfile
from pathlib import Path

_SCHEMA = 'rtb-evidence-sig-v1'
_ALG = 'HMAC-SHA256'


class _Blob(ctypes.Structure):
    _fields_ = [('size', ctypes.c_ulong), ('data', ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    source = _Blob(len(data), buffer)
    result = _Blob()
    crypt = ctypes.windll.crypt32
    kernel = ctypes.windll.kernel32
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    fn.restype = ctypes.c_int
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(result)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree(result.data)


def _key_path() -> Path:
    override = os.environ.get('RTB_EVIDENCE_KEY_PATH')
    if override:
        logging.getLogger(__name__).warning('RTB_EVIDENCE_KEY_PATH override is active')
        return Path(override)
    if os.name == 'nt':
        return Path(os.environ['LOCALAPPDATA']) / 'RTB-Flow' / 'evidence_hmac.key'
    return Path.home() / '.local' / 'share' / 'RTB-Flow' / 'evidence_hmac.key'


def _read_key(path: Path) -> bytes:
    if os.name == 'nt':
        return path.read_bytes()
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise PermissionError('evidence key must be owned by current user and mode 0600')
        return stream.read()


def load_key() -> tuple[str, bytes]:
    stored = _read_key(_key_path())
    key = _dpapi(stored, False) if os.name == 'nt' else stored
    if len(key) != 32:
        raise ValueError('invalid evidence key')
    return hashlib.sha256(key).hexdigest()[:16], key


def load_or_create_key() -> tuple[str, bytes]:
    path = _key_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        stored = _read_key(path)
    except FileNotFoundError:
        key = os.urandom(32)
        protected = _dpapi(key, True) if os.name == 'nt' else key
        # Publish fully written bytes without replacing another process's key.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=True) as temp:
            if os.name != 'nt':
                os.chmod(temp.name, 0o600)
            temp.write(protected)
            temp.flush()
            os.fsync(temp.fileno())
            try:
                os.link(temp.name, path)
                logging.getLogger(__name__).warning('Created evidence signing key %s', hashlib.sha256(key).hexdigest()[:16])
            except FileExistsError:
                pass
        stored = _read_key(path)
    key = _dpapi(stored, False) if os.name == 'nt' else stored
    if len(key) != 32:
        raise ValueError('invalid evidence key')
    return hashlib.sha256(key).hexdigest()[:16], key


def _canonical(envelope: dict) -> bytes:
    return json.dumps(envelope, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def _signature_path(path: Path) -> Path:
    return path.with_name(path.name + '.sig')


def sign_bytes(path, payload: bytes, signing_key: tuple[str, bytes]) -> None:
    """Publish a signature for the exact bytes supplied, without key I/O or fsync."""
    path = Path(path)
    key_id, key = signing_key
    envelope = {'schema': _SCHEMA, 'key_id': key_id, 'payload_sha256': hashlib.sha256(payload).hexdigest()}
    signature = {**envelope, 'alg': _ALG, 'mac': hmac.new(key, _canonical(envelope), hashlib.sha256).hexdigest()}
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(_canonical(signature))
        os.replace(name, _signature_path(path))
    finally:
        if os.path.exists(name):
            os.unlink(name)


def sign_snapshot(path) -> None:
    path = Path(path)
    sign_bytes(path, path.read_bytes(), load_or_create_key())


def _verify_bytes(payload: bytes, signature: bytes, expected_key_id: str | None = None) -> tuple[bool, str | None]:
    try:
        sig = json.loads(signature)
        if not isinstance(sig, dict) or set(sig) != {'schema', 'key_id', 'alg', 'payload_sha256', 'mac'}:
            raise ValueError()
        if sig['schema'] != _SCHEMA or sig['alg'] != _ALG:
            raise ValueError()
        for field, length in [('key_id', 16), ('payload_sha256', 64), ('mac', 64)]:
            if not isinstance(sig[field], str) or not re.fullmatch('[0-9a-f]{%d}' % length, sig[field]):
                raise ValueError()
    except (ValueError, TypeError, UnicodeError):
        return False, 'malformed_signature'
    try:
        key_id, key = load_key()
    except FileNotFoundError:
        return False, 'key_missing'
    if (expected_key_id is not None and not hmac.compare_digest(sig['key_id'], expected_key_id)) or not hmac.compare_digest(sig['key_id'], key_id):
        return False, 'key_mismatch'
    if not hmac.compare_digest(sig['payload_sha256'], hashlib.sha256(payload).hexdigest()):
        return False, 'payload_hash_mismatch'
    envelope = {k: sig[k] for k in ('schema', 'key_id', 'payload_sha256')}
    expected = hmac.new(key, _canonical(envelope), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig['mac'], expected):
        return False, 'bad_mac'
    return True, None


def verify_snapshot(path) -> tuple[bool, str | None]:
    path = Path(path)
    try:
        signature = _signature_path(path).read_bytes()
    except FileNotFoundError:
        return False, 'unsigned'
    return _verify_bytes(path.read_bytes(), signature)
