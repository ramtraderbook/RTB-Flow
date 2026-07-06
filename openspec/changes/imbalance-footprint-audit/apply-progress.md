# Apply Progress: Imbalance/Footprint Forensic Audit

Status: complete (pre-JD).

## Files changed

- `backend_nautilus/tests/test_footprint_cross_engine_parity.py` — new (finding #1 lock).
- `openspec/changes/imbalance-footprint-audit/`.

No production logic changed — the family is sound. This slice is a test that
verifies the previously-unverified cross-engine footprint invariant and pins the
one intentional boundary divergence.

## Test evidence

```text
pytest test_footprint_cross_engine_parity.py -q            -> 2 passed
pytest <footprint+imbalance parity/diagonal/warmup/intrabar> \
       test_no_wall_clock_backtest_paths.py -q             -> 52 passed, 3 skipped
```

The cross-engine test:
- Feeds identical non-boundary trades to Legacy and Nautilus `FootprintCalculator`
  and asserts byte-identical VPOC/VAH/VAL/poc_delta/single_prints/HVN/LVN/profile.
- Feeds a heavy trade at exactly `period_end_ms` and asserts Legacy excludes it
  (VPOC=68_200) while Nautilus includes it (VPOC=69_000) — the sole intentional
  divergence, now documented and locked.

## Documented-only findings (backlog)

- #2 imbalance warmup flushes the straddling bar (opt-in, default OFF) — asymmetric
  with FootprintActor which keeps it active.
- #3 imbalance percentile/trend cold by default vs footprint kline-seeded.
- #4 Legacy `NakedVPOCTracker` `datetime.now` fallback (guarded, unreachable; Nautilus fail-loud).
- #5 live intrabar VPOC tie-break Legacy (insertion) vs Nautilus (price-sorted, F-02).
- Shared backlog: z-score / percentile normalization across order-flow families.
