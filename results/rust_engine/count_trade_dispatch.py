"""Characterize dispatch on one synthetic day; never use timings as a benchmark.

Run from the repository root with the approved Nautilus Python. All generated
inputs and cache outputs are in a temporary directory, not operational data.
"""
import collections
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main():
    import pandas as pd
    from backend_nautilus.backtest.actor_planner import SUPPORTED_NATIVE_SLOTS
    from backend_nautilus.indicators.native_engine_actor import NativeEngineActor
    from backend_nautilus.native.engine_native import IndicatorEngine
    from backend_nautilus.tests.rust_engine_oracle.tapes import generate_tape
    from scripts import build_cache_nautilus as builder

    # Probe the profiler independently: a missing c_call is not a zero count.
    probe = IndicatorEngine()
    seen = []
    def calibration(frame, event, arg):
        if event == 'c_call' and getattr(arg, '__self__', None) is probe:
            seen.append(getattr(arg, '__name__', '?'))
    sys.setprofile(calibration)
    try:
        probe.key_table()
    finally:
        sys.setprofile(None)
    observable = 'key_table' in seen

    callbacks = collections.Counter()
    trade_methods = collections.Counter()
    other_methods = collections.Counter()
    callback_code = NativeEngineActor.on_trade_tick.__code__
    active = {}

    def profile(frame, event, arg):
        if event == 'call' and frame.f_code is callback_code:
            actor = frame.f_locals['self']
            slot = actor._native_slot
            callbacks[slot] += 1
            active[id(frame)] = slot
        elif event == 'return' and id(frame) in active:
            del active[id(frame)]
        elif event == 'c_call' and isinstance(getattr(arg, '__self__', None), IndicatorEngine):
            method = getattr(arg, '__name__', '?')
            parent = frame
            slot = None
            while parent is not None:
                if id(parent) in active:
                    slot = active[id(parent)]
                    break
                parent = parent.f_back
            if slot is None:
                other_methods[method] += 1
            else:
                trade_methods[(slot, method)] += 1

    old_selection = os.environ.get('RTB_NATIVE_ENGINE')
    old_argv = sys.argv
    try:
        os.environ['RTB_NATIVE_ENGINE'] = ','.join(sorted(SUPPORTED_NATIVE_SLOTS))
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            days = generate_tape(root / 'input', 'boundaries')
            ticks = len(pd.read_parquet(root / 'input' / 'btcusdt' / 'aggTrades' / (days[0] + '.parquet')))
            sys.argv = ['build_cache_nautilus.py', '--from', days[0], '--to', days[-1],
                        '--data-dir', str(root / 'input'), '--cache-dir', str(root / 'cache'),
                        '--workers', '1', '--chunk-days', '1', '--warmup-days', '0', '--no-checkpoint']
            sys.setprofile(profile)
            try:
                # The builder prints elapsed wall time; instrumented timing is not evidence.
                with contextlib.redirect_stdout(io.StringIO()):
                    builder.main()
            finally:
                sys.setprofile(None)
    finally:
        sys.argv = old_argv
        if old_selection is None:
            os.environ.pop('RTB_NATIVE_ENGINE', None)
        else:
            os.environ['RTB_NATIVE_ENGINE'] = old_selection

    if not ticks or not callbacks:
        raise RuntimeError('fixture did not produce native trade callback traffic')
    by_slot = {slot: {method: count for (s, method), count in sorted(trade_methods.items()) if s == slot}
               for slot in sorted(callbacks)} if observable else None
    if observable and not trade_methods:
        raise RuntimeError('profiler sees native methods but no native methods in trade callbacks')
    report = {
        'input_ticks': ticks,
        'callbacks_by_slot': dict(sorted(callbacks.items())),
        'callback_total': sum(callbacks.values()),
        'trade_scoped_pyo3_methods_by_slot': by_slot,
        'trade_scoped_pyo3_total': sum(trade_methods.values()) if observable else None,
        'outside_trade_callback_pyo3_methods': dict(sorted(other_methods.items())) if observable else None,
        'outside_trade_callback_pyo3_total': sum(other_methods.values()) if observable else None,
        'profiler_probe': {'key_table_c_call_visible': observable},
        'limitations': ['c_call counts entries observed from Python on this thread, not Rust-internal calls',
                        'trade-scoped methods include helper/state methods and are not assumed to be per-tick updates',
                        'slot/method totals identify grouping candidates only; ordering and dependency safety require separate proof',
                        'calibration establishes key_table visibility only; other PyO3 method visibility is not independently proven',
                        'null counters are unavailable, not zero'],
    }
    if observable:
        assert sum(sum(methods.values()) for methods in by_slot.values()) == report['trade_scoped_pyo3_total']
        assert sum(report['outside_trade_callback_pyo3_methods'].values()) == report['outside_trade_callback_pyo3_total']
    print('DISPATCH_COUNTS ' + json.dumps(report, sort_keys=True))


if __name__ == '__main__':
    main()
