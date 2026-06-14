# Delta Spec: Fidelity Gates — Dependency Plan Promotion
# Extends: openspec/specs/fidelity/spec.md
# Change: nautilus-dependency-plan-promotion
# Status: DRAFT

## Context

The dependency/reduced actor plan became the Nautilus execution default on 2026-06-01.
`_resolve_actor_plan_metadata()` in `run_backtest_nautilus.py` (~line 845–912) has been
reporting `runtime_plan: "full_canonical"` in `metrics.json` even when the reduced dep-plan
ran — producing misleading audit data. Documentation in
`docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` and `docs/NAUTILUS_COMPLETION_PLAN.md` still
claimed the full plan was canonical. This delta adds requirements for metadata honesty and
documentation correctness.

All requirements below are ADDITIVE to `openspec/specs/fidelity/spec.md`. Nothing in that
base spec is superseded.

---

## Requirements

### Requirement: Audit Metadata Honesty

`_resolve_actor_plan_metadata()` SHALL report the ACTUAL execution plan used in a run, not a
constant. The `actor_plan` block in `metrics.json` SHALL record both:

1. `runtime_plan`: either `"dependency"` (dep-plan ran) or `"full_canonical"` (full 19-actor plan ran).
2. `validation_status`: the `plan.validation_status` value that governed the guard decision (e.g., `"VALIDATED"`, `"WARNING"`, or `"COMPAT_OVERRIDE"`).

Reporting `runtime_plan: "full_canonical"` when the dep-plan executed is prohibited.
Reporting `runtime_plan: "dependency"` when the full plan executed is prohibited.

This requirement applies to ALL execution modes that go through `run_backtest_nautilus.py`
(including `compat_fixed_slippage` and `nautilus_trade_fill`). It is an annotation-only
change; it SHALL NOT alter any executed numeric value, trade outcome, or indicator computation.

#### Scenario: VALIDATED dep-plan run — metadata reports dependency

- GIVEN a strategy with `validation_status == "VALIDATED"` and `planner_mode != COMPAT`
- WHEN the backtest completes and `metrics.json` is written
- THEN `actor_plan.runtime_plan` is `"dependency"` AND `actor_plan.validation_status` is `"VALIDATED"`; the field is NOT `"full_canonical"`

#### Scenario: WARNING full-plan fallback — metadata reports full_canonical

- GIVEN a strategy with `validation_status == "WARNING"` (forced to full plan)
- WHEN the backtest completes and `metrics.json` is written
- THEN `actor_plan.runtime_plan` is `"full_canonical"` AND `actor_plan.validation_status` is `"WARNING"`

#### Scenario: COMPAT mode — metadata reports full_canonical with COMPAT_OVERRIDE

- GIVEN `--planner-mode compat` is active
- WHEN the backtest completes and `metrics.json` is written
- THEN `actor_plan.runtime_plan` is `"full_canonical"` AND `actor_plan.validation_status` is `"COMPAT_OVERRIDE"` (or equivalent sentinel distinguishing forced override from WARNING fallback)

#### Scenario: Metadata change does not alter executed values

- GIVEN the metadata fix is applied to `_resolve_actor_plan_metadata()`
- WHEN the same strategy and data are run before and after the fix
- THEN per-trade tuples, aggregate metrics, and PnL are byte-exact-identical; the determinism gate MUST still pass

---

### Requirement: Determinism and Parity Gates Unaffected

The VALIDATED guard and metadata honesty fix SHALL NOT alter any value produced by the
BacktestEngine execution path. All existing gates from `openspec/specs/fidelity/spec.md`
SHALL continue to pass after this change is applied:

- Wall-clock gate: no wall-clock leak introduced by the guard or metadata logic.
- Determinism gate: same config + data → bit-exact results before and after the change.
- Signal parity gate: dep-plan vs full-plan signal equivalence for covered strategies.
- Trade parity gate: native vs compat trade equivalence for covered strategies.

No new gate is introduced by this change; the BacktestEngine-path parity smoke (defined in
the actor-planner-parity delta spec) exercises existing gate infrastructure.

#### Scenario: Determinism preserved after guard and metadata fix

- GIVEN the VALIDATED guard and metadata fix are applied
- WHEN the determinism gate runs three sequential identical backtests on a VALIDATED strategy
- THEN all three runs produce bit-exact-identical trade lists, PnL, and aggregate metrics

#### Scenario: Wall-clock gate still passes

- GIVEN the guard branch at `run_backtest_nautilus.py:~1314` and `_resolve_actor_plan_metadata()` after the fix
- WHEN the wall-clock gate monkeypatches `time.time` and `datetime.now` to raise
- THEN neither the guard logic nor the metadata function raises; both resolve without wall-clock references

---

### Requirement: Documentation Correctness

After this change, the following documentation files SHALL accurately reflect the dep-plan
as the execution default for VALIDATED strategies and the full-plan as the fallback for
WARNING strategies or COMPAT mode:

- `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
- `docs/FIDELITY_GATES_STATUS.md`
- `docs/NAUTILUS_COMPLETION_PLAN.md` (if it contains a "default plan" claim)

No document may claim "full 19-actor plan is the canonical default" after this change lands.
Documentation changes are non-executing; they are independently revertible from code changes.

#### Scenario: Roadmap correctly states dep-plan default for VALIDATED

- GIVEN `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` is read after this change
- WHEN the "default actor plan" section is inspected
- THEN it states: dep-plan is the default for `plan.validation_status == "VALIDATED"` strategies; full plan is the fallback for WARNING strategies and COMPAT mode; the document does NOT state "full plan is the canonical default"

#### Scenario: FIDELITY_GATES_STATUS reflects nightly parity matrix status

- GIVEN `docs/FIDELITY_GATES_STATUS.md` is read after this change
- WHEN the planner-parity section is inspected
- THEN it states: nightly matrix covers 4 strategies × 1 day (2026-03-10); all cells passed; coverage is honest about its scope (not over-claimed as multi-day or exhaustive)

---

### Requirement: Non-Goals (Explicit Exclusion)

The following are explicitly NOT requirements of this change and SHALL NOT be tested or
asserted as part of it:

1. Multi-day or multi-strategy parity beyond the proven 4 × 1 matrix.
2. Porting of `liq_*`, depth-L2, or other WARNING-class actors to the dep-plan.
3. Compute performance optimization (speed improvement is a side effect, not a goal).
4. Any change to executed numeric values for VALIDATED strategies.
5. Modification of `result_class` semantics (VALIDATED / SCREENING / EXPERIMENTAL / BLOCKED)
   — those remain governed by `openspec/specs/fidelity/spec.md` Requirement:
   "result_class Classification Based on All Four Gates".

#### Scenario: liq_* strategy runs full plan — no attempt to port actors

- GIVEN a strategy whose `plan.validation_status` is `"WARNING"` because it references `liq_*` indicators
- WHEN this change is applied and the strategy is backtested
- THEN the strategy runs with the full 19-actor plan; no `liq_*` actor is added to or ported into the dep-plan; no error is raised for the WARNING fallback
