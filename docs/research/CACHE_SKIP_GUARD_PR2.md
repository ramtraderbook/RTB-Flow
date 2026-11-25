# Skip-guard single-read experiment

| Path | Before | After | Reads before → after |
|---|---|---|---|
| Absent | false | false | 0 → 0 |
| Corrupt gzip or malformed snapshot | false | false | 1 → 1 |
| Warmup, chunk or key mismatch | false | false | 2 → 1 |
| Dead day | false | false | 3 → 1 |
| Zero snapshots or valid day | true | true | 3 → 1 |

Synthetic benchmark: 30 days, 288 snapshots/day, 750 float keys, five repetitions. Old median 1.8809 s (min 1.7308, max 2.0540); new median 0.7463 s (min 0.6944, max 0.8239). Reads per repetition: 90 versus 30. These are synthetic measurements, not production cache timings. The JSON at `results/cache_builder_perf/pr2/benchmark.json` is gitignored and must be regenerated to verify the numbers.

Rollback: revert the commit. H09 (`load_range_strict` double read) is out of scope.
