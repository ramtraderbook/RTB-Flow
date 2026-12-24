# BTC Combo Live Logger (S9 / T2)

Research-only **virtual** live logging of the four-signal BTC combination
from [`odd/tasks/btc-combo.md`](../odd/tasks/btc-combo.md) (S1–S3, S7–S9).
It never sends orders, never uses API keys, never reads `.env` or credentials,
never imports trading/supervisor/Data/Lab modules, and is not approval or
promotion evidence. It writes only inside `--state-dir` (default
`D:/RTB-Flow/results/combo_live`).

## Commands

All commands run with `D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B`
(or `pythonw.exe` for the scheduled task):

```bash
python -B scripts/research/combo_live_logger.py init
python -B scripts/research/combo_live_logger.py run --low-priority
python -B scripts/research/combo_live_logger.py status
python -B scripts/research/combo_live_logger.py health
python -B scripts/research/combo_live_logger.py verify
python -B scripts/research/combo_live_logger.py evaluate [--descriptive]
python -B scripts/research/combo_live_logger.py parity --from YYYY-MM-DD --to YYYY-MM-DD
```

- `init` builds a compact local history (~200 days) from the existing research
  parquet/JSON files, then tops it up from public REST. The two Binance ratio
  endpoints only serve roughly 30 days; any unrecoverable ratio gap is
  reported in `init` output, saved in `history.json`, and shown by `status`
  (never filled by guessing). `init` refuses only a state that was
  successfully initialized (readable `history.json` with `initialized_at_ms`);
  error records from a failed `init` or a `run` before initialization do not
  block a later `init` retry. If existing 1m files are older than 5 days,
  `init` pages/fills the missing completed days from REST or reports the hole
  in `history.json` (`gaps.klines`)/`status`. Corrupt-history recovery preserves
  records, and the next `run` backfills missed decision slots since the last
  recorded decision.
- `run` is a short one-shot command (no daemon): it performs the Binance
  server-time check (refuses if local clock differs by > 30 s), tops up
  public data, evaluates the current 4h slot `T` plus any missed slots as late
  backfill, appends records, and processes pending entries/exits. Repeating
  `run` for the same `T` is idempotent (no duplicate decisions/entries/exits).
- `status` is read-only and prints last run, open virtual positions, counts,
  missed decisions, per-source data freshness, ratio/spot/coinbase/klines
  gaps, skipped off-grid funding rows, hash-chain state, unreadable-history
  errors, and days/trades left for S8.
- `status` is read-only and prints last run, open virtual positions, counts,
  missed decisions, per-component last valid decision, per-source data
  freshness, reported gaps, skipped off-grid funding rows, hash-chain state,
  unreadable-history errors, and days/trades left for S8.
- `health` is read-only and is **not scheduled** (the parent decides on
  alerting); exit `0` only when the last on-time decision is younger than
  9 hours, `history.json` is readable, the hash chain/tail is valid, and no
  component is invalid for a source reason in all of its on-time decisions of
  the last 24 h (C1: its last 2). Otherwise exit `3` with one line
  `health: FAIL <reason>` naming the component. Each `run` writes
  `heartbeat.json` atomically inside the state dir with `last_run_ms`,
  `last_run`, `last_on_time_T_abs`, `last_on_time_T`, `exit_code`, and
  `reason` (also on failure when the state is reachable).
- `verify` checks the append-only SHA-256 chain and reports tampering or a
  torn last line (never silently repairs).
- `evaluate` refuses before S8's thresholds (>= 180 calendar days and >= 120
  completed contributing component trades). `--descriptive` prints interim
  numbers explicitly labelled not usable for decisions. It also prints netted
  cost next to `cost_with_full_round_trips` (13 bps on every component trade).
- `parity --from --to` evaluates historical `T` with the live code path fed by
  stored files truncated to what was known at `T` and compares feature,
  thresholds, side and admission against the unmodified `combo_study` batch
  signal path. It now also seeds a truncated state at an earlier date and
  drives the live top-up path through a stored-data fake transport in 4-hour
  runs (exercising daily-bar completion and ratio paging), then prints only
  the combined matches/mismatches counts (no performance).

## Public inputs and signal reuse

Public REST only, generic User-Agent (`RTB-Flow-combo-live/1.0`):
Binance USDT-M `/fapi/v1/time`, `/fapi/v1/klines`, `/fapi/v1/fundingRate`,
`/futures/data/topLongShortPositionRatio` and
`/futures/data/globalLongShortAccountRatio` (5m); Binance spot 1h klines; and
Coinbase BTC-USD 1h candles.

