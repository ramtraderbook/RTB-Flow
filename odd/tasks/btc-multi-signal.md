# BTC multi-signal frozen candidate: Nautilus replay check

Research-only verification that the canonical Nautilus event-driven engine reproduces the
frozen `btc_multi_signal v1` research position path. It changes no rule, feature or
hyperparameter of the frozen candidate, never registers the strategy in any launcher, YAML
directory, Lab, Generator or bot, never touches the Cribado cache or its hashed surface,
and is NOT approved for paper or real money.

## Specs

- S1 Frozen inputs and boundaries.
  - Source of truth: `scripts/research/btc_multi_signal/reference/FROZEN_SPEC.md`. Rules,
    features and hyperparameters may not change.
  - Every file under `scripts/research/btc_multi_signal/reference/` stays byte-identical.
  - No commits, installs or builds. No edits on the Cribado hashed surface
    (`CLAUDE.md` section "Superficie de invalidación del cache Cribado"); the
    `RTB_NATIVE_ENGINE`-empty `_compute_hash_for_backend_nautilus()` value must remain
    `58fcc43c78e8010e`.
  - Production code and tests use the production Nautilus venv and must not require
    `sklearn` or `lightgbm`. Schedule export runs in the research venv only.
  - Data locations: research inputs in `D:/RTB-Flow/results/multi_signal/`, aggTrades in
    `D:/RTB-Flow/data/btcusdt/aggTrades/2025-11-01..2026-12-22`, funding in
    `D:/RTB-Flow/results/research_data/btcusdt/funding_rates_2020_2026.json`, output in
    `D:/RTB-Flow/results/multi_signal/nautilus_replay_v1`.

