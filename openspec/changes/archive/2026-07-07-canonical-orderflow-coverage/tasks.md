# Tasks: Canonical OrderFlow Coverage (Batch 4)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~1,780 |
| 400-line budget risk | High |
| Chained PRs recommended | Yes |
| Suggested split | PR 1 → PR 2 → PR 3 → PR 4 |
| Delivery strategy | auto-forecast |
| Chain strategy | pending |

Decision needed before apply: Yes
Chained PRs recommended: Yes
Chain strategy: pending
400-line budget risk: High

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | LiquidationActor + liq_* gate unblock | PR 1 | Largest slice (~700 lines); parity tests, actor planner wiring, engine runner. Base: feature/tracker branch. |
| 2 | FundingActor | PR 2 | ~400 lines; calculator + actor + parity tests. Base: PR 1 branch. **Open**: confirm funding-record directory convention before starting. |
| 3 | NetPositionsActor | PR 3 | ~400 lines; calculator + actor + parity tests. Base: PR 2 branch. **Open**: confirm net-position directory convention before starting. |
| 4 | Contract registry, coverage matrix, sweep_direction alias, spec updates | PR 4 | ~250 lines; trigger_evaluator normalization, ORDERFLOW_COVERAGE_MATRIX.md, delta-spec. Base: PR 3 branch. |

> **Gate review note**: `backend/generator/combinator.py` is read-only catalog reference; no structural modification needed unless implementation discovers otherwise.

---

## Phase 1: LiquidationActor + Gate Unblock (PR 1)

- [ ] 1.1 Create `backend_nautilus/indicators/orderflow/liquidations.py` — 144-key calculator from legacy, `None` snapshot for absent data, `MissingSimTimeError` guard
- [ ] 1.2 Create `backend_nautilus/indicators/orderflow/liquidations_actor.py` — Nautilus actor seam with forceOrder event adapter, bar/tick publish
- [ ] 1.3 Modify `backend_nautilus/backtest/engine_runner.py` — add LiquidationActor to factory, `actors_with_bar`, `actors_tick` lists
- [ ] 1.4 Modify `backend_nautilus/backtest/actor_planner.py` — map `liq_*` prefix to `LiquidationActor`
- [ ] 1.5 Modify `backend/generator/nautilus_indicator_gate.py` — remove `liq_*` from `_UNSUPPORTED_INDICATOR_PREFIXES`; update error message
- [ ] 1.6 Create `backend_nautilus/tests/test_liquidation_parity.py` — synthetic fixture parity test + absent-data `None` assertion + sim-time monkeypatch gate

## Phase 2: FundingActor (PR 2)

- [ ] 2.1 Create `backend_nautilus/indicators/general/funding.py` — 10-key calculator, `None` snapshot when no funding mark data
- [ ] 2.2 Create `backend_nautilus/indicators/general/funding_actor.py` — actor with mark/funding recorded/live adapter
- [ ] 2.3 Modify `engine_runner.py` — add FundingActor to factory/lists
- [ ] 2.4 Modify `actor_planner.py` — map `funding_*` prefix
- [ ] 2.5 Create `backend_nautilus/tests/test_funding_parity.py`

## Phase 3: NetPositionsActor (PR 3)

- [ ] 3.1 Create `backend_nautilus/indicators/general/net_positions.py` — 9-key calculator, sim-time injection, absent REST history → `None`
- [ ] 3.2 Create `backend_nautilus/indicators/general/net_positions_actor.py` — actor with historical/live REST adapter
- [ ] 3.3 Modify `engine_runner.py` — add NetPositionsActor to factory/lists
- [ ] 3.4 Modify `actor_planner.py` — map `net_*` prefix
- [ ] 3.5 Create `backend_nautilus/tests/test_net_positions_parity.py`

## Phase 4: Contracts, Matrix, sweep_direction Alias, Docs (PR 4)

- [ ] 4.1 Modify `backend_nautilus/signals/trigger_evaluator.py` — normalize sweep direction: publish `UP`/`DOWN`, retain `BUY`/`SELL` as deprecated aliases with one-time warning
- [ ] 4.2 Create `docs/ORDERFLOW_COVERAGE_MATRIX.md` — formal coverage/semantics matrix for all Módulos 3.0/3.1 indicators
- [ ] 4.3 Update `openspec/specs/actor-planner-parity/spec.md` — remove `liq_*` quarantine, add deferral doc for semantics redesign
- [ ] 4.4 Update `backend_nautilus/backtest/coverage_matrix.py` — add new actor entries for liq_*, funding_*, net_*

> **Open question**: Confirm exact recorded directory conventions for funding/net-position history before PR 2/3 implementation.
