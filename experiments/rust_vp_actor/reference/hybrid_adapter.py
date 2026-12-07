"""D: process-local experimental dispatcher. Never imported by operational code."""
import inspect
import sys
import textwrap
from collections import Counter, defaultdict
from backend_nautilus.indicators.general import volume_profile as vp

COUNTS = Counter()
REASONS = Counter()
try:
    import fused_adapter as native
except ImportError as error:
    native = None
    IMPORT_ERROR = str(error)


def reason(calc, price):
    if native is None: return 'binary_unavailable'
    if sys.implementation.name != 'cpython' or sys.version_info[:3] != (3,14,4): return 'runtime'
    if type(price) is not float or not 0 < price < 1e12: return 'price_type_or_range'
    if type(calc) is not vp._VPCalculator or (type(calc._profile) is not dict and type(calc._profile) is not defaultdict): return 'container'
    if 'compute' in vars(calc) or '_sorted_levels' in vars(calc): return 'overridden_method'
    profile = calc._profile
    if not profile: return 'empty'
    if not all(type(x) is float and x == y for x,y in ((vp.VALUE_AREA_PCT,.70),(vp.HVN_MIN_VPOC_FRACTION,.30),(vp.LVN_MAX_VPOC_FRACTION,.20),(vp.PROFILE_SHAPE_UPPER_THRESHOLD,.65),(vp.PROFILE_SHAPE_LOWER_THRESHOLD,.35))) or type(vp.PROFILE_SHAPE_MIN_PEAK_SEPARATION) is not int or vp.PROFILE_SHAPE_MIN_PEAK_SEPARATION != 3: return 'thresholds'
    for key, row in profile.items():
        if type(key) is not float or not 0 < key < 1e12 or type(row) is not dict: return 'level'
        # A dict with custom keys can invoke user comparison during lookup.
        if not all(type(k) is str for k in row): return 'row_keys'
        vol = row.get('vol')
        if type(vol) is not float or not 0 <= vol < 1e100: return 'volume_type_or_range'
    levels = calc._levels_cache
    if levels is not None:
        if type(levels) is not list: return 'cache_type'
        if len(levels)!=len(profile): return 'cache_rebuild'
        if len(levels)==len(profile):
            prev=0.
            for pair in levels:
                if type(pair) is not tuple or len(pair)!=2: return 'cache_shape'
                p,row=pair
                if type(p) is not float or not prev<p or profile.get(p) is not row: return 'cache_alignment'
                prev=p
    return None


def eligible(calc,price): return reason(calc,price) is None


def route(calc,price):
    why=reason(calc,price)
    if why is not None:
        REASONS[why]+=1; COUNTS['PYTHON_FALLBACK']+=1; return False
    COUNTS['RUST_FASTPATH']+=1; return True


def install():
    original=vp.VolumeProfileCalculator.get_indicators
    src=textwrap.dedent(inspect.getsource(original))
    for old,new in [('vp = calc.compute(include_profile=False)', 'fast = route(calc, price)\n            if fast:\n                vp, hvn, lvn, shape, bias = native.enriched(calc, price)\n            else:\n                vp = calc.compute(include_profile=False)'), ('levels = calc._sorted_levels()', 'if not fast: levels = calc._sorted_levels()'), ('hvn, lvn = _find_nearest_nodes', 'if not fast: hvn, lvn = _find_nearest_nodes'), ('shape, bias = _classify_shape','if not fast: shape, bias = _classify_shape')]:
        if src.count(old)!=1: raise RuntimeError('Unexpected canonical source: '+old)
        # source is dedented one class level relative to the canonical file
        src=src.replace(old,new.replace('\n    ','\n') if '\n' in new else new)
    factory='def bind(route,native):\n'+textwrap.indent(src,'    ')+'\n    return get_indicators'
    local={}
    exec(compile(factory,'<hybrid-D>','exec'),vars(vp),local)
    vp.VolumeProfileCalculator.get_indicators=local['bind'](route,native)
