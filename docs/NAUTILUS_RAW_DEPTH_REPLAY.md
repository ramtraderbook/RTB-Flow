# Exact-price depth actors in Replay

## Available, but not promotable

The dependency planner and native builder register these actors additively:

| Actor | Exact published keys | Input |
|---|---:|---|
| `PullingActor` | 9 | Raw L2 snapshots + instrument trades |
| `SpoofingActor` | 8 | Raw L2 snapshots + instrument trades |
| `FlippingActor` | 7 | Raw L2 snapshots |
| `LTHTActor` | 12 | Raw L2 snapshots |
| `PassiveAbsorptionActor` | 5 | Raw L2 snapshots + instrument trades |
| `PayMovementActor` | 7 | Raw L2 snapshots + instrument trades |
| `RefreshingActor` | 3 | Raw L2 snapshots + instrument trades |

Only each actor's explicit key set is accepted. Wildcards in coverage reports
are family labels, not permission to use arbitrary keys or timeframe suffixes.
`lthttf_*` is not an alias for `ltht_*`, `stht_*` or `channeling_*`.

All seven remain **SCREENING-only and non-promotable**. They require fresh Replay
Nautilus with raw L2 history; Cribado rejects them before reading cache. The
canonical 27-actor fallback and ordinary bucketed/Layering behavior are unchanged.
No new CLI flag, cache schema or execution model is introduced. The existing
Replay invocation in [the usage guide](NAUTILUS_BACKTESTER_USAGE.md) applies;
never add `--use-nautilus-cache` for these indicators.

## Select the separate CryptoHFTData history

For a standalone Replay Nautilus strategy that uses a raw-L2 actor, select
the read-only BTCUSDT archive explicitly:

```bash
python scripts/run_backtest_nautilus.py --strategy <raw-l2-strategy> \
    --from 2026-10-05 --to 2026-10-05 --depth-provider cryptohftdata
```

The Lab API equivalent is `"depth_provider": "cryptohftdata"` in
`POST /api/nautilus/backtest/run`. The archive contains 180 UTC days
(2026-06-17 through 2026-12-13 inclusive) under
`results/data-recovery/historical/cryptohftdata`. Declared gaps/reseeds are
read with the source, not filled from live recordings. This does not imply
gap-free coverage. **CryptoHFTData is research/backtest only: fidelity not
certified, not promotion evidence.** The CLI warns and labels the result
summary. The run report, metrics and Lab launch/status/list responses identify
the selected provider and its fidelity label. Historical runs are marked
`WARNING`, never `VALIDATED`, and the fidelity-requiring robustness loader
rejects them. The metrics bind their provenance to `trades.json` and
`equity.json` by SHA-256 without changing either array.

Omitting the flag keeps the existing raw-L2 source under `--data-dir`
(normally `data/`) and adds no metadata. Explicit `--depth-provider live`
selects the repository's `data/` for raw L2 and labels it `native`, meaning
the recorder's source, not certification. Any explicit provider selection
is ineligible for fidelity-requiring robustness analysis. Ticks, klines, OI and bucketed
depth still follow the normal paths. The selector does not apply to
Cribado, catalog or parity runs, or the manifest-bound `nautilus_l2_fill`
lane. Specify the flag only once. The resolver rejects links and junctions in
the provider and raw feed directories. With an explicit provider, `--output`
must resolve outside the historical provider root and
`data/btcusdt/depth_l2_raw`. A sibling such as `data/replay-results` is allowed.
Omitting the selector leaves output handling unchanged. The selector does not
configure the recorder or its purge.

## Optional live-like depth profile

For a standalone raw-L2 Replay, add `--l2-depth-profile live-like` to an explicit
`--depth-provider`. It keeps the best bids and asks nearest the touch in each
snapshot, before conversion and delivery to raw-L2 actors. Set the cap per
side with `--l2-depth-levels N` (1–100000; default 2000). Gaps, missing seeds, and
reference boundaries are unchanged. The heatmap is unaffected.

