# Covered-window Campaign candidate search
Branch `research/campaign-covered-window` on `285efdb0`. Reauthorized window and cohort; previous call remains charged to the six-call ceiling. No production, providers, venue, cache mutation, approvals or reserved data.

## Specs

- S1: "pues consiguelo: Campaign operativa sigue bloqueada hasta tener un candidato distinto que supere el Replay y parámetros aprobados para ese YAML exacto. L"
- S2 (choice accepted): "Nueva búsqueda del 25/7 al 23/8 (recomendada)" — "Máximo dos finalistas y cuatro de los cinco Replays restantes. Validar datos y plan nativo antes de lanzar."

## Tasks

- [ ] T1 [S1,S2] Pre-register/freeze four distinct trend rules with exact bytes; verify all actor plans and content-level raw inputs, then run Cribado activity only. Local worktree. Commit: pending; in progress.
- [ ] T2 [S1,S2] Maximum two finalists and four additional fresh native calls (five total at most under unchanged overall six). A gates B for each, no replacement/retry/holdout. Independent ledger and fills sample. Commit: pending.
- [ ] T3 [S1,S2] Only a verified two-block winner can be staged for explicit exact-byte owner checkpoint; otherwise record outcome and preserve reservations. Commit: pending.

## Log

- L1: User selected "Nueva búsqueda del 25/7 al 23/8 (recomendada)" following failed May/June native admission. Prior call receipt immutable at `.worktrees/campaign-earlier-search/results/eligible_campaign/fresh-comparison.json`; one call consumed. `actor_planner.py` and any cache-hashed producer remain untouched. This is neither a retry nor a candidate replacement within prior work.
- L2 (pre-registration): BTCUSDT Cribado discovery 2026-07-25..07-31, native A 2026-08-01..08-07 and B 2026-08-12..08-18. All blocks disjoint. Prospective Campaign development 07-25..08-19 (26 days), provisional separate OOS 08-20..08-23 (4 days, not a sufficiency or promotion claim; needs owner review on a winner). No previous reservations opened: auxiliary seeds start 07-13, after the June 15–July 12 reserve, and end at each evaluated block. No market/tick/indicator reads from 08-20 onward on this search; preserve Aug 24 through Oct 26 reservations.
- L3: Technical intraday hypotheses, 5m entry cadence. Pullback LONG: RSI15m in [35,45], MACD1h>0 and ADX1h>=25 in bullish regime; SHORT: RSI15m in [55,65], MACD1h<0 and ADX1h>=25 in bearish regime. Directional pressure LONG: DI+15m>=35, DI-15m<=15, ADX1h>=28, MACD histogram1h>0, bullish; SHORT mirrored in bearish. Thresholds are states, not crossover events. Distinct from all prior rejected rules and no value-area, VWAP, OI indicator, or depth requirement. Identical fixed 333.33 USDT notional, 0.5% SL, 1.8R full TP, 2h max hold, one-hour cooldown and 3/day cap, no trailing, context invalidation on. Capital 5000 virtual, leverage 1, fees 0.055% taker/0.020% maker and 0.01% per-side haircut.
- L4: Canonical plan must explicitly be promotable, 100% mapped and no known inert refs. Candidate files, actual raw tick metadata, daily OI time/finite positive schema and >=90% unique UTC 5-minute buckets per day verified for both blocks before Replay (>=260 over 288). No native launch on a missing plan/feed/fidelity receipt. Cribado exact cache readiness, ≥5 distinct booked entries across ≥3 days, cap saturated at most one third of active days. Rank more days, then lower rotation, then frozen order; at most two finalists. No lift via PnL/WR of Cribado.
- L5: Both native blocks must individually be cache-free `nautilus_trade_fill` with exact verified YAML hash, passing fidelity and VALIDATED provenance, ≥3 distinct entries across ≥2 days, strictly positive independent net after haircut, no liquidation or unresolved boundary position, funding covered if held across a settlement, sampled fills resolved. ≥10 total distinct entries. No override, presentation or downstream if conditions not met.
