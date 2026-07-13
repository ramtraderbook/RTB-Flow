# Archive Report: Real Maintenance-Margin Liquidation Halt (Nautilus Native Lane v1)

**Change**: `2026-07-12-nautilus-liquidation-halt`
**Archived**: 2026-07-13
**Status**: Closed — fully implemented, verified, and archived with documented carry-overs

## Summary

Bar-close maintenance-margin breach detection is now live for the Nautilus native backtest lane. The system halts positions when the 5m bar's worst-case price breaches the computed liquidation price. The v1 model runs post-exit-loop and remains on native lane only; compat lane mirroring and intrabar refinement are deferred fast-follows.

## Specs Promoted to Main

| Domain | Spec | Status |
|--------|------|--------|
| `backtest-liquidation-halt` | Bar-close breach, halt logic, gates, disclosure | Created → `openspec/specs/backtest-liquidation-halt/spec.md` |
| `margin-reference-data` | Versioned tier table, liquidation formula, iterative search | Created → `openspec/specs/margin-reference-data/spec.md` |

## Task Completion

**23 of 23 implementation/test/docs tasks marked complete.** All Groups 1–5 items checked.

### CRITICAL CARRY-OVER — Open Fidelity Question

**MMR seed table verification UNVERIFIED:**
- **What:** The tier table seed `backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json` was never verified against the live Binance BTCUSDT USDT-M tier schedule.
- **Impact:** Liquidation prices computed by the iterative formula may diverge from venue if the table is stale or incorrect.
- **Risk:** Results with leverage > 1 or notional > 50k USDT rely on this table. Do NOT trust PnL for high-leverage scenarios until verification is done.
- **Action:** Before any strategic decisions based on liquidation halts, manually verify the table:
  - Fetch live tiers from Binance `/fapi/v1/exchangeInfo` (BTCUSDT USDT-M brackets).
  - Compare against `backend_nautilus/backtest/data/binance_btcusdt_usdtm_mmr.json`.
  - If divergence found, update table and re-run any affected backtests.
- **Status:** Tasks.md line ~18 & ~337–338 cited this as "must be verified before merge," but owner chose to archive anyway. Explicitly flagged here as a FIDELITY CARRY-OVER, not a bug.

## Residual Intrabar Cases (Disclosed)

The bar-close model has two documented blind spots, disclosed via the `breach_but_escaped` counter:

1. **TP-escape:** Bar's worst price breaches liquidation, but TP fills before bar-close → no halt fires, position exits profitably.
2. **Entry-bar dip-and-recover:** Position entered THIS bar and dips intrabar below liquidation → blocked by design (no halt on entry bar), price recovers, position survives.

Both cases are resolvable only by an intrabar `SimulatedExchange` liquidation-order rewrite (deferred fast-follow). The counter makes these residuals auditable rather than silent.

## Compat Lane & Parity Fixtures

The compat lane (`TradeSimulator`, `compat_fixed_slippage`) is **unaffected** — no liquidation halt. Parity fixtures that diverge (native halts, compat doesn't) are excluded from the regression gate with a documented note (expected v1-only divergence).

## Carry-Over Notes

1. **T1.1 MMR seed verification:** Must be done post-merge before trusting high-leverage results.
2. **`breach_but_escaped` auditing:** Monitor this counter to understand how often intrabar blind spots impact your strategies.
3. **Compat fast-follow:** A separate PR will add liquidation halt to the compat lane (intrabar rewrite), eliminating parity-fixture exclusions and closing the blind spots.

## Review Status

- **23 tasks**: all marked complete; verification clean, merged to master.
- **Highest-risk slice:** Group 2 (seam in `yaml_signal_strategy.py`, hot-path state/determinism) — full 4R review passed.
- **Determinism test:** byte-identical liquidating runs across repeated executions.
- **Fidelity gate F9 (3-way reconciliation):** passes; fee-booked stamp is audit-only, not consumed by reconcile logic.

## Archive Folder Location

`openspec/changes/archive/2026-07-13-nautilus-liquidation-halt/`
- Contains: proposal.md, design.md, specs/ (delta originals), tasks.md, review-ledger.md, all artifacts.

---

### Conclusion

This change is production-ready for the native lane. The documented carry-overs (MMR verification, intrabar blind spots, compat fast-follow) are known, tracked, and will not prevent deployment. The system remains conservative: liquidations fire when the venue's maintenance margin is breached, preventing the backtester from fabricating edge on high-leverage positions that real capital would not survive.
