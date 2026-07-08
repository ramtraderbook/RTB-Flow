# Exploration — p3-flow-context-score

> Worktree: C:/Users/ramir/p3wt (branch feat/p3-flow-context-score, based on origin/master, P0+P1+P2 merged).
> P3 (FINAL, OPTIONAL) of the indicator-usability audit. Composite CONFLUENCE SCORE aggregating already-published registry keys. Read-only aggregation, no raw-trade consumption, does not replace YAML convergence.

## Current State

Two engines publish identical flat registry keys with cross-engine parity tests (ADR-0010). Precedent for cross-module/cross-TF aggregation-only actors already shipped twice:
- Legacy: `LevelRejectionCalculator` (owned inside `OrderFlowModule`) cross-reads GENERAL module's `vwap_session` via `self.registry.get("general", "vwap_session")` — `backend/indicators/orderflow/module.py:622-625`.
- p2b (`cvd_divergence_*_confluence`, shipped, archived `openspec/changes/archive/2026-07-08-p2b-cvd-divergence-confluence/`): pure fn `divergence_confluence()` called inline inside `OrderFlowModule._update_period_indicators` right after `if need_cvd:` publishes (module.py:661-676), reading its OWN module's other-TF registry keys (`cvd_divergence_{t}` for t in 15m/1h/4h). Same pattern duplicated in Nautilus `CVDActor.on_bar` (`backend_nautilus/indicators/orderflow/cvd_actor.py:447-450` — reads `self._registry.get(...)`, flat namespace, no module prefix).
- Nautilus `LevelRejectionActor` (`backend_nautilus/indicators/orderflow/level_rejection_actor.py:233-247`) is the Nautilus-side CROSS-MODULE precedent: reads `naked_vpoc_nearest_*` and `vwap_session` (published by VWAPActor, a different actor) directly off the flat registry with no module prefix.
- Nautilus actor ordering is a hard contract: `FULL_ACTOR_ORDER` tuple in `backend_nautilus/backtest/actor_planner.py:38-65` (26 actors) is the single source of truth; `backend_nautilus/tests/test_engine_runner_actor_order_guard.py` asserts `engine_runner.py`'s two build paths (`build_registry_and_actors`, `build_raw_actors_and_strategy`) match it exactly (guards against silent drop/add drift).

All 5 default scoring inputs verified present in BOTH engines with matching key names:

| Input | Legacy | Nautilus | Cadence |
|---|---|---|---|
| `cvd_direction_{tf}` | `backend/indicators/orderflow/cvd.py:287` | `backend_nautilus/indicators/orderflow/cvd.py:290` | per-TF period close |
| `delta_dominance_{tf}` | `backend/indicators/orderflow/delta.py:182` | `backend_nautilus/indicators/orderflow/delta.py:204` | per-TF period close |
| `value_area_state_{tf}` | `backend/indicators/general/volume_profile.py:1036,1078` | `backend_nautilus/indicators/general/volume_profile.py:1045,1087` | per-TF period close |
| `vwap_session_position` (global, no TF suffix) | `backend/indicators/general/module.py:690` | `backend_nautilus/indicators/general/vwap.py:341` | published on period close (5m-cadence, TF-independent) |
| `absorption_active_{tf}` | `backend/indicators/orderflow/absorption.py:261` | `backend_nautilus/indicators/orderflow/absorption.py:274` | per-TF period close |
| `volume_{tf}_unusual` (fallback if absorption unavailable) | `backend/indicators/general/volume_analyzer.py:271,419,455` | `backend_nautilus/indicators/general/volume_analyzer.py:278,426,462` | per-TF period close, `None` during warmup |

No depth-module (3.2) key is in the default input list — this composite spans only GENERAL + ORDERFLOW modules, not depth.

Actor ordering check for Nautilus: in `FULL_ACTOR_ORDER`, all 5 producer actors (`VWAPActor` pos 1, `VolumeProfileActor` pos 6, `CVDActor` pos 11, `DeltaActor` pos 12, `AbsorptionActor` pos 16) already run BEFORE `LevelRejectionActor` (pos 23) and `TechnicalIndicatorsActor` (pos 26, last). A new confluence actor slotted after `LevelRejectionActor` is guaranteed all 5 inputs are fresh for that cycle.

Legacy orchestration: `on_period_close_sync` publishes all 5 scoring inputs, and `OrderFlowModule` already reads GENERAL's registry cross-module (LevelRejection precedent) — so OrderFlowModule is a defensible legacy home, called at the tail of `_update_period_indicators` (mirroring p2b's placement).

## Affected Areas