- S2 Schedule export (T1): reproduce the frozen v4avg target path exactly from
  `pred_v3.parquet` and `hourly.npz`.
  - Signal: `base_dom` columns `{8,24,72}` x (`ridge`, mean of `gbm0..gbm4`), each
    standardized by `x / x.rolling(1440, min_periods=168).std()`, then mean of the six.
  - Percentile: at each 4h-aligned decision timestamp (`t.hour % 4 == 0`) over the whole
    sample, strict fraction of the previous 1080 4h values (finite only, current excluded,
    at least 180 finite) below the current value.
  - Size: `a = min(1, 0.2 / av)`, where `av` is the annualized volatility of hourly log
    close returns (`rolling(720).std() * sqrt(8760))` at that timestamp.
  - 12 rules `(entry E in {0.80,0.85,0.90,0.95}) x (exit X in {0.40,0.50,0.60})` using the
    frozen `v4avg.py` state machine; target exposure = mean of the 12 rule positions.
  - Decision window `2024-01-01` inclusive to `2026-12-15` exclusive, exactly as
    `v3eval.py`/`v4avg.py`; decision time = hourly timestamp `t`; execution time =
    decision + 5 minutes.
  - Output table CSV columns: `decision_time_utc,execution_time_utc,target_exposure`, sorted,
    UTC ISO-8601, only rows where the target differs from the previous target (initial
    previous target = 0). Target in `[-1, 1]`.
  - Manifest JSON records sha256 of `pred_v3.parquet`, `hourly.npz`, `FROZEN_SPEC.md` and
    the schedule CSV, plus row count, time bounds, and the frozen-window/filter constants.
  - Deterministic bytes on repeat runs. Consumers verify manifest hashes (including the
    schedule table hash) and refuse a tampered or missing schedule (fail-closed).

- S3 Research-only Nautilus strategy (`backend_nautilus/analysis/multi_signal/`).
  - Reads only a verified schedule; never synthesizes signals or opens on its own. No stop
    orders, no brackets, no limits: only MARKET orders triggered by schedule execution rows.
  - Sim-time only: decisions use tick `ts_event`/exchange clock, never wall clock.
  - At each execution event, at the first trade tick with `ts_event >= execution_time`, one
    MARKET order moves the net position to `target_exposure * fixed_notional / price`,
    signed, where `fixed_notional` defaults to `100,000 USDT` and `price` is the last
    sim-time trade price at the decision to submit (the triggering tick). Quantity
    magnitude is floored to the instrument size increment (`0.001`); sign gives BUY/SELL.
    Flips cross zero in one netting order (order quantity = desired signed minus current
    signed position).
  - Minimum notional: if `|order_quantity| * price < min_notional` (canonical instrument
    floor 100 USDT), skip the change, keep the actual position, and record the skipped
    event with time, target and notional. Zero-quantity deltas are recorded as skips.
  - Start: replay starts flat. Before processing scheduled changes, at the first tick at or
    after the replay start, take the schedule target in force at the start (last change
    with `execution_time <= replay_start`, or 0 if none). This initial rebalance is part of
    the replay, not an unscheduled entry.
  - End: at the final tick at or after `flatten_at` (last tick of the end date), send one
    MARKET order if needed to flatten to zero.
  - Live refusal: constructing with `live_mode=True` raises, and `on_start` refuses any
    non-backtest clock (`BacktestClock` only). The module is not imported by any launcher,
    Lab route, Generator, bot, or YAML strategy loader.

- S4 Replay runner (T3, `scripts/research/btc_multi_signal/run_nautilus_replay.py`,
  production venv).
  - Uses Nautilus `BacktestEngine` with the canonical `nautilus_trade_fill` venue settings:
    venue `BINANCE`, `NETTING`, `MARGIN`, base `USDT`, `bar_execution=False`,
    `trade_execution=True`, zero-spread synthetic quotes not needed for MARKET-only
    (trade ticks match market orders), reuse `make_instrument` with repo default fees
    `taker_fee=0.00055` (5.5 bps per side, repo default `--fees-pct 0.055`),
    `maker_fee=0.0002`, starting capital `100,000 USDT` and leverage `5`.
  - Streams local daily aggTrades parquet for the replay window. Sparse mode keeps only:
    first tick at/after replay start, first tick at/after each schedule execution time, one
    end-of-day mark tick (last tick of each day), and the end-of-day flatten tick; it must
    be proven on at least 3 full days that this yields fills identical to feeding every
    tick. The proof is a runner/CLI verification with reported day list and equality.
  - Funding is applied from the research funding JSON with the research convention: a
    position held from entry to the next execution (or flatten) pays settlements with
    `entry_time < settlement_time < exit_time` (00/08/16 UTC), long pays positive rate.
    Funding amounts are computed in USDT on the fixed-notional exposure / actual scheduled
    position (same formula in research recomputation and replay, converted with
    `rate * 10000` bps). Funding boundaries are unit-tested.
  - Outputs in `nautilus_replay_v1`: `fills.csv`, `positions.csv`, `daily.csv`,
    `comparison.json`, `SUMMARY.md`.
  - Comparison window `2025-11-01..2026-12-15` inclusive for the 4h execution grid (last
    period exits `2026-12-15 00:05 UTC`; `daily.csv` aggregates periods by entry UTC date).
    Reports research versus Nautilus: annualized return (additive 4h-period bps mean *
    2190 / 100 as in `v3eval.py`), Sharpe (`mean/std * sqrt(2190)` with ddof=0 as in
    `evalu.py`), max drawdown (on cumulative net bps), turnover (`sum |Δexposure|` and per
    year), fees, funding, and per-change fill-price difference in bps versus research price
    (1m open at decision + 5 min). States explicitly that
    exact equality is not expected: research resets notional every 4h and charges 6.5 bps
    per unit including 1 bp slippage; the comparison's research-fixed-quantity figure holds
    fixed quantity between target changes, uses the same 5.5 bps fee and same funding as
    the Nautilus replay, and uses research 4h-aligned marks for returns.
  - Acceptance fixed before running T4:
    (a) same number of position changes except recorded minimum-notional/zero-delta skips;
    (b) median absolute fill-price difference <= 1 bp and 95th percentile <= 5 bps;
    (c) annualized return within 3 percentage points of the research figure recomputed
        with fixed quantity and the same fees.
  - Determinism: two identical runs produce byte-identical outputs (modulo no timestamps).
  - Refuse a tampered schedule (manifest/hash mismatch) and refuse live mode.

- S5 Tests first (observed RED before implementation) in
  `backend_nautilus/tests/analysis/test_multi_signal_schedule.py` and
  `test_multi_signal_replay.py`: synthetic schedule equality against reference v4avg logic;
  causality (no future values in percentile/size/decision); order quantity, sign, flips and
  netting; no order without schedule change; execution at the first tick at/after execution
  time; funding boundaries; minimum-notional skip; end flatten; live refusal; deterministic
  two runs; hash refusal of tampered schedule.

- S6 Documentation `docs/BTC_MULTI_SIGNAL.md`: short and plain description of the model,
  how it was validated (failures, audit, concentration in few trades, 2025 near zero,
  expected +6 to +12%/yr at 1x), what the replay proves and does not prove, remaining gaps
  for paper (live builder for footprint-by-size and DOM features, collector for global
  long/short ratio, DOM staleness and price checks), and clearly "not approved for paper or
  real money".

- S7 Scope/non-goals: no tuning, no parameter changes, no live/paper registration, no
  Cribado cache rebuild, no dependency changes, no commits.
- S8 Live score (T5), display only. Computes the frozen v1 score and target position live,
  identically to the research pipeline, in the research venv. CLI under
  `scripts/research/btc_multi_signal/live/`: `train` (monthly; fits the frozen ridge and 5-seed
  boosted models of the month exactly as `v3.py`, only rows allowed by the 73 h purge, saved
  with a manifest: month, training end, feature list, input hashes, library versions), `score`
  (one shot), `parity --from --to`, `status`. No orders, no exchange keys, never reads `.env`,
  never touches Data, Lab, node, recorders, the hourly-flow service (state read-only) or
  cache-hashed files. Own state folder `D:/RTB-Flow/results/multi_signal/live` (`--state-dir`),
  atomic writes; research files and `reference/` are never modified.
- S9 Inputs. Extend the hourly arrays of `reference/data.py` and `dom.py` beyond the stored
  files from: closed hours of the hourly-flow state (trade tiers, extremes, depth), local
  aggTrades/klines files, Binance public REST (1m klines, funding), the service's positioning
  files (OI, both ratios) and Binance Vision daily files (aggTrades, bookDepth) for past days
  not covered. Day/week value areas use the reference method. Every hour records its source.
- S10 Validity. A missing or invalid input makes the affected features missing as in research
  (NaN; ridge 0-fill). Output states data quality: missing hours in the last 7 days, depth
  status, positioning age. If the last closed hour lacks trades, or more than 10% of the last
  168 h lack trades or depth, the score is `not_available`. Never fill silently. Hours with
  frozen or inconsistent bookDepth are flagged.
- S11 Position continuity. The 12 rules are path dependent: replay from `pred_v3.parquet`
  through live predictions so the live position equals what research would hold. Decisions
  only at 00/04/08/12/16/20 UTC; execution time = decision + 5 min; no order is sent.
- S12 Output `score.json` (atomic): `generated_at`, `hour_ts`, `decision_ts`, score percentile
  0-100 against its own previous 180 days, label (`compra fuerte` >= 90, `venta fuerte` <= 10,
  else `neutral`), target exposure -1..1, rules long/short/flat, previous exposure, next
  decision time, ridge contributions by group (order flow, order book, positioning,
  price/volatility, levels), data quality, model month, `approved_for_trading: false`. One
  line per decision appended to `history.jsonl` without duplicates on rerun.
- S13 Parity on real data (key acceptance). With inputs available up to each time, the live
  code path with archive inputs reproduces research for 2026-12-01..2026-12-15: prediction
  correlation >= 0.999 and maximum position difference <= 1e-6. For hours with live service
  data (from 2026-12-19), compare features built from live inputs versus archive inputs and
  report differences per group, in score percentile and in position. No tuning.
- S14 A `score` run finishes in under 2 minutes, under 4 GB RAM, below-normal priority, at
  most 6 threads.

## Tasks

- T1 Schedule export module/CLI and deterministic manifest.
- T2 Research-only Nautilus strategy in `backend_nautilus/analysis/multi_signal/`.
- T3 Nautilus replay runner with sparse-tick proof and output artifacts.
- T4 Run T1 and T3 on real data once tests pass, low priority, one process at a time, under
  6 GB RAM; report acceptance honestly, no tuning.
- T5 Live, display-only v1 score and target position (S8-S14): tests first, live CLI, parity,
  one real `train` (2026-12) and one real `score`, documentation.

## Log

- L1 (owner, verbatim): «si», answering whether to add the DOM to the model; the parent's
  stated next step after the DOM passed was a Nautilus replay of the averaged version with
  nothing else changed.
- L2. T1-T3 implemented; T4 run on real data with no tuning. Files added:
  `backend_nautilus/analysis/multi_signal/{__init__,schedule,funding,strategy,replay}.py`,
  `scripts/research/btc_multi_signal/{export_schedule,run_nautilus_replay}.py`,
  `backend_nautilus/tests/analysis/test_multi_signal_schedule.py`,
  `backend_nautilus/tests/analysis/test_multi_signal_replay.py`,
  `docs/BTC_MULTI_SIGNAL.md`, `odd/tasks/btc-multi-signal.md`. Reference scripts remain
  byte-identical. RED observed: `D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B -m pytest
  backend_nautilus/tests/analysis/test_multi_signal_schedule.py
  backend_nautilus/tests/analysis/test_multi_signal_replay.py -q` -> 2 collection errors
  (`ModuleNotFoundError: No module named 'backend_nautilus.analysis.multi_signal'`) in
  1.14s. GREEN after implementation: same command -> 15 passed in 3.54s; real-data equality
  test against reference `v4avg.py` ran and passed.
- L3. Real-data T1: `D:/RTB-Flow/results/multi_signal/venv/Scripts/python.exe -B
  scripts/research/btc_multi_signal/export_schedule.py` -> 1033 target-change rows,
  table sha256 `adb01e9a7fa674ab30d12c0e84bc5a070ee43d6fd9abf26fcf2e3a8eb4beaa99`,
  deterministic on repeat. Real-data T3: `D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B
  scripts/research/btc_multi_signal/run_nautilus_replay.py --from 2025-11-01 --to
  2026-12-15 --prove-sparse-days 3 --out D:/RTB-Flow/results/multi_signal/nautilus_replay_v1`
  -> exit 0, 2454 periods, 414 scheduled orders (0 skips), 749 fills (Nautilus splits
  market orders across ticks), final net position 0.0 after end flatten. Sparse proof on
  2025-11-01..2025-11-03 identical fills/orders/skips to full tick feed. Acceptance:
  changes 414/414 PASS; median abs fill diff 0.0111 bps <= 1 PASS; p95 abs fill diff
  0.0167 bps <= 5 PASS; annualized return Nautilus +22.30% vs fixed-qty research +22.33%
  (0.033 pp <= 3 pp) PASS. Research original reset-6.5bps on same slice +22.29%.
  Repo code_hash with RTB_NATIVE_ENGINE empty stayed `58fcc43c78e8010e`. Only
  `scripts/research/btc_multi_signal/**` and `cache.py`-unhashed surfaces changed; no Cribado
  hashed file touched. Scratch outside repo left for parent: `_smoke_replay_v1` directory
  under `D:/RTB-Flow/results/multi_signal/` from development smoke (small, safe to remove).
- L4. T5 implemented (S8-S14). Files: `scripts/research/btc_multi_signal/live/{cli,ms_core,
  ms_inputs,ms_parity}.py`, `backend_nautilus/tests/analysis/test_multi_signal_live.py`
  (unittest). RED: `ModuleNotFoundError: No module named 'ms_core'` in both venvs. GREEN:
  research venv 23 passed; production venv 22 passed, 1 skipped (sklearn/lightgbm).
- L5. Real runs: `train --month 2026-12` (and `2026-11`, needed by the 12-01 00:00 decision),
  `parity --from 2026-12-01 --to 2026-12-15`: archive inputs min correlation
  0.99999999999, max position difference 0.0, 90 decisions. A first run failed (0.9954)
  because the harness assembled inputs only to 12-15 20:00, so the 12-15 bookDepth daily
  file was not read; the harness now assembles whole days and truncates per decision.
  Live versus archive (120 h from 12-19): combined signal correlation 0.9983, percentile
  difference mean 0.37 / max 4.2, position identical on 30 decisions. One real `score` in
  the default state folder: 24.7 s, 521 MB (cold cache, temporary state: 34.2 s, 676 MB).
  The hourly-flow service on 8003 was not running for part of 18:45-19:12 UTC 2026-12-24
  (only read, never stopped or restarted by this task; cause unknown) and was running again
  from 19:12:24 (PID 73256). A later `score` then had the 18:00 depth: percentile 77.5 ->
  74.07, same target.
