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
side with `--l2-depth-levels N` (1–100000; default 2000 for this live-like
profile; the intrabar shared view below defaults to 500). Gaps, missing seeds, and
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

## Shared intrabar book view (raw-L2)

In `evaluation.mode: interval` or `on_change`, Replay and paper/testnet live
raw-L2 actors receive the same bounded view: the N levels nearest the touch on
each side (highest bids, lowest asks). Both lanes call the same function
(`backend_nautilus/indicators/depth/book_view.py::apply_book_view`) before any
raw-L2 actor sees the snapshot, with one shared default `N = 500` per side
(`DEFAULT_BOOK_VIEW_LEVELS`). Change it with `--l2-depth-levels N`
(1–100000) in either Replay (`run_backtest_nautilus.py`) or live
(`run_live_nautilus.py`). `bar_close` Replay keeps the full loader feed and
`bar_close` live Layering keeps its existing live book bound; only explicit
`--l2-depth-profile live-like` keeps the historical Replay behavior.

Choosing 500 (2026-12-20, streamed from the first checkpoint; 11,765 100 ms
diffs = 20 minutes; live seed = top 1,000/side, storage = `4 * N`/side
(raw-only; historical measurement), reference = full recorded book):

| N | range at touch (t=0, bid/ask) | missing at 0 / 5 / 20 min | samples differing | avg missing when differing | max missing (at -$136 move) |
|---|---|---|---|---|---|
| 250 | ~$27 / $29 | 0 / 0 / 0 | 7 / 11,765 | 7.1 | 41 |
| 500 | ~$58 / $59 | 0 / 0 / 0 | 60 / 11,765 | 4.8 | 70 |
| 1000 | ~$132 / $130 | 0 / 0 / 0 | 1,130 / 11,765 | 21.9 | 242 |

The old default 2,000 differed on every sample (average 113.4 missing levels)
because the top-1,000 seed does not contain levels 1,001–2,000. At N=500 the
live view is identical to the full-book Replay view on 99.5% of samples; the
residue is transient during rapid price moves (at a -$136 move at ~74 s, a
one-sample peak of 70 missing bid levels; by the next sampled marks deeper
levels refreshed by diffs brought it back to 0). N=1,000 already differs on 9.6%
of samples, so 500 is the largest N with practically no difference. No periodic
REST reseed or wider coverage machinery was added for large moves: the live
status tells this truth through `seed_may_be_truncated`,
`may_differ_from_replay: true` and source `seed_bounded_unchanged_levels`
(and `stored_limit_pruned` if pruning occurs).

Detectors at N=500 see only the nearest ~$58 per side at the 00:00 touch
(density varies with price). Spoofing (`SPOOFING_NEAR_DISTANCE = $200`),
Pulling (`pulling_near_price` `$200`; its volume/count/zones accumulate over the
visible changes) and PayMovement (pull/stack pairs `$10–$200` apart) therefore
lose their documented `$58–$200` range; Flipping (`$50` bins/tolerance) sits at
the edge of the view and can lose flips beyond it; PassiveAbsorption
(`ABSORPTION_NEAR_RANGE = $100` is declared though not applied by its detector)
and the whole-view LTHT, Layering and Refreshing detectors see only the top-500
levels rather than the full book (Layering's static `avg_qty` is computed over
the view). Raise the shared bound with `--l2-depth-levels N` in Replay (or live)
for any strategy that needs more spatial range; the option is unchanged.

Replay projects the full loaded book and declares the view in `metrics.json`
as `raw_l2_book_view` (`levels_per_side`, `default_levels`, `selection:
nearest_touch`). Live projects the view before raw actors and declares both the
view and seed/book coverage in the session snapshot under
`depth_feed.book_view` (`levels_per_side`, `default_levels`, `selection`,
`storage_mode`, `stored_book_limit_per_side`, `price_band_per_side_usd`,
`seed_limit_per_side`, `seed_levels_bid`, `seed_levels_ask`,
`seed_may_be_truncated`, `stored_levels_bid`, `stored_levels_ask`,
`pruned_ever`, `may_differ_from_replay`, `difference_sources`).

### Bucketed storage and warm-up coverage (S16)

