# Compare Cribado cache runs

Run with the Nautilus Python, specifying an inclusive date range and an output JSON outside both cache directories and outside any `data` directory:

```text
python -B scripts/compare_cache_runs.py --old-dir OLD --old-hash HASH1 --new-dir NEW --new-hash HASH2 --from YYYY-MM-DD --to YYYY-MM-DD --out report.json
```

For the historical 300-day cache use old hash `671fa38ee0a9f268` and old directory `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/data/nautilus_indicator_cache/btcusdt_precise`. Use new hash `ccbd18b643bcba36` and the rebuild's operator root `p1/cache` or `p2/cache` as the new directory. Select the actual dates covered by each comparison; run separately for each output. The reader accepts the explicitly supplied legacy hash as its exact key.

The report lists per-day status, up to 20 differences by default (`--limit` changes this), counts by key path, and warmup/chunk metadata. Metadata differences do not fail comparison. Exit 0 means every requested day was identical; 1 means at least one was different, missing, or unreadable; 2 indicates invalid arguments. Multiple artifacts matching a day and hash are treated as unreadable rather than guessed. Cache pickle files must come from trusted sources: reading pickle can execute code.
