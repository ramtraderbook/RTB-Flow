# Native Volume Profile

This package contains the Windows GNU CPython 3.14 extension used by the
Nautilus Volume Profile actor, its Rust source, and a fail-closed SHA-256 loader. It does not provide a
Python fallback. The active artifact is
`artifacts/eb9988b9eb816d16/rtb_vp_actor.pyd`, SHA-256
`eb9988b9eb816d16d2836838b5922a111e38d402f95513341d455c6954834d28`.
The active artifact supports pickle state. Checkpoint capture serializes
actor, snapper, and registry state in one pickle stream; pickle memoization
preserves references to the same tracker across those structures. The native
round-trip test verifies that identity and subsequent behavior.
The pure-Python calculator classes remain in `volume_profile.py` as
`PyVPCalculator`, `PyKlineVPCalculator`, and `PyNakedVPOCTracker` for parity.

## Offline build and repin

On the authorized Windows host, from the repository root, with an existing
scratch target directory in the system temp area, run (replace `<TEMP_TARGET>`
with that absolute directory):

```bash
cd backend_nautilus/native
PATH="/c/Users/Administrator/.cargo/bin:$PATH" \
PYO3_PYTHON='C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe' \
CARGO_TARGET_DIR='<TEMP_TARGET>' cargo build --release --offline --locked
```

Copy `<TEMP_TARGET>/release/rtb_vp_actor.dll` to a new versioned directory
under `backend_nautilus/native/artifacts/` as `rtb_vp_actor.pyd`; compute its
SHA-256 over the binary bytes. Update both `PINNED_SHA256` and `PYD_PATH` in
`vp_native.py` and the matching SHA literal in the **cache-hashed**
`backend_nautilus/indicators/general/volume_profile.py`. Never repin only the
loader: that would leave the cache identity unchanged. Run the native parity
and VP selection tests, then the separate fidelity/determinism/replay ladder.
Editing the hashed indicator requires the owner's cache-invalidation approval;
this procedure does not authorize a cache rebuild, merge, or deployment.

The extension is platform/interpreter-specific. A missing, incompatible or
mismatched binary raises `ImportError`; no alternative runtime is selected.
The loader holds a Windows read handle that denies writers and replacement
from the digest computation through native initialization. It loads the pinned
artifact in place in the trusted checkout; it does not create, reuse, or delete
temporary DLLs.
The inherited Stage 1 comment in `src/lib.rs` mentioning a Python fallback is
historical and does not describe this loader or the production publication path.
The tested Python-reference input domain is narrower at the native boundary:
non-native numeric types and nonfinite values are rejected, and integer
inputs outside the exactly representable VP range are rejected.

## Indicator engine skeleton (`engine/`)

`rtb_indicator_engine` contains OHLCV, PriceLevels, AggressiveOrderTracker and
VwapMultiperiod calculators with ordered registry-write output. Calendar and seed operations reuse the Python tracker
helpers, and decimal rounding calls CPython `round` for exactness.
`RTB_NATIVE_ENGINE=ohlcv,price_levels,aggressive,vwap_multiperiod` selects the native hosts in
their canonical actor slots; each name can be selected independently and unset
selects Python. The selected hosts share one engine. The loader pins the artifact
SHA-256 and holds the same deny-write lock as the other extensions. When enabled,
the Cribado code hash incorporates the normalized selection, host, loader, locking
helper and verified artifact bytes, separately from the OFF identity. `__getstate__` returns bytes
and pickle reconstruction uses the loader.

Build offline with an existing system-temp target directory:

```bash
PATH="/c/Users/Administrator/.cargo/bin:$PATH" \
PYO3_PYTHON='C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe' \
CARGO_TARGET_DIR='<TEMP_TARGET>' cargo build --release --offline --locked --manifest-path backend_nautilus/native/engine/Cargo.toml
```