Storage follows what the session needs, never the raw view size N. The pure
choice is `book_view.live_stored_book_policy()`:

| Session kind | Storage | Bound |
|---|---|---|
| raw-L2 actors only, intrabar | top `4 * N` levels/side (`live_stored_book_limit`) | level count, unchanged |
| any bucketed actor (only or with raw) | price band `$4,000`/side (`20 * $100` buckets + `$2,000` move margin) | price range + 100,000-level pathological safety cap, independent of N |
| `bar_close` | unbounded (as at `e25f022c`) | none |

The band (`BUCKETED_STORAGE_BAND_USD`) is `$4,000`/side (`20 * $100` buckets +
`$2,000` margin), chosen from recorded 2026-12-20 checkpoints whose best bid
spans `$47,369.5 -> $45,701.4` (a `$1,668` normal-day excursion; the verifier's
`$47,354 -> $45,935` move is `$1,419`). Pruning is anchored to the per-side
extreme touch since the seed (lowest bid touch seen for bids, highest ask touch
seen for asks), so it never tightens on the side the price is leaving and keeps
the levels needed if price returns. A 100,000-level/side safety cap trims only
pathological growth; at a `$0.1` tick the band is about 25,000-40,000
levels/side on a normal day (the one-pass bucketing cost at 25,000/side is
~10.7 ms once per second), bounded by price range rather than the raw view.
Recorded 2026-12-20 replay after the band/anchor change had 0 differences
against the unpruned book (see the `RTB_T5I_RECORDED` test). `status()` handles
a `None` level bound without raising and is read-only. `book_view.storage_mode`,
`price_band_per_side_usd` and the nullable `stored_book_limit_per_side` expose
which policy is active.

**Coverage / warm-up:** after the initial REST seed (1,000 levels/side) or any
reseed/disconnect, the book needs diffs to fill the 20 `$100` buckets per side.
Recorded diffs on 2026-12-22 after a 1,000-level seed measured the top-20
bucket quantity relative to the full book at ~52% after 1 min, ~92% after 5 min
and ~95% after 15 min. Bucketed depth keys therefore stay out of entries until
both sides show 20 non-empty buckets and at least **300 s** exchange time has
elapsed since the seed/reseed (`bucketed_warming_up`; fields
`bucketed_warmup` with `progress`, `bid_buckets`, `ask_buckets`,
`required_buckets`, `elapsed_ms`, `remaining_ms`, and top-level
`bucketed_warmup_progress`). `dom_mid_price` only depends on the mark price and
is exempt; raw-only strategies are never blocked and an open position keeps its
exits. Completion is recorded only from a valid book snapshot's exchange event time
inside `process_snapshot`; `status()` is read-only and a wall-clock argument
from the publisher thread can never complete warm-up or consume feed warnings.
On a reseed the old book is replaced (not merged) with the REST seed, matching
the Data recorder's checkpoint reseed (`DepthL2Reconstructor`), which is closer
to Replay than retaining levels beyond the REST range. A flagged
(`gap`/`no_data`/`reseed`) snapshot or feed disconnect resets warm-up; the next
clean snapshot starts a fresh 300 s window.
**Windowed history (A5):** when coverage completes, the bucketed actors reset
their warm-up history (`StackingActor` clears its 5-minute events and tracker
baseline, `WallActor` clears wall age/peak memory, `ExhaustionActor` and
`DepthSnapshotActor` are stateless) before that same complete snapshot is fed.
Windowed keys then stay held with `entry_block_reason:
bucketed_window_warming_up` until their rolling window is full. Total wait per
key family after a seed/reseed: DOM 300 s, walls 300 s, exhaustion 300 s,
stacking 600 s (300 s coverage + 300 s rolling window). The status
`bucketed_warmup.window_holds` reports per-actor `required_ms`, `elapsed_ms`,
`remaining_ms`, `keys` and `complete`, plus
`total_wait_seconds_by_key_family`; a `reseed` restarts both waits.

**Cost at 25,000 levels/side** (dense `$0.1` ticks, owner-loop work; 25 runs,
new single-pass bucketing vs previous full-grouping implementation):