This approximates the depth available in live RTB-Flow; it is **not live
equivalence or fidelity certification**. Levels can enter or leave the
top-N window as the touch moves, even when their exchange quantity did
not change. This profile does not apply to the manifest-bound
`nautilus_l2_fill` lane. Live-like runs are marked
`depth live-like top-N (approximation)`, `WARNING`, and `EXPERIMENTAL`, and
cannot be promoted. The CryptoHFTData uncertified label still applies. Lab
accepts `depth_profile` and `depth_levels` on the same Replay endpoint.
The default is `full` (no clipping); omitting the profile preserves the
existing output and argv.

## Reference replacements are not market withdrawals

`RawL2Snapshot.reseed` is optional metadata (default `False`), separate from
sequence `gap` and missing-seed `no_data`. A producer must mark a replacement
before consumers compare it with the preceding book. The seven temporal raw
actors clear history and publish unknown values on that sample; the next valid
sample seeds, and the following valid sample can publish again. Malformed flags
fail closed. Ordinary unmarked changes retain their existing classifications.
Layering clears its temporal block history before its publish throttle; its
existing neutral degradation values are preserved, rather than stale blocks.
The Layering publish throttle defaults to 500 ms and can be set per strategy
with `evaluation.l2_update_ms` (100, 200, 300, 400 or 500 ms) in `interval`
or `on_change` modes; `100` publishes on every 100 ms raw-L2 sample while
reseed/gap behavior above stays intact. The other depth actors keep their fixed
0.5 s / bucketed cadence.

This does not rewrite recorder parquet, alter thresholds or authorize live
trading. The consumer regression is `test_raw_l2_reference_boundaries.py`;
producer wiring and verification are tracked in
[`raw-l2-reference-boundaries.md`](../odd/tasks/raw-l2-reference-boundaries.md).
Old serialized dictionaries without the field retain `reseed=False`.

Replay compares adjacent checkpoints through their recorded update IDs. A book
that cannot be derived exactly, including incomplete/unknown continuity, marks
the first delivered sample crossing that boundary. Same-millisecond diffs newer
than the checkpoint are excluded from that comparison. The sample cursor spans
loader chunks and days. A new daily iterator checks the preceding grid instant
using checkpoint lookback, so a midnight replacement is not lost. With no prior
reference, the initial sample simply seeds. This is an opt-in
continuity check: ordinary point/grid reconstruction and its `gap` stay intact
for native recordings with no conversion reports.

For converted CryptoHFTData in the loader's usual `<data_dir>/<symbol>/depth_l2_raw`
layout, the shared reader also uses `reports/YYYY-MM-DD/_done.json` from that root.
A declared open interval yields empty books with `gap=True, no_data=False`, even
if the old checkpoint is outside lookback. Overlapping declarations apply as a
union; a converted midnight carry checkpoint inside a gap is not a restart.
A null end declares no restart in that report's UTC day; a later checkpoint
can start a fresh segment. Crossing into a gap or to a valid restart sets
`reseed`, including when the sample grid skips the entire gap. Refused carry
with no in-day seed yields `no_data=True` outside declared gaps. A malformed
report aborts raw-L2 loading instead of falling back to the native rules.
This does not change the separate sensitivity Bundle v3 path or authorize
promotion of staged data. No Cribado-hashed file is changed by this report handling.

The separate live state machine marks the first delivered diff after replacing
an already-delivered book; reconnect does not erase that obligation, and stale
diffs do not consume it. No network session is started by this change.

An unmarked external producer still cannot communicate its resets automatically.
Historical data without enough identity are handled conservatively; this does
not establish the historical cause, exchange truth, fills or promotion readiness.
The earlier reference-replacement implementation edited the loader and changed
Cribado's code hash. The report handling above leaves that loader untouched.

## Verified boundary

