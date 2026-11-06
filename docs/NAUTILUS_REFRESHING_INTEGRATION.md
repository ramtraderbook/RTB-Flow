# Refreshing: raw Replay and private observation

**Available:** three explicit keys from `RefreshingActor`, using the unchanged
[strict core](NAUTILUS_RAW_REFRESHING_CORE.md). Fresh raw-L2 Replay only,
SCREENING/non-promotable. Cribado and live execution are rejected.

## Output and ownership

| Input state | refreshing_levels | refreshing_active | refreshing_side |
|---|---|---|---|
| Invalid / seed / gap / no data | None | None | None |
| Valid, no confirmed levels | [] | False | None |
| Bid-only / ask-only confirmation | all confirmed levels | True | BID / ASK |
| Both sides confirmed | all confirmed levels | True | None |

Each level has `price`, lowercase `side`, `count` (rolling60s cycles), and
`last_seen` (last qualifying refill in exchange seconds). A retained confirmation
can have count0 before its separate120s inactivity expiry. Recalculation never
renews that timestamp. No BOTH enum or arbitrary side priority is introduced.

Only RefreshingActor owns those keys in a selected raw plan. StackingActor keeps
stacking/SAT unchanged. Its default `publish_unavailable_refreshing=True` retains
the old None/warning behavior; the shared builder sets it False only when also
constructing RefreshingActor. Direct custom compositions must make the same
single-writer choice. Neither actor claims global registry atomicity.

Trades at/before the latest processed snapshot invalidate the new actor immediately,
rather than silently preserving an old confirmation. Trade-before-snapshot ties
can qualify; reversed arrival is fail-closed. This does not reorder input or prove
exchange ordering. Invalid input clears history; fresh snapshots must reseed.

## Private live observation API — not a live launcher

`backend_nautilus.live.refreshing_observer.RefreshingObserver(loop, instrument_id)`
owns a private registry and the same actor, with no trading strategy, node, execution
client, source acquisition or order path. It is **not wired into the trading runner**
and does not automatically establish live connections or monitor feed freshness.

A host can wire its typed trade callback to `submit_trade(TradeTick)` and its
`LiveL2FeedThread.on_snapshot` callback to `submit_snapshot(RawL2Snapshot)`.
Both return queue admission, **not proof of consumption**. They share one bounded
FIFO (default32 pending) on the supplied owner loop. An active `get_indicators()`
returns a deep copy on that loop; otherwise it raises
`RuntimeError('refreshing observer reads require the owning loop')`.

The host MUST call `source_unavailable()` on disconnect or staleness of either
source. Source loss, queue overflow, callback failure, a closed loop, or `close()`
latches the public view to allNone and refuses further inputs. Recovery requires
a new instance, not a silent rearm. Gap/no_data events themselves clear the detector
and permit fresh reseeding. Closed-loop failure never writes registry from the
producer thread. There is no guessed lateness buffer, automatic watchdog, or
wall-clock detector expiry when input stops. Live-host wiring/capture remains
separate work; no running live session was used as evidence.

## Trading and cache boundaries

The live CLI rejects required AND optional refreshing references with exit2 on
paper/testnet/mainnet paths before startup. The error uses
`Refreshing indicators remain SCREENING-only`; `--allow-screening-depth-live`
is still Layering-only. The shared builder also raises
`ValueError('RefreshingActor is observation-only in live mode')` for a refreshing
plan in live_mode, regardless of the Layering override. All older error contracts
remain unchanged. No flag or config field was added.

Rebuilding Cribado does not add a raw-L2 feed: refreshing still requires fresh
Replay. Cache reconstruction is deferred until the migrations are finished.

## Proof boundaries

`test_refreshing_native_delivery.py` uses the actual BacktestEngine, builder,
raw-feed wrapping and subscriptions with synthetic acquisition. Bid/ask/both
cases match private observer snapshots, with whole/1/3-snapshot chunks, gap/reseed,
recovery, late trade invalidation, stopNone and zero orders/positions.
Actor/observer/registration tests cover projection, ownership and fail-closed gates.
This is NOT live capture, executed-YAML/fill/PnL proof for refreshing, empirical
parity, order identity, queue calibration or promotion.
See [implementation and verification record](../odd/tasks/refreshing-replay-observer.md).
