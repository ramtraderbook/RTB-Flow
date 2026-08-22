# Recovery note — issue #240 residue

**Do not merge this branch into master. Do not delete this worktree.**

A later agent force-removed `C:\Users\Administrator\Desktop\RTB-Flow-v1.0-p0-5-screening`
and the local branch `wip/p0-5-worktree-residue` after P0-5 was archived. The #240
work was uncommitted on that worktree (16–18 tracked modifications, ~60 new files).

This worktree was recreated on `f112373` and the recoverable **new** files were
restored from Codex `apply_patch` `*** Add File` blobs (sessions 2026-08-19..21).
Tracked P0-5 files were left at HEAD so master/P0-5 is not mixed or overwritten.

## Core files restored as initial `*** Add File` (2026-08-19 11:40 UTC)

Later WFO/terminal `*** Update File` hunks were not replayed. These are the
seed versions, not the final residue on disk at deletion time.

- `backend_nautilus/approval/{store,service,bundle,contracts,paper_approval_driver,semantic_reproducer}.py`
- `backend_nautilus/campaign/gates/paper_approval_gate.py`
- `scripts/run_codex_strategy_approval.py`
- `scripts/verify_codex_strategy_to_paper_approval.py`
- `backend_nautilus/tests/test_strategy_approval_{store,service,bridge}.py`
- `backend_nautilus/signals/signal_observations.py`

## Still missing

- the 16 tracked modifications on campaign/yaml/engine files
- later Update-only growth of store/driver/CLI (terminal verdict columns, WFO composition)

## Open #240 tasks (from the residue inventory)

- 37.1 VERIFY
- 37.2 stage/commit/integrate (not this branch)
- 38.1 stage-run single-flight / owner lease
- 38.2 `source_stage_run_id` vs exact COMPLETE row
- 38.3 CLI terminal-resume test

## Source

Codex rollouts under `C:\Users\Administrator\.codex\sessions\2026\08\{19,20,21}\`.
Engram observations #4803 (tasks), #5073 (verify-report), #3826/#5398 (inventory).
