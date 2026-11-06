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

## Live restriction and existing Layering delivery

The live CLI rejects all four actors with exit **2**, before feed checks,
node construction or trading. This includes required and optional references
recognized by the dependency planner, on every live lane. The error begins
`ERROR: replay-only depth actors cannot run live:` and names the actors.
`--allow-screening-depth-live` remains **Layering-only** and cannot bypass this
restriction. General feed coverage remains advisory unless
`RTB_STRICT_LIVE_FEED_COVERAGE` enables its existing strict policy.

For the already-existing Layering lane, the raw producer schedules callbacks
through `TradingNode.get_event_loop()`. Normal delivery preserves snapshot
identity, exchange timestamps and FIFO; it skips actors not running. At most
32 callbacks can be pending. Overflow or actor callback failure latches delivery
off and publishes `None` for Layering keys on the owning loop, logging
`Raw-L2 actor delivery disabled until session restart:`. This does **not** stop
the node, flatten positions, or change optional-condition policy. Recovery
requires a new session; a feed watchdog reconnect alone does not clear the latch.
A closed/unavailable loop rejects delivery without off-thread registry writes.

Shutdown closes the dispatcher before producer/recorder teardown, suppressing
pending callbacks. Capture stays producer-side and best-effort: a recorded
snapshot does not prove actor consumption. Registry writes are not globally
atomic; unrelated producers are unchanged. This routing is not empirical
live/replay parity, YAML execution proof, PnL validation or promotion.

T12/T9 verification status is tracked in
[`odd/tasks/funding-depth-validation.md`](../odd/tasks/funding-depth-validation.md).

See individual semantics and inference limits:
[Pulling](NAUTILUS_RAW_PULLING.md), [Spoofing](NAUTILUS_RAW_SPOOFING.md),
[Flipping](NAUTILUS_RAW_FLIPPING.md), [LTHT](NAUTILUS_RAW_LTHT.md).