Signals are computed **only** by
`backend_nautilus/analysis/combo_study/signals.py:evaluate_component_signal`
with the same per-component admission, holds (C1 12h, C2–C4 24h), and UTC
slots (C1 00:00; C2 00/08/16; C3/C4 every 4h). No feature/threshold logic is
reimplemented. Implementation safeguards verified by tests:
- REST funding stamps are snapped to the 00/08/16 UTC grid with the study's
  60 s tolerance before the signal call; an off-grid stamp is skipped and
  reported (`funding_skipped_rows`) without invalidating C2 forever. C2 is
  invalid only when a needed settlement is actually missing.
- Duplicate timestamps are deduplicated before building inputs so duplicates
  cannot satisfy the 80% sample floor.
- C1 requires consecutive complete UTC daily bars ending at `T` (decision bar
  plus 20 prior days); daily bars are built from accumulated/incremental
  1-minute data (completed UTC days only, with explicit day fill), including
  after multi-day outages via paging.
- Ratio endpoints are paged in windows of at most 500 five-minute bars; a
  - A ratio bar that never arrives is refetched in merged pending ranges and
  stopped after a bounded number of runs (`pending_ratio_max_runs`, default
  5); only data the exchange no longer serves is reported as a ratios gap.
- Spot/Coinbase hourly outages longer than 40 days are paged back as far as
  needed (300-hour/1000-hour windows) instead of being capped at 40 days;
  kline gaps of any length are paged to fill completed days and 00:00 marks.
  Incomplete daily bars or missing marks inside the needed window are
  refetched on later runs; `evaluate` reports an unfillable missing 00:00 mark
  clearly instead of crashing.
- Each run has a request cap: **60 requests** for a normal run and a documented
  larger **600** for outage/initialization recovery. Sources get individual
  time shares of the run deadline and klines are fetched first, so one hanging
  provider cannot consume the whole deadline and fail the run.
- If the T-1h Coinbase or spot candle is not published yet, C4 retries until
  the deadline and then records invalid with `latest_hour_unpublished`. The
  last 5m ratio row is retried within the study staleness rule. Missing
  trailing-history points caused by source failure/late input are queued and
  the queue is rebuilt from scheduled slots missing in the trailing 180-day
  history on every run; points recompute when inputs arrive without changing
  recorded decisions. A point the study itself would mark missing is marked
  permanently missing and not retried forever (`permanent_missing`).
- Exits stay pending until funding settlements are known (`funding_known=true`
  only); the final exit record is appended when the rate arrives.
- Deadlines are `T+4 minutes` (shared by all sources and retries); retries
  and timeouts finish in time to append records before `T+5`. HTTP 418/429
  honors `Retry-After` by blocking that host for the rest of the run, never
  retrying within seconds; a `Retry-After` longer than the run is persisted in
  `history.json` so the next run also skips that host until it expires.
- `run` refuses (nonzero, heartbeat error, no log append) when `records.jsonl`
  is shorter than `history.json`'s stored `last_record_seq` or the hash at that
  sequence differs; a log longer than the stored sequence is healthy.

Failures are fail-closed: a partial data failure invalidates only the
affected component with an explicit reason (`input_unavailable:<source>`,
`input_invalid:<source>`, `latest_hour_unpublished`, or
`rate_limited:<source>`); unexpected schema or out-of-range values are never
guessed; clock skew, torn chain, lock conflict/all-source failure return
non-zero and append an `error` record when the chain is intact. `init` fails
if any source needed by a component is unavailable.

## Records and state

`<state-dir>` contains:
- `records.jsonl`: append-only JSONL, each line has canonical SHA-256 `hash`,
  `prev_hash`, and `seq`, written with `fsync`. Appends use a tail-cached
  writer under the lock (one chain verification per run, not per record).
  Record types:
  - `decision`: one per component and `T` with `T_abs`, `decision_time`,
    `recorded_at_ms`, `git_sha`, `signal_code_hash`, `feature`,
    `thresholds`, `side`, `valid`, `validity_reason`, `admitted`,
    `admission_status`, `blocked_reason`, `input_timestamps_used`, `late`.
    Off-slot components are recorded with `validity_reason=not_decision_slot`.
  - `entry`: exact 1m open at `T+5min` fetched on a later run from klines.
  - `exit`: exact 1m open at `entry+hold`, gross bps, and all funding
    settlements with `entry < ts <= exit`; exits stay pending until
    `funding_known=true`.
  - `error`: run failure with `error_type` and `message`.
- `history.json`: compact local history (feature histories, recent raw
  inputs, daily bars/00:00 marks, funding, recent 1m opens, freshness
  watermarks, reported gaps, `last_record_seq`, `last_record_hash`, pending
  ratio rows + attempt counts, pending trailing-history recomputes,
  permanently-missing study points, persisted rate-limit host blocks,
  skipped funding rows). `verify`/`health` use the stored tail sequence/hash
  to detect removed tail records even when the remaining chain is internally
  valid.
