# P1 live robustness
Isolated integration on feat/p1-live-robustness, baseline 719135600ef21fc752ced6ed831d7c19c8477426.
No production checkout changes, service stop/start, real-data access, cache invalidation or mainnet arming.

## Specs
S1. "feat/cooperative-shutdown tiene 6 commits" and "feat/retirement-shutdown-integration tiene 10 commits." Integrate the existing combined branch once; preserve its commit history.
S2. "Fix de DOM REST freshness: la verificación en runtime quedó pendiente" — reconcile with historical Engram observation 12230, which records the successful 2026-10-16 check; do not claim fresh runtime proof.
S3. "a TESTNET_PASSED le falta un contrato por candidato, y al snapshot de paper le falta el strategy_yaml_sha256." Revalidate existing implementation/tests and correct stale documentation, not duplicate shipped contracts.
S4. "ok dale, trabaja!!" follows approval of isolated integration, tests, two independent blind Judgment Day reviewers, then evaluation of merge. No production transition is authorized.

S5. "si" — authorizes the proposed isolated test environment at tmp/p1-venv and necessary dependency installation, without modifying the production venv.

S6. "si autorizo" — explicitly authorizes ordinary ODD correction of JD-A-001..003 while preserving independent scoped re-judgment and original severities.

S7. "ejecuta con el modelo por defecto. directamente" — resume correction inline in the primary session after failed worker route; no further implementation delegation.

S8. "si autorizo" accepts: "pausar la adquisición al alcanzar un límite de pendientes, conservarlos en memoria y declarar el hueco de captura. Evita crecimiento ilimitado, pero no garantiza conservarlos ante un crash."
S9. "no corrompas al programa.  ni tr desvies de los objetivos" — preserve unaffected trading/data flow; no broader ingestion redesign.

## Tasks
T1 | S1,S6,S7 | done (direct fix8f2f010; scoped independent PASS) | parent integration + independent verify | integration a28d70d | Risk: item 1 (pending market-data persistence), item 2 (shutdown token), item 4 (shutdown coordination).
T2 | S2,S3 | done | bounded worker documentation + focused offline tests | commit 305cd31095a5fffc065df18afb012f8b26f83cb8; 122+22 tests passed.
T3 | S1-S4 | completed review, ESCALATED (not acceptance) | two blind judges on frozen candidate | target f60499530dae9e1b910173f2e4abd9f25fa40c59; tree e294cb050c258549a77d288560e89f1009a0cb6d.

T4 | S5 | done | isolated environment tmp/p1-venv; requirements.txt + pytest/pytest-asyncio/pyyaml wheels | job1 exit0; requests import confirmed.
T5 | S1,S4,S8,S9 | in_progress | direct bounded SQLite capture guard + independent verification/JD-B-001 re-judgment | baseline8c84ac1; Risk: item 3 (shared tracker/API behavior), item 4 (snapshot/ack interleaving).
T6 | S1,S4,S6,S7 | done (all3A IDs verified by both judges; overall ESCALATED for B001) | scoped re-judgment and verification | fix8f2f010, regression2ef8eb3; one implemented correction round.

## Log
L1. Original authorized request:
> vas a trabajar y solucionar:  🟠 P1: robustez del live, se puede hacer ya
>
> 1. Ramas sin mergear desde el 28/09:
> - feat/cooperative-shutdown tiene 6 commits, entre ellos "retain pending market records until persisted". Eso es seguridad de datos.
> - feat/retirement-shutdown-integration tiene 10 commits.
> Las dos están verificadas y paradas hace más de un mes.
>
> 2. Fix de DOM REST freshness: la verificación en runtime quedó pendiente de que arrancaras el supervisor (odd/tasks/dom-rest-freshness.md:51). Lo arrancaste el 16/10, pero nadie dejó registrada la verificación.
>
> 3. Gaps de gobernanza que son solo código, sin datos: a TESTNET_PASSED le falta un contrato por candidato, y al snapshot de paper le falta el strategy_yaml_sha256.
L2. User: "primeromdis del jucio o no?" then "ok dale, trabaja!!"; parent explained fresh independent dual review before merge evaluation.
L3. Current source already implements candidate provenance. DOM runtime evidence exists in Engram #12230. Integration branch39ba45a already contains cooperative c95e96b. Historical373-pass matrix is not fresh proof; five unsafe supervisor tests and broad suites excluded. Existing integration is >5000 lines; preserve original behavior commits rather than squash. No new feature expansion.
L4. Authorized external interpreter: C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe. Use synthetic credentials, no bytecode or pytest cache, isolated test-owned data/processes only. Do not inspect its production .env/data.

