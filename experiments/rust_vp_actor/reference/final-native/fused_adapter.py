"""Experimental process-local substitution; no production files or import hooks."""
import inspect
import textwrap
from backend_nautilus.indicators.general import volume_profile as vp
from rtb_vp_fused import vp_compute_core


def enriched(calc, price):
    raw = calc._profile and vp_compute_core(calc._profile, calc._sorted_levels(), vp.VALUE_AREA_PCT, price, vp.HVN_MIN_VPOC_FRACTION, vp.LVN_MAX_VPOC_FRACTION, vp.PROFILE_SHAPE_MIN_PEAK_SEPARATION, vp.PROFILE_SHAPE_UPPER_THRESHOLD, vp.PROFILE_SHAPE_LOWER_THRESHOLD)
    if not raw:
        return {}, None, None, None, None
    poc, vah, val, total, h, l, shape, bias = raw
    return dict(vpoc=poc, vah=vah, val=val, total_volume=round(total, 4)), h if price else None, l if price else None, shape, bias


def install():
    original = vp.VolumeProfileCalculator.get_indicators
    source = textwrap.dedent(inspect.getsource(original))
    for old, new in [('vp = calc.compute(include_profile=False)', 'vp, hvn, lvn, shape, bias = enriched(calc, price)'), ('levels = calc._sorted_levels()', 'pass'), ('hvn, lvn = _find_nearest_nodes(calc._profile, price, levels)', 'pass'), ('shape, bias = _classify_shape(calc._profile, vp["vpoc"], levels)', 'pass')]:
        if source.count(old) != 1:
            raise RuntimeError('Canonical publication changed: ' + old)
        source = source.replace(old, new)
    namespace = dict(vars(vp), enriched=enriched)
    exec(compile(source, '<isolated fused publication>', 'exec'), namespace)
    vp.VolumeProfileCalculator.get_indicators = namespace['get_indicators']
