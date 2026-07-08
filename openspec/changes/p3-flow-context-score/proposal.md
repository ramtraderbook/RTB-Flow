# Proposal — p3-flow-context-score (Composite Flow Confluence Score)

**Change name:** `p3-flow-context-score`
**Phase:** P3, FINAL / OPTIONAL of the indicator-usability audit (P0+P1+P2 merged)
**Artifact store:** openspec
**Worktree (write):** `C:/Users/ramir/p3wt` · branch `feat/p3-flow-context-score` (based on origin/master)

---

## Intent

The Generator and edge-hunting have no single, cheap read of "how many independent flow signals agree
right now". Strategy authors must manually AND together CVD, delta, value-area, VWAP and absorption keys.
P3 adds a **read-only composite confluence score** that aggregates already-published registry keys into a
0-5 count per side plus a directional label — a convenience/context primitive for the Generator. It does
**NOT** replace YAML convergence, does **NOT** consume raw trades, does **NOT** submit orders, and involves
no ML/RL/auto-trading.

## Scope

### In Scope
- Three additive registry keys, both engines, byte-identical:
  - `flow_confluence_long` (int 0-5, never `None`), `flow_confluence_short` (int 0-5, never `None`),
    `flow_confluence_signal` ("LONG" | "SHORT" | "NEUTRAL").
- 5 components, weight 1 each (documented, tunable constants):
  1. `cvd_direction`: +1 long if BOTH `cvd_direction_1h` AND `cvd_direction_4h` == "RISING"; +1 short if BOTH == "FALLING".
  2. `delta_dominance_15m`: +1 long if "BUYERS"; +1 short if "SELLERS".
  3. `value_area_state_4h`: +1 long if "ABOVE_VA"; +1 short if "BELOW_VA".
  4. `vwap_session_position` (global): +1 long if "ABOVE"; +1 short if "BELOW".
  5. `absorption_active_15m` (fallback `volume_15m_unusual`): +1 to the indicated side — exact directional mapping is a **design detail** (keep it simple).
- `flow_confluence_signal`: "LONG" if `long >= 3 AND long > short`; "SHORT" if `short >= 3 AND short > long`; else "NEUTRAL" (including the tie where both `>= 3`).
- New Nautilus actor `backend_nautilus/indicators/orderflow/flow_confluence_actor.py`, slotted in `FULL_ACTOR_ORDER` AFTER `LevelRejectionActor`; registered in both `engine_runner.py` build paths + order-guard test.
- Legacy: pure fn at the tail of `OrderFlowModule._update_period_indicators`, cross-reading `registry.get("general"/"orderflow", ...)`.
- 3 catalog entries (`family: orderflow_event`, `role_hint: context`/`filter`) + one disabled reference YAML (validator-clean: real trigger required, flow_confluence optional/filter).
- Cross-engine parity + unit + determinism tests.

### Out of Scope
- Any raw-trade consumption, order submission, ML/RL, auto-trading.
- Depth (3.2) inputs; replacing YAML convergence; new indicator sub-package; non-uniform weight tuning.
- Cribado cache rebuild is a documented post-merge follow-up, not code here.

## Capabilities

### New Capabilities
- `flow-confluence-score`: read-only composite score (2 ints 0-5 + 1 directional label) aggregating existing GENERAL+ORDERFLOW keys, dual-engine identical, sim-time deterministic, graceful (missing input → 0 points).

### Modified Capabilities
- None (purely additive keys; no existing requirement changes).

## Approach

Approach 1 from exploration: reuse the proven `LevelRejection*` cross-module aggregation pattern. Nautilus =
new stateless actor placed after `LevelRejectionActor` (all 5 producers already fresh); legacy = tail pure fn
in `OrderFlowModule`. Pure function of the per-cycle registry snapshot → deterministic + sim-time by
construction (no wall-clock). A missing/`None` input contributes 0 to both counts; the counts are ALWAYS int
0-5. Weights + threshold live as documented module-level constants (ordered `(key_template, direction_fn)`
pairs) so weights can later become non-uniform without an API break.

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/indicators/orderflow/flow_confluence_actor.py` | New | stateless composite actor, publishes 3 keys |
| `backend_nautilus/backtest/actor_planner.py` | Modified | add to `FULL_ACTOR_ORDER` after `LevelRejectionActor`; gate `_needs_any("flow_confluence_")` |
| `backend_nautilus/backtest/engine_runner.py` | Modified | add actor in BOTH build paths, same position |
| `backend_nautilus/tests/test_engine_runner_actor_order_guard.py` | Modified | mirror new position |
| `backend/indicators/orderflow/module.py` (+`flow_confluence.py`) | Modified/New | legacy tail pure fn, cross-module registry reads |
| `backend/llm/semantic_catalog.yaml` | Modified | 3 entries, `orderflow_event` / context+filter |
| `backend/signals/strategies/p3_flow_confluence_reference.yaml` | New | disabled reference (real trigger required) |
| tests (both engines) | New | parity + unit + determinism |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Directional-looking `flow_confluence_signal` auto-satisfies a directional archetype slot (p2a/p2b lesson) | Med | family `orderflow_event` (NEUTRAL/structure), role_hint context/filter, screening-tier disclaimer; reference YAML uses it optional/filter only |
| absorption/volume → directional point mapping unclear | Med | flag as design detail; keep simple, document neutral-confirmation fallback |
| Legacy↔Nautilus key/value drift | Med | cross-engine parity test in the SAME PR |
| `None` count crashes a downstream sum | Low | invariant: counts ALWAYS int 0-5, never `None`; unit test |
| Stale Cribado cache after `code_hash` drift | High | rebuild `build_cache_nautilus.py` post-merge before trusting screening |
| Exceeds 400-line budget | Low | est ~200-320 lines; single self-contained slice |

## Rollback Plan

Additive-only. Revert the feature branch (or the actor+fn+catalog commits); no persisted-schema migration.
Existing keys untouched, so revert cannot regress current behavior. Rebuild Cribado cache after revert to
clear `code_hash` drift.

## Dependencies

- P0+P1+P2 merged into base (present). No new libraries (no scipy).

## Success Criteria

- [ ] `flow_confluence_long`/`_short` (int 0-5, never `None`) + `flow_confluence_signal` published, both engines.
- [ ] Missing/`None` input contributes 0; score never crashes on partial/warmup data.
- [ ] `flow_confluence_signal` follows the locked threshold+tie rule (both `>= 3` → NEUTRAL).
- [ ] Cross-engine parity test green; determinism preserved (sim-time only).
- [ ] Catalog entries surface in Generator with non-directional family; reference disabled YAML validates.
- [ ] Weights/threshold are documented tunable constants.
- [ ] Cribado cache-rebuild step documented in the verify plan.

## Proposal question round

Interactive product questions could not be asked directly (delegated executor, no user channel). Orchestrator
has LOCKED all major decisions (keys, score semantics, per-TF inputs, threshold+tie rule, family/role_hint,
architecture). One design detail remains for the design phase, not blocking:

1. **absorption/volume directional mapping** — `absorption_active_15m` (and its `volume_15m_unusual`
   fallback) has no intrinsic long/short direction. *Assumption:* count it toward whichever side the other
   momentum inputs (cvd/delta) already favor, OR as a neutral confirmation adding to both — design decides,
   keep it simple. Confirm in design before spec lock.
