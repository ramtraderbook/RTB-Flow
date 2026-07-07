# Proposal: OrderFlow 3.1 (rest) Forensic Audit + Hardening

## Intent

Intense forensic audit of the remaining 10 Module 3.1 (OrderFlow) actors across
both engines — aggressive, sweep, trapped, level_rejection, flow_ema,
trade_velocity, aggtrade_extras (VPIN/POI/unfinished auctions), liquidations,
oi_signals, changepoint — cross-referenced against an OSS microstructure
checklist (Binance aggTrade aggressor flag, VPIN Easley/López de Prado bucketing,
Market-Profile unfinished auction, OI as-of alignment), plus the fixes it
surfaced.

> The first audit round accidentally ran against a checkout 161 commits stale
> (`feat/paso6-frontend-familia-a`); this proposal is the RE-AUDIT against
> canonical `origin/master`. Two stale-branch "findings" (level_rejection 1h/4h
> overwrite, changepoint absent) were confirmed already-fixed / present on master
> and are NOT in scope.
>
> **Mid-audit reconciliation with #189/G1:** while this work was in flight,
> PR #189 ("data-layer/replay audit fixes G1-G7", JD+4R approved) merged to
> `origin/master` and independently fixed finding #1 (OI missing-data) via
> `OILookup.get()` returning `None` on miss + `OISignalsActor.on_bar` SKIPPING
> the period. This branch was rebased onto it; our redundant carry-forward variant
> (`get_asof`) and the now-mostly-dead detector None-not-False change were DROPPED
> in favor of G1 (findings #1/#4 below). Convergence, not conflict.

## Audit verdict

**Certified clean:** sweep, flow_ema, trade_velocity, changepoint (sim-time only,
no look-ahead, deterministic; sweep has a TRUE cross-engine parity test).

**Real findings** cluster in three themes:
1. **Missing-data fabrication / dead feeds** (OI fabricates a 0.0 drop on partial
   poll gaps; liquidations feed seam never wired yet advertised as supported).
2. **Silent-dead advertised keys** (OI family un-gated; trapped 4h/1D percentiles
   permanently None but in the LLM catalog; poi_*/unfinished advertised "ready"
   but unreachable).
3. **Same-engine "parity" tests** (aggressive scalars, trapped, level_rejection,
   oi) that leave the INVIOLABLE Legacy↔Nautilus byte-parity UNVERIFIED, plus a
   Nautilus bar-close/throttle cadence that degrades advertised keys vs Legacy.

## Findings & disposition

| # | Sev | Family | Finding | Disposition |
|---|-----|--------|---------|-------------|
| 1 | HIGH | oi_signals | `OILookup.get()` returns `0.0` on a missing 5m poll → consumer computes `oi_change = 0 − prev` = fabricated OI drop, then suppresses the real recovery next bar (`hist[-1].oi==0`). LIVE carries forward the last polled OI, so this is a backtest↔live fidelity divergence, not just data integrity. `all_oi_zero` only masks FULL absence. | **SUPERSEDED by #189/G1 (merged mid-audit)** — G1 makes `OILookup.get()` return `None` on miss and `OISignalsActor.on_bar` SKIP the period (no fabrication, no 0-append → recovery not suppressed). Fully closes the finding. Our independent carry-forward variant + its test were DROPPED on rebase; no OI file is touched by this change. |
| 2 | HIGH | aggtrade_extras (VPIN) | `vpin_percentile` ranks against an UNBOUNDED expanding `_vpin_history` list → memory growth + the SAME `vpin_value` maps to a different percentile/toxicity depending on elapsed buckets → soft backtest↔live divergence in a SHIPPED strategy (`vpin_toxicity_gate_scalp_long.yaml`). Catalog calls it "rolling". | **Fix** — back the percentile with a bounded rolling `deque(maxlen=N)`; correct catalog wording. Long backtest and fresh live converge once the window fills. |
| 3 | HIGH | liquidations | `LiquidationActor.seed_events()` has NO production caller (only tests) → all 145 `liq_*` publish `None` in every backtest regardless of recorded Parquet, yet BOTH generator gates + `coverage_matrix` advertise `liq_*` as supported. (`NetPositionsActor` had the identical seam and was honestly removed from the catalog.) | **Fix (re-gate, not wire)** — restore `liq_*` to the unsupported-in-Nautilus generator gates and correct `coverage_matrix` to "feed not wired → always None" (mirror net_positions). Wiring the real forceOrder feed with sim-time as-of ordering is a validated follow-up (promotion-ladder: liq needs paper validation first). |
| 4 | MED | oi_signals | No `has_oi_data` availability gate (only `liq_` is gated); `oi_*` advertised without a feed caveat; outside the OI window (feb-13-2026+) `_detect_position_flow` publishes `False` (looks like a real negative), not `None`. | **Partly SUPERSEDED by #189/G1 + annotation.** G1's actor-skip closes the common case (missing polls are skipped → detector never called → no False). A static `has_oi_data` gate does NOT fit (OI is only CONDITIONALLY dead; `has_liquidation_data` is a legacy-only artifact with no Nautilus caller). Detector None-not-False was DROPPED (mostly-dead under G1; the residual case is genuine recorded `0.0` rows, rare). Our contribution: an ACCURATE `coverage_matrix` + `semantic_catalog` feed-window caveat (feb-13-2026+) that does NOT overclaim None-not-False. |
| 5 | MED | trapped | `trapped_{longs,shorts}_count_pct_{4h,1D}`, `trapped_volume_pct_{4h,1D}`, `trapped_severity_{4h,1D}` (8 keys) are permanently `None` (no 4h/1D snapshot history) yet advertised in `semantic_catalog.yaml` → LLM can pick a never-true key. | **Fix** — drop the 8 dead 4h/1D keys from the LLM semantic catalog (5m/15m/1h retained). |
| 6 | MED | aggtrade_extras | `poi_*` / `unfinished_auction_*` marked `"ready"` in `coverage_matrix` but absent from the LLM catalog + semantic_catalog → computed and published into a void (unreachable by any strategy). | **Fix** — downgrade their `coverage_matrix` status to a "computed, not exposed" tier. |
| 7 | MED | aggressive | Nautilus publishes all aggressive keys only at bar close (`on_bar`); Legacy publishes on a 250 ms sim-time throttle. `aggressive_burst_detected` (60 s window, advertised in combinator) is only evaluated at 5m/15m/1h close → intra-bar bursts never observed. NOT a bt↔live break (Nautilus live is also bar-close), but a Legacy-parity + degraded-advertised-key gap. | **Fix** — add a 250 ms sim-time throttled tick publish in `AggressiveOrderTrackerActor.on_trade_tick`, mirroring the proven `SweepActor` pattern; add a TRUE cross-engine scalar parity test. |
| 8 | MED | level_rejection | No TRUE cross-engine parity test; actor throttles `calc.update()` at 5.0 s vs Legacy 0.25 s (test-proven to miss fast rejections). Canonical (Nautilus bt↔live) axis is self-consistent. | **Fix** — align the actor update throttle to 250 ms (mirror sweep/aggressive/legacy); add a TRUE cross-engine parity test; add a coincident 1h+4h dispatch regression. |
| 9 | MED | trapped | The only TRUE cross-engine parity test (`test_legacy_nautilus_calc_parity`) errors at collection without a `.env` (legacy `backend.config` Settings needs `BINANCE_API_*`) → the byte-parity guardrail is silently unprotected in env-less CI/worktrees. | **Fix** — make the legacy import inject `TIMEFRAMES` without loading `backend.config` Settings (or provide a test env fixture) so the guard actually runs. |
| 10 (#3b) | HIGH | actor_planner | `actor_planner._actors_for_ref` maps the three DEAD-FEED prefixes (`liq_`, `net_`, `funding_`) to their actors, so a strategy referencing *only* these would plan as `VALIDATED`/`promotable` despite producing zero trades. | **ATTEMPTED then REVERTED (deferred to follow-up).** A focused re-JD proved a blanket un-map is net-harmful: 12 shipped strategies use `liq_` as a *secondary* exit and would flip VALIDATED→WARNING, hard-gating the Paso 6 WFO/Robustness pipeline for the core catalog. The footgun is benign (`is_promotable` already `False`; PnL ladder discards zero-trade strategies). See Out-of-Scope #3b. |

## Scope

### In Scope
- Findings #1–#9 (P1 fidelity/runtime; P2 silent-dead; P3 test/parity hardening).
- Fixes touching shared calculators are applied byte-identically in both engines;
  feed/gate/catalog fixes are Nautilus-canonical.

### Out of Scope
- Wiring the real liquidations forceOrder feed (validated follow-up, #3).
- **actor_planner dead-feed advisory seam (#3b, deliberately deferred):** `liq_`/
  `net_`/`funding_` remain mapped to their actor in `_actors_for_ref`, so a
  strategy referencing them plans as VALIDATED. This was ATTEMPTED and REVERTED:
  a focused re-JD proved that un-mapping them flips 12 of the 20 shipped strategies
  (which use `liq_cascade_active` as ONE of several `exit_conditions`) from
  VALIDATED to WARNING, which hard-gates the Paso 6 WFO/Robustness fidelity
  pipeline (`analysis/loader.py`, `wfo/fold_runner.py`) for the entire core
  catalog. The targeted footgun (a dead-feed-ONLY strategy falsely VALIDATED) is
  benign: `is_promotable` is already `False` (depth SCREENING tier) and the
  PnL-based ladder discards zero-trade strategies. A correct fix must distinguish
  "dead-feed key is load-bearing" from "inert secondary exit" — a separate,
  careful design, not a blanket un-map.
- Wiring the OI feed with a full as-of pipeline beyond the carry-forward lookup (#1).
- flow_ema warmup-seed (documented locked tradeoff, LOW cosmetic only).
- Aggressive/level_rejection cadence is aligned to 250 ms; NOT a change to the
  underlying detector math.

## Success Criteria
- OI fabrication (finding #1) is closed by #189/G1 (adopted on rebase); this change
  ships no OI-feed code and adds only an accurate feed-window annotation.
- `vpin_percentile` uses a bounded window; a long-history and a fresh node converge.
- `liq_*` is gated OFF in the LLM-designer + batch-worker generator paths (via
  `nautilus_indicator_gate`) with an honest coverage note. NOTE: the `actor_planner`
  promotion/advisory seam is deliberately NOT re-gated (#3b, deferred — see
  Out-of-Scope; a blanket un-map breaks WFO/Robustness for the shipped catalog).
  `liq_*` remains in `semantic_catalog` (the gate rejects it at screening; full
  catalog removal to mirror net_/funding is a follow-up).
- The `coverage_matrix` + `semantic_catalog` OI annotation describes ACTUAL post-G1
  behavior (missing polls skipped; genuine recorded `0.0` still emit directional
  flags) — it does NOT claim the dropped None-not-False behavior.
- Dead trapped 4h/1D keys and unreachable poi/unfinished are removed/downgraded.
- TRUE cross-engine parity tests exist for aggressive scalars, level_rejection; the
  trapped cross-engine test runs without `.env`.
- Full 3.1 orderflow test suite green on `.venv-nautilus`.
