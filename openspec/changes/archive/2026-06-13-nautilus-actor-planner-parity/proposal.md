# Proposal: Actor Planner Parity Proven at Scale (Criterion 4)

## Intent

Make a reduced/dependency-aware actor plan TRUSTWORTHY by PROVING it produces byte-exact-identical results to the full 19-actor plan across multiple strategies and days — not just one strategy/day at signal level. Today the full plan stays canonical and per-test parity passes, but equivalence is unproven at scale and ungated. Closing this unblocks future mass-screening speed (faster edge hunt) WITHOUT ever lying about results. Fidelity is inviolable: any plan reduction that shifts published values is a violation, not an optimization.

## Scope

### In Scope
- **PRIMARY**: `@pytest.mark.slow` parity MATRIX test in `backend_nautilus/tests/test_actor_planner_parity.py`: dependency-plan vs full-plan for 3-5 strategies with distinct actor needs (`05152026_diagnostic_vwap_tap_fidelity`, `trapped_squeeze_long`, `vpoc_4h_breakout_long`, `05142026_test_generator_manual_vah_position_only`) × 2-3 available days. Compares FULL metrics dicts (total_trades, total_pnl, win_rate, max_drawdown, profit_factor) AND per-trade tuples; data-guarded (`skipif` when aggTrades parquet absent); clear divergence diagnostics; quarantine strategies needing unported actors.
- **SECONDARY**: Audit `engine_runner.py` `build_raw_actors_and_strategy(actor_plan=...)` for per-actor publish-interval / seed-window mutations differing between subset and full path (prior divergence root cause); add a guard/assertion that the subset uses identical intervals + seed windows.
- CI gate intent documented (nightly enforcement, not PR suite).

### Out of Scope (explicit non-goals)
- Promoting the dependency plan to the execution default (separate future change gated by THIS proof).
- Performance optimization of indicator compute.
- L2/depth (`liq_*`/`depth`) strategies until actors ported.

## Capabilities

### New Capabilities
- `actor-planner-parity`: dependency-plan vs full-plan byte-exact equivalence proven at scale (metrics + per-trade), with publish-interval/seed-window uniformity guard and a nightly gate.

### Modified Capabilities
- `fidelity`: add a parity-at-scale gate scenario asserting dependency plan never diverges from canonical full plan on the covered matrix.

## Approach

Approach A from exploration: keep full plan canonical (zero fidelity risk), add the broad characterization matrix as the proof, audit interval/seed uniformity to close the documented root cause. Divergences are documentary (quarantine), never silent.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/tests/test_actor_planner_parity.py` | Modified | Add `@slow` matrix test |
| `backend_nautilus/backtest/engine_runner.py` | Modified | Interval/seed-window uniformity guard |
| `docs/FIDELITY_GATES_STATUS.md` | Modified | Document nightly gate intent |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Publish-interval parity drift | Med | Secondary audit + uniformity assertion |
| Nightly duration ~90min (5×3, ~6min/day) | High | `@slow`/nightly only, never PR suite |
| CI data availability (only 2026-03-10 committed) | Med | Data-guard `skipif`; document required days |
| Fidelity regression if promoted prematurely | Low/High-severity | Promotion is explicit non-goal; gated by this matrix |

## Rollback Plan

Revert the test + engine_runner guard commits. No production/execution path changes — full plan remains canonical throughout, so rollback carries zero behavioral risk.

## Dependencies

- `.venv-nautilus` (nautilus_trader) for replay tests.
- Real aggTrades parquet for covered matrix days.

## Success Criteria

- [ ] Matrix test asserts dep==full byte-exact on metrics + per-trade tuples for all covered (strategy × day) cells.
- [ ] Test is `@slow`/nightly, data-guarded, with actionable divergence diagnostics.
- [ ] Publish-interval/seed-window uniformity guard present in `engine_runner.py`.
- [ ] Nightly CI gate intent documented; diverging strategies quarantined, not silently passing.

## Delivery Note

Delivery strategy = auto-chain. Likely a single PR <400 lines; flag for split if the secondary `engine_runner` audit grows beyond the budget.
