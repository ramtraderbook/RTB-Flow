"""Fail-closed loader for the pinned native indicator engine."""
from hashlib import file_digest
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import pickle
import pickletools

from backend_nautilus.native.footprint_native import _open_locked_artifact

SOURCE_SHA256 = 'ae3e85259a946e5b069263d8b404f96354e60fab9c8e3b06e28e7cd80f466576'
PINNED_SHA256 = 'c644b8d8aa509b4447b2b1777dc1431c52c3961be1f5c15c2ffafa6db5ce23b2'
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
    if type(value) is tuple and len(value) in (27, 28):
        funding = value[22]
        if type(funding) is tuple and len(funding) == 8:
            next_time = funding[3]
            digits = next_time.removeprefix('-') if type(next_time) is str else ''
            if not digits or not digits.isascii() or not digits.isdecimal():
                raise ValueError('invalid funding state')
        if type(funding) is tuple and len(funding) == 8 and funding[7] is not None:
            try:
                cached = _safe_load_checkpoint(funding[7])
                _validate_funding_cache(cached)
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError('invalid funding state') from exc
        _validate_net_checkpoint(value[23])
        _validate_liquidation_checkpoint(value[26])
    return value


def _validate_liquidation_checkpoint(state):
    """Validate the liquidation slot's exact builtin checkpoint shape."""
    def fail():
        raise ValueError('invalid liquidation state')

    def record(value, types):
        if type(value) is not tuple or len(value) != len(types):
            fail()
        for item, expected in zip(value, types):
            if expected is not None and type(item) not in expected:
                fail()

    def sequence(value, length=None, maximum=None):
        if (type(value) is not list or (length is not None and len(value) != length)
                or (maximum is not None and len(value) > maximum)):
            fail()

    f, i, b, s = (float,), (int,), (bool,), (str,)
    optional_float, optional_str = (float, type(None)), (str, type(None))

    def summary(value):
        record(value, (f, f, i, i, f, f, f, i, f, f, s, s))

    def closed(value):
        record(value, (f, f, f, f, None, s, f, s, b, s, s, s, f, f,
                       optional_float, optional_float))
        summary(value[4])

    def event(value):
        record(value, (i, f, f, f, s, b, f, b, optional_str, i, f, None))
        if value[11] is not None:
            closed(value[11])

    def events(value, maximum):
        sequence(value, maximum=maximum)
        for entry in value:
            event(entry)

    record(state, (b, b, i, None, None, None, None, None, None, None, f, b, b, None))
    events(state[3], 200)
    events(state[4], 50)
    events(state[5], 500)
    sequence(state[6], length=5)
    for period in state[6]:
        record(period, (f, f, i, i, f, f, i, f, f, f, f, i, i))
    sequence(state[7], length=5)
    for window, cap in zip(state[7], (57600, 115200, 172800, 1209600, 5184000)):
        events(window, cap)
    sequence(state[8], length=5)
    for history, cap in zip(state[8], (96, 64, 24, 42, 30)):
        sequence(history, maximum=cap)
        for entry in history:
            record(entry, (f, i))
    sequence(state[9], length=5)
    for snapshot in state[9]:
        closed(snapshot)
    sequence(state[13], length=5)
    if any(type(flag) is not bool for flag in state[13]):
        fail()


def _validate_funding_cache(cached):
    keys = ('funding_rate_current', 'funding_rate_annualized', 'next_funding_time',
            'next_funding_countdown_s', 'funding_direction', 'funding_trend',
            'funding_hours_in_zone', 'funding_prev_settlement', 'funding_avg_recent', 'funding_history')
    if type(cached) is not dict or tuple(cached) != keys:
        raise ValueError('invalid funding state')
    for key in (keys[0], keys[1], keys[3], keys[6], keys[8]):
        if type(cached[key]) is not float:
            raise ValueError('invalid funding state')
    if type(cached[keys[2]]) is not int or (cached[keys[7]] is not None and type(cached[keys[7]]) is not float):
        raise ValueError('invalid funding state')
    if type(cached[keys[4]]) is not str or cached[keys[4]] not in ('long_pays', 'short_pays', 'neutral'):
        raise ValueError('invalid funding state')
    if type(cached[keys[5]]) is not str or cached[keys[5]] not in ('rising', 'falling', 'flat'):
        raise ValueError('invalid funding state')
    history = cached[keys[9]]
    if type(history) is not list or len(history) > 48:
        raise ValueError('invalid funding state')
    for entry in history:
        if (type(entry) is not dict or tuple(entry) != ('rate', 'timestamp')
                or type(entry['rate']) is not float or type(entry['timestamp']) is not float):
            raise ValueError('invalid funding state')


