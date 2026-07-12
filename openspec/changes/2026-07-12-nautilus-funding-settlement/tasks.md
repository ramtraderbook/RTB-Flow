# Tasks: Real Funding-Settlement Modeling (Nautilus native lane, v3)

Design status: CONVERGED (design.md v3, 3 JD-on-design rounds). Sources:
`design.md`, `specs/funding-reference-data/spec.md`,
`specs/backtest-funding-settlement/spec.md`.

Legend: **[P]** = can run in parallel with sibling tasks in the same group.
Tasks without **[P]** are sequential. **[OWNER]** = owner-run network/data
step, NOT part of CI — all committed tests use synthetic fixtures only.

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~900-1200 (seam ~300-400, loader+downloader ~250, metrics/CLI ~150, tests largest) |
| 400-line budget risk | High |
| Chained PRs recommended | Yes |
| Suggested split | PR-1 (Group 1 + its tests) → PR-2 (Groups 2-3 + their tests) → PR-3 (Group 4 + Group 5) |
| Delivery strategy | ask-on-risk |
| Chain strategy | pending |

Decision needed before apply: Yes
Chained PRs recommended: Yes
Chain strategy: pending
400-line budget risk: High

### Suggested Work Units

| Unit | Goal | Likely PR | Focused test command | Runtime harness | Rollback boundary |
|------|------|-----------|----------------------|-----------------|-------------------|
| 1 | Reference data: downloader + loader + tests | PR-1 | `pytest backend_nautilus/tests/test_funding_rates.py` | N/A — pure data layer, no strategy wiring yet | Delete 2 new files; zero callers |
| 2 | Accrual seam + terminal booking + reconcile + config/CLI | PR-2 | `pytest backend_nautilus/tests/test_funding_settlement_seam.py backend_nautilus/tests/test_funding_settlement_reconcile.py` | Short Replay Nautilus run with `--no-funding-settlement` vs default on a no-crossing window (byte-identical check) | `--no-funding-settlement` flag; disabled runs bit-exact by construction |
| 3 | Determinism/cache pins + docs | PR-3 | `pytest backend_nautilus/tests/test_backtest_determinism.py` | Same short run repeated 2x | Doc-only + test-only revert |

---

## Group 1 — funding-reference-data: downloader + loader (foundation, no dependents yet)

- [ ] **T1.1 [P]** Create `scripts/download_funding_history.py` (design File
  Changes; "Downloader & Table Grid Contract" design.md:374-404). Owner-run
  fetch of Binance `/fapi/v1/fundingRate` (paged, 1000/req), idempotent merge.
  Snap each `fundingTime` to the 8h UTC grid with PURE INT arithmetic
  `((t + 14_400_000) // 28_800_000) * 28_800_000` (R2-006 — no float
  `round()`); reject + flag any row with snap distance > 5s; ERROR if two raw
  rows snap to the same grid point. Write
  `data/btcusdt/funding_rate/funding_rates.json` (gitignored):
  `{schema_version, symbol, source_url, retrieved_at_utc, rows:
  [[funding_time_ms, rate], ...]}` sorted ascending, rate stored VERBATIM
  (snapping ≠ interpolation, never fabricate 0.0).
  Satisfies: funding-reference-data → "Downloader Snaps fundingTime to the 8h
  UTC Grid", "Snapping Is Not Interpolation".

- [ ] **T1.2 [P]** Create `backend_nautilus/backtest/funding_rates.py`
  (mirrors `margin_tiers.py`; design Interfaces design.md:503-508):
  `FundingTableError`; `load_table(path)` cached, hard-validates
  `funding_time_ms % 28_800_000 == 0` for EVERY row plus monotonicity,
  `abs(rate) > 0.0075` cap, schema; `get_rate(b_ms)` EXACT-match on snapped
  grid keys (None on gap, no tolerance logic); `table_meta()` with
  `retrieved_at_utc`/coverage/rows provenance. Log posture (JA-007):
  file-not-found → INFO ("not provisioned", funding_modeled=False path);
  schema/sanity violation → CRITICAL. BOTH non-crashing.
  Satisfies: funding-reference-data → "Loader Hard-Validates the 8h Grid",
  "Fail-Soft Posture — Absent vs Invalid".

- [ ] **T1.3** Create `backend_nautilus/tests/test_funding_rates.py`
  (synthetic JSON fixtures — no network, no real table): grid-alignment
  validation → `FundingTableError`; monotonicity/cap/schema rejects;
  **jitter fixture (JA-001)**: canned API-shaped rows with ±ms jitter →
  downloader snap → every boundary resolves; snap-distance > 5s row rejected;
  dupe-to-grid error; `get_rate` exact hit + None on gap; file-not-found INFO
  fail-soft vs schema CRITICAL split.
  Depends on: T1.1, T1.2.

