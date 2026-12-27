# Nautilus Backtester — Usage Guide

> **L2 vigente:** `nautilus_l2_fill` es **EXPERIMENTAL, backtest-only, sensitivity-only y non-promotable**; la autoridad de entrada exige `self_approved=false`. Una captura `captured_market` confirma inputs capturados, no queue/FIFO fidelity, paper/live parity, edge, PnL certification ni mainnet readiness. El **bucketed depth actor tier** y el carril de sensibilidad de ejecución L2 son independientes: queda pendiente la **calibrated book/queue/fill fidelity** y **neither grants promotion**. `RawL2Snapshot`/`LayeringActor` siguen siendo el carril de indicadores SCREENING.

## L2 experimental: quick path

Use este carril solo con artefactos inmutables preparados por el operador: **acquire -> snapshot -> emit -> persist -> verify --repeat 2**. Conserva la terminología de dos motores: Motor Legacy (`backend/`) y Motor Nautilus (`backend_nautilus/`); L2 es un modo del motor Nautilus, no un tercer motor.

```bash
# 1-3: autoridad, snapshot inmutable y bundle v3; los placeholders son operator-owned.
python scripts/prepare_l2_replay_bundle.py acquire --symbol BTCUSDT --start-ms <start-ms> --end-ms <end-ms> --staging <staging-dir> --execute-download
python scripts/prepare_l2_replay_bundle.py snapshot --project-id <project-id> --start-ms <start-ms> --end-ms <end-ms> --acquisition <acquisition-receipt> --output <snapshot-dir>
python scripts/prepare_l2_replay_bundle.py emit --snapshot <snapshot-dir> --strategy <strategy.yaml> --execution <execution.json> --project-id <project-id> --input-authority <input-authority.json>
# 4-5: atomic metrics persistence, then an independent two-run verifier.
python scripts/run_backtest_nautilus.py --execution-mode nautilus_l2_fill --l2-manifest-path <bundle> --l2-authority-path <authority> --l2-project-id <project-id> --output <output-dir>
python scripts/verify_l2_replay.py --bundle <bundle> --authority <authority> --project-id <project-id> --audit <metrics.json> --repeat 2
```

| Boundary | Operator interpretation |
|---|---|
| Data and identity | Use raw L2 plus aggTrade identity from the authority-bound bundle. `captured_market` is distinct from a `fixture`; fixtures cannot certify captured evidence. |
| Gap and state | A gap is **gap CLEAR/reseed**: clear the book, suppress matching, and resume only at a valid checkpoint. Every eligible segment gets a **fresh engine**; boundary exposure is censored, never synthetically closed. |
| Failure | Validator, hash, authority, tamper, or persistence failure is fail-closed: **no fallback** to `nautilus_trade_fill` or compat. |
| Scope | L2 is not cache, WFO, campaign, promotion, paper, testnet, live, or mainnet input. It is sensitivity evidence only. |


**Engine:** `backend_nautilus/` (NautilusTrader 1.231.0)
**CLI:** `scripts/run_backtest_nautilus.py`
**Frontend:** `/nautilus` panel in the web UI (Fase 4a)
**Status:** Usable for single-strategy precise-mode backtests. See limitations.

> **Source of truth:** This guide owns current Nautilus backtester CLI/API/UI usage, cache-mode semantics, and the screening benchmark playbook.
>
> **Cache invariant:** Any cache-backed Nautilus result is `SCREENING`; validate finalists with fresh Nautilus replay and no cache flags.

---

## Quick Start

```bash
# Run from the Nautilus venv (required — legacy venv does not have nautilus_trader)
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --from 2026-03-10 \
    --to 2026-03-10
```

Output is saved to `results/nautilus_<timestamp>_<strategy>/`.

### Pre-roll before a measured replay window

For a fresh Replay, `--signal-start YYYY-MM-DD` sets the holdout boundary
at 00:00 UTC. The 5m bar closing exactly at that boundary belongs to pre-roll
and cannot trigger an entry; the first eligible bar closes after it. The compat
parity subprocess receives the same boundary. `--from` must be earlier and `--signal-start` must be
no later than `--to`. Earlier days are replayed to warm indicators without new
entries; equity used for metrics is restricted to the measured window. The
result includes `signal_start`, `preroll_from` and `preroll_days`, while
`processed_aggtrade_days_utc` still includes all processed days. Without the
option, existing behavior is unchanged. The option is rejected with
`--use-nautilus-cache` and with experimental `nautilus_l2_fill`.
For native `nautilus_trade_fill` runs with this option, `metrics.json` also
contains `native_fills`, a chronological array of `{"ts_ms": int, "side":
"BUY" | "SELL"}`, and `native_fill_count`, equal to `native_fills_count`.
It includes every ledger fill, including synthetic end-of-data close fills.
The ledger does not record an order role, so no `order_role` is inferred.
These fields are omitted without `--signal-start` to preserve existing output.

```bash
python scripts/run_backtest_nautilus.py --strategy momentum_long \
    --from 2026-03-01 --signal-start 2026-03-15 --to 2026-03-21
```

### Run independent replays in parallel

Use this for a shortlist of strategies sharing a date range. It can reduce the
elapsed time for the **batch**, not for one strategy. Each strategy runs in its
own process; the command never splits a replay across dates.

```bash
python scripts/run_replays_parallel.py \
    --strategies momentum_long vpoc_4h_breakout_long \
    --from 2026-03-09 --to 2026-03-11 \
    --workers 2 --output results/replay_batch_march \
    -- --capital 1000 --leverage 5
```

Run with the Nautilus venv. `--output` must be new. Use full option names after
`--` for common replay settings; Cribado (`--use-nautilus-cache`) is not allowed.
Start with the default of up to two workers and measure RAM and elapsed time on
your workload before increasing concurrency. `--workers 1` is a serial control.

The default memory guard admits another replay only if available physical RAM is
at least `--worker-ram-gib` × 1.3 + `--reserve-ram-gib` (defaults 3.0 and
2.0 GiB), plus one `--worker-ram-gib` for each running replay admitted less
than `--memory-settle-s` seconds ago (default 120). It probes before each
admission and retries while waiting; it never stops a replay, and always starts
one when none is running. The settle window is a heuristic: replays may grow
after it expires, and the estimate is not a hard memory limit. Windows and Linux expose available RAM;
if the probe is unavailable, the guard fails closed: one replay may run, but no
additional replay starts until headroom is known or the running replay finishes.
Use `--no-memory-guard` to disable it. `summary.json` records guard settings,
probe (`not_probed` when disabled, `unavailable` if a probe failed), throttling
and wait time, including per-run `memory_wait_s`; throttling prints
`MEMORY_THROTTLED`, and probe failure prints `MEMORY_PROBE_UNAVAILABLE`.

Relative replay inputs resolve from the caller's working directory, just as in
an individual replay. Read `summary.json` for each status, raw child `exit_code`,
requested/covered days and missing dates; `<strategy>/run.log` has child output.
`BLOCKED` parity results and `PARTIAL` date coverage make the batch exit nonzero
even when the child exited 0; successful runs remain available. Ctrl+C cancels
queued runs, terminates active child processes and exits 130 after writing a
summary. A completed result does not itself grant promotion authority.

### Compare replay performance across code trees

Run `scripts/benchmark_nautilus_replay.py` with the Nautilus venv to compare
fresh processes in alternating paired order, for example:

```bash
python scripts/benchmark_nautilus_replay.py \
    --baseline-ref HEAD --candidate-tree . --strategy momentum_long \
    --from 2026-03-09 --to 2026-03-11 --pairs 3 \
    --output results/replay_benchmark -- --data-dir "$PWD/data" --capital 1000 --leverage 5
```

A `--baseline-ref` export contains only tracked files, so pass `--data-dir`
explicitly. Gitignored inputs that the replay reads from its own tree, such as
the funding table `data/btcusdt/funding_rate/funding_rates.json`, are missing
from that export: funding may be modelled on one side only and parity fails.
For economic comparisons that need them, use `--baseline-tree PATH` with a
checkout that has the same inputs. With `--pairs 1` the first run pays the
cold-start cost, so prefer 3 or more pairs.

Use `--baseline-tree PATH` instead of `--baseline-ref REF` for an existing tree.
The output directory must be new. Replay options follow `--`; cache mode and
benchmark-owned options are rejected. Explicit replay path options resolve relative
to the caller, and path options must use their full names. `--parity-report` is
a boolean switch, not a path. `--hash-registry` also checks the ordered
stream of `RegistryAdapter.set` and `set_snapshot` writes, adding overhead to
both sides; in-place mutation of an already published object is not seen. `summary.json`
reports per-run wall/CPU/peak memory, paired deltas and parity of trades, equity
and stable metrics. Exit 1 indicates a failure or parity mismatch. Timings depend
on host load; fixture parity is not a substitute for real-data fidelity evidence
or live/paper validation.

### Execution evidence

Fresh Replay Nautilus and Replay compat write `execution_evidence.json` beside
`metrics.json`. It records execution assumptions and unavailable observations;
synthetic zero-spread quotes are not observed spreads, and the sidecar grants
no promotion authority. `--data-quality-report PATH` optionally reads an offline
`data_quality.json` for provenance; absent or unreadable evidence never gates the
run. Cribado and the separate experimental `nautilus_l2_fill` path do not write
this sidecar. A sidecar write failure only logs a warning.

---

## The 3 Nautilus modes (and when to use each)

Nautilus is **ONE engine** (`BacktestEngine`) with **3 modes** you select via flags — they are NOT 3 engines, they share the whole stack. Canonical terminology (same as `CLAUDE.md`):

| Modo | What it does | How to invoke | Fidelity | Use for |
|------|--------------|---------------|----------|---------|
| **Cribado** (cache) | Filters fast from cached 5m snapshots. Only answers "does it generate signals?" — **NEVER trust PnL/WR** | `--use-nautilus-cache --execution-mode compat_fixed_slippage` | ❌ approximate, screening only | Narrowing thousands of candidates |
| **Replay compat** | Ticks→indicators; fills via `TradeSimulator` | `--execution-mode compat_fixed_slippage` (no cache) | ⚠️ baseline/debug — see note below | Parity debugging / regression baseline |
| **Replay Nautilus** | Ticks→indicators; fills from the `SimulatedExchange` | default (`--execution-mode nautilus_trade_fill`, no cache) | ✅ faithful to paper Sandbox · ⚠️ real-venue fidelity UNVALIDATED (no real-fill evidence yet — see `scripts/compare_fills_vs_backtest.py`) | Confirming PnL of finalists |

**Ladder (always follow this):**

```
Cribado (filter candidates)  →  Replay Nautilus (validate finalist PnL)  →  paper  →  real
```

- The **Cribado** PnL/WR is approximate by design (it evaluates at 5m-bar granularity, not tick-by-tick). Any cache-backed result is `SCREENING` — re-run finalists with a fresh **Replay Nautilus** (no cache flags) before claiming edge.
- **Replay compat** exists only as a deterministic baseline for parity tests; it is not faithful to paper/real fills. It is a **fixed-slippage baseline, NOT a pessimistic floor**: `TradeSimulator` fills synchronously at the signal price with no next-tick drift, so it does not bound real execution from below — a live/real fill can still be worse than compat's number.

### Intrabar entry evaluation (opt-in: Replay Nautilus, live paper and supervised testnet)

A YAML strategy may opt into tick-driven entry evaluation with the optional
top-level `evaluation` mapping (see `manual/MANUAL_YAML.md` for field syntax and
errors):

```yaml
evaluation:
  mode: interval              # or mode: on_change
  interval_seconds: 5   # 0.5 or integer >= 1 divisor of 300 (UTC epoch grid); interval only
  l2_update_ms: 500     # optional in interval/on_change: 100, 200, 300, 400 or 500
```

- **Default unchanged:** absent `evaluation` or `mode: bar_close` keeps today's
  5m bar-close evaluation, price source (`ohlcv_close`) and byte-identical
  `metrics.json`, `trades.json` and `equity.json` (no new result keys).
- **Live available today — backtest, paper and supervised testnet; mainnet
  closed (S17/T18):** `interval`/`on_change` and `limit_fok`/`limit_ioc` run
  in Replay Nautilus and in paper (Sandbox fills). The lane modes are:
  `--testnet` (testnet market data, still Sandbox/SimulatedExchange simulated
  fills — same execution model as paper, so it also accepts these modes),
  `--testnet-exec` (real order submission to Binance testnet, accepted for
  **supervised sessions** with automatic native brackets, the data pump, the
  periodic mass status and the project's execution client installed in the
  same session), and `--real`/`--mainnet-exec` (mainnet, which rejects these
  modes/orders before any network or node work). Unattended testnet use is
  not recommended until T17 is verified. `bar_close` on `--testnet-exec` is
  unchanged. The supervisor allows `--testnet-exec` for these modes; HTTP API
  `mode` only accepts `paper` or `testnet` (and `testnet` appends only
  `--testnet`, simulated execution); it can never arm `--testnet-exec`.
  Mainnet likewise rejects these modes/orders before any network or node
  work. Live intrabar strategies use
  command/event timestamps from the exchange (never wall clock) and always
  enable native bracket exits for these modes (there is no bar-close
  alternative inside the bar); the runner logs that it did so. Live intrabar strategies subscribe to
  the real quote stream so the venue has a real best bid/ask, and quotes older
  than the last processed trade are ignored by the strategy. For intrabar paper
  the Sandbox book is fed by the real quote stream only (`trade_execution=False`)
  so trades cannot advance the L1 stale-guard clock and make real quotes be
  skipped as stale; bar-close paper keeps its existing trade-fed venue
  configuration. A live intrabar entry is submitted at the decision trade when
  that quote book is not older than the decision and its lead is at most 1 s
  (fixed event-time bound `_LIVE_ENTRY_MAX_BOOK_LEAD_NS`; exchange time only,
  no wall clock), otherwise it is deferred and flushed on the next event that
  brings a usable book — never from a stale burst or if the book is older than
  the decision. Replay keeps its S24 deferral unchanged. The execution gate is
  re-checked at deferred send time, freshness/warm-up gates apply to tick-driven
  evaluations, and S24-S37 hold adapted to the real venue (stops are reduce-only
  native orders; a stop rejected as immediately triggerable closes at market if
  a processed trade passed it). **Mainnet (`--real`/`--mainnet-exec`) rejects
  `interval`/`on_change` and `limit_fok`/`limit_ioc` with exit 2 before any
  network or node work**, in the CLI, API and supervisor. Session snapshots/API
  status expose `evaluation_mode`, `evaluation_interval_seconds`, `entry_order`
  and `entries_killed`; per-entry records/logs carry decision event time, submit
  time/price, and fill time/price. Testnet restarts with a persisted open position
  refuse to arm (existing fail-closed reconciliation); paper Sandbox boots flat.
  A FOK/IOC that cannot fill in live paper is canceled at once (the sandbox
  applies the pending acceptance before cancelling the remainder), so it never
  rests to fill later and no `Cannot cancel an order with INITIALIZED` error is
  logged; it leaves no fill, position, fee, cooldown or daily count. A
  marketable worst price is still sent normally.
- **Grid semantics:** in `mode: interval`, each evaluation runs on the first
  trade whose timestamp is at or after the next UTC grid multiple of
  `interval_seconds`, at most once per grid step; steps with no trade are
  skipped. `interval_seconds` accepts 0.5 (500 ms grid, metrics report 0.5)
  besides the integers accepted before (integer metrics keep reporting an int);
  any other fraction, bool, string, NaN or infinity is rejected. `now_ms` is that trade's timestamp and the evaluation/entry price is
  that trade's price (not `ohlcv_close`). The 5m `on_bar` keeps all its other
  work (exits, trailing, funding, liquidation halt, bar diagnostics) but does not
  call entry evaluation. In `interval` (and `on_change`), a MARKET entry decided
  on a trade is sent on a later trade — never filled against the trade that
  produced the decision — while the evaluation price stays the triggering
  trade's price (S24).
- **Change-driven semantics (`mode: on_change`):** takes no `interval_seconds`
  (only optional `l2_update_ms`). The watched set is every registry key the strategy's
  entry conditions read — required and optional conditions, every loaded
  strategy/side, **both operands**: the left operand (`indicator` + `timeframe`)
  and, for an indicator-vs-indicator condition, the right operand
  (`value_indicator` + `value_timeframe`) — resolved exactly as entry
  evaluation resolves them (base before dot-notation plus the `_{tf}` suffix
  when the operand declares a timeframe), computed once deterministically with
  no YAML list; `exit_conditions` are not watched. On every trade tick, after the actors have processed that trade, the
  strategy compares the current registry value of each watched key against the
  value remembered from the previous trade tick. If any differs, it runs one
  entry evaluation with `now_ms` equal to that trade's timestamp and the trade's
  price (S4), then remembers the current values. Nothing is remembered before
  the first trade, so the first trade evaluates. `None` equals `None`; `NaN`
  equals `NaN`; any other difference in value or type is a change. At most one
  evaluation per trade tick. The 5m bar close keeps all its other work but does
  not call entry evaluation; a key that only changes at bar close is detected on
  the first trade after it changed. Entry evaluation applies the same guards as
  `mode: interval` (and the same entry-bar clipping below, with the same
  documented `exit_conditions` exception). A change blocked by any guard other
  than the strategy's entry conditions being false (warm-up, liquidation halt,
  signal window, open position or in-flight exit, cooldown, daily limits, macro /
  market-mode gate) stays pending per strategy and is retried on the following
  trades with each trade's own timestamp and price until it is no longer blocked;
  it is then evaluated once and cleared. False entry conditions clear the pending
  evaluation (it was evaluated), and a pending retry plus a new change on the same
  trade still produce one evaluation. A pre-submission entry refusal (sizing /
  non-positive or zero-rounded qty, minimum notional, execution gate, native start
  latch or protective-order block, unrecovered-overfill halt, limit-plan refusal,
  or submit failure) also keeps the change pending and retries it on the next
  trade; its refusal log line and any refusal counter are emitted once per pending
  change, not on every retry. Once an order is submitted the change is consumed,
  even if the venue later rejects or cancels it. A condition on a key that changes
  continuously (for example a VWAP refreshed every 250 ms) makes `on_change`
  evaluate at that key's refresh rate.
- **Time stop cadence (S22/T19):** `max_hold_seconds` follows the strategy
  cadence instead of the 5m bar for intrabar modes. In `interval` it is
  evaluated at every evaluation of its UTC `interval_seconds` grid, even when
  entry evaluation is blocked (open position, guard, cooldown or daily limit);
  in `on_change` it uses a 500 ms grid of exchange trade time (first trade of
  each cell), so it does not depend on how many quotes or depth snapshots each
  feed delivers and Replay/paper/testnet agree on the same trade stream. Live
  also evaluates it during a silent market from the T17 silence timer with the
  exchange clock, without double closes. The close is the same native market
  reduce-only path with `exit_reason: max_hold_time` (targets and stop cancelled
  as before), the clock starts at the entry fill, and a remainder after a
  partial TP1 is included. `bar_close` keeps its 5m-bar evaluation unchanged.
- **Trailing and YAML `exit_conditions` cadence (S23/T21):** in `interval`
  and `on_change` the trailing stop (all YAML types: `structure`, `percentage`,
  `breakeven`) and the YAML `exit_conditions` are evaluated at the same grid as
  the time stop, in Replay, paper and testnet, and also in a silent live market
  through the T17 silence timer. Within one step the order is: time stop,
  crossed trailing level, YAML `exit_conditions`, move of the stop, with at
  most one action per step. The watermark follows every processed trade; the
  level is recomputed at each step with `ExitManager`'s present functions, but
  the venue stop only moves in favour of the position, by at least one tick and
  at most once per second of exchange time (the same rule in Replay and live).
  If the new level is already crossed by the last price, the position closes as
  `trailing_stop` (the old stop stays alive until the close is accepted in
  live). In live (paper/testnet) the new STOP_MARKET with the new trigger is
  submitted first and the old one is cancelled only after its acceptance; one
  replacement is in flight at a time and a TP1 resize or a late slice coalesces
  into it with the right quantity and newest level. A refused new stop leaves
  the old stop alive and retries with the existing exchange-time backoff; a
  trailing stop filled at the venue is booked `trailing_stop` in every lane.
  After a dead process the venue keeps the last accepted trailing level.
  YAML `exit_conditions` keep their present freshness and depth-hold rules; a
  cadence close keeps the stop at the venue until the close is accepted and
  never sends a second close. `context_invalidation` and `tape_exhaustion`
  remain on the 5m bar. `bar_close` strategies are unchanged.
- **No fill on the deciding trade (S24); deferred re-check (S25):** in
  `interval` and `on_change`, a MARKET entry decided on a trade or on a snapshot
  is sent on a later trade and never fills against the trade/snapshot that
  produced the decision; the decision's price and timestamp remain those of the
  deciding event. Before a deferred entry is sent it is re-checked: besides the
  existing entry guards, it is refused while any depth key watched by that
  strategy is held by an S21 gap. The refusal leaves no position, signal,
  cooldown or daily count, and in `on_change` the change stays pending and is
  retried once the held key is released. An entry counts for the UTC day in
  which it is sent: a deferred entry decided on the last trade of a UTC day
  claims its daily slot on the new day when submitted. If the new day has no
  slot left, the deferred entry is refused and refunded before submission; a
  refund never makes a counter negative and never touches another UTC day's
  count. This daily-limit send-day rule applies only to intrabar modes;
  `bar_close`, live and maker keep their behavior.