def _validate_net_checkpoint(net):
    if type(net) is not tuple or len(net) != 12:
        raise ValueError('invalid net_positions state')
    result, has_data, rows, cursor, cached = net[5], net[6], net[9], net[10], net[11]
    if type(has_data) is not bool or type(cursor) is not int:
        raise ValueError('invalid net_positions state')
    if has_data and (result is None or type(cached) is not dict):
        raise ValueError('invalid net_positions state')
    if cached is not None:
        keys = ('net_ls_ratio', 'net_long_pct', 'net_short_pct', 'net_trend_1h',
                'net_trend_4h', 'net_percentile_7d', 'net_divergence', 'timestamp')
        labels = {('NEUTRAL', 'NEUTRAL'), ('BULLISH_DIVERGENCE', 'WHALES_BUYING_DIP'),
                  ('BEARISH_DIVERGENCE', 'WHALES_SELLING_PUMP'),
                  ('BULLISH_CONFIRMATION', 'TREND_CONFIRM'), ('BEARISH_CONFIRMATION', 'TREND_CONFIRM')}
        if (type(cached) is not dict or tuple(cached) != keys
                or any(type(cached[k]) is not float for k in keys[:3])
                or any(type(cached[k]) is not str or cached[k] not in ('flat', 'rising', 'falling') for k in keys[3:5])
                or (cached[keys[5]] is not None and type(cached[keys[5]]) is not float)
                or type(cached[keys[7]]) is not int):
            raise ValueError('invalid net_positions state')
        div = cached[keys[6]]
        if (type(div) is not dict or tuple(div) != ('type', 'signal', 'ratio_change', 'price_change_pct')
                or type(div['type']) is not str or type(div['signal']) is not str
                or (div['type'], div['signal']) not in labels
                or type(div['ratio_change']) is not float or type(div['price_change_pct']) is not float):
            raise ValueError('invalid net_positions state')
    if result is not None:
        if type(result) is not tuple or len(result) != 11:
            raise ValueError('invalid net_positions state')
        trends = ('flat', 'rising', 'falling')
        labels = {('NEUTRAL', 'NEUTRAL'), ('BULLISH_DIVERGENCE', 'WHALES_BUYING_DIP'),
                  ('BEARISH_DIVERGENCE', 'WHALES_SELLING_PUMP'),
                  ('BULLISH_CONFIRMATION', 'TREND_CONFIRM'), ('BEARISH_CONFIRMATION', 'TREND_CONFIRM')}
        if (type(result[3]) is not str or type(result[4]) is not str or result[3] not in trends or result[4] not in trends
                or type(result[6]) is not str or type(result[7]) is not str or (result[6], result[7]) not in labels):
            raise ValueError('invalid net_positions state')
    if rows is not None:
        if type(rows) is not list or not 0 <= cursor <= len(rows):
            raise ValueError('invalid net_positions state')
        for row in rows[cursor:]:
            if (type(row) is not dict or 'timestamp' not in row or type(row['timestamp']) is not int
                    or any(type(key) is not str or type(item) not in (int, float, str, bool, type(None))
                           for key, item in row.items())):
                raise ValueError('invalid net_positions state')
    elif cursor != 0:
        raise ValueError('invalid net_positions state')


def _restore_engine(state):
    engine = IndicatorEngine()
    engine.__setstate__(state)
    return engine
