# Archive Report: Gate 6C — shared robustness-receipt gate + Generator wiring

**Change**: `2026-07-17-robustness-gate-6c-generator-wiring`
**Archived**: 2026-08-06
**Status**: Closed — implemented, verified, archived

## Summary

The Gate 6C receipt discovery/validation/verdict logic was extracted out of
`scripts/run_live_nautilus.py` into a shared, stdlib-only module
(`backend_nautilus/live/robustness_gate.py`), and then wired server-side into the
Generator's production-save path as belt-and-braces.

## Verification (run 2026-08-06)

| Claim in `design.md` | Verified against |
|---|---|
| Shared module exists as a sibling of `execution_gate.py` | `backend_nautilus/live/robustness_gate.py` present |
| Launcher keeps a thin wrapper, same name/signature | `scripts/run_live_nautilus.py:97-102` imports `check_robustness_receipt` from the shared module |
| Generator wired server-side | `backend/api/generator_routes.py:1673-1699` imports and calls `check_robustness_receipt` |
| Behavior covered by tests | `test_robustness_gate_module.py` + `test_robustness_receipt_gate.py` — **76 passed** |

## Specs

**None promoted — none were declared.** Unlike other changes in this repo, this
design document contains only a decision table and an approach; it never declared
named requirements against a capability. So there is no spec contract left
un-promoted by this archive. Recording that explicitly, because "no specs in the
archive" can otherwise read as an omission rather than as the change's actual
shape.

## Honest caveat carried forward

The two lanes wired here enforce **different policies**, and that asymmetry is
deliberate — do not read this archive as "the Generator now mirrors the launcher":

- **Launcher** (`_check_robustness_receipt`, paper/testnet-exec): hard-gate,
  fail-closed.
- **Generator** (`POST /strategies/{id}/save`): strict-on-evidence /
  defer-on-absence. It blocks only a FRESH, known-bad receipt (422); absence,
  staleness or hash-mismatch pass through marked `"robustness": "unvalidated"`.

`docs/STRATEGY_PROMOTION_WORKFLOW.md` remains the source of truth for the
Generator-side policy.