- **No position without protection (S26) and feed order (S33):** in
  `interval` and `on_change`, the replay delivers each trade's synthetic quote
  immediately before the trade (the same order maker execution already uses),
  and the strategy refuses these modes on a feed without that order. The venue
  therefore never holds a quote older than the last processed trade and never
  receives, after an entry, the quote of a trade that preceded it: no stop,
  target or entry fills at a price that no trade from the fill onward printed.
  After an entry fills the venue must accept its native stop, or the position is
  closed at market on the next possible trade and booked as a `stop_loss` exit.
  The stop used for every decision and for the order is the same tick-rounded
  trigger the venue receives (S34); a rounded stop at or beyond the market
  counts as passed and closes on the next trade as `stop_loss`. Take-profits
  are armed only after the stop is accepted. A stop rejected as in the market
  returns to that same decision instead of closing blindly. If the market
  already passed the stop the position closes at market on the next possible
  trade, never left open without a stop; a scheduled stop close blocks exits
  evaluated at a 5m bar close (except a real liquidation) and is booked once as
  `stop_loss` on the next trade. A failed scheduled close dispatch (refusal or
  exception) never leaves the strategy believing an exit is in flight; it is
  retried on the next trade (S36). If the data ends before another trade, the
  position closes as `END_OF_DATA`.
  **A price that touches a target is not a fill (S28):** while the stop of an
  intrabar entry is not accepted by the venue, every processed trade from the
  fill onward is checked against the stop, whatever targets were touched before
  (touching a target never suppresses a passed-stop check). If the stop was
  passed and the venue has not accepted it, the position closes at market on the
  next trade as `stop_loss`, once; only an executed target order counts as a
  target exit. A stop accepted after a close was scheduled/submitted is
  canceled instead of arming take-profits, so it can never double or reverse the
  exit. A scheduled close is not lost while another exit is in flight or when
  its submission is refused; it is retried on the next trade. An in-flight close
  order that is rejected or partially filled keeps its pending exit state for
  retry (the position is not treated as flat early), and a rejected stop-resize
  after a TP1 partial still leaves the remainder on its stop with one full exit
  and no reversal. This path is scoped to `interval`/`on_change` in Replay and
  live; default/bar-close and maker paths are unchanged. In live, a stop
  rejected as immediately triggerable (e.g. Binance -2021) closes at market when
  a processed trade passed it; when only a lagging quote would reject it, the
  submission waits for a fresh quote without closing.
  **Entry slices (T5a/S6, T8):** a real venue fills MARKET, FOK and IOC entries
  in several slices. Live intrabar entries arm ONE reduce-only stop for the full
  intended quantity from the first slice (when the stop is not already passed),
  so later slices are covered without growth replacements and an eight-slice
  IOC stays covered under the four-stops-per-second limit; TP1/TP2 are split
  over the confirmed quantity. While the entry order is still working, the
  oversized reduce-only stop stays; after the entry finishes, a TP1 partial
  resizes it to the confirmed remainder. Live resizing of a `STOP_MARKET`
  cannot amend in place: the
  installed Binance futures adapter 1.231 sends `STOP_MARKET` via
  `new_algo_order` and its `_modify_order` accepts only LIMIT (or triggered
  STOP_LIMIT) orders; the Algo Order API exposes POST/DELETE/GET with no amend.
  So in live intrabar modes a resize submits the NEW replace-only stop FIRST
  and cancels the old stop only after the new one is accepted; if the new stop
  is rejected the old accepted stop stays. One protection classification is
  used by every retry/accept/replace/cancel/arm site: a dispatched market or
  reduce-only close covers its quantity while not terminal; a STOP that has
  triggered or begun to fill is executing and is never cancelled or replaced
  (it covers its leaves, and open quantity beyond it gets its own cover); an
  accepted untriggered stop covers its leaves; a resting target covers nothing,
  filled in part or not. Live intrabar close rejections keep retrying after the
  old four-attempt ceiling with bounded increasing event-time spacing (1s, 2s,
  4s ... capped at 30s), restore a protective stop when the venue accepts one,
  log one CRITICAL per episode and surface `exit_wedged`/`exit_retry` in the
  snapshot without a per-event retry storm. A second resize while a replacement
  is pending updates its target (no extra stop emitted in that window); all
  stop ids are tracked so a fill of the old stop while the new one is in flight,
  both reduce-only stops triggering, and a position close all end with no
  orphan stop and one ledger close. The adapter adds no duplicate-reduce-only
  check of its own; Binance caps reduce-only fills at the live position (no
  reversal), and the old oversized stop is removed immediately after the new
  accepted stop covers the open quantity. On a live TP1 partial after the entry
  order finished, the stop is resized to the confirmed remainder (the venue's
  reduce-only clamp never refills a surviving full-size stop). A rejected
  modify recovers the stop or closes the remainder; a late slice after the
  stop was triggered/in a full close is closed too (no reversal, no leftover).
  Entry qty/fee/VWAP, stop trigger reference, daily slot and signal are counted
  once per entry; tiny TP allocations below the instrument quantity step are
  cancelled/omitted rather than sent as zero-size legs.
  **Episode identity (T8/S6):** protection state belongs to one position
  episode identified by its entry order. A late slice of a previous entry that
  arrives while a newer position is open is booked as its own corrective slice
  and closed with its own quantity, never closing the newer position beyond that
  amount; no new entry is sent while a corrective close waits, and strategy
  belief, ledger and venue agree afterwards. TP2 is capped at the current open
  quantity minus what TP1 still holds, so after a TP1 slice TP2 never exceeds
  the open remainder; a target that is already being cancelled receives no
  modification. The "never touch an executing stop" rule applies to live
  intrabar only; maker, bar-close and intrabar Replay callbacks keep their
  prior behavior.
  **Uncovered retries (T8):** while a position is uncovered, a stop is
  attempted every second even if a close waits for its retry slot. Close
  retries are spaced at most 2 s while uncovered; the doubling schedule up to
  30 s applies only when an accepted stop covers the position. At most 3
  closes and 4 stops are sent per second. A stop rejected because the price is
  beyond it (-2021, "would immediately trigger", or sandbox "was in the
  market") makes the close due at once under that spacing; when best bid/ask
  returns to the safe side, the stop is retried on that quote event without
  waiting 1 s.
  Non-intrabar bar-close `--native-brackets` market entries size the first
  stop to the full intended quantity, so they already cover later slices
  without this path. Bar-close live/maker paths keep the prior cancel-first
  replacement for maker runs (`maker_stop_requires_replace`) and bar-close
  non-intrabar SLs do not resize after TP1.
  **Live protection boundary and reconciliation (T9):** every order callback
  normalizes `ClientOrderId`, `OrderSide` (including numeric 1/2), `OrderType`
  and quantity/price values once at the boundary, so a real Binance fill/event
  can never compare a string id or numeric side with a Nautilus object. Stop
  and close state is derived from cache order state on every decision, and
  duplicate or late reports are idempotent (a terminal stop/close id is booked
  once). Cancels are scheduled in exchange time with bounded spacing; cancels
  rejected with `-2011`/`-2013` (unknown/absent order) are marked missing and
  reconciled instead of retried. Automatic retries and cancels are rate-capped
  (normal retry budget 5 requests/s, first attempts of an action bounded by 12,
  cancels 4/s; stops 4/s and closes 3/s remain the protection limits). An entry
  fill reported late by reconciliation is scheduled from the latest live event
  time, not its older `ts_event`, so it cannot stack a second full stop; a flat
  position sweeps all remaining reduce-only orders. While a stop is executing
  no target is modified or resized (excess target legs may only be cancelled),
  and rejected stop-resize retries remain covered by the old accepted stop.
  **Shutdown (T20/S6):** on a live intrabar stop the protective stop stays at the
  venue until the `on_stop` close has filled; a refused, partial or unanswered
  close keeps the remaining quantity covered, retries within a bounded 9 s and
  ends with a CRITICAL naming the remaining quantity and the flatten command
  (`POST /api/nautilus/live/flatten` or `logs/sessions/<id>/flatten.request`).
  An entry in flight at Ctrl+C is cancelled or protected and never persisted as
  flat; a second Ctrl+C skips the bounded wait without a second `node.stop()`.
  **Foreign orders and the ledger (T20/S20):** only the session's own fills and
  the part of a foreign close that ends its position enter the result; an
  unexplained check marks the result incomplete and keeps the previous numbers
  instead of writing a guess. **Lost reports without a reconnect (T11/S6/S12/S19/S20):** real
  testnet/mainnet intrabar sessions keep `LiveExecEngineConfig`
  `reconciliation=True` but `position_check_interval_secs=None` and
  `open_check_interval_secs=None`. Instead, `PeriodicMassStatusReconciler`
  (`backend_nautilus/live/mass_status.py`) runs detection first on exchange
  event time every 30 s while flat and every 5 s with a position or live
  order. One read queries only the symbol position, open algo orders and open
  normal orders (request weight 11) and writes nothing. A read counts only
  when all three queries succeeded and no material order/position change of
  the session happened while it was in flight (accepted/updated/filled/
  canceled/expired orders and fills). A request the venue refuses (rejected
  new order, cancel/modify rejection, denied) does not change an order or the
  position, so it neither discards a read nor extends the in-flight settle;
  strategy retry storms over a lost report no longer starve detection. A
  discarded read is retried after 1 s. Liveness bound: with each query round
  trip completing within T seconds, a scheduled read completes and counts
  within one exposure cadence plus T (5 s + T in the production launcher; T <= 3 s with REST 1 to 3 s
  = 13 s) even while the venue refuses every strategy retry.
  Request budget: one read is 11 weight. A reconnect asks for an immediate
  detection read and allows at most one fast confirmation; every other read
  start is gated at least 1 s after the previous read start, including several
  reconnects in a row, so worst-case reads are 120/min = 1320 weight/min
  (660/min without reconnects). No start/position read is issued: the first
  healthy counted read is the first rolling anchor. A confirmed difference
  repair attempt is spaced 12 s (max 5/min). At most 8 session orders can be
  missing at once (1 entry + up to 3 stops: active, S12 replacement, S18
  corrective + 2 targets + up to 2 closes) and at most 8 are resolved per
  attempt; each missing order uses at most one status/algo query (counted at
  5 weight) + one userTrades query (5) = 10 weight, so missing-order repair is
  at most 8 * 10 = 80 per attempt = 400/min; position repair uses at most 3 *
  5 = 15 per attempt. Total reads + repair queries are at most 1320 + 400 =
  1720 weight/min, leaving 680/min (28 %) of Binance's 2,400/min budget for
  other REST users of the process.
  Rolling anchor and trades proof: the anchor is the last counted read in
  which venue net == cache net with no order in flight and no missing session
  order; it stores the exchange time, net, filled quantity of each session
  order, and the trade ids already booked at that moment. Every healthy
  counted read refreshes the anchor. A confirmed position difference queries
  userTrades from anchor time minus 1 s overlap to now, split into windows of
  at most 7 days (Binance limit), 500-trade pages via from_id, with at most 3
  userTrades queries per repair attempt (page protection: at most 1,500
  trades in the window; three empty 7-day windows cover up to ~21 days
  without an anchor). Trades already booked at the anchor are removed by
  trade id, which handles the same-millisecond edge and a trade visible in
  the trades query but not yet in the position answer or reverse; per order
  the remaining venue quantity is compared with what the cache booked since
  the anchor (current filled minus filled at anchor), so an order with one
  fill before the anchor and a lost fill after it is found. Before the first
  anchor, or on any partial/failed/truncated answer or over budget, no
  position difference is proved. Only a difference (a live session order
  missing at the venue or a net position difference) shown by two counted
  reads in a row and not explained by an order in flight is repaired, and only
  that order or position: each missing order is resolved from its own
  single-order report and trades (each trade once, no inferred fills, excess
  trades refused) through the engine's per-report reconciliation; a position
  difference is repaired only when the anchor-based unbooked trades add up to
  it and material activity did not happen during the repair. A remaining
  position difference after order repairs waits for a new read; otherwise it
  is applied in the venue's direction on the existing position id without
  inventing a second one. Confirmation compares the underlying venue-cache
  difference, so transient retry orders no longer alternate the signature.
  Repair reconciliation shares one lock with the adapter's fallback mass
  status and never blocks the event loop. One WARNING per repair;
  `mass_status_reconciliation` adds `reads`, `discarded_reads`,
  `discarded_by_reason`, `differences`, `confirmed_differences`, `repairs`,
  `last_difference`, `next_due_ts`, `read_weight`, `retry_interval_s`,
  `user_trades_query_weight`, `user_trades_page_limit`,
  `max_user_trades_pages`, `anchor_ts`, `anchor_net`, `repair_interval_s` and
  `max_missing_orders_per_repair`. T15 (S19/S20/S21): the primary proof books
  each missing venue trade of a session order by its own trade id on that
  order (the synthetic `ALGO-*` fill is never booked twice); recent anchors are
  kept for 120 s so a late agreeing position answer cannot drop the proof, and
  only trades of orders unknown to the session use the net-anchor proof. Stated
  wrong-state bounds: a difference visible at the venue is repaired (or said
  CRITICAL and entries held) within 30 s plus the REST round trip; a stale
  position answer agreeing with a wrong cache can hide it at most 120 s
  (`STALE_PROOF_BOUND_MS` = 150 s plus REST). After 3 unproved attempts
  (`~36 s`) a CRITICAL is logged, the snapshot exposes `unproved_difference`,
  `entries_held` and `entries_hold_reason`, and new entries are held with
  `mass_status_unproved` (exits and stops are never held). The first detection
  read is requested at install. A read scheduled while flat never delays an
  exposed read; an ambiguous cancel rejection for an order younger than 5 s
  is retried (and cancelled as soon as it is accepted) instead of leaving an
  orphan. The data pump has no private prefetch buffer (bounded queues keep
  stock FIFO/order; equal-timestamp quotes cost linear time) and the delay
  monitor removes the exchange clock offset from server time (or the session
  minimum window), so the clock neither holds entries for a session nor hides
  a 1.5 s burst. Start with an existing position: paper
  Sandbox boots flat; on real/testnet lanes Nautilus startup reconciliation
  runs before strategy on_start, and a venue position/order already booked in
  the cache makes `_check_native_bracket_start_state` latch entries blocked
  for the session (exits allowed, operator told to flatten/cancel/restart);
  its first equal counted read anchors it once, without double counting. A
  start position not booked in the cache never produces an equal counted
  read, so no anchor exists and detection proves no position difference
  (fail-closed; never invents a position). The Binance client subclass holds
  a synthetic ALGO FINISHED fill up to 1 s for the real trades, releasing it on
  the event loop thread, books the fill once (also when the stop exceeds the
  executed quantity), and still books it if no trades arrive. Its single-order
  status reports carry the one-way venue position id (`{instrument}-BOTH`)
  when Nautilus omits it (Z2). A `-2011` cancel rejection no longer queries
  the order; the detection pass resolves it. Pending stops count as cover
  before any forced retry. On a user-stream reconnect the client no longer
  runs the adapter's full mass status; it requests detection at once, orders
  active before the request are settled for the detection and its confirmation
  (Z1); an entry whose reports were all lost recovers its stop about 20 ms
  after reconnect (unseen-entry probe final figure 2.0 s total, the
  pre-reconnect gap, versus 11 s before the repair). Truth closes for cached
  exposure without a cover are spaced 2 s (Z4). A late-slice row that is also
  the active trade is owned by the corrective stop/close service; the active
  stop path never stacks a second stop (seed 1801248). Slow-REST soak (20
  sessions, REST 1-3 s, lost stop reports, all retries refused): 20/20
  recovered, worst first counted read 9.4 s (bound 13 s); worst phantom cache
  position without live venue stop/close cover 10.25 s at 1.297 s REST
  versus 7.4 s at fast REST (difference 2.85 s, about two round trips; was
  50.6 s). Paper (Sandbox) and `bar_close` keep the stock venue configuration
  and install no reconciler.
  **Cached truth and periodic safety net (T12/S6/S12/S20):** the protection
  owner derives open exposure from the cache's net position together with
  entry orders still open or of unknown outcome, never from a single flag that
  one event may have cleared. Any session quantity the cache shows without
  live stop/close cover is protected or closed reduce-only on the next event
  (late slice, second entry, refused entry that fills later, duplicate report).
  Every live-intrabar trade/quote tick also runs a cached-only safety net on
  exchange time: it compares net position, live covers and belief, starts
  normal protection when they disagree for more than about 1 s, logs one
  CRITICAL per episode and exposes `safety_net_count`/`safety_net_last` in the
  session snapshot; healthy sessions stay silent and an in-flight order that
  explains the difference suppresses action. Entry rollback never clears the
  belief or live stops while cache or an open trade row still shows exposure.
  A wrong cache is still found by T11 from the venue position/order read and
  repaired in the venue's direction; the owner truth then protects or closes
  the repaired exposure.
  **Request ceiling on testnet/mainnet (T9):** the Nautilus risk engine denies
  new orders above 5 per second, which is the hard cap for new orders (at most
  50 per 10 s and 300 per minute). Cancels are capped at 4 per second, and all
  protection requests together at 12 in any rolling second (the fault fallback
  spaces its own stop and close 1 s apart and counts both in the request and
  new-order budgets; they are essential, so non-essential requests can never
  take their slots). Even 12 per second sustained (120 per 10 s, 720 per
  minute) stays under Binance's 300 orders per 10 s and 1,200 per minute.
  **Protection first:** targets and entries may spend at most 2 of the 5
  new-order slots of any rolling second (entry plus one target); the other 3
  are kept for a protective stop, a stop replacement or resize, a corrective
  stop and a close. A second target that would exceed that budget is deferred
  to the next slot (at most 1 s); a new entry is deferred the same way and is
  retried on the next event, never counted as refused. Consequently a
  protective stop or close is never the order the risk engine denies because
  of targets or an entry. The ceiling is therefore 5 new orders plus at most
  4 cancels and the modifies of resting targets, never more than 12 requests
  in any rolling second (observed peak in the 300-seed sweep: 9 = entry, stop,
  one target, two target modifies, two cancels and a close/replacement stop;
  the most new orders in one second was 5). At the ceiling that is 50 new
  orders per 10 s and 300 per minute, a 6x margin below Binance's 300 orders
  per 10 s, and at most 120 requests per 10 s and 720 per minute even when
  every second is saturated (2.5x below 300 orders per 10 s and 1.7x below
  1,200 per minute). A late entry slice that arrives after its position was
  closed has its own corrective stop (below).
  **Late entry slice after its position was closed (S18):** it is an open
  quantity like any other: the market reduce-only close is sent at once and,
  if that close is rejected or not accepted within its 1 s spacing, a separate
  reduce-only STOP (`RTB-LEG:corrective_stop`) covers the corrective quantity
  at the stop distance of its own entry episode (entry price of the slice
  moved by the episode's stop distance) while the close is retried (1 s, then
  every 2 s). When the slice's row is closed by any stop (its corrective stop
  or a stop/close that closes the remaining venue position once the active
  episode is gone), the row is booked on its own quantity, entry/exit fees
  and realized PnL with `exit_reason=stop_loss`, never left OPEN and never
  booked as a phantom position-closed row; entries are accepted again
  immediately afterwards (T10/W3). While the price is already beyond that stop, only the close is
  retried (no stop the venue would refuse). The corrective stop never touches,
  replaces or cancels the stop of another open position: it is sized to
  `min(corrective remaining, venue position - live active stop leaves)` so the
  sum of reduce-only stops never exceeds the venue position, and an executing
  corrective stop is never cancelled. It is cancelled as soon as the
  corrective quantity is closed by whichever order (close or stop), leaving no
  orphan; the flat-position sweep skips corrective stops and closes while a
  corrective slice is still open.
  **Previous-position events (S37):** in `interval`/`on_change` Replay and live
  (never in `bar_close` or maker), rejected, denied, canceled, expired and
  fill events for an order of a previous position (entry, stop, TP1, TP2 or
  close) are routed by their `client_order_id` and never roll back, refund or
  lose tracking of a new entry; signals, filled entries and tracked positions
  always match. If an ignored fill leaves the venue position different from the
  tracked one, it is not discarded silently: the excess is reconciled with a
  market order.
- **Depth snapshot events (S18–S22):** when the watched set contains keys
  published by a Module 3.2 depth actor, `on_change` also runs the same
  comparison when a book snapshot arrives: `RawL2Snapshot` for raw-L2 actors
  (Layering/Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement/
  Refreshing) or `BucketedDepthSnapshot` for bucketed depth actors (DOM, WALLS,
  STACKING, EXHAUSTION). The subscribed data class(es) are derived once from the
  watched keys through the actor planner's key-to-actor resolution (no
  hand-written key list); the subscription and gap holds include right-hand
  depth keys (`value_indicator` + `value_timeframe`) resolved through the same
  mapping; a strategy with no watched depth key subscribes to
  nothing. The comparison runs only after every depth actor has processed the
  same snapshot (Nautilus starts actors before strategies, so their subscription
  handlers run first; pinned by a real `BacktestEngine` test). `now_ms` is the
  snapshot's `ts_event` and the evaluation price is the price of the last
  already-processed trade, never a later trade or a book price. Before the first
  trade there is no evaluation and the change stays pending. Only
  `RawL2Snapshot` carries the `gap`, `no_data` and `reseed` flags;
  `BucketedDepthSnapshot` has none and its format does not change. A flagged
  snapshot does not itself trigger an evaluation. Until the raw-L2 actors
  feeding a held key have published from a valid book again, the raw-L2 depth
  keys are excluded from the comparison and keep their pre-gap remembered
  values; keys from other sources (bucketed depth keys and non-depth keys) keep
  being compared, also on trades during the gap. While any depth key of a
  strategy is held, that strategy is not evaluated: a change in its other keys
  stays pending until the book is valid again. Completed pending changes stay
  pending while their strategy watches a held key. Once the relevant raw-L2
  actors publish from a valid book, the comparison resumes against the pre-gap
  values, so a change across the gap is evaluated once and values the actors
  cleared never count as a change. The default 0.5 s sim-time publication
  throttle of LAYERING, DOM, WALLS, STACKING and EXHAUSTION means a throttled
  actor may skip the first valid snapshot after a gap; the raw-L2 hold persists
  until that actor actually publishes valid values (unthrottled raw actors wait
  for their own valid publication state), so the still-cleared registry value is
  never treated as a change. A strategy with `evaluation.l2_update_ms: 100`
  makes `LayeringActor` publish on every 100 ms raw-L2 sample (default 500 keeps
  existing results byte-identical; values are 100, 200, 300, 400 or 500,
  rejected in `bar_close`, and two strategies with different values cannot run
  together in one engine). Reseed and gap handling are unchanged at any
  throttle. A MARKET entry
  evaluated from a snapshot is submitted on the next trade tick and fills there;
  entry-bar clipping still starts at that fill. With `execution.entry_order:
  limit_fok` or `limit_ioc`, the taker LIMIT entry is submitted on the next
  paired quote tick against its worst price from the decision event (see
  "Taker LIMIT FOK/IOC entries" below). Stop, target, quantity and
  minimum notional are taken from the snapshot decision and are not recomputed
  on the next trade, so a price jump can open beyond a tight stop or target; if
  the next trade is already past the decision-time stop, the position is closed
  at market on the following possible trade and booked as `stop_loss` (S26),
  never left open without a stop.
  The signal window is checked with the snapshot's own timestamp first and
  again on the submitting trade. With a nonzero venue latency setting, latency
  counts from the trade tick that submits the deferred order, not from the
  snapshot. Raw L2 is sampled at 100 ms; DOM, WALLS, STACKING and EXHAUSTION
  throttle publication to 0.5 s sim-time, and LAYERING throttles to 0.5 s by
  default (configurable with `evaluation.l2_update_ms`), so the comparison
  observes their post-throttle values. Depth remains SCREENING-only: no queue/fill
  fidelity, not Cribado, not live, and no promotion.
- **Same guards as bar close:** valid `ohlcv_close` warm-up, no liquidation halt
  suppression, signal window checked against the trade timestamp, position and
  in-flight-exit gates, cooldown and daily limits. An absent `cooldown_seconds`
  defaults to 1 s in `interval`/`on_change` (explicit values always win;
  `bar_close` keeps 300 s; `max_daily_trades` keeps its default of 10). Opt-in
  interval runs label `metrics.json` with `evaluation_mode: interval`,
  `evaluation_interval_seconds` (0.5 stays 0.5; integers stay ints) and
  `evaluation_l2_update_ms`; opt-in `on_change` runs label
  `evaluation_mode: on_change` and `evaluation_l2_update_ms` without
  `evaluation_interval_seconds`; default runs gain no keys.
- **Always-planned price actor (S11):** the shared planning entry
  (`backend_nautilus/signals/planning.py`) keeps `OHLCVActor` in every
  strategy plan in every lane and mode, including `macro_entry_gate_enabled:
  false` strategies whose conditions use only depth/orderflow keys. It is
  ordered canonically before the strategy without changing coverage counts
  (`total_required`/`mapped`/`unsupported`) or plans that already had it.
