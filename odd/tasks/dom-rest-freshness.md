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
- [ ] T2: Publish/integrate only this correction, synchronize without losing existing changes, and remove feature worktree/branch.
  - Final pre-publish focused check: 79 passed in 4.76s; git diff --check clean.
  - Commit task evidence, push feature, integrate master.
  - Merge master into existing production feature branch to retain its two unrelated commits.
  - Verify integrated tests/source and stopped services; remove only clean merged feature worktree/local and remote branch.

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

## Next step
Complete authorized publishing/synchronization and safe cleanup. Notify user to start supervisor; do not start it automatically.
