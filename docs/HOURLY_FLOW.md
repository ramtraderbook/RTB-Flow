# Hourly aggressive and passive flow indicator

Separate, loopback-only context program that aggregates, per UTC hour:

- **Aggressive flow** from recorded trades: taker buy/sell BTC in USD-notional tiers,
  $10-bucket volume and the lowest/highest 20% of the hour's price range.
- **Passive depth** from the recorded L2 book: cumulative resting BTC within
  1, 2, 3 and 5% of mid on each side, sampled every 30 s and averaged over the hour.
- **Positioning** from Binance public 5m endpoints (open interest,
  top-trader position ratio, global long/short account ratio), stored under the
  indicator's own state folder for later model use.

It is **context only, not a trading signal by itself**. It never feeds the Signal
Engine, bots, AI-to-signals or the Cribado cache; no production Data/Lab/node/
supervisor/recorder code is imported for execution or modified.

## Start / stop

The process only reads `D:/RTB-Flow` data and writes under its state root
(default `D:/RTB-Flow/results/hourly_flow/live`). It binds loopback only
(default `127.0.0.1:8003`) and runs with below-normal CPU priority.

```bash
# normal start (production data root, default state root, port 8003)
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/run_hourly_flow.py

# spare port + temporary state folder (does not touch production state)
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B scripts/run_hourly_flow.py \
  --data-root D:/RTB-Flow --state-root D:/Temp/hourly_flow_state \
  --host 127.0.0.1 --port 18003 --rebuild-hours 0 --no-positioning

# stop: Ctrl+C / terminate the process (no other process is affected)
```

Options:

| Option | Default | Meaning |
|---|---|---|
| `--data-root` | `D:/RTB-Flow` | Recorded data root (read-only). Worktrees have no data. |
| `--state-root` | `<data-root>/results/hourly_flow/live` | Hours, cursor and positioning state. |
| `--host` / `--port` | `127.0.0.1` / `8003` | Loopback bind only; other hosts are refused (exit 2). |
| `--rebuild-hours` | `24` | Closed-hour window scanned for missing hours with recorded data (`0` disables). |
| `--no-background-rebuild` | off | Build missing closed hours synchronously on refresh instead of in the background (opt-out/rollback). |
| `--depth-provider` | `live` | `live` reads `data/btcusdt/depth_l2_raw`; `cryptohftdata` reads the historical converted root (validation only). |
| `--no-positioning` | off | Disable Binance public positioning REST collection. |
| `--positioning-backfill-days` | `30` | First-start backfill window for the three 5m series. |
| `--model-score-file` | `<data-root>/results/multi_signal/live/score.json` | Read-only live model score JSON shown by `/api/hourly-flow/model-score` (default `D:/RTB-Flow/results/multi_signal/live/score.json`). |
| `--log-level` | `warning` | Uvicorn log level. |

On startup the worker computes the current developing hour and, for the recent
closed-hour window, fills missing closed hours with recorded trade/depth data.
By default this history is built incrementally in one background thread,
newest missing hour first, so a 24 h panel fills top-down while the live hour,
API and positioning stay responsive. Each completed hour is written atomically
immediately (`fsync` + replace) to `<state-root>/hours/{YYYY-MM-DD}.parquet`,
so a crash loses at most the hour in progress and never leaves a partial file.
Rebuilding the same inputs produces the same bytes. A restart reuses already
stored closed rows and only fills missing ones (including older gaps not
adjacent to stored hours).

Real closed-hour builds take roughly 10–25 s each depending on concurrent
live refreshes, so a fresh 24 h history takes several minutes in the
background; the hour currently developing is still refreshed independently. A failed hour is
logged and retried with exponential backoff up to a capped attempt count, then
left reported in health `rebuild.errors`. Pass `--no-background-rebuild` to
restore the synchronous on-refresh rebuild (no background thread).
Hours that ended less than 10 minutes ago wait for the recorder flush before
being finalized.

## API

Read-only, CORS allowed for loopback HTTP origins only: any
`http://localhost:<port>` or `http://127.0.0.1:<port>` (also the no-port
variants, and the original `5173`/`5174` UI ports). Any port is accepted,
including `5175` for a copied/preview Vite UI. All non-loopback origins,
`https://` origins, malformed suffixes (`localhost.evil.com`,
`127.0.0.1.evil.example`), `null` and empty origins are refused; CORS
preflight (`OPTIONS`) follows the same rule.

