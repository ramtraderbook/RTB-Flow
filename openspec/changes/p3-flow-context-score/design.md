# Design: p3-flow-context-score (Composite Flow Confluence Score)

## Technical Approach

Read-only composite that aggregates already-published GENERAL+ORDERFLOW registry keys
into `flow_confluence_long`/`_short` (int 0-5, never None) + `flow_confluence_signal`
("LONG"|"SHORT"|"NEUTRAL"). The core is a **pure function** `flow_confluence_score(get)`
duplicated byte-identical in both engines — exactly like p2b's `divergence_confluence()`,
which is NOT in a shared package but copied into `backend/indicators/orderflow/cvd.py:17`
AND `backend_nautilus/indicators/orderflow/cvd.py:20` (parity test imports the Nautilus
copy). Nautilus wraps it in a stateless actor; legacy calls it at the tail of
`OrderFlowModule._update_period_indicators`. No raw trades, no state, no wall-clock →
sim-time deterministic by construction.

## A. Pure scoring function

New module `flow_confluence.py`, duplicated byte-identical in **both**
`backend/indicators/orderflow/` and `backend_nautilus/indicators/orderflow/`. Signature
takes a single-arg getter so both a `RegistryAdapter.get(key)` (Nautilus, flat) and a
`lambda k: registry.get("orderflow"/"general", k)` bound reader (legacy) can drive it:

```
FLOW_CONFLUENCE_THRESHOLD = 3
FLOW_CONFLUENCE_WEIGHT = 1   # uniform; documented tunable constant

def flow_confluence_score(get) -> tuple[int, int, str]:
    long = short = 0
    # 1. cvd_direction: BOTH 1h AND 4h must agree
    c1h, c4h = get("cvd_direction_1h"), get("cvd_direction_4h")
    if c1h == "RISING"  and c4h == "RISING":  long += 1
    if c1h == "FALLING" and c4h == "FALLING": short += 1
    # 2. delta_dominance_15m
    d = get("delta_dominance_15m")
    if d == "BUYERS":  long += 1
    elif d == "SELLERS": short += 1
    # 3. value_area_state_4h
    va = get("value_area_state_4h")
    if va == "ABOVE_VA":  long += 1
    elif va == "BELOW_VA": short += 1
    # 4. vwap_session_position (global, no TF suffix)
    vp = get("vwap_session_position")
    if vp == "ABOVE":  long += 1
    elif vp == "BELOW": short += 1
    # 5. absorption_active_15m (fallback volume_15m_unusual) — CONFIRM prevailing side
    confirm = get("absorption_active_15m")
    if confirm is None:
        confirm = get("volume_15m_unusual")
    if confirm:                       # truthy bool; None/missing → no confirm
        if long > short:  long += 1
        elif short > long: short += 1
        # tie (incl. 0-0) → add nothing
    # signal
    if long >= FLOW_CONFLUENCE_THRESHOLD and long > short:   sig = "LONG"
    elif short >= FLOW_CONFLUENCE_THRESHOLD and short > long: sig = "SHORT"
    else: sig = "NEUTRAL"
    return long, short, sig   # ints ALWAYS 0-5, never None
```

