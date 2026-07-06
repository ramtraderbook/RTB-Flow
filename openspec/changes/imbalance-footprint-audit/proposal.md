# Proposal: Imbalance/Footprint Forensic Audit

## Intent

Forensic audit of the Imbalance + Footprint order-flow family (Track B), cross-
referenced against an OSS checklist (Freqtrade advanced-orderflow source, Sierra
Chart Numbers Bars, ATAS/Trader-Dale, CBOT value-area rule).

## Audit verdict

**Healthiest family of the Track B set.** Imbalance calculators are byte-identical
Legacy↔Nautilus; diagonal geometry is correct and symmetric (`buy[N]/sell[N+1]`,
matches the manual), 3:1 ratio + a `0.001` min-volume floor applied consistently
(incl. pure-side), stacked ≥3 with no off-by-one, pure-side sentinel `300` is
JSON-safe, aggTrades warmup has no look-ahead (`ts < replay_start_ms`) and is
deterministic, and no wall-clock in any canonical path. Footprint value-area
(70%, one-row expansion, `down>=up` tie-break), single-prints (`>$15`), and
HVN/LVN (`2×` / `0.5×`) are byte-identical across engines.

## Findings & disposition

| # | Sev | Finding | Disposition |
|---|-----|---------|-------------|
| 1 | LOW | Footprint TF-boundary in `add_trade` (Legacy `footprint.py:395` `< period_end`, half-open) vs Nautilus (`footprint.py:403` `<= period_end`, because Nautilus live delivers a tick at `period_end_ms`). No cross-engine test existed. (Note: the `_sync_live_period` helper carries the same asymmetry but is dead code — not the operative path.) | **Locked + documented**: added a cross-engine parity test proving byte-identity for all non-boundary trades and pinning the boundary as the sole intentional divergence. Canonical Nautilus is self-consistent (backtest≡live); Legacy footprint only feeds the AI engine / monitoring, not the signal path — so this is cosmetic, not a fidelity break. Not changed. |
| 2 | LOW-MED (opt-in) | Imbalance aggTrades warmup flushes the bar straddling `replay_start` as a partial closed bar; FootprintActor keeps its straddling bar active. Asymmetric boundary-bar construction. | **Documented** — warmup is default-OFF; narrow fidelity-consistency gap on the opt-in path. Backlog. |
| 3 | LOW | Imbalance percentile/trend start cold by default (warmup off) while footprint value-area is kline-seeded by default. | **Documented** — default asymmetry; honest `None`, not fabricated. |
| 4 | LOW | `datetime.now` fallback in Legacy `NakedVPOCTracker.check_price` (guarded; unreachable in normal flow; the sole caller always passes sim-time). Nautilus is fail-loud. | **Documented** — Legacy-only, canonical path clean. |
| 5 | LOW | Live intrabar VPOC tie-break: Legacy `get_current_vpoc` (insertion order) vs Nautilus `get_live_scalars` (price-sorted, fixed in F-02). Closed-bar VPOC unaffected. | **Documented** — live/viz only, Legacy retiring. |

## Scope

### In Scope
- Cross-engine footprint parity test (finding #1) locking the invariant + the
  intentional boundary exception.
- Persist findings #2–#5 as backlog.

### Out of Scope
- No logic changes — the family is sound; the boundary divergence is intentional
  and the canonical path is self-consistent.

## Success Criteria
- Non-boundary trades produce byte-identical footprint output across engines.
- The `period_end_ms` boundary trade is the single, documented divergence.
- All existing imbalance/footprint parity + diagonal + warmup tests still pass.
