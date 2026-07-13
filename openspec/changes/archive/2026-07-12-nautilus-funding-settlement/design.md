# Design: Real Funding-Settlement Modeling (Nautilus native lane, v3 bar-close accrual)

> **v3** — revises v2 after JD-on-design round 2 (two blind judges). Round 2
> confirmed every round-1 CRITICAL genuinely CLOSED (those resolutions are
> preserved unchanged), but found the NEW v2 machinery for the
> settlement-bar-exit case (JA-003) broken three ways: its
> `deferred_funding_boundaries` recovery trigger was DEAD CODE
> (`_handle_exit_rejection` :3496-3651 NEVER clears `_pending_native_exit`,
> even past the retry ceiling — no state ever says "was rejected, now riding
> open"), its discriminator keyed on reason strings that bracket fills and
> legacy bar-exit polls SHARE (R2-004), and it compared ns `entry_time`
> against ms boundaries (R2-003). v3 REMOVES the deferral queue entirely and
> replaces it with a simpler, code-grounded rule: **charge whoever held the
> position at the bar-close instant** (the 8h grid ⊂ 5m grid, so the
> settlement instant IS the settlement bar's close instant). See
> "JD-on-design round 2 resolutions" for the finding→resolution map.
> The v1 pillars (sign convention, boundary-exactly-once, no WB/halt
> double-count, reconcile invariant, determinism, cache-hash stability)
> remain UNCHANGED.

## Technical Approach

Binance USDT-M perps settle funding at 00:00/08:00/16:00 UTC. Because the 8h
grid is an exact subset of the 5m bar grid, **the settlement instant IS a 5m
bar-close instant** — a bar-close model is not an approximation of the
settlement *timing*, only of the settlement *notional* (bar-close last price as
the mark-price proxy, same documented proxy the liquidation halt uses). v2
therefore: detects 8h boundaries crossed in `(prev_bar_close, bar_close]`
inside the 5m `on_bar` seam of `yaml_signal_strategy.py`; while
`_native_open_trade` is open, accrues a **signed cash flow**
`accrued_funding` on the open-trade dict (visible mid-hold, mirroring
`_update_mtm_drawdown` at :3817 — it NEVER mutates `_native_current_equity`
or `_native_last_realized_pnl` mid-hold); and folds `accrued_funding` into the
trade's `pnl_net`/`realized_pnl` AT FINAL CLOSE via the same
cumulative-snapshot-delta shape the liquidation halt uses (R2-002 pattern), so
`reconcile_three_way` (metrics.py:713) closes by construction. Reference data
mirrors `margin_tiers.py`: loader `backend_nautilus/backtest/funding_rates.py`
+ owner-fetched table + `FundingTableError` fail-soft-disable +
`funding_settlement_enabled` flag + `--no-funding-settlement` CLI + honest
`funding_modeled` disclosure. Native lane (`nautilus_trade_fill`) backtest
only; live/paper pinned unaffected (the real venue charges funding).

## Resolved Design Questions (Q1–Q5)

### Q1 — Sign convention & notional (VERIFIED; notional qty REVISED per JA-002)

Binance rule: *Funding Fee = Nominal Position Value × Funding Rate*; when the
rate is **positive, longs pay shorts**; negative, shorts pay longs
(Binance Futures docs, "Introduction to Binance Futures Funding Rates").
With `side_sign = +1` LONG / `−1` SHORT and cash flow signed as
**positive = credit to equity**:

    funding_cash_flow = − side_sign × notional × funding_rate
    notional          = funding_qty × bar.close   (settlement bar's close)
    funding_qty       = trade["remaining_quantity"]
                        if present and > 0 else trade["entry_quantity"]

**JA-002 (CRITICAL, resolved):** v1 cited `_native_open_trade_quantity()` as
the qty source. That is WRONG during the multi-slice TP1 deferral window: the
helper returns the ORIGINAL `entry_quantity` until the deferred finalize runs;
only `remaining_quantity` is refreshed per slice, and the deferral window can
persist across MANY bars. Charging funding on the full original qty while the
venue holds only the remainder is a systematic OVERCHARGE, and the WB term
would overstate the debit symmetrically. The accrual therefore reads the LIVE
`remaining_quantity` field directly (fallback `entry_quantity` when the field
is absent — pre-partial — or non-positive), NEVER the helper. Note: v1 also
cited `_compute_liq_snapshot` (:4230) as precedent for the helper — that
citation is WITHDRAWN; the liq snapshot has the same latent flaw today (out of
scope for this change, flagged as a follow-up), and it must NOT be imported
into this feature. A deferred-partial-settlement golden pins this (Testing
Strategy).

**R2-007 (adopted):** when BOTH `remaining_quantity` and `entry_quantity`
are absent/None/non-positive (possible transiently — e.g. an entry whose
multi-slice aggregation has not yet stamped a usable qty, or a harness-built
row), the window is SKIPPED with `funding_windows_skipped_no_qty += 1` and a
rate-limited WARNING — never `None` arithmetic, never a fabricated qty.

`bar.close` of the settlement bar is the exact bar whose close instant equals
the settlement instant on aligned data — the best available mark proxy
(mark≠last divergence is the documented residual, same posture as the
liquidation trigger-price proxy). Unit tests pin the sign with
LONG/positive-rate (debit), LONG/negative-rate (credit), SHORT mirrors.

### Q2 — No proration (CONFIRMED); settlement-bar exits SPLIT per JA-003

Binance charges the FULL window rate to whoever holds a position **at the
funding timestamp** — no time-weighting; open+close strictly between
timestamps pays nothing ("You will only pay or receive funding if you hold a
position at the funding timestamp"). So v2's charge condition — position still
open at the settlement bar's close-instant accrual step — is the correct
model. An entry earlier in the settlement bar is open at the close instant →
correctly charged (no entry-bar restriction needed, unlike the liquidation
halt: settlement is a point event AT bar close, entry strictly precedes it).

**Exit on the settlement bar (JA-003/JD-004 → reworked in v3 per R2-001/
R2-002-dead-code/R2-004):** v1 blanket-skipped ("conservative" — false: for
rate>0 longs an under-charge is OPTIMISTIC edge fabrication). v2 split on
`_pending_native_exit_reason` plus a `deferred_funding_boundaries` recovery
queue — round 2 proved that machinery broken: (i) its "charge when the exit
resolved REJECTED" trigger is DEAD CODE, because `_handle_exit_rejection`
(:3496-3651) never clears `_pending_native_exit` (not even past
`_MAX_EXIT_REJECTION_RETRIES` — it logs CRITICAL and keeps the flag), so no
observable state transition "was rejected, now riding open" exists; (ii)
reason strings can NOT discriminate — bracket fills (:2636-2640) and legacy
bar-exit price polls (reason set at :2372/:2304) SHARE `stop_loss`/
`take_profit_1/2`; (iii) a rejected full exit keeps the position and dict
alive anyway, so a queue was never needed. **v3 removes the queue entirely**
and charges by WHO HOLDS AT THE BAR-CLOSE INSTANT, read off three mutually
exclusive code states that exist at the accrual point (post-exit-loop —
verified against `yaml_signal_strategy.py`):

- **(a) Still open** — `_native_open_trade is not None`: the position rode
  through the settlement instant → **CHARGE** the open-trade dict (JA-002
  qty rule). This transparently covers the rejected-exit-rides-on case that
  v2's queue tried to handle — with a subtlety the design must name (JA3-003):
  a rejected *partial* exit (:2373 path) and the sync `close_all_positions`
  exception (:2313-2320, returns before the inline close) both keep
  `_native_open_trade` alive → charged by case (a). But a rejected *full*
  condition exit in the async backtest path has ALREADY been through
  `_process_exit_inline` (stash + `_native_open_trade=None` at :1657-1658,
  `_pending_native_exit` cleared at :1648), so the rider lives in the STASH
  (status OPEN, never cleared because `on_position_closed` never fires) and is
  charged by **case (b)** each crossing. Either way the boundary lands in
  exactly one holder (single-holder resolution + half-open cursor windows
  partition time) — no dropped or double-charged boundary, no deferral, no
  recovery trigger.
- **(b) Closed THIS bar by a condition/seg_close exit** —
  `_native_open_trade is None` AND `_native_ledger_trade_pending_close` is
  set with `status == "OPEN"`: the stash is produced ONLY by
  `_process_exit_inline` (:1642-1658), reached exclusively from
  `_submit_native_exit`'s full-close branch — i.e. exits DECIDED at
  `seg_close`, the settlement instant itself (max_hold,
  context_invalidation, YAML exit conditions; in legacy bar-exit mode also
  the bar-close SL/TP heuristic polls). On the real venue the funding
  snapshot lands at the timestamp before the resulting market order fills →
  **CHARGE THE STASH**: `stash["accrued_funding"] += cf`. This is
  stash-aware accrual (fixes R2-001): the async `on_position_closed`
  (:3356-3384) resolves `trade_to_close` to this same stash dict and the
  existing JD-005 fold (`trade_to_close["accrued_funding"]`) books it —
  event dispatch order guarantees the stash survives to the accrual point
  (fills/PositionClosed emitted during the exit loop drain AFTER `on_bar`
  returns; the phantom-row fix at :2496-2532 is direct in-code evidence:
  the exit fill arrives with `_native_open_trade` already nulled by the
  inline close). The R2-001 charge golden doubles as the tripwire for this
  dispatch-ordering assumption — if a future Nautilus dispatched
  PositionClosed synchronously inside `close_all_positions`, that golden
  breaks loudly.
- **(c) Flat with an intrabar bracket fill this bar** — both slots None, and
  the per-bar stamp `_funding_intrabar_fill_entry_time_ns` (see below) shows
  a bracket exit fill occurred for a position that had held before `b`: the
  position exited intrabar strictly BEFORE the bar-close instant → **SKIP**,
  `funding_windows_skipped_inflight += 1` (MANDATORY counter, exported).

**Legacy bar-exit disclosure:** in `--legacy-bar-exits` / non-bracket mode,
SL/TP polls resolve AT bar close by model definition, so they land in case
(b) and are CHARGED. The true venue fill would have been intrabar (skip);
charging is the **sign-dependent** conservative direction (see the caveat
below) and is an inherent, documented approximation of the legacy bar-close
exit model itself — same disclosure class as its `low→high→close` ordering
heuristic.

### Conservative-bias tie-breaker for ADR-0008 ambiguity (v1 residual, disclosed)

In native bracket mode a bracket SL/TP fill arrives as an ASYNC event
cascade that may NOT have fully drained by the time `_accrue_funding` runs
(ADR-0008): a position that actually filled a full-close bracket intrabar
can still LOOK open (case (a)) at accrual time — `_pending_native_exit` set
with `source == "bracket_fill"` (:2695-2702) while `_native_open_trade` is
still non-None. The same state also legitimately means a PARTIAL first
slice (position genuinely still open — see the BUG-1 comment at
:2707-2724). Resolution: **CHARGE** and increment `funding_ambiguous_charged`
(disclosure annotation on the charged bucket, mirroring the `breach_but_escaped`
metric-only posture).

**Sign caveat (JA3-002) — the "conservative" claim is sign-dependent, not
universal.** `cf = −side_sign·qty·close·rate`. When the ambiguously-charged
window would be a **debit** (e.g. long, rate>0), charging it is pessimistic —
the safe direction that never fabricates edge. But when the rate is
**negative** (recurrent on BTCUSDT in bear stretches, so a long's charge is a
CREDIT), charging a window the venue would not have charged is a small
*optimistic* credit — edge fabrication, bounded to one 8h window (~0.01%
typical, up to the documented 0.1–1% spikes). Magnitude is small and every
occurrence is counted in `funding_ambiguous_charged` regardless of sign, so
the mechanism is acceptable and auditable — but the honesty posture is
"conservative when the charge is a debit; a bounded, counted optimistic credit
when the rate is negative," NOT universal pessimism. Same caveat applies to
the legacy bar-exit charge above. This is the v3 residual, analogous to the
liquidation halt's disclosed intrabar residuals — a documented v1 limitation,
never a silent assumption.

### Boundary accounting invariant (R2-005 / JD-B-202)

Every **in-scope** boundary (a boundary `b` in `(prev, close]` for which a
holder existed with `entry_time_ms ≤ b` — open trade, OPEN stash, or
intrabar-fill stamp) lands in EXACTLY ONE bucket, decided in this fixed
order:

1. holder resolution → intrabar-fill flat → `funding_windows_skipped_inflight`
   (no rate lookup performed);
2. rate lookup → `None` → `funding_windows_missing`;
3. qty resolution → both `remaining_quantity` and `entry_quantity`
   absent/None/non-positive → `funding_windows_skipped_no_qty` (R2-007 —
   skip the window, rate-limited WARNING, never `None` arithmetic);
4. otherwise → charge → `funding_windows_charged`
   (+ `funding_ambiguous_charged` annotation when the ADR-0008 tie-breaker
   applied — an annotation SUBSET of charged, never a separate bucket).

Boundaries crossed genuinely flat (no holder in scope, or `entry_time_ms >
b`) are out of scope — counted in NO bucket, by design (nothing was held at
the timestamp). With the deferral queue removed there is NO "unresolved
boundary" state to leak to END_OF_DATA: every in-scope boundary resolves at
its own settlement bar; a position that rides to EOD has all its boundaries
already bucketed as charged/missing/no-qty, and its accrued-but-unbooked
`accrued_funding` reaches equity via the widened EOD gate (JD-001) and is
disclosed via `unscored_open_funding`.

**Named corner (JA3-003) — stash surviving to EOD.** The widened EOD gate
fires off `_native_open_trade` (:4630-4635) and does NOT force-close a stash
(R5-12, :4643-4650). So funding accrued onto a `_native_ledger_trade_pending_close`
stash (case (b)) that never receives its `on_position_closed` before END_OF_DATA
would stay unbooked — surfaced only by the `funding_total` (strategy) vs
`total_funding` (Σ row) cross-check mismatch. R5-12 declares this stash-survives-
to-EOD state unreachable under NautilusTrader's close cascade (the PositionClosed
always drains), so severity is WARNING, not a live leak — but the design names it
explicitly rather than resting on a blanket "always reaches equity" claim, and the
cross-check is the tripwire if R5-12's assumption ever breaks.

### Exit-state discriminator — exact fields and values (R2-004, pinned)

Reason strings are NOT usable as a discriminator: bracket fills tag
`stop_loss`/`take_profit_1`/`take_profit_2` at :2636-2640 and the legacy
bar-exit poll sets the SAME strings via `exit_signal.reason` (:2372 partial,
:2304 full). The discriminator is STRUCTURAL, from fields verified in code:

| Accrual-time state (post-exit-loop) | Producer (code site) | Meaning | Action |
|---|---|---|---|
| `_native_open_trade is not None` and (`_pending_native_exit is None` or `_pending_native_exit.get("source") != "bracket_fill"`) | riding position; or partial/full condition exit in flight (dicts at :2304/:2373 carry NO `source` key) | held at bar close | CHARGE open trade |
| `_native_open_trade is not None` and `_pending_native_exit.get("source") == "bracket_fill"` | on_order_filled bracket branch (:2695-2702) — the ONLY producer of this source value | bracket fill this bar: undrained full close OR partial slice (ambiguous, ADR-0008) | CHARGE open trade + `funding_ambiguous_charged` |
| `_native_open_trade is None` and `_native_ledger_trade_pending_close` set, `status == "OPEN"` | `_process_exit_inline` :1657-1658 — the ONLY stash producer; reached only via `_submit_native_exit` full close (seg_close-decided) | condition/seg_close exit this bar, funding snapshot precedes the fill | CHARGE stash |
| both None, `_funding_intrabar_fill_entry_time_ns` stamp set with `stamp // 1_000_000 ≤ b` | stamp written at the bracket-fill site (below); cascade fully drained pre-`on_bar` | flat at the settlement instant (intrabar exit) | SKIP + `funding_windows_skipped_inflight` |
| both None, no stamp (or `entry_time_ms > b`) | — | genuinely flat / never held before `b` | out of scope, no bucket |

(`source == "on_stop"` (:640) exists only in the on_stop force-close, after
the last bar — it never coexists with a bar accrual.)

**Minimal new state (recorded at the exit-close site):**
`_funding_intrabar_fill_entry_time_ns: int | None` — set in
`on_order_filled`'s bracket branch (the `_bracket_reason is not None` block,
where `_native_open_trade` is still bound, :2616+) to
`self._native_open_trade.get("entry_time")`; cleared at the END of every
`_accrue_funding` call (per-bar scope). It survives `on_position_closed`
nulling the trade dict, which is exactly what lets the drained-fill SKIP be
COUNTED instead of silently unobservable. No other new per-trade or
per-run state is needed — `deferred_funding_boundaries` is GONE.

**Stamp-staleness residual (JA3-004).** The clear-site is "end of every
`_accrue_funding` call," which depends on the seam actually RUNNING each bar.
The `ohlcv_close` startup guard early-returns from `on_bar` BEFORE the accrual
seam (:1036-1039), so a bar skipped there neither advances the cursor nor
clears the stamp: a bracket fill stamped during such a startup bar could
survive to the next accrual and, if `stamp_ms ≤ b`, be bucketed
`skipped_inflight` for a boundary the position was genuinely flat through —
a one-count counter-exclusivity nick with ZERO money impact. Startup-only and
near-unreachable (a fresh backtest has no open position, hence no bracket fill,
before the first non-skipped bar). Documented, not guarded; if it ever
matters, clearing the stamp inside the startup early-return closes it.

### Time-domain contract (R2-003, CRITICAL, resolved)

Two time domains meet at the boundary guard and they are NOT the same unit:

- `trade["entry_time"]` on native rows is a raw Nautilus `ts_event` in
  **NANOSECONDS** (stamped from `fill.get("ts_event")` at :2566; the EOD
  synthetic close even scales ms→ns at :4666-4673 explicitly to stay
  consistent with it).
- The funding cursor and boundaries are int epoch-**MILLISECONDS** (JA-009).

**Chosen domain: MILLISECONDS.** Everywhere an entry time meets a boundary,
convert once at the comparison site with integer floor division:

    entry_time_ms = trade["entry_time"] // 1_000_000     # ns → ms, exact int
    charge only if entry_time_ms <= b_ms

The same rule applies to the stamp
(`_funding_intrabar_fill_entry_time_ns // 1_000_000 ≤ b_ms`) and to any
future funding-side read of `entry_time`. Boundaries/cursor stay int-ms
(unchanged from JA-009); nothing on the funding side ever holds a mixed-unit
value. A dedicated units regression test pins this (Testing Strategy). The
backtest-only scope means the resume path (which may seed `entry_time` from
a persisted payload) never reaches this seam.

### Q3 — Missing-window policy (CONFIRMED: skip + disclose, never refuse)

Per crossed boundary with no rate in the table: **skip that window's charge**,
emit ONE rate-limited warning (first occurrence at WARNING, rest DEBUG — the
`_record_liq_table_error` :4186 pattern), increment `funding_windows_missing`.
`funding_modeled` stays True (the run IS modeling funding where data exists);
the gap is disclosed via `funding_windows_missing` + coverage range in the
report. Mirrors the OI under-seed skip+disclose policy exactly. Never fabricate
rate 0.0 as "modeled". Whole-run degradation to `funding_modeled=False`
happens ONLY when the table is absent/invalid (loader `FundingTableError`) or
the flag is off.

**Coverage banner (JA-011, adopted):** when
`funding_windows_missing / (funding_windows_charged + funding_windows_missing)
> 0.05`, the runner emits a LOUD report banner ("FUNDING: PARTIAL COVERAGE —
N of M windows missing; PnL optimistic for holds in uncovered ranges") and
metrics gain `funding_coverage: "full" | "partial" | "none"` alongside the
boolean `funding_modeled` — mirroring the OI under-seed warning posture.

### Q4 — Same-bar ordering vs the liquidation halt (DECIDED: funding FIRST, WB includes funding)

**(a) Ordering:** `_accrue_funding(bar)` runs **AFTER the exit loop, BEFORE
`_check_liquidation`** (new call between :1188's predecessors — see Data Flow).
Rationale: the funding debit is a real cash obligation crystallized AT the
settlement instant (= this bar's close). The liquidation check computed at the
same bar-close must see the wallet as the venue would: post-funding. Accruing
after `_check_liquidation` would let a funding-bled position escape a halt the
real venue would have executed at/after settlement — an optimistic-edge leak.

**(b) WB formula:** `_compute_liq_snapshot` (:4242) changes to

    wb = _native_current_equity − entry_fee_open + accrued_funding   # signed

(`accrued_funding` positive = credit raises WB → liq further away; debit
lowers WB → liq closer to entry). Applied only when
`accrued_funding != 0.0` so untouched runs stay bit-exact at the byte level.

**Degenerate-guard interaction (revised per JA-008):** the existing
`wb <= 0.0` guard (:4268) now also covers "position bled dry by funding" — it
skips the halt (no non-physical liq price, no fabricated liquidation PROFIT)
and the position continues to a normal exit. But unlike the fee-depleted case,
a funding-driven wb≤0 means the real account was almost certainly LIQUIDATED
while the backtest rides on — a blind spot that must not be silent. When the
guard skip fires with `accrued_funding != 0.0`, increment
`liq_guard_skips_funding_depleted` and log once (rate-limited WARNING); the
counter is surfaced in the report next to `breach_but_escaped` (same
metric-only disclosure class, never touches the ledger). A funding CREDIT can
only raise WB, never trip the guard spuriously. **Graceful-disable
interaction:** if the funding table fail-softs mid-run, `accrued_funding`
simply stops growing (no retroactive un-accrual — already-accrued windows were
validly charged and are disclosed); the WB term keeps the already-accrued
amount. **Bar-start snapshot (`_liq_snapshot_bar_start`, :1066):** computed
pre-accrual, it sees funding through the PREVIOUS bar — acceptable: it feeds
only the metric-only `breach_but_escaped` disclosure, never the ledger.
**Determinism:** the ordering is a fixed synchronous sequence inside `on_bar`;
all inputs are bar data + table lookups — pure arithmetic, byte-identical.

Inside `_fire_liquidation_halt` (:4488), the halt delta becomes
`delta = leg_pnl_component − entry_fee_open + accrued_funding` — this bar's
settlement (if any) was already accrued before the check, so a liquidation on a
settlement bar books that window's funding too.

### Q5 — Cribado cache impact (VERIFIED: NO rebuild forced)

`_compute_hash_for_backend_nautilus` (cache.py:299–377) hashes:
`indicators/{general,orderflow,technical}`, 11 specific backtest-core files
(bar_snapshot_actor, engine_runner, adapter, catalog_helpers, actor_planner,
base_accumulator_actor, klines/klines_1d/oi_lookup, cache_build_core,
data_loader), and the **cache-relevant field defs** of config.py.
`yaml_signal_strategy.py`, `metrics.py`, `run_backtest_nautilus.py`, and the
new `funding_rates.py` are NOT hashed. The only trap: config-field hashing is
**blacklist-based fail-closed** (cache.py:185) — a new unclassified field
enters the hash and forces a needless rebuild. Therefore
`funding_settlement_enabled` MUST be added to
`_CACHE_EXECUTION_ONLY_CONFIG_FIELDS` (it is execution-only by inspection:
funding books at the strategy PnL layer, never in the cached indicator
stream). With that one line, the code_hash is unchanged → **no Cribado
rebuild**. (Observation, out of scope: `liquidation_halt_enabled` was NOT
blacklisted and already lives in the current hash — leaving it alone keeps
existing caches valid.)

## Downloader & Table Grid Contract (JA-001, CRITICAL, resolved)

Binance `/fapi/v1/fundingRate` returns `fundingTime` with **millisecond
jitter** (e.g. `…28800007`), NOT exact multiples of 28 800 000 ms. v1's
exact-`funding_time_ms` lookup would therefore miss almost every real window →
silent mass `funding_windows_missing` while `funding_modeled=True` — the worst
failure mode (looks modeled, charges nothing). Fix lives **at the
downloader**, keeping the loader's exact-match lookup:

- `scripts/download_funding_history.py` snaps each returned `fundingTime` to
  the NEAREST 8h UTC grid point using PURE INTEGER arithmetic — no float
  `round()` (R2-006): `snap = ((t + 14_400_000) // 28_800_000) * 28_800_000`
  (add half-window, floor-divide) — validates `abs(t − snap) ≤ 5_000 ms`,
  and stores the
  SNAPPED grid timestamp. A row whose snap distance exceeds the tolerance is
  rejected and flagged in the script output (never silently kept or silently
  snapped from far away — that would indicate a Binance schedule change or
  corrupt data). Duplicate rows snapping to the same grid point → error
  (idempotent merge dedupes identical rows first).
- **Snapping a timestamp is NOT interpolation:** the rate value is stored
  verbatim; no rate is fabricated for any window. Q3's no-interpolation rule
  is untouched — snapping only normalizes the KEY Binance itself intends as
  "the 8h settlement at 00:00/08:00/16:00 UTC".
- **Loader sanity check:** `load_table` validates that EVERY row's
  `funding_time_ms % 28_800_000 == 0`; any off-grid row →
  `FundingTableError`. This both catches a hand-edited/stale unsnapped table
  and fail-safes a future Binance funding-interval change (e.g. a move to 4h
  windows would land rows off the 8h grid → loud disable, never silent
  half-modeling).
- A jitter fixture test (raw API-shaped rows with ±ms jitter → snapped table →
  every window found) pins the contract end-to-end.

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|---|---|---|---|
| Accrual visibility | `accrued_funding` on `_native_open_trade` dict, mid-hold; equity/`_native_last_realized_pnl` untouched until close. Initialized to `0.0` at ALL THREE dict sites: the PRIMARY entry-construction site of `_native_open_trade` (:2563, where `entry_time`/`entry_quantity` are stamped) AND both remainder-leg whitelist build sites (JD-007/R2-005). The same 3-site rule applies to EVERY per-trade funding field — after the v3 queue removal, `accrued_funding` is the only one | Mutate `_native_current_equity` per settlement | Mid-hold equity mutation desynchronizes the NT cumulative-delta machinery (`_partial_pnl_baseline`, `_native_last_realized_pnl`) → corrupts partial-leg PnL attribution; the mtm-drawdown precedent (:3817) proves the observe-don't-mutate seam. Explicit init at all three construction sites removes any `dict.get` default ambiguity |
| Notional qty | `trade["remaining_quantity"]` when present and > 0, else `trade["entry_quantity"]` — read the LIVE field, never `_native_open_trade_quantity()` | The helper (v1 choice) | JA-002: the helper returns the ORIGINAL qty during the multi-slice TP1 deferral window (possibly many bars) → systematic overcharge; `_compute_liq_snapshot`'s helper use is a latent pre-existing flaw, not a precedent |
| Close-time booking | Fold into the FINAL close's cumulative snapshot payload AND the row's `realized_pnl` **in sync** (two reads of the same `accrued_funding` value inside `on_position_closed`): snapshot = `nt_cumulative + accrued_funding`; row `realized_pnl` gets the same adjusted delta (⇒ `pnl_net`, export :956). Fold applied only when `accrued_funding != 0.0` (JA-010 — handles `−0.0`, makes the no-crossing byte-identical claim true by construction). **Fold source rule (JD-005 third site):** the fold reads `trade_to_close["accrued_funding"]` — the dict being closed — never `self._native_open_trade`; on the same-bar re-entry path the close resolves against the `_native_ledger_trade_pending_close` stash while `self._native_open_trade` is already the NEW position (zero funding) | Separate funding equity snapshot / separate ledger row; reading `self._native_open_trade` at fold time | Phantom-row prohibition; cumulative-delta shape is EXACTLY what F9 reconciles (R2-002 precedent). Baseline resets to 0 at next `on_position_opened` (:2924) so the injected funding cannot leak into the next position. Reading the stash-resolved dict prevents both losing the closed trade's funding and mischarging the new one |
| Partial-close attribution | At BOTH split sites (`_record_native_partial_close` + deferred finalize ~:3258): **pop `accrued_funding` off the dict that becomes the CLOSED partial leg (leg stamps 0 / no funding key contribution) and explicitly copy the popped value onto the remainder leg** — the remainder is built from a field WHITELIST, so `accrued_funding` (and `entry_time`) must be listed explicitly or they silently vanish (JD-005/JA-005). (v3: `deferred_funding_boundaries` no longer exists — nothing else to carry) | Pro-rate funding across legs; rely on the whitelist copying "everything" | Funding was charged on the qty held at each settlement — position-level, not leg-level. Both split sites mutate the ORIGINAL dict into the closed leg, so without the pop+copy the funding would book on the partial (early, wrong qty basis) and vanish from the remainder. Test: closed-partial rows carry zero funding |
| Boundary cursor | Strategy-owned `_funding_prev_bar_close_ms: int | None`, advanced EVERY 5m bar (even flat); boundaries = `28_800_000`-ms **integer** multiples in `(prev, close]` — all cursor/boundary arithmetic in INT milliseconds, no float modulo (JA-009). First bar: `prev is None → set cursor = this bar's close_ms, charge NOTHING` | Reuse `_last_bar_close_ms`; float arithmetic | :1045 overwrites `_last_bar_close_ms` at the top of `on_bar` before the accrual step runs; a dedicated cursor also guarantees boundaries crossed while FLAT are consumed, never retro-charged. Float modulo on epoch-ms is a precision footgun; ints are exact |
| Gap-entry guard | Charge boundary `b` only if `trade["entry_time"] // 1_000_000 ≤ b` — entry_time is ns, boundaries are int-ms; ONE floor-division at the comparison site (R2-003, see Time-domain contract). Remainder legs copy `entry_time` (partial-carry whitelist) | Charge every boundary in `(prev, close]` unconditionally; ns-domain boundaries | JA-004: on a data gap spanning a boundary while FLAT followed by an entry post-gap, the window `(prev, close]` can contain a boundary the position NEVER held → retro-charge. The entry_time predicate makes "held at the timestamp" literal. ns boundaries rejected: the cursor machinery is already int-ms (JA-009) and ms is the native domain of the 8h grid |
| Settlement-bar exit | Charge whoever holds at the bar-close instant, discriminated STRUCTURALLY (R2-004 table): open trade → charge; open trade + `_pending_native_exit["source"] == "bracket_fill"` → charge + `funding_ambiguous_charged` (ADR-0008 tie-breaker, conservative); OPEN stash (`_native_ledger_trade_pending_close`) → charge the stash (R2-001); flat + intrabar-fill stamp → skip + `funding_windows_skipped_inflight`. NO deferral queue | v1 blanket skip; v2 reason-string split + `deferred_funding_boundaries` queue | Blanket skip = optimistic under-charge on grid-aligned max_hold exits. The v2 queue's recovery trigger was DEAD CODE (`_handle_exit_rejection` never clears `_pending_native_exit`) and reason strings are shared between bracket fills and legacy polls — structural state is the only truthful discriminator, and a rejected exit keeps the trade dict alive so no deferral is ever needed |
| Rate table format | JSON: `{schema_version, symbol, source_url, retrieved_at_utc, rows: [[funding_time_ms, rate], ...]}` sorted ascending, `funding_time_ms` SNAPPED to the 8h grid at download time (see Grid Contract), exact-key lookup | Parquet / per-day files; nearest-match lookup in the loader | ~3 rows/day → tiny; JSON matches the MMR table precedent, human-auditable, versioned. Snapped keys keep the loader exact-match (no tolerance logic in the hot path) and NO interpolation (Q3) |
| Table location | `data/btcusdt/funding_rate/funding_rates.json` (gitignored, owner-fetched via `scripts/download_funding_history.py`) | Committed like MMR JSON | Historical market data (like aggTrades), not a small static schedule; grows daily; owner-run network step per repo convention |
| Fail-soft & log posture | `FundingTableError` on schema/sanity violations (non-monotonic times, off-grid `funding_time_ms`, `abs(rate) > 0.0075` Binance BTCUSDT cap, unparsable) → **CRITICAL** log; **file-not-found → INFO** ("funding table not provisioned; funding_modeled=False") — NOT critical (JA-007). Both paths non-crashing: strategy catches once → `_record_funding_table_error` → accrual disabled, `funding_modeled=False` | Crash; uniform `logger.critical` like the liq table | The liq MMR table is COMMITTED — its absence is repo corruption, hence CRITICAL. The funding table is GITIGNORED and legitimately absent on a fresh clone — screaming CRITICAL for the expected un-provisioned state trains operators to ignore CRITICAL. Schema violation = provisioned-but-broken = genuinely CRITICAL |
| pnl_gross semantics | `native_trades_for_metrics` computes `pnl_gross = realized_pnl + entry_fee + exit_fee − accrued_funding` so `pnl_gross` stays **price-only** (its documented meaning); rows export `accrued_funding`; metrics gain `total_funding` (= Σ row funding, cross-checked against the strategy's `funding_total` counter) | Let funding leak into pnl_gross | JD-002: folding funding into `realized_pnl` would silently contaminate the documented pre-fee PRICE PnL. Netting it back out preserves the field's contract; funding is exposed as its own first-class column/metric, not smeared into price PnL |
| Enablement gate | **LANE conditions ONLY** — `_sim is None` AND `execution_mode == "nautilus_trade_fill"` AND `not live_mode` — plus `funding_settlement_enabled` (checked BEFORE any loader touch: R4-002 lesson, flag off ⇒ zero loader calls, so a corrupt table can't crash a `--no-funding-settlement` run) AND table-ok. **Explicitly NOT the 5-condition `_compute_liq_snapshot` gate (:4217-4223)**: its conditions 4–5 (`_native_open_trade is not None`, `status == "OPEN"`) would short-circuit on a condition-exit settlement bar (where `_native_open_trade` is already None), making case (b) stash-charge (the R2-001 flagship fix) and case (c) `skipped_inflight` UNREACHABLE. The open/stash/flat split belongs exclusively to holder resolution below, never to the gate. | Gate only the charge; or reuse the liq 5-cond gate verbatim | The C-fix precedent (:1057) — the rollback flag must disable the whole path, including table loading — but the open-trade/status conditions are holder-resolution logic, not lane-enablement, and folding them into the gate re-breaks R2-001 (JA3-001) |

## Data Flow

    on_bar(5m)                                          [yaml_signal_strategy.py]
      ├ :1045 _last_bar_close_ms/price updated
      ├ :1056 liq bar-start sampling (pre-accrual — metric-only consumer)
      ├ :1076 _update_mtm_drawdown
      ├ :1078+ EXIT LOOP (SL/TP/condition)                          unchanged
      ├ _accrue_funding(bar)                                            NEW
      │    ├ prev = _funding_prev_bar_close_ms (int); if None →
      │    │       cursor = close_ms, RETURN (charge nothing)   [JA-009]
      │    ├ advance cursor to close_ms (ALWAYS, even flat)
      │    ├ gate: flag on AND lane-only gate (_sim is None, nautilus_trade_fill, not live_mode) AND table ok
      │    │        # NOT the 5-cond gate — holder resolution (below) owns the open/stash/flat split (JA3-001)
      │    ├ holder = _native_open_trade                    (case a/b amb.)
      │    │       or OPEN _native_ledger_trade_pending_close (case b)
      │    │       or None                                   (case c/flat)
      │    ├ for each int 8h boundary b_ms in (prev, close_ms]:
      │    │    if holder is None:
      │    │       stamp = _funding_intrabar_fill_entry_time_ns
      │    │       if stamp and stamp // 1_000_000 <= b_ms →
      │    │          funding_windows_skipped_inflight += 1   [JA-003a/c]
      │    │       else → out of scope (genuinely flat)
      │    │       continue
      │    │    if holder["entry_time"] // 1_000_000 > b_ms → out of
      │    │       scope (never held)                 [JA-004 + R2-003]
      │    │    rate = funding_rates.get_rate(b_ms)
      │    │    None → funding_windows_missing += 1, rate-limited warn
      │    │    qty = remaining_quantity if present&>0 else entry_quantity
      │    │    both unusable → funding_windows_skipped_no_qty++ [R2-007]
      │    │    else → cf = −side_sign·qty·bar.close·rate        [JA-002]
      │    │           holder["accrued_funding"] += cf   (stash-aware,
      │    │           R2-001: on_position_closed books the stash later)
      │    │           funding_windows_charged += 1; funding_total += cf
      │    │           if _pending_native_exit.source == "bracket_fill"
      │    │              and holder is _native_open_trade →
      │    │              funding_ambiguous_charged += 1     [ADR-0008]
      │    ├ _funding_intrabar_fill_entry_time_ns = None  (per-bar stamp)
      │    └ pure accrual: NO equity / NT-cumulative mutation
      ├ :1188 _check_liquidation          (WB includes accrued_funding;
      │        wb≤0 skip with funding≠0 → liq_guard_skips_funding_depleted)
      └ _evaluate
    CLOSE PATHS (terminal only — partials carry, never book):
      normal full close  → fold source = trade_to_close (stash-aware, JD-005);
                           if accrued_funding != 0.0: snapshot payload AND row
                           realized_pnl both get nt_cumulative + accrued_funding
      liquidation halt   → delta = leg_pnl − entry_fee_open + accrued_funding
      EOD synthetic      → gate: if _fee_booked or accrued_funding != 0.0:
                           payload = (−entry_fee if _fee_booked else 0.0)
                                     + accrued_funding             [JD-001]
                           stamps: eod_fee_booked_to_equity (fee case) and
                           eod_funding_booked_to_equity (funding case) —
                           INDEPENDENT stamps, either/both may fire

**EOD gate widening (JD-001/JA-006, CRITICAL, resolved):** today the EOD
synthetic snapshot fires only under `if _fee_booked:` (fee still un-booked).
A partial-then-EOD-open position has `_native_position_snapshot_fired=True` ⇒
`_fee_booked=False`, so under the v1 design its accrued funding would get NO
snapshot: funding never reaches equity, and either `reconcile_three_way`
breaks by exactly the funding amount (if the row stamps anyway) or the funding
vanishes silently (if it doesn't). v2 widens the gate to
`if _fee_booked or accrued_funding != 0.0:` with the payload above, and keeps
`eod_fee_booked_to_equity` / `eod_funding_booked_to_equity` as independent
row stamps — the reconcile symmetry below is CONDITIONAL on this fix. The
compound golden (partial-TP → remainder rides an 8h settlement → EOD-open) is
mandatory.

## Reconcile Symmetry (metrics.py:713)

`reconcile_three_way` gains a **signed** `unscored_open_funding` term, exactly
symmetric to `unscored_open_fees` (:749–779): summed from rows stamping
`eod_funding_booked_to_equity` (EOD-open case only — a scored close already
carries funding inside `pnl_net`);
`expected_final = initial + Σpnl − unscored_open_fees + unscored_open_funding`
(normal branch; floor-masked branch stays `initial + Σscored`, same as fees).
Exported in the reconciliation dict. No formula change for runs without an
EOD-open funded position ⇒ bit-exact.

## Interfaces

```python
# backend_nautilus/backtest/funding_rates.py  (mirrors margin_tiers.py)
class FundingTableError(Exception): ...
def load_table(path: Path | None = None) -> None      # cached; raises FundingTableError
                                                       # (validates 8h-grid alignment, JA-001)
def get_rate(funding_time_ms: int) -> float | None    # exact-match on snapped grid keys
def table_meta() -> dict | None                       # {retrieved_at_utc, coverage_from_ms, coverage_to_ms, rows}

# BacktestConfig (config.py)
funding_settlement_enabled: bool = True                # + blacklist entry in cache.py

# Strategy state — reset ONLY via _reset_funding_run_state() from on_start
_funding_prev_bar_close_ms: int | None                 # INT ms (JA-009)
_funding_intrabar_fill_entry_time_ns: int | None       # per-bar stamp (R2-004)
_funding_table_error: str | None
funding_windows_charged: int; funding_windows_missing: int
funding_windows_skipped_inflight: int                  # MANDATORY (JA-003)
funding_windows_skipped_no_qty: int                    # R2-007
funding_ambiguous_charged: int                         # ADR-0008 tie-breaker
liq_guard_skips_funding_depleted: int                  # JA-008
funding_total: float
```

**Run-state reset (JD-B-203, mandatory shape):** a DEDICATED
`_reset_funding_run_state()` method, called from `on_start` (alongside the
liquidation-halt JA2-001 reset block — see the :664-670 on_stop comment
documenting why). It resets, exhaustively: `_funding_prev_bar_close_ms =
None`, `_funding_intrabar_fill_entry_time_ns = None`, `_funding_table_error
= None`, `funding_windows_charged = 0`, `funding_windows_missing = 0`,
`funding_windows_skipped_inflight = 0`, `funding_windows_skipped_no_qty =
0`, `funding_ambiguous_charged = 0`, `liq_guard_skips_funding_depleted = 0`,
`funding_total = 0.0`. These fields must **NOT be cleared in `on_stop`**:
`on_stop` runs inside `engine.end()` BEFORE the runner's metrics annotation
(`_annotate_native_execution_metrics`, run_backtest_nautilus.py) reads the
counters — clearing there would permanently zero the report, exactly the
JA2-001 bug the liquidation halt already hit. A reused-instance test pins
that a second `on_start` yields fresh counters while a completed run's
counters remain readable post-`on_stop`.

Runner (`run_backtest_nautilus.py`): `--no-funding-settlement`;
`funding_modeled = enabled AND table loaded AND _funding_table_error is None`
(post-run re-check, the JA2-002 pattern at :1246–1256); metrics gain
`funding_table_retrieved_at`, `funding_windows_charged/missing/
skipped_inflight/skipped_no_qty`, `funding_ambiguous_charged`,
`funding_total`, `total_funding` (row-sum cross-check),
`funding_coverage` tri-state, `liq_guard_skips_funding_depleted`; :2601
hardcode replaced; report banner: modeled → "Funding: MODELED (N windows,
total ±X USDT[, M missing][, K skipped in-flight])", partial coverage → loud
PARTIAL banner (JA-011), else keep today's NOT-MODELED line + reason.

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/backtest/funding_rates.py` | Create | Loader, validation (incl. 8h-grid check), `get_rate`, `table_meta`, `FundingTableError`; INFO-vs-CRITICAL log split |
| `scripts/download_funding_history.py` | Create | Owner-run fetch `/fapi/v1/fundingRate` (paged, 1000/req) → JSON table; **snap fundingTime to 8h grid, reject snap-distance > 5s**; idempotent merge |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modify | `_accrue_funding` seam (post-exit-loop, pre-`_check_liquidation`); notional from live `remaining_quantity` (+ R2-007 no-qty skip); STRUCTURAL exit-state discriminator (R2-004 table) incl. stash-aware charge (R2-001) + ADR-0008 conservative-ambiguity charge + `_funding_intrabar_fill_entry_time_ns` stamp at the bracket-fill site; ns→ms entry_time guard (R2-003); WB term + funding-depleted skip counter; fold (stash-aware, gated, snapshot+row in sync) in normal close, `_fire_liquidation_halt`, widened EOD gate (+ `eod_funding_booked_to_equity`); pop+copy at BOTH partial-split sites; `accrued_funding` init at all 3 dict sites; `_record_funding_table_error`; pnl_gross funding net-out in `native_trades_for_metrics`; `_reset_funding_run_state()` from `on_start` ONLY (JD-B-203); export stamps |
| `backend_nautilus/backtest/config.py` | Modify | `funding_settlement_enabled: bool = True` |
| `backend_nautilus/backtest/cache.py` | Modify | Add field to `_CACHE_EXECUTION_ONLY_CONFIG_FIELDS` (Q5 — one line, keeps code_hash stable) |
| `backend_nautilus/backtest/metrics.py` | Modify | `unscored_open_funding` in `reconcile_three_way`; `total_funding` |
| `scripts/run_backtest_nautilus.py` | Modify | CLI flag, `funding_modeled` truth, disclosure metrics, banners (incl. partial-coverage) |
| `backend_nautilus/tests/test_funding_settlement_*.py` | Create | See Testing Strategy (synthetic fixtures — no network, no real table) |

## Determinism

Boundaries derive from `bar.ts_event` INT-ms arithmetic (sim-time; zero
wall-clock; no float modulo). Accrual is pure arithmetic over bar data + a
frozen table, executed at a fixed point in a synchronous `on_bar` sequence.
Disabled flag, absent table, or no boundary crossed ⇒ the seam performs zero
mutations, the WB term is not applied, AND the close-time fold is not applied
(both behind the same `accrued_funding != 0.0` gate, JA-010) ⇒
**byte-identical to pre-change by construction** — gated by the determinism
test. Funding-active runs are deterministic by the same argument (same code
path every run).

## Testing Strategy

| Layer | What | How |
|---|---|---|
| Unit | Sign convention: LONG/rate>0 debits, LONG/rate<0 credits, SHORT mirrors; notional = funding_qty × bar.close | `test_funding_rates.py`, Binance published example values |
| Unit | Loader: schema/monotonicity/cap/**8h-grid** validation → `FundingTableError`; `get_rate` exact-match + None on gap; file-not-found → INFO + no error escalation vs schema violation → CRITICAL (JA-007) | synthetic JSON fixtures |
| Unit | **Jitter fixture (JA-001):** raw API-shaped rows with ±ms jitter → downloader snap → every boundary in a replay window resolves; snap-distance > 5s row rejected | downloader unit test, canned API payload |
| Golden | Multi-day hold crossing ≥3 boundaries: `accrued_funding` visible mid-hold, folded into `pnl_net` at close, equity delta exact, F9 `ok=True` | harness golden, synthetic rates |
| Golden | **Deferred-partial-settlement (JA-002):** TP1 fires, deferral window spans a settlement across multiple bars → funding charged on `remaining_quantity`, NOT `entry_quantity` | harness golden |
| Golden | Partial-TP then ride through another settlement: funding pops off the closed leg (row carries ZERO funding) and copies to remainder; books ONCE on terminal close | harness golden |
| Golden | **Compound EOD (JD-001):** partial-TP → remainder rides an 8h settlement → EOD-open: snapshot fires despite `_fee_booked=False`, `eod_funding_booked_to_equity` stamped, `unscored_open_funding` closes reconcile | harness golden |
| Golden | Same-bar re-entry (stash path): fold reads `trade_to_close["accrued_funding"]`; new position starts at 0 funding | harness golden |
| Behavior | **Condition-exit-on-settlement-bar CHARGE (R2-001):** max_hold/context_invalidation full close decided at a settlement boundary → the STASH (`_native_ledger_trade_pending_close`) receives the charge and `on_position_closed` books it into the row's `pnl_net` + equity snapshot (this golden is also the tripwire for the async-PositionClosed dispatch-ordering assumption) | harness golden |
| Behavior | **Bracket-fill-on-settlement-bar SKIP:** native bracket SL/TP fills intrabar and fully drains before `on_bar` → boundary NOT charged, `funding_windows_skipped_inflight += 1` via the `_funding_intrabar_fill_entry_time_ns` stamp; no other bucket touched | harness test |
| Behavior | **ADR-0008 conservative-ambiguity CHARGE:** position looks open at accrual with `_pending_native_exit["source"] == "bracket_fill"` (undrained/partial-slice) → boundary CHARGED + `funding_ambiguous_charged += 1` (annotation, charged bucket unchanged) | harness test |
| Behavior | **Rejected-exit-rides-on:** a full condition exit is venue-rejected past the retry ceiling (`_pending_native_exit` kept, `_native_open_trade` alive) → later boundaries charge NORMALLY via case (a) — proves no deferral machinery is needed | harness test |
| Unit | **Units regression (R2-003):** native row with ns `entry_time` vs int-ms boundary — guard charges iff `entry_time // 1_000_000 ≤ b_ms`; an ms-vs-ns raw comparison would flip the verdict and must fail | unit test |
| Unit | **Reused-instance reset (JD-B-203):** second `on_start` on the same strategy instance zeroes all funding run-state via `_reset_funding_run_state()`; counters remain READABLE after `on_stop` (never cleared there) | unit test |
| Unit | **Counter exclusivity (R2-005/JD-B-202):** for a synthetic run, `charged + missing + skipped_inflight + skipped_no_qty` equals the number of in-scope boundaries; no boundary double-counted; genuinely-flat boundaries in no bucket | unit test |
| Unit | **No-qty skip (R2-007):** both qty fields absent/None → window skipped + `funding_windows_skipped_no_qty`, no exception, no charge | unit test |
| Behavior | **Gap-entry no-retro-charge (JA-004):** flat data gap spans a boundary, entry post-gap → boundary NOT charged (`entry_time > b`); mid-hold gap boundaries ARE charged | harness test |
| Ordering | Same-bar settlement + liquidation: funding accrues FIRST, WB includes it, halt fires that the pre-funding WB would have missed (and inverse: credit saves the position) | `test_funding_liq_ordering.py` |
| Guard | `wb<=0` after funding debit → skip halt, no liquidation profit, `liq_guard_skips_funding_depleted` incremented (JA-008); flag OFF → zero loader calls (R4-002 mirror) | harness tests |
| Metrics | **pnl_gross excludes funding (JD-002):** funded closed trade's `pnl_gross` equals the un-funded run's price PnL; `total_funding` == Σ row funding == strategy `funding_total` | metrics unit test |
| Policy | Missing window: skip + `funding_windows_missing` + `funding_modeled=True`; >5% missing → `funding_coverage="partial"` + banner (JA-011); absent table: no-op + `funding_modeled=False` | harness tests |
| Determinism | Disabled / no-table / flat / **no-crossing** runs byte-identical to pre-change (fold + WB both gated on `accrued_funding != 0.0`, incl. `−0.0`) | `test_backtest_determinism` extension |
| Cache | `code_hash` unchanged with the new blacklisted field (regression pin) | `test cache hash stability` |

## Threat Matrix

N/A — no routing, shell, subprocess, VCS/PR automation, executable-file
classification, or process-integration boundary. The downloader is an
owner-run plain HTTP script (same class as `download_history.py`); its output
is never trusted blindly — the loader's schema/sanity/grid validation is the
ingestion guard.

## Migration / Rollout

Additive behind `funding_settlement_enabled` (default True + graceful no-op
without data ⇒ fresh clone behaves like today at INFO log level, never
CRITICAL; provisioned repo gets fidelity by default). Rollback:
`--no-funding-settlement` or revert seam/loader/config — disabled runs are
bit-exact, so a bad revert is caught by the determinism gate. No cache rebuild
(Q5). Owner runbook: run `scripts/download_funding_history.py
--from 2025-01-01`, verify reported coverage vs backtest window, done — no
other step. Binance serves full funding history (unlike OI's 30-day window),
so pre-Feb-13 windows ARE recoverable.

## JD-on-design round 1 resolutions

| Finding | Severity | Resolution (section) |
|---|---|---|
| JA-001 fundingTime jitter | CRITICAL | Downloader snaps to nearest 8h grid (≤5s tolerance, reject beyond); loader hard-validates grid alignment; snapping ≠ interpolation; jitter fixture test. → "Downloader & Table Grid Contract" |
| JA-002 full-qty during deferred partial | CRITICAL | Funding qty = live `remaining_quantity` if >0 else `entry_quantity`; helper use withdrawn; liq-snapshot "precedent" retracted (latent flaw, out-of-scope follow-up); deferred-partial golden. → Q1, Decisions "Notional qty" |
| JA-003 / JD-004 in-flight-exit skip mislabeled | CRITICAL | **SUPERSEDED IN v3** — the v2 reason-string split + `deferred_funding_boundaries` queue were found broken by round 2 (dead-code trigger, shared reason strings, ns/ms mismatch). Replaced by the structural hold-at-bar-close discriminator; `funding_windows_skipped_inflight` and the optimistic-bias honesty survive. → Q2 (v3), "Exit-state discriminator", round-2 table |
| JD-001 / JA-006 EOD funding dropped | CRITICAL | EOD gate widened to `if _fee_booked or accrued_funding != 0.0:`; payload `(−entry_fee if _fee_booked else 0.0) + accrued_funding`; independent `eod_funding_booked_to_equity` stamp; compound golden mandatory. → Data Flow "EOD gate widening" |
| JD-005 / JA-005 partial-carry + fold sites | WARNING | Pop off closed leg + explicit whitelist copy to remainder at BOTH split sites; fold mutates row AND snapshot payload in sync; THIRD fold source: read `trade_to_close["accrued_funding"]` on the `_native_ledger_trade_pending_close` stash path. → Decisions "Partial-close attribution", "Close-time booking" |
| JA-004 gap-entry retro-charge | WARNING | Charge boundary `b` only if `trade["entry_time"] ≤ b`; remainder legs copy `entry_time`; gap-entry fixture. → Decisions "Gap-entry guard" |
| JD-002 pnl_gross contamination | WARNING | `pnl_gross = realized_pnl + entry_fee + exit_fee − accrued_funding` (price-only preserved); rows export `accrued_funding`; `total_funding` metric. → Decisions "pnl_gross semantics" |
| JA-007 absent-vs-invalid log posture | WARNING | File-not-found → INFO ("not provisioned"); schema/sanity → CRITICAL; both non-crashing fail-soft. → Decisions "Fail-soft & log posture" |
| JA-008 funding-driven wb≤0 blind spot | WARNING | `liq_guard_skips_funding_depleted` counter + rate-limited WARNING when the wb≤0 skip fires with funding ≠ 0; surfaced beside `breach_but_escaped`. → Q4 degenerate guard |
| JA-009 float cursor / first bar | ADOPT | INT-ms cursor + int boundary arithmetic; `prev is None → cursor = close_ms, charge nothing`. → Decisions "Boundary cursor" |
| JA-010 fold gate | ADOPT | Close-time fold gated on `accrued_funding != 0.0` (same gate as WB term; `−0.0` safe) → byte-identical no-crossing claim true by construction. → Decisions "Close-time booking", Determinism |
| JA-011 missing-ratio banner | ADOPT | >5% missing → loud PARTIAL banner + `funding_coverage` tri-state, OI under-seed posture. → Q3 coverage banner |
| JD-007 primary init site | ADOPT | `accrued_funding = 0.0` initialized at the primary `_native_open_trade` construction site + both remainder-leg sites. → Decisions "Accrual visibility" |

## JD-on-design round 2 resolutions

Round 2 confirmed all round-1 CRITICAL resolutions genuinely CLOSED (JA-001
grid snap + loader validate; JA-002 live-qty rule; JD-001/JA-006 EOD gate
widening + independent stamps + `unscored_open_funding`; JD-005/JA-005
three fold sources + closed-leg pop / remainder copy; JD-002 `pnl_gross`
net-out + `total_funding`; JA-007 INFO-vs-CRITICAL posture; JA-008
wb-depleted counter; JA-009 int-ms cursor + first-bar seed; JA-010
`!= 0.0` byte-identity gate; JA-011 coverage tri-state banner — all
preserved unchanged in v3) and found the following in the NEW v2 machinery:

| Finding | Severity | Resolution (section) |
|---|---|---|
| R2-001 condition-exit stash never charged (settlement-bar full close nulls `_native_open_trade` synchronously at :1657-1658, so the v2 accrual saw "no open trade" and dropped the boundary) | CRITICAL | Stash-aware accrual: case (b) charges `_native_ledger_trade_pending_close` while `status == "OPEN"`; the existing JD-005 stash-resolved fold in `on_position_closed` books it. Charge golden doubles as the dispatch-ordering tripwire. → Q2 case (b), Data Flow |
| R2-002-class dead code: `deferred_funding_boundaries` recovery trigger ("charge when the exit resolved REJECTED") can never fire — `_handle_exit_rejection` (:3496-3651) NEVER clears `_pending_native_exit`, even past the retry ceiling | CRITICAL | Queue REMOVED entirely. A rejected full exit keeps `_native_open_trade` alive, so the riding position is charged by plain case (a) at its own boundary bar — no recovery state needed. Rejected-exit-rides-on test pins it. → Q2 (v3), Decisions "Settlement-bar exit" |
| R2-003 units: v2 compared ns `entry_time` (Nautilus `ts_event`, see the ms→ns EOD scaling at :4666-4673) against int-ms boundaries | CRITICAL | Chosen domain: MILLISECONDS. `entry_time // 1_000_000 ≤ b_ms` at every comparison site (incl. the stamp); cursor/boundaries stay int-ms; units regression test. → "Time-domain contract" |
| R2-004 discriminator keyed on reason strings shared by bracket fills (:2636-2640) and legacy bar-exit polls (:2372/:2304) | CRITICAL | Structural discriminator pinned to exact fields/values: `_pending_native_exit["source"] == "bracket_fill"` (sole producer :2695-2702) vs OPEN stash (sole producer :1657-1658) vs open trade; minimal new state `_funding_intrabar_fill_entry_time_ns` recorded at the bracket-fill site for the countable drained-skip. → "Exit-state discriminator" table |
| R2-005 / JD-B-202 counter semantics: double-representation risk between charged/missing/skipped; unresolved-at-EOD boundaries undisclosed; per-trade field init ambiguity | WARNING | Fixed-order single-bucket invariant {charged, missing, skipped_inflight, skipped_no_qty}; `funding_ambiguous_charged` is an annotation subset of charged, not a bucket; queue removal eliminates the unresolved-at-EOD state (EOD riders disclosed via JD-001 gate + `unscored_open_funding`); 3-site `0.0` init rule restated for every per-trade funding field. → "Boundary accounting invariant", Decisions "Accrual visibility" |
| JD-B-203 reset-in-on_stop would zero the report (JA2-001 lesson: `on_stop` runs in `engine.end()` BEFORE the runner's metrics annotation reads the counters) | WARNING | Dedicated `_reset_funding_run_state()` called from `on_start` ONLY; exhaustive field list pinned; explicit "never clear in on_stop"; reused-instance test. → Interfaces "Run-state reset" |
| R2-006 float `round()` in the grid snap | SUGGESTION | Pure int arithmetic: `((t + 14_400_000) // 28_800_000) * 28_800_000`. → Grid Contract |
| R2-007 notional `None` arithmetic when both qty fields absent | SUGGESTION | Skip window + `funding_windows_skipped_no_qty` + rate-limited WARNING; never fabricate qty. → Q1, invariant step 3 |
| JA-003 ADR-0008 ambiguity (undrained bracket fill looks open) | residual | CHARGE under ambiguity (conservative: over-charge is pessimistic, never fabricates edge) + `funding_ambiguous_charged` disclosure — documented v1 residual, `breach_but_escaped` posture. → "Conservative-bias tie-breaker" |

## Open Questions

- [ ] Verify `/fapi/v1/fundingRate` serves the full 2025-01-01+ history for BTCUSDT in one owner run (public docs say yes — paged; confirm empirically at fetch time).
- [ ] Mark-vs-last divergence at settlement instants: quantify on a sample month once real data lands (expected immaterial; documented proxy either way).
- [ ] Whether `funding_total` should also appear in the strategy-promotion report surface (`docs/STRATEGY_PROMOTION_WORKFLOW.md`) — owner call.
- [ ] Follow-up (out of scope, flagged by JA-002): `_compute_liq_snapshot`'s use of `_native_open_trade_quantity()` shares the deferred-partial full-qty flaw — audit the liquidation notional separately.