| Operation | median | p95 | max |
|---|---|---|---|
| project N=500 raw view (`apply_book_view`, ordered) | 0.014 ms | 0.015 ms | 0.028 ms |
| bucket once/second, new single pass | 10.7 ms | 15.2 ms | 22.3 ms |
| bucket once/second, old full two-pass sort | 26.7 ms | 50.7 ms | 58.3 ms |

(The occasional single-run max above 20 ms is scheduler/GC noise; median/p95
are the steady owner-loop hold.)

New bucketing was verified parity-identical to a full-sort reference at 25k
levels/side. Recorded-style parity (`LiveL2BookReconstructor` with the band
versus unbounded, same starting full book/diffs): 1,260 simulated seconds
(21 min) with a `$300` move gave identical keys for all four bucketed actors
with raw actors present and absent; recorded 2026-12-22 diffs over 20 min
(11,763 diffs, 1,201 one-second samples) had 0 mismatches, with stored band
books peaking at ~11.5k bid / ~10.9k ask levels versus ~25.1k / ~22.5k
unbounded. The old `4 * N` storage could not cover those buckets (it pruned
levels needed by the 20 buckets, changing the keys); the price band does.

**Seed/storage limit (honest comparison):** the live REST seed requests only
Binance's maximum 1000 levels per side. Live therefore knows the seed's levels
plus levels that later appear in diffs; unchanged levels outside the seed (and
levels pruned by the bounded store after large moves) are absent. Replay starts
from the full recorded book. With the same diffs and the same starting book,
both paths publish identical keys for all eight raw actors; after a real REST
seed the live view can still differ from Replay when price brings unchanged
levels outside the seed into the view. That condition is exposed as
`may_differ_from_replay: true` with source `seed_bounded_unchanged_levels` (and/or
`stored_limit_pruned`). The N=2,000 comparison measured over 3000 samples on
2026-12-20 00:00–00:05 UTC found the live view differed on all 3000 samples,
missing 418.7 levels on average when differing (max 2000 at the first seed
sample; stored book reached ~5958 bid / 5608 ask levels without pruning).

**Measured Replay cost** (same recorded 5-minute window, streamed in 20-minute
loader sub-windows; actor timings over 120 consecutive real snapshots, per
snapshot; measured with N=2000, above the N=500 default, so the default is
strictly cheaper). Baseline full book: loader 5.05 ms, Layering+Pulling ~120.4 ms
mean (~111.3 ms median), all eight ~876.7 ms mean (~851.0 ms median). With the
shared view (`N=2000`, optimized in-place ordered projection, shared actor
fast paths): loader 5.52 ms, projection ~0.24 ms mean (~0.21 ms median),
CustomData ~0.003 ms, Layering+Pulling ~4.05 ms mean (~3.50 ms median), all
eight ~38.7 ms mean (~33.9 ms median). Extrapolated over 864,000 samples/day:
base loader/projection ~1.38 h; 2 actors ~2.36 h total; 8 actors ~10.67 h
total (actors dominate at 8). The loader/reconstruction lives in
hashed/canonical files and was not edited; the unhashed projection path was
optimized to mutate the existing snapshot arrays in place and use the ordered
snapshot contract, avoiding a second `CustomData`/`RawL2Snapshot` copy. The
raw-actor fast path accepts the already-validated float book without re-scanning
it (same validation fallback for other inputs).

No empirical live/replay parity is claimed: the tests cover identical diffs
from the same starting book across all eight actors, and the seed/storage
difference is disclosed. Depth remains SCREENING-only and non-promotable.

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

## Live restriction, paper opt-in and existing Layering delivery

For `evaluation.mode: interval` or `on_change`, all twelve depth actors can be
required in **paper** behind the existing explicit flag
`--allow-screening-depth-live` (extended from Layering-only). The launcher is
fail-closed before any network or node work: without the flag it exits 2 with a
message naming the required actors and the flag; on testnet (`--testnet`,
`--testnet-exec`) and mainnet (`--real`/`--mainnet-exec`) the eleven
non-Layering actors are rejected with exit 2 even with the flag. Existing
`LayeringActor` behavior outside paper (paper/testnet/mainnet with the flag, and
the old bar-close rejection paths) is unchanged. `bar_close` strategies keep
their previous JSON/live behavior (the seven raw actors remain rejected with the
old message; the missing depth feed for bar-close bucketed keys is not newly
enabled). Depth remains **SCREENING-only, non-promotable and not VALIDATED**;
the flag is an operator acknowledgment, never promotion evidence. No cache
Cribado file is edited by this feed.

