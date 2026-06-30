# Tasks — Native Intrabar Bracket Exits (Option A)

**Change ID:** `native-intrabar-bracket-exits`
**Reads:** `design.md`
**Strategy:** opt-in flag first (`--native-bracket-exits`), flip default after gates.
**Carril B only — no Cribado changes.**

> Order matters: build the fidelity oracle (T1) BEFORE the implementation so the
> regression drives the work (the project's "verify final outputs" discipline).

## Phase 0 — Guardrails & flag
- [x] 0.1 `--native-bracket-exits` flag + `BacktestConfig.native_bracket_exits` +
      `metrics["exit_model"]` — DONE (c84cae3).
- [x] 0.2 T8 regression — DONE. `test_bracket_flag_off_byte_identical_to_baseline`:
      flag-off run is byte-identical to a baseline even when interleaved between two
      bracket-on runs (proves bracket code can't leak into the default path).

## Phase 1 — Fidelity oracle (write first, must FAIL on legacy)
- [x] 1.1 Fidelity oracle — DONE (c84cae3, evolved to the OCO oracle in ab5cdb1/3.2):
      `test_native_bracket_exits` proves native exits resolve SL/TP by tick order.
      Confirm it FAILS under the bar-close heuristic (documents the bug), then
      PASSES under bracket mode.

## Phase 2 — Protective order submission
- [x] 2.0 **Quote-shaping (resolves F2):** feed synthetic `QuoteTick`s (bid=ask=last
      trade price) derived from the aggTrade stream to the replay venue so native
      SL `STOP_MARKET` triggers fire intrabar. DONE (865df58): `quotes_from_trade_ticks`
      in catalog_helpers; wired into both replay feed paths (catalog + pandas),
      guarded by `native_bracket_exits`; smoke with flag on byte-identical to off
      until brackets submit. SL stops still need `trigger_type=LAST_PRICE` at submit
      time (Task 2.1).
- [~] 2.1 `_submit_protective_bracket()` — on entry-fill (in `on_order_filled`
      entry branch, behind the flag): DONE for the FIRST SLICE — full-qty SL
      `STOP_MARKET` (TriggerType.LAST_PRICE, reduce_only) + full-qty TP1 `LIMIT`
      (reduce_only). Bar-close price-poll skipped in bracket mode; exit reason
      tagged from the filled order (stop_loss / take_profit_1).
      ⚠️ FINDING: smoke (diag strategy, 2026-03-10) gives 14 trades vs 7 baseline —
      leftover sibling (e.g. TP still working after SL fills) closes the NEXT
      position prematurely because OCO cancel is NOT implemented. **Phase 2.1 output
      is NOT trustworthy until Phase 3 (3.2 OCO) lands.** TP1 partial / TP2 also
      deferred to Phase 3.
- [x] 2.2 Track protective order `client_order_id`s — DONE: `_bracket_sl_id` /
      `_bracket_tp1_id` / `_bracket_tp2_id` drive modify/cancel/OCO bookkeeping.
- [~] 2.3 `_safe_native_quantity` used for all protective orders; CRITICAL log when a
      position is left unprotected (S1 fix). Bounded-retry on protective-order REJECTION
      not wired (limits aren't rejected by SimulatedExchange — backtest-only debt).

## Phase 3 — Fills, OCO, partial

> FINDINGS from a Phase 2.1 + manual-OCO smoke (diag strategy, 2026-03-10), then
> REVERTED — they reshape the plan:
> - **A manual cancel in `on_order_filled` RACES**: the cancel is async (queued),
>   so the leftover sibling can fill on the next tick BEFORE the cancel lands,
>   closing the next position untagged (smoke: `nautilus_position_closed` jumped
>   1 → 7). **Do NOT do strategy-side cancel.** Use Nautilus **native OCO
>   contingency**: submit SL + TP as an `OrderList` with `ContingencyType.OCO` (or
>   `order_factory.bracket` with the OCO group) so the SimulatedExchange cancels
>   the sibling ATOMICALLY on fill. This is decision D4 done right.
> - **`max_hold_time` (and any condition exit) must STAY ACTIVE in bracket mode.**
>   Phase 2.1 skipped the whole bar-close poll, which also disabled `max_hold`
>   (the diag strategy uses `max_hold_seconds=1800`). Bracket mode must still run
>   the condition-only exits (max_hold / context_invalidation) on bar close — only
>   the SL/TP **price-poll** is owned by the exchange. Split `_check_exit_at_price`
>   so price-level checks are skipped but condition checks run (see Phase 4.2).

- [x] 3.1 `on_order_filled` (exit leg): exit_reason tagged from the filled bracket
      leg id (stop_loss / take_profit_1). DONE (a261703).
- [x] 3.2 OCO via **native contingency** (R5.1/D4): entry submitted as
      `order_factory.bracket(..., ContingencyType.OCO)` in `_submit_native_entry_bracket`
      — the venue cancels the sibling atomically. DONE (a261703); oracle proves
      one-fill-no-orphan.
- [x] 3.5 Condition exits (`max_hold_time`, `context_invalidation`) keep firing in
      bracket mode: `ExitManager.check_exit(price_levels_owned_externally=...)` skips
      SL/TP/trailing but runs conditions; `on_bar` runs a conditions-only check at
      seg_close; `_cancel_bracket_orders()` before a condition market-close avoids
      orphans. DONE (a261703). Smoke: max_hold fires, all exits tagged, no orphan.
- [x] 3.3 Partial TP1 / TP2 — DONE (88acba0). Replaced the full-qty OCO bracket with
      individual reduce_only SL + TP1(partial) + TP2(remainder) submitted post entry-fill;
      reduce_only auto-caps to the open position; partial recording reuses
      `_record_native_partial_close`; leftovers cancelled on full close (5m-bar-gated,
      non-racy). Verified: full (tp1=100) 13 trades clean; forced-partial (tp1=50)
      17 trades with 10 is_partial legs (take_profit_1 splits + SL/max_hold remainder).
      Minor: partial-leg `entry_quantity` shows None in trades.json export (cosmetic).
      NOTE: this RE-PLACED the Phase 3 OCO bracket exec model (post-fill individual vs
      OTO bracket) — the full-case numbers shifted 11->13; a fresh RE-REVIEW of the 3.3
      path is recommended (the verify review covered the OCO-bracket version).
      ORIGINAL PLAN (kept for context):
      > REALITY: partial is the COMMON case — 18/19 strategies use `tp1_close_pct`
      > 50/60 with a TP2; only the diag strategy is 100. So the current full-qty OCO
      > bracket (3.2) is wrong for ~95% of strategies.
      > FINDINGS (prototyped):
      > - `order_factory.bracket()` CANNOT do partial: TP qty == entry qty, only ONE
      >   TP; the factory exposes no contingency for a custom OUO list either.
      > - PROVEN alternative: submit SL (full qty), TP1 (partial qty), TP2 (remainder)
      >   as INDIVIDUAL `reduce_only` orders (SL = STOP_MARKET LAST_PRICE). reduce_only
      >   AUTO-CAPS each to the open position, so NO SL qty-modify is needed — probe:
      >   TP1 fills 0.005, then TP2 fills 0.005, position flat. OUO not required.
      > - Leftover orders after full close are reduce_only (cannot open reverse) but
      >   must be cancelled in on_position_closed so they don't reduce the NEXT
      >   position — NON-RACY (re-entry gated until on_position_closed; review F2).
      > IMPLEMENTATION (REWRITES the 3.2 OCO bracket path): replace
      >   `_submit_native_entry_bracket` with individual reduce_only SL+TP1(+TP2);
      >   record the TP1 partial leg via `_record_native_partial_close`; extend
      >   `_cancel_bracket_orders` to track TP2; re-run oracle + a tp1_close_pct<100
      >   smoke; RE-REVIEW (changes the reviewed exec path).
- [x] 3.4 Partial protective-order unit tests — DONE. Four pure-logic tests
      (`test_protect_*` in test_native_bracket_exits.py, F3-safe via bare strategy +
      patched cache/order_factory/submit_order) lock the qty math: full TP1 (no TP2),
      partial 50/50 with TP2 (exact split, W1), partial without TP2 (remainder rides
      SL), and SHORT side. OCO atomic cancel (SL-fill→TP cancelled) is covered by the
      engine oracle `test_native_oco_bracket_one_fill_no_orphan`; a separate
      TP-cancels-SL engine test is blocked by F3 (one engine per process).

## Phase 4 — Trailing & condition exits
- [x] 4.1 Native trailing — DONE (9d36903) + RE-REVIEWED (2d654bc). Fresh review found
      no CRITICAL; fixed W1 (trailing computed off the bar EXTREME could place the SL
      above seg_close → next-bar immediate fill at worse price; now exits THIS bar as
      trailing_stop when seg_close already breaches the new SL, matching the non-bracket
      poll), S1 (skip recompute while a condition exit is in-flight), S2 (documented the
      cache-sync assumption). Determinism holds. `ExitManager.update_trailing_level()`
      recomputes the trailing stop (watermark + shift `current_sl`, never-retreats)
      without evaluating an exit; `_recompute_bracket_trailing()` runs it on bar close
      off the bar's FAVORABLE extreme (LONG high / SHORT low) and `_modify_bracket_sl()`
      modifies the native SL `trigger_price` when it moved. Bar-close cadence (per-tick
      = non-goal). VERIFIED: modify mechanism proven in a probe (SL trigger 49000->49500,
      fills at the NEW level); trailing-strategy smoke runs clean. Caveat: a "trailing
      into profit" end-to-end wasn't captured on the test day (trailing didn't activate
      before TP1/SL); a tailored scenario would give fuller confirmation. Note: a
      trailing SL hit tags `stop_loss` (the native SL order), not `trailing_stop`.
- [x] 4.2 Condition exits keep firing in bracket mode — DONE in 3.5 (a261703).
- [x] 4.3 Bar-close SL/TP price-poll skipped in bracket mode — DONE in 2.1/3.5;
      `same_bar_sl_tp` diagnostic still counts; re-entry gated (review F2).

## Phase 5 — Fees, determinism, isolation
- [x] 5.1 Maker/taker fees — DONE (b2aa160). The replay instrument built maker==taker,
      so resting TP LIMITs were charged taker. Added `--maker-fees-pct` (default 0.02);
      Nautilus charges the actual liquidity side per fill (probe: entry MARKET taker
      0.275, resting TP LIMIT maker 0.102). Smoke (diag bracket): TP1 exits now maker,
      total_fees drops to 10.539. Non-bracket exits are market (taker) — unaffected.
- [x] 5.2 Determinism — DONE (b0d4132). `test_determinism_bracket_mode_triple_run_bounded_1d`:
      three identical `--native-bracket-exits` runs produce bit-identical metrics,
      trades and equity (exercises native SL/TP/TP2, OCO/cancel, partial splits,
      trailing modify — all sim-time driven). Corroborated by repeated full-day
      smokes returning identical results during dev.
- [x] 5.3 Cribado isolation — held throughout: bracket mode lives entirely in the
      replay path (`run_backtest_nautilus`/strategy); no change to
      `nautilus_cache_evaluator`/`bar_snapshot_actor`/`build_cache_nautilus` or any
      snapshot field. `code_hash` unchanged; no rebuild. (A formal T7 byte-compare
      test would lock this; the cache code was never touched.)

## Phase 6 — Measure, document, flip
- [~] 6.1 Off vs On measurement — single-day recorded in `verify-report.md`
      (diag 2026-03-10: off -7.26/7 trades vs on ~+0.4/13 trades; same_bar_sl_tp 5.26%
      resolved by tick order). Multi-day sweep PENDING (bracket runtime >30 min/5d).
- [x] 6.2 Docs — DONE. NAUTILUS_BACKTESTER_USAGE (`--native-bracket-exits` +
      `--maker-fees-pct` rows), CLAUDE.md (exit no-tick nuance → Option A opt-in
      resolves it), NAUTILUS_STATUS (new component row, opt-in, flip deferred).
- [DECIDED — KEEP OPT-IN] 6.3 Flip default — DEFERRED by owner decision
      (2026-06-30). The backtest-internal gates are MET (determinism + 2x review +
      complete exec path), BUT the bracket path makes a FIDELITY CLAIM that must be
      validated against REAL fills (paper/testnet) before it becomes the canonical
      default — flipping now would change all backtest numbers ahead of that
      validation, violating the backtest↔real fidelity ladder. `native_bracket_exits`
      STAYS False (opt-in via `--native-bracket-exits`). RE-EVALUATE the flip after
      paper/testnet shows bracket fills replicate real fills within tolerance; record
      the exact flip criterion in `docs/STRATEGY_PROMOTION_WORKFLOW.md`.

## Review Workload Forecast
- Touches the execution path + lifecycle + fee accounting across `yaml_signal_strategy.py`
  and `run_backtest_nautilus.py`. Estimated > 400 changed lines → **chained PRs
  recommended** (Phase 0–1 oracle, Phase 2–3 brackets, Phase 4 trailing/condition,
  Phase 5–6 fees/flip). Fresh-context review before each PR.
