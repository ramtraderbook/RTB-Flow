# Legacy backtester retirement — isolated ODD tasks

Base: `822f91e94aad84b57356ddda169e6b714a3fea42` (`master`); workspace: `C:/Users/Administrator/Desktop/RTB-Flow-legacy-retirement`; branch: `feat/legacy-backtester-retirement`. Source design: `docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md`. This document belongs only to the isolated worktree.

## Scope and authority

Retire only legacy replay execution after separating retained imports and data readers. Preserve all backend market API/WS interfaces and live producers, historical readers, Generator preparation, legacy indicators/SignalEngine, ingestion, research, AI, canonical Nautilus, and frontend. Hermes is an independent external consumer; no investigation or change to it. No live checkout/service mutation, trading, build, push, PR, merge, deployment, or restart. Owner explicitly authorized independent Python environments and frontend node_modules in this worktree, packages from official public sources only, bounded disk/CPU and isolated caches/temp/data/logs. This supersedes only the plan's former installation prohibition; no global or live-environment installation.

## Gates and route

- TDD: `openspec/config.yaml` declares `strict_tdd: true`; preserve observed RED → GREEN → REFACTOR for behavior changes. No SDD initialization.
- Runners: independent `.venv-nautilus/Scripts/python.exe` (Python 3.14.4, `nautilus_trader==1.227.0`, pip check clean) and lockfile `frontend/node_modules` (Vitest CLI 4.1.6) installed in this worktree. Python direct dependencies constrained where possible to read-only observed original versions; wheels only from PyPI, npm official registry with scripts disabled. Existing absolute Nautilus path is historical; no shared environment.
- Disk: initial observed C: free ~17 GB (97% used), after both installations ~16 GB; maintain at least 8 GB free, inspect again before tests. No builds or live listeners.
- Cache: baseline isolated canonical hash `1a8f1ee455456b3e` (70 source inputs: 58 actors, 12 specific, plus config-relevant definitions and schema 1); read-only verification found no missing paths/symlinks. Recompute after changes and compare source bytes; zero hashed production edits permitted without separate owner approval.
- Review: read user-owned switch before source changes, obey actual native policy/consent; never fabricate approval.
- Delivery: owner chose `feature-branch-chain`: ordered local work-unit commits on this isolated branch, no stacked branches. >400 changed lines likely; request an explicit coherent-size exception if slicing cannot keep reviewable units. No remote operations.
- Route: delegated read-only scout mapped >4 files and setup; delegate each multi-file writer and command verification. One writer at a time in this worktree. A worker must not write outside explicit edit surfaces.
- Baseline: `master` HEAD verified at expected SHA; two plan docs copied byte-identically. Live checkout tracked/index clean; live untracked user artifacts untouched. No production source/test edits yet.

## Units (strict dependency order)

| Unit | Outcome and checks | Status | Commit / rollback |
|---|---|---|---|
| LB-01 | Resolve protected contracts, caller inventory, isolated setup, safe tests and policy; hash inventory, baseline SHA and docs byte equality | DONE — isolated runners, cache baseline, branch policy and docs verified; no tests yet | `82263d0069a6c225fc232a0c9a09709a50de2849` (setup docs/tracker), evidence follow-up; revert these docs commits only |
| LB-02 | Characterize retained registry, market API/WS, history, Generator and canonical fixtures on baseline; no behavior edits | IN PROGRESS — inspect fixtures before first test | pending; revert fixtures only |
| LB-03 | Extract unchanged registry bootstrap, decouple eager imports; RED/GREEN parity and import tests | PENDING | pending; revert extraction and tests |
| LB-04 | HTTP 410/CLI exit 2 refusal before side effects; preserve readers/help; RED/GREEN contracts | PENDING | pending; revert refusal and tests |
| LB-05 | Delete only verified execution-only leaves; zero retained callers; retain shared fidelity checks | PENDING | pending; revert deletions/tests |
| LB-06 | Execute isolated retained-contract and canonical fixture matrix; equal cache hash and protected-path audit | PENDING | pending; revert harness only |
| LB-07 | Record actual checks/skips/commits, slice map, protected resources and rollback; handoff only | PENDING | pending; revert documentation only |

## Evidence log

- 2026-09-25 baseline and worktree verified; two untracked docs initially copied with `cmp` equality, then intentionally updated ONLY in isolated worktree to record new owner installation authority (they now correctly differ from live). `git ls-files -s` found no tracked symlinks; isolated worktree initially had no `.env`, `data/`, `logs/`, `.venv-nautilus/` or frontend `node_modules/`; isolated fixture/resource directories and dependencies now exist.
- Read-only scout identified live market interface and retained helper dependency graph; `backend/backtest/__init__.py` eager execution imports and Generator registry bootstrap coupling require extraction before deletion.
- Installation: isolated single Python venv created; PyPI wheel-only dry-run and install (`requirements.txt`, `requirements-nautilus.txt`, observed-version constraint for 8 direct packages), pip check clean. `npm ci --ignore-scripts --no-audit --no-fund` from official registry and lockfile installed 325 packages; Vitest CLI 4.1.6. No global installation/build. C: free ~16 GB. One verifier's `env -i` Node version invocation crashed (exit 134), but parent had already run the worktree Vitest CLI successfully; investigate sanitized Windows Node environment before tests. No tests or native review evidence yet.
- Read-only verifier: SHA baseline confirmed, canonical Nautilus hash `1a8f1ee455456b3e`, 70 files (58+12), effective config 857 bytes/schema 1; concatenated SHA-256 `632b6b2ddd391ce6578b361c311f1b3cbc5221645ed8ad3489764c3848078104`. No protected tracked source change. `cmp` against live docs now differs by design due to isolated authority update, not an unexplained drift.
- Read-only `gentle-ai review mode status`: on, decided by global; review remains user-owned and candidate-scoped. Owner chose `feature-branch-chain` as local delivery layout; no push/PR/merge authority.
- LB-01 structural checks: `git diff --check` and staged diff check passed; scoped local commit `82263d0069a6c225fc232a0c9a09709a50de2849` adds only two approved docs and this tracker (321 added lines). No source/test files, builds, service probes, hash-source changes or live checkout tracked edits. Tooling checks: `pip check` clean and Vitest CLI 4.1.6; full behavior tests intentionally belong to LB-02/06, not reported as passes. Worktree C: still ~16 GB free. LB-02 is now next.

Update after every verified transition; do not mark complete on partial/failed checks. Each completed unit ends in a scoped local Conventional work-unit commit and records its SHA here.
