# MAREA: model paper bot

MAREA runs the frozen `btc_multi_signal v1` decisions on two simulated accounts.
It is paper only: it reads no API key, can only build the Nautilus sandbox
execution client, and never sends a real or testnet order. Bot id (used in files
and endpoints): `btc_multi_signal_v1`. It does not start with Windows.

| | Account A | Account B |
|---|---|---|
| Capital / leverage | 10,000 USDT / 1x | 500 USDT / 2x |
| Day loss that pauses | 8% | 16% |
| Below peak: warns / pauses / ends | 10 / 15 / 20% | 20 / 30 / 40% |
| Minimum-order floor | no | yes |

Target size is exposure x leverage x equity / price, rounded to the nearest
0.001 BTC (halves up, as in the research). Orders that open or increase need 50
USDT; reductions have no minimum. A target that rounds to zero or is below the
minimum is recorded as skipped, with the target, rounded size and reason.

**Minimum-order floor (account B, `minimum_order_floor`).** When the target is
not zero and its rounded size is worth less than 50 USDT, the size becomes the
smallest multiple of 0.001 BTC worth at least 50 USDT at the sizing price, on the
model's side: **account B then takes more than the model asks when it asks
little** (at 49,350 that is 0.002 BTC, about 99 USDT). It applies to the target,
so also when reducing and after a flip; a zero target closes. It is never taken
beyond equity x leverage. An increase that is itself below 50 USDT is still
skipped. While the model's target does not change nothing is re-sized, also when
the price crosses 50,000. The shadow account and the model line use the same
floor. Each use is logged (`minimum_floor` in `orders.jsonl`) and counted once
per target (`minimum_floor_used`).

A saved state whose capital or leverage differs from the configuration is never
reinterpreted: that account trades nothing, shows `config_mismatch` and waits for
`reset-account`.

## Commands

Run from the repository root.

```bat
scripts\start_model_paper.cmd
scripts\stop_model_paper.cmd
.venv-nautilus\Scripts\python.exe scripts\model_paper_supervisor.py status
.venv-nautilus\Scripts\python.exe scripts\model_paper_supervisor.py pause   --account A
.venv-nautilus\Scripts\python.exe scripts\model_paper_supervisor.py resume  --account A
.venv-nautilus\Scripts\python.exe scripts\model_paper_supervisor.py flatten --account all
```

- **start** launches a detached supervisor with one process per account and
  reports success only after both accounts send a heartbeat (up to 60 seconds;
  otherwise it exits 1 and says why). A crashed
  account is restarted after 5, 15, 45, 120, then 300 seconds. So is a hung one:
  no heartbeat for 120 seconds (180 from launch if it never sends one). It is
  killed and confirmed gone before the new one starts; the reason
  (`hung_no_heartbeat_…s`) is in `supervisor.log` and in `status`. A paused or
  ended account keeps its heartbeat and is left alone.
- A process is only ever killed when its lock is held and its pid, start time and
  command line all match the worker's record. Otherwise nothing is killed: a
  stale record is removed, and an unprovable lock holder is reported (`blocked`).
  A worker left by a dead supervisor is verified, stopped and replaced.
- **stop** cancels the resting order and keeps the simulated position. It does not
  clear a pause or an ended test. If a worker
  cannot be verified it is left running and `stop` says so and exits 1.
- **pause** cancels the resting order and keeps the position. **resume** lets the
  bot act again at the next decision. After a loss pause, resume accepts only the
  breach that paused it (a day loss for that UTC day, a drawdown until it
  recovers); any other limit still pauses.
- The **end limit always applies**, also after a resume and to a paused account
  (including a position mismatch): the position is closed and the test is over.
- **reset-account --account B --confirm** starts one account's test again. It
  pauses and closes the account, stops only its worker, renames its folder to
  `<B>_archive_<UTC time>` beside it (nothing is deleted) and waits for the
  running supervisor to start it clean with the current code and configuration.
  The other account is not touched. If it cannot close the position or stop the
  worker, it moves nothing and says so. Without a supervisor, run start after it.
  A supervisor started before this command existed is enough: it starts workers
  from the files on disk.
- **flatten** closes the position. A running account reopens it at the next
  decision; pause first to stay flat. Repeating it during a close does nothing.

## Watchdog (separate process, S14)

A separate watchdog can start MAREA again if its supervisor and workers die on
their own. It only calls the normal `start` path with the same `--state-root`,
so account states continue unchanged. It does not trade, does not edit state,
does not start with Windows and is not started by MAREA.

