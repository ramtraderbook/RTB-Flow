"""EXPERIMENTAL (exp/rust-replay-poc only, never merge). Mode from poc_mode.txt next to this file:
b (default) = PoC1 compute-only Rust; c = fused Rust publication. Emits RUST_POC_* markers to stderr."""
import atexit
import os
import sys

_here = os.path.dirname(os.path.abspath(__file__))
if os.environ.get("RTB_RUST_POC_DISABLE") != "1":
    _mode = "b"
    _mf = os.path.join(_here, "poc_mode.txt")
    if os.path.exists(_mf):
        _mode = open(_mf, encoding="utf-8").read().strip()
    _poc = os.path.join(_here, "experiments", "rust_poc")
    _calls = [0]
    if _mode == "c":
        sys.path[:0] = [os.path.join(_poc, "build"), os.path.join(_poc, "final", "native")]
        import fused_adapter as _fa
        _inner = _fa.enriched

        def _counted(calc, price):
            _calls[0] += 1
            return _inner(calc, price)

        _fa.enriched = _counted
        _fa.install()
        import rtb_vp_fused as _mod
        _fb = 0
        _report = lambda: f"RUST_POC_CALLS mode=c enriched={_calls[0]}"
    else:
        sys.path.insert(0, _poc)
        import rust_vp_adapter as _ad
        from backend_nautilus.indicators.general import volume_profile as _vp
        _inner = _ad.rust_compute

        def _counted(self, include_profile=True):
            _calls[0] += 1
            return _inner(self, include_profile)

        _vp._VPCalculator.compute = _counted
        _mod = _ad.rtb_rust_poc
        _report = lambda: f"RUST_POC_CALLS mode=b compute={_calls[0]} fallbacks={_ad.FALLBACKS[0]}"
    print(f"RUST_POC_INSTALLED mode={_mode} module={_mod.__file__}", file=sys.stderr, flush=True)
    atexit.register(lambda: print(_report(), file=sys.stderr, flush=True))