- `GET /api/hourly-flow?hours=48` — contiguous UTC hours, **newest last**;
  `hours` 1..1000, default 48. Missing/unknown hours are returned with `null`
  numbers, `trades_complete: false`, `depth_status: "missing"`.
- `GET /api/hourly-flow/health` — process/refresh health and positioning status.
  Includes a `rebuild` object: `enabled` (window > 0), `background` (background
  mode on/off), `pending` (missing eligible closed hours still to build,
  newest-first; permanently failed hours are excluded), `last_built_ts` (UTC
  hour start ms of the last hour written), `current_build_ts` (hour currently
  being built, or `null`) and `errors` (recent failed-hour messages, newest
  last, capped).
- `GET /api/hourly-flow/model-score` — read-only, always HTTP 200, reads the
  live model score file per request and returns it reduced to `status` (`ok`,
  `not_available`, `stale`, `missing` or `error`), `generated_at`, `hour_ts`,
  `score_percentile`, `label`, `decision_ts`, `decision_score_percentile`,
  `target_exposure`, `previous_exposure`, `rules`, `next_decision_ts`,
  `contributions_ridge`, `data_quality.not_available_reasons` and
  `approved_for_trading`. `stale` means `hour_ts` is more than 2 h 30 min old;
  then `score_percentile` and `label` are `null`. `not_available` keeps
  `data_quality.not_available_reasons`; a missing, unreadable or partially
  written file returns `missing`/`error` with null fields and never affects the
  hours or health endpoints. Only GET is allowed.
- `GET /api/hourly-flow/model-history?hours=168` — read-only hourly history from
  `<data-root>/results/multi_signal/live/model_history.jsonl`, `hours` 1..1440
  (default 168, HTTP 422 outside). Always HTTP 200: `status` is `ok`, `stale`,
  `not_available` or `error`, always with `approved_for_trading: false`,
  `hours` (oldest first, at most `hours` records), `latest_hour_ts`,
  `skipped_lines`, `truncated` and `reason`. An absent file returns
  `status: "not_available"` with `reason: "history_file_absent"` and
  `hours: []`; malformed JSON lines are skipped (counted in `skipped_lines`);
  an existing file with no valid records is `error`; a latest record older than
  2 h 30 min is `stale` with the historical records preserved. Each record is
  the scorer's hourly schema (`hour_ts`, `source` `live`/`recalculated`,
  `score_status`/`reason`, `score_percentile`, `label`, hour `price_close`/
  `price_high`/`price_low`, `forecasts` `8h`/`24h`/`72h` percent,
  `contributions_ridge`, decision fields, optional `execution_price` joined by
  `decision_ts` from `model_positions.jsonl` when available, compact `inputs`);
  numeric values are JSON numbers or `null`, and `approved_for_trading` is
  forced `false` even if the file said otherwise. Reads are bounded by
  bytes/lines (tail of the file if over the limit).
- `GET /api/hourly-flow/model-trades` — read-only virtual trades derived from
  `<data-root>/results/multi_signal/live/model_positions.jsonl` (current mark
  price from the latest `model_history.jsonl` record). Always HTTP 200 with
  `virtual: true`, `approved_for_trading: false`, `status`, `current_price`,
  `current_price_hour_ts`, `latest_decision_ts`, `decisions`, `skipped_lines`,
  `truncated`, `reason`, `open` and `closed`. Absent file returns
  `status: "not_available"` with empty lists; corrupt lines are skipped; all
  corrupt returns `error`; stale follows the same 2 h 30 min threshold from the
  latest history hour (or latest decision if no history file). Trades group
  consecutive same-sign exposure into `long`/`short` virtual trades with entry,
  average entry, additions, close, 6.5 bps cost per unit exposure traded and
  known `funding_bps`; open trades report `unrealized_percent_of_capital` and
  closed trades `result_percent_of_capital`. Missing execution prices never
  drop an interval: the previous exposure keeps being valued from its last
  known price to the next known price (or the current price), the trade sets
  `pending_execution_price: true`, unpriced entries/additions set
  `entry_provisional`/`average_entry_provisional`/addition `provisional` instead
  of reusing the old average silently, and missing funding sets
  `funding_complete: false`. If no price at all is available the percent
  fields are `null` with a `reason` (`no_price_available`, `no_current_price`,
  `no_price_after_pending_close`). Nothing here trades.
