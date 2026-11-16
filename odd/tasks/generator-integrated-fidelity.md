# Generator integrated fidelity refresh
Replace machine-local scheduled gates with on-demand evidence refresh before candidate Replay validation.
Status: implementation in progress; no cache producer changes or trading activation.

## Specs
- **S1** — "y que pasa si instalo en programa en otra computadora? no me gusta la solucion implantada.... y si, ya reinicie el backend warp"
- **S2** — "si pues" (acceptance of replacing the Windows task with integrated Generator gate management before candidate validation, visible progress and approval blocked until gates pass).
- **S3** — "haslo pues porque te paras"

## Tasks
- **T1 [done]** — S1–S3 | inline | Portable single-flight gate refresh and API, isolated evidence, test-first. Commit: pending.
- **T2 [done]** — S1–S3 | inline | Wire shared Replay validation flow and visible phase, tests/docs. Commit: pending.
- **T3 [in_progress]** — S1–S3 | independent verifier + parent | Verify, native review, publish/deploy and retire Windows task. Commit: pending.

## Log
- **L1** — User: "y que pasa si instalo en programa en otra computadora? no me gusta la solucion implantada.... y si, ya reinicie el backend warp". Proposed replacing the Windows task with integrated gate checks/refresh before validating a candidate, visible state and fail-closed approval; user: "si pues". Follow-up: "haslo pues porque te paras".
- **L2** — Base 3b4fb5d808f6691b7968e8c56400813d9cd6465a. Explorer mapped shared freshReplayValidation.ts, Generator preflight, native get_gate_status and portable OS reclaim_lock primitive. Gate tests must use isolated --summary AND RTB_FIDELITY_GATES_SUMMARY; publish only checked passing evidence. OS-held single-flight lock avoids duplicate gate suites across clients/restarts; preserve existing promotion checks. No hashed cache surface is needed. Risk items 3/4/5: shared validation flow, concurrency, subprocess orchestration. Estimated 350–500 authored lines; use coherent reviewed work units, direct merge preference retained.
- **L3** — Removed only RTB-Flow-Fidelity-Gates Windows task (schtasks success). Existing gate summary retained; no gates or Replay launched during removal. Subsequent query confirms task absent.
- **L4** — RED: backend module missing (collection exit 2), API preparation 404 (4 failures), delayed-duplicate generation missing (1 failure), frontend gates ignored (4 failures). GREEN: 50 focused Python checks and 57 focused frontend checks. Full regressions: 1675 Python passed, 1 skipped, 1 warning; 1112 frontend passed across 121 files. Baseline differential: older-backend fresh flow and resumed Replay requests/phases/results identical; existing promotion tests retained.
- **L5** — Independent verifier preparation requires ordinary Git root rather than this linked worktree. Parent prepared a source-only ordinary clone under ignored results/generator_exercise/fidelity-verifier-source and is adding a bounded dependency subset for its one corrected preparation attempt. No application mutation by verifier; native review and deployment still pending.
