# Strict refreshing core

`RawRefreshingDetector` in `backend_nautilus/indicators/depth/refreshing_detector.py`
implements an owner-approved calculation contract and remains **separate from
publication and transport**. The [integration layer](NAUTILUS_REFRESHING_INTEGRATION.md)
now wraps it in RefreshingActor for raw Replay and private observation callbacks.
Stacking/SAT remain unchanged; the default bucketed fallback still yields None.
Live execution, empirical parity and promotion remain excluded.

## Public contract

Use one instance per instrument and serialize calls; there is no concurrency
or stream-order guarantee. `add_trade(timestamp_ms, price, quantity, aggressor)`
accepts `buy`/`sell`. `process_snapshot(timestamp_ms, bids, asks, *, gap=False,
no_data=False)` returns an immutable state; `get_state()` returns the latest
state without advancing time. `reset()` discards all book and detector evidence.

- Unchanged `RawBookTracker` validates the book and correlates trades by exact
  price and aggressor-derived book side. Its existing >=80% reduction-volume
  rule infers execution; unsupported cancellations cannot start a cycle.
- A cycle pairs an inferred execution with the first positive refill at the
  **same exact price and side, strictly before 5 seconds**. The pending execution
  is consumed once. A newer unmatched execution replaces an older one; several
  executions before one refill do not become several cycles.
- At least **3 distinct cycles in an inclusive 60-second window** confirm a level.
- A confirmation expires **strictly after 120 seconds since its last qualifying
  refill**. Later valid cycles renew that lifetime while it remains confirmed;
  merely recalculating or adding liquidity without an execution cannot renew it.
- `levels` is an immutable tuple sorted by `(side, price)`. Each level reports
  `price`, `side`, `cycles_in_window` and `last_refill_ms`. The rolling count can
  fall below three (even zero) while the separate confirmation lifetime remains
  active; it is not a fabricated count of recent cycles.
- `active` is `None` for initial/seed/gap/no-data/invalid/overflow states, `False`
  for valid inactive input, and `True` for a retained confirmation. Discontinuity
  clears every pending cycle and confirmation. An invalid trade clears evidence
  and raises `ValueError('invalid trade')`; subsequent snapshots must reseed.

No wall-clock expiry runs when input stops. A future adapter must handle source
freshness, instrument filtering, callback serialization and coordinated Replay/live
delivery. Net-zero changes remain invisible to snapshot-delta inference; no order
identity, iceberg, queue, calibrated fill, live-parity or profitability claim follows.
The integration layer defines canonical projection and single-writer ownership;
this core itself does not publish keys.

## Verification and remaining integration

`backend_nautilus/tests/test_refreshing_detector.py` covers the public contract,
exact boundary values, bid/ask symmetry and translated exchange-time replay.
Observed:21 behavioral RED failures, then21 PASS; selected synthetic regression548
PASS. Evidence and exact authorizations: [feature record](../odd/tasks/refreshing-strict-core.md).
The current keys remain governed by [ADR-0011](ADR/ADR-0011-refreshing-keys-none.md).