- `GET /api/hourly-flow/model-results` — read-only exported results JSON from
  `<data-root>/results/multi_signal/live/model_results.json` (generated by
  `scripts/research/btc_multi_signal/live/export_results.py`). Always HTTP 200;
  `status` is `ok`, `not_available` (absent file, `reason:
  "results_file_absent"`) or `error` (`results_file_corrupt`,
  `results_file_too_large` above 8 MB, `results_file_unreadable`).
  `approved_for_trading` is forced `false`. The payload carries metadata
  (`generated_at`, `source`, `warning`) plus `backtesting` (periods 2018–19
  spot without DOM, 2021–23 without DOM, 2024–26 with DOM; all metrics,
  including commissions and funding paid; equity, drawdown and monthly series
  separated per period; complete trade lists for both Nautilus periods derived
  from `full_replay/{P1,P2}/fills.csv` with `build_stats.py`/`stats_core.py` and
  checked against `stats.json`; `source` and `generated_at` per block) and
  optional `full_replay` from
  `results/multi_signal/full_replay/stats.json` when present. GET only.

Unknown values are JSON `null`; numbers are JSON numbers, never strings.
The current developing hour has `"closed": false` and its averages use the
samples available so far (up to `depth_as_of`, the latest recorded depth row).
- `GET /api/hourly-flow/paper-status` and
  `GET /api/hourly-flow/paper-trades?account=A|B` — read-only state, fills,
  orders and decisions of the simulated model paper bot (`docs/MODEL_PAPER.md`).
  Optional `bot_id` (default `btc_multi_signal_v1`). Every payload has
  `simulated: true` and `approved_for_trading: false`; a missing state is
  `not_available`, a heartbeat older than 90 s is `stale`; trade lists are
  bounded to the last 1000 lines. GET only.
  Each account in `paper-status` also has `initial_capital`, `leverage`,
  `day_start_equity`, `day_result_usdt`, `day_result_pct` (signed),
  `peak_equity` and, inside `limits`, `pause_day_loss_pct`,
  `warn_drawdown_pct`, `pause_drawdown_pct`, `end_drawdown_pct`
  (`limits.day_loss_pct` and `limits.drawdown_pct` are the current values).
  Unknown values are `null`.
- `GET /api/hourly-flow/paper-equity?account=A|B&hours=N` (1..2160, default
  720): `{status, account, simulated, points: [{ts, equity}], downsampled,
  truncated}` from the account's `equity.jsonl` (`ts` in epoch ms, one point a
  minute). Above 2000 points each time bucket keeps its minimum and last value.
  Corrupt lines are skipped; no file or no point in the window is
  `not_available`; reads are bounded to the last 48 MB.
  `model_points: [{ts, result_pct}]` is the model line (below), one point at
  each hour and one now; `model_status` is `ok` or why it cannot be built.
- `paper-trades` adds `round_trips`: `{id, side, status, opened_at, closed_at,
  entry_avg, exit_avg, max_size_btc, max_exposure_pct, additions, gross_usdt,
  fees_usdt, funding_usdt, net_usdt, net_pct_initial}` (times in epoch ms). One
  trade per same-side position; a flip closes one and opens the next, splitting
  the fee by quantity; funding goes to the trade open at the settlement; the open
  trade is marked at the last price, so the sum of `net_usdt` is equity minus
  initial capital. `null` with `round_trips_reason` when the records cannot
  rebuild the position.
- `paper-status` adds `s10_difference_pct` (account result minus model result
  now, in percent of initial capital) and `s10_computed_at_ms`.

**Model line versus taker shadow account.** Both are takers with the account's
size rules and taker fee. The shadow (kept by the bot, `shadow` in the status)
applies only the decisions the account actually used, when it used them. The
model line (computed by this service) applies every decision the scorer
published since the account's first used one, including those missed while off,
paused or ended, each at its publication time and the price of that moment, so
time off shows in the difference. The bot records that price; for decisions it
did not see live it asks Binance's public 1m candles (first candle at or after
publication). Without a price the next known one is used and `model_flags` says
`price_approximated:<decision_ts>` (`price_pending:<decision_ts>` when there is
none yet). Funding uses the settlements the account recorded; hourly marks use
the scorer's hourly close, else the bot's minute price.

