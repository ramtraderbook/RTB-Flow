# Exact-price depth actors in Replay

## Available, but not promotable

The dependency planner and native builder register these actors additively:

| Actor | Exact published keys | Input |
|---|---:|---|
| `PullingActor` | 9 | Raw L2 snapshots + instrument trades |
| `SpoofingActor` | 8 | Raw L2 snapshots + instrument trades |
| `FlippingActor` | 7 | Raw L2 snapshots |
| `LTHTActor` | 12 | Raw L2 snapshots |

Only each actor's explicit key set is accepted. Wildcards in coverage reports
are family labels, not permission to use arbitrary keys or timeframe suffixes.
`lthttf_*` is not an alias for `ltht_*`, `stht_*` or `channeling_*`.

All four remain **SCREENING-only and non-promotable**. They require fresh Replay
Nautilus with raw L2 history; Cribado rejects them before reading cache. The
canonical 27-actor fallback and existing bucketed/Layering behavior are unchanged.
No new CLI flag, cache schema or execution model is introduced. The existing
Replay invocation in [the usage guide](NAUTILUS_BACKTESTER_USAGE.md) applies;
never add `--use-nautilus-cache` for these indicators.

## Verified boundary

`test_raw_depth_native_delivery.py` drives the actual `BacktestEngine`, builder,
custom-data wrapper, subscriptions and callbacks. Acquisition alone is replaced
with 11 synthetic snapshots and one trade. Whole-sequence and 1-/3-snapshot
streaming chunks produce identical public registry observations, including
execution attribution, positive detections, gap/no-data/reseed and stop reset.
The `YAMLSignalStrategy` is constructed but not registered in that delivery test.
This is **not** an archive-capture audit, strategy-PnL test, calibrated book/queue
model, or proof of empirical live/replay parity.

Live activation is not added by this registration slice. Do not use these actors
for paper/testnet/real. The existing `--allow-screening-depth-live` exception is
for Layering only and is not extended. Owning-loop delivery/live restrictions
and final integration verification are separate T12/T9 work in
[`odd/tasks/funding-depth-validation.md`](../odd/tasks/funding-depth-validation.md).

See individual semantics and inference limits:
[Pulling](NAUTILUS_RAW_PULLING.md), [Spoofing](NAUTILUS_RAW_SPOOFING.md),
[Flipping](NAUTILUS_RAW_FLIPPING.md), [LTHT](NAUTILUS_RAW_LTHT.md).
