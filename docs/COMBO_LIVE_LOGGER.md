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
python -B scripts/research/combo_live_logger.py verify
python -B scripts/research/combo_live_logger.py evaluate [--descriptive]
python -B scripts/research/combo_live_logger.py parity --from YYYY-MM-DD --to YYYY-MM-DD
```

- `init` builds a compact local history (~200 days) from the existing research
  parquet/JSON files, then tops it up from public REST. The two Binance ratio
  endpoints only serve roughly 30 days; any unrecoverable ratio gap is
  reported in `init` output, saved in `history.json`, and shown by `status`
  (never filled by guessing). `init` refuses an existing state that already
  contains records.
- `run` is a short one-shot command (no daemon): it performs the Binance
  server-time check (refuses if local clock differs by > 30 s), tops up
  public data, evaluates the current 4h slot `T` plus any missed slots as late
  backfill, appends records, and processes pending entries/exits. Repeating
  `run` for the same `T` is idempotent (no duplicate decisions/entries/exits).
- `status` is read-only and prints last run, open virtual positions, counts,
  missed decisions, per-source data freshness, ratio gaps, hash-chain state,
  and days/trades left for S8.
- `verify` checks the append-only SHA-256 chain and reports tampering or a
  torn last line (never silently repairs).
- `evaluate` refuses before S8's thresholds (>= 180 calendar days and >= 120
  completed contributing component trades). `--descriptive` prints interim
  numbers explicitly labelled not usable for decisions. It also prints netted
  cost next to `cost_with_full_round_trips` (13 bps on every component trade).
- `parity --from --to` evaluates historical `T` with the live code path fed by
  stored files truncated to what was known at `T` and compares feature,
  thresholds, side and admission against the unmodified `combo_study` batch
  signal path; it prints only matches/mismatches counts (no performance).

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
reimplemented. Implementation safeguards required by the verifier:
- REST funding stamps are snapped to the 00/08/16 UTC grid with the study's
  60 s tolerance before the signal call.
- Duplicate timestamps are deduplicated before building inputs so duplicates
  cannot satisfy the 80% sample floor.
- C1 requires consecutive complete UTC daily bars ending at `T` (decision bar
  plus 20 prior days); a gap makes C1 invalid.

Failures are fail-closed: timeouts/retries are bounded before `T+4min`;
a partial data failure invalidates only the affected component with an
explicit reason (`input_unavailable:<source>` / `input_invalid:<source>`);
unexpected schema or out-of-range values are never guessed; clock skew, torn
chain, lock conflict/all-source failure return non-zero and append an `error`
record when the chain is intact.

## Records and state

`<state-dir>` contains:
- `records.jsonl`: append-only JSONL, each line has canonical SHA-256 `hash`,
  `prev_hash`, and `seq`, written with `fsync`. Record types:
  - `decision`: one per component and `T` with `T_abs`, `decision_time`,
    `recorded_at_ms`, `git_sha`, `signal_code_hash`, `feature`,
    `thresholds`, `side`, `valid`, `validity_reason`, `admitted`,
    `admission_status`, `blocked_reason`, `input_timestamps_used`, `late`.
    Off-slot components are recorded with `validity_reason=not_decision_slot`.
  - `entry`: exact 1m open at `T+5min` fetched on a later run from klines.
  - `exit`: exact 1m open at `entry+hold`, gross bps, and all funding
    settlements with `entry < ts <= exit` (unknown funding is recorded as
    `funding_known=false`, never guessed).
  - `error`: run failure with `error_type` and `message`.
- `history.json`: compact local history (feature histories, recent raw
  inputs, daily bars/00:00 marks, funding, recent 1m opens, freshness
  watermarks, reported gaps).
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
netted cost (events, daily rows, and evaluation totals) because the historical
result depends heavily on those rollovers.

## Installing the scheduled task (Windows, server local time UTC-5, no DST)

The task must run a **dedicated pinned worktree** (for example
`D:\RTB-Flow\.worktrees\btc-combo`) and use `pythonw.exe` so no console window
appears. Server local time is UTC-5 without DST, so one minute past
00/04/08/12/16/20 UTC equals local `03:01, 07:01, 11:01, 15:01, 19:01, 23:01`.
Task Scheduler settings below: hidden, start when available, ignore new
instances (no overlap), below-normal priority (Priority 7 plus `--low-priority`
which also sets the process priority class), limited run level, 10 minute
execution cap.

First initialize the state once in the foreground (from the pinned worktree):

```powershell
& 'D:\RTB-Flow\.venv-nautilus\Scripts\python.exe' -B `
  'D:\RTB-Flow\.worktrees\btc-combo\scripts\research\combo_live_logger.py' init
```

Exact install command (PowerShell; adjust worktree/venv/state paths if pinned
elsewhere):

```powershell
$a=New-ScheduledTaskAction -Execute 'D:\RTB-Flow\.venv-nautilus\Scripts\pythonw.exe' -Argument '-B "D:\RTB-Flow\.worktrees\btc-combo\scripts\research\combo_live_logger.py" run --state-dir "D:\RTB-Flow\results\combo_live" --low-priority' -WorkingDirectory 'D:\RTB-Flow\.worktrees\btc-combo'; $t=New-ScheduledTaskTrigger -Once -At '03:01' -RepetitionInterval (New-TimeSpan -Hours 4); $s=New-ScheduledTaskSettingsSet -Hidden -StartWhenAvailable -MultipleInstances IgnoreNew -Priority 7 -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10); Register-ScheduledTask -TaskName 'RTB-Flow-ComboLiveLogger' -Action $a -Trigger $t -Settings $s -Description 'BTC combo virtual live logger (research only; no orders)' -RunLevel Limited -Force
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

## Tests

Synthetic-only, no network: `backend_nautilus/tests/analysis/test_combo_live.py`
covers fake HTTP/clock/temp state, on-time/late/missed, admission from
on-time records only, T+5 entry and 12h/24h exits, funding boundaries,
netting/free rollovers, hash-chain tamper and torn line, lock, retry/deadline,
partial failure isolation, clock skew, schema drift, idempotence, evaluate
refusal/descriptive labels, no `.env`/secret reads, no writes outside the
state dir, and synthetic parity against `combo_study`.

Run with:

```bash
D:/RTB-Flow/.venv-nautilus/Scripts/python.exe -B -m pytest backend_nautilus/tests/analysis/test_combo_live.py -q
```
