# Raw-L2 flipping actor

`FlippingActor` is a standalone, SCREENING-only, non-promotable detector; it is not registered or wired to replay/live. Integration and runtime parity remain T9. Deliver full snapshots serially on the Nautilus owning loop; the registry is not thread-safe.

`RawWallTracker` identifies exact-price walls using the existing 5 BTC and sample-sigma threshold. The detector associates wall observations by Python's $50 rounding, which can alias different exact levels. A flip is a heuristic association, not proof of the same order, participant, intent, or true order age. Times are exchange event times; observed wall history is not order lifetime.

The existing detector's 30-minute history, strict 30-second transition and 60-second duplicate windows, inclusive five- and 30-minute indicator windows, 200-event cap and last-event persistence are preserved. Gap, no-data, invalid/crossed/regressed books and stop clear state and publish unknown (`None`); the next seed remains unknown until another valid frame. No visual throttling is applied.
