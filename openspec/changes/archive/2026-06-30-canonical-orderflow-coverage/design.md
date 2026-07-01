# Design: Canonical OrderFlow Coverage

## Technical Approach

Port the missing Módulo 3.0/3.1 public contracts into the canonical Nautilus path without changing existing signal semantics. Add `LiquidationActor`, `FundingActor`, and `NetPositionsActor` as thin Nautilus seams around legacy-equivalent calculators, publish exact legacy keys, and make absent historical data explicit by publishing `None` for the full family. The design follows the existing `engine_runner.py` actor factory/order, `RegistryAdapter` flat-key registry, `MissingSimTimeError` fail-loud pattern, and actor-planner parity guard.

## Architecture Decisions

| Decision | Choice | Alternatives considered | Rationale |
|---|---|---|---|
| Actor seams | New actors in `backend_nautilus/indicators/{orderflow,general}/` with calculators copied/adapted from legacy | Reuse legacy async trackers directly | Nautilus actors must be deterministic, tick/replay driven, and free of `asyncio.sleep`/REST wall-clock loops. |
| Absent data | Publish all family keys as `None` when source unavailable | Publish zeros/default enum values | `None` already makes YAML conditions non-triggering; zeros fabricate market absence as signal evidence. |
| Data adapters | File/fixture/live injection adapters per source | Let actors call REST/files ad hoc | Keeps actor logic source-agnostic and preserves backtest/live fidelity seams. |
| sweep direction | Publish canonical `UP`/`DOWN`; resolver aliases `BUY`→`UP`, `SELL`→`DOWN` with one-time warning | Keep `BUY`/`SELL` forever or break YAMLs | Fixes public contract while preserving existing YAML behavior. |
| Semantics | Mark current sweep/trapped/absorption/imbalance as canonical for this change | Redesign now | Existing implementations are parity-proven; redesign is separate `canonical-orderflow-semantics-redesign`. |

## Data Flow

    Recorded/live source ──→ SourceAdapter ──→ Nautilus Actor ──→ Calculator
            │                       │                 │              │
            └─ absent? publish None └─ sim-time only ─┴─→ RegistryAdapter
                                                              │
                                                        YAML evaluator

Liquidations consume forceOrder-style events from recorded Parquet/live injection. Funding consumes markPrice/funding records. Net positions consume historical REST-recorded topLongShortPositionRatio rows or live injected REST samples. All timestamps come from event `ts_event`/record timestamp; no actor calculation may call wall-clock.

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/indicators/orderflow/liquidations.py` | Create | Legacy-equivalent liquidation calculator, 145-key family, `None` snapshot helper. |
| `backend_nautilus/indicators/orderflow/liquidations_actor.py` | Create | Nautilus actor, liquidation data adapter wiring, bar close/tick publish. |
| `backend_nautilus/indicators/general/funding.py` | Create | Funding calculator with 10-key parity and no default fabrication. |
| `backend_nautilus/indicators/general/funding_actor.py` | Create | Mark/funding recorded/live adapter actor. |
| `backend_nautilus/indicators/general/net_positions.py` | Create | Net position calculator with sim-time timestamp injection. |
| `backend_nautilus/indicators/general/net_positions_actor.py` | Create | Historical/live adapter actor; absent REST history publishes `None`. |
| `backend_nautilus/backtest/engine_runner.py` | Modify | Add actors to full factory/order and replay loop lists. |
| `backend_nautilus/backtest/actor_planner.py` | Modify | Add actor mappings for `liq_*`, `funding_*`, `net_*`; keep depth unsupported. |
| `backend/generator/nautilus_indicator_gate.py` | Modify | Remove `liq_*` quarantine and update message/log. |
| `backend_nautilus/signals/trigger_evaluator.py` | Modify | Normalize deprecated sweep enum condition values before comparison. |
| `backend_nautilus/backtest/coverage_matrix.py`, `docs/ORDERFLOW_COVERAGE_MATRIX.md` | Modify/Create | Public contract and coverage matrix. |
| `backend_nautilus/tests/test_*_parity.py` | Create | Liquidation, funding, net positions parity/absent-data tests. |

## Interfaces / Contracts

Adapters expose `get_at_or_before(ts_ms) -> dict | None` and `seed_until(start_ms) -> list[dict]`. Actor absent mode publishes `NONE_KEYS: dict[str, None]`. Contract registry entries include `key`, `module`, `actor`, `value_type`, `enum_values`, `deprecated_aliases`, `absent_behavior`, `canonical_status`.

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | 144/10/8 keys, `None` absent snapshots, sweep alias normalization | Synthetic fixtures, first differing key assertion. |
| Integration | Actor planner/gate/cache full-order hash | Update planner parity cells; `liq_*` no longer quarantined. |
| Fidelity | Sim-time only and legacy parity | Add wall-clock monkeypatch tests plus parity tests against legacy calculators. |

## Migration / Rollout

No data migration required. PR slices: (1) LiquidationActor + liq gate unblock, (2) FundingActor, (3) NetPositionsActor, (4) contract registry/matrix + sweep alias docs. Each slice must stay under 400 changed lines or become a chained PR.

## Open Questions

- [ ] Confirm the exact recorded directory conventions for funding/net-position history before implementation.
