# Tasks: Real Maintenance-Margin Liquidation Halt (Nautilus native lane v1)

Design status: APPROVED (JD round 3, both judges). Source: `design.md`,
`specs/backtest-liquidation-halt/spec.md`, `specs/margin-reference-data/spec.md`,
`review-ledger.md`.

Legend: **[P]** = can run in parallel with sibling tasks in the same group.
Tasks without **[P]** are sequential (depend on a prior task in the checklist).

---

## Group 1 — Margin reference data + accessor (foundation, sequential, no dependents yet)

- [x] **T1.1** Create `backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json`
  — versioned tier table: `{version, source_url, retrieved_date, symbol,
  brackets:[{max_notional, mmr, ma}]}`. Seed values per design (50k/0.4%/0,
  600k/0.5%/50, 3M/1.0%/3050, 12M/2.5%/48050, 70M/5.0%/348050, …) — **must be
  verified against the live Binance BTCUSDT USDT-M schedule before merge**
  (Open Question #1 in design.md).
  Satisfies: margin-reference-data → "Versioned Tier Table".

- [x] **T1.2** Create `backend_nautilus/backtest/margin_tiers.py`:
  - `maintenance_tier(notional) -> (mmr, ma)` — first bracket whose
    `max_notional >= notional`; deterministic boundary handling (no ambiguous
    double-match).
  - `liquidation_price(equity, entry, qty, side, tier)` — closed-form LONG/SHORT
    formula (design "Liquidation Formula" section, both directions).
  - `solve_liquidation_price(equity, entry, qty, side)` — bounded iterative
    bracket search (`MAX_TIER_ITERS = 8`), tracks the most-conservative
    (highest-mmr) candidate, returns it on exhaustion with a `logger.debug`
    call (R2-003). Document the MMR-monotonicity precondition on the module
    docstring.
  Depends on: T1.1.
  Satisfies: margin-reference-data → "Tier Resolution by Notional",
  "Cross-Margin Liquidation Price Formula", "Tier Consistency With the Solved
  Liquidation Price", "Last-Price Proxy Documented as Default".

- [x] **T1.3 [P]** Add `liquidation_halt_enabled: bool = True` to
  `backend_nautilus/backtest/config.py`.
  Depends on: none (independent of T1.1/T1.2, can run in parallel).
  Satisfies: design "Architecture Decisions → Enablement".

**Review workload forecast (Group 1):** ~150-250 lines (JSON data + one new
module + one config field). Single PR-sized slice. Suggested lens: `review-reliability`
(formula correctness) — this is pure math/data, low risk surface, no need for
full 4R.

---

## Group 2 — Strategy seam (`yaml_signal_strategy.py`) — sequential, depends on Group 1

- [x] **T2.1** Add new strategy-instance attributes (init block): sample flag
  storage for `_pos_open_at_bar_start` (or equivalent bar-scoped state),
  `_native_liquidated_position_id = None`, `breach_but_escaped` counter (or the
  accumulator this strategy instance exposes to metrics), `liq_fee_booked_to_equity`
  audit stamp field.
  Depends on: T1.2 (imports `margin_tiers`).

- [x] **T2.2** In `on_bar` (5m), sample `_pos_open_at_bar_start =
  (_native_open_trade is not None)` **at the top of `on_bar`, BEFORE the exit
  loop** (design Data Flow step 1; R3-001 — this cached value is what
  `breach_but_escaped` must key off, since the position may already be cleared
  by the time the liquidation check runs on a TP-escape bar).
  Depends on: T2.1.

- [x] **T2.3** Implement `_check_liquidation(bar_low, bar_high)`, called
  **AFTER** the existing SL/TP/condition exit loop in `on_bar`:
  - Firing gate (design "Firing Gate" — exact 6-condition check): `_sim is
    None`, `execution_mode == "nautilus_trade_fill"`, `not live_mode`,
    `_native_open_trade is not None`, `status == "OPEN"`, `_pending_native_exit
    is None` (R2-001a).
  - v1 breach preconditions: `liq > 0.0`, `_pos_open_at_bar_start`, worst-price
    breach test (`LONG: bar.low <= liq`; `SHORT: bar.high >= liq`).
  - Compute `WB = _native_current_equity - entry_fee_open` (0 if
    `_native_position_snapshot_fired`) and `qty = remaining open quantity`
    (D-005 — NOT entry qty).
  - Call `margin_tiers.solve_liquidation_price(WB, entry, qty, side)`.
  - Degenerate guard (R2-004): `WB - entry_fee_open <= 0` → log+return;
    wrong-side liq (`LONG: liq >= entry`; `SHORT: liq <= entry`) → log+return.
  - If breach did NOT occur but conditions were otherwise met and the position
    exited/survived via a non-liquidation path this bar → increment
    `breach_but_escaped` using the **bar-start cached liq/breach state**
    (R3-001), no ledger effect.
  Depends on: T2.2, T1.2.
  Satisfies: backtest-liquidation-halt → "Bar-Close Breach Detection After
  Exit Processing", "Conservative Interaction With SL/TP", "Best-Effort
  Disclosure of Residual Intrabar Cases", "Degenerate-Position Guard",
  "Native/Backtest-Only Gate".

- [x] **T2.4** On confirmed breach inside `_check_liquidation`, synthesize the
  forced-close row (mirrors EOD synthetic-close pattern):
  - `exit_price = liq`, `exit_reason = "liquidation"`,
    `exit_source = "native_liquidation_synthetic"`, `status = CLOSED`, taker
    exit fee on remaining qty, exempt from the market haircut (same list EOD
    uses).
  - `_native_position_snapshot_fired` discriminator: skip re-booking entry fee
    if already booked by a prior partial-TP snapshot (D-005); otherwise book it
    once via the cumulative-payload snapshot.
  - Call `_record_native_equity_snapshot` with the **exact cumulative**
    `realized_pnl` payload (R2-002 — NOT a raw per-leg delta), so `pnl_net =
    cumulative_liq_realized - _native_last_realized_pnl`.
  - Stamp `liq_fee_booked_to_equity` as an AUDIT-ONLY marker (not consumed by
    reconcile).
  Depends on: T2.3.
  Satisfies: backtest-liquidation-halt → "Forced Close at Liquidation Price",
  "Liquidation-Price Haircut Exemption", "Fee and Equity Reconciliation".

- [x] **T2.5** Route the reduce-only flatten through the existing
  ledger-neutral swallow: cancel bracket orders, build the reduce-only market
  order (opposite side, remaining qty), set
  `self._native_liquidated_position_id = <closing position_id>` (D-008,
  position-scoped, not a bare boolean), add its `client_order_id` to
  `_native_compensating_close_ids`, `_record_submitted_client_order_id`,
  `submit_order`. Do NOT add a bare `_native_liquidation_fired` boolean.
  Note the shared-swallow overfill-flag interaction is a no-op for this path
  (R2-005 impl note — add a code comment, not new logic).
  Depends on: T2.4.
  Satisfies: backtest-liquidation-halt → "Ledger-Neutral Native Flatten".

- [x] **T2.6** Extend `on_position_closed` (~:3193) with the position-id-scoped
  guard: if the incoming event's `position_id` matches
  `_native_liquidated_position_id`, no-op (skip re-book), clear
  `_native_liquidated_position_id = None`, run the same guarded state resets
  the EOD path uses (`_native_open_trade`, `_current_position`,
  `_pending_native_exit(_reason)` defensively cleared). Non-matching
  `position_id` → normal close path, untouched. Confirm END_OF_DATA sweep /
  run teardown also clears `_native_liquidated_position_id` (timeout case —
  flatten never fills on a last-bar liquidation).
  Depends on: T2.5.
  Satisfies: backtest-liquidation-halt → "Ledger-Neutral Native Flatten →
  Position-close echo matched by scoped guard".

- [x] **T2.7** After a fired halt, suppress new-entry evaluation for the
  remainder of that bar (design Data Flow last step).
  Depends on: T2.6.
  Satisfies: backtest-liquidation-halt → "Post-Halt Order Suppression".

- [x] **T2.8 [P]** Add the invariant assertion "no concurrent compensating
  closes" when reusing the shared `_native_compensating_close_ids` swallow
  (JD-B-R3-001) — a defensive `assert`/log-and-raise guarding against two
  in-flight compensating closes for the same position id.
  Depends on: T2.5 (same file region, can be done alongside T2.6-T2.7 review
  but touches only the swallow path — flag as [P] within Group 2 once T2.5
  lands).

**Review workload forecat (Group 2):** ~300-450 lines in a single hot-path
file (`yaml_signal_strategy.py`, exit/ledger logic). This is the highest-risk
slice — behavior, state, determinism, and a documented event-ordering race.
**Suggested PR slicing:** if the diff exceeds ~400 lines once T2.1-T2.8 land,
split into PR-2a (T2.1-T2.4, detection + PnL synthesis) and PR-2b (T2.5-T2.8,
flatten + guard + suppression) to keep each reviewable slice under the 400-line
full-4R trigger. **Suggested lens:** full 4R (`review-risk`, `review-resilience`,
`review-readability`, `review-reliability`) — hot path + state/determinism +
the documented ADR-0008 race make this the highest-stakes slice in the change.

---

## Group 3 — Metrics + CLI/report threading (sequential, depends on Group 2)

- [x] **T3.1** `backend_nautilus/backtest/metrics.py`:
  - Add `liquidation_halts` = count of trades with `exit_reason ==
    "liquidation"` (from the existing `by_exit` iteration ~:549-566; expose in
    the return dict ~:581+).
  - Thread through `breach_but_escaped` (strategy-state → metrics, R2-001b) as
    a pass-through count, no derivation logic.
  - Exclude `exit_source == "native_liquidation_synthetic"` from the fill-price
    haircut the same way `END_OF_DATA` synthetic closes are excluded.
  - Correct the `:238-239` deferred-execution note: `liquidated` stays
    depletion-only and does NOT absorb the halt signal; document that
    `reconcile_three_way` does NOT consume `liq_fee_booked_to_equity`
    (audit-only, R2-002).
  Depends on: T2.4 (needs `exit_reason`/`exit_source`/`liq_fee_booked_to_equity`
  fields to exist), T2.3 (needs `breach_but_escaped` to exist on strategy
  state).
  Satisfies: backtest-liquidation-halt → "Event-Based Halt Metric", "Fee and
  Equity Reconciliation", "Liquidation-Price Haircut Exemption".

- [x] **T3.2** `scripts/run_backtest_nautilus.py`:
  - Add `--no-liquidation-halt` CLI flag (flips
    `config.liquidation_halt_enabled = False`).
  - Flip `liquidation_modeled = True` (~:2452) conditionally, only when the
    halt path is enabled (was hardcoded `False`).
  - Confirm `mtm_liquidation_breach` stays here (~:2487), not in metrics.py; OR
    `liquidation_halts > 0` into the existing halt banners
    (`liquidated`/`equity_floor_masked`/`mtm_liquidation_breach`) without
    overwriting `liquidated`'s depletion semantics.
  - Surface `breach_but_escaped` in the run report output.
  Depends on: T1.3 (config flag), T3.1 (`liquidation_halts`,
  `breach_but_escaped` must exist to thread through).
  Satisfies: backtest-liquidation-halt → "Metrics Flag Reconciliation",
  "Event-Based Halt Metric → Depletion flag keeps its meaning".

- [x] **T3.3 [P]** Add the wide-excursion / liquidating parity-fixture
  skip/exclusion note (D-010) wherever native↔compat parity fixtures are
  defined, so the parity gate does not flag the expected native-only
  divergence as a regression.
  Depends on: T2.4 (halt must exist to know which fixtures diverge) — can run
  in parallel with T3.1/T3.2 once that lands.
  Satisfies: backtest-liquidation-halt → "Wide-excursion parity fixtures
  excluded pending fast-follow".

**Review workload forecast (Group 3):** ~100-150 lines across 2-3 files, mostly
plumbing/threading. Suggested lens: `review-reliability` (regression risk on
existing metrics/report paths).

---

## Group 4 — Tests (parallelizable across sub-areas once Groups 1-3 land)

- [x] **T4.1 [P]** `test_margin_tiers.py`:
  - Formula-vs-Binance unit tests, LONG and SHORT, at least 2 tier boundaries.
  - Tier lookup boundary tests (exact-boundary notional, deterministic
    resolution) + JSON version/provenance load test.
  - Cross-tier iterative-search test: liq notional in a different bracket than
    entry notional resolves to the liq-notional tier (D-006).
  - Non-convergent/pathological-table test: forces `MAX_TIER_ITERS`
    exhaustion, asserts the returned candidate is the higher-mmr (conservative)
    one and that a debug log fires (R2-003).
  Depends on: T1.2.

- [x] **T4.2 [P]** `test_liquidation_halt_golden.py`:
  - **Golden (liquidating):** wide-SL/high-lev bar — position survives the
    exit loop, breaches `liq` → halt fires at `liq`, `exit_reason =
    "liquidation"`, `liquidation_halts = 1`, PnL/equity correct, no post-halt
    entry.
  - **Golden (conservative, non-liquidating byte-identical regression):**
    wider SL beyond `liq` fills intrabar first → booked at SL (larger loss),
    NO halt fires; also assert this run is bit-exact vs the pre-change
    baseline where no breach occurs.
  - **Golden (partial-TP-then-liquidation):** entry fee booked exactly once
    (`_native_position_snapshot_fired` path), remainder qty used for PnL and
    notional.
  Depends on: T2.4, T2.5, T3.1.

- [x] **T4.3 [P]** Guard/gate harness tests (can live in a shared
  `test_liquidation_halt_guards.py` or alongside the golden file):
  - Flatten-fill swallow: `_native_compensating_close_ids` prevents a phantom
    entry row; `on_position_closed` echo matched by
    `_native_liquidated_position_id` no-ops (D-004/D-008).
  - `not live_mode` blocks the seam (D-002).
  - **In-flight-exit race (R2-001a / R3-002):** use a **real `BacktestEngine`
    interleaving** that reproduces the ADR-0008 async-dispatch race (a same-tick
    SL/TP fill sets `_pending_native_exit` before `on_bar` drains) — NOT a
    manual `_pending_native_exit` pre-set. Consider extending the ADR-0008
    probe with a resting-order variant per R3-002.
  - Degenerate skip (R2-004): `WB - entry_fee_open <= 0` and wrong-side liq
    (LONG `liq >= entry`) → log + skip, no liquidation profit booked.
  - `breach_but_escaped` (R2-001b/R3-001): TP-escape bar (worst price breaches
    `liq` but TP fills, using the bar-start cached liq state) increments the
    counter, fires NO halt.
  - JD-B-R3-001 invariant: assert-based test that two concurrent compensating
    closes on the same position id are rejected/impossible.
  Depends on: T2.3, T2.5, T2.6, T2.8.

- [x] **T4.4 [P]** Reconciliation harness test: F9 (`reconcile_three_way`)
  closes exactly on a liquidating run with NO per-liquidation warning; assert
  `liq_fee_booked_to_equity` is present but not consumed by reconcile logic
  (R2-002).
  Depends on: T2.4, T3.1.

- [x] **T4.5 [P]** Extend `test_backtest_determinism.py` (or add a sibling
  liquidation-specific determinism test): a liquidating run produces identical
  trade sequences, exit prices, and metrics across two repeated executions;
  a non-liquidating run stays byte-identical to the pre-change baseline
  (parity/regression gate).
  Depends on: T2.4, T3.1.

**Review workload forecast (Group 4):** likely the largest line count (new
test files), but low architectural risk — mechanical test-writing against an
already-reviewed seam. Can be reviewed with `review-reliability` only (tests
themselves rarely need risk/resilience/readability lenses unless the harness
introduces its own complexity, e.g. T4.3's real-BacktestEngine race harness,
which should get a second look under `review-reliability` for flakiness risk).

---

## Group 5 — Docs (parallelizable, depends only on the seam being finalized)

- [x] **T5.1 [P]** `docs/NAUTILUS_STATUS.md` — add the liquidation-halt
  capability to the fidelity/gates matrix; note native-lane-only scope, compat
  fast-follow as deferred.

- [x] **T5.2 [P]** `docs/NAUTILUS_BACKTESTER_USAGE.md` — document
  `--no-liquidation-halt`, the bar-close v1 model, `breach_but_escaped` in
  report output, and the last-price-proxy disclosure.

- [x] **T5.3 [P]** `CLAUDE.md` — update the Fidelity/Limitations sections to
  reflect the new bar-close liquidation halt (native lane only), its
  best-effort-conservative scope (not absolute), and the deferred intrabar
  fast-follow.

- [x] **T5.4 [P]** Correct `backend_nautilus/backtest/metrics.py:238-239`
  deferred-execution comment (this is a small in-code doc fix, listed
  separately from T3.1's functional change so it can be reviewed as a doc-only
  diff if split into its own commit).

Depends on: Groups 1-3 substantially complete (docs describe the final
behavior, not the WIP).

**Review workload forecast (Group 5):** doc-only, no code review lens
required beyond a readability pass; can be bundled into whichever PR lands
last in Groups 1-4.

---

## Suggested PR slicing (if the full change exceeds ~400 changed lines)

1. **PR-1 (foundation):** Group 1 (data + accessor + config flag) + T4.1
   (margin_tiers tests). Small, low-risk, reviewable standalone.
2. **PR-2a (detection + PnL synthesis):** T2.1-T2.4 + relevant slice of T4.2
   golden tests. Full 4R review.
3. **PR-2b (flatten + guard + suppression):** T2.5-T2.8 + T4.3 guard tests.
   Full 4R review (highest-risk race-condition surface).
4. **PR-3 (metrics/CLI/report + remaining tests + docs):** Group 3 + T4.4 +
   T4.5 + Group 5. `review-reliability` sufficient.

## Overall review-workload forecast

Total estimated diff: ~700-950 lines across data/accessor (Group 1),
`yaml_signal_strategy.py` (Group 2, highest risk), metrics/CLI/report
(Group 3), new test files (Group 4, largest line count but lowest risk), and
docs (Group 5). Group 2 is the sole hot-path/behavioral-risk surface and is
the only slice that mandates full 4R; everything else can use a single
targeted lens (`review-reliability` for Groups 1/3/4, readability-only for
Group 5).

## Risks / bottlenecks

- **Group 2 is a strict sequential dependency chain** (T2.1 → T2.8) inside one
  file — no safe parallelization within the group; it is the critical path for
  the whole change.
- **T4.3's in-flight-exit race test (R3-002) is the highest-uncertainty task**
  in the checklist: it requires driving a real `BacktestEngine` to reproduce
  an async message-bus interleaving, not a mock. Budget extra time; if it
  proves too brittle, escalate rather than silently downgrading to a manual
  pre-set (which round-3 explicitly flagged as insufficient).
- **T1.1's MMR seed values are an open question pending live-Binance
  verification** — do not merge PR-1 until that verification is done
  (blocks correctness of every downstream golden test).
- Groups 3, 4, 5 all fan out from the single Group-2 completion point, so
  Group 2 landing late delays everything downstream; consider starting T1.x
  and stub/mock-based portions of T4.1 immediately in parallel with early
  Group 2 work to shorten the critical path.
