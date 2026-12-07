"""Isolated fused VP kernel adapter; never installed into operational code.

The caller owns the Python calculator and its profile. This is not a stateful
Rust actor and does not replace any production method.
"""
from importlib.machinery import ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import inspect
import textwrap
import struct

_ARTIFACT = Path(__file__).resolve().parent / "crate" / "target" / "release" / "rtb_vp_actor.pyd"
_loader = ExtensionFileLoader("rtb_vp_actor", str(_ARTIFACT))
_spec = spec_from_loader(_loader.name, _loader)
_native = module_from_spec(_spec)
_loader.exec_module(_native)


def enriched(calc, price):
    """Return compute, nearest HVN/LVN, shape and bias in one native call."""
    raw = _native.vp_compute_core(calc._profile, calc._sorted_levels(),
                                  0.70, price, 0.30, 0.20, 3, 0.65, 0.35)
    if raw is None:
        return {}, None, None, None, None
    vpoc, vah, val, total, hvn, lvn, shape, bias = raw
    return ({"vpoc": vpoc, "vah": vah, "val": val,
             "total_volume": round(total, 4)},
            hvn if price else None, lvn if price else None, shape, bias)


def fused_get_indicators():
    """Compile an isolated wrapper with one trade-profile boundary per TF.

    All other publication logic remains the canonical Python source. Refuse
    to install if its expected structure changed rather than silently diverge.
    """
    from backend_nautilus.indicators.general import volume_profile as vp
    source = textwrap.dedent(inspect.getsource(vp.VolumeProfileCalculator.get_indicators))
    replacements = (
        ('vp = calc.compute(include_profile=False)', 'vp, hvn, lvn, shape, bias = calc.publish(price)'),
        ('levels = calc._sorted_levels()', 'pass'),
        ('hvn, lvn = _find_nearest_nodes(calc._profile, price, levels)', 'pass'),
        ('shape, bias = _classify_shape(calc._profile, vp["vpoc"], levels)', 'pass'),
        ('vp = calc.get_current()', 'vp, hvn, lvn = calc.publish(price)'),
        ('hvn, lvn = calc.nearest_nodes(price)', 'pass'),
    )
    for old, new in replacements:
        if source.count(old) != 1:
            raise RuntimeError('Unexpected get_indicators source: ' + old)
        source = source.replace(old, new)
    namespace = dict(vars(vp))
    exec(compile(source, '<isolated fused VP publication>', 'exec'), namespace)
    return namespace['get_indicators']


def fused_update_trade(native):
    """Keep the wrapper's persistence shape while batching VP tick state."""
    from backend_nautilus.indicators.general import volume_profile as vp
    source = textwrap.dedent(inspect.getsource(vp.VolumeProfileCalculator.update_trade))
    old = 'removed, _ = self._naked.check_touched(price)'
    replacement = '''periods = (_period_start_ms(ts_ms, TIMEFRAMES_VP["4h"][0]),
               _period_start_ms(ts_ms, TIMEFRAMES_VP["1D"][0]),
               _week_start_ms(ts_ms))
    tfs = ("4h", "1D", "1W")
    previous = tuple(self._bar_starts[tf] for tf in tfs)
    removed, closed_4h, closed_1d, closed_1w = _batch_trade(
        self._trade_calcs["4h"], self._trade_calcs["1D"],
        self._trade_calcs["1W"], self._naked, price, qty, is_maker,
        previous, periods)
    for tf, old_start, new_start in zip(tfs, previous, periods):
        if old_start == 0 or new_start > old_start:
            self._bar_starts[tf] = new_start'''
    replacements = [(old, replacement)]
    for tf, name in (("4h", "4h"), ("1D", "1d"), ("1W", "1w")):
        replacements.append((f'closed_{name} = self._update_trade_tf("{tf}", ts_ms, price, qty, is_maker)', 'pass'))
        replacements.append((f'self._naked.add(closed_{name}_bar["vpoc"], "{tf}", date_str, closed_{name}_bar["total_volume"])', 'pass'))
    for old, new in replacements:
        if source.count(old) != 1:
            raise RuntimeError('Unexpected update_trade source: ' + old)
        source = source.replace(old, new)
    namespace = dict(vars(vp), _batch_trade=native.batch_trade)
    exec(compile(source, '<isolated fused VP tick>', 'exec'), namespace)
    return namespace['update_trade']


def _bits(value):
    if type(value) is float:
        return ("float", struct.pack("!d", value))
    if isinstance(value, dict):
        return {key: _bits(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return (type(value).__name__, tuple(_bits(item) for item in value))
    return value


class Differential:
    """Shadow isolated calls against the untouched Python reference."""
    def __init__(self):
        from backend_nautilus.indicators.general import volume_profile as vp
        self.vp = vp
        self.python = {
            "trade": vp._VPCalculator("4h"),
            "trade2": vp._VPCalculator("1D"),
            "kline": vp._KlineVPCalculator("1M", "kline_1h", 12),
            "tracker": vp.NakedVPOCTracker(),
        }
        self.rust = {
            "trade": _native.RustVPCalculator("4h"),
            "trade2": _native.RustVPCalculator("1D"),
            "kline": _native.RustKlineVPCalculator("1M", "kline_1h", 12),
            "tracker": _native.RustNakedVPOCTracker(),
        }

    def call(self, kind, method, *args):
        reference = self.python[kind]
        def invoke_reference():
            if method == "publish":
                value = reference.compute(False)
                if value:
                    levels = reference._sorted_levels()
                    nodes = self.vp._find_nearest_nodes(reference._profile, args[0], levels)
                    shape = self.vp._classify_shape(reference._profile, value["vpoc"], levels)
                    return (value, *nodes, *shape)
                return ({}, None, None, None, None)
            return getattr(reference, method)(*args)
        def capture(fn):
            try:
                return ("return", _bits(fn()))
            except Exception as error:
                return ("exception", type(error), str(error))
        expected = capture(invoke_reference)
        actual = capture(lambda: getattr(self.rust[kind], method)(*args))
        if expected != actual:
            raise AssertionError((kind, method, args, expected, actual))
        return actual
