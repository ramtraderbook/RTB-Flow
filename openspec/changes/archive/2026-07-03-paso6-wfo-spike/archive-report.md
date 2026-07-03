# Archive Report — paso6-wfo-spike

**Archived:** 2026-07-03
**Status:** DELIVERED (code-complete) — real 3-fold run pending as a manual one-off.

## What shipped
Familia B de-risking spike: `backend_nautilus/analysis/wfo/` (contracts, purged_folds, report, fold_runner) + `scripts/run_wfo_nautilus.py` + `backend_nautilus/tests/test_wfo_*.py`. A 3-fold, FIXED-param Walk-Forward Optimization that orchestrates FRESH `nautilus_trade_fill` Nautilus replays per purged IS/OOS fold (never Cribado), reuses Familia A's `loader.load_run`, and emits a `wfo.json` verdict (PASS/WARNING/FAIL). No Optuna.

## Verification
- 35 WFO tests pass, 1 skipped (opt-in real replay gated by `RTB_WFO_REAL_SMOKE=1`). Combined with Familia A → 90 passed, 1 skipped.
- Two fresh-context adversarial reviews (reliability + resilience). The reliability BLOCKER (embargo guard was algebraically dead code w.r.t. `embargo_days`) and CRITICAL (stale-file risk in a non-timestamped output dir) were fixed with tests — plus input validation, broadened subprocess exception handling, `encoding="utf-8"`, and a pre-flight nautilus-venv check.
- Merged to master via PR #135.

## Fidelity guards (all explicit `raise WfoError`, never bare `assert`)
1. argv hard-codes `nautilus_trade_fill`; cache flag structurally uninjectable.
2. Post-run read-back hard-fails on non-`nautilus_trade_fill` / non-`VALIDATED` / segment-mismatch (`strategy`/`date_from`/`date_to`) — stale-file guard.
3. purge/embargo geometry + input validation (`purge_days < is_days`, non-negative gaps).
4. Cost guard: dry-run + wall-time estimate + confirmation + per-segment timeout.

## Pending (NOT in this change)
- **Manual one-off:** real 3-fold run (`--from 2026-02-13 --to 2026-05-31 --k-folds 3`, ~1.9h) to validate the fresh-replay orchestration end-to-end and record wall-cost + verdict.
- **Full Fase 6B:** Optuna + parameter search, price-level MCPT decision.
- **Fase C:** stress scenarios. **Frontend:** F1-F6.

## Doc-debt fixed alongside
`CLAUDE.md` "69 días aggTrades" → ~516 contiguous days (2025-01-01 → 2026-05-31, verified on disk).