`s10` in `paper-status` is the success verdict: `{decisions_ok, fills_ok,
difference_ok, decisions_source_late, verdict: pass|fail|not_yet, reasons}`
(rules and reason codes in `docs/MODEL_PAPER.md`). Each account also has
`closing` (`null`, or the running close with `waiting`: `waiting_for_data`). The optional `bot_id` accepts only configured ids
(422 otherwise).

### Fields

| Field | Meaning |
|---|---|
| `ts` | UTC hour start, epoch milliseconds. |
| `closed` | `true` for completed hours, `false` for the developing hour. |
| `price_close` | Last trade price in the hour (`null` if unavailable, e.g. footprint-only compact history). |
| `buy_t0`, `sell_t0` | Aggressive buy/sell BTC with trade notional `< 10,000` USD. |
| `buy_t1`, `sell_t1` | `10,000 <= notional < 100,000` USD. |
| `buy_t2`, `sell_t2` | `100,000 <= notional < 1,000,000` USD. |
| `buy_t3`, `sell_t3` | `notional >= 1,000,000` USD. |
| `large_net` | `(buy_t2 + buy_t3) - (sell_t2 + sell_t3)` BTC. |
| `small_net` | `buy_t0 - sell_t0` BTC. |
| `total_net` | Sum of all buy tiers minus all sell tiers (BTC). |
| `low20_buy`, `low20_sell` | Buy/sell BTC in $10 buckets in the lowest 20% of the hour's bucket range (`bucket <= lo + 0.2*(hi-lo)`). |
| `high20_buy`, `high20_sell` | Buy/sell BTC in buckets in the highest 20% (`bucket >= hi - 0.2*(hi-lo)`). |
| `depth` | Object keyed `"1"`, `"2"`, `"3"`, `"5"`: each `{bid, ask, imbalance}`; cumulative resting BTC within ±1/2/3/5% of mid, hourly mean over valid 30 s samples; `imbalance = (bid-ask)/(bid+ask)`. A band with fewer than 70% valid samples is `null`. |
| `trades_complete` | `true` when the hour's trades have no `agg_trade_id` gap (after dedupe by `agg_trade_id`). |
| `depth_status` | `ok`, `partial`, `reseeding`, `stale` or `missing` (see below). |
| `depth_as_of` | Epoch ms of the latest recorded L2 row used (developing hour shows flush lag). |
| `source` | Trade source used for the hour: `tape`, `aggTrades`, `footprint_1m` or `none`. |

Stored Parquet rows also include `depth_source` and the flat `depth_*` columns.

### JSON example (real live call, 2026-12-24 developing hour; decimals rounded for readability)

```json
{
  "ts": 1798128000000,
  "closed": false,
  "price_close": 49427.8,
  "buy_t0": 114.312,
  "sell_t0": 93.796,
  "buy_t1": 346.283,
  "sell_t1": 249.359,
  "buy_t2": 236.205,
  "sell_t2": 510.737,
  "buy_t3": 50.478,
  "sell_t3": 85.09,
  "large_net": -309.144,
  "small_net": 20.516,
  "total_net": -191.704,
  "low20_buy": 55.588,
  "low20_sell": 75.56,
  "high20_buy": 153.685,
  "high20_sell": 164.876,
  "depth": {
    "1": {"bid": 2125.262, "ask": 2213.259, "imbalance": -0.020283},
    "2": {"bid": 5608.861, "ask": 5743.565, "imbalance": -0.011866},
    "3": {"bid": 6066.158, "ask": 6497.848, "imbalance": -0.034359},
    "5": {"bid": 6850.099, "ask": 7274.073, "imbalance": -0.030018}
  },
  "trades_complete": true,
  "depth_status": "ok",
  "depth_as_of": 1798128222901,
  "source": "tape"
}
```

## Validity states and never-silent rules

- `missing`: no usable depth data/checkpoint for the hour.
- `stale`: latest recorded depth row is more than 10 minutes older than the
  hour end (or now for the developing hour); a book frozen while trades occur
  with all bands unusable is also `stale`.
