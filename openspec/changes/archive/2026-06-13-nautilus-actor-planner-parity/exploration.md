# Exploration: Criterion 4 — Actor Planner Parity Proven at Scale

> Change: `nautilus-actor-planner-parity`
> Phase: explore | Artifact store: hybrid | Engram topic: `sdd/nautilus-actor-planner-parity/explore`

## Objective

Make a reduced/dependency-aware actor plan TRUSTWORTHY by PROVING it produces
byte-exact-identical results to the full 19-actor plan — across strategies and
days, not just one. Today the full plan is the safe default; per-test parity
passes but is not proven at scale. Roadmap criterion 4.

**Fidelity is inviolable**: any plan reduction that changes published indicator
values (even float last-bits) is a fidelity violation, not an optimization. The
point of criterion 4 is to PROVE equivalence, not assume it.

## Current State

**Planner (`backend_nautilus/backtest/actor_planner.py`)** maps a YAML strategy's
indicator references to required actors, preserving `FULL_ACTOR_ORDER` (19). Modes:
- `compat` — always returns the full 19-actor plan + advisory dependency metadata. Runs today.
- `warn` — dependency plan; unsupported indicators → WARNING.
- `strict` — dependency plan; unsupported indicators → BLOCK.

CLI `--planner-mode` defaults to `warn`, but `_resolve_actor_plan_metadata()` in
`run_backtest_nautilus.py` always executes the FULL canonical plan. The dependency
plan is advisory metadata only (`metrics["actor_plan"]["advisory_plan"]`);
`plan_source` is always `"actor_planner.full_actor_plan"` for real runs.
`build_raw_actors_and_strategy()` in `engine_runner.py` accepts an optional
`actor_plan` to filter actors; in production `actor_plan=None` → full 19 always run.

**Parity already proven** (`test_actor_planner_parity.py`):
1. `test_dependency_plan_vs_full_plan_signal_equality` (`@pytest.mark.signal_parity`,
   needs real aggTrades for `2026-03-10`): runs `05152026_diagnostic_vwap_tap_fidelity`
   with full vs dependency actor subsets; asserts normalized signal tuples + per-trade
   tuples equal. Scope: **1 strategy × 1 day × 50k ticks — signal/trade level, NOT aggregate metrics.**
2. `test_missing_dependency_detection_blocks_before_replay` — pure unit, no replay.

`test_actor_planner.py` (~40 tests): static/structural planner checks (mapping,
ordering, implicit inclusion, subset/duplicate, validation status, metadata). No replay.

**Documented divergence (now gated)**: a prior strategy-specific *minimal* VAH plan
diverged from full: full = 2 trades / +0.99 USDT (entries 22:10Z, 23:10Z); minimal =
2 trades / +4.35 USDT (entries 22:30Z, 23:30Z). Now behind
`RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN=1`, never runs by default.

**Root cause (3 closure bugs in the now-deleted experimental plan, not in `plan_for_strategies()`):**
1. `VolumeProfileActor` publish interval 300_000ms (minimal) vs 250ms (full) → `vah_1D_position` stale at 5m eval → shifted entries.
2. `OISignalsActor` included but `DeltaActor` absent → delta falls back to 0.0 → corrupts `oi_squeeze_4h` → MarketModeClassifier TRANSITION mis-detection.
3. `MinimalCVD4hActor` shorter seed window than full `CVDActor` → `cvd_divergence_4h` differs → further corrupts market mode.

The current `actor_planner.py` correctly closes `DeltaActor` before `OISignalsActor`
and includes `CVDActor` as implicit context. BUT publish-interval and seed-window
uniformity are NOT verified by any test and remain risks if the dependency plan is
ever promoted to the execution path.

## The Gap (what makes criterion 4 incomplete)

1. **No aggregate-metrics equivalence**: current test compares per-trade tuples only — not total_pnl, win_rate, max_drawdown, profit_factor (could diverge via float accumulation without showing per-trade).
2. **Single easy strategy × single day**: `05152026_diagnostic_vwap_tap_fidelity` has 100% coverage / near-identical plans. No replay parity for richer strategies (`trapped_squeeze_long`, `vpoc_daily_breakout_weekly_vwap_long`, etc.).
3. **No CI gate**: nothing in `test_parity_ci_gate.py` blocks a PR that breaks planner parity; the `signal_parity` test is data-guarded and not enforced.
4. **Publish-interval uniformity unverified** (root-cause bug #1).
5. **Seed-window uniformity unverified** (root-cause bug #3).

## Approaches

| Approach | Pros | Cons | Effort |
|---|---|---|---|
| **A. Broad characterization matrix (recommended)** — keep full plan canonical; add `@slow`/nightly test comparing dep-plan vs full-plan for 3-5 strategies × 2-3 days; compare FULL metrics (not just tuples); quarantine diverging strategies with diagnostics | Zero fidelity risk; closes "proven at scale"; divergences are documentary | No speed benefit yet; ~90 min for 5×3 matrix; CI multi-day data availability | Medium |
| **B. Fix closure + promote dep plan to default** — audit publish-interval/seed-window uniformity; run matrix; flip default to dep plan | Real speed gain; clean close | High fidelity risk until matrix 100% green; engine_runner audit; publish-interval risk | High |
| **C. Hybrid** — write A tests first; promote only after N consecutive nightly passes | Gradual confidence; gate prevents premature promotion; reversible | Two-phase; latency to speed benefit; two SDD cycles | Medium-High |

## Recommendation

**Approach A for THIS change. B/C as a subsequent change (promotion).**

Primary deliverable:
- `@pytest.mark.slow` parity matrix test in `test_actor_planner_parity.py` covering
  3-5 strategies with distinct actor requirements × 2-3 days; compares full metrics
  dicts (total_trades, total_pnl, win_rate, max_drawdown, profit_factor) not just
  per-trade tuples; clear diagnostic assertions on divergence; data guard via the
  existing `resolve_data_dir`/`skipif` pattern.

Secondary deliverable:
- Audit `engine_runner.py` for per-actor publish-interval / seed-window mutations in
  the `build_raw_actors_and_strategy(actor_plan=...)` path; add a guard/assertion that
  the actor subset uses identical intervals + seed windows to the full-plan path.

**Out of scope**: promoting the dependency plan to the execution default (separate SDD;
requires this matrix gate as prerequisite).

## Risks

1. **Publish-interval parity** — highest-severity risk before any promotion.
2. **Nightly duration** — ~6 min/full-day run; 5×3 matrix ~90 min → `@slow`/nightly only, never PR suite. See engram `nautilus/criterion5-performance`.
3. **CI data availability** — full-day parity needs real aggTrades parquet; only `2026-03-10` committed today.
4. **Strategy matrix maintenance** — exclude `liq_*`/`depth` strategies until actors ported.
5. **Fidelity regression if promoted prematurely** — undetected divergence post-promotion = silent corruption of VALIDATED results (top severity).

## Pointers for next phases

- `backend_nautilus/backtest/actor_planner.py` — `plan_for_strategies()`, `full_actor_plan()`, `IMPLICIT_CONTEXT_ACTORS`, `FULL_ACTOR_ORDER`.
- `backend_nautilus/backtest/engine_runner.py` — `build_raw_actors_and_strategy()` (actor_plan param), `_experimental_minimal_plan_enabled()`.
- `backend_nautilus/tests/test_actor_planner_parity.py` — extend with the matrix test.
- `scripts/run_backtest_nautilus.py` — `_resolve_actor_plan_metadata()`, `--planner-mode`.
- Test env: `.venv-nautilus` python for Nautilus tests.

**Next**: sdd-propose.
