# Delta for nautilus-cache-docs-playbook

## MODIFIED Requirements

### Requirement: Roadmap and Completion Status Accuracy

Nautilus roadmap and completion documentation MUST reflect that strict Nautilus-native cache contract, explicit API/UI cache-mode clarity, and Auto-mode mass batch dispatch (Generator integration with `nautilus_batch_worker`) are complete. Remaining migration blockers MUST stay visible. `docs/NAUTILUS_COMPLETION_PLAN.md` MUST NOT state "Mass batch PENDING" for the Auto-mode Generator path, because that dispatch is DONE. It MUST distinguish the current B3 PR1 scope (pre-flight cache check + doc fix) from deferred work (UI cache build panel, fresh-replay promotion, parallel batch eval).
(Previously: completion plan listed "Mass batch PENDING" without distinguishing Auto-mode mass batch as already shipped from UI cache build and promotion workflows still deferred)

#### Scenario: Completion plan reflects mass batch as DONE

- GIVEN `docs/NAUTILUS_COMPLETION_PLAN.md` is updated
- WHEN mass batch or Generator integration status is inspected
- THEN it MUST show Auto-mode mass batch dispatch via `nautilus_batch_worker` as DONE
- AND it MUST NOT contain "Mass batch PENDING" for that dispatch path
- AND it MUST cross-link to `docs/NAUTILUS_BACKTESTER_USAGE.md` for the SCREENING contract

#### Scenario: Deferred work is clearly separated from current scope

- GIVEN the completion plan is reviewed
- WHEN deferred items are inspected
- THEN UI cache build (PR2), fresh-replay promotion (PR3), and parallel batch eval (PR4) MUST be listed as deferred follow-up work
- AND they MUST NOT be conflated with the current B3 PR1 scope

#### Scenario: Completion plan shows strict Nautilus-native cache contract as complete

- GIVEN `docs/NAUTILUS_COMPLETION_PLAN.md` is updated
- WHEN cache status is inspected
- THEN it MUST show strict Nautilus-native cache contract as completed work
- AND it MUST keep unresolved blockers visible (same-path paper/live, planner parity, L2/depth, stable benchmark targets)