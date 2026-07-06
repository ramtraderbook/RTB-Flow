# Proposal: Absorption Forensic Audit + Hardening

## Intent

Forensic audit of the Absorption order-flow family (Track B) + the hardening it
surfaced. Cross-referenced both engines against an OSS checklist (Freqtrade
advanced-orderflow, Bookmap absorption, ATAS/OrderFlowLabs footprint convention).

## Audit verdict

**Aggressive absorption is sound**: correct aggressor sign, quantity-weighted,
per-aggTrade, has the price-stall condition (`|price_change| ≤ max_pct` AND
percentile ≥ P75), percentile-normalized over the prior 20 bars (no look-ahead),
symmetric buy/sell band (tested in both engines), cluster + strength scoring.
Legacy↔Nautilus calculators are byte-identical and parity-tested. No critical bugs.

## Findings & disposition

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 1 | LOW-MED | `absorption_fade_long/short` require `depth.passive_absorption_active`, not ported to canonical Nautilus (PassiveAbsorptionDetector is Legacy-only + wall-clock). | **Confirmed handled + locked**: the Generator/screening gate `find_unsupported_nautilus_indicators` flags `module: depth` fail-loud; the manual run prints an advisory box naming the unsupported indicator. Added a regression test locking the gate. |
| 2 | MED (Legacy) | `depth/absorption_passive.py` uses wall-clock (`time.time()`) for its 30s window → non-deterministic, unportable. | **Documented**: Legacy-only, unported, blocked on L2 depth infra. This is the blocker for any future passive-absorption port. |
| 3 | MAJOR | `absorption_buy/sell_live_{tf}` are computed (`get_current_absorption`, same symmetric band) and published by Legacy, but the Nautilus actor never published them → catalogued but `None` in canonical (silent-dead). | **Fixed**: `AbsorptionActor` now publishes them intrabar from `on_trade_tick`, sim-time throttled (mirrors FootprintActor). |
| 4 | — | Cluster keys `None` in Cribado. | **Already handled**: in `_ORDERFLOW_TRADE_ONLY_PREFIXES` → `check_indicators_available` raises in vectorized mode, unlocked trade-aware. Not a bug. |
| 5 | LOW | Misleading `ABSORPTION_LOOKBACK` comment (percentile window is a fixed 20, not per-TF). | **Fixed**: clarified the comment. |
| 6 | LOW | Cluster strength dropped bars with `percentile == 0.0` (truthiness filter). | **Fixed** (both engines, parity-preserved): filter by `is not None`. Defensive — absorption bars are always ≥ P75, so no behavioral change today. |

## Scope

### In Scope
- #3 intrabar live publication, #5 comment, #6 `is not None` filter (both engines),
  #1 gate regression test.

### Out of Scope
- Porting passive absorption (#2 — blocked on L2 depth + wall-clock refactor).
- z-score normalization (backlog, shared with Delta/CVD audit).

## Success Criteria
- `absorption_*_live_{tf}` published intrabar in canonical Nautilus (throttled, no wall-clock).
- Cluster strength includes genuine P0 bars.
- `find_unsupported_nautilus_indicators` flags `absorption_fade`'s depth condition.
- All existing absorption parity + symmetric-band + no-wall-clock tests still pass.
