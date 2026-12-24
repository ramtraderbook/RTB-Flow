# DOM imbalance continuation with symmetric rolling aggressive flow — preregistration

Research only: SCREENING evidence, no promotion, no live/Cribado execution, no
edits to Cribado-hashed files, and no returns have been computed on real data.

## Amendment notes (before any returns)

- **Amendment 1:** the first protocol proposed `PassiveAbsorptionActor` keys
  gated by `value_area_state_1D`. No return was computed with it. It was
  rejected as not book-imbalance continuation and as belonging to the closed
  zone-trigger line; passive-absorption code/YAMLs/text were removed.
- **Amendment 2:** `aggressive_burst_direction` checks BUY before SELL, so on
  active design days it is almost always BUY (BUY on ~86k/86k snapshots/day,
  SELL 0–110 s/day) and cannot be a symmetric confirmation. `AggressiveActor`
  is Cribado-hashed and is not modified. Burst confirmation is replaced by a
  symmetric comparison of `AggressiveOrderTrackerActor`'s
  `aggressive_rolling_5m` (250 ms sim-time publish, `_get_rolling`): LONG
  requires buy aggressive volume > sell aggressive volume; SHORT is the exact
  mirror (sell > buy). Everything else (12 configs, DOM thresholds, exits,
  costs, windows) is frozen as before.

## 1. Data, coverage and DOM sign/units

Local data (`D:/RTB-Flow/data/btcusdt`): `depth_snapshots/YYYY-MM-DD.parquet`
($100-bucketed DOM at ~1 s) and `aggTrades/YYYY-MM-DD.parquet`. Coverage check
(timestamp counts/gaps only; no prices or returns):

| Day | depth_snapshots rows | depth gaps > 1.5 s / max gap | aggTrades rows | agg gaps > 5 s / max gap | Decision |
|---|---:|---|---:|---|---|
| 2026-12-14 | 84,286 (starts 00:32:55) | 36 / 89.0 s | 2,270,549 | 0 / 4.7 s | excluded: partial depth start |
| 2026-12-15 | 86,341 | 34 / 14.0 s | 3,307,347 | 0 / 4.2 s | design |
| 2026-12-16 | 86,386 | 12 / 3.0 s | 3,230,964 | 0 / 3.0 s | design |
| 2026-12-17 | 86,288 | 21 / 64.0 s | 2,706,143 | 0 / 4.8 s | design |
| 2026-12-18 | 86,303 | 15 / 57.0 s | 2,680,403 | 0 / 4.5 s | design |
| 2026-12-19 | 86,378 | 6 / 17.0 s | 1,694,473 | 2 / 5.7 s | design |
| 2026-12-20 | 86,386 | 8 / 5.0 s | 1,709,166 | 4 / 7.8 s | holdout |
| 2026-12-21 | 86,354 | 27 / 9.0 s | 1,915,911 | 0 / 3.9 s | holdout |
| 2026-12-22 | 86,362 | 10 / 30.0 s | 2,981,395 | 0 / 4.2 s | holdout |
| 2026-12-23 | 73,570 (ends 20:30:29) | 19 / 241.0 s | missing | — | excluded: partial + no aggTrades |

Frozen windows: **design 2026-12-15..19**; **holdout 2026-12-20..22**.
Depth gaps above are recorded as gap intervals in Step A. 2026-12-14 and
2026-12-23 are excluded before freezing.

`DepthSnapshotActor` sign convention, units and depth range (verified in
`backend_nautilus/indicators/depth/depth_actor.py`):

- `dom_bid_total` / `dom_ask_total` sum recorded $100-bucket quantities;
  `dom_imbalance_pct = 100 * (dom_bid_total - dom_ask_total) /
  (dom_bid_total + dom_ask_total)` when total > 0, else `0.0`.