- **All entry evaluations blocked is loud (S11):** per-guard counters cover
  `missing_price`, `freshness_warmup`, `freshness_stale`, `signal_window`,
  `liquidation_halt`, `position_gate`, `maker_drain`, `cooldown`,
  `daily_limit`, `disabled`, `depth_hold`, `depth_*` and depth/mark-price
  reasons such as `mark_price_missing`, `mark_price_stale` and required-key
  `*_missing` across `bar_close`, `interval` and `on_change`. Depth holds are
  recorded as blocking guards (not allowed HOLD evaluations), so the guard
  summary names them too. When at least one entry evaluation was attempted and
  none was allowed, one WARNING at stop names the dominant guard, and
  `metrics.json` gains `entry_evaluations_attempted`,
  `entry_evaluations_allowed`, `entry_evaluations_blocked_by_guard` and
  `entry_evaluation_dominant_guard` (only in that abnormal case; normal runs
  keep byte-identical metrics). Live emits the same warning once per session
  after 60 s of exchange time (or at stop if the session ends sooner) and never
  repeats it. In intrabar (`interval`/`on_change`) modes a per-evaluation
  `signal=HOLD` line is not written at INFO; `bar_close` keeps its existing
  INFO HOLD logging.
- **Limits (fail-closed, clear message naming the strategy and reason; same for
  `interval` and `on_change`):**
  - **Cribado and mainnet are rejected; testnet is supervised (T18/S17).**
    Cribado (single and batch cache evaluators) rejects intrabar strategies
    before loading any cache. `--testnet-exec` accepts `interval`/`on_change`
    and `limit_fok`/`limit_ioc` for supervised sessions only with native
    brackets (the runner installs them automatically, along with the data
    pump, the periodic mass status and the project's execution client);
    unattended testnet use is not recommended until T17 is verified. The
    supervisor allows `--testnet-exec` for these modes; HTTP API `mode` only
    accepts `paper` or `testnet` simulated and never arms `--testnet-exec`.
    Plain `--testnet` (testnet market data with simulated fills) and API
    `mode=testnet` behave like paper. Mainnet (`--real`/`--mainnet-exec`)
    rejects these modes/orders before any network or node work, as do the API
    and supervisor entry points. Paper and simulated testnet run these modes
    with automatic native brackets. Generator/Campaign cache callers inherit
    the Cribado rejection.
  - **No maker execution:** `execution.entry_order: limit` (and post-only
    maker `tp_order: limit_post_only`) is rejected. Taker LIMIT
    `execution.entry_order: limit_fok` / `limit_ioc` with mandatory
    `max_slippage_bps` (0..1000) is supported here with
    `nautilus_trade_fill` in Replay, live paper, simulated `--testnet` and
    supervised testnet (`--testnet-exec`, native brackets required); it is
    rejected clearly in `bar_close`, Cribado, compat, `nautilus_l2_fill`, and
    mainnet (see "Taker LIMIT FOK/IOC entries" below). Unattended testnet use
    is not recommended until T17 is verified.
  - **Native bracket exits required:** `--legacy-bar-exits` (or
    `native_bracket_exits=False`) is rejected.
  - **No mixed settings in one engine:** loading a whole directory is tolerant
    of strategies with different `evaluation` settings (S32); strategies that
    would run together in one engine must declare the same `evaluation`, and
    mixed settings still fail with a clear error before any evaluation at
    runtime.
  - **Duplicate / merge keys fail closed:** duplicate keys inside `evaluation`,
    a duplicate top-level `evaluation` key, a duplicate of `evaluation` or of its
    keys supplied through a YAML merge at any depth (including nested `<<` merges
    and merge lists), and YAML merge keys (`<<`) inside the `evaluation` mapping
    are rejected for every mode with `StrategyValidationError`. Plain aliases
    that do not create duplicates remain allowed; parsing of every other
    strategy section is unchanged. The API YAML validation (`/api/nautilus/
    backtest/validate-yaml` and inline preflight), the Generator manual YAML
    validation/save paths and Campaign raw-YAML intake apply the same raw-text
    check as the file loader (S29). The Generator manual validation paths also
    parse and validate the `evaluation` content with the loader's parser,
    returning HTTP 400 with its message on an invalid shape or value; because
    those manual requests go to Cribado, they reject a valid `evaluation.mode:
    interval` or `on_change` before the run with a message naming the mode and
    saying it requires a fresh Replay Nautilus. YAML without `evaluation` (or
    with `bar_close`) behaves as before.
  - **Mode errors list all values (S31):** a missing `evaluation.mode` or an
    invalid value reports `bar_close`, `interval` and `on_change`.
  - **Lagged / TF-close comparisons rejected inside the bar:** an entry
    condition using `value_lag_evaluations` or `only_at_close` keeps its
    documented meaning only in default/bar-close evaluation (it depends on the
    sequence of 5m evaluations and on a completed 5m bar closing exactly at a
    UTC timeframe close). In `interval` and `on_change` such a strategy is
    rejected with a clear error naming the strategy, mode and field at
    load/validation (loader, validator, API YAML validation, Generator manual
    validation, Campaign preflight) and at runtime before any evaluation.
    Plain `value_indicator` + `value_timeframe` comparisons (without
    lag/`only_at_close`) are supported and evaluated inside the bar.
  - **Execution mode:** only `--execution-mode nautilus_trade_fill` supports
    intrabar evaluation. `compat_fixed_slippage` and `nautilus_l2_fill` are
    rejected (CLI exit 2; the L2 coordinator raises a named scope error) before
    any engine is created. Parallel Cribado rejects the whole batch before
    starting workers or opening any cache. The strategy itself raises the same
    scope error before any evaluation when its `execution_mode` is not
    `nautilus_trade_fill` or its `backtest_config` is missing, so non-CLI callers
    cannot run intrabar strategies on another fill model (S27). The strategy
    also refuses intrabar modes when the Replay feed does not carry the paired
    quote-before-trade order (S33).
- **Entry-bar clipping (S10):** on the 5m close of the entry bar, bar-level
  exit computations — trailing, the ExitManager's price-level checks (SL/TP and
  related price levels), MTM extremes, and the liquidation check — use only
  prices from the entry fill onward. A pre-entry wick in that bar cannot move
  the trailing stop or trigger a price-level exit. In `interval` and
  `on_change`, a fill whose timestamp equals the bar close timestamp is clipped
  like any other entry bar (S30), and that timestamp is also the first
  millisecond of the following bar, so the tracker stays active for that next
  bar too and no pre-fill trade from the boundary enters its extremes (S35);
  other modes keep the strict comparison and are unchanged.
- **YAML `exit_conditions` exception (by design):** `exit_conditions` compare
  shared registry indicators, and indicators are never clipped per position.
  `ohlcv_5m_high` / `ohlcv_5m_low` describe the whole 5m bar and therefore
  include prices from before the entry within the entry bar (the same behavior
  LIMIT mid-bar entries already had). Choose indicators whose definition fits
  the intended exit timing.
- **Still bar-anchored:** absent `cooldown_seconds` is 1 s in `interval` and
  `on_change` (300 s in `bar_close`; explicit values win); funding settlement
  and the liquidation halt remain 5m bar-close anchored; for intrabar strategies
  `context_invalidation` and tape exhaustion also stay 5m bar-close anchored,
  while entry evaluation, `max_hold_seconds`, trailing and YAML
  `exit_conditions` run at the strategy cadence; the legacy live bracket SL
  backstop is skipped for intrabar (the cadence hook and protection owner own
  the venue stop) and unchanged for `bar_close`; 4h
  context refresh, `_last_bar_close_*` EOD/funding metadata, `exit_decision_ms`
  (a bar marker, not the fill timestamp; `exit_fill_time_ms` is the fill time),
  and same-bar diagnostics remain anchored to the bar grid. Maker/limit paths
  are excluded.

Indicator update timing relevant to interval and on_change evaluation (from Log L3):

| Update timing | Indicator families / keys |
|---|---|
| Every trade (in-progress bar) | `ohlcv_{tf}_*` in-progress bar, `delta_current_{tf}`, `bar_stats_*` |
| Throttled inside the bar (sim-time) | aggressive/whale, sweep, VWAP and multi-period VWAP, volume profile / VAH / VAL / VPOC / `value_area_state_*`, price levels, level rejection, liquidations (250 ms); funding, net positions, changepoint (500 ms); footprint live scalars, absorption, imbalance (1,000 ms); velocity (10 s buckets); OI (new 5 m period); DOM/WALLS/STACKING/EXHAUSTION/Layering (500 ms default; Layering `evaluation.l2_update_ms` can be 100–500 ms) |
| Bar close only (5m accumulation keys) | `ohlcv_close`, CVD registry keys, `delta_{tf}` and `delta_accum_*`, trapped, general accumulators, flow confluence, OI signals (`oi_squeeze_*`), `sweep_follow_through_*` |
| Bar close of each technical indicator's own timeframe | all Module 3.3 technical keys (ATR, EMA, BB, …) update at the close of their own timeframe (`docs/MODULO_3_3_TECHNICAL_INDICATORS.md`) |
| 4h bar close | market mode |

Exits remain bar-close (or native bracket orders) in this first version; only
entry evaluation moves inside the bar. Maker/limit paths are excluded.

> **Cribado cache warmup default: 14 → 60 days (ADR-0012).** `build_cache_nautilus.py --warmup-days` (and the mirrored defaults in `backend_nautilus/backtest/nautilus_cache.py` and `backend/api/cache_routes.py`) now default to **60**, not 14. Reason: `initialized ≠ converged` — recursive smoothers (EMA/Wilder RMA/MACD) stay cold-start-biased for ~3× their period, and in a chunk-built cache a 14d warmup let several medium-horizon keys (`atr_1D`, `rsi_1D`, `dmi_1D`, `sma_1D_50`, `ema_1D_20`, `keltner_1D_*`, `changepoint_*_4h`) publish chunk-boundary artifacts — `initialized == True` but the value's bias differed per chunk, a non-reproducible pseudo-signal. 60 days rescues those; it does NOT rescue the longest-lookback keys (`ema_4h_200`, `ema_1D_200`, `ema_1D_50`, `macd_1D`/`macd_signal_1D`/`macd_hist_1D`, `adx_1D`, `changepoint_prob_1D`/`changepoint_detected_1D`/`changepoint_run_length_1D` — these need 78–600d, explicitly out of scope), which stay MASKED and now honestly publish `None` in the cache instead of a biased value. Full per-key convergence table: `docs/ADR/ADR-0012-highTF-cache-convergence-mask.md`; masked-key list: `docs/BACKTEST_INDICATOR_TIERS.md`. **If you have an existing 14d-warmup cache, rebuild it** — the gate change bumps `code_hash`.

> **Ranking-replay warmup continuity (G6, 2026-07-09):** when you re-run a
> Cribado-screened finalist as a fresh Replay Nautilus (or Replay compat) to
> validate PnL, that replay **MUST use continuous data with the SAME warmup
> window as the cache build** (`--warmup-days` matching `build_cache_nautilus.py`'s
> `--warmup-days` for the chunk the finalist's dates belong to, or a longer
> continuous lookback). Do NOT day-segment the ranking replay or start it
> "cold" (`--from` == the target day with no prior days) — indicators that
> accumulate cross-day history (VWAP weekly, `volume_15m_percentile`,
> `cvd_divergence` pivots, delta accumulators, OI-derived indicators, etc.)
> will read as under-seeded (`None` or degraded), diverging silently from
> what the cache build actually saw. This is the SAME requirement
> `cache_verify.spot_check_day_against_fresh` already enforces internally
> (it replays `[chunk_start_day, day]`, never a bare `[day - warmup_days, day]`
> lookback — see that module's docstring for why the per-chunk constant is
> insufficient for a mid-chunk day). A day-segmented/cold ranking replay is
> the single most common way to manufacture a false PnL divergence that has
> nothing to do with a real cache-vs-replay bug.

> **Signal-parity comparisons must be compat-vs-compat (G7, 2026-07-09):**
> `backend_nautilus/backtest/cache_verify.py::compare_entry_times()` — the
> signal-level parity guard for evaluator-lane bugs (see the module's own
> docstring) — always runs BOTH lanes (cache-eval and fresh replay) in
> `compat_fixed_slippage`. Never compare a cache-eval run against the DEFAULT
> native-fill replay (`nautilus_trade_fill`): the cache is hard-restricted to
> compat (`nautilus_cache.py` raises `Nautilus cache builder supports
> compat_fixed_slippage only`), and native brackets fill intrabar differently
> from the compat `TradeSimulator`'s bar-close heuristic — a different exit
> price changes re-entry timing downstream, producing an apparent entry-time
> "divergence" that has nothing to do with a real cache-vs-replay bug.
> `compare_entry_times()` does not expose an `execution_mode` parameter for
> this reason — it is a correctness requirement, not a configurable knob.

> Nautilus keeps its **27-actor canonical plan** (3.0/3.1/3.3). Up to **12 additive SCREENING-only depth actors** are selected by explicit published keys: DepthSnapshot/Wall/Stacking/Exhaustion plus raw-L2 Layering/Pulling/Spoofing/Flipping/LTHT/PassiveAbsorption/PayMovement/Refreshing. They require fresh Replay Nautilus; Cribado rejects them before cache access. The seven replay-only actors have `partial` coverage and are **non-promotable**, not validated strategy PnL. For paper `evaluation.mode: interval`/`on_change` only, `--allow-screening-depth-live` extends to all twelve depth actors over the session's public book stream: raw actors get 100 ms `RawL2Snapshot` and the four bucketed actors get 1 s `BucketedDepthSnapshot` built from the same book with the recorder's $100 bucketing/range/order/mark price; actors run before the strategy on the owner loop, gaps/reseed/disconnect/stale/REST-failure clear/held keys and block entries until a valid book, and lag coalesces to the newest book with a reported skipped count (`depth_feed` in snapshot/API). Without the flag paper rejects the depth actors before network/node; testnet/mainnet reject the eleven non-Layering actors even with the flag, and existing Layering behavior outside paper is unchanged. `lthttf_*` is unsupported, not an alias for the 12 LTHT/STHT/channeling keys. No empirical live parity or native TradingNode startup is proved by these tests. Refreshing also has a private observation callback API, not live execution or an automatic launcher; see [its contract](NAUTILUS_REFRESHING_INTEGRATION.md). See [exact-price Replay scope](NAUTILUS_RAW_DEPTH_REPLAY.md), `docs/NAUTILUS_STATUS.md` §4 and `docs/BACKTEST_INDICATOR_TIERS.md`.

---

## Prerequisites

1. **Nautilus venv** — `C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus`
   (has `nautilus_trader==1.231.0` installed).
2. **aggTrades parquet files** for the requested date range in
   `data/btcusdt/aggTrades/YYYY-MM-DD.parquet`.
3. **Historical klines** in `data/btcusdt/klines_1m/` (for actor seeding).

Check data availability:
```bash
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py --info
```

### Historical feeds are independent windows

Having `aggTrades` for a requested day proves only that Replay Nautilus can
start. It does **not** prove that auxiliary feeds cover the same day. Missing
auxiliary data degrades its indicators to `None`; in particular, missing OI
also removes the OI input used by Market Mode to detect `TRANSITION`.

Local coverage audited on 2026-09-02, before the aggTrades backfill:

| Feed | Range observed on disk | Replay consequence outside that range |
|---|---|---|
| `aggTrades` | 2026-01-01 → 2026-03-19 | Fresh replay cannot run without the requested daily tick files. |
| `oi_history` | 2026-07-25 → 2026-09-01 | `oi_*` publishes `None`; Market Mode loses its OI transition evidence. |
| `liquidations` | 2026-08-26 → 2026-09-02 | `liq_*` publishes `None`. |
| `depth_snapshots` | 2026-03-19 → 2026-09-02, with a 2026-07-10 → 2026-08-21 gap | Bucketed depth indicators are unavailable or incomplete. |
| `depth_l2_raw` | Partial days between 2026-07-08 and 2026-09-02 | The experimental L2 sensitivity lane cannot infer missing segments; gap handling remains fail-closed. |
| `klines_1m` | 2020-01-01 → 2026-09-01 | Actor warmup is under-seeded where klines are absent. |

There was **no day with aggTrades + OI + liquidations simultaneously** in
that snapshot. The corrective aggTrades backfill is 2026-03-20 → 2026-09-01;
once verified, the first three-feed overlap is expected to be
2026-08-26 → 2026-09-01. Do not claim OI-aware validation before checking the
actual files: Binance's OI endpoint retains only roughly 30 days, so the
missing January–March 2026 OI is not recoverable from Binance now.

Fresh Replay Nautilus now performs a filename-only preflight for these three
raw feeds and writes `historical_feed_coverage` to `metrics.json` (requested,
present, missing, and three-way-overlap dates). Partial or absent auxiliary
coverage prints a loud warning. Any missing OI day makes the result
`EXPERIMENTAL`; missing liquidation days do so only when the loaded strategy
references `liq_*`, otherwise they remain disclosure-only.

Canonical runtime data belongs under `data/btcusdt/<feed>/`. Files under
`backend_nautilus/tests/fixtures/` and `data/live_capture/<SESSION>/` are
isolated evidence/fixtures and must not be merged into canonical history.

---

## CLI Arguments

