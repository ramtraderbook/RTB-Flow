# Raw-L2 passive absorption actor

`PassiveAbsorptionActor` is registered additively for fresh Replay Nautilus, SCREENING-only and non-promotable. Cribado rejects its keys before loading cache; live rejects them with exit 2, including optional references and the Layering-only override. Registration followed the owner-authorized cache preflight; no cache rebuild/schema change is included.

## Published contract

Only `passive_absorption_active`, `passive_absorption_levels`, `passive_absorption_volume_bid`, `passive_absorption_volume_ask`, and `passive_absorption_direction` are published. All `sat_on_*` keys remain untouched: Nautilus's existing SAT flags retain stacking semantics, not passive absorption. The Legacy SAT price outputs are not added as aliases.

A changed level with positive remaining quantity and at least **0.5 BTC in that qualifying update** creates/updates a tracked level. It is active when quantity deviation from its initial observation is **at most 10%**, using Legacy's denominator floor of 0.001. Qualifying trade volume accumulates across updates; a level expires only **after more than 30 exchange-time seconds without a qualifying update**. This is not a rolling 30-second volume sum. Bid/ask totals choose BULLISH/BEARISH; equal positive totals choose BULLISH, and no active levels yields NONE. Level payloads retain price, side, initial/current quantity, accumulated trade volume and exchange-time first_seen.

S3 explicitly changes Legacy attribution: `RawBookTracker` matches exact price and aggressor-derived book side, not rounded-price-only volume. Its existing trade-window, seed, future/late-trade and validation rules apply. It supplies volume on positive and negative book changes; a net-zero change emits no event. This does not prove empirical cross-stream arrival parity or participant intent.

## Preserved inference limits

Legacy updates tracked quantity only on qualifying updates. Nonqualifying book changes, including a disappearing level, do not immediately remove the prior observation; it may remain active until inactivity expiry. Thus payload `current_qty` means **last qualifying observation**, not necessarily the current book quantity. Frequent qualifying updates can accumulate volume for longer than 30 seconds. No unused Legacy near-price constant is turned into a new distance gate. These limitations are retained explicitly, not presented as calibrated liquidity evidence.

Seed/discontinuity/stop publishes `None` for all five owned keys; valid data after reseeding publishes known values. Gap, no-data, malformed input, unknown own aggressor and trade-queue overflow clear correlation and tracked state. Foreign instruments do not affect state. The local callback lock does not make the values-only registry globally atomic. Legacy `AbsorbedLevel` and private detector calculations are reused to preserve remaining rules; Legacy files and shared tracker code are unchanged.

Public-callback synthetic tests exercise output payloads, thresholds, inactivity expiry, attribution, resets, lifecycle and callback serialization. `test_raw_depth_native_delivery.py` separately exercises native subscriptions, positive output and reset through the actual BacktestEngine. It does not execute the constructed YAML strategy or certify live parity, calibrated fills or PnL.