- Units: **percentage points of total recorded depth**, range `[-100, +100]`.
  Positive = bid-heavy rest (bullish pressure), negative = ask-heavy.
  `DepthSnapshotActor` publishes on a 500 ms sim-time throttle; the ~1 s
  archive therefore publishes each snapshot.
- Depth range: 20 recorded $100 buckets per side (`bid_price_0..19`,
  `ask_price_0..19`, nearest to mid first; zero padding dropped), at most
  ~$2,000 per side from the touch. `dom_pressure` thresholds ±10/±30 are not
  used.

## 2. Frozen trigger, rolling-flow threshold and configurations

`AggressiveOrderTrackerActor` publishes `aggressive_rolling_5m` on a 250 ms
sim-time throttle; `_get_rolling` returns `{buy_count, sell_count, buy_vol,
sell_vol}` over the trailing 300 s for tracked trades >= 0.01 BTC (whale +
large). There is no net/delta or buy-share subfield. As instructed, the
fallback indicator-to-indicator comparison is used:

- **LONG:** `dom_imbalance_pct >= +T` AND
  `aggressive_rolling_5m.buy_vol > aggressive_rolling_5m.sell_vol`.
- **SHORT (exact mirror):** `dom_imbalance_pct <= -T` AND
  `aggressive_rolling_5m.sell_vol > aggressive_rolling_5m.buy_vol`.

The comparison threshold is the strict sign threshold (net = 0 BTC): positive
net buy aggressive volume for LONG, negative for SHORT. Design-day distribution
of the 5-minute rolling net aggressive volume at depth snapshot times was
checked without returns: absolute median 91.4 BTC, P75 193.9, P90 397.2, P95
602.5 BTC; signed medians per day range −0.2 to −21.8 BTC (symmetric around
zero). A non-zero net threshold cannot be expressed with separate buy/sell
volumes in the YAML engine, so the mandated fallback strict comparison
implements the symmetric zero threshold; both sides fire in the count-only
pass.

DOM thresholds from the design-day distribution (unchanged): absolute P95
17.69, P99 25.33 percentage points -> **T = 15.0 and T = 25.0**. Exactly
**12 configurations** (2 sides × 2 thresholds × 3 exit profiles; all reported):
fast SL 20/TP 30 bps/max hold 300 s (score horizon 300 s); medium 30/50/900 s
(score 900 s); wide 40/70/1800 s (score 900 s proxy; 30-minute max hold).
All targets exceed 12 bps round trip. Frozen: `evaluation: {mode: on_change}`,
MARKET entry next trade, native brackets, `tp1_close_pct: 100`, trailing off,
`context_invalidation: false`, macro gate off, all market modes, cooldown 60 s,
max 100/day, `fixed_usd: 100`, Replay capital 1000, leverage 1. Costs:
0.05 % taker per side + 0.01 % slippage per side = **12 bps round trip**;
gross and net reported separately.

YAMLs are in `backend/signals/research_strategies/` (12 files; the two legacy
study names hold `long_t15_fast`/`short_t15_fast`; the others are
`research_l2_dom_imbalance_{long,short}_t{15,25}_{fast,medium,wide}.yaml`).
`on_change` resolves dotted operands to base watched key `aggressive_rolling_5m`
and `dom_imbalance_pct`; both are planner-mapped to
`AggressiveOrderTrackerActor` and `DepthSnapshotActor` (`VALIDATED`, no
unsupported keys).

## 3. Trigger counts per day and configuration (count-only)

Count-only pass on design days only; no returns computed. Exit profiles share
the trigger/admission stream per side/threshold, so each of fast/medium/wide
has the same counts:

| Config group (fast/medium/wide each) | 12-15 raw/adm | 12-16 raw/adm | 12-17 raw/adm | 12-18 raw/adm | 12-19 raw/adm |
|---|---:|---:|---:|---:|---:|
| `long_t15_*` | 9126 / 100 | 13625 / 100 | 1447 / 98 | 4890 / 100 | 0 / 0 |
| `long_t25_*` | 1365 / 82 | 1440 / 78 | 314 / 28 | 474 / 36 | 0 / 0 |
| `short_t15_*` | 4517 / 100 | 987 / 68 | 12959 / 100 | 754 / 50 | 0 / 0 |
| `short_t25_*` | 493 / 31 | 102 / 10 | 1677 / 64 | 112 / 13 | 0 / 0 |

