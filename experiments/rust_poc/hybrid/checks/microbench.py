"""Process-local A/C2/D publication and measurable guard/native timings; no files written."""
import json
import timeit
import hybrid_adapter as d
from backend_nautilus.indicators.general import volume_profile as vp


def main():
    c = vp.VolumeProfileCalculator()
    for i in range(128):
        c._trade_calcs['4h'].add_trade(70000. + i * 10., float(i % 7 + 1), False)
    c._current_price = 70600.
    calc = c._trade_calcs['4h']
    original = vp.VolumeProfileCalculator.get_indicators
    def measure(fn): return min(timeit.repeat(fn, number=200, repeat=3)) / 200 * 1e6
    try:
        a = measure(c.get_indicators)
        guard = measure(lambda: d.eligible(calc, c._current_price))
        native = measure(lambda: d.native.enriched(calc, c._current_price))
        d.native.install()
        c2 = measure(c.get_indicators)
        vp.VolumeProfileCalculator.get_indicators = original
        d.install()
        hybrid = measure(c.get_indicators)
        c._current_price = 70600
        fallback = measure(c.get_indicators)
        print(json.dumps({'unit':'microseconds/call','A_publication':a,'C2_publication':c2,'D_publication':hybrid,'D_fallback_publication':fallback,'guard':guard,'native_adapter_including_conversion_and_return':native,'counts':dict(d.COUNTS)}))
    finally:
        vp.VolumeProfileCalculator.get_indicators = original

if __name__ == '__main__': main()
