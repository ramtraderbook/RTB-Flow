"""EXPERIMENTAL (exp/rust-replay-poc only, never merge): injects the Rust
_VPCalculator.compute core into benchmark child processes whose PYTHONPATH is
this worktree. Prints a proof marker at startup and the call/fallback counts
at exit so run.log proves the substitution happened.
"""
import atexit
import os
import sys

if os.environ.get("RTB_RUST_POC_DISABLE") != "1":
    _here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, os.path.join(_here, "experiments", "rust_poc"))
    import rust_vp_adapter as _ad
    from backend_nautilus.indicators.general import volume_profile as _vp

    _calls = [0]
    _inner = _ad.rust_compute

    def _counted(self, include_profile=True):
        _calls[0] += 1
        return _inner(self, include_profile)

    _vp._VPCalculator.compute = _counted
    print(f"RUST_POC_INSTALLED module={_ad.rtb_rust_poc.__file__}", file=sys.stderr, flush=True)

    @atexit.register
    def _report():
        print(f"RUST_POC_CALLS compute={_calls[0]} fallbacks={_ad.FALLBACKS[0]}", file=sys.stderr, flush=True)