Both LONG and SHORT fire on every active design day (12-19 has zero because
its DOM range never reaches ±15 pp); admitted design totals: LONG15 398,
LONG25 224, SHORT15 318, SHORT25 118. Raw = condition-true watched-key change
evaluations; adm = after 60 s cooldown and 100/day cap.

## 4. Step A method and measured cost

Script `scripts/research/l2_second_level_imbalance.py` streams bucketed
`depth_snapshots` + `aggTrades` in bounded batches through the real
`DepthSnapshotActor` and `AggressiveOrderTrackerActor` and mirrors `on_change`
watched-key comparison. No raw L2.

- Entry: first aggTrade strictly after trigger event timestamp; trigger price
  is the last processed trade for snapshot events / triggering trade for trade
  events.
- Horizons 1/5/30/60/300/900 s; horizon price = last trade <= trigger+h; gross
  signed bps; net = gross − 12 bps.
- Censoring: gap intervals depth >1500 ms / aggTrades >5000 ms overlapping
  `(trigger, trigger+h]` -> `censored_gap`; no entry/horizon trade ->
  `censored_no_trade`; horizon reaching UTC day end -> `censored_day_end`.
- Admission: per `(side, threshold)` cooldown 60 s, daily cap 100; profiles
  reuse trigger events.
- Baseline: deterministic same-UTC-minute whole second per admitted trigger
  (seed 20261220 + day ordinal + key offset), same rules.
- Summary reports all side/threshold/horizon cells and all 12 configs at score
  horizon. Below-normal priority, MemoryGuard 12 GiB free-RAM abort / 8 GiB
  RSS ceiling, one process.

Measured count-only pass (same streaming path, no returns): 12-15 121.38 s /
0.292 GiB; 12-16 122.02 s / 0.344 GiB; 12-17 118.45 s / 0.336 GiB; 12-18
105.55 s / 0.332 GiB; 12-19 65.82 s / 0.310 GiB (1.1–2.0 min/day, ~0.34 GiB
peak RSS, all 5 days ~8.9 min one process).

Commands:

```bash
# Count-only (no returns, writes no files):
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B \
  scripts/research/l2_second_level_imbalance.py \
  --data-dir D:/RTB-Flow/data --from 2026-12-15 --to 2026-12-19 --count-only

# Full Step A (parent only; computes returns; resumable day JSONs):
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B \
  scripts/research/l2_second_level_imbalance.py \
  --data-dir D:/RTB-Flow/data \
  --out D:/RTB-Flow/results/l2_second_level \
  --from 2026-12-15 --to 2026-12-19
```

## 5. Pass rule (12-configuration corrected) and Step B

Family alpha 0.05; per-configuration alpha 0.05/12 = 0.004167. A config passes
Step A iff design admitted triggers >= 100, score-horizon gross mean > 12 bps,
and the 99.583 % one-sided day-block bootstrap lower bound (0.4167th percentile
of resampled day uplift, 5000 resamples, seed 20261221) of trigger-minus-
baseline gross mean > 0. All 12 configs reported; no substitution.

Step B runs fresh Replay on all three holdout days **2026-12-20..22** for the
config(s) passing Step A; if none passes, the single best design config by
score-horizon gross mean runs once labelled **event-path check only**. Supported
iff >=10 closed trades, net total PnL > 0, and net mean per trade > 0 after
0.05 % taker/side + 0.01 % slippage/side; gross and net reported separately.
Positive verdict requires both; no promotion.

