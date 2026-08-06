# Archive Report: Setup Probability Engine

**Change**: `2026-08-06-setup-probability-engine`
**Archived**: 2026-08-06
**Status**: Closed — implemented, merged, gate-verified, and archived

## Summary

The Setup Probability Engine is a **read-only research layer**. It mines
historical BTCUSDT structure into versioned, deterministic Probability Books
(P̂ + N + Wilson CI per conditional auction-market scenario) and classifies the
current session context for the operator to read. It never feeds the Signal
Engine, the bots, or any execution path — that isolation is the change's
defining constraint, and it is enforced by a static import-graph gate (7.4),
not just by convention.

## Specs Promoted to Main

| Domain | Spec | Status |
|--------|------|--------|
| `setup-probability-engine` | Book schema, studies A–F, Wilson CI, live classification, isolation | Created → `openspec/specs/setup-probability-engine/spec.md` |

## Task Completion

**67 of 67 tasks completed.** Phases 1–6 were implemented and merged earlier;
this archive closes the Phase 7 full gate, which had remained unchecked in
`tasks.md` even though the change was already on `master`.

## Phase 7 gate evidence (run 2026-08-06)

| Gate | Command | Result |
|---|---|---|
| 7.1 | `pytest backend/tests/test_probability_*.py backend/tests/test_research_routes*.py` | **252 passed** |
| 7.2 | Nautilus venv: `test_volume_profile.py` + `test_probability_features_volume_profile.py` | **10 passed** |
| 7.3 | `npm test` + `tsc --noEmit` | **98 files / 976 tests passed**, typecheck clean |
| 7.4 | Static scan for `signals/` imports from `backend/probability/` + `research_routes.py` | **no matches** — isolation holds |
| 7.5 | Merge to `master` | Already merged (`a76414b`, `90e8af3`, `9752f27`) |

Run from an isolated worktree on `origin/master`. That worktree has no `.env`
(gitignored) and `backend/config.py::Settings` requires the Binance keys at
import time, so backend rows ran with **dummy placeholder credentials** — these
tests touch no network, and no real secret was copied into the worktree.

## Honest caveats

- **`npm run lint` is red on `master`** — 80 problems / 55 errors
  (`react-hooks/set-state-in-effect`, `react-refresh/only-export-components`,
  and similar). This is **pre-existing and unrelated** to this change; lint was
  never part of the Phase 7 gate. It is recorded here so the archive does not
  imply a clean frontend lint that does not exist. Cleaning it is its own slice.
- **Scope**: this engine is research-only. Nothing here licenses using a
  Probability Book to rank, gate, or promote a trading strategy.
