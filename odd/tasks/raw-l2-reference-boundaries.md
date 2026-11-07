# Raw L2 reference boundaries
Prevent reference replacements from becoming inferred market withdrawals.
Preserve recorded data, ordinary changes, and existing trust/arming restrictions.

## Specs
- S1: User `si` accepted: "Propongo marcar los reemplazos y reiniciar la comparación, sin alterar las grabaciones ni los umbrales. ¿Autorizás preparar esa corrección acotada?"
- S2: User `si` accepted: "¿Autorizás modificar `backend_nautilus/backtest/data_loader.py` para esta corrección y comprobar primero que no haya un build de cache activo?" No cache rebuild/deletion; stop if a build is active.
- S3: User `si` accepted one corrected process inspection after the original PowerShell wrapper failed before inspection.

## Tasks
- T1 [done] S1 — inline: explicit optional snapshot boundary and fail-closed raw actor resets, public regressions and docs; commit 0773f8b. Risk: item 3 (shared raw-data serialization/consumers).
- T2 [done] S1-S3 — inline: infer checkpoint discontinuities without changing point/grid reconstruction, propagate boundaries across replay chunks, mark live REST replacements; commit bcbe5117a61f8675e60e0cf424548de4569e6984. Risk: item 3 (shared loader and live feed).
- T3 [blocked] S1-S3 — self-checks complete; awaiting owner-selected peer 01a1b3d8-e224-7127-a20f-b83dde08d343 static review of 7bf7ebc..7d613dc. Full suite explicitly deferred; closure pending.

## Log
- Final ASSESS T2: native medium, escalated high/item3, reviewDue=false/reviewDueReason=under_budget, independentVerifier=true, RDD off. Commits 0773f8b + bcbe511 hold source work; final diff reported 397 authored lines. No independent review, full-suite run, push or merge claimed.
- Final self-check job49: 276 PASS, 34 NumPy/pandas warnings plus existing pytest-asyncio configuration warning, 8.94s. Includes the required backend determinism tests, real native bus explicit-reseed/gap variants, raw actors, producer chunks/daily seam and ordinary point/grid reconstruction. T3 blocked on compatible independent verification and decision about unrun full-repository suite; no native RDD lifecycle started.
- Evidence T1: 16 behavioral/interface RED cases, 1 ordinary-withdrawal PASS; GREEN 17/17. Actor suite job46: 196 PASS, 4 existing NumPy/pandas warnings plus pytest-asyncio configuration warning. ASSESS escalated item 3: native unassessable due untracked files; RDD off; independent verification required at feature closure, not supplied by self-tests.
- L1 User: "si" (authorization to the correction proposal quoted in S1).
- L2 User: "si" (explicit hashed-loader edit and filtered process inspection consent quoted in S2).
- L3 User: "si" (one corrected process check). Corrected inspection: complete, unknown command lines 0, active cache builds 0. Initial wrapper error retained; no source edits preceded the successful check.
- L4 Filename-only inventory: 43 external daily cache files with d3697f55891fac28, none with current checkout hash fc1a074af2401363; no payload inspection or rebuild. Editing loader changes hash; permission applies to this correction only.
- L5 Baseline source branch point: 7bf7ebc8ea652c180f0b146ee786831ceeced67c. Historical September cause remains unknown. Recent sample: 26/28 transitions exact, 2 discontinuities aligned with 2 REST resync logs, no sequence breaks.
- L6 Public in-memory tracker/Pulling probe: unmarked replacement counted 5 BTC and BEARISH; explicit gap/no_data suppressed inference and recovered seed→ready. Original probe expectation failure retained; corrected four-case probe passed. No empirical trading signal claim.
- L7 Plan: additive `reseed=False` metadata (not a recorder schema rewrite); opt-in replay continuity check; preserve ordinary book/gap output and thresholds. Marked consumers reset before comparison; network-free live reconstructor marks replacements after prior delivery. No changes to canonical27, SAT, promotion or order gates.
- L8 RDD OFF. Generic full-copy verifier is incompatible and must not be invoked or reconfigured. Independent proof availability must be disclosed; no automatic replacement reviewer. Implementation totals approximately 400 authored lines in two coherent small work-unit commits; no push/PR/merge planned.
- L9 T2: 7 new RED cases then 7 PASS. Selected integration suite job47: 274 PASS/28 warnings. Self-review found a first-sample daily iterator seam; one additional RED then 25/25 focused GREEN. First daily sample now checks the preceding grid instant; no prior reference remains an ordinary seed. Final suite includes native bus/chunking with explicit reseed as well as gap.
- L10 Single differential job48 (before the daily-seam follow-up): base/candidate exit0, exact stdout/stderr equality; stdout SHA256 23a5ea29ae0dabfe81b1e90551e68cf23a9ffd94b19e51c81fecccf4a275492b. Seven ordinary actors, initial live book, point/grid reader and normal Replay; only requested additive reseed serialization key excluded. This is not final-diff independent proof. Scratch copied only 12 tracked source files and synthetic parquet, removed afterwards.
- L11 Source hash after daily-seam fix: 1f15e06d72896c4a (baseline fc1a074af2401363). No cache rebuild/deletion. Full repository suite not launched: local runner records a historical ~52h projection; selected suite is not a full-suite claim. Independent verification still requires owner decision on a compatible alternative (subsequently resolved in L12).
- L12 User: "si, en la sesion id: 01a1b3d8-e224-7127-a20f-b83dde08d343". Authorizes that peer's bounded read-only diff review, without repository copies, with global suite deferred. Request bdbcc3be55b44456b1a6fa1b930c9a52 accepted for delivery only; no read receipt or verdict. Frozen review target 7d613dcf60629048e3269c022bee80c7cf34494a, base 7bf7ebc8ea652c180f0b146ee786831ceeced67c. No automatic alternate reviewer; no independent test execution claimed.