Step A emits exact commands in `<out>/step_b_commands.sh`; regenerate with
`--replay-commands-from <out>/summary.json`. Exact form:

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/run_backtest_nautilus.py \
  --strategy <config.yaml_name> \
  --strategies-dir D:/RTB-Flow/.worktrees/l2-second/backend/signals/research_strategies \
  --from 2026-12-20 --to 2026-12-22 \
  --data-dir D:/RTB-Flow/data \
  --execution-mode nautilus_trade_fill \
  --fees-pct 0.05 --slippage-pct 0.01 \
  --capital 1000 --leverage 1 \
  --output D:/RTB-Flow/results/l2_second_level/replay_<config_id>_holdout
```

Example (`long_t15_fast`, `research_l2_second_level_imbalance_long`):

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/run_backtest_nautilus.py --strategy research_l2_second_level_imbalance_long --strategies-dir D:/RTB-Flow/.worktrees/l2-second/backend/signals/research_strategies --from 2026-12-20 --to 2026-12-22 --data-dir D:/RTB-Flow/data --execution-mode nautilus_trade_fill --fees-pct 0.05 --slippage-pct 0.01 --capital 1000 --leverage 1 --output D:/RTB-Flow/results/l2_second_level/replay_long_t15_fast_holdout
```

## 6. on_change wiring verification (synthetic)

Synthetic `BacktestEngine` tests (real `YAMLSignalStrategy`,
`DepthSnapshotActor`, `AggressiveOrderTrackerActor`) in
`backend_nautilus/tests/analysis/test_l2_second_level.py`:

- Bucketed snapshot at BASE+1500 ms with DOM >15 pp fires at snapshot timestamp
  1500 ms and fills only on the next trade at 2000 ms.
- Dotted rolling conditions
  (`aggressive_rolling_5m.buy_vol > aggressive_rolling_5m.sell_vol`) resolve
  and `_on_change_watched_keys()` includes `aggressive_rolling_5m`. With DOM
  >15 already true, a 250 ms publish at 1600 ms changes rolling buy>sell and
  fires at 1600 ms; fill occurs on next trade 1700 ms.
- Mirror test: the same synthetic data reflected in price and side (ask-heavy
  book, flipped aggressor sides, prices reflected around 100000) fires the
  mirrored SHORT at the same timestamp/next fill with mirrored prices.

Observed tests-first RED before implementation: `3 failed, 9 passed` (old burst
protocol vs new trigger/YAML; mirror harness direction fixed after RED); final:
`12 passed`.

## 7. Limits and risks

- `dom_imbalance_pct` covers only 20 recorded $100 buckets per side (~$2,000
  depth range), not full raw L2; SCREENING-only, non-promotable.
- Rolling comparison threshold is strict zero net (`buy_vol > sell_vol` /
  `sell_vol > buy_vol`); the YAML engine cannot express a non-zero net
  threshold from separate buy/sell volumes. The comparison is symmetric and
  both sides fire, but it does not measure magnitude beyond sign.
- `AggressiveOrderTrackerActor`'s `aggressive_burst_direction` remains
  BUY-biased (BUY checked first, saturated on design data); documented here and
  not used. It is not modified (Cribado-hashed).
- 2026-12-19 has zero triggers (DOM range within ±13.3 pp); 2026-12-23 excluded
  (no aggTrades, partial depth); 2026-12-14 excluded (partial depth).
- Step A horizon returns are not barrier-exit simulations; Step B tests exits
  only on the holdout days. One pass on 3 days is not durable edge proof.
- No returns were computed during T1; all real-data commands run were
  count-only/metadata/gap checks or synthetic tests.

## Verdict

Null. No configuration passed Step A on the design days; the best gross mean equals its same-minute baseline and the largest uplift is +0.78 bps against 12 bps of cost. The held-out Replay had no trigger at the selected threshold, so it adds no evidence for or against. Scope: five design days, a $100-bucketed book recorded once per second, market entries. Details and artifacts: `odd/tasks/l2-second-level.md`.