L5. Isolated merge a28d70d preserved39ba45a/c95e96b history. Independent verification: wrapper16passed/3failed (valid stops time out due Windows venv launcher/runtime PID mismatch); lifespan output9passes then1failure and180s tool timeout, no summary. Supervisor matrix could not collect: requests missing in authorized interpreter (same import failure at baseline). Other successful scopes: refusal18, import11, full-mode8, DOM22, root dispatch14, non-supervisor79, independent synthetic probes5. No full-suite pass claimed. Timed-out synthetic descendants' cleanup remains unverified; do not claim they exited.
L6. T2 documentation-only, no meaningful RED. Campaign gate tests122passed; live shutdown persistence22passed. No duplicate governance implementation. ASSESS doc change medium, no independent verification required. Integration ASSESS high escalation item4, independent verify performed, RDD off, reviewDue true relayed but native lifecycle not executed.
L7. Two blind Judgment Day judges ran concurrently once against frozen f604995/tree e294cb0. Skill paths injected: gentle-pi/skills/judgment-day/SKILL.md. Zero correction rounds used. Severe candidates: JD-A-001 Windows redirector PID mismatch (independently reproduced); JD-A-002 graceful-stop refusal returns after main supervisor loop has exited; JD-A-003 refused cmd_stop returns exit0; JD-B-001 pending aggressive-order batch has no bound during repeated SQLite failures. Static claims beyond A001 still require reproduction during the authorized correction unit. Informational only: JD-A-004 malformed surrogate token can kill watcher; JD-B-002 cancellation duplicate rows (at-least-once limitation); JD-B-003 foreign orphan token retries; JD-B-004 unbounded Uvicorn graceful wait; JD-B-005 delayed startup consumes stale stop request; JD-B-006 REST cleanup skipped on flush failure; JD-B-007 stop/relaunch race. These informational rows do not automatically schedule fixes.
L8. JUDGMENT: ESCALATED. Required verification is failed/unavailable, not green; no repeated final process check after timeout or missing dependency. No master merge, push, PR, production deployment, install, restart, or real-data operation. Needs owner decision: permission for isolated dependency environment (preferred) versus changing shared venv; storage-failure policy must preserve data-safety constraints. Candidate stays isolated, not deployable.

L9. User: "si", authorizing tmp/p1-venv installation and continuation. Production venv remains read/use-only. No broad new Judgment Day discovery: continue existing frozen IDs and original correction budget (0 of 2 used before continuation). JD-B-001 cannot be solved by silent buffer eviction; no data-loss policy assumed.

L10. Isolated environment setup job1 exit0: Python3.14.4, requests2.34.2, pytest9.2.0, uvicorn0.54.0; only binary wheels, no project build. No packages installed into production venv. Read-only query of Python processes matching old test scratch tmp.8P7AUWwxk7 returned no matches; limited evidence, not universal cleanup proof.
L11. Scoped JD-B-001 challenge confirmed no existing safe backpressure seam. Recommends explicit degraded halt instead of silent eviction; that interrupts acquisition and leaves volatile backlog at risk if process dies. This product policy remains owner decision, not part of the environment authorization.

L12. Requested jd-fix-agent round1 for frozen HIGH rows A001..003 was rejected before launch: runtime admits only canonical hash-bound BLOCKER/CRITICAL rows. No severity relabeling, retry, alternate actor, source fix, or test launch occurred. Frozen judgments preserved; zero correction rounds executed. Private environment pip check passed, versions recorded in ignored tmp/p1-venv-packages.txt. Await explicit workflow decision for ordinary ODD correction with scoped re-judgment, rather than changing frozen severity to satisfy admission.

L13. User: "si autorizo". Authorizes ordinary ODD fixes for the three shutdown defects with subsequent independent re-judgment; does not authorize severity relabeling, broaden correction to informational rows, or resolve JD-B-001 policy. No native jd-fix-agent retry. Correction baseline44061c71c1249ff3d780e446f734d6e4965a663f; original frozen review tree remains unchanged.

