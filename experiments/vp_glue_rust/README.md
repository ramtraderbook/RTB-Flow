# Isolated Volume Profile publication-block experiment

Runtime swap of `VolumeProfileCalculator` in the unchanged `VolumeProfileActor` for
`NativeVolumeProfileCalculator` (`vp_glue_native.py`): the per-timeframe block of
`get_indicators` (rounded levels, distances, positions, value-area state, shape/bias,
tap activity and tap checks) is native (`src/lib.rs`, exact CPython `round(x, 2)`),
and the weekly boundary check avoids `datetime` for Monday-aligned starts. Naked
VPOCs, bar closing, seeding and pickling stay in Python; irregular inputs (non-finite
or non-float values, non-dict profiles, odd tap state) run the Python block instead.

## Evidence (master `1672a13a` tree, Windows CPython 3.14)

- Tests: RED (module missing) then GREEN 3/3: rounding bit parity over >30,000
  values including exact ties, oracle stream, irregular inputs (identical exception
  for a NaN price, which the existing native VP publish rejects in both lanes).
- Oracle (`oracle.py`): 30,000 synthetic trades across 4h/1D/1W boundaries with
  1h/1D kline refreshes, 10,000 publications and 10 taps; every published dict and
  the tap state identical, uninterrupted and after a production-pickler checkpoint.
  Synthetic calculator median 0.719 -> 0.520 s (-27.7%).
- Real-data pilot (job 200, manifest-verified Aug pilot copies, diagnostic YAML on
  `price_vs_vpoc_4h_pct > 0` and `price_vs_vah_1D_pct > -1`): observed pairs equal in
  13,269,870 / 16,826,080 ordered VP writes, 50/50 entries and trades, 133/128
  `OrderFilled` events, metrics, ledgers, equity and execution evidence. Replay medians
  Aug 1 110.45 -> 106.13 s (-3.9%), Aug 4 219.98 -> 213.64 s (-2.9%); the native lane
  was faster in all four timed pairs. Aug 1–2 scratch Cribado one pair 259.69 -> 250.45 s
  (-3.6%), 576 identical snapshots, exact checkpoint resume in both lanes.

Verdict: exact but small (~3–4% of a full Replay). Integrating it means editing the
hashed `volume_profile.py`; worth bundling only with other accepted migrations.