- `heartbeat.json`: atomic last-run heartbeat (exit code and reason).
- `.combo_live.lock`: OS single-instance lock.

On-time means the decision record is written before `T+5min`; anything later
is `late=true`. A missed `T` (no on-time record) is backfilled as `late=true`
for information only with `admitted=false` and data stamped `<= T`, and it
never updates the on-time admission state (admission state is rebuilt from
on-time records only).

Exposure and costs follow S2/S3: exposure is `(sum of component sides)/4`,
only closed on-time trades with scored outcome and fully known funding
contribute, simultaneous changes are netted, and cost is 6.5 bps per unit of
`|change in netted exposure|`. When a component's exit time equals its own
next same-side entry time, exposure does not change and no netted cost is
charged (S2 free rollover); the ledger also logs
`cost_with_full_round_trips` = 13 bps on every component trade next to the
netted cost (events, daily rows, and evaluation totals). Daily rows also
carry `standalone_cost_bps`, `rollover_saved_bps`, netting savings, and
time-weighted `exposure`/`abs_exposure`.

**S8 marking method (N1 decision, document only):** the live logger computes
daily net returns by splitting the day only where exposure actually changes
and marking at 00:00 UTC exact 1m opens. The historical `combo_study` marks
using its 4-hour boundary grid (re-basing exposure at 04/08/12/16/20:05 even
when exposure did not change), so daily gross/net can differ by a few bps
per day while decisions, trades, exposure changes, funding and both cost
figures are identical. This difference is accepted and documented.

## Installing the scheduled task (Windows, server local time UTC-5, no DST)

The task must run from a **dedicated detached (pinned) worktree at a fixed
SHA**, never from a moving dev checkout:

```powershell
Set-Location 'D:\RTB-Flow'
git worktree add --detach 'D:\RTB-Flow\.worktrees\combo-live' <FIXED_SHA>
```

It uses a **S4U principal** like the other RTB scheduled tasks on this host
(`LogonType S4U`, so it runs logged off without storing a password) and
`pythonw.exe` so there is no console window; the `git rev-parse` call inside
`run` also uses `CREATE_NO_WINDOW`. Server local time is UTC-5 without DST,
so one minute past 00/04/08/12/16/20 UTC equals local
`03:01, 07:01, 11:01, 15:01, 19:01, 23:01`. Settings below: hidden, start when
available, ignore new instances (no overlap), below-normal priority (Priority
7 plus `--low-priority`), limited run level, 10 minute execution cap.

First initialize the state once in the foreground (from the pinned worktree):

```powershell
& 'D:\RTB-Flow\.venv-nautilus\Scripts\python.exe' -B `
  'D:\RTB-Flow\.worktrees\combo-live\scripts\research\combo_live_logger.py' init
