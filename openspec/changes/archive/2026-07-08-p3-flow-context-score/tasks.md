# Tasks: p3-flow-context-score

Source of truth for implementation order. Design (`design.md`) is authoritative for exact
mechanics; this file sequences the work and calls out the two CRITICAL must-honor items.

Legend: `[S]` = sequential (depends on prior task) · `[P]` = can run in parallel with sibling
`[P]` tasks in the same group once its prerequisites are done.

---

## Group 0 — Pre-flight verification (do first, cheap, prevents wrong assumptions)

- [x] **T0.1** `[S]` Confirm `_gen_catalog.py` does or does not exist in this checkout
      (`fd _gen_catalog.py` / `Glob **/_gen_catalog.py`).
      **CONFIRMED ABSENT** — same finding as the prior orderflow-aggtrade-indicators Slice 6
      precedent. `semantic_catalog.yaml` treated as the hand-maintained source of truth; the
      3 catalog entries were added directly there (T4), with a note recorded inline in the
      YAML at the insertion point.
- [x] **T0.2** `[P]` Re-verified producer keys/values against current checkout:
      `cvd_direction_{1h,4h}` (CVDActor.get_direction, cvd.py:178/290) —
      RISING/FALLING/FLAT; `delta_dominance_15m` (DeltaActor, delta.py:204) —
      BUYERS/SELLERS/NEUTRAL; `value_area_state_4h` (VolumeProfileActor `_value_area_state`,
      general/volume_profile.py:1136) — ABOVE_VA/BELOW_VA/INSIDE_VA/None; `vwap_session_position`
      (VWAPActor, general/vwap.py:341) — ABOVE/BELOW/None; `absorption_active_15m`
      (AbsorptionActor `any_active`, absorption.py:260/274) — bool; `volume_15m_unusual`
      (VolumeAnalyzer, general/volume_analyzer.py:278) — bool/None. No drift from design.
      Note: VWAP/VolumeProfile/VolumeAnalyzer actors live under `indicators/general/`, not
      `indicators/orderflow/` (design's file-path shorthand was imprecise but values matched).
- [x] **T0.3** `[P]` Confirmed `FULL_ACTOR_ORDER` current state and insertion anchors:
      `actor_planner.py` FULL_ACTOR_ORDER had `LevelRejectionActor` at pos 23 (0-indexed),
      `OISignalsActor` immediately after — inserted `FlowConfluenceActor` between them (new
      27-entry tuple). `engine_runner.py` `_RAW_ACTOR_FACTORY_NAMES`/`_EXPECTED_ACTOR_ROUTING`
      mirrored identically.

_Satisfies: Requirement "Cross-Engine Parity" (pre-req: confirm both engines read the same key
names before writing the pure fn) + Requirement "Published Keys and Types" (confirm exact value
vocab)._

---

## Group 1 — Pure scoring function (both engines, byte-identical)

- [x] **T1.1** `[S]` Created `backend_nautilus/indicators/orderflow/flow_confluence.py`:
      `FLOW_CONFLUENCE_THRESHOLD = 3`, `FLOW_CONFLUENCE_WEIGHT = 1` module constants +
      `flow_confluence_score(get) -> tuple[int, int, str]` exactly per design section A
      (5 components, ints never None, LONG/SHORT/NEUTRAL thresholding).
- [x] **T1.2** `[S]` Created `backend/indicators/orderflow/flow_confluence.py` as a
      byte-identical copy of T1.1 (verified via `diff` — 0 differences).

---

## Group 2 — Nautilus actor + registration (CRITICAL ordering item #1)

- [x] **T2.1** `[S]` Created `backend_nautilus/indicators/orderflow/flow_confluence_actor.py`,
      modeled on `LevelRejectionActor` but simpler: `BaseAccumulatorActor` subclass, stateless,
      `on_start` → `_setup_bar_types` + `_subscribe_all` + `_seed_all` (mark all TFs warmed, no
      history). No `on_trade_tick` handler (bar-only, routing `_ROUTING_BAR_ONLY`). `on_bar(bar)`
      reads the 6 input keys via `self._registry.get`, calls `flow_confluence_score`, publishes
      3 flat scalars — no `_{tf}` aliases.
- [x] **T2.2** `[S]` Registered in `backend_nautilus/backtest/actor_planner.py`:
      `FULL_ACTOR_ORDER` — inserted `"FlowConfluenceActor"` after `"LevelRejectionActor"`,
      before `"OISignalsActor"`. `_actors_for_ref(ref)` — added a
      `_has_any_prefix(key, ("flow_confluence_",))` branch returning
      `{"VWAPActor", "CVDActor", "DeltaActor", "AbsorptionActor", "GeneralAccumulatorsActor",
      "VolumeProfileActor", "FlowConfluenceActor"}` (full 6-producer dependency set + itself).
      No change needed to `ordered_actors` construction (confirmed — membership in
      FULL_ACTOR_ORDER handles it automatically).
- [x] **T2.3** `[S]` **CRITICAL — runtime order in `build_registry_and_actors`**
      (`backend_nautilus/backtest/engine_runner.py`): import added near LevelRejectionActor
      import; `flow_confluence_actor = reg(FlowConfluenceActor(registry=registry))` constructed
      near the `level_rej_actor` block; `_RAW_ACTOR_FACTORY_NAMES` — inserted right after
      `"LevelRejectionActor"`; `_EXPECTED_ACTOR_ROUTING` — added
      `"FlowConfluenceActor": _ROUTING_BAR_ONLY`; **`actors_with_bar` list — placed
      `flow_confluence_actor` LAST, appended AFTER `technical_actor`** (verified via a dedicated
      structural test, `test_flow_confluence_actor_is_last_in_build_registry_and_actors_with_bar`,
      that parses the actual list literal and asserts this). Not added to `actors_tick`. Bumped
      stale "26 actors"/"26-actor plan" docstring/comment counts to 27 throughout
      `engine_runner.py` and `actor_planner.py` (cosmetic).
- [x] **T2.4** `[S]` **`build_raw_actors_and_strategy`**: added
      `("FlowConfluenceActor", FlowConfluenceActor(registry=registry))` to the factory tuple
      list, right after `("LevelRejectionActor", ...)`, before `("OISignalsActor", ...)` —
      consistent with `_RAW_ACTOR_FACTORY_NAMES` order (guard test enforces this).

_Satisfies: Requirement "Determinism and Sim-Time Purity" (no wall-clock, pure bar-close read) +
sets up "Cross-Engine Parity" on the Nautilus side._

---

## Group 3 — Legacy engine (parallel with Group 2 once Group 1 is done)

- [x] **T3.1** `[P]` In `backend/indicators/orderflow/module.py`: imported
      `flow_confluence_score` alongside `divergence_confluence`. Added the gated tail block at
      the end of `_update_period_indicators` (after the liquidations block), following design
      section C exactly: `if self._needs_any("flow_confluence_"):` gate, local `_get(k)`
      closure routing `value_area_state_4h`/`vwap_session_position`/`volume_15m_unusual` to
      `self.registry.get("general", k)` and the rest to `self.registry.get("orderflow", k)`,
      publishing 3 global scalars via `self._set(...)` (no `timeframe=` kwarg). GeneralModule→
      OrderFlowModule same-cycle publish ordering already relied upon by the existing
      LevelRejection cross-read precedent (module.py:622-625) — no drift found.

_Satisfies: Requirement "Cross-Engine Parity" (legacy side) + "Published Keys and Types"._

---

## Group 4 — Catalog (CRITICAL generator-source item #2) — parallel with Groups 2/3

- [x] **T4.1** `[P]` Added 3 entries to `backend/llm/semantic_catalog.yaml` under `orderflow:`
      (grouped with the CVD divergence confluence composite entries) — `flow_confluence_long`
      and `flow_confluence_short` (`family: orderflow_event`, `role_hint: context`,
      `data_type: int`) and `flow_confluence_signal` (`family: orderflow_event`,
      `role_hint: filter`, `data_type: str`), each with a clear `semantic_description` and
      `interpretation` documenting the >= 3 "strong confluence" convention (the catalog schema
      has no dedicated `typical_thresholds` field — folded into `semantic_description` text
      instead, matching existing entries' style). Per T0.1's finding, added directly in the
      hand-maintained YAML with an inline note flagging the `_gen_catalog.py` absence. Verified
      loadable via `load_semantic_catalog()` (family/role_hint/data_type checked).

_Satisfies: Requirement "Published Keys and Types" (keys must be discoverable/validatable by
the semantic layer for the reference YAML in T5 to pass validation)._

---

## Group 5 — Disabled reference YAML — depends on T4

- [x] **T5.1** `[S]` Created `backend/signals/strategies/p3_flow_confluence_reference.yaml`:
      `enabled: false`, mirrors the p2c pattern exactly — real trigger
      (`cvd_divergence_bullish_confluence`) in `required_conditions`, `flow_confluence_long`
      (>= 3) and `flow_confluence_signal` (== "LONG") as `optional_conditions` context/filter.
      Ran `semantic_validator` against it: `is_valid=True` (only a pre-existing R05
      "missing context" WARNING, not an ERROR — same class of warning the p2b/p2c precedents
      also emit).

_Satisfies: Requirement "Published Keys and Types" end-to-end usability (keys are consumable in
a real YAML) — demonstration only, not itself a spec requirement scenario._

---

## Group 6 — Tests — depends on Groups 1-4 being code-complete

- [x] **T6.1** `[P]` Unit tests in `backend_nautilus/tests/test_flow_confluence.py` — one test
      per spec scenario: all-None → (0,0,NEUTRAL) no exception; CVD both-agree vs disagree vs
      missing; components 2-4 individually (favor/against/missing/unrecognized); component 5
      confirms long-leaning, confirms short-leaning, no-op on tie (0-0 and non-zero), fallback
      to `volume_15m_unusual` when absorption is `None` (and explicitly does NOT fall back when
      absorption is `False`); signal exactly-3-long→LONG, exactly-3-short→SHORT, below-threshold
      tie→NEUTRAL; never-None invariant via a 200-combination parametrized spot check.
      **Deviation noted**: the spec's literal "both sides == 3" tie scenario is mathematically
      unreachable via real inputs (components 1-4 max 4 points total across both sides, +1 more
      from component 5 → max 5 total, so long+short can never reach 6) — documented explicitly
      in the closest-equivalent test (`test_signal_tie_below_threshold_is_neutral_via_component5_noop`)
      rather than silently glossed over.
- [x] **T6.2** `[P]` Cross-engine parity test `backend_nautilus/tests/test_flow_confluence_parity.py`:
      imports both copies, drives both with a 300-combination synthetic matrix, asserts
      identical output; plus a belt-and-suspenders `inspect.getsource` byte-identity check on
      the function body.
- [x] **T6.3** `[P]` Determinism test `backend_nautilus/tests/test_flow_confluence_determinism.py`:
      repeated calls on a frozen snapshot (both a real-values snapshot and an all-None snapshot)
      assert byte-identical output across 2-3 repeated calls.
- [x] **T6.4** `[S]` Ran `test_engine_runner_actor_order_guard.py` (16 passed, no manual
      assertion edits needed — confirmed data-driven as predicted) and
      `test_actor_planner_parity.py` (8 passed + 1 skipped on `not slow`; the `@pytest.mark.slow`
      nightly-only `test_engine_path_dependency_vs_full_parity` cells fail in this environment
      due to a PRE-EXISTING gap — the real project `data/btcusdt/aggTrades/` directory is empty
      locally, so `scripts/run_backtest_nautilus.py`'s subprocess can't find aggTrades bulk data
      even though the committed single-day fixture resolves fine for in-process tests; verified
      pre-existing via `git stash` + re-run on the clean tree, identical 2 failures).
- [x] **T6.5** `[S]` End-to-end smoke `backend_nautilus/tests/test_flow_confluence_actor_order_smoke.py`:
      (1) a structural test parsing the real `actors_with_bar` list literal and asserting
      `flow_confluence_actor` is the LAST entry, after `technical_actor`; (2) a behavioral test
      building actors via `build_registry_and_actors` + `build_strategy`, replaying 200k real
      ticks from the committed 2026-03-10 aggTrades fixture via `run_replay_loop`, asserting
      `flow_confluence_long`/`_short`/`_signal` are published and non-None afterward; (3) a
      `build_raw_actors_and_strategy` construction test confirming `FlowConfluenceActor` is
      present in that build path's actor set. All 3 pass.
- [x] **T6.6** `[P]` Semantic validator tests in
      `backend_nautilus/tests/test_flow_confluence_reference_yaml.py`: reference YAML exists,
      is disabled, uses flow_confluence_* only as optional context (not required trigger), and
      validates clean (`is_valid=True`) against the real catalog.

_Satisfies: all spec Requirements — full scenario coverage traceability table below._

---

## Group 7 — Docs (parallel, low risk)

- [x] **T7.1** `[P]` Added a Cribado cache rebuild note to
      `docs/NAUTILUS_BACKTESTER_USAGE.md` (§"Rebuild native cache when..."), following the
      exact precedent format of the p1b/p2a/p2b/p2c entries: flags that `flow_confluence_*`
      is a NEW 27th canonical actor (not just an existing actor's code change), so both
      `code_hash` AND `actor_plan_hash` drift — `scripts/build_cache_nautilus.py` must be
      re-run post-merge before trusting Cribado screening results referencing the new keys.
      CLAUDE.md was NOT touched (not requested).

---

## Requirement → Task Traceability

| Spec Requirement | Tasks |
|---|---|
| Published Keys and Types | T1.1, T1.2, T2.1, T3.1, T4.1, T6.1 |
| Component 1 — CVD Direction Agreement | T1.1, T1.2, T6.1 |
| Components 2-4 — Single-Key Directional Reads | T1.1, T1.2, T6.1 |
| Component 5 — Activity Confirms Prevailing Side | T1.1, T1.2, T6.1 |
| Signal Thresholding | T1.1, T1.2, T6.1 |
| Cross-Engine Parity | T1.1, T1.2, T2.1-T2.4, T3.1, T6.2, T6.5 |
| Determinism and Sim-Time Purity | T1.1, T2.1, T6.3 |

---

## Parallelization Summary

(unchanged from planning — see design.md for the full rationale.)

---

## Review Workload Forecast

- Design estimate: ~230-330 changed lines total.
- **Actual**: ~67 lines added to `semantic_catalog.yaml`, plus the two new pure-fn files
  (~100 lines each, byte-identical), the new actor file (~90 lines), ~40 lines of registration
  touch-points across `actor_planner.py`/`engine_runner.py`, the legacy tail block (~17 lines),
  the reference YAML (~70 lines), and ~450 lines of new test code across 5 test files (heavier
  than the design's estimate — reflects the "non-optional" T6.5 end-to-end smoke + the 300/200-
  combination parametrized matrices in T6.1/T6.2, deliberately thorough per the CRITICAL-item
  emphasis in the task brief). Two pre-existing test files needed 2-line count bumps each
  (`test_actor_planner.py`, `test_engine_runner_depth_wireup.py`) — cosmetic, not scope creep.
- **Total single-PR delivery** — no split needed; no `size:exception` required (design's
  400-line single-file/logic budget for the actual implementation files stands; the test-file
  line count is expected/low-controversy per the design's own forecast note).

---

## Result Contract Support Notes (for sdd-apply / reviewers)

- Two CRITICAL items verified honored in the diff (not just intended):
  1. `actors_with_bar` in `build_registry_and_actors` has `flow_confluence_actor` appended
     LAST (after `technical_actor`), not near `level_rej_actor` — verified by both manual
     inspection AND a dedicated structural test
     (`test_flow_confluence_actor_is_last_in_build_registry_and_actors_with_bar`).
  2. The 3 catalog entries were added directly in `semantic_catalog.yaml` (hand-maintained
     source per the confirmed-absent `_gen_catalog.py`), grouped with the related
     `orderflow_event` composite entries, with an inline note recording the T0.1 finding.
- **Observation for reviewers (not a blocking issue)**: `VolumeProfileActor` (publisher of
  `value_area_state_4h`) has NO `on_bar` override — it publishes exclusively via its
  throttled (250ms sim-time) `on_trade_tick` handler. This means the `actors_with_bar`
  list-order argument in the design (which motivated placing `FlowConfluenceActor` last)
  does not strictly apply to `value_area_state_4h`'s freshness in the way the design's
  rationale describes — that key's freshness is governed by tick-throttle timing, not
  bar-dispatch order. The LAST placement was still implemented exactly as instructed (it is
  harmless and correct regardless — worst case a no-op for this one input, best case it
  correctly orders any future producer that DOES rely on `actors_with_bar` bar-close
  ordering), but this discrepancy in the stated rationale is flagged here for the record
  rather than silently "corrected" by deviating from the explicit instruction.