Copy `rtb_indicator_engine.dll` to `artifacts/<first 16 SHA-256 hex>/rtb_indicator_engine.pyd`
and update the loader and actor artifact pins. Record the source digest from
`engine_provenance.source_sha256()` in `engine_native.SOURCE_SHA256` at the
same time; cache identity checks this pin against `engine/src/**`, `Cargo.toml`
and `Cargo.lock` and fails closed on drift. This is not authorization to rebuild Cribado.

## BarStats extension (`barstats/`)

`BarStatsActor` binds `rtb_barstats.pyd`, a port of
`indicators/general/bar_stats.py::BarStatsCalculator`. The Python class stays
the parity oracle. The actor (a Cribado-hashed file) owns the expected
SHA-256 in `BAR_STATS_NATIVE_SHA256`, so replacing the binary without editing
the actor fails closed, and editing it changes the cache code hash.
`barstats_native.load_native(digest)` uses the same locked, in-place,
no-fallback loading as VP. Same platform: Windows, Nautilus CPython 3.14.

Rebuild and repin (offline, from the repository root):

```bash
export PYO3_PYTHON="$PWD/.venv-nautilus/Scripts/python.exe"  # your Nautilus venv
cargo build --release --offline --locked --manifest-path backend_nautilus/native/barstats/Cargo.toml
sha256sum backend_nautilus/native/barstats/target/release/rtb_barstats.dll
# copy to artifacts/<first 16 hex>/rtb_barstats.pyd, then update PYD_PATH and
# BAR_STATS_NATIVE_SHA256 together; this invalidates the Cribado cache.
```

Native domain: price and quantity must be finite Python `float`s; OI must be
a Python `float` and may be NaN (`OILookup` maps a null Parquet value to NaN,
which propagates into `oi_change` exactly as in the Python oracle). `int`,
NumPy scalars and non-finite prices are rejected; timestamps are non-negative
`int` milliseconds. Unpickling in a fresh process loads the extension through
the actor's pinned digest. Checkpoints pickle the full calculator state; derived window
statistics are recomputed from the saved history. Window means use CPython
`sum` and `bar_stats._stddev`; 2/4-decimal rounding is bit-exact with `round`.
Parity: `backend_nautilus/tests/test_bar_stats_native.py` (12,000-tick,
552,000-write ordered actor stream, with and without a mid-stream checkpoint).

## Footprint and Sweep extensions (`footprint/`, `sweep/`)

`FootprintActor` and `SweepActor` construct `NativeFootprintCalculator` and
`NativeSweepDetector`, subclasses defined in the (Cribado-hashed) actor files.
They keep all state, history, seeding, naked-VPOC tracking, debounce,
snapshots, follow-through and checkpoint pickling in the Python parents, which
remain the parity oracles. Only the hot pure functions are native:

- `rtb_footprint.build_profile(fp)` / `build_scalars(fp)`: the per-publish
  profile build (sorted levels, CPython `sum`, first maximum in price order,
  the same value-area expansion, single prints and volume nodes). They return
  `None` for empty or zero-volume buckets, which then use the Python code.
- `rtb_sweep.analyze_window(window, ts_ms)`, `window_stats(win)` and
  `percentile_stats(hist, win)`: the per-tick 100 ms window analysis and the
  per-publish counts and percentiles (CPython `sum`/`round` for identical bits).

Each actor owns its expected SHA-256 (`FOOTPRINT_NATIVE_SHA256`,
`SWEEP_NATIVE_SHA256`); `footprint_native.py` / `sweep_native.py` load the
pinned artifact in place under the same deny-write lock as VP and BarStats,
with no fallback. Rebuild and repin exactly as for BarStats, substituting the
crate directory, artifact name (`rtb_footprint.pyd` / `rtb_sweep.pyd`) and the
digest constant in the actor. Only exact, finite Python floats take the native path. A bucket or window with
any NaN/infinite value, integer price or volume, missing key, non-string side or
missing score is computed by the Python parent instead (`None` /
`NotImplemented` from the native function), so odd inputs keep identical bits
and types by construction; an overflowed footprint total also stays in Python.
Sweep price de-duplication uses a hash set, like the oracle, so dense windows
stay linear. Parity: `backend_nautilus/tests/test_orderflow_native.py`.