- [ ] **T1.4 [OWNER]** (post-merge, not CI) Run
  `scripts/download_funding_history.py --from 2025-01-01`; verify reported
  coverage vs backtest windows; confirm full-history availability (design
  Open Question #1).

---

## Group 2 — Accrual seam in `yaml_signal_strategy.py` (the core; sequential chain)

- [ ] **T2.1** Add strategy state + `_reset_funding_run_state()` called from
  `on_start` ONLY — NEVER `on_stop` (JD-B-203/JA2-001; `on_stop` runs inside
  `engine.end()` before the runner's metrics annotation reads counters,
  design.md:525-539). Exhaustive fields: `_funding_prev_bar_close_ms=None`,
  `_funding_intrabar_fill_entry_time_ns=None`, `_funding_table_error=None`,
  `funding_windows_charged/missing/skipped_inflight/skipped_no_qty=0`,
  `funding_ambiguous_charged=0`, `liq_guard_skips_funding_depleted=0`,
  `funding_total=0.0`. Plus `_record_funding_table_error` (one catch →
  accrual disabled, funding_modeled=False).
  Satisfies: backtest-funding-settlement → "Exclusive Counters and Run-State
  Reset".

- [ ] **T2.2** Init `accrued_funding = 0.0` at ALL THREE dict sites: primary
  `_native_open_trade` construction (yaml_signal_strategy.py:2563) + both
  remainder-leg whitelist build sites (`_record_native_partial_close` +
  deferred finalize ~:3258) (JD-007/R2-005).
  Depends on: T2.1.
  Satisfies: backtest-funding-settlement → "Partial-Close Carry and Field
  Initialization".

- [ ] **T2.3** Set `_funding_intrabar_fill_entry_time_ns` stamp in
  `on_order_filled` at the bracket-fill branch (sole producer of
  `_pending_native_exit["source"] == "bracket_fill"`,
  yaml_signal_strategy.py:2695-2702); stamp carries the filled position's
  entry_time ns; cleared per-bar at the end of `_accrue_funding` (R2-004).
  Depends on: T2.1.

- [ ] **T2.4** Implement `_accrue_funding(bar)` called in `on_bar` AFTER the
  exit loop (:1078+) and BEFORE `_check_liquidation` (:1188) (design Data
  Flow design.md:423-474):
  - Cursor: `prev is None → cursor = close_ms, RETURN` (first-bar seed,
    charge nothing); advance cursor to close_ms ALWAYS, even flat; boundaries
    = int `28_800_000`-ms multiples in `(prev, close_ms]` (JA-009, no float).
  - Gate: `funding_settlement_enabled` checked BEFORE any loader touch
    (R4-002: flag off ⇒ zero loader calls) AND LANE-only conditions
    (`_sim is None`, `execution_mode == "nautilus_trade_fill"`,
    `not live_mode`) AND table-ok. **NOT the 5-cond liq gate**
    (:4217-4223) — JA3-001: its open/status conditions would make stash
    charge + skipped_inflight unreachable.
  - Structural holder discriminator per boundary (R2-004 table): open
    `_native_open_trade` → CHARGE; open + `_pending_native_exit["source"] ==
    "bracket_fill"` → CHARGE + `funding_ambiguous_charged++` (ADR-0008
    conservative tie-breaker); OPEN `_native_ledger_trade_pending_close`
    stash (sole producer :1657-1658) → CHARGE THE STASH (R2-001); flat +
    stamp with `stamp // 1_000_000 <= b_ms` → `skipped_inflight++`; else out
    of scope.
  - Gap-entry guard (JA-004/R2-003): charge only if
    `holder["entry_time"] // 1_000_000 <= b_ms` — ms domain, ONE floor-div
    at the comparison site (entry_time is ns, cf. ms→ns scaling :4666-4673).
  - Charge: `rate = get_rate(b_ms)`; None → `missing++` + rate-limited warn;
    `qty` = live `remaining_quantity` if present and > 0 else
    `entry_quantity` (JA-002 — NEVER `_native_open_trade_quantity()`); both
    unusable → `skipped_no_qty++` (R2-007), never fabricate qty; else
    `cf = −side_sign·qty·bar.close·rate`;
    `holder["accrued_funding"] += cf`; `charged++`; `funding_total += cf`.
  - Exclusive buckets {charged, missing, skipped_inflight, skipped_no_qty};
    ambiguous = annotation subset of charged (R2-005/JD-B-202). Pure
    accrual: NO equity / NT-cumulative mutation.
  Depends on: T2.1-T2.3.
  Satisfies: backtest-funding-settlement → "Native/Backtest-Only Gate",
  "Accrual Seam Ordering and Boundary Cursor", "Signed Accrual Formula and
  Quantity Source", "Charge Whoever Holds at the Bar-Close Instant".

- [ ] **T2.5** Create `backend_nautilus/tests/test_funding_settlement_seam.py`
  (synthetic fixtures/harness — no real table):
  condition-exit-on-settlement-bar CHARGE via stash (R2-001, doubles as the
  async-dispatch tripwire); bracket-fill-on-settlement-bar SKIP →
  `skipped_inflight` only; ADR-0008 conservative-ambiguity CHARGE +
  `funding_ambiguous_charged`; rejected-exit-rides-on charges via plain open
  case; units regression (ns entry_time vs ms boundary — raw ns-vs-ms
  comparison must fail); gap-entry no-retro-charge; flat-no-charge +
  first-bar seed; multi-settlement accumulation across ≥3 boundaries;
  counter exclusivity sum; no-qty skip; reused-instance reset (second
  `on_start` fresh, counters readable post-`on_stop`).
  Depends on: T2.4.

---

## Group 3 — Terminal-close booking + reconciliation (sequential, depends on Group 2)

- [ ] **T3.1** Normal full close in `on_position_closed`: fold reads
  `trade_to_close["accrued_funding"]` (stash-aware, JD-005 third source —
  NEVER `self._native_open_trade`); when `!= 0.0` (JA-010, −0.0-safe) apply
  to BOTH the equity snapshot payload (`nt_cumulative + accrued_funding`)
  AND the row's `realized_pnl`/`pnl_net` (export :956) IN SYNC; baseline
  reset at `on_position_opened` :2924 untouched.
  Depends on: T2.4.
  Satisfies: backtest-funding-settlement → "Terminal-Close Booking of
  Accrued Funding".

- [ ] **T3.2** Partial carry at BOTH split sites
  (`_record_native_partial_close` + deferred finalize ~:3258): POP
  `accrued_funding` off the dict becoming the closed leg (leg books ZERO
  funding) and explicitly COPY it (and keep `entry_time`) onto the
  remainder-leg whitelist (JD-005/JA-005 — whitelist omission = silent loss).
  Depends on: T2.2, T3.1.
  Satisfies: backtest-funding-settlement → "Partial-Close Carry and Field
  Initialization".

- [ ] **T3.3** Liquidation-halt booking + WB interaction: in
  `_fire_liquidation_halt`, delta = `leg_pnl − entry_fee_open +
  accrued_funding`; in `_compute_liq_snapshot`, WB includes signed
  `accrued_funding` (gated `!= 0.0`); funding accrues FIRST, halt second
  (Q4); wb≤0 skip with funding ≠ 0 → `liq_guard_skips_funding_depleted++` +
  rate-limited WARNING (JA-008). Do NOT touch the pre-existing
  `_native_open_trade_quantity()` flaw in `_compute_liq_snapshot`
  (out-of-scope follow-up).
  Depends on: T2.4.
  Satisfies: backtest-funding-settlement → "Liquidation Wallet-Balance
  Interaction".

- [ ] **T3.4** Widened EOD gate (JD-001/JA-006 CRITICAL): change
  `if _fee_booked:` to `if _fee_booked or accrued_funding != 0.0:`; payload
  `(−entry_fee if _fee_booked else 0.0) + accrued_funding`; stamp
  `eod_funding_booked_to_equity` INDEPENDENTLY of `eod_fee_booked_to_equity`
  (either/both may fire).
  Depends on: T3.1.
  Satisfies: backtest-funding-settlement → "Terminal-Close Booking of
  Accrued Funding" (EOD scenario).

- [ ] **T3.5** `backend_nautilus/backtest/metrics.py`: `reconcile_three_way`
  (:713) gains signed `unscored_open_funding` symmetric to
  `unscored_open_fees` (:749-779), summed from rows stamping
  `eod_funding_booked_to_equity` only; `expected_final = initial + Σpnl −
  unscored_open_fees + unscored_open_funding` (floor-masked branch
  unchanged); export in reconciliation dict. `native_trades_for_metrics`:
  `pnl_gross = realized_pnl + entry_fee + exit_fee − accrued_funding`
  (JD-002, price-only preserved); rows export `accrued_funding`; add
  `total_funding` metric (= Σ row funding, cross-checked vs strategy
  `funding_total`).
  Depends on: T3.1, T3.4.
  Satisfies: backtest-funding-settlement → "Reconciliation and pnl_gross
  Purity".

- [ ] **T3.6** Create
  `backend_nautilus/tests/test_funding_settlement_reconcile.py` (synthetic
  harness goldens): reconcile-exact (F9 `ok=True`, no warning) for
  {condition-exit-on-settlement, partial→settlement→EOD-open compound
  (snapshot fires despite `_fee_booked=False`), plain EOD-open,
  liquidation-on-settlement-bar incl. funding-flips-halt ordering both
  directions}; closed-partial rows carry ZERO funding, remainder books once;
  same-bar re-entry stash fold (new position starts at 0); pnl_gross equals
  un-funded run's price PnL; `total_funding` == Σ rows == `funding_total`;
  wb≤0 depleted-skip counter, no liquidation profit.
  Depends on: T3.1-T3.5.

---

## Group 4 — Config / CLI / disclosure / cache / determinism (parallelizable after Group 3)

- [ ] **T4.1 [P]** `backend_nautilus/backtest/config.py`:
  `funding_settlement_enabled: bool = True`. Same commit:
  `backend_nautilus/backtest/cache.py` — add the field to
  `_CACHE_EXECUTION_ONLY_CONFIG_FIELDS` (Q5, one line — NO Cribado rebuild).
  Satisfies: backtest-funding-settlement → "Configuration, Disclosure, and
  Missing-Window Policy"; "Determinism and Cache-Hash Stability".

- [ ] **T4.2 [P]** `scripts/run_backtest_nautilus.py`:
  `--no-funding-settlement` CLI flag; replace the `funding_modeled=False`
  hardcode (:2601) with `enabled AND table loaded AND _funding_table_error
  is None` (post-run re-check, JA2-002 pattern :1246-1256); disclosure
  metrics: `funding_table_retrieved_at`, `funding_windows_charged/missing/
  skipped_inflight/skipped_no_qty`, `funding_ambiguous_charged`,
  `funding_total`, `total_funding`, `funding_coverage` tri-state,
  `liq_guard_skips_funding_depleted`; banners: MODELED line, >5% missing →
  loud PARTIAL banner (JA-011), else today's NOT-MODELED line + reason.
  Depends on: T4.1, Group 3.
  Satisfies: backtest-funding-settlement → "Configuration, Disclosure, and
  Missing-Window Policy"; "Native-Lane Scope Only".

- [ ] **T4.3 [P]** Determinism + cache pins: extend
  `backend_nautilus/tests/test_backtest_determinism.py` — disabled-flag run,
  absent-table run, and enabled-but-no-crossing run all BYTE-IDENTICAL to
  pre-change baseline (fold + WB both gated `!= 0.0`); funding-active run
  identical across 2 executions. Cache-hash stability regression: adding the
  blacklisted field leaves `code_hash` unchanged. Missing-window policy
  test: skip + `missing++` + `funding_modeled=True`; >5% →
  `funding_coverage="partial"`.
  Depends on: T4.1, T4.2.
  Satisfies: backtest-funding-settlement → "Determinism and Cache-Hash
  Stability".

---

## Group 5 — Docs (parallelizable, after behavior is final)

- [ ] **T5.1 [P]** `CLAUDE.md` — rewrite the "Funding de perps NO modelado"
  limitation: modeled by default in the native lane (bar-close accrual,
  last-price proxy, gitignored owner-fetched table, `--no-funding-settlement`
  rollback, compat/live lanes still unmodeled).

- [ ] **T5.2 [P]** `docs/NAUTILUS_BACKTESTER_USAGE.md` — flag, owner runbook
  (`download_funding_history.py --from 2025-01-01`, verify coverage),
  disclosure metrics/banners, coverage tri-state, ADR-0008 ambiguity posture.

- [ ] **T5.3 [P]** `docs/NAUTILUS_STATUS.md` — add funding settlement to the
  fidelity matrix; native-lane-only scope; open questions (mark-vs-last
  quantification, promotion-report surface) as follow-ups.

---

## Overall forecast & risks

- Total ~900-1200 lines → chained PRs required (strategy `ask-on-risk` ⇒ ask
  before apply). PR-2 (seam) is the sole full-4R hot-path slice; PR-1/PR-3
  take a single `review-reliability` lens.
- **Critical path**: T2.1→T2.4 then Group 3 — one file, strictly sequential.
- **Highest-uncertainty test**: R2-001 stash-charge golden depends on the
  async-PositionClosed dispatch-ordering assumption (design cites the
  phantom-row fix :2496-2532 as in-code proof); if the harness can't
  reproduce it, escalate — do not downgrade to a manual pre-set.
- T1.4 is owner-run and non-blocking for merge (fail-soft INFO path covers
  the un-provisioned state), but PnL fidelity claims wait on it.
