# DOM REST freshness

## Objective
Make GET /api/dom independent of dashboard clients without changing Binance ingestion, indicator calculations, recorders, supervisor or trading behavior.

## Isolation and authority
- Feature branch: fix/dom-rest-freshness; base master 3fee18f.
- Implementation worktree: C:/Users/Administrator/Desktop/RTB-Flow-dom-rest-freshness.
- User authorized local implementation, then commit/push/merge/synchronization and removal of this feature worktree/branch.
- User stopped supervisor; pre-delivery process inspection found no backend/supervisor processes.
- Do not start supervisor, build/install, read production data/cache, or change hashed cache surfaces.
- Preserve unrelated feat/public-mark-source-identity commits and untracked user artifacts in production checkout. Do not publish that unrelated feature.
- RDD off (clone-local); no native review started. ASSESS failed on undeclared untracked scope, so independent high-risk verification was used.

## Tasks
- [x] T1: Deliver isolated REST fix, synthetic tests and documentation.
  - Writer observed RED on dashboard-free stale snapshot; then GREEN.
  - Detached event-loop capture, pure off-loop grouping, processor-local 500ms cache and cancellation-safe single-flight.
  - Keep original Binance timestamp and grouped payload; invalid/missing/stale/future/unusable input returns HTTP 503.
  - Independent literal payload oracle, in-process HTTP JSON, invalidation/replacement, cancellation, slow-worker expiry/TTL and instance isolation covered.
  - Work-unit commit: 855fb00 (fix(api): refresh REST DOM independently of dashboard clients).
- [x] T2: Publish/integrate only this correction, synchronize without losing existing changes, and remove feature worktree/branch.
  - Final pre-publish focused check: 79 passed in 4.76s; git diff --check clean.
  - Evidence commit 3008573; feature pushed, master fast-forwarded and pushed to 3008573.
  - Production branch retained its unrelated feature commits via merge ab65026; no conflicts.
  - Post-integration independent verification: 79 DOM/snapshot tests plus 127 synthetic mark-source tests passed (206 total); tracked checkout clean.
  - DOM helper, engine and endpoint match published master; origin/master is an ancestor of production HEAD.
  - Feature worktree directory unexpectedly disappeared before final documentation commit. Independent read-only incident verification proved committed source/tests intact; cause unknown. Only final uncommitted documentation edits were absent.
  - Pruned exactly the stale feature worktree registration after dry-run review; deleted merged local and remote fix/dom-rest-freshness. Fresh remote query confirmed master at 3008573 and feature ref absent.
  - A temporary documentation worktree also disappeared before edits; its sole stale registration was pruned after review. No unrelated worktrees/branches were removed.
  - Supervisor/backend remained stopped. Closure documentation is committed on master from the main checkout, then the original production feature branch is restored and merged with master; no unrelated feature is published.

## Checks and evidence
Final authorized command from the feature worktree:

```bash
BINANCE_API_KEY=synthetic BINANCE_API_SECRET=synthetic PYTHONDONTWRITEBYTECODE=1 C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest -p no:cacheprovider backend/tests/test_dom_rest_freshness.py backend/tests/test_depth_hot_path.py backend/tests/test_legacy_retirement_contracts.py backend/tests/test_dom_resync_offload.py backend/tests/test_scheduler_gil_and_book_snapshot.py::TestBookSnapshotBitExact backend/tests/test_scheduler_gil_and_book_snapshot.py::TestDepthIndicatorIdentity -q
```

Initial collection failed for missing configuration; synthetic credentials resolved it. One intermediate fixture sequencing failure was corrected. A proposed test_dom_determinism.py was absent; existing synthetic snapshot/indicator identity tests used instead. Latest independent pre-publish result: 79 passed, no blockers. Earlier independent final result: 79 passed in 1.63s.

Shared swap_book now clears an old event timestamp until the next accepted diff; verifier traced indicator/recorder consumers and found no harmful confirmed impact. Actual production loaded identity remains unproven; read-only inspection showed backend app-dir points to the main checkout, disk HEAD f0a2491, tracked-clean, with relevant source mtimes before backend startup.

## Limits
- Event-loop capture is O(n); runtime contention/performance unmeasured.
- Existing UI snapshot worker race is outside scope; no UI broadcast gate change.
- No worker timeout; single-flight bounds duplicate grouping, not latency.
- Existing 15s depth freshness threshold is not a realtime guarantee.
- No full suite, build, production-data/cache test, runtime load benchmark or service startup performed.
- Approximate source/tests/docs/task initial commit: 557 authored changed lines, dominated by readable synthetic coverage.
- Deployment runtime checks remain pending user startup.

## Historical runtime follow-up
Engram observation #12230 records a later check on 2026-10-16, 11:31:34.642–11:31:49.679 UTC: health and four GET /api/dom requests all returned HTTP 200; timestamps and book hashes advanced, sample age was 181.67–213.21 ms, latency was 3.38–14.50 ms, and binance_ws was true. This historical observation explicitly supersedes the pending runtime note below; it is not proof of current health, zero external WebSocket clients, or long-term load behavior. No runtime calls were made for this reconciliation.

## Next step (historical)
Publish this documentation closure, restore feat/public-mark-source-identity and synchronize master into it. Notify user to start supervisor; do not start it automatically. Runtime health/feed freshness and performance remain pending startup. Preserve unrelated branches/worktrees and the 12 existing untracked user artifacts.