- `reseeding`: a recorded checkpoint reseed/truncation was detected: a book
  that does not reach a percent band, or a sudden loss of most levels between
  samples (rolling level max drops by more than 25%, latched until the book
  recovers). Affected samples are marked invalid; points before the live
  recorder fix (before 2026-12-18 15:26 UTC) therefore come out `reseeding` with
  null bands rather than low fake values.
- `partial`: some samples invalid (mid disagreement > 0.2% with the latest
  trade price, frozen book, sequence gap, declared CryptoHFTData cut, missing
  tail) or some bands below the 70% valid-sample floor; usable bands are still
  reported.
- `ok`: fresh depth, both sides reach every reported band, no affected samples,
  and every band has at least 70% of expected samples valid.

Depth samples are the 30 s grid points inside the hour. Sampling is a forward
pass: for each point the latest checkpoint at/before the point seeds the book,
diffs in `(checkpoint, sample]` are applied once, and only one shard table is in
memory at a time. Files are closed right after each read; missing, corrupt or
purged files are skipped. Recorded `aggTrades_tape` segments ignore `.tmp`
files and are deduped by `agg_trade_id`. Older days fall back to
`data/btcusdt/aggTrades/{date}.parquet`, then
`results/research_data/btcusdt/footprint_1m/{date}.{fp,sz}.parquet` (the
reference `$10` bucket and tier algorithm).

## Positioning storage (S5)

Under `<state-root>/positioning/`:
`openInterestHist.parquet`, `topLongShortPositionRatio.parquet`,
`globalLongShortAccountRatio.parquet`, each keyed by exchange
`exchange_ts_ms` and refreshed from
`https://fapi.binance.com/futures/data/<endpoint>` with `period=5m`,
`limit=500`. On first start it backfills up to 30 days (global ratio is not
collected elsewhere); the first `startTime` is clamped to Binance's accepted
window with a 2 h margin (`now - 30 days + 2 h`) so the request is not rejected
with HTTP 400 `-1130`. Pagination uses bounded `startTime`/`endTime` windows so
the full accepted range fills (not only the latest 500 rows). Later runs fetch
only after the stored max exchange timestamp (also clamped to the accepted
window if stale). If an endpoint still returns HTTP 400 for a clamped window,
the sync retries that endpoint once with a shorter window and records the
retry in its status (`retried`, `initial_error`, `retry_start_ms`, `retry_days`).
REST/400 failures are isolated per endpoint, never block other endpoints or the
hourly API, preserve existing stored rows, and later syncs recover.

## Panel (Trading UI)

The Trading page exposes the compact **Flujo por hora** panel (column 5 picker,
`⚙ Tablas`, enabled by default), registered as `hourly_flow`. It requests
`GET /api/hourly-flow?hours=72` plus `/api/hourly-flow/health` every 10 s and
renders one row per UTC hour, **newest first**, with the open hour labelled
`LIVE` and a scroll area sized for about 24 rows.

Columns: **Hora UTC**; **Grandes** (`large_net` BTC, green/red); **Chicos**
(`small_net`); **Delta total** (`total_net`); **DOM** (2 % and 5 % imbalance
with a tiny bar/arrow, bid/ask BTC and imbalance in the hover title); and a
plain **Lectura** cell comparing the sign of `large_net` against the DOM
imbalance ("Grandes compran · DOM apoya" / "Grandes venden · DOM en contra").
Numbers use the app's European/latino format helpers. The service base URL
defaults to `http://127.0.0.1:8003` and can be overridden with
`VITE_HOURLY_FLOW_URL`.

Validity is never silent: `depth_status` other than `ok` greys the DOM cell and
shows a short reason tooltip; `partial` keeps usable bands, renders null bands
as `—`; `reseeding`/`stale`/`missing` show no numeric imbalance; a row with
`trades_complete: false` is marked `incompleto`; and a failed fetch or
`health.status !== "ok"` shows a small **Desconectado** badge while keeping the
last rows dimmed (the same disconnected treatment as the live WS panels).

### Modelo page (`/modelo`)