```bat
scripts\start_marea_watchdog.cmd
scripts\stop_marea_watchdog.cmd
.venv-nautilus\Scripts\python.exe scripts\keep_marea_alive.py status
```

- **How it works:** one process (single-instance lock `_supervisor\watchdog.lock`)
  checks every ~20 seconds whether the supervisor lock and pid identity are
  really alive (alive, dead, or unknown/`cannot verify`). If it is dead on two
  checks in a row, it starts MAREA through `model_paper_supervisor.py start`;
  normal startup takes a few seconds, so it is back within about a minute plus
  startup. Alive or unknown is never treated as a fall. While a `start`, `stop`
  or `reset-account` is in progress it does nothing. A worker left without a
  supervisor is handled by the supervisor's existing orphan verification (it is
  replaced, or reported `blocked` and retried later); the watchdog never kills
  or terminates any process. Checks and backoff use a monotonic clock; wall
  time is used only in records. Stopping the watchdog writes
  `_supervisor\watchdog.stop.request`, which it polls at least once a second
  (also during a revival wait and backoff) and exits by itself; success means
  its lock is free. If it does not exit in time, `stop` returns non-zero and
  kills nothing. A leftover request is cleared by the next `start`.
- **Legacy launch options:** when `last_start.json` is missing while an older
  supervisor is alive, the watchdog captures `dry_run`, `--decision-source`,
  `--config`, synthetic options, poll interval and log level from that verified
  process's own arguments and saves them to `last_start.json` before any revival.
  If options cannot be established, a saved supervisor state `dry_run: true` is
  kept (never turned off by default); unknown options use defaults only when
  nothing contradicts them, and the fall outcome records the source and that
  options were incomplete.
- **Deliberate stop wins:** `model_paper_supervisor.py stop` (and
  `scripts\stop_model_paper.cmd`) writes the durable marker
  `_supervisor\stop.intent` before waiting for the operation lock, so a failed
  or timed-out stop keeps the intent. While it exists the watchdog does nothing,
  also across a watchdog restart. A successful `start` clears it only if no
  newer stop marker arrived while that start was in progress. The watchdog
  rechecks the marker immediately before launching and right after; a stop that
  arrives meanwhile leaves MAREA stopped. A state root that was never started is
  left alone.
- **Paused or ended accounts** stay paused or ended after a revival.
- **Repeated failures** wait 20 s, 1 min, 2 min, 5 min, then at most 10 min
  between attempts; the backoff is advanced before a start attempt or log write,
  so a log failure cannot skip it, and resets after 5 stable minutes. It never
  gives up and never loops fast. A log that cannot be opened or written does not
  stop monitoring (the diagnostic log falls back to no file handler; fall-log
  write errors are ignored).
- **Fall log:** a confirmed fall is appended to `_supervisor\falls.jsonl`
  before any revival attempt, and its outcome is appended as a later line with
  the same `fall_id` (falls are counted by id), so a stop during backoff cannot
  lose it. Lines include time detected, last heartbeat, supervisor and worker
  pids, which were gone, launch-option source, result and revival time, plus
  processes created in the 3 minutes before the last heartbeat: pid, parent pid,
  name, creation time and only the interpreter's real script argument basename
  (`python`/`node`/`powershell -File`/`cmd`/shell first script), never arbitrary
  arguments; `-c`, `-m` (module name only), `-Command` and `-EncodedCommand`
  never record argument text. Full command lines and environment are never
  recorded. `model_paper_supervisor.py status` uses real worker process state
  even while the supervisor is alive, says `cannot verify` (not dead) for an
  unknown held lock, says clearly when the supervisor is dead, uses real worker
  state, and shows whether the watchdog is running and the number of falls.
- **Limits:** it does not survive a reboot; it is not a Windows service or
  scheduled task. If the same thing kills the watchdog too, nothing revives
  MAREA. It only revives a state root that has been started at least once.

## Closing (loss limits and flatten)

