# Raw-L2 spoofing observations

## Scope
`SpoofingActor` is registered for fresh Replay, SCREENING-only and non-promotable. Live activation is not added; see [Replay integration and evidence limits](NAUTILUS_RAW_DEPTH_REPLAY.md). It emits possible spoofing observations, never proof of manipulation, cancellation identity or fills.

## Authorized distinction from Legacy
Legacy uses disappearance from its wall set; its `changes` argument and 80% constant do not filter that event. The owner authorized stricter rules in Nautilus only:
- Observe an exact-price wall through `RawWallTracker`, retaining its initial candidate quantity.
- Require a net quantity reduction **strictly greater than 80%** of that quantity. Losing statistical wall membership alone is insufficient.
- Deduct cumulative execution-attributed reductions: for each matched negative book change, subtract `min(abs(qty_delta), trade_volume)` from the eventual reduction. The remaining inferred withdrawal must still exceed 80%.
- Reject a terminal change classified as `EXECUTION` by the shared raw-book classifier. A rejected terminal candidate is retired, not emitted on a later unchanged snapshot.
- Keep a candidate through a sub-80% wall-threshold loss so several real reductions can meet the condition. Do not rearm a consumed candidate while the same level continuously remains a wall; a later wall reappearance can create a new candidate.

Other code-backed conventions remain unchanged: wall threshold is at least 5 BTC even though candidate minimum is 2 BTC; observed lifetime <=600s; minimum observed distance <=200 USDT; ask disappearance maps to BULLISH, bid to BEARISH. No new 10-second minimum or direction reversal is imported from conflicting manual examples. Candidate expiry remains 1200s, history retains 50 events and recent output 20. Detection/count windows are inclusive 120s/300s; last/recent events may outlive those windows.

## Data and threading limits
The shared classifier correlates exact price, aggressor side and exchange time within its existing one-second window, consuming each queued trade once. Trade overflow, gaps, malformed or non-increasing books invalidate continuity: publish all eight keys as unknown (`None`), then require a new seed before calculations resume. Foreign instruments are ignored; invalid own-instrument trades reset. Every snapshot is processed, without a visual throttle.

Candidate age is observation age, not true order lifetime. Matched executions remain an inference over aggregate trades and net book changes; missing or late input, replenishment and individual order identity are not resolved. The feed must declare gaps and provide complete trustworthy books/trades. These filters do not certify queue fidelity or promotion.

Both callbacks share an actor-state lock. This does **not** make the shared registry atomic/thread-safe: runtime delivery must occur on the Nautilus owning loop. No backtest/live branch, wall-clock computation, trading orders or arming capability is added.

## Verification boundary
Tests exercise public callbacks and registry values, exact filter boundaries, cumulative executions, reset/reseed, expiry, bounded history and controlled callback serialization. Standalone subscription tests use a mocked probe; the separate native delivery test now exercises actual Replay subscriptions/callbacks. Live-loop integration and empirical live/replay ordering remain unproved. Legacy code is unchanged; registration changes the two explicitly authorized cache-hashed planner/builder files, without rebuilding cache.
