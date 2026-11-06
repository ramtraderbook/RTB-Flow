# Raw-L2 pay movement actor

`PayMovementActor` is a standalone, unregistered SCREENING-only actor. It does not enable Replay CLI acceptance, live operation, promotion, or calibrated execution. Integration requires the separate cache-authorization gate.

The actor publishes only `pay_up_detected`, `pay_up_last`, `pay_up_count_5m`, `pay_down_detected`, `pay_down_last`, `pay_down_count_5m`, and `pay_movement_direction`. It does not touch `sat_on_*` or other registry keys. Seed, discontinuity and stop publish unknown values; a valid snapshot after a seed produces values.

The Legacy detector matches classified pulls to later stacks on the same side within 200 ms: bids $10–$200 higher are bullish, asks $10–$200 lower bearish. Both changes require at least 1 BTC, with quantity ratio difference at most 30%. Duplicate events within five seconds and strictly less than $100 of an existing stack price are suppressed. Detection and last-event fields include events through 60 seconds; counters include events through 300 seconds. Legacy capacities of 100 recent pulls, 100 recent stacks and 500 events, plus its floating-point comparisons, are retained. Capacity eviction can discard evidence before its time window expires.

Unlike Legacy wall-clock processing, timestamps come from the exchange snapshot. `RawBookTracker` attributes trades to exact price and aggressor side and excludes execution-dominated reductions; this is not an assertion of Legacy equivalence. Gap, missing data, invalid inputs, and queue overflow clear state and require a new seed. An actor-local lock serializes its callbacks, but `RegistryAdapter` is values-only and does not provide global atomicity. Synthetic callback tests do not establish native feed/strategy execution or empirical cross-stream parity.