The account shows `closing` until the position is really zero; only then is it
`paused`, `ended` or back to `running`. The resting order is cancelled first, and
a fill that beats the cancel is included. Each later trade fills at most its own
size, at its price worsened by 1.5 bps (the research's taker slippage), taker fee
0.05%. Only trades whose exchange time is after the close request count, both for
a flatten and for a loss limit (the trade that crossed the limit does not). If
something is still open 10 seconds after the first such trade, the rest fills at
the last trade price worsened by 5 bps, whatever its size, and only while the
market is fresh. A close never uses a resting limit, and never fills without data:
until the first such trade, with data not fresh, or none since a restart, it waits
and reports `closing.waiting` = `waiting_for_data`. Decisions and restarts do not interrupt it, and resume is
refused until it ends.

Dry run (scratch folder, live public data, made-up decisions):

```bat
scripts\start_model_paper.cmd --dry-run --synthetic-decisions --synthetic-stage-seconds 45 --state-root <scratch folder>
scripts\stop_model_paper.cmd --state-root <scratch folder>
```

Pass the same `--state-root` to `status`. Dry runs refuse the production folder.

## When market data counts as current

One module (`model_bot/freshness.py`) decides this for every order and fill.

- **Fresh** means the newest trade arrived at most 60,000 ms ago **and** its
  exchange time is at most 60,000 ms old. A trade older than the last accepted
  one is ignored. A quote is used only if at most 10 seconds old by exchange time.
- **Each exchange trade counts once**, also if it is delivered again after a
  reconnection. It is identified by the exchange trade id; without one, by time,
  price, size and side, so two truly equal trades in the same millisecond count
  as one (a fill is missed rather than invented).
- **Clocks**: the bot runs on the wall time at its start plus monotonic time, so
  a change of the computer clock while it runs changes nothing (the heartbeat
  alone uses wall time). If the computer clock is more than 5 seconds wrong at
  start, data is unsafe (`clock_difference`) until three trades agree over at
  least 10 seconds; then exchange time is used and everything continues. After
  that, data arriving more than 5 seconds late is unsafe.
- **Without fresh data** nothing opens or increases. A resting increase is
  cancelled as soon as this is noticed. If an outage ended before it was noticed
  (more than 60,000 ms between two trades), the order counts as cancelled before
  the returning trade, so that trade cannot fill it.
- **Without a valid decision** nothing opens or increases. Every read of the
  scorer's files is checked the same way, also for a decision already taken:
  status `applied`, well formed, published in time, equal in `score.json` and
  `history.jsonl`, the same target as when it was taken, and no older than the one
  in force. A resting increase is withdrawn, the page shows the reason, and the
  change is posted again when the decision reads as valid. Between the decision
  hour and its publication the previous decision stays in force and its order
  keeps resting; after 5 hours without a new one it is withdrawn.
- **Loss limits, the end of the test and the day change** act only on a fresh
  price. The day is the exchange's UTC day and never goes backwards.
- A resting **reduction** may stay; it fills only at a price the returning trade
  is already through (never better than that trade).
- When data returns, the change is posted again at the current price.
- After a **restart** nothing is posted until the first fresh trade. The only
  exception is internal: the position already held is re-created in the
  simulated engine at its recorded price; it is not an order and changes no money.

## Behaviour

- **Decisions** come from `results\multi_signal\live` (read-only). Each is used
  once, only if `applied`, first published within 60 minutes of its decision time
  and equal in `score.json` and `history.jsonl`. On start, the latest decision is
  still taken if it was published no more than 60 minutes earlier and was never
  used (counted as `decisions_late`). Older ones are missed and the account waits
  for the next decision.
- **Orders** are post-only limits at the last price, moved to the passive side if
  they would cross (bid and ask older than 10 seconds are ignored). They wait until the next decision; the unfilled part is
  cancelled and merged into the new target.
- **Fills** need a trade executed after the order was posted that goes at least
  0.5 bps through the price. A touch never fills. Only that trade's volume fills,
  at the limit price, so partial fills are normal. Maker fee 0.02%, taker 0.05%.
- **Data safety**: with a missing or stale decision, or market data that is not
  fresh (above), nothing opens or increases; reductions are allowed. Order events
  are judged against the current time, not the time of the last trade. A blocked change is
  logged and counted once, not on every trade.
- **Retries**: an order blocked by missing trades or rejected is tried again when
  trades return (a rejection after 5 seconds). One cancelled for a missing or
  stale decision returns at the next decision, even with the same target. So
  does the position after a resume.
- **Logs**: a failed write is retried after 0.1, 0.2, 0.4 and 0.8 seconds without
  blocking the process. A resting order whose intent is not on disk yet is held
  back (closes are sent; their intent is in `state.json`). After 1.5 seconds the
  account pauses (`log_write_failed`) and keeps the unwritten lines in
  `state.json`. Orders, fills, events, decisions and limits are all kept; only
  the minute equity samples are thinned. Every line has an `id` (account-sequence), fixed before it is first
  written: after a crash a line is never written twice, readers ignore a repeated
  id, and a half line left by a power cut is removed at start. It resumes by itself once they are written and the position equals
  the fill records, with no engine mismatch. A manual pause or a position mismatch
  replaces that reason and is never lifted this way.
- **Funding** is charged at 00:00, 08:00 and 16:00 UTC from Binance's public rate,
  on the position held at that moment (rebuilt from the fill records), at
  Binance's mark price. Requests run in the background and back off on failure.
- **Position mismatch** between the engine and the records pauses the account and
  keeps the position.
- **Shadow account**: the same decisions filled at once as a taker, for comparison.

## Success after one month

An account's test begins at its first ever start, saved once. A decision
published before that and not taken is neither received nor missed (logged as
`before_first_start`), and is left out of the counts and the model line. One
published at most 60 minutes before is still taken late and counts. Decisions
missed during later stops count.

`paper-status` reports `s10` per account: `decisions_ok` (every published
decision since the first used one was used, with the same target), `fills_ok`
(at least 95% of resting orders filled, counting filled against filled plus
unfilled at the next decision), `difference_ok` (account A: result within 0.5% of
capital of the model line), `decisions_source_late`, `verdict` and `reasons`.
A change left unfilled counts once, however many decisions it stays open. The
verdict is `not_yet` until 25 decisions, 10 filled orders and 48 hours holding a
position; then `pass` only if all checks pass. Account B's difference is shown
but not judged. A decision the scorer published more than 60 minutes after its
decision time is counted in `decisions_source_late` and does not fail
`decisions_ok`.

The verdict is `fail` without waiting for that evidence when, after 25 decisions,
at least 5 orders were posted and fewer than half of the changes filled, or when
orders have been posted for 72 hours without any fill.

| Reason | Meaning |
|---|---|
| `decisions_not_matching:N` | decisions missed or used with another target |
| `decisions_source_late:N` | published too late by the scorer; not held against the bot |
| `decisions:N/25`, `filled_orders:N/10`, `hours_with_position:N/48` | evidence still missing |
| `orders_filled:F/E` | fewer than 95% filled |
| `fill_rate_below_half:F/E` | fails: fewer than half filled |
| `no_fill_for_72h` | fails: posted orders, no fill |
| `difference_pct:X`, `difference_unavailable` | account A difference |
| `difference_judged_on_account_A` | shown on account B |
| `records_unreadable` | the records could not be read |

Account reasons: `pause_reason` `log_write_failed`; `closing.waiting`
`waiting_for_data`.

New reason codes for the page:

| Where | Code | Meaning |
|---|---|---|
| `data_safety.decision_reason` | `status_not_applied`, `history_missing`, `history_inconsistent`, `target_changed`, `older_decision`, `recalculated_record`, `invalid_target`, `missing_score`, `invalid_json`, `no_new_decision` and similar | why the decision cannot be acted on |
| `data_safety.decision_reason` | `waiting_first_decision` | waiting for the first decision: the one out before the first start was not taken |
| `data_safety.decision_reason` | `new_decision_waiting` | a newer decision is published and waits for the first trade or a settled clock |
| `data_safety.market_data_reason` | `clock_difference` | computer and exchange clocks differ by more than 5 s, or the feed is that late |
| `orders.jsonl`, `canceled` / `cancel_request` `reason` | `market_data_stale` | resting order cancelled because data stopped being fresh |
| `orders.jsonl`, event `withdrawn`, `reason` | `restart` | resting order dropped at restart, posted again after a fresh trade |

## Files

`D:\RTB-Flow\results\multi_signal\paper\btc_multi_signal_v1\<A|B>\` holds
`state.json`, the append-only `events`, `decisions`, `orders`, `fills`, `equity`
and `limits` `.jsonl` files, `worker.log` and `worker.err`. Supervisor state and
log are in `_supervisor\`. Do not edit these while the bot runs.

The hourly-flow service (port 8003) serves them read-only at
`/api/hourly-flow/paper-status` and `/api/hourly-flow/paper-trades?account=A|B`.

## Limits of the simulation

Known and accepted:

- The exact last trade replayed right after a restart can cause a repost at that
  price.
- A decision that was already near the 60 minute limit can be counted as missed
  if the computer clock is wrong at start.
- A trade that arrives up to 60,000 ms late but happened after the order was
  posted may fill it.
- A kill during a replay of queued log lines longer than 64 KB can leave
  repeated physical rows; readers ignore them by `id`.
- A torn line longer than 64 KB is not repaired.
- The test that scans the source for direct use of market data is a guard
  against mistakes, not against intent.
- A feed that is already late when the bot starts cannot be told from a wrong
  computer clock: after three agreeing trades over 10 seconds it is taken as
  current.

Other limits:

- No order-book queue: a real order can wait behind others at the same price.
- Trades that happen while the bot is off do not fill its resting order.
- A close fills each trade's size at one price per trade; it does not model the
  book's depth beyond the slippage above.