### One live book, two products

The paper session consumes the public book stream (`@depth@100ms` plus
`@markPrice@1s`) via `LiveL2FeedThread` and its REST seed. The two WS streams
use Binance's routed endpoints on separate connections with independent
reconnect: depth on `wss://fstream.binance.com/public`, markPrice on
`wss://fstream.binance.com/market`. On the node's owning event loop,
`LiveDepthSession` delivers:

1. the raw `RawL2Snapshot` at the 100 ms cadence to each required raw actor
   (`Layering`, `Pulling`, `Spoofing`, `Flipping`, `LTHT`,
   `PassiveAbsorption`, `PayMovement`, `Refreshing`), using the shared
   exchange-time grid of `backend_nautilus/data/depth_sampling.py`: at each
   100 ms UTC boundary `T` the snapshot contains every diff with
   `timestamp <= T`, and is delivered once the first diff after `T` proves the
   boundary complete (delay at most one diff, ~100 ms; empty slots repeat the
   state as Replay does). A lost/repeated diff triggers the normal gap/no_data
   handling: the predecessor id is checked before emitting elapsed boundaries,
   so every boundary after the last good diff is flagged `gap=True` (the break
   proves those slots unproven), live re-seeds from REST and resumes on the
   next proven grid boundary, while Replay reconstructs the recorded diffs and
   checkpoints with `gap`/`reseed` flags; and
2. once per exchange second (and on the first valid recovery sample), a
   `BucketedDepthSnapshot` built from the SAME book with the recorder's exact
   `$100` bucketing (`floor(price/100)*100`), shared bid/ask bucket population,
   descending/ascending order, top-20 real buckets with zero-padding removed, and
   the latest exchange mark price, for `DepthSnapshotActor`, `WallActor`,
   `StackingActor` and `ExhaustionActor`. A bucketed snapshot requires a present
   finite positive mark price whose exchange timestamp is at most **10 s** older
   than the snapshot timestamp (markPrice@1s recorded alongside the recorder's
   1 s snapshot; 10 s is the stated markPrice freshness limit). Missing or stale
   mark price suppresses the bucketed product, clears/holds only bucketed keys
   and blocks only strategies reading bucketed keys; raw actors and raw-only
   strategies keep working.

All actors for the snapshot run first, then the strategy's `on_data` runs on the
same loop. No actor or strategy is called from the producer thread. A
strategy with `on_change` therefore reacts to the snapshot itself without
waiting for a trade, using the snapshot timestamp and the last already-processed
trade price. In live intrabar paper the entry-freshness rule of T5b still
applies: the real quote stream decides whether the venue book is fresh (a
snapshot decision submits only when the last quote is not older than the
decision and within the existing exchange-time bound; otherwise it is deferred
until a fresh quote/trade event).

### Gaps, failures, ordering and load

A flagged raw snapshot (`gap`, `no_data`, `reseed`) is delivered to the raw
actors and strategy, does not produce a bucketed product, clears the depth keys
to `None` and holds the watched depth keys (in live paper one book invalidates
both raw and bucketed keys). Disconnect, REST-failure and stale-stream states
(15 s exchange-time staleness limit) do the same; entries are blocked while any
depth key is held/unhealthy and the open position keeps its venue protection and
exits. Recovery after a valid book publishes the actors' new values, releases
the hold and compares against the pre-gap remembered values, so a change across
the gap evaluates once and values cleared during the gap never count as a
change. The state is exposed in the session snapshot and API session listing
under `depth_feed` (`state`, `entry_block_reason`, `book_valid`, `feed_state`,
`last_valid_ts_ms`, `mark_price`, `mark_price_ts_ms`, `mark_price_state`,
`required_keys`, `raw_snapshots`, `bucketed_snapshots`, `skipped_total`,
`lagging`, `held_keys`, actor lists). Whenever a strategy-required key is held
or `None`, or an entry is blocked by depth, `state` is not `ok` and
`entry_block_reason` names it (for example `mark_price_missing`,
`mark_price_stale`, or `<key>_missing`); one WARNING names a required feed that
has not delivered after 15 s and is not repeated each minute. The session
snapshot also carries `loop_lag` (`max_ms`, `p99_ms`, `samples` from a cheap
100 ms owner-loop probe) measured only after the node is running and the first
book is valid; earlier start-up seeding lag is reported separately as
`loop_lag_startup`. Periodic side-car capture (`LiveL2Recorder`) writes
parquet in bounded Arrow chunks so no flush holds the loop more than about
50 ms.

