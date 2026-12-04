"""Fail-closed loader for the pinned native indicator engine."""
from hashlib import file_digest
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import pickle
import pickletools

from backend_nautilus.native.footprint_native import _open_locked_artifact

SOURCE_SHA256 = '47bf096f6e782cdc191db7ce3c7ba762a859729b8a9566f5c75d0f3a070da633'
PINNED_SHA256 = '68f5866b9ab41e3ce52331754871a269e330766e670edc26d4d26bc78201990e'
PYD_PATH = Path(__file__).resolve().parent / "artifacts" / PINNED_SHA256[:16] / "rtb_indicator_engine.pyd"
_loaded = None


def load_native(expected_sha256=PINNED_SHA256):
    """Verify the artifact under a deny-write lock and load it in place."""
    global _loaded
    try:
        path = PYD_PATH.resolve(strict=True)
        with _open_locked_artifact(path) as artifact:
            if file_digest(artifact, "sha256").hexdigest() != expected_sha256:
                raise ValueError(f"SHA-256 mismatch for {PYD_PATH}")
            if _loaded is None:
                loader = ExtensionFileLoader("rtb_indicator_engine", str(path))
                spec = spec_from_loader(loader.name, loader)
                if spec is None:
                    raise ImportError("extension loader did not produce a module spec")
                module = module_from_spec(spec)
                loader.exec_module(module)
                module.IndicatorEngine
                _loaded = module
            return _loaded
    except Exception as error:
        raise ImportError(f"native indicator engine unavailable or invalid: {error}") from error


IndicatorEngine = load_native().IndicatorEngine


def _safe_load_checkpoint(data):
    """Decode only pickle opcodes that construct exact builtin values."""
    allowed = frozenset({
        'PROTO', 'FRAME', 'STOP', 'MARK', 'NONE', 'NEWTRUE', 'NEWFALSE',
        'BININT', 'BININT1', 'BININT2', 'LONG1', 'LONG4', 'INT', 'LONG',
        'FLOAT', 'BINFLOAT', 'BINUNICODE', 'SHORT_BINUNICODE', 'BINUNICODE8',
        'UNICODE', 'BINBYTES', 'SHORT_BINBYTES', 'BINBYTES8', 'EMPTY_TUPLE',
        'TUPLE', 'TUPLE1', 'TUPLE2', 'TUPLE3', 'EMPTY_LIST', 'LIST',
        'APPEND', 'APPENDS', 'EMPTY_DICT', 'DICT', 'SETITEM', 'SETITEMS',
        'MEMOIZE', 'BINPUT', 'LONG_BINPUT', 'BINGET', 'LONG_BINGET',
        'PUT', 'GET', 'POP', 'POP_MARK', 'DUP',
    })
    try:
        if type(data) is not bytes or any(op.name not in allowed for op, _, _ in pickletools.genops(data)):
            raise ValueError('invalid engine state')
        value = pickle.loads(data)
        def plain(obj, seen):
            if type(obj) in (type(None), bool, int, float, str, bytes):
                return True
            if type(obj) not in (tuple, list, dict) or id(obj) in seen:
                return False
            seen.add(id(obj))
            items = (*obj.keys(), *obj.values()) if type(obj) is dict else obj
            result = all(plain(item, seen) for item in items)
            seen.remove(id(obj))
            return result
        if not plain(value, set()):
            raise ValueError('invalid engine state')
    except Exception as exc:
        raise ValueError('invalid engine state') from exc
    if type(value) is tuple and len(value) == 24:
        funding = value[22]
        if type(funding) is tuple and len(funding) == 8 and funding[7] is not None:
            try:
                _safe_load_checkpoint(funding[7])
            except ValueError as exc:
                raise ValueError('invalid funding state') from exc
    return value


def _restore_engine(state):
    engine = IndicatorEngine()
    engine.__setstate__(state)
    return engine
