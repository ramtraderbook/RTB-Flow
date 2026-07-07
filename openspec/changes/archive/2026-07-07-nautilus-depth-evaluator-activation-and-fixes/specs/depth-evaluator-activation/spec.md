# Depth Evaluator Activation Specification (PR1)

## Purpose

Define what MUST be true so a strategy YAML with a `module: depth` condition can be evaluated
through the canonical Nautilus evaluator without aborting, while non-depth runs remain
byte-identical. This delta spec scopes ONLY PR1 (finding A1 + coverage C4 + fail-closed guard B5).
The depth actors already exist, are planned by the `ActorPlanner`, and are fed into the pipeline;
the defect is that `RegistryBridge` is always constructed with `mode="precise"`
(`ACTIVE_MODULES["precise"]` excludes `depth`), so `TriggerEvaluator` raises
`BacktestInvalidStrategyError` for any depth condition. This spec makes depth activation a function
of the `ActorPlan`, not a hardcoded mode.

## ADDED Requirements

### Requirement: Depth-Aware Bridge Activation By Plan

The system MUST activate the `depth` module in `RegistryBridge` when — and only when — the active
`ActorPlan` carries SCREENING depth actors (`plan.actor_trust_tiers` is non-empty). When the plan
carries no depth actors, the bridge MUST behave exactly as `mode="precise"`
(`{general, orderflow, technical}`) and produce byte-identical output to current master. The
depth-active signal MUST be threaded from the plan into every production bridge-construction site
(`engine_runner.py` and `yaml_signal_strategy.py`), not inferred inside the bridge from global
state.

#### Scenario: Depth condition evaluates through YAMLSignalStrategy without aborting

- GIVEN a strategy YAML with a `module: depth` condition (e.g. a DOM imbalance / walls key)
- AND an `ActorPlan` whose `actor_trust_tiers` contains a SCREENING depth actor
- WHEN the strategy is evaluated end-to-end via `YAMLSignalStrategy.evaluate_strategy()` through
  the real `RegistryBridge`
- THEN evaluation does NOT raise `BacktestInvalidStrategyError`
- AND `bridge.get_module("depth")` returns a non-None active module
- AND the depth condition can read its registry value and evaluate to a concrete boolean

#### Scenario: Non-depth run stays byte-identical

- GIVEN a strategy YAML that references only general/orderflow/technical conditions
- AND an `ActorPlan` whose `actor_trust_tiers` is empty (no depth actors planned)
- WHEN the strategy is evaluated through the bridge
- THEN the bridge's active module set is exactly `{general, orderflow, technical}`
- AND `bridge.get_module("depth")` returns None (unchanged from master)
- AND the run's published values and determinism are byte-identical to current master

#### Scenario: Depth-active signal comes from the plan, not global mode

- GIVEN a production bridge-construction site (`engine_runner.py:861` and peers)
- WHEN the bridge is constructed
- THEN the depth-active flag passed to the bridge is derived from
  `bool(plan.actor_trust_tiers)` of the active `ActorPlan`
- AND no bridge-construction site hardcodes depth activation independent of the plan

### Requirement: Fail-Closed Cache Guard For Depth Plans

The system MUST BLOCK, with a clear actionable error, any run that combines
`--use-nautilus-cache` with a plan that contains SCREENING depth actors, until a depth-aware
cache exists — because `build_cache_nautilus.py` forces a non-depth `full_actor_plan()`, so a
Cribado cache contains no depth keys. This is a fail-closed guard ONLY — it MUST NOT build or
attempt to build a depth cache.

#### Scenario: Cache run with a depth strategy is rejected

- GIVEN a strategy whose `ActorPlan.actor_trust_tiers` contains a SCREENING depth actor
- WHEN a backtest is launched with `--use-nautilus-cache`
- THEN the run aborts before evaluation with a clear error stating the Cribado cache has no depth
  coverage and that depth strategies must run a fresh Replay Nautilus
- AND no partial/misleading results (silent None depth keys) are produced

#### Scenario: Cache run with a non-depth strategy is unaffected

- GIVEN a strategy whose `ActorPlan.actor_trust_tiers` is empty
- WHEN a backtest is launched with `--use-nautilus-cache`
- THEN the run proceeds normally (no new guard triggers)

### Requirement: E2E Coverage With Teeth (C4)

The change MUST add an end-to-end test that registers a `YAMLSignalStrategy` with a `module: depth`
condition and drives it through `evaluate_strategy()` via the real bridge. This test MUST fail on
current master (proving the runtime-dead defect) and pass after activation.

#### Scenario: E2E depth-condition test fails pre-fix and passes post-fix

- GIVEN the C4 E2E test running a `module: depth` condition through `evaluate_strategy()`
- WHEN it is executed against current master
- THEN it fails (raises `BacktestInvalidStrategyError`)
- AND WHEN executed after the depth-aware activation
- THEN it passes without raising and the depth condition evaluates