The live paper dispatcher delivers **every** 100 ms snapshot to the depth actors
in FIFO order (T40), matching Replay: a backlog is queued, not coalesced, and
`gap`/`no_data`/`reseed` stay on the snapshot that carried them so CLEAR and
warm-up rules are unchanged. Only strategy **evaluation** is skipped for a
superseded snapshot (`depth_lag` holds decisions; `skipped_total` counts those
skipped evaluations), so a decision is never made on an old book. Snapshots
arrive at most 10 per second; a long backlog yields to the owner loop between
snapshots (zero-delay timer), keeping time-stop/stops/closes responsive. With
60 s of snapshots buffered at once the loop kept serving its heartbeat and all
600 snapshots reached every raw actor; with all twelve depth actors and a
500-level-per-side view the measured cost was median ~13 ms, p99 ~22 ms, max
~25 ms per snapshot (longest continuous work on the loop), heartbeat gap
p99/max ~39 ms on the development machine. Callback failure latches delivery
off until session restart and invalidates depth keys to `None`. The legacy
`create_layering_dispatcher` keeps its bounded coalescing contract for the
Layering-only lane.

### Live trade-order gate (T43)

A live depth snapshot at boundary `T` used to reach the raw actors before
trades with exchange timestamp `<= T` could arrive: the snapshot is emitted by
the first diff after `T` (~218 ms median processing delay) while a trade is
taken to the strategy ~196 ms (per-event) later, with a 280 ms median for the
latest trade of each 100 ms window.  `RawBookTracker` drops a late trade whose
timestamp is not newer than the last processed snapshot, so its book reduction
was classified `PULLING` instead of `EXECUTION` (short90f: first divergence at
`T=1798443329500`, trade `1798443329412` arrived 18.37 ms after the snapshot;
ask `48094.3` fell 0.056 and Replay counted the 0.085 trade as execution while
live counted 0.056 as pulling).  The live depth session now holds a snapshot
`T` until the trade stream has passed `T` (a trade timestamp strictly greater
than `T`), or, in a quiet market, until a quote exchange timestamp reaches
`T + 200 ms`, with a hard maximum hold of 250 ms per snapshot.  The gate lives
only in the live depth session (`LiveDepthSession` + `DepthTradeGateActor`);
Replay is unchanged.  Over the 50,709 post-warm-up snapshots of short90f the
modelled added delay was median 75 ms, p99 173 ms, max 180 ms (with the median
quote delay; the hard cap bounds the worst case to 250 ms).  This gate only
delays depth samples; quotes, trades, stops and closes keep their paths.
At session stop held samples are dropped and the timer cancelled before any
stopped actor can be called; a trade-stream break releases at the 250 ms cap.

T43b (short90g evaluation schedule): the gate used to mark earlier queued
snapshots superseded when a release batch had newer ones, so the strategy
skipped them and later evaluated their changed registry values on a trade tick
(second 90 s paper session: 25,692 condition events at only 10,830 grid times
vs Replay 56,939 at 53,088).  Now every gate-released snapshot is delivered to
the strategy and evaluated once at its own exchange time T (`on_data` uses
the sample clock for trigger/conditions), while live clocks and order data
stay on the newest market: `_live_market_tick_ms` + last trade/quote time
drive cooldown, daily reset, live close-retry service, freshness/stale guards
and `_last_signal_time`; the last trade price is never moved back and the
entry order price uses that newest price.  Replay takes the same code with
`clock_ms=None` (unchanged).  Offline on the captured short90f/short90g data:
short90f 50,793/50,811 equal values (99.96 %), 100 % equal condition side,
49,756/49,756 condition-change times shared, entries 49/49 equal; short90g
50,657/50,799 equal values (99.72 %), 50,798/50,799 equal side, 49,644/49,645
change times (all 49,644 live times in Replay), entries 47/47 within 100 ms
(46 exact).  Gate cap 250 ms reached by 855/50,796 samples (1.68 %) under the
recorded per-100 ms max-latency model (17 with median per-event latencies);
evaluated snapshot delays showed 0.26 % >= 400 ms.

