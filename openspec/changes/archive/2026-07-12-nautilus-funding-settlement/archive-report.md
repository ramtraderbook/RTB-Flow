# Archive Report: Real Funding-Settlement Modeling (Nautilus Native Lane, v3)

**Change**: `2026-07-12-nautilus-funding-settlement`
**Archived**: 2026-07-13
**Status**: Closed — fully implemented, verified, and archived

## Summary

Real funding-settlement modeling for the Nautilus native backtest lane is now live. The system models 8h UTC funding accrual (`00:00/08:00/16:00 UTC`), charged mid-hold to track cross-margin equity correctly before liquidation checks. Runs with funding disabled or no data remain bit-exact to pre-change behavior.

## Specs Promoted to Main

| Domain | Spec | Status |
|--------|------|--------|
| `backtest-funding-settlement` | Real accrual seam, accounting, gates | Created → `openspec/specs/backtest-funding-settlement/spec.md` |
| `funding-reference-data` | Downloader, loader, table contract | Created → `openspec/specs/funding-reference-data/spec.md` |

## Task Completion

**20 of 21 tasks completed.** Checklist status:
- **Groups 1–5:** All implementation, test, and documentation tasks ✅ merged to master.
- **T1.4 [OWNER] — CARRY-OVER (non-blocking for merge):** Post-merge network/data step: `scripts/download_funding_history.py --from 2025-01-01`. Verify coverage vs backtest windows. This is marked explicitly non-blocking; funding accrual degrades gracefully to `funding_modeled=False` if data is absent.

## Key Design Decisions

1. **Bar-close accrual, not intrabar.** Funded runs model funding at 5m bar-close using `bar.close` as the last-price proxy (same as liquidation trigger).
2. **Lane-scoped gate.** Accrual runs only on native lane (`execution_mode == "nautilus_trade_fill"`, live_mode off); compat lane (`TradeSimulator`) unaffected.
3. **Structural holder resolution.** Open trade, stash, or intrabar-filled — determined structurally, not by exit-reason strings (ADR-0008 conservative tie-breaker disclosed).
4. **Determinism + cache stability.** Flag added to blacklist → no cache rebuild; disabled/no-crossing runs stay byte-identical.

## Carry-Over Notes

**T1.4 funding-table provisioning (post-merge):** Owner must run:
```bash
python scripts/download_funding_history.py --from 2025-01-01
```
Verify `data/btcusdt/funding_rate/` covers all backtest windows. Without this, runs degrade to `funding_modeled=False` (INFO, non-crashing). With table present and valid, `funding_modeled=True` and accrual is active.

## Fidelity & Risk Notes

- **Funding accrues before liquidation check** (same bar) so liquidation checks see post-funding wallet.
- **Missing windows are disclosed, never fabricated.** Gaps in the table increment `funding_windows_missing`, `funding_modeled` stays True.
- **Entry fee correctly handled on partials:** Charged exactly once, not double-booked on remainder.
- **pnl_gross remains price-only** (funding netted back out) for consistency.

## Review Status

- **20 tasks**: verification complete, merged to master.
- **T1.4 (owner-run)**: deferred, non-blocking, explicitly marked in tasks.md.
- **Fidelity gate F9 (3-way reconciliation)**: passes with `unscored_open_funding` term.
- **Determinism test**: byte-identical across repeated runs (same seed/config).

## Archive Folder Location

`openspec/changes/archive/2026-07-13-nautilus-funding-settlement/`
- Contains: proposal.md, design.md, specs/ (delta originals), tasks.md, all artifacts.