| Argument | Default | Description |
|---|---|---|
| `--strategy NAME` | Required | YAML strategy name without extension |
| `--from YYYY-MM-DD` | Required | Start date (inclusive) |
| `--to YYYY-MM-DD` | Required | End date (inclusive) |
| `--mode` | `precise` | Only `precise` supported (aggTrades tick-by-tick) |
| `--capital N` | `500` | Initial capital in USDT |
| `--leverage N` | `5` | Leverage multiplier |
| `--slippage-pct N` | `0.01` | Slippage % per side. **PROVISIONAL, uncalibrated default** (2 bps roundtrip) — a placeholder floor, not a measured venue statistic; it should eventually be replaced by the measured ADVERSE-p95 from `scripts/compare_fills_vs_backtest.py` once real paper/testnet fill sessions exist. Per-mode effect differs: in **compat** mode (`--execution-mode compat_fixed_slippage`) it directly mutates the simulated fill price; in **native** mode (`nautilus_trade_fill`, the default) it does NOT touch fills — it is only applied post-hoc as the `execution_haircut` fitness/ranking cost (see below), never to `total_pnl`; the **Cribado cache worker** forwards this value through to the compat evaluator it drives internally. |
| `--fees-pct N` | `0.055` | Taker fee % (Binance futures default). `0.055`/`0.02` (maker, see `--maker-fees-pct` below) reflect Binance USDT-M **VIP0** tiers as of 2026-07 and are **NOT auto-synced** to the live fee schedule — verify against the account's real fee tier before promotion (the H3 comparison harness, `scripts/compare_fills_vs_backtest.py`, surfaces real commissions). Paper charges `--fees-pct` and `--maker-fees-pct` for the whole session, including after the Binance instrument loads and hourly reloads; testnet/mainnet use the venue commission. |
| `--symbol` | `btcusdt` | Symbol in lowercase |
| `--data-dir PATH` | `data/` | Historical data root directory |
| `--depth-provider {live,cryptohftdata}` | Omitted: existing source under `--data-dir` | Explicit raw-L2 source for standalone Replay only |
| `--l2-depth-profile {full,live-like}` | `full` | Explicit profiles are standalone Replay only; `live-like` requires an explicit `--depth-provider` |
| `--l2-depth-levels N` | 500 for intrabar raw-L2 Replay; 2000 with `live-like` | Keep at most N levels per side (1–100000). Shared option/name with live; changes the intrabar raw-L2 book view or `live-like` profile |
| `--strategies-dir PATH` | `backend/signals/strategies/` | YAML strategies directory |
| `--output DIR` | `results/nautilus_<ts>_<strat>/` | Output directory |
| `--verbose` / `-v` | Off | Enable detailed logging and progress |
| `--progress` | Off | Compact progress without debug logging |
| `--info` | Off | Show available data and exit |
| `--execution-mode` | `nautilus_trade_fill` | Choices: `nautilus_trade_fill` (default, canonical), `compat_fixed_slippage` (fallback/baseline), `nautilus_l2_fill` (explicit authority-bound EXPERIMENTAL backtest-only sensitivity lane; never promotable) |
| `--force-native` | Off | No-op retained for backward compatibility (native is now default) |
| `--parity-report` | Off | Adds native-vs-compat diagnostics where available; does not imply parity approval |
| `--latency-ms N` | `0.0` | Base network latency (ms) on the replay venue (recv→send). `0` = optimistic zero-latency baseline (current behavior). Opt-in only; applies to the fresh replay venue, **never** to the Cribado cache. Try `30`–`80` to gauge how optimistic zero-latency entries are. Recorded in `metrics.json` as `latency_model_ms`. |
| `--native-bracket-exits` | **On (default)** | **(Option A, now DEFAULT — ADR-0008)** Submit SL/TP1/TP2 as native reduce-only orders to the `SimulatedExchange` so they fill **intrabar in true tick order** (resolving the `same_bar_sl_tp` ambiguity) instead of the 5m bar-close `low→high→close` heuristic. Native OCO/cancel, partial TP1+TP2, condition exits (max_hold/context) and trailing (SL `modify`) all preserved. Kept as an explicit affirm/no-op of the new default. Recorded as `metrics["exit_model"]`. Only affects `nautilus_trade_fill`; **never** the Cribado cache. **Ledger attribution:** when a full-qty **terminal** leg partial-fills across thin slices and a sibling SL then closes the remainder, the ledger SPLITS into two attributed rows (the terminal leg's own `take_profit_1`/`take_profit_2` `is_partial` portion + a `stop_loss` remainder) instead of one merged mislabeled row. This now covers **both** TP1 and TP2 terminal partials (TP2 always closes 100% of the remainder). Money always conserved (per-leg deltas sum to `Position.realized_pnl`); the split only recovers per-reason attribution (win-rate / exit-reason). Condition exits (`max_hold`/`context`) keep their single-row contract. **BACKTEST FLAG ONLY** — live defaults to bar-close exits (Default B), with opt-in native brackets limited to paper/testnet via `--native-brackets`. Paper/testnet maker YAML may rest a post-only TP even under Default B. |
| `--legacy-bar-exits` | Off | Uses the 5m bar-close `low→high→close` heuristic (`bar_close_heuristic`). Without maker opt-in this reproduces the old baseline. With `tp_order: limit_post_only`, TP orders still rest at the venue; SL, trailing and other exits remain bar-close. If both exit flags are passed, `--legacy-bar-exits` wins (stderr warning). |
| `--limit-fill-rule cross\|touch` | `cross` for maker-enabled YAML | Picks conservative cross or legacy touch matching for the fresh replay venue; ignored for MARKET entry / regular TP YAMLs. |
| `--maker-fees-pct N` | `0.02` | Maker fee %. Applies to maker fills (e.g. a resting LIMIT entry or TP), while ordinary SL/market fills stay taker — Nautilus charges the actual liquidity side per fill. Consequence: native `total_fees` diverges from the `compat_fixed_slippage` lane **by design** (compat has no maker/taker model), so the full-day compat-vs-native parity test asserts `trade_count` + `win_rate` structurally but treats the `total_fees` divergence as an intended warning, not a failure (`test_native_parity.py`). |
| `--insert-latency-ms N` | `0.0` | Extra latency on order submissions, on top of `--latency-ms` |
| `--cancel-latency-ms N` | `0.0` | Extra latency on order cancellations, on top of `--latency-ms` |
| `--max-ticks` | `0` | Bounds ticks per day for smoke runs; no timing promise |
| `--planner-mode` | `warn` | Choices: `strict`, `warn`, `compat` |
| `--use-nautilus-cache` | Off | Nautilus-native cache; `SCREENING` only |
| `--cache-dir` | `data/nautilus_indicator_cache/btcusdt_precise` | Applies to `--use-nautilus-cache` |
| `--use-catalog` | Off | Pre-converted catalog mode, if applicable |
| `--catalog-dir` | `data/nautilus_catalog/btcusdt` | Applies to `--use-catalog` |
| `--no-liquidation-halt` | Off (halt is on by default) | Disables the bar-close maintenance-margin liquidation halt (v1, `nautilus_trade_fill` only — see "Liquidation Halt" below). Rollback/debug escape hatch; no-op on non-liquidating runs either way. |
| `--no-funding-settlement` | Off (funding is on by default when a table is provisioned) | Disables real funding-settlement modeling (v1, `nautilus_trade_fill` only — see "Funding Settlement" below). Rollback/debug escape hatch; no-op on runs with no funding table, no boundary crossed, or a compat/live lane. |

### Maker limit execution

Opt in through the strategy's [`execution` block](../manual/MANUAL_YAML.md#execution-opcional).
A fresh `nautilus_trade_fill` run defaults to **cross** when the YAML uses a
post-only LIMIT entry or post-only TP. Standard MARKET entry / regular TP YAMLs
keep the previous venue configuration and do not report a fill rule. In Lab,
**Regla de fill LIMIT** is shown for fresh `nautilus_trade_fill` runs; the API
passes `limit_fill_rule` (`cross` or `touch`) to the CLI. This override is not
available on bound Replay requests. Results show `limit_entry` for LIMIT
entries and `limit_execution` for maker/taker fills and fees by leg.

The entry offset still defaults to `0` bps. With zero-spread synthetic quotes,
bid and ask coincide: a zero-offset LIMIT at that price would take liquidity
and is normally rejected as post-only. Use a positive offset that leaves the
tick-rounded LIMIT passive for a meaningful maker experiment. This does not
guarantee acceptance or a fill. With a configured stop-loss, the tick-rounded
LIMIT must be strictly above it for LONG or below it for SHORT. Native brackets
also require strict separation from the instrument-quantized STOP_MARKET trigger.
The offset is capped at 1,000 bps (10%). A non-positive or out-of-range
tick-rounded LIMIT, an invalid price/stop relation, or a deadline outside the
native clock range is warned and skipped before submission. None consumes a
daily slot or cooldown.

- **`cross`**: a resting order does not fill on a mere touch
  (`prob_fill_on_limit=0`). NautilusTrader 1.231.0 also uses its simulated
  queue position. Orders that are immediately marketable (e.g. a regular
  LIMIT retry after post-only TP rejection) can still fill as taker.
- **`touch`**: equality is eligible for a passive fill, without simulated queue
  position. Leave `--prob-fill-on-limit` unset for either run, or set it to the
  corresponding `0` or `1`. A conflicting value exits with code 2.

Both rules match on a size-bearing synthetic quote immediately before its source
aggTrade, not on the TradeTick's one-sided book update. TradeTicks still feed the
strategy and indicators. Both rules consume quote liquidity so a thin quote
cannot refill an order's remainder. The L1 model can conservatively treat repeated
quotes at the same price and size as already consumed; it does not infer a fresh
queue from each print. This feed is specific to the fresh Replay CLI; a bare
programmatic `BacktestConfig` does not enable maker matching.

For either maker opt-in, `--insert-latency-ms` and `--cancel-latency-ms` must
match. The CLI exits 2 before creating output if they differ: in NautilusTrader
1.231.0, a delayed cancel can block a replacement stop in the venue command
queue. Use `--latency-ms` for common latency. At end of tape, the runner lets
the stop-time close and cancellations settle with no extra trade or quote. The
tagged EOF close remains unscored and a cycle that cannot reconcile still
refuses export.

Run both on the **same YAML, data, dates, fees and latency**. For example, with
a maker-enabled YAML named `mi_estrategia_long` (use the Nautilus venv):

```bash
python scripts/run_backtest_nautilus.py --strategy mi_estrategia_long --from 2026-03-01 --to 2026-03-31 --limit-fill-rule cross --output results/maker_cross
python scripts/run_backtest_nautilus.py --strategy mi_estrategia_long --from 2026-03-01 --to 2026-03-31 --limit-fill-rule touch --output results/maker_touch
```

Check `limit_fill_rule` in `metrics.json` and the “Limit fills” line in
`report.txt`. Compare trades, missed or partial entries, exit mix, commissions
and net PnL—not just win rate. **A strategy that only wins with touch is not
trustworthy.** Passing cross is not proof of venue fidelity or promotion.

`entry_order: limit` and `tp_order: limit_post_only` work with native brackets
(the default) or `--legacy-bar-exits`. Both use the same paired quote feed and
fill rules. In the legacy lane, the LIMIT entry bar uses only the high, low
and close observed from the confirmed fill onward for exit checks and trailing.
Post-only TP orders rest reduce-only on confirmed exposure, with one plain LIMIT
retry per post-only rejection. SL, trailing and other exits still use the
bar-close heuristic. Both lanes wait for maker orders and exposure to reconcile
before re-entry. At EOF, maker replay adds no synthetic trade tick; any
reconciled stop-time flatten is unscored.

**Cribado is signals only.** The Python cache evaluator, single-run CLI
(`run_backtest_nautilus.py --use-nautilus-cache`) and `run_batch_nautilus.py`
accept maker YAML and evaluate it as MARKET with regular TP. They leave the YAML
unchanged. Per-strategy metrics report `entry_times`, `execution_ignored: "maker"`,
`approximate: true`, and a note that maker PnL requires fresh Replay Nautilus.
The single-run CLI writes empty trade and equity arrays; PnL and win rate
are unavailable (`N/A`, not zero). The fill-rule selector does not affect Cribado. Replay compat without
cache and the experimental L2 lane do not execute maker opt-ins.

[Campaign](CAMPAIGN_PIPELINE.md#ejecución-maker-en-campaign) uses `cross` in
fresh maker Replay stages and keeps both exit models where required. The
[Generator](LLM_GENERATOR.md#ejecución-de-órdenes-por-corrida) applies its per-run
order settings to candidate YAMLs; screening is signals-only and bound Replay
uses `cross`. [Live](STRATEGY_PROMOTION_WORKFLOW.md#maker-paper-diagnostic-fills-only)
accepts maker LIMIT entries in paper/testnet and gated mainnet. Mainnet still
rejects post-only TP and native brackets. Paper's touch fills are diagnostic,
not evidence of exchange fill or PnL parity.

**Limits.** Replay uses aggTrades and synthetic quotes where enabled, not
captured L2 or real Binance FIFO. The simulated queue cannot recover orders
ahead, real cancels or actual queue priority; LIMIT amendments can reset
simulated priority. A passive fill can be adversely selected, and a fallback
LIMIT can rest if price moves before arrival. Do not model these runs by
subtracting a flat maker fee from all trades. See [ADR-0016](ADR/ADR-0016-maker-limit-execution.md).

### Taker LIMIT FOK/IOC entries

For `evaluation.mode: interval` or `on_change`, `execution` may declare a
taker LIMIT entry:

```yaml
evaluation: {mode: interval, interval_seconds: 1}
execution:
  entry_order: limit_fok   # or limit_ioc
  max_slippage_bps: 10     # finite number, 0..1000, mandatory
```

- **Worst price.** For LONG the worst price is the decision price
  `× (1 + bps/10,000)` rounded DOWN to the tick; for SHORT it is
  `× (1 - bps/10,000)` rounded UP. A fill is therefore never worse than the
  declared worst price, including after tick rounding and with venue latency
  (`--latency-ms`, `--insert-latency-ms`, `--cancel-latency-ms`). If the price
  moved beyond that worst price when the order arrives, FOK/IOC is canceled
  with no fill.
- **Submission and kills.** The order is a `post_only=False` LIMIT with TIF
  FOK/IOC. In Replay it is submitted on the next paired quote tick. In live
  intrabar paper (and simulated `--testnet`) it is submitted at the decision
  when the real quote book is not older than the decision trade (and not more
  than 1 s ahead in exchange time); otherwise it waits for the next fresh
  quote/trade.
  A killed order leaves no position, signal, cooldown, daily slot or tracked
  entry state; a later event can enter again. FOK never fills partially. IOC may
  fill partially: the accepted position, native stop/targets, fees and ledger
  use the confirmed filled quantity exactly once, and the unfilled remainder is
  canceled and never fills later. Protection is armed immediately on fill like
  an intrabar MARKET entry.
- **Replay liquidity assumption.** In runs that use `limit_fok`/`limit_ioc`
  only the entry LIMIT order gets simulated full-order liquidity at the touch
  (`EntryOnlyTakerFillModel`); the paired synthetic quotes keep the real trade
  size, so stops, targets and market exits see the same real-size book as other
  runs (and other runs stay byte-identical). The model covers price protection
  and latency, not actual available size: metrics label the assumption as
  `liquidity_assumption: "full_order_at_touch"`.
- **Metrics.** `metrics.json` records `entry_order`, `max_slippage_bps`,
  `liquidity_assumption`, `entries_killed` and the breakdown `limit_tif_entry`
  (`submitted`, `filled`, `killed`). Runs without these orders gain none of
  these keys.
- **Refused entries (S13).** A run with any entry refused before submission
  reports `entries_refused` and `entries_refused_by_reason` (mapping reason ->
  count, e.g. `native_min_notional`, `native_qty_non_positive`,
  `native_qty_rounded_zero`, `daily_limit`, `cooldown`, `execution_gate`,
  `a3_naked_sl`, `stale_decision_burst`) in `metrics.json` and in the live
  session snapshot/API listing; runs with zero refusals add neither key and stay
  byte-identical. Counts come from the existing refusal/refund paths, not log
  lines; in `on_change`, retries of the same pending change/reason are counted
  once per pending change (the same gate that suppresses the duplicate log),
  while each distinct refused decision in interval/bar-close paths counts once.
  Cooldown and daily-limit refusals count only when the strategy's entry
  conditions were actually met (a HOLD inside cooldown/after the limit is not a
  refused entry).
- **Fees and haircut.** Fill commission is the venue taker fee (`taker_fee`)
  because the LIMIT crosses as taker. The existing native `execution_haircut`
  (`--slippage-pct`) is a post-hoc fitness/ranking cost computed from trade
  notionals; it never changes fills, fees or the ledger, so it is not added on
  top of the fill as a second charge. `max_slippage_bps` bounds the order price
  only.
- **Scope.** `limit_fok`/`limit_ioc` require `interval` or `on_change` plus
  `nautilus_trade_fill`. Replay, live paper, simulated `--testnet` and
  supervised testnet (`--testnet-exec`, native brackets required; unattended
  use not recommended until T17 is verified) support them; `bar_close`,
  Cribado/cache, compat, `nautilus_l2_fill` and mainnet reject them clearly
  (mainnet before any network or node work). `entry_offset_bps`
  and `entry_timeout_seconds` are rejected together with these order types, and
  `max_slippage_bps` is rejected on `market`/`limit`.

### Live protection faults (T5k)

`IntrabarProtection.faults` is bounded to the last 10 exceptions (even direct
appends); the owner keeps a per-session `fault_count` and the last fault
(`label`, `type`, `message`). Every protection callback (including
`_service_corrective` and `_last_price_fallback`) runs under the same guard. A
swallowed protection fault logs one CRITICAL per position (reset when a new
position or a new entry episode opens) and is exposed in the live session
snapshot under `protection_faults` (`{count, last, recorded}`) plus
`protection_fault_count` and `protection_fault_last`; the API `/live/state`
returns the snapshot and `/live/sessions` propagates the same fields. A fault
never ends protection: fallback reads the real open quantity and the orders
alive at the venue from the cache (never a stale `close_in_flight` flag),
repairs stale bookkeeping and keeps acting on later events under the normal
spacing schedule, including through repeated faults in the same callback.

### Funding Settlement (bar-close v1, native lane only)

`nautilus_trade_fill` runs model REAL Binance USDT-M perp funding by default:
every 5m bar, `_accrue_funding` detects 8h UTC settlement boundaries
(00:00/08:00/16:00) crossed since the previous bar and accrues a signed cash
flow (`accrued_funding`) on whoever holds the position at the settlement
instant, using `bar.close` as the mark-price proxy (same documented proxy the
liquidation halt uses) and the LIVE remaining quantity (never the original
entry quantity during a deferred TP1 partial). The accrual is invisible to
equity mid-hold — it folds into `pnl_net`/equity only at the position's
terminal close (normal close, liquidation halt, or an EOD-open position via
`unscored_open_funding` in the 3-way reconciliation).

Each exported native trade includes `funding_windows`: settlement timestamp in UTC milliseconds, signed `side` (+1 long, -1 short), `quantity`, `mark_price` proxy, `notional`, `rate`, and signed `cash_flow`. Windows follow accrued funding to the surviving leg after partial exits; the partial row carries an empty list. Left-to-right additions from `0.0` reproduce that row's `accrued_funding` exactly; Python's `sum()` may use different float arithmetic. The synthetic EOD-open row remains excluded from `trades.json` by the existing persistence rule. Missing rates or skipped settlements remain gaps, not invented zero exposure.

The archived funding design's ADR-0008 tie-breaker intentionally charges a still-open-looking bracket position even if a later-draining fill was intrabar; a condition-exit stash is also charged at bar close. Windows now disclose these cases as `exit_timing` (`ambiguous_bracket` or `bar_close_stash`). They are modeled accruals, not proof the venue held the position at settlement; a debit is conservative but a credit can be optimistic. A bar-close condition exit is decided and its MARKET order submitted at the bar close; live/paper therefore holds the position at that boundary even when the simulated fill's `ts_event` is the preceding tick. At native replay end, rows still open at `on_stop` preserve the final bar-close timestamp as the end-of-data decision, including a pending close; an existing earlier explicit decision takes precedence. The Replay runner exports its actual final bar close as `metrics.json`'s `replay_end_decision_ms`. Monte Carlo requires a filled `end_of_data_force_close` to match this hash-bound timestamp and be the final close; older runs without this field fail closed for that funding stress. The inclusive `--to` date admits exit, decision and settlement at the next midnight, but no entry at or after it. The Replay runner's explicit end-of-data flatten is labelled `end_of_data_force_close`, rather than inheriting a stale reason from a previous same-bar exit. This is a label/timing-metadata correction only: it does not change order submission, fills, PnL or funding accrual. An already-pending genuine exit retains its reason; an unfilled synthetic EOD row remains `END_OF_DATA`. Trade exports include `exit_decision_ms` and `exit_fill_time_ms`; Monte Carlo accepts funding through the decision instant only when the reason and aligned timing validate (decision at or after fill, at most one bar later). Bracket exits use the fill instant instead, and the ambiguity marker alone does not extend eligibility. Missing or inconsistent timing fails closed. Native exports include `opening_quantity` from the accumulated entry fills and repeat that opening amount as `entry_quantity` on each leg. Partial rows also export their own `closed_quantity` and `funding_quantity_before_exit` / `funding_quantity_after_exit`, so Monte Carlo can reconcile the entire partial chain without deriving quantity by division. The separately exported `exit_fill_time_ms` is authoritative for fill timing; normalized `exit_time` can lose a millisecond to floating-point conversion.

**Owner runbook (one-time + periodic refresh):**

```bash
python scripts/download_funding_history.py --from 2025-01-01
```

Fetches Binance `/fapi/v1/fundingRate` (full history, unlike OI's 30-day
window), snaps every `fundingTime` to the 8h grid, and writes
`data/btcusdt/funding_rate/funding_rates.json` (gitignored — not part of the
repo, like aggTrades). Re-run periodically to extend coverage; the merge is
idempotent. Verify the reported coverage range covers your backtest window
before trusting funding-modeled PnL.

Without a provisioned table, funding modeling fails soft: `funding_modeled:
false` at INFO log level (never CRITICAL — an un-provisioned table is the
expected state on a fresh clone), and the run behaves exactly as it did
before this feature (byte-identical, gated on `accrued_funding != 0.0`).

Key report fields (`metrics.json`):

- `companion_sha256` — `{"trades": <sha256>, "equity": <sha256>}` of the exact
  bytes of `trades.json` and `equity.json`, which are written before
  `metrics.json`. The producer hashes its serialized bytes and atomically writes
  each companion, refusing to seal if the final bytes have changed. Additive
  metadata (no PnL/fill/ordering effect); Campaign reports label producer-sealed
  snapshots `snapshot_verified` and historical unsealed snapshots `digest_verified`.
- `funding_modeled` — `True` only when the flag is on, the lane is native,
  AND a funding table actually loaded with no validation error observed.
- `funding_windows_charged` / `funding_windows_missing` /
  `funding_windows_skipped_inflight` / `funding_windows_skipped_no_qty` —
  mutually exclusive per-boundary buckets (see design.md "Boundary
  accounting invariant").
- `funding_ambiguous_charged` — annotation subset of `charged`: a position
  that looked open at accrual time due to an undrained native bracket fill
  (ADR-0008 ambiguity) was conservatively charged.
- `funding_total` / `total_funding` — strategy-side counter vs. Σ row
  `accrued_funding` cross-check (should always match).
- `funding_coverage` — tri-state (`full` / `partial` / `none`); >5% missing
  windows triggers a loud `[FUNDING: PARTIAL COVERAGE]` report banner
  (PnL optimistic for holds in the uncovered ranges), mirroring the OI
  under-seed disclosure posture.
- `liq_guard_skips_funding_depleted` — count of times the liquidation-halt
  wallet-balance guard skipped because funding alone drove WB to zero (a
  blind spot: the real account was likely liquidated while this backtest
  rides on).

**Scope:** native lane (`nautilus_trade_fill`) backtest ONLY. The compat lane
(`TradeSimulator`) and live/paper/testnet/real do NOT model funding — the
real venue charges it directly on those paths; only the backtest needs a
model. `pnl_gross` stays price-only by construction (funding is netted back
out); `accrued_funding` is exported per-row for audit. See
`openspec/changes/archive/2026-07-12-nautilus-funding-settlement/design.md` for the
full derivation (sign convention, the structural exit-state discriminator,
the ADR-0008 conservative-ambiguity tie-breaker, and the ms/ns time-domain
contract).

### Liquidation Halt (bar-close v1, native lane only)

`nautilus_trade_fill` runs enforce a **maintenance-margin liquidation halt**
on every 5m bar: after the bar's normal SL/TP/condition exit loop runs, if a
position remains open AND the bar's worst-case intrabar price (`bar.low` for
LONG, `bar.high` for SHORT — a documented **last-price proxy**, no mark-price
series exists in the backtester) breached the position's cross-margin
liquidation price, the position is force-closed at that price
(`exit_reason="liquidation"`).

This is a **best-effort conservative bar-close model**, NOT a full intrabar
`SimulatedExchange` liquidation-order rewrite (that is a deferred fast-follow
— see `openspec/changes/archive/2026-07-12-nautilus-liquidation-halt/design.md`). It
reliably catches the case where the worst price breaches the liquidation
price and the position survives the bar via no exit path. Two residual
intrabar-ordering cases it cannot fully resolve — a TP filling right after a
liquidation-level breach ("TP-escape"), and a same-bar entry dipping through
and recovering — can contribute to the `breach_but_escaped` counter when an
eligible snapshot exists. That counter is best-effort disclosure, not complete
intrabar coverage. See [when to improve the model](LIQUIDATION_MODEL_TRIAGE.md).

Key report fields:

- `liquidation_halts` (metrics.json) — count of forced liquidation closes
  this run. This is the authoritative "a halt occurred" signal, NOT the
  depletion `liquidated` flag (a cross liquidation leaves residual account
  equity above zero, so `liquidated` can stay `False` even with
  `liquidation_halts > 0`).
- `breach_but_escaped` (metrics.json + printed report) — observed bars where an
  available pre-exit `on_bar` liquidation snapshot was breached by the bar range,
  but the halt did not fire. It is metric-only, with no ledger effect. **Zero is
  not proof that no intrabar liquidation was missed**: a position already closed
  before snapshot capture can leave no snapshot. A positive count is not proof of
  a missed liquidation either (for example, a pre-entry extreme or an earlier
  protective exit). Audit event order rather than using this count alone to
  accept/reject strategies or adjust PnL.
- `liquidation_modeled` — `True` when the halt path was actually enabled for
  a native run (was previously hardcoded `False`).

The MMR tier table (`backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json`)
is a versioned, auditable copy of Binance's published BTCUSDT USDT-M
schedule — **was live-verified on 2026-09-02 (Rules Last Update Time:
2025/08/18 23:36); Binance can revise tiers, so recheck before trusting
high-leverage or large-notional results** (the file is flagged
`_verify_against_live_binance: false` following that verification). Scope:
native lane (`nautilus_trade_fill`) only; the compat lane (`TradeSimulator`)
has no halt yet (separate fast-follow, see the design's "Parity" section for
the wide-excursion parity-fixture exclusion note — now enforced
programmatically: a `--parity-report` run whose native lane fired a
liquidation halt is EXCLUDED from strict trade_count/win_rate parity, not
silently scored against it).

**Liquidation exit-cost disclosure (v1):** the force-close fill's fee is
modeled as the plain taker fee (same rate as a normal market exit) —
Binance's separate, typically higher liquidation-clearance fee is NOT
modeled, so residual post-halt equity is slightly optimistic. Modeling the
real clearance fee is a follow-up.

**Liquidation fill-price disclosure (fill-fidelity R4, KNOWN OPTIMISM):** the
liquidation-synthetic close books the exit at EXACTLY the computed `liq`
price (`backend_nautilus/backtest/margin_tiers.py`), and that exit leg is
also **EXEMPT from the post-hoc execution haircut** (`execution_haircut`/
`execution_haircut_per_trade` in `backend_nautilus/backtest/metrics.py`
charge only the entry-side cost for a `native_liquidation_synthetic` row —
same treatment as an EOD-synthetic row, see "Liquidation-Price Haircut
Exemption" in that module's docstring). A real forced liquidation on Binance
fills WORSE than the computed `liq` price (queue/impact through the book
during a cascade) and Binance charges a separate, typically higher
liquidation-clearance fee (see the fee disclosure just above) — so both the
fill price AND the cost model are optimistic on a liquidation exit, compounding
in the same direction. Stacks with the MMR-table caveat below: a stale
`liq` price feeding an exempt, best-case fill remains a source of
optimism for any run where `liquidation_halts > 0`.

**OWNER-TASK checklist before trusting liquidation-influenced results at
high leverage / large notional:**

- [ ] Recheck `backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json`
  against the live Binance USDT-M maintenance-margin tier schedule. The
  committed table was live-verified on 2026-09-02 against rules timestamped
  2025/08/18 23:36; Binance can revise tiers.
- [ ] Do not promote a strategy off a run with `liquidation_halts > 0` until
  the current Binance MMR schedule matches the committed table; it directly
  drives the force-close price used above.

---

### Raw-L2 research provider

Add `--depth-provider cryptohftdata` to a standalone Replay Nautilus run
with a raw-L2 actor (Lab API: `"depth_provider": "cryptohftdata"`). It reads
the separate BTCUSDT archive for 2026-06-17 through 2026-12-13 UTC (180
days) without falling back to the recorder. Ticks, klines, OI and bucketed
depth still follow their normal paths. CryptoHFTData is research/backtest
only: the CLI summary, report, and Lab launch/status/list responses identify
the source as uncertified. These runs are never `VALIDATED` and cannot be
loaded by fidelity-requiring robustness analysis. Omission preserves the
existing source and adds no provenance field. Explicit `live` chooses
repository `data/` for raw L2 and labels it `native` (recorder source,
not certification). Fidelity-requiring robustness analysis also refuses an
explicit `live` selection. Select only once. With an explicit provider, keep
`--output` outside the historical root and `data/btcusdt/depth_l2_raw`.
Other locations (such as `data/replay-results`) are allowed. Omitting the
selector preserves existing output handling.
See [raw-L2 Replay](NAUTILUS_RAW_DEPTH_REPLAY.md#select-the-separate-cryptohftdata-history)
for the example and scope.

#### Optional live-like depth

On raw-L2 Replay, add `--l2-depth-profile live-like --l2-depth-levels 2000`
(Lab: `"depth_profile": "live-like", "depth_levels": 2000`) with an explicit
depth provider. The cap applies to each side, retaining levels nearest the
touch before raw-L2 actors see the book. This approximates live depth; it is
not live-equivalent. Results and Lab run metadata show
`depth live-like top-N (approximation)`, alongside any CryptoHFTData
uncertified label. Live-like results stay `WARNING` / `EXPERIMENTAL` and
non-promotable. The default `full` leaves the book and existing artifacts
unchanged when the flags are omitted.

Explicit depth selectors (including an explicit `full` profile) are rejected
in Cribado, parity comparisons, and bound or Generator-associated Replay.

#### Intrabar raw-L2 book view (S14)

In Replay `evaluation.mode: interval` / `on_change` with raw-L2 actors, the
full loaded book is projected before any raw-L2 actor sees it to the N nearest
touch levels per side (highest bids / lowest asks). One shared implementation
(`backend_nautilus/indicators/depth/book_view.py`) and one shared default
(`500` levels per side; `--l2-depth-levels N`, 1–100000, same option/name in
Replay and live) are used by both lanes. The view is declared in
`metrics.json` as `raw_l2_book_view` (`levels_per_side`, `default_levels`,
`selection: nearest_touch`), and in the live session snapshot `depth_feed.book_view`.
`bar_close` Replay keeps its existing feed; existing `--l2-depth-profile
live-like` behavior and labels are unchanged. Live storage follows the session:
raw-only intrabar keeps `4 * N` levels/side; any bucketed actor keeps the
`$4,000`/side price band (`20 * $100` buckets + `$2,000` margin, monotonic
per-side extreme-touch anchor so leaving-side levels survive a normal move,
100,000-level/side pathological safety cap; bounded by price not level count);
`bar_close` stays unbounded. Bucketed depth keys stay blocked for entries
(`bucketed_warming_up`, progress in `bucketed_warmup`) until both sides show 20
non-empty buckets and 300 s of valid-book exchange time since seed/reseed;
`dom_mid_price` is exempt and raw-only strategies are not blocked. At coverage
completion windowed history restarts from the complete book and stacking keys
wait another 300 s (`bucketed_window_warming_up`), for 600 s total for the
stacking family (DOM/walls/exhaustion 300 s). `status()` is read-only. See
[raw-L2 Replay](NAUTILUS_RAW_DEPTH_REPLAY.md#shared-intrabar-book-view-raw-l2)
for actor thresholds, coverage criterion, live storage/seed limits, cost and
parity measurements.
They are not Campaign inputs: Campaign action bodies and CLI parsers reject
unknown controls (the sensitivity wrapper forwards extra arguments to the
robustness CLI, which rejects these flags). Generator's strict LLM and
milestone request schemas reject these fields; the older `/run` (AUTO) and
`/run-manual` request schemas ignore unknown top-level fields, including
`depth_provider`, `depth_profile`, and `depth_levels`. Those fields do not
select an archive or a profile in Generator. Maker settings do not change
any of these restrictions.

## Output Files

After a run, the output directory contains:

| File | Description |
|---|---|
| `trades.json` | All simulated trades as JSON array (entry/exit time, price, PnL, exit reason, etc.) |
| `metrics.json` | Full metrics dict (win rate, profit factor, max drawdown, Sharpe, by exit reason, by market mode, ...) |
| `equity.json` | Equity curve points (trade-by-trade: equity, peak, drawdown_pct) |
| `report.txt` | Human-readable summary report |

### Maker execution metrics

For a maker-enabled Replay, `metrics.json` includes:

- `limit_entry` (only for LIMIT entries): order counts `submitted`, `filled`
  (at least one fill), `partially_filled` (received a partial fill, even if it
  later filled completely), `cancelled_on_timeout` (venue-confirmed
  cancellation, including partial remainders), `post_only_rejected`, and
  `ignored_signals_while_resting`. Pre-submission counters
  `invalid_price_rejected` (non-positive or outside instrument bounds),
  `invalid_stop_rejected` and `timeout_overflow_rejected` count LIMIT candidates,
  not venue-rejected orders. Order counts are not mutually exclusive.
- `limit_execution` (LIMIT entry or post-only TP): `maker_fill_count`,
  `taker_fill_count`, `maker_fees`, `taker_fees`, and
  `tp_post_only_fallbacks`. `by_leg` repeats the four count/fee fields for
  `entry`, `tp` (native TP1/TP2, including fallback), `sl` (native SL) and
  `other_exit` (e.g. a condition or bar-close exit). Counts are **fill events**,
  not orders or trades; fees are venue commissions in USDT. Rejected orders
  and synthetic closes are not fills. The actual liquidity side determines
  commission, regardless of which order type was intended.

### Execution-quality metrics (native runs only)

Beyond the classic PnL/WR/Sharpe block, native (`nautilus_trade_fill`) runs add microstructure-execution metrics that tell you whether the strategy is faithful to its thesis and how it actually fills:

- **ATIT (Average Time in Trade)** — `avg_duration_seconds` + `median_duration_seconds` (and winner/loser splits). A median far below the mean is a tell that the strategy captures delayed momentum on a few long holds rather than the short-horizon flow it claims.
- **`execution_quality`** block (in `metrics.json`, only when native fills produced intended-vs-filled prices):
  - `avg_entry_slippage_bps` / `avg_exit_slippage_bps` / `avg_roundtrip_slippage_bps` — **direction-aware adverse slippage** in basis points (positive = worse for the trade). This is the honest taker-side analogue of "fill rate" for standard MARKET entries: these orders cross the spread, so a literal passive fill rate there is ~100% and uninformative — realized slippage is what diverges between backtest and live. **This is NOT true of TP1/TP2 exits** (finding H1): with the default native bracket exits (ADR-0009) and the standard touch fill model, TP1/TP2 rest as reduce-only **LIMIT** orders that fill 100% on touch with **no queue-position model** (Nautilus default `prob_fill_on_limit=1.0`/`prob_slippage=0.0` when no `FillModel` is attached) — optimistic on the exit leg. This touch-fill optimism COMPOUNDS with the maker-fee model below (`--maker-fees-pct`): the same resting TP LIMIT that is assumed to fill 100% on touch (no queue, no chase) is *also* charged the cheaper MAKER fee — a real fill might instead not occur at all (queue position lost) or occur as a taker chase at a worse price with the taker fee, so the double optimism on TP legs is directional, not just additive. Mitigations: the `execution_haircut` block (`metrics.json`) — which applies ONLY to native (`nautilus_trade_fill`) runs, ONLY to the fitness/ranking keys `total_pnl_haircut`/`total_pnl_pct_haircut` (never the venue-faithful headline `total_pnl`), and is fully disabled when `--slippage-pct 0` — and the opt-in conservative FillModel (`--prob-fill-on-limit`/`--prob-slippage`, deterministic per `--fill-model-seed`; recorded in `metrics["fill_model"]`, `"default_certain_fill"` when unset) — stress-only diagnostics, never a promotion credential.
  - `worst_entry_slippage_bps` / `worst_exit_slippage_bps` — tail of the distribution.
  - `partial_exit_rate_pct` — share of trades that hit a partial (TP1) close.
- **`execution_haircut`** block (`metrics.json`, `BacktestMetrics.execution_haircut`) is **FLAT per exit leg** — the same `slippage_pct` bps cost is charged regardless of `exit_reason`. A market-triggered `stop_loss` (gap-through prone in fast markets) is costed IDENTICALLY to a passive `take_profit_1`/`take_profit_2` LIMIT touch, so SL-heavy strategies are under-costed relative to TP-heavy ones. TODO: replace the flat bps with a per-`exit_reason` bps table derived from the measured adverse-p95 (grouped by leg/exit type, now that the harness reports per-leg adverse percentiles above), with SL/stop-market expected to carry the worst (highest) bps of the group. **BLOCKED ON REAL FILL DATA (N=0):** neither the flat 2 bps default (`--slippage-pct`) nor a future per-`exit_reason` table can be calibrated to real numbers yet — `scripts/compare_fills_vs_backtest.py` has not been run against real paper/testnet fills. Do not invent bps values; wait for the measured adverse-p95.

#### Haircut-adjusted ranking metrics (fill-fidelity R4, native runs, `--slippage-pct > 0` only)

On top of the `execution_haircut` cost block above, native (`nautilus_trade_fill`) runs with
`--slippage-pct > 0` additively emit haircut-ADJUSTED analogues of the classic ratio metrics
in `metrics.json`:

- `profit_factor_haircut`, `win_rate_haircut`, `sharpe_ratio_haircut`, `sortino_ratio_haircut`
  — computed over the same scored-trade filter as the raw `profit_factor`/`win_rate`/
  `sharpe_ratio`/`sortino_ratio` (excludes EOD-synthetic + `pnl=None` rows; LIQ-synthetic rows
  stay scored), but with each trade's PnL reduced by its `haircut_cost_usdt` first.
- `total_pnl_haircut` / `total_pnl_pct_haircut` (pre-existing, R2) — same treatment applied to
  the headline PnL. The venue-faithful `total_pnl` / `total_pnl_pct` are NEVER mutated; the
  `_haircut` keys are additive, ranking-only.
- Each row in `trades.json` gets an additive `haircut_cost_usdt` field (the per-trade notional
  cost `BacktestMetrics.execution_haircut_per_trade` computed for that row).

**Who consumes the haircut-adjusted keys today:**

- The shared **Generator evaluator** (`backend/generator/fitness.py`) and iterator
  persistence (`backend/generator/llm_designer/iterator.py`) prefer
  `profit_factor_haircut`/`sharpe_ratio_haircut`/`sortino_ratio_haircut`/`total_pnl_haircut`
  when supplied, falling back to raw when absent. This is a metric-mapping capability,
  not evidence that current Fresh Replay finalists are ranked by that composite.
  The inspected production evaluator call is in Cribado (which emits no `_haircut`
  keys); its worker replaces financial pass/score with SCREENING evidence and zero score.
- **Familia A robustness** (bootstrap/Monte Carlo/DSR/PBO/what-if — see "Familia A" below)
  consumes every trade's PnL net of `haircut_cost_usdt` via a single accessor
  (`returns.adjusted_pnl_net`), so bootstrap CIs, Monte Carlo ruin probability, and DSR/PBO are
  now haircut-aware too.

> **Operational disposition of item 2:** withdrawn as a current Replay-selection or
> promotion blocker after tracing its actual callers. The mixed-basis diagnostic
> limitation remains; do not present it as a fully haircut-adjusted finalist score.
> Reopen before introducing that decisory use. This does not remove other economic
> gates or the separate WFO ratio-metric caveat. See
> [cost-basis verification and scope](REPLAY_FITNESS_COST_BASIS.md).

**DECLARED RESIDUAL (both consumers, intentional, bounded but OPTIMISTIC — corrected fill-fidelity R4):**
the **equity-curve** inputs — drawdown, stagnation score, and the return/DD denominator
in the Generator composite — stay RAW (non-haircut). The return/DD term has 30% weight;
anti-stagnation and anti-drawdown have 25% and 20%, respectively. This does not make the
whole score cost-consistent. Synthesizing a haircut-adjusted
equity curve was re-evaluated in fill-fidelity R4 and not implemented (the per-trade haircut cost
and the native ledger's equity snapshots don't align cleanly — a single trade with a TP1 partial
can produce more than one equity snapshot — without risking a wrong drawdown figure), so it
remains out of scope.

Earlier revisions of this note claimed this residual was "conservative, not optimistic." That
claim was mathematically wrong and has been corrected: with a non-decreasing cumulative haircut
cost `c(t)`, the true haircut-adjusted drawdown satisfies `DD_adj(t) >= DD_raw(t)` for every
prefix — i.e. the raw drawdown **understates** the true post-haircut drawdown, it never overstates
it. So the RAW-equity-curve terms (dd_score/stag_score/the ret_dd_ratio denominator) are
**optimistic**, not conservative, relative to a fully haircut-adjusted computation. They ARE
smaller than the pre-R4 numbers (the numerators became haircut-aware in WU2), which is
"conservative vs. the prior status quo" — but that is a different claim from "conservative in
absolute terms," and the residual optimism against the true haircut-adjusted curve is real,
bounded (haircut cost is small relative to notional in typical runs), and currently undisclosed
per-run (no `max_drawdown_pct_haircut` key is emitted).

> The legacy `native_avg_entry_fill_delta` / `native_avg_exit_fill_delta` (raw USD price deltas) are kept for back-compat but are sign-naive — they mix long/short adversity and cancel it out. Prefer the direction-aware bps block. These metrics do **not** apply to Cribado/screening (`SCREENING`) reports, which never claim execution fidelity.

For a native closed leg with multiple recorded fills on one exit order, the
exported `exit_price` and exit slippage deltas use that order's quantity-weighted
fill price when its recorded quantity matches the leg. This includes fills sharing
one timestamp and keeps partial legs separate. Single fills and cases without a
complete matching fill set retain the existing position-event fallback. Fees and
realized PnL remain the Nautilus ledger values; the export does not alter fills.
Haircut and Campaign Monte Carlo consume the exported price for exit notional.

### trades.json schema

```json
{
  "id": 1,
  "strategy_name": "05152026_diagnostic_vwap_tap_fidelity",
  "direction": "LONG",
  "entry_time": 1773148200000,
  "entry_price": 83512.34,
  "exit_time": 1773149700000,
  "exit_price": 83645.21,
  "exit_reason": "take_profit_2",
  "pnl_gross": 12.45,
  "pnl_net": 10.32,
  "pnl_pct": 2.06,
  "duration_seconds": 1500,
  "max_favorable": 14.8,
  "max_adverse": -2.1,
  "convergence_score": 3,
  "market_mode": "TRENDING_BULLISH",
  "position_size_usdt": 500.0,
  "leverage": 5,
  "is_partial": false
}
```

---

## Result Classification

Every `metrics.json` produced by a Nautilus backtest run carries metadata that classifies the result:

### Result classes

| Class | Meaning | When |
|---|---|---|
| `VALIDATED` | Edge-confidence grade, promotable. Fresh replay through Nautilus event ledger (`SimulatedExchange`), gates passed. | `nautilus_trade_fill` (default), `used_cache=False`, `gate_status=passed`, no `validation_status=WARNING`/missing days/truncated replay |
| `SCREENING` | Cache-screened candidate. Use for filtering, not final edge proof — never promotable. | Any cache path used (`used_cache=True`, e.g. `nautilus_native`) |
| `COMPAT` | Baseline/debug fills via `TradeSimulator` (ADR-2), never fidelity-grade — **never promotable**. | `compat_fixed_slippage` execution mode |
| `EXPERIMENTAL` | Native execution without confirmed gate pass, or with a caveat (approximated indicators, missing days, truncated replay). | `nautilus_trade_fill` with `gate_status` untested/failed, or `validation_status=WARNING`, or `days_missing` non-empty, or truncated replay |
| `BLOCKED` | Result prevented by gate failure, parity divergence, or an L2 request outside its authority-bound backtest scope. | Native parity divergence, or an invalid/out-of-scope `nautilus_l2_fill` request; an eligible L2 replay is `EXPERIMENTAL`. |

**Promotion note:** `record_fresh_promotion` (`backend/api/generator_routes.py`) hard-gates on `execution_mode=nautilus_trade_fill` AND `result_class=VALIDATED`. `COMPAT` and `SCREENING` results can never satisfy that gate — see `docs/STRATEGY_PROMOTION_WORKFLOW.md`.

### Additional metadata fields in `metrics.json`

| Field | Description |
|---|---|
| `result_class` | One of the five classes above |
| `gate_status` | `passed`, `failed`, or `untested` |
| `gate_metadata` | Full gate summary dict (env metadata, failed/untested gate names, warnings) |
| `cache_source` | `"none"` or `"nautilus_native"` |

### Gate summary environment metadata

The fidelity gate summary (`fidelity_gates_summary.json`) now includes:

- `python_executable` — which Python ran the gates
- `python_version` — Python version string
- `nautilus_trader_available` — `true`/`false`
- `nautilus_trader_version` — e.g., `"1.231.0"` (if available)
- `generated_at_utc` — ISO 8601 timestamp
- `cwd` — working directory at gate run time

**Wrong-environment protection:** If the gate summary was produced by a Python without `nautilus_trader`, the backtest CLI treats it as `untested` (with a warning) instead of `failed`. This prevents a wrong-Python gate run from blocking native execution.

## Cache Modes and Trust Semantics

### Rebuild Rust del caché — 2026-12-06/08

Rebuild de Cribado con los 27 slots de `RTB_NATIVE_ENGINE`, master `ba8d3cca`/`917ccf40` y NautilusTrader 1.231: `code_hash=c8a6bfa8ef1f62c8`, `actor_plan_hash=5f49419e79e1b9be`. Rango 2026-01-01→2026-10-26 (299 días). Lab inicia por defecto con los 27 slots Rust (PR #324); construir con la misma selección, porque Python y Rust tienen distintos `code_hash`.

Con `RTB_NATIVE_ENGINE` configurado con los 27 slots, se ejecutó:

```text
scripts/build_cache_nautilus.py --from 2026-01-01 --to 2026-10-26 --chunk-days 60 --warmup-days 60 --warmup-before-from 0 --workers 5 --memory-pause-gib 6 --memory-resume-gib 10 --memory-pause-max-s 7200
```

El build inicial tardó 39.273 s (10,9 h), reprodujo 854.985.122 ticks incluyendo warmup y generó ~12 GB, sin errores. Fueron 5 chunks de 60 días (el último de 59), con 8,6–10,9 h por chunk; el de enero–abril, con el volumen de marzo, fue el más lento. RSS pico por worker: 1,4–3,3 GiB.

Faltaban los aggTrades locales de 2025-11-02..2025-12-31, por lo que el chunk 1 arrancó frío. Se descargaron de Binance Data Vision (60 días, 113.293.217 trades) y se reconstruyó el chunk 1 (2026-01-01..2026-03-01) con `--warmup-before-from 60 --force --workers 1`: 44.881 s (12,5 h), 244.618.176 ticks incluyendo warmup. En paralelo se resembró el chunk 2 (2026-03-02..2026-04-30) con los mismos flags: 43.140 s (12,0 h), 236.080.463 ticks; la semilla histórica de `trades_1D_*` lee hasta 138 días de aggTrades anteriores al inicio del chunk. Ambos pausaron una vez por memoria (18 y 30 min) y reanudaron. Los aggTrades locales cubren ahora 2025-11-02→2026-12-06 (400 días).

La verificación por contenido `check_nautilus_cache_coverage('2026-01-01','2026-10-26')` con Rust dio 0 días descubiertos; todos tienen `warmup_days_achieved=60` (chunk 1 desde 2025-11-02, chunk 2 desde 2026-01-01) y Lab ve cobertura completa. Con el mismo código, layout y datos reales de marzo, Python y Rust produjeron 576/576 snapshots bit-idénticos. Cribado vs fresh Replay Nautilus con Rust: `enginetest_c_rsi_long`, 1–4 de agosto, 53/53 entradas idénticas; `05142026_test_generator_manual_vah_position_only`, 14/14 con Replay calentado desde el 20 de julio. Tras verificar, se retiró el caché Python anterior `ccbd18b643bcba36` (300 archivos, 5,6 GB).

Para el próximo rebuild completo: mismo layout (5 workers × chunks de 60 días, warmup de 60 días) y `--warmup-before-from 60` solo si existen localmente los 60 días previos de aggTrades; presupuestar ~11 h de wall y ~17 GB de RAM total. Otro proceso usó RAM durante esta ejecución y provocó las pausas.

### Registro de instalación en Lab — 2026-11-27

El hash `ccbd18b643bcba36` de este registro histórico fue reemplazado y retirado el 2026-12-08.

Se instalaron 300 archivos diarios de Cribado BTCUSDT en `data/nautilus_indicator_cache/btcusdt_precise/`, del 2026-01-01 al 2026-10-27. Se verificó cada copia por SHA-256. El checkout `ba68cf0c` produjo el hash `ccbd18b643bcba36` con dos bloques de 150 días y 60 días de calentamiento por bloque.

Los 299 días con referencia `671fa38ee0a9f268` coincidieron snapshot por snapshot (timestamps, valores y `values_post_htf`); el 27 de octubre no tenía referencia. Los informes locales `final_compare_p1.json` y `final_compare_p2.json` quedaron en `cache-rebuild/results/rebuild_ba68cf0/`. Antes de retirar los archivos anteriores, el lector del checkout de Lab abrió el rango completo: `uncovered_dates: []` para el hash nuevo. Se retiraron únicamente los 299 archivos del hash reemplazado; quedaron intactos los 43 de otro hash. Esas copias de recuperación se eliminaron el 2026-12-09 al limpiar el disco: el caché quedó reemplazado dos veces (ver la sección del rebuild Rust). Después de la limpieza, el endpoint de Lab informó 300 días para el hash nuevo (`coverage_method=filename_estimate`).

Es evidencia histórica de paridad de indicadores, no de PnL ni de cobertura actual. Para comprobar cobertura en otro checkout, usar `check_nautilus_cache_coverage()` con su hash resuelto; el conteo por nombre no valida el contenido.

For DataFrame-backed cache production and fresh replay, aggTrades are grouped
into half-open bars: a trade exactly at the close belongs to the next bar.
A derived bar retains its close as `ts_event` but uses `ts_init = ts_event - 1ns`
to dispatch it before a boundary trade, independent of equal-time sort order.
The input aggTrades have millisecond precision. This also orders the bar before
other events at that exact timestamp; empirical live cross-stream ordering and
native fill parity at that instant are not established by this change. Existing
pre-converted catalogs retain their old timestamps and are not upgraded by this
change; old equal-timestamp catalogs do not acquire the new boundary ordering.
Catalog replay partitions bars by `ts_init` (and ticks by `ts_event`) to deliver
both old and new-format midnight closes exactly once across daily queries.

Liquidation cascade state expires against advancing tick or bar exchange time,
including intervals without new forceOrder events. Tick publication remains
throttled; Nautilus uses the bar timestamp at close. Legacy bar-close publication
uses the closed period start in milliseconds plus its timeframe duration.

| Operator choice | CLI | API `cache_mode` | UI label | Output `cache_source` | Default path | Result class | Trust |
|---|---|---|---|---|---|---|---|
| Fresh replay | no cache flags | `none` | `No cache (fresh replay)` | `none` / null | N/A | `VALIDATED` when gates pass | Validation path |
| Nautilus-native cache | `--use-nautilus-cache` | `nautilus_native` | `Nautilus-native cache (SCREENING only)` | `nautilus_native` | `data/nautilus_indicator_cache/btcusdt_precise` | `SCREENING` | Screening only; strict hard-fail on invalid/missing/stale cache |

Rules:

1. `cache_mode=nautilus_native` requires `execution_mode=compat_fixed_slippage`.
2. The legacy indicator-cache bridge has been removed entirely. `cache_mode='legacy'` and `use_indicator_cache=true` are REJECTED with HTTP 400 — they no longer map to anything.
3. Nautilus-native cache hard-fails on missing/stale/invalid requested cache. It does not silently fall back to fresh replay.
4. Fresh validation uses no cache flags and reports `cache_source=none` in `metrics.json` or null/no-cache provenance in API responses.

---

## Screening Benchmark Playbook

### Playbook rules

- Use the Nautilus venv Python explicitly.
- Cache-backed runs are `SCREENING` only.
- Do not compare cache modes without checking `result_class`, `cache_source`, and `cache_stats`.
- Finalists MUST be re-validated with a fresh Nautilus replay (no cache flags) before claiming edge.

### Batch evaluator speed targets (measured 2026-06-09)

> Measured on: Python 3.14.3, nautilus_trader 1.227.0, 32-core machine, 20 strategies, 2-day contiguous cache range (2026-03-10 to 2026-03-11).
> `code_hash=f034738db98605da`, `actor_plan_hash=8d86d73c6ce78fa5`.
> All results: `result_class=SCREENING`. Cache format: `YYYY-MM-DD__SYMBOL__code__plan__mode.pkl.gz`.

| Cell | N strategies | N days | Wall time (s) | Amortized (s/strat/day) | Notes |
|------|-------------|--------|--------------|------------------------|-------|
| 1x1d | 1 | 1 | 0.71 | 0.71 | Cold cache, fixed YAML-load overhead dominates |
| 1x2d | 1 | 2 | 0.20 | 0.10 | Second day benefits from OS page-cache hit |
| 10x2d | 10 | 2 | 0.67 | 0.033 | Snapshot-outer amortization clearly visible |
| 20x2d | 20 | 2 | 1.22 | 0.031 | Max-strategy cell (all 20 available strategies) |

**Determinism**: PASS — two sequential runs of the same cell produce bit-identical metrics hashes (`1fef5cf4a1a4f505`).

**Speedup vs fresh replay**: cache batch (1×1d) = 0.71s vs fresh Nautilus replay with `--max-ticks=10000` = 5.85s → **8.2× speedup** at limited tick count (includes ~3-4s subprocess startup).  Full-day fresh replay processes ~500K-2M ticks; the practical speedup for screening is substantially higher.

#### Item 6: 100 × 30 measured in serial (2026-11-28)

| Workload | Median wall time | Peak process memory |
|----------|-----------------:|--------------------:|
| 100 strategies, BTCUSDT 2026-08-03 through 2026-09-01 | **283.67 s** | **1.03 GiB** |

All three passes completed the same 100 strategies, produced identical metrics, and
left the installed cache (`ccbd18b643bcba36`) and strategy files unchanged. The
older 100 × 2 preliminary run measured 12.89 s, but neither result establishes a
latency SLA or measures cold-disk or parallel performance. See the
[measurement, profile and limits](PERFORMANCE_BENCHMARK_STATUS.md).

#### Notes on amortization

- The 1×1d cell is the worst case: single strategy, single day, cold cache.  Fixed costs (YAML load, context build, cache I/O) dominate.
- As N increases (10×, 20×), amortized cost drops to ~0.03 s/strat/day because snapshots are decoded once and fed to all N contexts (snapshot-outer loop, ADR-1).
- Sub-linear scaling: 20× run is only 1.7× slower than 10× run despite 2× strategies — decode amortization working correctly.

#### Running the benchmark harness

```bash
# Default: run all available cells + speedup vs fresh replay
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
  scripts/benchmark_nautilus_cache.py \
  [--json-out results/benchmark.json] \
  [--skip-fresh-replay]

# Re-run after rebuilding cache to get updated targets
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
  scripts/build_cache_nautilus.py --from 2026-03-10 --to 2026-03-12 --warmup-days 0
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
  scripts/benchmark_nautilus_cache.py --json-out results/benchmark.json
```

#### Cribado batch parallelism (`workers` / `cribado_workers` / `CRIBADO_BATCH_WORKERS`)

The Cribado batch evaluator (`backend_nautilus/backtest/nautilus_cache_evaluator.py::batch_evaluate_from_nautilus_cache`)
has a strategy-partitioned parallel wrapper, `backend_nautilus/backtest/nautilus_cache_parallel.py::batch_evaluate_parallel`
(design: `docs/CRIBADO_BATCH_PARALLEL_DESIGN.md`). It fans `strategy_names` out across a
`multiprocessing.Pool`, each worker running the unchanged serial function on a contiguous
sublist, then reassembles results in the original input order — **bit-identical** to the
serial function by construction, guarded by
`backend_nautilus/tests/test_cribado_batch_parallel_equivalence.py` (wired into
`scripts/run_fidelity_gates.py` as the `cribado_parallel_fidelity` gate, so it runs on every
PR, not just on demand).

`backend_nautilus/generator/nautilus_batch_worker.py` (the Generator's screening worker)
switches to `batch_evaluate_parallel` for any batch (no opt-in — this is the production
default). Its process count resolves in this order:

1. `config_json["cribado_workers"]` (per-run override from the Generator API/UI).
2. `CRIBADO_BATCH_WORKERS` env var (process-level default, same convention as the other
   `DEPTH_L2_RAW_*`/`BACKEND_*_WAIT_S` process env vars documented in `CLAUDE.md` — **not**
   read from `.env`).
3. `batch_evaluate_parallel`'s own default: `min(8, os.cpu_count() or 4)`.

`workers=1`, or a batch smaller than the serial-fallback threshold (default `2 * workers`),
always takes the serial fast-path — no `Pool` is spawned, and no parallelism-related
divergence risk exists for small batches.

### 1. Fidelity gates

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
  scripts/run_fidelity_gates.py
```

Expected:

- Exit code `0`.
- `fidelity_gates_summary.json` written.
- `GATE_PASS all`.
- `nautilus_trader_available=true`.

### 2. Native cache build dry-run

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
  scripts/build_cache_nautilus.py \
  --from 2026-03-10 --to 2026-03-12 \
  --chunk-days 3 --warmup-days 0 \
  --dry-run
```

Expected:

- Shows cache path `data/nautilus_indicator_cache/btcusdt_precise`.
- Shows validation key fields including `symbol`, `execution_mode`, `code_hash`, and `actor_plan_hash`.
- Creates no cache files.

### 2.1 Discover current hash and cache coverage

Historical evidence recorded on 2026-08-16 covered **181/181 days** from
**2026-01-01 through 2026-06-30**, with 327,890,966 source ticks and
`code_hash=bbd2bf3d1d5e3d20` (Engram observation `#4387`). That record is evidence for
that run only. During the 2026-08-25 audit, the local cache directory contained no
artifacts and no build/status report, so current availability MUST be discovered rather
than inferred from the historical record.

Compute the hash from the current checkout:

```bash
python -B -c "from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus; print(_compute_hash_for_backend_nautilus())"
```

Load and validate the requested content range:

```bash
python -B -c "from backend_nautilus.backtest.cache import check_nautilus_cache_coverage; r=check_nautilus_cache_coverage('2026-01-01','2026-06-30'); print('code_hash:', r.resolved_context.code_hash); print('uncovered_dates:', r.uncovered_dates); print('build_command:', r.build_command)"
```

This second command is the correctness gate: it loads cache content and rejects stale,
corrupt, or dead-but-readable days. `GET /api/cache/nautilus-status` intentionally uses a
faster filename scan and returns `coverage_method=filename_estimate`. Treat that endpoint
as an estimate for UI discovery, not as content-verified coverage.

### 3. Native cache build for screening

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
  scripts/build_cache_nautilus.py \
  --from 2026-03-10 --to 2026-03-12 \
  --chunk-days 3 --warmup-days 0
```

Expected:

- Cache artifacts written under `data/nautilus_indicator_cache/btcusdt_precise`.
- Output prints validation key.
- Cache uses `compat_fixed_slippage` and the full canonical actor plan unless a later supported variant is documented.

**From UI (PR2):** In Generator page → CachePanel there is a "Nautilus Cache Build (SCREENING only)" section. It calls `POST /api/cache/build-nautilus` (with date_from/to, chunk_days, warmup_days, workers) and polls the shared `/api/cache/jobs` + `/jobs/{id}` (log tail + cancel). Coverage status comes from `GET /api/cache/nautilus-status?date_from=...&date_to=...`; this is a filename estimate labeled `coverage_method=filename_estimate`, not the content-loading result from `check_nautilus_cache_coverage()`. The Generator build preflight performs the stricter content check. Use this flow for Generator mass-batch SCREENING (`use_nautilus=true`).

**From UI (PR3):** In Generator ResultsTable (per-run strategies list), rows with `result_class=SCREENING` (nautilus_native cache mass-batch) now show a "Validate fresh" button. It reuses the canonical `/api/nautilus/backtest/run` launch (with `cache_mode: "none"`, `execution_mode: "nautilus_trade_fill"`, inline yaml from the screening record + dates/capital from the generator run detail) to produce a fresh replay. On success it records lineage (promoted_to_nautilus_run_id) via generator promote mark (stored in the screening strat's fitness_json for audit). Always follow up in the Nautilus panel: only `result_class=VALIDATED` + `cache_source=none` + gates passed is promotable per the ladder. This is the required SCREENING→VALIDATED step — never promote cache results directly.

The build produces valid `nautilus_native` cache entries consumable by `--use-nautilus-cache` (or the pre-flight gate in Generator dispatch). Always validate finalists with fresh replay (no cache flags).

**Optional post-build parity canary (`--verify-parity`, JD-A-R5 M1b):** by default the build above runs NO fidelity verification at all (a loud `[WARNING]` prints at build start when this flag is absent). The BLIND `spot_check` gate (snapshot-vs-snapshot — blind to evaluator-lane bugs, see `cache_verify.py`'s module docstring) is NOT always-on either — it is a separate opt-in `--spot-check` flag on `scripts/build_cache_range_driver.py`, itself default OFF. The range driver DOES forward `--verify-parity`, repeated `--verify-parity-strategy` values, and `--allow-vacuous` to its child build when explicitly enabled; all remain OFF by default. To certify a build against the REAL signal-parity gate (`compare_entry_times`, which drives a genuine fresh `BacktestEngine` replay per canary strategy and compares actual booked entries), pass `--verify-parity`:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
  scripts/build_cache_nautilus.py \
  --from 2026-03-10 --to 2026-03-12 \
  --chunk-days 3 --warmup-days 0 \
  --verify-parity
```

- **Default OFF.** `compare_entry_times` is comparatively slow (a real fresh engine replay per canary strategy) — do not force it on every routine build.
- Runs against the LAST requested day of THIS run (the day just built).
- Canary strategy set defaults to a small built-in list (currently `05152026_diagnostic_vwap_tap_fidelity`); override with one or more `--verify-parity-strategy NAME` flags (repeatable).
- On ANY canary mismatch, the build exits non-zero with a `SignalParityError` message naming the diverging strategy/ies and their `only_in_cache`/`only_in_fresh` entry timestamps — the cache artifacts already written are NOT deleted (only the exit code signals the failure; investigate before trusting the range).

### 3.1 Operator-controlled 90-day batches

`--range-days 90 --chunk-days 30` is aligned; a final shorter range is retained.
Use `--pause-after-range` to attempt only one uncached range per invocation.
Valid completed markers **and their day artifacts** are checked and skipped without
consuming that allowance. Repeating the same command advances to the next pending range.
A verified success with more ranges left reports `Paused`, exits 0 and writes
`phase=paused`/`ranges_pending`; it does not claim the whole requested span is complete.
Child/verification failure reports failure, exits nonzero and stops in pause mode.
Without the flag, existing unbounded processing and failure handling are unchanged.

The first range still defaults to cold (`--warmup-before-from 0`). Explicitly request
`--warmup-before-from 60` when its preceding 60 days of inputs are available; later ranges
retain `--warmup-days 60`. Child arguments and marker provenance use the same prefix.
Changing warmup/chunk knobs invalidates incompatible markers; do not change them to
force reuse. Pause control itself does not change the native indicator code hash.

Planning example only — **not build authorization**; replace paths only after input/runtime
preflight. Neither parity nor spot-check is enabled implicitly:

```bash
.venv-nautilus/Scripts/python.exe scripts/build_cache_range_driver.py \
  --from 2026-01-01 --to 2026-10-31 --range-days 90 --chunk-days 30 \
  --warmup-days 60 --warmup-before-from 60 --pause-after-range --workers 1 \
  --data-dir "VALIDATED_DATA_ROOT" --cache-dir "NEW_CACHE_ROOT"
```

The 304 target days split into Jan 1–Mar 31 (90), Apr 1–Jun 29 (90),
Jun 30–Sep 27 (90), and Sep 28–Oct 31 (34). No `--allow-unaligned` is needed
for this 90/30 stride. The first 60-day prefix is Nov 2–Dec 31, 2025.
This recipe does **not** establish annual source coverage: the separately recorded
Oct 28 raw-data gap and OI/Net/feed limitations must
be resolved or explicitly scoped before an actual build. Incomplete chunks resume
from their per-day state checkpoint (§3.2); without a usable checkpoint they replay
warmup.

### 3.2 Per-day state checkpoints and memory backpressure (`build_cache_nautilus.py`)

**Why.** A chunk is replayed continuously (60 warmup days + N saved days) by one
engine. Before this feature every bit of accumulated indicator state lived only in
RAM, so any interruption (RAM guard, power loss, crash) threw the whole chunk away,
warmup included — a 24-hour build was lost that way on 2026-11-10 with zero days
saved. Checkpoints bound that loss to **one simulated day**.

**What is written.** After every successfully replayed day (warmup included) the
builder writes `<cache-dir>/_checkpoints/<chunk_start>__<chunk_end>.ckpt`
atomically (temp + fsync + `os.replace`). It contains the Python state of every
canonical actor (`actor.__dict__`: calculators, histories, throttles), the snapshot
actor, the registry store, the next day index, the chunk counters and the exact
build context (`code_hash`, `actor_plan_hash`, `execution_mode`,
`engine_order_hash`, symbol, chunk day list, warmup count, `save_from`,
`cache_dir`), plus a SHA-256 of the state bytes. No hashed producer file is
touched: restore is injected by an additive `RestoreActor` registered last (so it
runs after every actor's own `on_start` seeding), exactly like `BarSnapshotActor`
is additive. The cache key and `engine_order_hash` are unchanged.

**Resume.** Re-running the *same* chunk command finds the checkpoint, prints
`[checkpoint] RESUME ...`, builds a fresh engine and fresh actors, restores the
state and continues from the next day. Days saved before the interruption are kept
and not rewritten. Proof: `backend_nautilus/tests/test_state_checkpoint_roundtrip.py`
kills a build inside day 4 of a 4-day chunk, resumes, and asserts the artifacts are
identical (every snapshot timestamp, every registry value, metadata) to an
uninterrupted build on the real engine with all 27 actors. That is the guarantee:
same data + same code ⇒ same artifacts; it is not a claim about Nautilus internals
beyond what the round-trip exercises.

**Refusal (fail-closed).** A checkpoint whose context differs in any field, whose
SHA-256 does not match, or whose file is truncated/corrupt is **refused**: the
builder prints `[checkpoint] REFUSED <file>: <exact reason>`, renames it to
`*.stale` (never deletes it) and starts the chunk fresh. A completed chunk deletes
its own checkpoint. `--no-checkpoint` disables the feature; `--checkpoint-dir`
relocates it.

**Cost.** One checkpoint per simulated day: seconds of pickling versus roughly an
hour of replay per day of real data. It does not change tick processing.

**Memory backpressure (opt-in).** `--memory-pause-gib P --memory-resume-gib R`
(`R >= P`) checks available RAM **before** reading the next day's parquet — i.e.
before the DataFrame, the stable sort and the tick conversion allocate anything. If
available RAM is below `P`, the builder prints `[memory] PAUSED ...` and polls
every `--memory-poll-s` (15 s) until it is at or above `R` (hysteresis), then prints
`[memory] RESUMED ...`. If the pause exceeds `--memory-pause-max-s` (3600 s) the
chunk aborts with a clear error; the checkpoint written at the start of that
iteration is already complete, so the loss is bounded by one day. Defaults are `0`
(disabled): behaviour is unchanged unless the flags are passed. A pause holds the
engine's memory — it protects against *transient* pressure; it is not a reserved
quota and does not survive a power cut (the checkpoint does).

```bash
.venv-nautilus/Scripts/python.exe scripts/build_cache_nautilus.py \
  --from 2026-01-01 --to 2026-05-30 --chunk-days 150 --warmup-days 60 \
  --warmup-before-from 60 --workers 1 \
  --memory-pause-gib 6 --memory-resume-gib 10 --memory-pause-max-s 7200 \
  --data-dir "VALIDATED_DATA_ROOT" --cache-dir "NEW_CACHE_ROOT"
# interrupted? run the SAME command again → resumes from the last completed day
```

With resume in place, large chunks stop being risky, and they are much cheaper:
for the 300-day 2026 window, seven 45-day chunks replay 1.16 B ticks (60 % of it
repeated warmup) while two 150-day chunks replay 0.65 B. Those are sealed-input
tick counts, not measured wall time.

### 3.3 What each chunk seeds before replay (and what stays honest-None)

Every chunk starts a fresh engine, so any state that depends on history before
the chunk start must be seeded from closed data or it differs from live. Seeded
from closed klines strictly before the chunk start (issues #269/#270):

- **Price levels**: current and previous calendar day/week/month/quarter/
  half/year (previous only when every day is present).
- **Volume profile 4h/1D/1W**: the current calendar bar from closed 1m klines
  (never a rolling tail or the forming bar).
- **Volume profile 1M/6M/1Y**: 720×1h / 180×1d / 365×1d closed bars, refreshed
  at every UTC daily close during replay (same cadence as the legacy engine).
- **Naked VPOCs** (VolumeProfile 4h/daily/weekly; Footprint 5m..1D):
  reconstructed from closed 1m klines with each tracker's own order of
  operations (touches, then add with caps). **Approximation** at 1-minute
  resolution versus the live trade-by-trade tracker.
- **CVD / Delta / active Footprint bar**: only 1m rows and timeframe bars that
  closed before the replay start (`open_time + period <= start`); the forming
  4h/1D candle is never seeded, even when the first tick comes after midnight.
- **Trade counts** (trade activity 5m..1D): from pre-start **aggTrade** files
  (row counts per closed day, timestamps for bounded intraday history) — never
  from kline `trades`, which count individual executions (~2.3-2.4x aggTrades).
  Missing days leave a shorter history. The legacy engine no longer seeds
  counts: after a backend restart the averages/percentiles/regime stay `None`
  until enough stream bars accumulate (e.g. 31 daily bars for 1D).

**VPIN** is not seeded: its 50-BTC volume buckets restart at each UTC day
(sim-time), keeping closed-bucket history, so a chunk started on another day
publishes identical VPIN after the shared day boundary once 550 buckets
(~27,500 BTC, typically a few hours) closed. Legacy has no VPIN.

Known honest limitations (published as `None` until converged, never biased):
EMA200/EMA50 1D, MACD/ADX 1D, EMA200 4h and changepoint 1D need more than the
60-day warmup (ADR-0012); OI history is unavailable before 2026-02-13;
`trade_velocity_bucket_count` is a since-start counter. The 6M/1Y kline profiles
bin daily typical prices into $10 buckets, so their VPOC is effectively the
highest-volume day (same in live and backtest).

### 4. Native cache evaluation (`SCREENING`)

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-12 \
  --execution-mode compat_fixed_slippage \
  --use-nautilus-cache
```

Expected:

- Exit code `0` only if all requested cache days are present and valid.
- `metrics.json` includes `result_class=SCREENING` and `cache_source=nautilus_native`.
- `cache_stats` includes requested dates, validated dates, cache directory, code hash, actor plan hash, execution mode, `validation_status=valid`, and `result_usage=SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED`.
- Missing, stale, or invalid native cache hard-fails instead of silently falling back.

### 5. Fresh compat replay (`COMPAT` baseline — not promotable)

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-10 \
  --execution-mode compat_fixed_slippage \
  --max-ticks 10000
```

Expected:

- No cache flags.
- `result_class=COMPAT` (per ADR-2, `compat_fixed_slippage` fills via `TradeSimulator`
  are never classified `VALIDATED` — see `_classify_result` in
  `scripts/run_backtest_nautilus.py`).
- `cache_source=none` in `metrics.json` or null/no-cache provenance in API response.
- Debug/baseline lane only; NOT promotable evidence and not final proof of native
  paper/live parity — only a fresh `nautilus_trade_fill` run with `result_class=VALIDATED`
  is promotable (see `docs/STRATEGY_PROMOTION_WORKFLOW.md`).

### 6. Fresh native replay (`VALIDATED` or `EXPERIMENTAL` depending gates)

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-10 \
  --execution-mode nautilus_trade_fill \
  --force-native \
  --max-ticks 10000 \
  --parity-report
```

Expected:

- No cache flags.
- `cache_source=none`.
- `native_fills_count >= 1` when trades occur.
- `result_class=VALIDATED` if gates passed, otherwise `EXPERIMENTAL` for untested gates; failed gates should block.

The `--parity-report` compat baseline replays the full inclusive UTC `--from` to
`--to` window, including preroll. Its timeout is `max(3600, 600 × replay days)`
seconds (21 days: 12,600 seconds). Set the process environment variable
`RTB_PARITY_BASELINE_TIMEOUT_S` to a positive finite number of seconds to override
that budget; invalid values are ignored with a warning. The selected timeout is
logged. On timeout, `subprocess.run` kills and waits for its direct child, and the
baseline is reported as failed, not passed; the existing parity gate remains
fail-closed. Host load can still require a larger operator-set budget.

### 7. Determinism and parity gates

Quick/cache gate:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_cache_contract.py \
  backend_nautilus/tests/test_cache_parity.py::test_cache_roundtrip_preserves_snapshots_with_strict_tolerance \
  backend_nautilus/tests/test_cache_parity.py::test_cache_reader_matches_fresh_snapshot_replay_at_1e10 \
  backend_nautilus/tests/test_determinism_nautilus_fill.py \
  -q --tb=short
```

Long/on-demand gate:

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_backtest_determinism.py -q --tb=short
```

Expected:

- Long determinism is separate from the quick benchmark loop.
- Prior local durations may be useful observations, but they are not acceptance targets.

---

## Replay-Parity Verification

**Manual operator step — requires an active live paper session (live WebSocket data). Not a CI check.**

The CI gate `backend_nautilus/tests/test_paper_parity.py` proves the comparison logic and replay determinism on a synthetic fixture. This operator run is the only step that proves a real live session and its replay agree.

### Steps

1. **Run a paper session** via `scripts/run_live_nautilus.py`:

   ```bash
   C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
       scripts/run_live_nautilus.py --strategy <strategy_name>
   ```

   The `LiveTradeRecorder` side-car captures live TradeTicks to:
   ```
   data/live_capture/<SESSION>/btcusdt/aggTrades/YYYY-MM-DD.parquet
   ```
   This path is **separate from** `data/btcusdt/aggTrades/` (canonical real history). It is never clobbered.

2. **Replay that capture** through the backtester, pointing `--data-dir` at the live-capture session:

   ```bash
   C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
       scripts/run_backtest_nautilus.py \
       --data-dir data/live_capture/<SESSION> \
       --from <YYYY-MM-DD> --to <YYYY-MM-DD> \
       --strategy <same_strategy_name>
   ```

   > **Seeded-indicator caveat:** The live-capture session directory contains **only** the captured aggTrades.
   > Actors that require historical seed data (VWAP, CVD, BarStats, VolumeProfile, OI) will start
   > **zero-seeded** in replay if no klines/OI data is present, producing structurally different decisions
   > from the live session — a false divergence (or false parity) that hides real bugs.
   >
   > To verify a **real strategy** that depends on seeded indicators, ensure the session date's klines
   > and OI history are also available under `--data-dir` (e.g. copy or symlink
   > `data/btcusdt/klines_1m/` and `data/btcusdt/oi_history/` into
   > `data/live_capture/<SESSION>/btcusdt/`, or point `--data-dir` at a directory that already has both).
   >
   > The synthetic CI gate (`parity_test.yaml`) uses only `ohlcv_close` and avoids seeded indicators
   > deliberately — it sidesteps this issue. Real-strategy operator parity does **not**.

3. **Compare paper signals/orders/fills vs replay.** Parity is defined at bar granularity:

   | What | Rule |
   |---|---|
   | `trade_count` | **EXACT** — no extra or missing trades |
   | `direction` (LONG/SHORT) | **EXACT** per trade |
   | `exit_reason` | **EXACT** per trade |
   | `entry_bar` (5m bar index) | **±1 tolerance** — absorbs last-tick-of-bar boundary jitter only |
   | PnL / tick-level timestamps | **NOT compared** — live WS jitter is non-deterministic by design |

   A ≥2-bar shift, a flipped direction, or a different exit_reason is a real divergence and must be investigated.

### CI gate vs operator run

`backend_nautilus/tests/test_paper_parity.py` confirms:
- comparison logic is correct (structural assertions pass/fail as expected),
- replay is deterministic on a synthetic 200-tick fixture,
- the ±1 bar gate accepts a 1-bar boundary shift and **rejects** a 2-bar shift (`test_bar_window_plus_two_fails`).

The operator run above is the only path to prove real live session == replay.

---

## Latency Stress Sweep (promotion playbook)

The zero-latency baseline is **optimistic**: a signal fired at sim-time T submits
an order the `SimulatedExchange` matches at T, as if the wire had no delay and the
liquidity that triggered the signal were still resting. A scalping/intraday edge
that only survives at latency 0 is a mirage that dies on real fills. Before a
finalist goes to paper it MUST be stress-tested across realistic latencies.

The single knob is `--latency-ms` (see CLI Arguments). It attaches a Nautilus
`LatencyModel` to the **replay venue only** — it is **never** applied to the
Cribado cache-build venues, so screening throughput is untouched.

`scripts/latency_stress_sweep.py` automates the sweep: it re-runs one finalist over
one window across a list of base latencies (default `0,30,80` ms), all as fresh
native `nautilus_trade_fill` replays with **no cache**, then reports how the edge
degrades versus the zero-latency baseline.

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/latency_stress_sweep.py \
    --strategy <finalist_name> \
    --from YYYY-MM-DD --to YYYY-MM-DD \
    --latencies 0,30,80 \
    --capital 500
```

Properties:
- **Idempotent**: `--skip-existing` reuses a cell whose `metrics.json` already
  exists, so a baseline `nautilus_trade_fill` run can seed `lat_0/` and the sweep
  only runs the latency cells.
- **Fidelity guardrails baked in**: a cell that is not `result_class=VALIDATED`
  with `cache_source=none` and `gate_status=passed` is flagged as **NOT
  promotable** and never silently averaged into the verdict.
- **Crash-safe**: `summary.json` is rewritten after every cell, so an interrupted
  sweep keeps completed cells.

### Output

Under `results/latency_stress/<strategy>_<from>_<to>/`:

| File | Description |
|---|---|
| `lat_<ms>/metrics.json` | Per-cell raw backtester output (full metrics dict) |
| `summary.json` | Machine-readable degradation table + promotion verdict |
| `SUMMARY.md` | Human-readable degradation table + verdict |

### How to read it

Two tables: **absolute metrics** per latency, and **degradation vs the
zero-latency baseline** (ΔPnL in percentage points, PnL retention, Δwin-rate,
Δtrades, ΔSharpe, sign-flip flag). The verdict is judged at the **conservative
tier** (the run at/above 50 ms; with the default sweep that is 80 ms).

**Worked example** — `05142026_test_generator_manual_vah_position_only`,
2026-03-02→04 (a position-style thesis, ~378 s median hold):

| latency (ms) | trades | PnL % | win rate % | PF | Sharpe |
|---|---|---|---|---|---|
| 0 | 23 | 6.53 | 82.6 | 2.25 | 4.92 |
| 30 | 23 | 6.54 | 82.6 | 2.06 | 4.20 |
| 80 | 23 | 6.52 | 78.3 | 2.02 | 4.04 |

PnL retention at 80 ms is 99.8 % with no sign flip → **passes the latency gate**.
A second, structurally different strategy (`05142026_vah_daily_breakout_long`, a
RANGE breakout with a tight 1 % SL) also passed on the same window (14 trades,
100.2 % retention). Both are 15m-primary theses run with `--legacy-bar-exits` (`bar_close_heuristic`
exit model, where SL/TP are decided at bar close so latency cannot miss an intrabar
touch) — the gate does not punish robust strategies. (Historical note: this sweep
predates ADR-0009; `bar_close_heuristic` was the default at the time, `native_bracket`
was opt-in via `--native-bracket-exits`. Today it is the reverse — `native_bracket`
is the backtest default, `bar_close_heuristic` is opt-in via `--legacy-bar-exits`.)

The contrast is the **exit model**, not the entry thesis. Run the same sweep with
the native intrabar tick-order SL/TP exit model (no flags needed today; historically
`--native-bracket-exits`) and latency bites hard:

| exit model | latency 0 | 30 ms | 80 ms | retention |
|---|---|---|---|---|
| `bar_close_heuristic` (VAH position) | +6.53 % | +6.54 % | +6.52 % | 99.8 % |
| `native_bracket` (diag_vwap_tap) | +5.32 % | +0.53 % | +0.48 % | **9.0 %** |

Same trades and win-rate in the bracket run, but PnL collapses (PF 2.87→1.17) —
purely from **exit fill price**, since an intrabar SL/TP fills on the tick that
touches the level and an 80 ms delay fills it late and worse. That is the
latency-fragile case the gate must catch, and it does (verdict FAIL). It also shows
why the bracket exit-model flip must be validated against real fills. The promotion
criterion and its threshold live in `docs/STRATEGY_PROMOTION_WORKFLOW.md`.

> One caveat on cost: a fresh replay re-seeds every actor, so each cell is as
> expensive as a normal backtest (~tens of minutes for a multi-day window). The
> sweep is a promotion-grade instrument, not something to run on every candidate —
> that is what the Cribado screen is for.

---

## Legacy vs Nautilus Workflows

| Feature | Legacy (`run_backtest.py`) | Nautilus (`run_backtest_nautilus.py`) |
|---|---|---|
| Engine | **RETIRED — engine modules deleted from the repo** | NautilusTrader Rust+Python — `backend_nautilus/` |
| Mode: fast | Retired (no execution left) | Not supported |
| Mode: precise | Retired (no execution left) | Yes — only supported mode |
| Mode: full | Retired (no execution left) | Not supported |
| Multi-strategy | Retired | No — single-strategy only (known debt) |
| Matching engine | Retired | Compat fixed slippage or native Nautilus fills depending `--execution-mode` |
| Indicator cache | **Legacy cache subsystem deleted** (`DailyCacheBuilder`/`CacheReader`/`replay_strategy_from_cache` no longer exist) | Native cache (`data/nautilus_indicator_cache/...`) for bounded `SCREENING` only |
| Final validation | N/A — legacy full replay is retired | Fresh Nautilus replay with no cache flags |
| Módulo 3.3 (technical) | No | Yes — 130 keys in 5 TFs |

### When to use which

- **Generator sweeps (default since `ed2ed5b`)** → Nautilus Cribado: `use_nautilus=true` (default ON in UI/API) + cache Nautilus-native (`scripts/build_cache_nautilus.py` or CachePanel). Outputs are `SCREENING` only.
- **Legacy backtester** — **retired and deleted (LB-07 of `docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md`)**. There is no legacy execution left to run: `POST /api/backtest/run` and `POST /api/backtest/cancel` return HTTP 410 with the `legacy_backtest_retired` payload, `scripts/run_backtest.py` and `llm_generator.py submit` exit 2 with the same JSON on stderr (before any engine import/DB/log; `--help` and `--info` still work, `--build-cache`/`--build-cache-dir` no longer exist), and the engine modules (`replay`/`simulator`/`metrics`/`report`/`config`/`indicator_cache` + `backtest_executor`) were physically deleted. Nautilus is the only engine the Generator dispatches to; the ConfigPanel toggle has been removed and `use_nautilus=false` is rejected with HTTP 400. The legacy Indicator Stream Cache is gone with it: `scripts/build_cache_incremental.py`, `POST /api/cache/build`, `DailyCacheBuilder`/`CacheBuilder`/`CacheReader`/`replay_strategy_from_cache` no longer exist, so there is no way to produce more legacy cache — whatever is already on disk has no live reader beyond `GET /api/cache/status`, which counts files by name only (`coverage_method=filename_estimate`). Neither is an opt-out path from Nautilus.
- **Validating finalists** → fresh Nautilus replay with no cache flags (`result_class=VALIDATED`).
- **Debugging signal/trade parity** → Nautilus backtester with `--verbose` and, where useful, `--parity-report`.

---

## Multi-day Runs

The CLI handles multi-day ranges by iterating day by day. Capital rolls over
from one day to the next. Each day re-seeds the indicator actors independently
(same behavior as the legacy `precise` mode).

```bash
# One week
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --from 2026-03-10 \
    --to 2026-03-16 \
    --capital 1000 --leverage 5 --verbose
```

Known behavior: the first ~4H of each day (after midnight UTC) has partial
warm-up for some seeded indicators. This is consistent with legacy `precise`
mode.

---

## Troubleshooting

### Cache invalidation and safe use

`backend_nautilus/backtest/cache.py` is the **canonical strict cache implementation** for Nautilus-native cache.

- Native cache key schema is strict: `date + symbol + code_hash + actor_plan_hash + execution_mode + engine_order_hash`. The installed NautilusTrader version is folded into `code_hash`; upgrading the engine invalidates prior cache artifacts and requires a rebuild.
- The code hash strips carriage returns from hashed inputs, making LF and CRLF equivalent. The historical raw-hash alias `671fa38ee0a9f268` was accepted only for normalized hash `ed244264f188eb38`; version-bound hashes do not match that pre-upgrade identity, so old artifacts are not reused. Other key and payload validation is unchanged. Check coverage with `python -B -c "from backend_nautilus.backtest.cache import check_nautilus_cache_coverage; r=check_nautilus_cache_coverage('2026-01-01','2026-10-26'); print(r.resolved_context.code_hash, len(r.uncovered_dates))"`.
- `--use-nautilus-cache` hard-fails when any requested day is missing, stale, or invalid.
- To recover from native cache errors, rebuild the cache or run fresh replay with no cache flags.
- Fresh replay is the validation path; native cache is `SCREENING` only.

`backend_nautilus/backtest/nautilus_cache.py` and the legacy indicator bridge are compatibility/deprecated screening paths. Do not use their behavior to infer native cache strictness.

Safe-use rules:

1. Use any cache only for **screening results — not verified execution**.
2. Any candidate strategy MUST be re-run with fresh Nautilus replay before claiming edge.
3. Rebuild native cache when:
   - indicator actor code changes (`code_hash` drift),
   - actor composition/planner changes (`actor_plan_hash` drift),
   - execution mode changes.
   - **p1b-vwap-events** (`vwap_{session,weekly}_reclaim/_stretch/_slope`): touched `backend_nautilus/indicators/general/vwap.py` and `vwap_multiperiod.py` — `code_hash` drifts for any strategy referencing VWAP indicators. Rebuild via `scripts/build_cache_nautilus.py` post-merge before re-screening.
   - **p2a-cvd-hidden-divergence** (`cvd_divergence_hidden_{tf}`, `_bars_ago`, `_strength` — all 5 TFs): touched `backend_nautilus/indicators/orderflow/cvd.py`, `cvd_actor.py`, and `registry/adapter.py` — `code_hash` drifts for any strategy referencing CVD indicators. Rebuild via `scripts/build_cache_nautilus.py` post-merge before trusting Cribado screening runs that reference the new `cvd_divergence_hidden_*` keys.
   - **p2b-cvd-divergence-confluence** (`cvd_divergence_bullish_confluence`, `cvd_divergence_bearish_confluence` — flat scalars aggregating 15m/1h/4h): touched `backend_nautilus/indicators/orderflow/cvd.py` (adds `divergence_confluence()`) and `cvd_actor.py` (wires it in `on_bar`) — `code_hash` drifts for any strategy referencing CVD indicators. No `adapter.py`/snapshot changes. Rebuild via `scripts/build_cache_nautilus.py` post-merge before trusting Cribado screening runs that reference the new confluence keys.
   - **p2c-profile-shape-regime** (`profile_shape_{4h,1D,1W}`, `profile_bias_{4h,1D,1W}`): touched `backend_nautilus/indicators/general/volume_profile.py` (adds `_classify_shape()` + 3 constants + wiring inside the existing trade-TF `if vp:` gate) — `code_hash` drifts for any strategy referencing Volume Profile indicators. `volume_profile_actor.py`'s generic dict-loop auto-publishes the new keys, no actor wiring change. Rebuild via `scripts/build_cache_nautilus.py` post-merge before trusting Cribado screening runs that reference the new `profile_shape_*`/`profile_bias_*` keys.
   - **p3-flow-context-score** (`flow_confluence_long`, `flow_confluence_short`, `flow_confluence_signal` — flat scalars, no `_{tf}` suffix): adds a NEW 27th canonical actor, `backend_nautilus/indicators/orderflow/flow_confluence_actor.py` (+ pure fn `flow_confluence.py`), registered in `FULL_ACTOR_ORDER`/`_RAW_ACTOR_FACTORY_NAMES`/`_EXPECTED_ACTOR_ROUTING` in `actor_planner.py`/`engine_runner.py` — `code_hash` AND `actor_plan_hash` both drift (new actor changes the canonical actor set, not just an existing actor's code). Rebuild via `scripts/build_cache_nautilus.py` post-merge before trusting Cribado screening runs that reference the new `flow_confluence_*` keys.
   - **indicator-debt** (`adx_{tf}`, `macd_signal_{tf}`, `macd_hist_{tf}` in Módulo 3.3, plus a deque-truncation fix that changes published `liq_*`/`aggressive_burst_*` values on dense data): touched `backend_nautilus/indicators/technical/technical_actor.py`, `.../orderflow/aggressive.py`, `.../orderflow/liquidations.py`, `.../orderflow/sweep.py`, `.../orderflow/aggtrade_extras.py` — `code_hash` drifts for ANY cached strategy (the truncation fix alters liquidation/burst outputs on dense windows even for strategies that never reference the new keys). `actor_plan_hash` unchanged (no actor added/removed). Rebuild via `scripts/build_cache_nautilus.py` post-merge before trusting any Cribado screening run.
4. Incremental builds are idempotent: existing valid day-keys are skipped, missing keys are built.

Parity scope note:

- `backend_nautilus/tests/test_cache_parity.py` covers strict cache-layer parity and cache-vs-fresh replay parity in compat execution mode.
- Heavy parity gates are fidelity gates for cache changes, not fast pre-commit checks.

### Catalog conversion stability (PR4)

`scripts/convert_aggTrades_to_catalog.py` now writes JSON markers per day with source parquet signature
(`size` + `mtime_ns`, plus day/symbol/schema). A day is skipped only when marker matches current source signature.
If source parquet changes, conversion re-runs automatically for that day.

### `ImportError: No module named 'nautilus_trader'`

You are using the wrong Python. Run with:
```
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe ...
```

### `Error: strategy 'X' not found`

Check the strategies directory:
```bash
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
    --strategy __list__ --from 2026-01-01 --to 2026-01-01
# Will error and print available strategies
```

Or list directly:
```bash
fd -e yaml . backend/signals/strategies/
```

### `Warning: N day(s) missing aggTrades`

Download the missing data:
```bash
python scripts/download_history.py --from 2026-03-01 --to 2026-03-31 --mode precise
```

### Seed warnings during startup

Messages like `VolumeProfileActor seed WARN: ...` are expected when the actor
cannot find historical klines for a given date range. The actor falls back to
graceful defaults. The backtest continues.

### Strategy has 0 trades

Possible causes:
1. The strategy's conditions never triggered in that date range.
2. The strategy's indicators (vpoc_4h, vwap_weekly, etc.) are trade-only in
   legacy mode. In Nautilus precise mode, vpoc/vah/val ARE seeded — but
   vwap_weekly/monthly are not (require REST seed, deferred).
3. The strategy YAML has `enabled: false`.

Run with `--verbose` to see the evaluation log.

---

## Examples

### Diagnostic strategy (fidelity-validated)

```bash
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
    --strategy 05152026_diagnostic_vwap_tap_fidelity \
    --from 2026-03-10 --to 2026-03-10
```

### VAH position gate strategy

```bash
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
    --strategy 05142026_test_generator_manual_vah_position_only \
    --from 2026-03-10 --to 2026-03-15 \
    --capital 1000 --leverage 10 --verbose
```

### Momentum long (longer range)

```bash
.venv-nautilus/Scripts/python.exe scripts/run_backtest_nautilus.py \
    --strategy momentum_long \
    --from 2026-02-01 --to 2026-03-31 \
    --capital 500 --leverage 5
```

---

## Internal Architecture

The CLI is backed by three modules:

| Module | Role |
|---|---|
| `backend_nautilus/backtest/engine_runner.py` | Shared wireup: builds the 27-actor canonical plan + YAMLSignalStrategy, runs replay loop |
| `backend_nautilus/backtest/config.py` | BacktestConfig dataclass (fees, leverage, slippage, etc.) |
| `backend_nautilus/backtest/metrics.py` | BacktestMetrics.calculate() — same as legacy |
| `backend_nautilus/backtest/simulator.py` | TradeSimulator — tracks positions, PnL, equity curve |
| `backend_nautilus/signals/yaml_signal_strategy.py` | YAML strategy interpreter (Actors + exits) |

The `engine_runner` module is the canonical wire-up. The
`backend_nautilus/tests/test_trade_parity.py` parity test reuses its
`PeriodBoundaryTracker` but assembles its own actors for the test.

---

## Using from the Frontend (Fase 4a)

The backend registers a FastAPI router at `/api/nautilus/backtest/*` so the
existing frontend can launch and monitor runs without touching the terminal.

### How it works

1. The backend (`backend/main.py`) imports `backend_nautilus.api.backtest_routes`
   and registers it via `app.include_router(nautilus_backtest_router)` — this is
   the only modification to `backend/` for Fase 4a.
2. The router spawns `scripts/run_backtest_nautilus.py` as a subprocess using the
   Nautilus venv Python (auto-detected from a fixed path), so the Nautilus import
   chain (nautilus_trader C extensions) never runs inside the FastAPI event loop.
3. Output files are written to `results/nautilus_<run_id>_<strategy>/`.
4. The frontend polls `GET /api/nautilus/backtest/runs/{run_id}/status` every 2s
   and fetches the result once status is `done`.

### Frontend flow

1. Navigate to `/nautilus` in the web UI (NAUTILUS link in the header nav).
2. Select a strategy from the dropdown (loaded from `GET /strategies`).
3. Pick a date range, adjust capital/leverage/fees as needed.
4. In advanced settings, select **Cache Mode**:
   - `No cache (fresh replay)` → API `cache_mode=none`; validation path.
   - `Nautilus-native cache (SCREENING only)` → API `cache_mode=nautilus_native`; optional native cache directory field.
5. Click **RUN BACKTEST**.
6. Progress bar and log tail update every 2 seconds while the run is active.
7. When done: metrics table (PnL, win rate, Sharpe, result class, cache source, etc.) and equity curve appear.
8. Full trades/report are available at `GET /runs/{run_id}/result`.

UI guardrail: Nautilus-native cache is compatible only with `compat_fixed_slippage` and should show a warning for incompatible execution modes.

### API endpoints

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/nautilus/backtest/run` | Launch a run |
| GET | `/api/nautilus/backtest/runs/{id}/status` | Poll status + log tail |
| GET | `/api/nautilus/backtest/runs/{id}/result` | Full result (trades, metrics, equity) |
| GET | `/api/nautilus/backtest/runs` | List all runs |
| DELETE | `/api/nautilus/backtest/runs/{id}` | Cancel + remove from store |
| GET | `/api/nautilus/backtest/strategies` | List available strategies |

### Generator Replay tracking and input evidence

Associated generator Replays can restore status from content-checked terminal
artifacts after a backend restart; ambiguous runs are not automatically rerun.
Hashes detect accidental corruption, not a malicious local filesystem writer.
The optional input-availability snapshot inspects the canonical daily Parquet
files at launch, including row counts, UTC timestamps and hashes. Its `verified`,
`partial`, `absent`, or `unknown` status is not proof of feed consumption or
complete sampling and is never a promotion gate. Existing runs and cache
provenance remain unknown.
See `docs/GENERATOR_REPLAY_RECOVERY.md` for the browser and recovery limits.

### API cache-mode request fields

```json
{
  "strategy": "05152026_diagnostic_vwap_tap_fidelity",
  "date_from": "2026-03-10",
  "date_to": "2026-03-12",
  "execution_mode": "compat_fixed_slippage",
  "planner_mode": "warn",
  "cache_mode": "nautilus_native",
  "cache_dir": "data/nautilus_indicator_cache/btcusdt_precise"
}
```

| Field | Values | Notes |
|---|---|---|
| `cache_mode` | `none`, `nautilus_native` | Explicit source selector. `legacy` is REJECTED with HTTP 400 — the legacy bridge has been removed. |
| `cache_dir` | path or omitted | Only applies to `nautilus_native`; ignored otherwise |
| `use_indicator_cache` | boolean | REMOVED: any truthy value is REJECTED with HTTP 400. |

Response metadata to inspect:

| Field | Meaning |
|---|---|
| `result_class` | `VALIDATED`, `SCREENING`, `EXPERIMENTAL`, or `BLOCKED` |
| `cache_source` | `nautilus_native` or null/no-cache |
| `cache_mode` | Resolved API request mode |
| `cache_dir` | Resolved native cache directory, if any |
| `cache_stats` | Native cache provenance and validation metadata |
| `warnings` | Incompatible-mode warnings |

### backend/main.py modification note

This is a deliberate exception to the "don't modify backend/" rule. The router
registration is wrapped in a try/except so if `backend_nautilus` is not importable
(e.g., wrong Python env), the main backend starts normally without the Nautilus
endpoints. `docs/archive/MIGRACION_NAUTILUS.md` is historical; use this guide and
`docs/NAUTILUS_STATUS.md` for current state/roadmap/gates.

### Tests

API cache-mode smoke tests live in `backend_nautilus/tests/test_api_backtest.py`.


---

## Live native bracket exits (paper/testnet opt-in)

```bash
python scripts/run_live_nautilus.py --strategy <name> --native-brackets            # paper
python scripts/run_live_nautilus.py --strategy <name> --testnet-exec --session-id <id> --native-brackets
```

`--native-brackets` (default OFF) makes live submit SL/TP as native reduce-only
exchange orders: SL as `STOP_MARKET` on the last price (Binance
`workingType=CONTRACT_PRICE`), TP1/TP2 as LIMIT. This is the same model as the
backtest default (ADR-0009). Without the flag, live keeps the bar-close exit
heuristic. Intrabar `evaluation.mode: interval`/`on_change` strategies always
use native brackets in paper/testnet and the runner logs the automatic enable;
the runner refuses `--native-brackets` and intrabar modes with
`--real`/`--mainnet-exec` (exit 2 before network/node work).
If the reconciled venue state has an open order or position when the strategy
starts, the session latches fail-closed: entries are blocked (CRITICAL log),
exits still work. Flatten, cancel all orders and restart.

Safety rules in force with the flag (testnet/paper):
- Testnet refuses the flag when `TESTNET_USE_REDUCE_ONLY=false` (exit 2).
- Before the node is built, testnet reads open orders, open conditional (algo)
  orders and positions directly from Binance; any read error, open order or
  non-zero position refuses the start (exit 2).
- Binance rejects any modify of a STOP_MARKET (adapter 1.231 sends it through
  `new_algo_order` and `_modify_order` only amends LIMIT), so live never sends a
  STOP_MARKET modify. In intrabar live modes a stop resize submits the new
  reduce-only STOP_MARKET first and cancels the old one only after the new one
  is accepted; a rejected replacement leaves the old accepted stop in place.
  In intrabar live modes trailing also reaches the venue stop through that
  replacement rule (in favour, >= 1 tick, at most once per second of exchange
  time; old stop cancelled after the new one is accepted; full details in the
  intrabar evaluation section). `bar_close` with native brackets in live is
  unchanged: the venue stop stays at its last accepted trigger (a fill there is
  booked `stop_loss`) and the trailing level is still enforced only at the bar
  close (as legacy live does). The bar-close SL check also covers a captured
  rejected/cancelled venue stop and a stuck partial TP fill.
- A bracket order id is kept until the venue confirms the order closed; when
  flat, leftover reduce-only orders are cancelled at bar close, and no new entry
  is sent while any protective order is still open. A flatten is confirmed only
  with no protective order open. Stopping during a partial TP fill cancels and
  closes the rest. Validate with
`scripts/compare_fills_vs_backtest.py` against a Replay of the captured session.

## Testnet Execution (WU 4.5 / SDD-4)

Route the YAML signal strategy to Binance USD-M Futures TESTNET for real order fills.
Uses a defense-in-depth safety layer; defaults submit NO orders.

### Required environment variables

| Variable | Description |
|----------|-------------|
| BINANCE_FUTURES_TESTNET_API_KEY | Binance Futures testnet API key (demo-fapi.binance.com) |
| BINANCE_FUTURES_TESTNET_API_SECRET | Binance Futures testnet API secret |
| TESTNET_EXEC_ENABLED | true to allow real testnet orders. Default: false (scaffold). |
| TESTNET_EXEC_DRY_RUN | false to allow actual submission. Default: true (log intent only). |

Set these in .env (see .env.example). Never use mainnet keys for these vars.

### CLI usage

    # Scaffold mode (default): connects testnet, ExecutionGate blocks all submission.
    python scripts/run_live_nautilus.py --strategy <name> --testnet-exec

    # Set TESTNET_EXEC_ENABLED=true in .env to allow dry-run logging.
    # Set TESTNET_EXEC_DRY_RUN=false to allow actual order submission.

--testnet-exec auto-implies --testnet. The paper (Sandbox) path is byte-for-byte
unchanged when --testnet-exec is absent.

### ExecutionGate defaults

| Field | Default | Meaning |
|-------|---------|---------|
| enabled | False | Master off-switch; no orders sent by default. |
| dry_run | True | Log intent only, even when enabled. |
| max_position_usdt | 500.0 | Maximum notional per order in USDT. |
| max_daily_loss_usdt | 50.0 | Session loss cap; kill switch latches when breached. |
| allowed_symbols | BTCUSDT-PERP.BINANCE | Symbol whitelist. |
| max_leverage | 5 | Maximum leverage guard. |

Kill switch: when session_start_equity - current_equity >= max_daily_loss_usdt,
the gate flips enabled=False and latches _tripped=True for the session.
allow_exit returns True after a trip to allow flattening a losing position.

### Operator smoke checklist

**Primary (CI / promotion gate, post-jd-fix accuracy):** run the automated smoke
`backend_nautilus/tests/test_testnet_smoke.py` (via
`scripts/run_fidelity_gates.py --include-testnet-smoke` which passes
`-m nautilus_testnet_smoke`, or direct `python -m pytest ... -m nautilus_testnet_smoke`).
This automated gate:
- Invokes the production `--testnet-exec` entry point under *forced*
  `TESTNET_EXEC_DRY_RUN=true` + tiny caps (R02).
- Asserts gate injection (`ExecutionGate injected...`) + R02 safety
  (`assert_testnet_safe` passed, no mainnet leak).
- Uses harness-supplied synthetic strings for the R01 submission/lifecycle/orphan/pnl
  emission check (synthetic determinism lives in the test harness only; the prod
  runner no longer contains the NAUTILUS_SMOKE_MODE guard per CRITICAL #3).

**The automated gate does NOT exercise real order submission, on_position_*
callbacks from actual Nautilus ExecutionGate fills, or realized_pnl from a real
close.** Real order lifecycle (submit → fill → close, fake money) is **manual/ad-hoc
only**: set `TESTNET_EXEC_DRY_RUN=false` + valid keys + live market that fires a
signal, then observe the 9 items yourself.

The numbered list below is **Manual operator reference (ad-hoc / debug / real-lifecycle
verification only)**. The automated nautilus-testnet-smoke-gate is the promotion blocker
(R03). See spec R01 (updated), STRATEGY_PROMOTION_WORKFLOW.md Step 4.

1. Set BINANCE_FUTURES_TESTNET_API_KEY and BINANCE_FUTURES_TESTNET_API_SECRET in .env.
2. Set TESTNET_EXEC_ENABLED=true and TESTNET_EXEC_DRY_RUN=false.
3. Run: python scripts/run_live_nautilus.py --strategy <name> --testnet-exec
4. Verify console shows: ExecutionGate injected: enabled=True dry_run=False
5. After a signal fires, verify [native] LONG/SHORT entry submitted in logs.
6. Verify on_position_opened event is logged.
7. Let the strategy exit (or Ctrl+C -- exit gate allows flatten after trip).
8. Verify on_position_closed realized_pnl=... is logged (non-null).
9. Verify strategy.native_orphan_fills is empty.

### Safety guarantees

- assert_testnet_safe() is called before TradingNode build; if the resolved
  environment is not TESTNET, the process exits with code 2 before any node is built.
- API keys never appear in any log line or traceback.
- Gate enabled=False default blocks all orders even if keys are present.
- LiveRiskEngineConfig backstop is always active on --testnet-exec:
  max_order_submit_rate=5/00:00:01, max_notional_per_order BTCUSDT-PERP.BINANCE: 500.
  bypass is never True.
- Paper path without --testnet-exec is identical to pre-WU-4.5 behavior.

### Known caveats

- use_reduce_only: demo-fapi may reject reduce-only exits. If exits are rejected,
  set TESTNET_USE_REDUCE_ONLY=false in .env.
- Leverage: futures_leverages is set explicitly to avoid the exchange default (20x).
- Mid-trade restart: position reconciliation after a crash is not in scope for WU 4.5.
- Instrument pre-seed is skipped on --testnet-exec; BinanceFuturesInstrumentProvider
  fetches the real instrument on connect.


---

## Walk-Forward Optimization (Familia B — `scripts/run_wfo_nautilus.py`)

Purge/embargo rolling walk-forward over fresh Replay Nautilus segments
(`nautilus_trade_fill`, never Cribado). Two modes:

- **Fixed-param spike** (no `--optimize`): one IS + one OOS replay per fold with the
  strategy's YAML params unchanged. `dsr` is always `null` in `wfo.json`.
- **`--optimize`** (Familia B, Optuna TPE search): per fold, runs an Optuna study over
  a hardcoded allow-list of tunable YAML fields on the IS window (each trial = one
  fresh IS replay through the same guarded seam as the fixed-param path), validates
  the best-found params once on the untouched OOS window, and computes a real
  Deflated Sharpe from the honest completed-trial count.

### Exit model

`--legacy-bar-exits` selects legacy bar-close exits instead of the default native brackets. It is forwarded to every fold replay, including optimization trials; each fold segment's reported exit model is verified on read-back. Campaign runs WFO under both models and requires both to pass; this doubles WFO cost per candidate. See [Campaign pipeline](CAMPAIGN_PIPELINE.md#dual-exit-model-validation).

### WFO concurrency

`--workers N` (integer >= 1, default 1) runs up to N independent fixed-param
segments concurrently; fold order and run identity remain unchanged. The dry-run
plan retains the sequential wall-time estimate and shows the concurrency limit.
`--optimize` cannot be combined with `--workers` greater than 1.
Before parallel work, WFO refuses an inherited `RTB_FRESH_*` environment and
requires known available physical RAM of at least 3 GiB per concurrent segment
plus a 2 GiB reserve. This is an estimate, not a guarantee against later memory
pressure. On interruption or failure no further segments are admitted; already
running segments drain under their existing replay timeouts, not a hard kill.
The sequential path is unchanged.

### `--optimize` CLI flags

| Flag | Default | Meaning |
|------|---------|---------|
| `--optimize` | off | Route each fold through `optimizer.optimize_fold` (Optuna TPE) instead of the fixed-param `run_fold`. |
| `--n-trials N` | 30 | Optuna trials per fold. Each trial is one fresh IS replay — cost scales linearly. |
| `--fitness-metric` | `total_pnl_pct` | `total_pnl_pct` \| `sharpe_ratio` \| `profit_factor` \| `calmar_ratio` — metric the optimizer maximizes on IS. `total_pnl_pct` is **haircut-aware** (for a `nautilus_trade_fill` segment it is the post-hoc execution-haircut-adjusted PnL%, the same basis `decay_metric` already uses). The three ratio metrics (`sharpe_ratio`/`profit_factor`/`calmar_ratio`) are **execution-cost-BLIND** — computed from the raw trade ledger, with no haircut applied; selecting one of them explicitly prints a `WARNING` at run start and the fold report sets `fitness_metric_haircut_aware=false`. Independent from `decay_metric` (`total_pnl_pct`), which always drives the OOS decay/verdict math regardless of `--fitness-metric`. |
| `--min-trades M` | 5 | Trials whose IS replay produces fewer than `M` trades are pruned (`optuna.TrialPruned`) — excluded from the fold's completed-trial count and from DSR. |
| `--seed S` | 42 | Optuna TPE sampler seed — deterministic trial sequence for a given seed. |

Example:

    C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
        scripts/run_wfo_nautilus.py \
        --strategy momentum_long --from 2026-02-13 --to 2026-05-31 \
        --k-folds 3 --optimize --n-trials 30 --fitness-metric total_pnl_pct \
        --min-trades 5 --seed 42 --dry-run

`--dry-run` with `--optimize` prints a trial-inclusive wall-time estimate
(`n_trials × IS_cost` per fold, summed across folds, plus one OOS replay per
fold) before any subprocess is launched — this is dramatically larger than the
fixed-param estimate (one IS + one OOS per fold), since real optimization runs
are a deferred, manual, multi-hour/day one-off gated behind the existing
`--yes`/confirmation prompt.

### `wfo.json` shape when `--optimize` was used

- `dsr` (top-level): the **fold-minimum** of each fold's `overfit_stats.dsr` (the
  weakest fold gates the verdict); `null` when no fold ran `--optimize` (fixed-param
  runs, byte-compatible with the pre-6B spike).
- `fitness_metric`: echoes the `--fitness-metric` used; `decay_metric` stays
  `total_pnl_pct` regardless — the two may diverge by design.
- `fitness_metric_haircut_aware`: `True` when `fitness_metric` is `total_pnl_pct`
  (the default), `False` when the operator explicitly opted into one of the
  execution-cost-blind ratio metrics (`sharpe_ratio`/`profit_factor`/
  `calmar_ratio`) — see the `--fitness-metric` row in "CLI Arguments" above.
- Verdict: same PASS/WARNING/FAIL rule as the fixed-param spike
  (`oos_profitable_count >= 2 and median_decay_pct > -0.40` → PASS), downgraded
  from PASS to WARNING when `dsr` is not `None` and `dsr <= 0.6`. A fixed-param
  run (`dsr is None`) never has its verdict affected by DSR.
- Each `FoldResult` additionally carries `params` (best-found params),
  `candidate_params` (params of every COMPLETE trial), `n_completed_trials`, and
  `overfit_stats` (per-fold DSR/PBO detail).

### Monte Carlo reference (trade-level, NOT a classical MCPT p-value)

`wfo.json`/reports MAY reference Familia A's existing trade-level
`backend_nautilus/analysis/stats/montecarlo.py` permutation as supplementary
evidence. This is **NOT equivalent to a classical (Masters/Aronson) price-level
MCPT p-value** — it permutes trade order/returns, never the underlying
price/aggTrades stream. No price-level permutation code is added by Familia B;
`wfo/` contains no such function.

---

### actor_planner.py in code_hash (A1 — DONE)

`nautilus-cache-hash-and-copy-hardening` (Change #2 of 2) added a build-time full-plan GUARD
(`assert_full_canonical_plan`) that neutralizes the latent `actor_planner.py` `code_hash` gap. The
follow-up A1 — appending `actor_planner.py` to `_compute_hash_for_backend_nautilus`'s specific-files
list — has now ALSO been applied (the Nautilus cache was empty, so the hash bump cost nothing). The
latent gap is closed permanently and bit-exactly (the bump invalidates files, not indicator math).
The next full rebuild therefore already includes `actor_planner.py` coverage out of the box.


## Paper live depth (T5/S7) — opt-in, SCREENING-only

`scripts/run_live_nautilus.py` extends `--allow-screening-depth-live` to all
twelve Module 3.2 depth actors for paper `interval`/`on_change` strategies.
The gate rejects before network or node creation: without the flag (clear
message naming actors and flag); on `--testnet`/`--testnet-exec` and
`--real`/`--mainnet-exec` the eleven non-Layering actors are rejected even with
the flag (existing Layering behavior outside paper is unchanged). Depth stays
SCREENING-only and non-promotable.

The paper session uses two routed Binance public feeds (plus REST depth seed):
`@depth@100ms` from `wss://fstream.binance.com/public` and `@markPrice@1s` from
`wss://fstream.binance.com/market`, on separate connections with independent
reconnect (an unrouted/`/public` markPrice request silently drops markPrice
frames). Raw actors receive the 100 ms snapshot; the four bucketed actors
receive a once-per-exchange-second snapshot built from the same book with the
recorder's exact `$100` bucketing, top-20 order/range and mark price (mid-bucket
overlap preserved; no phantom padding). A bucketed snapshot requires a present,
finite, positive mark price with exchange timestamp at most **10 s** older than
the snapshot timestamp (the recorder samples markPrice@1s alongside its 1 s
snapshot; 10 s is the existing markPrice freshness bound). Missing or stale mark
price suppresses bucketed snapshots, clears/holds only the bucketed keys and
blocks only strategies that read bucketed keys; raw-only strategies keep
working, and raw actors keep receiving every snapshot. All depth actors run
before the strategy on the node's event loop, so `on_change` reacts to the
snapshot itself using the snapshot exchange timestamp and last processed trade
price; live entries still require the T5b quote-stream freshness (quote not
older than the decision, within 1 s event time), otherwise the entry defers to
a fresh quote/trade event.
Gaps/no_data/reseed, disconnect, REST failure, 15 s stale stream and missing or
stale mark price hold/clear the affected depth keys to `None`, block entries,
keep open-position protection/exits, and recover on a valid book (pre-gap
values remembered; cleared values never compare as a change). After a seed or
reseed, depth-dependent bucketed keys also wait for coverage (`state` and
`entry_block_reason`: `bucketed_warming_up`; progress in `bucketed_warmup` and
`bucketed_warmup_progress`) until both sides show 20 non-empty `$100` buckets
and 300 s of valid-book exchange time elapsed (recorded diffs: ~92% of
full-book bucket quantity at 5 min); `dom_mid_price` is exempt, raw-only
strategies are not blocked and exits keep working, and a reseed replaces the
old book like the Data recorder. On completion the windowed actors reset their
history from the complete book and stacking keys wait until the 300 s window is
full (`bucketed_window_warming_up`; total waits DOM/walls/exhaustion 300 s,
stacking 600 s). Status is read-only; only exchange-time valid-book snapshots
advance completion. The `depth_feed`
status is honest: whenever a key required by the strategy is held or `None`, or
an entry is blocked by depth, `state` is not `ok` and `entry_block_reason` names
it (for example `mark_price_missing`, `mark_price_stale`,
`bucketed_warming_up`); one WARNING names
a required feed that has not delivered after 15 s and is not repeated each minute.
A bounded newest-book dispatcher retains at most one pending payload, skips
superseded snapshots (counted in `depth_feed.skipped_total`), holds depth
decisions when lag exceeds the stated limit or the book is superseded, and
latches off on callback failure. `depth_feed` is written into the session
snapshot and API session listing. The snapshot also carries per-session
`loop_lag` (`max_ms`, `p99_ms`, `samples`) measured by a cheap 100 ms probe of
the node's owning loop (only after the node is running and the first book is
valid; start-up seeding lag is reported separately as `loop_lag_startup`); the
existing `LiveL2Recorder` side-car writes periodic
parquet in bounded Arrow chunks so the flush no longer stalls the loop (measured
below the 50 ms target). S9 recording needs no second heavy recorder:
Data's `DepthL2RawRecorder` (raw diffs/checkpoints) and `DepthHFRecorder` (1 s
bucketed + mark price) already cover the period; the existing session
`LiveL2Recorder` remains a raw side-car.

See [exact-price Replay scope](NAUTILUS_RAW_DEPTH_REPLAY.md) for the full
command, sample raw+bucketed YAML conditions, status fields and measured
per-snapshot actor timings.


## Paper session vs fresh Replay comparison (S9 / T7a)

`scripts/compare_paper_replay.py` compares one paper session (its
`snapshot.json` + log, plus an optional trace) with a fresh
`nautilus_trade_fill` Replay of the same period, trade by trade. It is pure
and deterministic on its inputs; no wall-clock enters the comparison.

```bash
# 1. Assemble a private Replay data dir outside data/ (read-only source):
#    cuts aggTrades to the span from Data's aggTrades_tape (validating
#    aggregate-trade-id continuity, gaps fail closed) and links the read-only
#    depth dirs (Windows directory junction / POSIX symlink).
python -B scripts/compare_paper_replay.py prepare-data \
  --source-data-dir <repo>/data \
  --replay-data-dir <outside-repo>/replay_data \
  --start-ms <span_start_ms> --end-ms <span_end_ms>

# 2. Run the fresh Replay with the span-bounded trace observer, then compare.
#    Real case evsmoke4 (paper-log/snapshot and Replay output paths are local):
python -B scripts/compare_paper_replay.py compare \
  --paper-log <session.log> --paper-snapshot <snapshot.json> \
  --replay-output-dir <replay_out> --replay-trace <trace.jsonl> \
  --output-json <compare.json> --output-md <compare.md> \
  --decision-tolerance-ms 1000 --trade-tolerance-ms 1000
```

`compare --run-replay` runs the traced Replay in-process first (use
`--replay-span-start-ms`/`--replay-span-end-ms` to bound depth/raw-L2 feeds to
the session span; the private data dir must already have cut `aggTrades` for
the two UTC dates). `run-replay` is the same step standalone. The tool sets
Windows below-normal process priority and does not touch Cribado-hashed files.

### Paper trace (`run-paper`) and forced-entry exit check

```bash
# Paper lane only: refuses --testnet/--testnet-exec/--real/--mainnet-exec
# (and abbreviations) BEFORE importing the live launcher. The observer writes
# compact change-only JSONL (optional gzip with a .gz path) via a bounded queue
# and background writer thread; failures are logged and ignored.
python -B scripts/compare_paper_replay.py run-paper \
  --strategy <name> --strategies-dir <dir> --session-id <id> \
  --state-file <state.json> --capital 500 --leverage 5 \
  --allow-screening-depth-live --allow-latency-unvalidated \
  --allow-robustness-unvalidated --l2-depth-levels <N or omit> \
  --paper-trace <session.trace.jsonl[.gz]>

# Fresh Replay trace. Pass --l2-depth-levels through when the checkout has the
# shared bounded book view (newer branch); omit it on the old unbounded branch.
python -B scripts/compare_paper_replay.py run-replay \
  --replay-strategy <name> --replay-from <YYYY-MM-DD> --replay-to <YYYY-MM-DD> \
  --replay-strategies-dir <dir> --replay-data-dir <replay_data> \
  --replay-output-dir <replay_out> --replay-trace <replay.trace.jsonl[.gz]> \
  --replay-capital 500 --replay-leverage 5 \
  --replay-span-start-ms <start_ms> --replay-span-end-ms <end_ms> \
  --replay-max-ticks <n> --l2-depth-levels <N or omit>

# Position-independent check: replay the paper entries AS GIVEN and compare
# only their exits (normal strategy signals suppressed; forced entries at the
# paper exchange instants; overlaps are traced as skipped).
python -B scripts/compare_paper_replay.py run-replay \
  --replay-strategy <name> ... --replay-output-dir <forced_out> \
  --replay-trace <forced.trace.jsonl> \
  --forced-paper-log <session.log> --forced-paper-snapshot <snapshot.json> \
  --replay-span-start-ms <start_ms> --replay-span-end-ms <end_ms> \
  --l2-depth-levels <N or omit>

# Compare including the paper trace, forced Replay and view warning.
python -B scripts/compare_paper_replay.py compare \
  --paper-log <session.log> --paper-snapshot <snapshot.json> \
  --paper-trace <session.trace.jsonl[.gz]> \
  --replay-output-dir <replay_out> --replay-trace <replay.trace.jsonl[.gz]> \
  --forced-replay-output-dir <forced_out> --forced-replay-trace <forced.trace.jsonl> \
  --output-json <compare.json> --output-md <compare.md>
```

The observer trace records exchange and processing time, watched-key values,
required/optional condition booleans, position and cooldown state, held depth
keys, skipped-snapshot count, entry submits with best bid/ask, and fills/target
fills with best bid/ask and role. It wraps existing methods without changing
their arguments, return values, orders or signals.

Output JSON separates:

- **signals** — non-crossing nearest-time decision matching, condition state
  and watched-key values at each matched decision instant with distance to the
  nearest Replay watched-key change, full-condition true intervals on both
  sides, percentage of time in agreement (true-interval IoU and state-time),
  edge-time difference distributions, and the paper 5-minute warm-up period
  with agreement reported both with and without that period.
- **trades** — entry-group match, exit-reason match, per-matched-trade fill
  differences (decision/submit/entry-fill/exit times, decision/submit/fill/
  exit prices in bps, PnL) plus min/p50/p95/max distributions.
- **unmatched_trade_classification / unmatched_decision_classification** —
  every unmatched item classified as `signal_difference`,
  `position_or_cooldown_shift` (naming the earlier different exit),
  `refused_or_killed_entry`, or `unexplained`; only `unexplained` is a defect
  candidate.
- **position_independent_exits** — exit-only comparison of the paper entries
  against the forced-entry Replay (when supplied).
- **views** — recorded paper/Replay book views (`levels_per_side`, selection
  and live `depth_feed.book_view` details), with a warning when they differ,
  are unrecorded on one side, or the live detail reports
  `may_differ_from_replay`.
- **unexplained_differences** — every non-zero divergence classified by kind.
- **Markdown** — short tables for the same sections.

`--l2-depth-levels N` is forwarded to both the Replay and live launchers when
given. On the old unbounded branch the flag is unsupported by the launchers; the
tool still runs when it is omitted. On the bounded-view branch both sides record
their view and a mismatch is reported in `views.warnings` and on stderr.