L14. Ordinary worker mw3cjzgg-7-g4oi returned partial with zero edits/tests, citing unsafe existing test cleanup. Parent issued the one bounded correction mw3clbyf-8-d64k explicitly authorizing cleanup-first infrastructure changes within existing allowed surfaces, followed by RED/GREEN. It again returned partial with zero edits/tests and acknowledged no technical blocker justified stopping. No third dispatch, no fabricated RED/GREEN or fixes. Source remains unchanged from d04698e. Owner authorization is sufficient; execution failure, not consent, is the blocker. Needs another capable execution route; JD-A-001..003 and B001 remain open.

L15. User: "ejecuta con el modelo por defecto. directamente". Parent resumes inline without another worker. Safe ephemeral Python probe confirms launching sys._base_executable with __PYVENV_LAUNCHER__=sys.executable on Windows preserves private venv prefix/dependencies and gives Popen.pid == os.getpid(). No service launched. Scoped launch helper and owned synthetic tests are necessary in-scope additions, not production environment changes.

L16. Direct correction commit8f2f010d77f7f73e1336a4ed7b80fa66441ddb38 (tree841a0ae7082f27d408cc75a1ff39382bfbe28752), work-unit slice327 changed lines across7files, base4e14af3. Preserve earlier integration history; do not squash accumulated5749line branch into this correction slice. RED7failed/1passed; intermediate duplicate success output caught and fixed. GREEN job2:113+19+12passed; expanded exact-output/previous-dispatch checks now120+19+12=151passed. Differential11CLI cases: requested refusal exit0→1 only, unchanged sibling dispatch/error stdout/stderr/exit. Private CPython venv launcher probe preserves prefix/executable and same PID. Pytest-asyncio deprecation warning remains. No timeout in corrected owned-process suites.
L17. ASSESS correction high via item4; reviewDue true/high_risk continuation relayed unchanged; RDD off, native lifecycle not run. Independent verify/re-judgment limited to corrected A001..003 and fix-line regressions. B001 remains open outside correction. Source correction does not touch cache-hashed surfaces or production.

L18. Scoped re-judgment: judgeA mw3dmjz3-9-1eb7 and judgeB mw3dmk2s-b-vssv each returned verified for JD-A-001,002,003, no fix-line regressions. Independent verifier mw3dmk16-a-7gsl passed120+19+12+25=176tests, exits0, no skips/timeouts; synthetic runtimes completed wait/cleanup with same-PID launch proof (not a production census). Independently exercised healthy-loop continuation was committed as regression2ef8eb36eb557538b55c3b1a77e6ee643004fcca. Final parent check146passed (120supervisor+1healthy+25determinism/DOM), exit0;177unique scoped tests green including separately run wrapper/lifespan31. No broad/full suite, real-data/cache/build or production validation claimed.
L19. Final test-only ASSESS returned medium/unassessable due untracked selection; no native lifecycle invoked or retry, returned plan accepts self-verification with no extra verifier. Correction source remains independently verified; final test EOF blank line advisory removed. Known pytest-asyncio deprecation warning persists. Branch stays isolated; no push/merge/deployment. Overall JUDGMENT: ESCALATED solely because JD-B-001 requires owner storage-failure policy. Three requested A corrections are closed; no second fix round used. Suggested policy for decision: explicitly pause acquisition at a bounded pending threshold, retain unpersisted memory, report capture gap and withhold clean-shutdown receipt; volatile memory still cannot guarantee survival under crash/disk-full. Do not implement until authorized.

L20. User: "si autorizo", then "no corrompas al programa.  ni tr desvies de los objetivos". Approved pending-limit policy is scoped to new aggressive-order SQLite capture, not the Binance feed or indicators. Pausing the critical consumer would transfer backlog to bounded upstream queues and disrupt feeds; avoid that redesign. Keep live recent orders/summary and return values unchanged, bound only pending SQLite records, count/report uncaptured new records, preserve already accepted pending objects until successful snapshot/ack. Default cap10000 records, constructor override for tests; no new env/config or production change. Recovery follows confirmed ack freeing capacity. At-least-once and volatile-memory caveats remain. Additive capture metadata on existing aggressive-orders response plus rate-limited-by-transition logs; do not mark entire live pipeline unhealthy merely for capture pause.