**None/missing input = 0 points** falls out naturally: any non-matching or missing value
(`get` returns `None`) fails every `==` comparison. Counts are pure `int`, never `None`
(unlike p2b's tri-state) — a "0 because nothing warmed up" is the correct value and avoids
special-casing every downstream sum.

## Exact input key values (verified, BOTH engines)

| Key (TF) | Producer | Values (never/None) |
|---|---|---|
| `cvd_direction_1h`/`_4h` | CVDActor / CVDCalculator `get_direction` (nautilus cvd.py:290, legacy cvd.py:287) | `"RISING"`\|`"FALLING"`\|`"FLAT"` |
| `delta_dominance_15m` | DeltaActor (nautilus delta.py:204, legacy delta.py:182) | `"BUYERS"`\|`"SELLERS"`\|`"NEUTRAL"` |
| `value_area_state_4h` | VolumeProfileActor `_value_area_state` (nautilus volume_profile.py:1045) | `"ABOVE_VA"`\|`"BELOW_VA"`\|`"INSIDE_VA"`\|`None` (warmup) |
| `vwap_session_position` (global) | VWAPActor (nautilus vwap.py:341, legacy general/module.py:690) | `"ABOVE"`\|`"BELOW"`\|`None` |
| `absorption_active_15m` | AbsorptionActor (nautilus absorption.py:274) | `bool` (`any_active`); missing during warmup |
| `volume_15m_unusual` | VolumeAnalyzer (nautilus volume_analyzer.py:278) | `bool`\|`None` (warmup) |

## B. Nautilus actor

New `backend_nautilus/indicators/orderflow/flow_confluence_actor.py`, modeled on
`LevelRejectionActor` cross-read recipe but simpler (stateless, bar-only):
- Extends `BaseAccumulatorActor`; `on_start` → `_setup_bar_types` + `_subscribe_all` +
  `_seed_all` (mark all TFs warmed, no history needed).
- **Consumes NO raw trades** → NO `on_trade_tick` handler → routing `_ROUTING_BAR_ONLY`.
- `on_bar(bar)`: read the 6 input keys off the flat registry via `self._registry.get(k)`,
  call `flow_confluence_score(self._registry.get)`, publish 3 flat scalars via
  `self._registry.set("flow_confluence_long"/"_short"/"_signal", val)`. No `_{tf}` aliases
  (global scalars, like p2b's confluence). Fires on every bar close (any TF); idempotent.

### Registration — every file:line

| File | Insert | Position |
|---|---|---|
| `actor_planner.py:61` FULL_ACTOR_ORDER | `"FlowConfluenceActor"` after `"LevelRejectionActor"` (before `"OISignalsActor"` line 62) | pos 24 |
| `actor_planner.py` `_needs_any` gate | add `_needs_any("flow_confluence_")` so it is optional (NOT always-on) | — |
| `engine_runner.py:89` `_RAW_ACTOR_FACTORY_NAMES` | `"FlowConfluenceActor"` after `"LevelRejectionActor"` | must stay == FULL_ACTOR_ORDER |
| `engine_runner.py:171` `_EXPECTED_ACTOR_ROUTING` | `"FlowConfluenceActor": _ROUTING_BAR_ONLY` after LevelRejectionActor line | bar-only |
| `engine_runner.py` build_registry_and_actors (~886 import, construct after level_rej ~1125) | import + `reg(FlowConfluenceActor(...))`; add to `actors_with_bar` **LAST** (after `technical_actor` ~1183); NOT in `actors_tick` | see ordering decision |
| `engine_runner.py` build_raw_actors_and_strategy (~1388 import, factory list after :1456) | `("FlowConfluenceActor", FlowConfluenceActor(registry=registry, ...))` after LevelRejectionActor, before OISignalsActor :1457 | keeps factory order == FULL_ACTOR_ORDER |

### Decision: runtime placement in `actors_with_bar` = LAST, not "after level_rej"

**Choice**: In `build_registry_and_actors` place `flow_confluence_actor` **last** in
`actors_with_bar` (after `technical_actor`), even though its FULL_ACTOR_ORDER *name*-slot is
right after LevelRejectionActor.
**Alternatives considered**: mirror the name-slot literally (insert at list index ~17,
right after `level_rej_actor`).
**Rationale**: `actors_with_bar` **runtime order ≠ FULL_ACTOR_ORDER** in this build path —
`vol_profile_actor` (publisher of `value_area_state_4h`) is deliberately placed near the END
(engine_runner.py:1180), AFTER level_rej. Inserting right after level_rej would read a
one-cycle-stale `value_area_state_4h`. Placing last guarantees all 5 producers published in
THIS cycle. `technical_actor` produces none of the inputs, so order vs it is irrelevant. The
raw build path is already safe (it dispatches in FULL_ACTOR_ORDER, where VolumeProfileActor
pos 6 precedes the new actor pos 24). This asymmetry mirrors the existing vol_profile one and
is guard-safe (`_assert_canonical_actor_set` checks the name SET; `_assert_actor_routing`
checks bar-only membership — neither checks list order).

## C. Legacy

Tail of `OrderFlowModule._update_period_indicators` (mirrors p2b at module.py:661-676 and the
LevelRejection cross-read at module.py:622-625). After the existing blocks, gated:

```
if self._needs_any("flow_confluence_"):
    def _get(k):
        # general-module keys vs own orderflow keys
        if k in ("value_area_state_4h", "vwap_session_position", "volume_15m_unusual"):
            return self.registry.get("general", k)
        return self.registry.get("orderflow", k)
    long, short, sig = flow_confluence_score(_get)
    self._set("flow_confluence_long", long)      # global scalars, no timeframe=
    self._set("flow_confluence_short", short)
    self._set("flow_confluence_signal", sig)
```

General module publishes before OrderFlow's period indicators (same guarantee LevelRejection
relies on), so cross-reads are fresh. Import `flow_confluence_score` at module.py:16 alongside
`divergence_confluence`.

## D. Input key names/TFs — see verified table above. LOCKED per-TF: cvd 1h+4h both-agree; delta 15m; value_area 4h; vwap global; absorption/volume 15m.

## E. Family validity

`orderflow_event` confirmed in `VALID_FAMILIES` (`backend/signals/semantic_validator.py:49-52`).
3 catalog entries in `backend/llm/semantic_catalog.yaml` under `orderflow:`, `family:
orderflow_event`, `role_hint: context` (the two int counts) / `filter` (the signal string),
`data_type: int`/`str`. **GOTCHA**: catalog header (line 15) says blocks are auto-generated by
`_gen_catalog.py` — entries must be added at the generator source (or a hand-maintained block),
not by editing an expanded block. Flag in tasks.

## F. Config

`FLOW_CONFLUENCE_THRESHOLD = 3` and `FLOW_CONFLUENCE_WEIGHT = 1` as documented module-level
constants in `flow_confluence.py` (both engines, byte-identical). Uniform weight today; the
explicit per-component structure lets weights become non-uniform later without an API break.

## Data Flow

    VWAP/VolumeProfile/CVD/Delta/Absorption/Volume actors ──(publish inputs)──▶ flat Registry
                                                                                     │  read (snapshot)
    on_bar(any TF) / legacy period-close tail ──▶ flow_confluence_score(get) ────────┘
                                                        │
                                    registry.set(flow_confluence_long/_short/_signal)

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/indicators/orderflow/flow_confluence.py` | Create | pure fn + constants (byte-identical copy) |
| `backend/indicators/orderflow/flow_confluence.py` | Create | pure fn + constants (byte-identical copy) |
| `backend_nautilus/indicators/orderflow/flow_confluence_actor.py` | Create | stateless bar-only actor, publishes 3 keys |
| `backend_nautilus/backtest/actor_planner.py` | Modify | FULL_ACTOR_ORDER + `_needs_any` gate |
| `backend_nautilus/backtest/engine_runner.py` | Modify | 2 build paths + `_RAW_ACTOR_FACTORY_NAMES` + `_EXPECTED_ACTOR_ROUTING` |
| `backend/indicators/orderflow/module.py` | Modify | import + tail call in `_update_period_indicators` |
| `backend/llm/semantic_catalog.yaml` (+`_gen_catalog.py`) | Modify | 3 entries, orderflow_event / context+filter |
| `backend/signals/strategies/p3_flow_confluence_reference.yaml` | Create | disabled reference (real trigger required) |
| `backend_nautilus/tests/test_flow_confluence_parity.py` | Create | parity + unit + determinism |

## Testing Strategy

| Layer | What | Approach |
|---|---|---|
| Unit (pure fn) | each component; cvd both-agree vs disagree→0; comp5 confirm long/short/tie→none; all-None→(0,0,NEUTRAL); exactly long=3→LONG; both≥3→NEUTRAL; never-None invariant | drive `flow_confluence_score` with dict-backed `get` stub |
| Parity | 3 new keys identical across both engines on same synthetic registry state | `test_flow_confluence_parity.py` importing both copies |
| Guard | new actor in FULL_ACTOR_ORDER + routing map | **data-driven — no assertion edit needed** (see below); real coverage via `test_actor_planner_parity.py` real build path |
| Determinism | same registry snapshot → identical output; no wall-clock | assert repeated calls byte-equal |
| YAML | disabled reference validates clean (R06: context/filter optional, a real trigger required) | run semantic_validator |

### Correction to the task assumption (guard test)

`test_engine_runner_actor_order_guard.py` is **data-driven** — every assertion derives from
`FULL_ACTOR_ORDER` + `_EXPECTED_ACTOR_ROUTING` at import time. Once the new actor is added to
those two structures, the completeness tests (`test_expected_routing_map_covers_full_actor_order`,
`test_actor_factory_names_equal_full_actor_order`) automatically expect it. **No hardcoded
assertion needs editing.** Only the stale docstring counts ("25 entries", "26th actor") are
cosmetic and should be bumped. The real end-to-end routing coverage is `test_actor_planner_parity.py`.

## Migration / Rollout

Additive-only, no schema migration. **Cribado cache rebuild**: touching indicator files bumps
`code_hash`; run `scripts/build_cache_nautilus.py` post-merge before trusting screening —
documented non-blocking follow-up (belongs in verify plan). Legacy↔Nautilus keys shipped in
the SAME PR (parity test enforces). Conventional commits, no Co-Authored-By.

## Size / budget

Est ~230-330 changed lines. The actor-registration boilerplate (6 touch points across
planner + 2 build paths) is the bulk; still comfortably under the 400-line budget as a single
self-contained slice. If catalog `_gen_catalog.py` regeneration produces large diff noise,
isolate the regeneration in its own commit.

## Open Questions

- [ ] Catalog entries: confirm whether `_gen_catalog.py` supports adding derived/composite
      keys or if a hand-maintained appendix block is the accepted path (tasks to resolve).
- [ ] absorption/volume comp5 mapping LOCKED to "confirm prevailing side, nothing on tie" —
      resolved here; no further product input needed.
