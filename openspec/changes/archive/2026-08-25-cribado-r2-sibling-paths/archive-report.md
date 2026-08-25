# Archive Report: Cribado R2 Sibling-Path Hardening

## Status

**Intentional partial archive â€” explicitly authorized with warnings on 2026-08-25.**

This archive resolves the documentation-reconciliation work tracked by
[issue #242](https://github.com/ramtraderbook/RTB-Flow-v1.0/issues/242). It does not
claim that the original OpenSpec change was complete on the filesystem.

## Partial-Archive Disclosure

Before archival, `openspec/changes/cribado-r2-sibling-paths/` contained only
`tasks.md`. The expected filesystem artifacts `proposal.md`, `design.md`, delta
`specs/`, `apply-progress.md`, `verify-report.md`, and `state.yaml` were absent. They
were not reconstructed or represented as original files.

Native structured status therefore reported archive blockers for missing artifacts and
for the historical nonstandard task syntax (`**Status**: [x] DONE` rather than Markdown
task-list items). The same status reported no `reviewGate`, and edit authority was scoped
to this repository-local worktree. The owner explicitly authorized a transparent partial
archive despite those historical-shape blockers.

The sole original file was moved mechanically and byte-identically:

- `tasks.md` SHA-256: `DB20047BCE11049FB8FF468248D2B7AFFB069087CD1CF779A8849D6414D2E10E`
- mechanical recursive comparison: `diff -r` exited 0 with empty stdout
- recorded completion markers: 15/15 work units have `**Status**: [x] DONE`

## Recovered Evidence, Not Reconstructed Files

The missing planning and delivery history remains available as active Engram
observations. These references establish traceability without pretending that generated
filesystem originals still exist:

| Phase or evidence | Engram observation |
|---|---:|
| R2 proposal | `#2621` |
| R2 delta spec | `#2622` |
| R2 design | `#2623` |
| R2 tasks | `#2624` |
| R2 apply progress | `#2625` |
| R2 Judgment Day / pre-merge verification | `#2627` |
| R2 merge and push evidence | `#2628` |
| R3 delta spec | `#2634` |
| R3 Judgment Day / pre-merge verification | `#2642` |
| R3 merge and push evidence | `#2643` |

## Merge and Verification Evidence

- R2 implementation merge `7900962` is an ancestor of archive base `5c5ec2d`.
- R3 follow-up merge `bdc965d` is an ancestor of archive base `5c5ec2d`.
- R2 evidence `#2627` records Judgment Day approval and identical full-suite branch/base
  results: 102 failures on each side, all classified as pre-existing, for zero net
  regressions. The production-geometry check was skipped where required data was absent.
- R3 evidence `#2642` records Judgment Day approval and the same branch/base failure
  count, again with zero net regressions.
- No runtime test suite was rerun for this passive documentation/archive work unit.

## Canonical Specification Synchronization

Delta requirements were applied chronologically, R2 before R3, while preserving the
requirements already present in the canonical specifications:

| Canonical spec | R2 synchronization | R3 synchronization |
|---|---|---|
| `cache-resilience` | two modified and two added requirements | one R2 requirement further modified and one added requirement |
| `cache-key-integrity` | six added requirements | two added requirements |
| `reporting-honesty` | one modified and three added requirements | three added requirements |
| `fidelity` | none | one added requirement |

The synchronized contracts were checked against the implementation and test symbols in
the two merged commits. No new requirement was inferred from the current code.

## Scope Boundaries

- No production code was changed.
- No branch was merged or cherry-picked; stale branch commits `e5b96fc` and `f239bf3`
  were not applied.
- No push, pull request, issue closure, remote-branch deletion, or RDD mode change was
  performed.
- Historical evidence manually extracted from `f239bf3` is labeled as historical in
  `docs/NAUTILUS_STATUS.md` and does not assert current reproducibility.

## Rollback Boundary

Before commit, rollback is limited to this worktree: reverse the mechanical move of
`tasks.md`, remove this additive report, and restore the four canonical specs and three
documentation files from `HEAD`. No code, cache data, remote state, or external issue
state is part of the rollback boundary.
