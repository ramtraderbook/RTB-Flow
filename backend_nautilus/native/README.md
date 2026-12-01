# Native Volume Profile

This package contains the experimental Windows GNU CPython 3.14 extension,
its Rust source, and a fail-closed SHA-256 loader. It does not provide a
Python fallback. The active artifact is
`artifacts/83b1ca769f87927a/rtb_vp_actor.pyd`, SHA-256
`83b1ca769f87927aff690e12e58e202c74e1a9ff8e81c249a6b079a70a2b1fb1`.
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
mismatched binary raises `RuntimeError`; no alternative runtime is selected.
The inherited Stage 1 comment in `src/lib.rs` mentioning a Python fallback is
historical and does not describe this loader or the production publication path.
The tested Python-reference input domain is narrower at the native boundary:
non-native numeric types and nonfinite values are rejected, and integer
inputs outside the exactly representable VP range are rejected.
