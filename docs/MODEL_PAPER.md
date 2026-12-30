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

A separate watchdog starts MAREA again if its supervisor and workers die on
their own. It only starts; it never stops or terminates any process, never
trades, does not edit account state, does not start with Windows and is not
started by MAREA.

```bat
scripts\start_marea_watchdog.cmd
scripts\stop_marea_watchdog.cmd
.venv-nautilus\Scripts\python.exe scripts\keep_marea_alive.py status
.venv-nautilus\Scripts\python.exe scripts\keep_marea_alive.py adopt-defaults
```

- **Owner intent (last order wins):** `_supervisor\intent.json` is the single
  atomic owner record: `start` writes `{want: run, id, ts_ms, options}` in one
  write; a `stop` record needs no options. The record is the only source of
  launch options (there is no `last_start.json`); a revival uses the options
  from the same record it reads with the order, never process command lines or
  a second file. Reading it has four certain results: `run`, `stop`, `missing`,
  `unreadable` (share-denied, corrupt or invalid); a `run` without valid
  options is also never started. Only `start` writes `run` and only `stop`
  writes `stop`, each as its first action before waiting for any lock. If the
  one write fails, the previous record stays whole, `start` fails clearly and
  launches nothing. If `stop` cannot record the intent, it retries briefly,
  still sends the legacy stop request so MAREA stops, and returns non-zero
  saying the order was not recorded and the watchdog could start it again.
  `stop` only reports "superseded by a newer start" for a certain `run` with a
  different id; an unreadable intent keeps it waiting and truthful at timeout.
  The supervisor obeys the intent before launching workers and on every loop;
  missing or unreadable keeps an already running supervisor unchanged, while
  the watchdog and a revival launch workers only on a certain `run` with valid
  options. The watchdog logs once when the order is missing, and once per
  change for unreadable or run without valid options. A waiting `start`
  overtaken by a newer stop says "cancelled by a newer stop", not `partial`.
  Once shutdown has begun the supervisor always finishes it and exits; a later
  `start` waits for the lock and launches a fresh supervisor. A blocked account
  or an orphan heartbeat makes a start `partial` (non-zero, never `revived`),
  ignoring any `supervisor_state` snapshot not written by the current
  supervisor; a start succeeds only when both workers are owned by the current
  supervisor with heartbeats newer than their start.
- **How the watchdog decides:** one process (single-instance lock
  `_supervisor\watchdog.lock`) loops about every 20 seconds on a monotonic
  clock. It does nothing when the intent is `stop` or `missing`, or the state
  root was never started. Otherwise it tests only the supervisor lock: held
  means alive whoever holds it; free on two consecutive checks is a fall; a
  probe error is unknown (no action, logged once per change). It holds the
  operation lock without waiting while probing, so it never collides with a
  start, stop or reset. The supervisor retries acquiring its lock briefly before
  giving up, so a transient probe cannot reject a real start, while two
  supervisors remain impossible. No pid, identity or command-line checks decide
  liveness. A worker left without a supervisor is handled by the supervisor's
  existing orphan verification (replaced, or reported `blocked` and retried
  later). A transient access-denied/read error on a worker keeps its pid record,
  reports `blocked` and retries on the normal schedule; the record is removed
  only when the process is certainly gone or certainly another one.
- **Launch options:** the one `intent.json` run record carries the exact
  launch options; `start` and a revival use only those options. The file is
  never separate from the order, so a refused or failed start leaves the
  previous record whole. If the order is missing (MAREA started by an older
  version) or is a run without valid options, the watchdog does not revive,
  says so in its log and in both `status` commands, and suggests `start` or
  `adopt-defaults`. If the running MAREA was started with plain defaults, the
  owner runs `keep_marea_alive.py adopt-defaults`: it writes `run` plus the
  plain default options in that one record only while the order is missing,
  MAREA's lock is held and the saved supervisor state does not say `dry_run`.
- **Backoff:** repeated failed attempts wait 20 s, 1, 2, 5, then at most 10
  minutes; the next attempt is set before trying (a start or log failure
  cannot skip it) and resets after 5 stable minutes. Paused or ended accounts
  keep their status after a revival.
- **Watchdog stop:** `stop` writes `_supervisor\watchdog.stop.request` and
  polls at least once a second; the watchdog polls it too, including during a
  revival wait (the wait is abandoned; a supervisor already launched keeps
  running). Success is the watchdog lock being free; otherwise it exits
  non-zero and kills nothing. A leftover request is cleared by the next
  `start` and never stops a later watchdog.
- **Logs:** the detached watchdog has stdin/stdout/stderr on the null device
  and inherits no handles. It writes `_supervisor\watchdog.log` by
  open-append-close per message and ignores any logging failure. `watchdog.log`
  and `_supervisor\falls.jsonl` each rotate to one `.1` file at 1 MB; if
  rotation fails (for example the backup is locked) the message is dropped
  instead of growing past 2 MB. A confirmed fall is written once with its time,
  last heartbeat, supervisor and worker pids, what was gone, and processes
  created in the 3 minutes before the last heartbeat (pid, parent pid, image
  name and creation time only; no script field or arguments). Each later
  attempt is a short outcome line with the same `fall_id`; falls are counted by
  id across the active log and `.1`.
- **Truthful status:** both status commands report the supervisor by its lock
  (`alive`, `dead`, or `cannot verify`), workers by their real process state
  (including `blocked` when a worker cannot be read, tolerating malformed files
  without a traceback), the intent (including `missing`/`unreadable`), the
  order state (order missing, or run without valid launch options, with the
  advice to run `start` or `adopt-defaults`), whether the watchdog is running
  and the fall count. A live supervisor with a dead worker shows that worker as
  `dead`. Healthy worker lines keep their existing format.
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