The Trading and Lab profiles expose a lazy-loaded `/modelo` page with four
URL-linked tabs (`?tab=decisiones`, `?tab=operacion`, `?tab=resultados`; default
En vivo). It reads only `/api/hourly-flow/model-score`,
`/model-history?hours=168`, `/model-trades` and `/model-results` every 60 s
while the page is visible, keeps the last good payload per endpoint with a
stale mark on errors and marks recalculated hours. `/model-results` is a
separate static report block from the live simulated metrics computed in the
browser from closed `/model-trades`; with fewer than 10 closed trades no ratio
is shown (`muestra insuficiente`). All copy is informational (`Informativo · no
opera`), positions are `simulado`, Paper and Real stay disabled, and estimates
carry `estimación, no promesa`. Details are documented in
`docs/BTC_MULTI_SIGNAL.md`.

The Results tab defaults to **2024–26 con DOM** and offers a per-period
selector for **2021–23 sin DOM** and **2018–19** (research calculation; only
metrics exist, no curve or trade list). The selector drives the equity/drawdown
chart, monthly table and complete trade list; periods are never joined into one
curve. The chart plots equity in percent with its own drawdown panel below,
shades the longest stagnation and labels its days; dates omit `00:00 UTC`. The
equity note takes each period's cost from its data/source (for Nautilus:
`comisión 0,055 % por lado y funding incluidos`) rather than a shared constant. The
warning box uses the whole 2024–26 period (221 Nautilus trades): total, ten best
trades and all the others. File paths and the duplicated `stats.json` summary
live in a closed **Detalle técnico** section; visible copy shows only the
friendly source (`Fuente: Nautilus, DD/MM/YYYY`). **Todas las métricas** lists
common statistics in Spanish with a one-line explanation each, including
Sortino, total/compounded return, best/worst trade, average/median duration,
longs/shorts with their profit factor, commissions, funding paid and positive
months. The response stays under the 8 MB endpoint limit (about 1.0 MB with
both trade lists).

### Live model score strip (T3)

Above the table the panel shows a compact read-only strip from
`GET /api/hourly-flow/model-score`, fetched in the same 10 s poll as the hours
and health (one render per poll):

- **Modelo**: score 0–100 (European decimal format) on a thin horizontal gauge
  with marks at 10, 50 and 90, coloured by label (`compra fuerte` green
  `#22c55e`, `venta fuerte` red `#ef4444`, `neutral` grey `#94a3b8`), plus the
  label in words.
- **Postura**: from `target_exposure` — `Largo 6 %`, `Corto 12 %` or
  `Sin posición` when the absolute exposure is below 0.5 % — plus
  `próxima decisión HH:MM UTC` from `next_decision_ts`.
- **Qué empuja**: up to two strongest `contributions_ridge` groups with sign,
  translated to plain Spanish (`order_flow` flujo, `order_book` DOM,
  `positioning` posicionamiento, `price_volatility` precio, `levels` niveles),
  e.g. `▲ posicionamiento · ▼ DOM`.
- Always visible small text `Informativo · no opera` (plain text, never a
  button).

When the endpoint reports `not_available`, `stale`, `missing` or `error` the
strip is greyed with `Sin puntaje` and a plain-Spanish reason (mapped from
`data_quality.not_available_reasons` when present), and the table keeps
working. An older service without the endpoint (`404`) hides the strip. The
strip wraps (`flex-wrap`, `min-width: 0`, `max-width: 100%`) so it does not
overflow the column at 755 px or 520 px widths.

Panel limits: DOM depth is the recorded book average and can lag up to about
5 minutes behind the current hour (`depth_as_of` flush cadence); it is context
only, never a standalone trading signal or model score. The model score is
informational only and never places orders or gives advice.

## Limits

- Context only; not evidence of edge, not a signal, not promotion/paper/real
  evidence, and never consumed by bots or the Signal Engine.
- `price_close` is null for footprint-only compact history (no trade price in
  the compact `.fp/.sz` files unless a 1m kline file is present).
- Depth band nulls are intentional when <70% of the hour is valid; a zero or
  low number is never substituted.
- The developing hour's depth is as fresh as the recorder flush (`depth_as_of`);
  the recorder flush cadence is several minutes and is not a live tick feed.
- `cryptohftdata` provider output is validation/historical only and uncertified;
  it is never mixed with live recordings.
- Fresh start without prior state only scans the `--rebuild-hours` closed window
  (plus the current hour); older historical hours must be backfilled explicitly
  by increasing that window or calling the library per day. The first 24 h
  history takes several minutes in the background (newest hour first); health
  `rebuild.pending` / `current_build_ts` / `last_built_ts` show progress while
  the live hour and API continue responding.
