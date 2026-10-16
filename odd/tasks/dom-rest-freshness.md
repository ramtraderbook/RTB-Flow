# DOM REST freshness

## Objective
Make GET /api/dom independent of frontend WebSocket clients without changing Binance ingestion, indicators, recorders, supervisor or trading behavior.

## Isolation and authority
- Worktree: C:/Users/Administrator/Desktop/RTB-Flow-dom-rest-freshness
- Branch: fix/dom-rest-freshness; base: master at 3fee18f.
- Main checkout and its unrelated public-mark-source changes remain untouched.
- Authorized: isolated local source changes and synthetic tests only.
- Forbidden: deployment, running backend/dashboard, external network, process changes, builds, installs, production data/cache reads or writes, cache-hashed surfaces.
- User explicitly authorized commit, push, merge, synchronization and deletion of this feature worktree/branch. Supervisor startup remains user-owned.
- Supervisor/backend process query returned no matching processes before delivery. No automatic restart authorized.
- RDD is off (clone-local); do not enable or start reviews.

## Problem and design constraints
The REST endpoint reads a cached UI snapshot whose producer is gated on dashboard clients. Keep the intentional hot-path optimization. API output is grouped DOM, not raw best bid/ask. Preserve existing response fields and measurement timestamp; explicitly handle stale/invalid/unavailable data without manufacturing a current timestamp or valid zero liquidity. Do not iterate live mutable book dictionaries in a background worker. Bound CPU/cache work for polling and retain payload compatibility wherever possible. A new API metadata contract is optional, not prescribed by the external bot.

## Tasks
- [ ] T1: Deliver the isolated REST freshness fix, synthetic regression tests and concise endpoint documentation.
  - [x] Reproduce dashboard-free stale snapshot with a deterministic failing test (RED, observed by writer).
  - [x] Implement the smallest coherent immutable-snapshot/read path and freshness handling (GREEN).
  - [x] Test missing/invalid/stale state, grouped payload parity and bounded polling work.
  - [x] Check applicable existing DOM/API tests and inspect diff boundaries.
  - [x] Run independent verification if native assessment requires it.
  - [ ] Work-unit commit: authorized; pending final check and commit identity.
- [ ] T2: Publish and integrate only the DOM correction; synchronize the production checkout without losing its unrelated existing feature commits; remove only this feature worktree/branch.
  - Final focused tests and diff-scope check before commit.
  - Commit source/tests/docs, record identity, push feature and integrate into master.
  - Preserve existing feat/public-mark-source-identity commits in production checkout; do not publish that unrelated feature.
  - Verify integrated tests/source state and that supervisor remains stopped.
  - Remove only clean merged feature worktree and local/remote branch.

## Acceptance
- REST consumers need no frontend connection for current grouped data.
- Original Binance event timestamp is retained; invalid/missing/stale input is not presented as a fresh valid book.
- No change to ingestion, recorders, indicator calculations, supervisor or cache hash surfaces.
- Concurrent book changes cannot cause dictionary-iteration failures or mislabel an old snapshot as current.
- Tests use synthetic fixtures only; no service/process/data interference.
- Deployment and runtime performance validation remain explicitly pending.

## Progress and evidence
T1 in progress: implementation and documentation written. Writer observed RED (dashboard-free regression), then 64 focused tests passed. Initial collection lacked configuration; rerun used synthetic credentials. One intermediate fixture sequencing failure corrected. Independent verifier observed 71 focused tests plus 4 synthetic snapshot/indicator identity tests passing and clean diff check. Native assessment was unavailable due undeclared untracked paths, so high-risk independent verification was required and completed. RDD remains off.

Design: detached event-loop capture, off-loop pure grouping, processor-local 500ms cache with cancellation-safe single-flight; invalid/missing/stale/future book returns HTTP 503. Shared swap_book resets the old event timestamp until the next accepted diff; verifier traced recorders/indicators and found no harmful downstream impact, but deployment/runtime behavior is unverified.

Final independent verification: 79 passed in 1.63s, including independent literal grouping oracle, in-process HTTP 200/503 serialization, deterministic slow-worker expiry and capture-based TTL tests, resync and synthetic indicator/snapshot identity checks. git diff --check clean. One initially named test file (test_dom_determinism.py) absent; appropriate existing synthetic identity checks used instead. Main checkout status unchanged. Documentation status mechanically updated after final verification.

No services, production data/cache, network or builds used. Full suites intentionally not run to avoid unrelated production-data access; no runtime load/performance benchmark or VPS inspection. No commits, merge or deployment performed. Local implementation/check outcomes are complete; task closure commit remains pending authorization. Approximate diff including task document: 546 authored changed lines before final bookkeeping; retained readable tests rather than optimizing for a size cap.

## Next step
User authorized delivery. Re-run focused synthetic checks, commit and publish fix, integrate master, then merge the fix into the current production branch to preserve existing private mark-source changes. Keep untracked user artifacts untouched. Do not restart supervisor. Production runtime/load checks remain pending user startup.
