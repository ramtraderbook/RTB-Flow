# Proposal: Canonical OrderFlow Coverage (Batch 4)

## Intent

Port the three remaining Nautilus actors (Liquidation, Funding, NetPositions), unblock 12 YAMLs from Cribado screening, standardize public indicator contracts (fix `sweep_direction` mismatch), and formally decide canonical definitions for sweep/trapped/absorption/imbalance. Semantics redesign is gated as a follow-up — current definitions already have parity and work.

## Scope

### In Scope
- Port `LiquidationActor` (145 keys), `FundingActor` (10 keys), `NetPositionsActor` (8 keys) with parity tests
- Explicit None/absent-data behavior in backtest when liq_*/funding_*/net_* historical data is unavailable
- Unblock `liq_*` in `nautilus_indicator_gate.py` and `actor-planner-parity` quarantine
- Fix `sweep_direction` contract: normalize to "UP"/"DOWN" at publish, retain "BUY"/"SELL" as deprecated aliases
- Create `docs/ORDERFLOW_COVERAGE_MATRIX.md` — formal coverage/semantics matrix for Módulos 3.0/3.1
- Formally decide current sweep/trapped/absorption/imbalance definitions ARE canonical

### Out of Scope
- Semantics redesign of sweep/trapped/absorption/imbalance logic (gated follow-up: `canonical-orderflow-semantics-redesign`)
- Módulo 3.2 Depth port to Nautilus (separate long-term debt)
- Net positions historical REST data reconstruction (irrecoverable per Binance ~30-day limit)

## Capabilities

### New Capabilities
- `nautilus-orderflow-actors`: Port LiquidationActor, FundingActor, NetPositionsActor to Nautilus with parity tests, absent-data None behavior, and gate unblocking.
- `orderflow-indicator-contracts`: Formalize public indicator contracts (key names, value types, enum values) for YAML consumption, including sweep_direction normalization with backward-compatible aliases.

### Modified Capabilities
- `actor-planner-parity`: Remove `liq_*` quarantine since LiquidationActor is ported; update quarantine registry and validation_status logic.

## Approach

Port-First, Redesign-Later (exploration Approach 3). Each actor ports with EXACT key compatibility — no renames, no breaking changes. Absent-data contract: actors publish `None` for all keys when the data source is unavailable in backtest (no fabricated values — fidelity inviolable). The `sweep_direction` fix adds normalization at publish time ("BUY"→"UP", "SELL"→"DOWN"); old values retained as deprecated aliases with a one-time warning. Canonical definitions for sweep/trapped/absorption/imbalance declared as-is (parity-proven, working); future semantics redesign is a gated separate change.

**Affects**: CANÓNICO (`backend_nautilus/`) primarily; minor LEGACY touches (`backend/generator/nautilus_indicator_gate.py`, `backend/generator/combinator.py`).
**Fidelity impact**: No wall-clock leaks (all sim-time via `MissingSimTimeError` guards); parity tests validate against legacy; absent-data None prevents fabricated signals.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/indicators/orderflow/liquidation*.py` | New | LiquidationActor + calculator (145 keys) |
| `backend_nautilus/indicators/general/funding*.py` | New | FundingActor + calculator (10 keys) |
| `backend_nautilus/indicators/general/net_positions*.py` | New | NetPositionsActor + calculator (8 keys) |
| `backend_nautilus/indicators/orderflow/sweep.py` | Modified | sweep_direction normalization + aliases |
| `backend/generator/nautilus_indicator_gate.py` | Modified | Unblock liq_* prefix |
| `openspec/specs/actor-planner-parity/spec.md` | Modified | Remove liq_* quarantine |
| `docs/ORDERFLOW_COVERAGE_MATRIX.md` | New | Coverage/semantics matrix |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Liquidation Parquet data path novel in Nautilus | Med | Custom loader; parity test on synthetic events |
| Net positions REST wall-clock leak | Med | Sim-time via OI Tracker pattern; None when no data |
| sweep_direction alias breaks YAMLs | Low | Old values retained as deprecated aliases |
| liq_* Cribado gets None (no Parquet) | Low | Matches today's behavior; gate warns not zeros |

## Rollback Plan

Revert each PR independently. Actor ports are additive (new files). Gate unblock is a one-line revert. `sweep_direction` normalization is behind the publish layer — reverting restores old "BUY"/"SELL" values. No data migrations, no schema changes.

## Dependencies

- LiquidationRecorder Parquet files for backtest liq_* data (if available)
- OI Tracker REST polling pattern as reference for NetPositionsActor

## Success Criteria

- [ ] Three parity tests pass: `test_liquidation_parity.py`, `test_funding_parity.py`, `test_net_positions_parity.py`
- [ ] `liq_*` no longer quarantined in `actor-planner-parity`; 12 YAMLs enter Cribado
- [ ] `sweep_direction` publishes "UP"/"DOWN" with "BUY"/"SELL" as deprecated aliases
- [ ] Absent-data: all liq_*/funding_*/net_* keys publish `None` when data unavailable
- [ ] `docs/ORDERFLOW_COVERAGE_MATRIX.md` covers all Módulos 3.0/3.1 indicators
- [ ] All existing parity tests still pass (no fidelity regression)
