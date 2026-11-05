# Recorder and UI maintenance
Sequential work on three authorized pending items; branch `feat/hf-status-ui-maintenance`.
Production and the active four-hour observation remain untouched.

## Specs
- S1 — "vamos soluciona los 3 pendientes.  uno por uno." Authorized referents: (1) HF recorder write cost, (2) HF/L2 uninitialized-state consistency, (3) Robustness/Fleet visual and state handling review. Complete and verify each before beginning the next.
- S2 — "si es necesario verifica con RRD o lanza dia del jucio!!!" Use independent verification and Judgment Day for the persistence change. RDD remains OFF; this is not provider consent or permission to change review configuration.
- S3 — "no corrompas al programa" Preserve data, compatible readers/consumers, process identity and fail-closed controls. No production deployment/restart/configuration changes, destructive migration, cache invalidation, testnet or edge search.

## Tasks
- T1 | S1-S3 | in_progress | inline parent: compatible HF streaming append implemented; 30 focused tests pass; independent verifier/Judgment Day and post-monitor measurement pending | commit: candidate pending
- T2 | S1,S3 | pending | inline parent after T1: reproduce/resolve inconsistent HF/L2 states, preserve consumers, focused tests and docs | commit: pending
- T3 | S1,S3 | pending | inline parent after T2: bounded Robustness/Fleet visual/state QA; fix only reproduced issues with focused checks | commit: pending

## Log
- L1 — User: "vamos soluciona los 3 pendientes.  uno por uno. si es necesario verifica con RRD o lanza dia del jucio!!! no corrompas al programa"
- L2 — Starting tree 557a1cee22138327ce6c5d3bb728ae895cebcaa4. Existing `odd/tasks/memory-observation-4h.md` is unrelated/untracked and must remain intact. Job7 observation continues; no polling or restart. Load tests/broad suites wait for its completion event; only small isolated checks now.
- L3 — HF currently reads the full daily DataFrame, concatenates/deduplicates/sorts then atomically replaces it. Preserve daily filenames, 82 typed columns, first-existing-row-wins behavior, corrupt-original recovery sidecars, buffer retention on failure and cancellation protection. Proposed fast path: bounded-rowgroup rewrite only when schema and strict timestamp ordering permit disjoint append; otherwise retain original behavior. This reduces peak working memory, NOT total daily rewrite I/O; no sharding or reader migration.
- L4 — Read-only explorer mw3pp9sq-j-55sk mapped daily readers in backend/backtest/data_loader.py and backend_nautilus/data/catalog_helpers.py + backtest/engine_runner.py. No observed exact-byte/single-rowgroup requirement. Nautilus reader/cache-hashed surfaces will NOT be edited. Parent spot-checked structural daily-file validation.
- L6 — RED: new public-lifecycle suite yielded 1 expected failure (whole-day DataFrame read) and 8 passes. GREEN/refinement: 30 passed in 1.93s including existing HF recorder/race tests. Added cross-batch disorder/duplicates, partial read fallback, schema extension, first-day legacy behavior, initial/mid-write/replace failure, retry, corrupt-original/sidecar safety. Tests used private interpreter and tiny synthetic data; latest temporary root is tmp/hf-green-cases-20261105. Known pytest-asyncio warning; full warning details/final check pending. git diff --check passed. T1 remains IN PROGRESS, no performance claim yet.
- L5 — Risk: item 1 (persistent daily data replacement). T1 target surfaces: backend/recorder/depth_hf_recorder.py; backend/tests/test_depth_hf_streaming_append.py; docs/DEPTH_AND_SUPERVISOR.md. Lock/concurrency logic remains unchanged. Plan ~100 source lines plus bounded tests/docs, separate reviewable commit from T2/T3; no combined multi-feature PR requested.
