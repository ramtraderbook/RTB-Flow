# Design Review Ledger — nautilus-liquidation-halt (JD round 1, both judges CHANGES_REQUESTED)

Formula VERIFIED CORRECT by both judges (independent derivation + numeric LONG/SHORT examples match Binance cross formula). Issues are integration/semantics, not the math.

| id | severity | location | issue | status |
|----|----------|----------|-------|--------|
| D-001 | BLOCKER | seam level (on_bar bar-close) vs ADR-0009 default intrabar brackets | SL/TP fill intrabar BEFORE on_bar; a wide-SL breach closes as normal SL before the liq check runs → halt never fires in the flagship scenario under default mode. Model liquidation as a native reduce-only order at liq price (intrabar, competes with SL/TP in tick order) OR scope v1 + document. Liq-first only correct when liq closer to entry than SL. | open |
| D-002 | CRITICAL | seam gate | Only `_sim is None` gate → fires in live/paper/testnet. Add `not self._config.live_mode` (mirror EOD 5-cond gate :4061-4067). | open |
| D-003 | BLOCKER | liquidated flag | Spec wants liquidated=true on halt but liquidated=realized_final<=eps (depletion); cross liq leaves residual>0 → flag stays False. Use event-based signal (count exit_reason="liquidation" rows / separate liquidation_halts metric). | open |
| D-004 | BLOCKER | synthetic close + NT flatten | Phantom-row/double-book (mem #2483): flatten fill fabricates phantom entry row + double-counts fee. Route the flatten client_order_id through `_native_compensating_close_ids` (ledger-neutral swallow), not a bare `_native_liquidation_fired` boolean. | open |
| D-005 | CRITICAL | partial-TP-then-liq entry fee | Halt PnL with remainder qty double-counts entry fee (F1 blocker history). Use `_native_position_snapshot_fired` discriminator + specify exact _record_native_equity_snapshot cumulative payload. | open |
| D-006 | CRITICAL | tier selection | Closed-form liq valid only if tier matches tier at solved liq price. Entry-notional tier is self-inconsistent on large excursions. Iterative bracket search: solve LP, verify LP*qty in bracket, re-solve. | open |
| D-007 | WARNING | WB basis | WB=_native_current_equity overstates by one un-booked open entry fee → liq slightly optimistic. Subtract open trade entry_fee from WB or document. | open |
| D-008 | WARNING | guard lifecycle | Position-id-scoped guard (not bare boolean); clear/timeout if flatten never fills (last-bar liq). Specify guarded on_position_closed state resets. | open |
| D-009 | WARNING | suppression/run semantics | Post-liq run continues with residual ~MM-fee; re-entry sizing dust. State intentional (vs halt-the-run) + min-notional behavior. | open |
| D-010 | WARNING | parity | Native/compat divergence on wide-excursion fixtures once native halts; add skip/exclusion pending compat fast-follow. | open |
| D-011 | SUGGESTION | doc | mtm_liquidation_breach is in run_backtest_nautilus.py not metrics.py; liquidation_modeled flag must flip; metrics.py:238 note update. liq>0 guard + position-open-at-bar-start caveat. | open |