`test_raw_depth_native_delivery.py` drives the actual `BacktestEngine`, builder,
custom-data wrapper, subscriptions and callbacks. Acquisition alone is replaced
with 17 synthetic snapshots and two trades. Whole-sequence and 1-/3-snapshot
streaming chunks produce identical public registry observations, including
execution attribution, positive detections, gap/no-data/reseed and stop reset.
The boundary case now runs both sequence-gap and explicit-reference-replacement
variants through the native bus, each at whole/1/3-snapshot chunk sizes.
The `YAMLSignalStrategy` is constructed but not registered in that delivery test.
This is **not** an archive-capture audit, strategy-PnL test, calibrated book/queue
model, or proof of empirical live/replay parity.

Refreshing has separate native/observer comparison in
`test_refreshing_native_delivery.py`: 19 synthetic snapshots per bid/ask/both
scenario, whole/1/3 chunk equality, gaps/reseed/late events and no orders.
Its private observation callback API is not live trading or a network launcher;
see [refreshing integration](NAUTILUS_REFRESHING_INTEGRATION.md).

### Executed YAML strategy: passive absorption and pay movement

`backend_nautilus/tests/test_depth_strategy_replay_e2e.py` separately executes
an unmodified, factory-built `YAMLSignalStrategy` with each of these two actors.
Six synthetic cases cover the real YAML loader/planner, OHLCV and depth actors,
5-minute evaluation, accepted LONG signal, native orders and `OrderFilled`
events, and the exported closed trade. The fixture buys 0.01 BTC at 50,000 and
exits fully at 50,500 through a configured 100% terminal TP1; the stop is
cancelled and no open position/order or orphan fill remains, including after
engine shutdown. No signal/evaluator/registry publisher/entry bootstrap/fill
handler is replaced.

For each actor, `gap` and `no_data` invalidate a previously true condition
before evaluation. Both that evaluation and the first reseed produce no
signal, order, position or fill, with the account balance unchanged. A later
valid sequence can enter on the same day within the one-hour cooldown, despite
`max_daily_trades: 1`: rejected evaluations did not consume those allowances.

**Limits:** this uses a minimal OHLCV+depth plan, the real classifier's cold-start
RANGE context and an enabled macro entry gate, not mature macro-history coverage.
Raw L2 drives indicators; synthetic quotes/trades provide native fill liquidity
with `bar_execution=False, trade_execution=True`. This is not `nautilus_l2_fill`,
a calibrated queue/slippage model, live/reconnect freshness proof, real-market
profitability, promotion, or executed-YAML coverage for the other depth actors.
The original actor-delivery/chunking test above remains separate evidence.

Run the test with `.venv-nautilus/Scripts/python.exe -B -m pytest -q
backend_nautilus/tests/test_depth_strategy_replay_e2e.py` (one shell command).
Scope and evidence: [test feature record](../odd/tasks/depth-strategy-replay-e2e.md).

## Live restriction and existing Layering delivery

The live CLI rejects all seven actors with exit **2**, before feed checks,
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
[Flipping](NAUTILUS_RAW_FLIPPING.md), [LTHT](NAUTILUS_RAW_LTHT.md),
[Passive absorption](NAUTILUS_RAW_PASSIVE_ABSORPTION.md),
[Pay movement](NAUTILUS_RAW_PAY_MOVEMENT.md).

Passive owns only its five distinct keys: existing `sat_on_*` ownership and
stacking semantics are unchanged; SAT price aliases stay deferred. Its approved
exact-price/aggressor attribution differs from Legacy. `refreshing_*` now has
its own strict raw actor; `lthttf_*` remains unsupported. Planner `validation_status=VALIDATED` means
complete key mapping, not actor fidelity: trust remains SCREENING and
`is_promotable=false`. The passive/pay work and independent verification state
are tracked in [the feature record](../odd/tasks/depth-passive-pay-replay.md).
