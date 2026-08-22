# Recovery note — issue #240 residue

**Do not merge this branch into master. Do not delete this worktree.**

A later agent force-removed `C:\Users\Administrator\Desktop\RTB-Flow-v1.0-p0-5-screening`
and the local branch `wip/p0-5-worktree-residue` after P0-5 was archived. The #240
work was uncommitted on that worktree (16–18 tracked modifications, ~60 new files).

This worktree was recreated on `f112373` and the recoverable **new** files were
restored from Codex `apply_patch` `*** Add File` blobs (sessions 2026-08-19..21).
Tracked P0-5 files were left at HEAD so master/P0-5 is not mixed or overwritten.

## Still missing (were only incremental `*** Update File` hunks; reconstruction was corrupt)

- `backend_nautilus/approval/store.py`
- `backend_nautilus/approval/service.py`
- `backend_nautilus/approval/bundle.py`
- `backend_nautilus/approval/contracts.py`
- `backend_nautilus/approval/paper_approval_driver.py`
- `backend_nautilus/approval/semantic_reproducer.py`
- `backend_nautilus/campaign/gates/paper_approval_gate.py`
- `scripts/run_codex_strategy_approval.py`
- `scripts/verify_codex_strategy_to_paper_approval.py`
- `backend_nautilus/tests/test_strategy_approval_{store,service,bridge}.py`
- the 16 tracked modifications on campaign/yaml/engine files

## Open #240 tasks (from the residue inventory)

- 37.1 VERIFY
- 37.2 stage/commit/integrate (not this branch)
- 38.1 stage-run single-flight / owner lease
- 38.2 `source_stage_run_id` vs exact COMPLETE row
- 38.3 CLI terminal-resume test

## Source

Codex rollouts under `C:\Users\Administrator\.codex\sessions\2026\08\{19,20,21}\`.
Engram observations #4803 (tasks), #5073 (verify-report), #3826/#5398 (inventory).