```

Exact install command (PowerShell; adjust worktree/venv/state paths if pinned
elsewhere):

```powershell
$a=New-ScheduledTaskAction -Execute 'D:\RTB-Flow\.venv-nautilus\Scripts\pythonw.exe' -Argument '-B "D:\RTB-Flow\.worktrees\combo-live\scripts\research\combo_live_logger.py" run --state-dir "D:\RTB-Flow\results\combo_live" --low-priority' -WorkingDirectory 'D:\RTB-Flow\.worktrees\combo-live'; $t=New-ScheduledTaskTrigger -Once -At '03:01' -RepetitionInterval (New-TimeSpan -Hours 4); $s=New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -MultipleInstances IgnoreNew -Priority 7 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10); $p=New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$env:USERNAME" -LogonType S4U -RunLevel Limited; Register-ScheduledTask -TaskName 'RTB-Flow-ComboLiveLogger' -Action $a -Trigger $t -Settings $s -Principal $p -Description 'BTC combo virtual live logger (research only; no orders)' -Force
```

### Pause / resume / remove

```powershell
Disable-ScheduledTask  -TaskName 'RTB-Flow-ComboLiveLogger' | Out-Null
Enable-ScheduledTask   -TaskName 'RTB-Flow-ComboLiveLogger' | Out-Null
Unregister-ScheduledTask -TaskName 'RTB-Flow-ComboLiveLogger' -Confirm:$false
```

Alternative `schtasks` remove/disable (same task name):
`schtasks /Change /TN "RTB-Flow-ComboLiveLogger" /DISABLE`,
`schtasks /Change /TN "RTB-Flow-ComboLiveLogger" /ENABLE`,
`schtasks /Delete /TN "RTB-Flow-ComboLiveLogger" /F`.

## Recovery (torn line or corrupt history)

Never let the logger silently repair state. First pause the task and keep a
backup copy of the entire state directory:

```powershell
Disable-ScheduledTask -TaskName 'RTB-Flow-ComboLiveLogger' | Out-Null
$state='D:\RTB-Flow\results\combo_live'
Copy-Item $state "$state.backup-$(Get-Date -Format yyyyMMddHHmmss)" -Recurse
```

- **Torn last line in `records.jsonl`:** inspect the tail
  (`Get-Content "$state\records.jsonl" -Tail 5`). The logger refuses to append
  and `verify` reports `torn last line`. After confirming the final line is
  only the incomplete fragment (no complete record), trim it to the last
  newline byte and verify; never edit complete lines:
  ```powershell
  $bytes=[IO.File]::ReadAllBytes("$state\records.jsonl")
  $lastNl=[Array]::LastIndexOf($bytes,[byte]10)
  if ($lastNl -ge 0 -and $lastNl -lt $bytes.Length-1) {
    [IO.File]::WriteAllBytes("$state\records.jsonl", $bytes[0..$lastNl])
  }
  & 'D:\RTB-Flow\.venv-nautilus\Scripts\python.exe' -B 'D:\RTB-Flow\.worktrees\combo-live\scripts\research\combo_live_logger.py' verify
  ```
  If complete records are damaged or the chain fails, restore the backup or
  quarantine the whole state directory and start a fresh `init` (evidence kept
  outside the live state).
- **Corrupt/unreadable `history.json`:** records are still intact. Move the
  bad history aside (only a successfully initialized state blocks `init`),
  rebuild compact history from stored files/REST, then verify and resume. The
  rebuild preserves records and the next `run` backfills missed decision slots
  since the last recorded decision (late, information-only):
  ```powershell
  Move-Item "$state\history.json" "$state\history.json.corrupt-$(Get-Date -Format yyyyMMddHHmmss)"
  & 'D:\RTB-Flow\.venv-nautilus\Scripts\python.exe' -B 'D:\RTB-Flow\.worktrees\combo-live\scripts\research\combo_live_logger.py' init
  & 'D:\RTB-Flow\.venv-nautilus\Scripts\python.exe' -B 'D:\RTB-Flow\.worktrees\combo-live\scripts\research\combo_live_logger.py' run
  & 'D:\RTB-Flow\.venv-nautilus\Scripts\python.exe' -B 'D:\RTB-Flow\.worktrees\combo-live\scripts\research\combo_live_logger.py' verify
  Enable-ScheduledTask -TaskName 'RTB-Flow-ComboLiveLogger' | Out-Null
  ```
  A failed `init` or `run` before initialization never counts as an existing
  initialized state, so `init` can be retried after fixing the source issue.

## Tests

Synthetic-only, no network: `backend_nautilus/tests/analysis/test_combo_live.py`
covers fake HTTP/clock/temp state, on-time/late/missed, admission from
on-time records only, T+5 entry and 12h/24h exits, funding boundaries,
netting/free rollovers, hash-chain tamper and torn line, lock, retry/deadline,
partial failure isolation, clock skew, schema drift, idempotence, evaluate
refusal/descriptive labels, no `.env`/secret reads, no writes outside the
state dir, and synthetic parity against `combo_study`.

Verifier regressions live in
`backend_nautilus/tests/analysis/test_combo_live_regressions.py` (daily bars
across 4h fetches, ratio latest-500 paging, T+4m deadline, late Coinbase
retry/history recompute, funding-pending exits, failed-init retry, six-day
outage fill, removed-tail verify, corrupt-history status, CREATE_NO_WINDOW,
chain-load count, N5/N6/N7/N8/N10 fixes, health/heartbeat, top-up parity, and
a dense 14-day end-to-end comparison vs `combo_study`). The follow-up reverify
suite `backend_nautilus/tests/analysis/test_combo_live_reverify.py` covers
13-run midnights, 4-source outages/recovery, tail refusal, withheld 23:59
minute, Coinbase-down health, corrupt-history rebuild missed slots, init with
old 1m files, request caps/bounded ratio refetch, per-source time shares with
klines first, >40d spot/Coinbase paging, persisted Retry-After, and a
randomized 21-day multi-failure simulation compared against the batch study.

Run with:

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B -m pytest backend_nautilus/tests/analysis/test_combo_live.py -q
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B -m pytest backend_nautilus/tests/analysis/test_combo_live_regressions.py -q
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B -m pytest backend_nautilus/tests/analysis/test_combo_live_reverify.py -q
```