- `backend_nautilus/backtest/actor_planner.py` — add new actor name to `FULL_ACTOR_ORDER` (position after `LevelRejectionActor`); gate on `_needs_any("flow_confluence_")` like every other optional actor (NOT always-on).
- New actor `backend_nautilus/indicators/orderflow/flow_confluence_actor.py` — reads registry flat, computes 2 ints + 1 enum string, publishes 3 keys, no owned accumulator state (stateless).
- `backend_nautilus/tests/test_engine_runner_actor_order_guard.py` and `engine_runner.py`'s two build-path lists — must add the new actor name in the same position everywhere.
- `backend/indicators/orderflow/module.py` — legacy home: a pure fn (`flow_confluence.py` or inline) called at the tail of `_update_period_indicators`, cross-reading `self.registry.get("general", key)` and `self.registry.get("orderflow", key)`/local state.
- `backend/llm/semantic_catalog.yaml` — 3 new catalog entries; family NEUTRAL/structure (e.g. `orderflow_event`), role_hint context/filter — NOT a directional archetype family.
- New disabled reference YAML (`backend/signals/strategies/p3_flow_confluence_reference.yaml`).
- Parity/unit/determinism tests (e.g. `backend_nautilus/tests/test_flow_confluence_parity.py`).
- Cribado cache: touching any indicator file bumps `code_hash` — rebuild via `scripts/build_cache_nautilus.py` before trusting screening runs. Non-blocking documented follow-up.

## Approaches

1. **New standalone actor (Nautilus) + tail-of-module pure fn (legacy)** — mirrors `LevelRejectionActor`/`LevelRejectionCalculator` precedent exactly. Pros: matches EXISTING cross-module precedent; ordering guaranteed + guarded by test. Cons: two code shapes per engine (accepted p2b asymmetry). Effort: Medium (~200-320 lines).
2. **Inline in one existing owner module only** — piggyback on LevelRejection cross-reader. Pros: no new actor/ordering churn. Cons: couples unrelated feature; hidden-gating bug risk (score only computes inside another gate). Higher correctness risk.
3. **Standalone actor in a NEW `context`/`confluence` sub-package** — cleanest ownership. Cons: new sub-package for a single actor, no precedent, extra churn for a P3-optional slice.

## Recommendation

Approach 1 (new standalone actor in Nautilus placed in `orderflow/` next to `LevelRejectionActor`, tail-of-`_update_period_indicators` pure fn in legacy `OrderFlowModule`). Reuses the ALREADY-PROVEN cross-module aggregation pattern, keeps ordering mechanically enforced, avoids the hidden-gating risk of option 2 and the package-churn cost of option 3.

## Key Design Answers

1. **Determinism/None**: pure function of the registry snapshot per cycle → deterministic and sim-time-only by construction. Missing/`None` input contributes 0 to BOTH counts (never crashes). `flow_confluence_long`/`_short` are ALWAYS `int` 0-5, NEVER `None` (unlike p2b's tri-state CVD confluence). Rationale: this is an additive convenience COUNT, and "0 because nothing warmed up yet" is the semantically correct value; a `None` count would need special-casing everywhere it's summed. `flow_confluence_signal` = "LONG" if `long >= threshold AND long > short`, "SHORT" if `short >= threshold AND short > long`, else "NEUTRAL" (threshold 3; tie/both-above → NEUTRAL).
2. **Configurability**: weights + threshold as module-level typed constants near the fn/actor (mirrors `CONFLUENCE_TFS`/`PROFILE_SHAPE_UPPER_THRESHOLD` precedents). E.g. `FLOW_CONFLUENCE_THRESHOLD = 3`, plus an ordered tuple of `(input_key_template, direction_fn)` pairs so weights could later become non-uniform without an API break.
3. **Scope judgment**: single cohesive change, ~200-320 changed lines, comfortably under the 400-line review budget. No reason to split; smallest/most self-contained of the P-series (pure aggregation, zero new raw-trade code, zero new state).
4. **Cribado cache rebuild**: touching indicator files bumps `code_hash`; document `build_cache_nautilus.py` rebuild as a non-blocking follow-up.

## Open Product Decisions (now locked by orchestrator)

- Tie-break for `flow_confluence_signal` when both reach threshold → NEUTRAL. LOCKED.
- Per-TF choices: cvd_direction = 1h AND 4h (both must agree); delta_dominance = 15m; value_area_state = 4h; vwap_session_position = global; absorption_active = 15m (fallback volume_15m_unusual). LOCKED.
- absorption/volume → directional point mapping: DESIGN detail to specify (keep simple).

## Ready for Proposal

Yes — investigation confirms feasibility, exact precedents, and file-level touch points in both engines.
