# Proposal: Delta/CVD Forensic Audit + Hardening

## Intent

Forensic audit of the Delta/CVD order-flow indicator family (Track B) and the
hardening fixes it surfaced. Cross-referenced the code in both engines against an
OSS reference checklist (TradingView CVD, Freqtrade advanced-orderflow,
Bookmap/BackQuant, Binance aggTrades convention).

## Audit verdict

The Delta/CVD family is **fundamentally sound**: correct aggressor sign map
(`is_buyer_maker=True → SELL`), quantity-weighted (not trade-count), per-aggTrade
(not bar-estimated), no wall-clock, historically seeded, and the Legacy↔Nautilus
calculators are byte-identical and parity-tested. No critical bugs.

## Findings & disposition

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 1 | MED | `delta_cumulative_session` is broken by design (Legacy increments `_session_delta` in `close_period`, run once per TF → same flow summed ~5x across overlapping TF windows) and is not published by canonical Nautilus, so a strategy referencing it fails closed there (condition → False → silently dead). Advertised in the LLM Generator catalog. | **Fixed** — removed from `semantic_catalog.yaml` with a breadcrumb to `cvd_5m` (the correct daily session cumulative). Now the semantic validator rejects it at authoring (fail-loud). |
| 2 | MED | `DeltaActor._seed_all` (live `on_start`, `replay_start_ms=None`) force-loads all klines with no upper time bound, unlike `CVDActor` which filters `< now_ms`. Latent live look-ahead. | **Fixed** — added the `< now_ms` bound (`clock.timestamp_ms()` when `replay_start_ms is None`). No-op in backtest. |
| 3 | LOW | Legacy vectorized CVD uses bar-close price vs Nautilus last-tick price for divergence pivots. | **Documented** — Legacy `precise` is being retired; not fixed. |
| 4 | LOW | CVD daily reset has two mechanisms (UTC timer + day-crossing fallback); in live a late timer can re-zero CVD accumulated after the fallback reset. | **Fixed** — the timer is now idempotent (skips if `_last_date` already advanced to the boundary day). No-op in backtest. |
| 5 | LOW | `delta_accum_24bars_{tf}` is misnamed (24 only true for 1h; real windows 96/64/24/42/30). | **Documented** — rename is a compat risk; the true window is already exposed as `delta_accum_window_{tf}` / `delta_accum_horizon_{tf}`. |
| — | GAP | No delta/CVD z-score / percentile normalization (BackQuant pattern); raw cumulative levels are not session/venue-invariant for thresholding. | **Backlog** — additive future improvement. |

## Scope

### In Scope
- Fix #1 (catalog), #2 (Delta seed bound), #4 (CVD reset idempotency) with tests.
- Preserve determinism: all three fixes are no-ops on the canonical backtest path.

### Out of Scope
- #3, #5 (documented only), z-score normalization (backlog).
- Any change to the calculators' arithmetic (parity is preserved).

## Success Criteria
- Delta seed never includes klines at/after the clock on the live start path.
- CVD daily timer does not double-reset after the fallback.
- `delta_cumulative_session` is absent from the semantic catalog; `cvd_5m` remains.
- All existing Delta/CVD parity + no-wall-clock + catalog-consistency tests still pass.
