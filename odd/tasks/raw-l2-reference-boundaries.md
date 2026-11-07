# Raw L2 reference boundaries
Prevent reference replacements from becoming inferred market withdrawals.
Preserve recorded data, ordinary changes, and existing trust/arming restrictions.

## Specs
- S1: User `si` accepted: "Propongo marcar los reemplazos y reiniciar la comparación, sin alterar las grabaciones ni los umbrales. ¿Autorizás preparar esa corrección acotada?"
- S2: User `si` accepted: "¿Autorizás modificar `backend_nautilus/backtest/data_loader.py` para esta corrección y comprobar primero que no haya un build de cache activo?" No cache rebuild/deletion; stop if a build is active.
- S3: User `si` accepted one corrected process inspection after the original PowerShell wrapper failed before inspection.

## Tasks
- T1 [done] S1 — inline: explicit optional snapshot boundary and fail-closed raw actor resets, public regressions and docs; commit pending. Risk: item 3 (shared raw-data serialization/consumers).
- T2 [in_progress] S1-S3 — inline: infer checkpoint discontinuities without changing point/grid reconstruction, propagate boundaries across replay chunks, mark live REST replacements; commit pending. Risk: item 3 (shared loader and live feed).
- T3 [pending] S1-S3 — inline checks and independent verification if compatible; differential ordinary behavior, determinism, docs and closure; commit pending.

## Log
- Evidence T1: 16 behavioral/interface RED cases, 1 ordinary-withdrawal PASS; GREEN 17/17. Actor suite job46: 196 PASS, 4 existing NumPy/pandas warnings plus pytest-asyncio configuration warning. ASSESS escalated item 3: native unassessable due untracked files; RDD off; independent verification required at feature closure, not supplied by self-tests.
- L1 User: "si" (authorization to the correction proposal quoted in S1).
- L2 User: "si" (explicit hashed-loader edit and filtered process inspection consent quoted in S2).
- L3 User: "si" (one corrected process check). Corrected inspection: complete, unknown command lines 0, active cache builds 0. Initial wrapper error retained; no source edits preceded the successful check.
- L4 Filename-only inventory: 43 external daily cache files with d3697f55891fac28, none with current checkout hash fc1a074af2401363; no payload inspection or rebuild. Editing loader changes hash; permission applies to this correction only.
- L5 Baseline source branch point: 7bf7ebc8ea652c180f0b146ee786831ceeced67c. Historical September cause remains unknown. Recent sample: 26/28 transitions exact, 2 discontinuities aligned with 2 REST resync logs, no sequence breaks.
- L6 Public in-memory tracker/Pulling probe: unmarked replacement counted 5 BTC and BEARISH; explicit gap/no_data suppressed inference and recovered seed→ready. Original probe expectation failure retained; corrected four-case probe passed. No empirical trading signal claim.
- L7 Plan: additive `reseed=False` metadata (not a recorder schema rewrite); opt-in replay continuity check; preserve ordinary book/gap output and thresholds. Marked consumers reset before comparison; network-free live reconstructor marks replacements after prior delivery. No changes to canonical27, SAT, promotion or order gates.
- L8 RDD OFF. Generic full-copy verifier is incompatible and must not be invoked or reconfigured. Independent proof availability must be disclosed; no automatic replacement reviewer. Approximate forecast 400-600 authored lines in coherent work-unit commits; no push/PR/merge planned, delivery shape to be resolved before oversized delivery.