Measured on the same session: the live trade capture timestamp differed from
the Replay `aggTrades_tape` timestamp by 0 or -1 ms for 37.45 % (53,798 of
143,648) of trades.  Source: Nautilus 1.231 `millis_to_nanos` multiplies
milliseconds in binary64; at 2026 epoch values ULP is 256 ns, so 37.5 % of
millisecond residues floor to `ms - 1` in `ts_event // 1_000_000`.  The live
launcher now calls `backend_nautilus/live/exact_time.py` at session start
(paper/testnet/mainnet), which idempotently replaces `millis_to_nanos` in the
two Binance market schema modules (and, consistently, the futures order,
account and execution schema modules plus our `binance_exec_client`; all are
exchange millisecond integer fields, so exact conversion preserves ordering
and equality used by the ledger/reconciliation; missing names warn once and
never fail).  Site-packages and Replay are untouched.  Measured after exact
times: an exchange-order simulation with the exact trade timestamps matches
Replay in 50,691 of 50,709 samples (99.96 %) — identical to the exact-time
Replay-tape simulation.  The 18 remaining samples (`1798443909300` to
`1798443912000`) come from a live-capture book difference: at
`1798443909200` capture lacks canonical bid `47589.4` x `1.46` and has an
extra `47564.1` x `0.002`, consistent with a fresh live REST seed versus
Data's continuous checkpoint book.

### Recording for later comparison (S9)

No second heavy recorder is added. The Data program already runs
`DepthL2RawRecorder` (raw L2 diffs + checkpoints, reconstructable at the 100 ms
grid) and `DepthHFRecorder` (the recorder-identical 1 s bucketed snapshots with
`mark_price`) for the same public market and period; together they cover both
products the paper session saw and allow rebuilding the strategy inputs and the
fresh Replay comparison. The existing session-scoped `LiveL2Recorder` side-car
continues to capture this session's raw snapshots next to `LiveTradeRecorder`
and `LiveFillRecorder`; it is not a substitute for the Data recorders for
bucketed/mark-price reconstruction, and this change adds no additional heavy
recorder.

Example paper invocation and YAML conditions (one bucketed and one raw key):

```bash
.venv-nautilus/Scripts/python.exe scripts/run_live_nautilus.py \
  --strategy depth_paper_probe --strategies-dir <your_strategies_dir> \
  --allow-screening-depth-live --execution-mode nautilus_trade_fill \
  --session-id depth-paper-probe-001
```

```yaml
evaluation:
  mode: on_change
required_conditions:
  - module: depth
    indicator: layering_signal          # raw-L2 100 ms actor key
    operator: "!="
    value: "NONE"
    description: raw-L2 layering
  - module: depth
    indicator: dom_mid_price            # bucketed 1 s recorder-style key
    operator: ">"
    value: 0
    description: bucketed DOM mid price
```

For the already-existing Layering lane, the raw producer schedules callbacks
through `TradingNode.get_event_loop()`. Normal delivery preserves snapshot
identity, exchange timestamps and FIFO; it skips actors not running. For the
paper depth path the coalescing dispatcher above replaces the old fixed
max-pending overflow policy; the legacy `create_layering_dispatcher` remains
unchanged for the existing Layering-only path and its own tests. Shutdown closes
the dispatcher before producer/recorder teardown, suppressing pending callbacks.
Capture stays producer-side and best-effort: a recorded snapshot does not prove
actor consumption. Registry writes are not globally atomic; unrelated producers
are unchanged. This routing is not empirical live/replay parity, YAML execution
proof, PnL validation or promotion.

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
