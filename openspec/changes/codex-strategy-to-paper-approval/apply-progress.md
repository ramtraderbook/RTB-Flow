Final apply checks: 45 focused/regression tests passed, Ruff passed, compileall
passed. Typecheck is N/A because no configured typecheck command/mypy is
installed. Build was intentionally not run per repository policy.

## WU11-WU16 Final-Contract Task Audit (2026-08-20)

The former aggregate open item was reconciled against the final
project-validation terminal contract. Work through the first productive WFO
decision is complete and already evidenced: durable stage-run CAS, cached
CRIBADO, content-bound Fresh import, typed bounded WFO, real producer evidence,
same-binding recovery, and terminal reconciliation.

Post-WFO sensitivity, scenarios, latency, OOS, approval advancement, retry, and
substitution are `CANCELLED/SUPERSEDED` for this operation. Running them after
the durable `PRODUCT_REJECTED` receipt would violate the terminal guard rather
than complete missing work. Existing implementations remain readable for
compatibility but are non-authoritative post-terminal. WU40 remains open and
unchanged for independent verify/review/delivery.

## WU37 Critical Verification Remediation (2026-08-20)

The earlier WU39 authority statement above is superseded. Gate result 8 / WFO
SHA `c4673e4fa3a687a04f5fb871fe8d090c2a8fc7654784eb3c9bcd66b36aa85100`
ran with leverage 5 and is `INVALID/NON_AUTHORITATIVE` against the approved
leverage 2 economics. The original receipt remains immutable history. An
append-only remediation now makes revised WFO gate result 15 / SHA
`2ac6dedcb41d04caff08b89d21dfeb8eb6fc99bef0e5042b258f44ba04702391`
the exact productive authority.

### TDD Cycle Evidence

| Behavior | Test file | RED | GREEN | Triangulate / refactor |
|---|---|---|---|---|
| Exact evidence bindings and append-only remediation | `test_evidence_classifier.py`, `test_terminal_history.py` | hardcoded verification accepted leverage 5 | classifier/reconciler recompute argv, YAML, Fresh window, capital/leverage/fees/slippage, WFO geometry and coverage | tamper, leverage mismatch, invalid old receipt + valid replacement |
| Productive FAIL caller and crash recovery | `test_paper_approval_driver.py`, `test_terminal_history.py` | driver returned without terminal authority; restart left legacy gap | driver seals before return; service startup reconciles once | direct caller plus crash/startup/retry idempotency |
| Remediation-aware independent audit | `test_productive_verdict_audit.py` | auditor read only invalid base terminal | auditor reads effective append-only terminal authority | base terminal remains historical; replacement becomes authoritative |

### Work Unit Evidence

| Evidence | Result |
|---|---|
| Focused/regression | `54 passed in 6.21s` |
| Runtime harness | `ApprovalService(ApprovalStore(productive_db), results_root)` performed the only productive repair path; no manual SQL mutation and no strategy/gate execution |
| Exact authority | operation `3d22e37b-bccc-5333-a300-4ec5c83cec8b`, candidate `candidate:e7dc3811-8176-5aed-8806-214bf49c45ea:1`, gate result 15, receipt `9ce3dd8c8f45b290ee8c2b8efec6c0313c249119fa5404bd66fe26706f56a14c`, `PRODUCT_REJECTED`, `downstream_calls=0` |
| Preserved invalid history | receipt `02446f9eb847e41dd3cb5d94839fd95190d7a2626bd9e93aaf20c46e9948ff13`, gate result 8, leverage 5 |
| Durable audit | `terminal-validation-audit.json` v2, audit SHA `ffb4cb31724eb26a2707f1a64a1de8b98b12dcae76b6e6edc583999b6fafe9d1` |
| Static checks | Ruff passed; compileall passed; typecheck N/A (no configured command); build intentionally not run |
| Rollback boundary | classifier/history/terminal remediation/service/driver/auditor modules, their focused tests, additive schema, CLI wiring, and audit/progress artifacts |

WU40 remains open for independent verification, review, and delivery.

## WU37 R2 General Terminal Composition (2026-08-20)

Terminal composition is no longer WFO-only. `PaperApprovalDriver` performs a
second gate-specific observation for each real bounded gate, verifies exact
identity/verdict/artifact/metadata bindings, and passes a terminal callback
into the Campaign evidence+CAS transaction. Any verified `FAIL` from CRIBADO,
REPLAY, WFO, sensitivity, scenarios, latency, or OOS commits
`PRODUCT_REJECTED`; the verified final approval `PASS` commits
`APPROVED_FOR_PAPER` before returning. An injected gate can exercise state
machinery but cannot create a product terminal.

### TDD and Work Unit Evidence

| Behavior | RED / proof | GREEN |
|---|---|---|
| Gate-family classification | missing general verifier | `test_terminal_gate_verifier.py`: all seven FAIL families plus final PASS and changed/injected refusal |
| Final caller | final PASS returned target state without terminal receipt | real Scenarios+Latency receipts commit `APPROVED_FOR_PAPER`; retry returns the identical receipt |
| Atomic rollback | terminal-writer crash could leave Campaign rejection without terminal | injected crash inside `commit_in_transaction` rolls back WFO gate row, transition, and candidate CAS |
| Compatibility | Campaign machine/store callback API | 109 state-machine/store/transition regression tests pass |

Combined focused/regression result: **175 passed in 15.35s**. Touched-path Ruff
and `compileall` passed. The productive database was observed through the new
`ApprovalService` startup/status path with counts unchanged before/after:
15 gate rows, 1 base terminal, 1 remediation, 19 approval receipts. Authority
remains receipt `9ce3dd8c...`, WFO SHA `2ac6dedc...`, `PRODUCT_REJECTED`,
`downstream_calls=0`; no productive strategy or gate was executed.

Rollback boundary: `terminal_gate_verifier.py`, the terminal transaction
callback in Campaign store/machine, driver composition, terminal store shared
writer, their tests, and this progress/task update. WU40 remains open.

## WU37 R3 Stage Authority Remediation (2026-08-20)

The R2 self-comparison seam is removed. `TerminalGateVerifier` no longer accepts
an `independently_observed` GateResult. It delegates to
`StageAuthorityVerifier`, which reconstructs `GateContext` from the durable
Campaign candidate, checks the exact source state, and invokes the real
Cribado/Replay/Fresh/WFO/Sensitivity/Scenarios/Latency/OOS/final gate against
the supplied artifact boundary. The independently produced result must match
the proposed terminal result byte-for-byte after canonical bounded metadata.

WFO additionally delegates to the strict prospective verifier in
`TerminalHistoryReconciler`; capital, leverage, fees, slippage, Fresh-derived
window, k/is/oos/purge/embargo/optimization geometry, YAML, fold coverage and
artifact SHA must all match durable authority. A leverage 2→5 mutation is
refused before the gate row or terminal can commit. Backtest/Fresh stage
adapters independently compare their durable economics envelopes; later
analytical gates require the exact prior Campaign source state plus their real
YAML/window/content verifiers.

### R3 TDD / Work Unit Evidence

| Evidence | Result |
|---|---|
| Positive real-shape families | Six real FAIL artifact families (Cribado, Replay, sensitivity, scenarios, latency, OOS) verified through production gates; WFO FAIL and final PASS covered through productive driver integration |
| Negative mutation matrix | Each real-shape artifact mutated after first observation is refused; trivial artifacts for all seven FAIL families are refused |
| Critical WFO mutation | approved leverage 2 with artifact leverage 5 raises fail-closed before Campaign CAS/terminal |
| Combined regression | `180 passed in 16.61s` |
| Static checks | touched-path Ruff passed; compileall passed; build not run |
| Productive state | no strategy/gate execution and no productive DB mutation in R3; authority remains receipt `9ce3dd8c...`, WFO `2ac6dedc...`, downstream 0 |

WU40 remains open for independent verify/review/delivery.

## Judgment Day Correction Round 1 — JD-C-01/JD-C-02 (2026-08-20)

The correction actor changed only the two independently confirmed severe
ledger items on frozen target `0a65c43a`. No suspect, contradiction, Campaign
terminal, productive database, or strategy evidence was modified.

### TDD Cycle Evidence

| Ledger item | RED | GREEN | TRIANGULATE | REFACTOR |
|---|---|---|---|---|
| JD-C-01 | Early-anchor selection previously shortened the window; forged sealed IS/coverage authority could be accepted after recomputing its hash | selector now rejects fewer than seven IS days; verifier requires independent IS/coverage inputs and re-derives exact duration, latest-signal rule, containment, and authority | early anchor, shifted start, restrictive coverage/IS, and forged wider authority are rejected | productive preflight seals only after raw seven-day price evidence is built and independently replay-verified |
| JD-C-02 | crash/restart and concurrent-preflight tests reproduced duplicate-dispatch/generation races; launcher failure left a RUNNING generation | one `BEGIN IMMEDIATE` transaction reserves generation, attempt, deterministic dispatch identity, lease, and milestone CAS before spawn; deterministic native run/artifact identity recovers post-spawn crashes | crash before spawn, after spawn/before record, concurrent ticks, concurrent preflights, launcher exception, expired-lease restart, live/dead/mutated process identity | rejected launches supersede their generation; legacy/manual native runs retain random identities |

### Work Unit Evidence

| Evidence | Result |
|---|---|
| Focused | `python -m pytest --noconftest backend/tests/generator/test_fresh_window.py backend/tests/generator/test_p0_5_coordinator.py backend_nautilus/tests/test_p0_5_fresh_artifacts.py -q` → **40 passed in 3.41s** |
| Generator/native regression | all `backend/tests/generator/test_*.py` plus Fresh artifacts → **218 passed in 20.72s** |
| Static | Ruff passed on the clean focused correction paths; fatal Ruff rules passed on legacy monoliths `storage.py` and `backtest_routes.py`; `compileall` passed. Whole-file Ruff on those monoliths still reports pre-existing unrelated debt, intentionally untouched by the bounded correction actor. |
| Runtime harness | temp-SQLite coordinator plus real `run_backtest` entrypoint seam proved durable claims and deterministic process/artifact recovery; no productive strategy run or productive DB mutation |
| Rollback boundary | Fresh selector/runtime, Generator dispatch schema/store/coordinator, native Fresh artifact/route recovery, their focused tests, and this task/progress record |

WU40 remains open for independent scoped re-judgment/verification and delivery.

## Judgment Day Final Correction Round 2 — JD-C-02 (2026-08-20)

The final correction changes only the unresolved pid-zero crash window. The
Fresh child now self-binds its PID, inherited start token, and sealed argv hash
before argument parsing or engine initialization. Parent binding is idempotent
and redundant. An unbound pid-zero manifest is always ambiguous and cannot be
deleted or relaunched; only a hash-bound `launch-failed.json`, written after
Popen proves it returned no child, permits cleanup and the same-identity retry.

Recovery rechecks run ID, argv content/hash, strategy content/hash, binding,
start token, PID liveness, and completion. A real subprocess route test crashes
the parent immediately after Popen and before parent bind while the child stays
live; the child self-binds, restart returns the same PID/run/artifact, and the
measured spawn count remains one.

### Final Round TDD / Work Unit Evidence

| Evidence | Result |
|---|---|
| RED | pid-zero placeholder was deleted and relaunched; route crash test and argv mutation test reproduced the defect |
| GREEN focused | exact Fresh selector/coordinator/native artifact suite: **42 passed in 3.93s** |
| Regression | all Generator tests plus native Fresh artifacts: **220 passed in 20.26s** |
| Recovery matrix | child self-bind/idempotency/conflict, failed-to-start proof, stale ambiguous placeholder, eight concurrent recovery readers, dead/live PID, argv/binding/artifact mutation, and real post-Popen parent crash |
| Static | clean correction modules Ruff passed; fatal Ruff rules passed for legacy route/script monoliths; compileall passed |
| Runtime/product state | real short-lived test subprocess only; no strategy/gate product run, productive DB mutation, Git, build, suspect, or contradiction change |
| Rollback boundary | `fresh_run_artifacts.py`, route launch/recovery composition, child CLI earliest-entry bind, Fresh artifact tests, and this task/progress record |

Round-two correction budget is exhausted. WU40 remains open for final scoped
re-judgment/verification and delivery.

## WU37 R4 OOS Contract Audit Remediation (2026-08-20)

The OOS no-leak allowlist now classifies the productive public
`CampaignStore.bind_evidence_profile` entrypoint as a metadata mutator and
audits its behavior: it returns no dates, changes only the campaign evidence
profile/plan binding, leaves the revealed-and-consumed one-look row byte-for-
byte unchanged, and cannot reopen a consumed look.

The OOS schema contract now includes the additive bounded-selection columns
`selector`, `selector_version`, `selection_sha256`, `selected_from`, and
`selected_to` while continuing to prohibit persisted spent/closed booleans. A
legacy six-column database is migrated through `CampaignStore.ensure_schema()`;
the audit proves the original row remains intact, new fields are NULL, derived
one-look status is preserved, and a second candidate is still refused.

### R4 TDD / Work Unit Evidence

| Evidence | Result |
|---|---|
| RED | review regression reproduced 2 contract failures: unclassified `bind_evidence_profile` and stale six-column schema expectation |
| GREEN focused | `57 passed in 4.69s` |
| Affected Campaign regression | `583 passed in 33.08s` using the Nautilus environment; two pre-existing deprecation/collection warnings only |
| Static checks | Ruff passed; compileall passed; build intentionally not run |
| Runtime audit | real SQLite metadata mutation and additive legacy migration; no mocks, productive runs, or productive DB changes |
| Rollback boundary | two OOS contract test modules plus this task/progress record |

WU40 remains open for independent verify/review/delivery.

## WU37 R5 Static Contract Cleanup (2026-08-20)

All eight in-scope Ruff findings are resolved without changing runtime
semantics. Decimal constants use modern integer construction, forward
annotations rely on `from __future__ import annotations`, `Mapping` comes from
`collections.abc`, and approval-store imports are deterministically ordered.
The broad exception boundary around the injected economics-preflight port is
retained with a precise BLE001 justification because every extension failure
must fail the admission closed before SCREENING; narrowing it would allow an
unexpected provider/runtime exception to escape without durable failure state.

### R5 TDD / Work Unit Evidence

| Evidence | Result |
|---|---|
| RED | exact Ruff scope reported 8 in-scope findings (BLE001, 2 FURB157, UP035, 3 UP037, I001) |
| GREEN Ruff | `python -m ruff check backend_nautilus/approval backend_nautilus/campaign/{store.py,schema.py,machine.py}` passed |
| Focused import smoke | approval bundle/governed brief/revised bundle/signal verifier/store imported successfully |
| Focused regression | `22 passed in 3.40s`; one pre-existing aiosqlite event-loop-close warning |
| Compile | `compileall` passed for all approval and Campaign terminal paths |
| Runtime/product state | no productive run, productive DB mutation, Git, or build |
| Rollback boundary | five approval modules plus this task/progress record |

WU40 remains open for independent verify/review/delivery.

## WU11-WU16 Final-Contract Task Audit (2026-08-20)

The former aggregate open item was reconciled against the final
project-validation terminal contract. Work through the first productive WFO
decision is complete and already evidenced: durable stage-run CAS, cached
CRIBADO, content-bound Fresh import, typed bounded WFO, real producer evidence,
same-binding recovery, and terminal reconciliation.

Post-WFO sensitivity, scenarios, latency, OOS, approval advancement, retry, and
substitution are `CANCELLED/SUPERSEDED` for this operation. Running them after
the durable `PRODUCT_REJECTED` receipt would violate the terminal guard rather
than complete missing work. Existing implementations remain readable for
compatibility but are non-authoritative post-terminal. WU40 remains open and
unchanged for independent verify/review/delivery.
Final focused verification: 26 passed; Ruff passed;
compileall passed; no build run.

## WU34-WU39 Terminal Project-Validation Apply (2026-08-20)

The terminal authority now classifies evidence independently, commits exactly
one atomic `APPROVED_FOR_PAPER|PRODUCT_REJECTED` receipt, and guards allocation,
stage ownership, Campaign producer spawn, coordinator entrypoints, approvals,
and CLI resume/admission. Resume/status is receipt-only. Legacy fallback and
revised rows remain readable and unchanged but cannot authorize post-terminal
work.

### TDD Cycle Evidence

| Unit | Test file | Safety net | RED | GREEN | Triangulate / refactor |
|---|---|---|---|---|---|
| WU34 | `test_evidence_classifier.py` | prior workflow 26 passed in Nautilus env; local system env lacks Nautilus | missing module | 4 passed | productive, injected, tampered/coverage, unknown producer |
| WU35 | `test_terminal_verdict_store.py` | additive schema | missing module/table | 4 passed | failure/approval conflict, idempotency, nonproductive refusal, race |
| WU36 | `test_terminal_guards.py` | WU35 green | mutation/allocation proceeded | 3 passed | CAS, ordinal/identity allocation, receipt-only status |
| WU37 | `test_terminal_history.py` | WU34-WU36 green | missing reconciler | 3 passed | chronological, tampered skip, nonterminal infra/no allocation |
| WU38 | `test_create_bitcoin_strategy_skill.py` | 2 prior tests passed | validation-not-edge contract absent | 3 passed | both terminals, evidence classes, same-binding recovery/no launch |
| WU39 | `test_productive_verdict_audit.py` plus real DB audit | productive artifacts already complete | missing exact auditor | 1 passed; productive audit sealed | exact SHA/folds and later-history authority label |

### Work Unit Evidence

| Unit | Focused command/result | Runtime harness | Rollback boundary |
|---|---|---|---|
| WU34 | `pytest --noconftest test_evidence_classifier.py` -> 4 passed | real temp artifacts; fixtures are explicitly classified injected | classifier module/test |
| WU35 | terminal store suite -> 4 passed | real SQLite conflicting-commit race | additive terminal table/columns and terminal module |
| WU36 | terminal guards suite -> 3 passed | terminal operation refuses CAS/allocation before writes; driver guard precedes directory/spawn | store/service/driver/coordinator/CLI guards |
| WU37 | history suite -> 3 passed | real temp SQLite/artifact chronology and tamper verification | reconciler module/test |
| WU38 | skill suite -> 3 passed | static contract audit | skill/operator docs |
| WU39 | combined 44 passed; real audit below | existing real producer evidence only; no strategy/gate rerun | productive auditor and audit artifact |

### Productive Reconciliation and Exact Audit

- Operation `3d22e37b-bccc-5333-a300-4ec5c83cec8b` is atomically
  `PRODUCT_REJECTED` / `TERMINAL` with one terminal row and receipt
  `02446f9eb847e41dd3cb5d94839fd95190d7a2626bd9e93aaf20c46e9948ff13`.
- Chronological authority is the earliest independently reverified productive
  WFO FAIL, gate 8, SHA
  `c4673e4fa3a687a04f5fb871fe8d090c2a8fc7654784eb3c9bcd66b36aa85100`.
- The requested WFO SHA
  `2ac6dedcb41d04caff08b89d21dfeb8eb6fc99bef0e5042b258f44ba04702391`
  reverified as `PRODUCTIVE` / `FAIL`: fold 0 OOS 2 trades / -0.001412%,
  fold 1 OOS 3 trades / -0.025405%, zero profitable OOS folds. It is preserved
  as historical non-authoritative evidence because it occurred after gate 8.
- Durable audit: `results/codex-paper-approval-clean-proof-v4/terminal-validation-audit.json`;
  `downstream_calls=0`. Reconciliation rerun returned the identical receipt and
  did not extend history. No strategies or gates were executed in WU34-WU39.

Final apply checks: 44 focused/regression tests passed, Ruff passed, compileall
passed. Typecheck is N/A because no configured typecheck command/mypy is
installed. Build was intentionally not run per repository policy.

## WU34-WU39 Terminal Project-Validation Apply (2026-08-20)

The terminal authority now classifies evidence independently, commits exactly
one atomic `APPROVED_FOR_PAPER|PRODUCT_REJECTED` receipt, and guards allocation,
stage ownership, Campaign producer spawn, coordinator entrypoints, approvals,
and CLI resume/admission. Resume/status is receipt-only. Legacy fallback and
revised rows remain readable and unchanged but cannot authorize post-terminal
work.

### TDD Cycle Evidence

| Unit | Test file | Safety net | RED | GREEN | Triangulate / refactor |
|---|---|---|---|---|---|
| WU34 | `test_evidence_classifier.py` | prior workflow 26 passed in Nautilus env; local system env lacks Nautilus | missing module | 4 passed | productive, injected, tampered/coverage, unknown producer |
| WU35 | `test_terminal_verdict_store.py` | additive schema | missing module/table | 4 passed | failure/approval conflict, idempotency, nonproductive refusal, race |
| WU36 | `test_terminal_guards.py` | WU35 green | mutation/allocation proceeded | 3 passed | CAS, ordinal/identity allocation, receipt-only status |
| WU37 | `test_terminal_history.py` | WU34-WU36 green | missing reconciler | 3 passed | chronological, tampered skip, nonterminal infra/no allocation |
| WU38 | `test_create_bitcoin_strategy_skill.py` | 2 prior tests passed | validation-not-edge contract absent | 3 passed | both terminals, evidence classes, same-binding recovery/no launch |
| WU39 | `test_productive_verdict_audit.py` plus real DB audit | productive artifacts already complete | missing exact auditor | 1 passed; productive audit sealed | exact SHA/folds and later-history authority label |

### Work Unit Evidence

| Unit | Focused command/result | Runtime harness | Rollback boundary |
|---|---|---|---|
| WU34 | `pytest --noconftest test_evidence_classifier.py` -> 4 passed | real temp artifacts; fixtures are explicitly classified injected | classifier module/test |
| WU35 | terminal store suite -> 4 passed | real SQLite conflicting-commit race | additive terminal table/columns and terminal module |
| WU36 | terminal guards suite -> 3 passed | terminal operation refuses CAS/allocation before writes; driver guard precedes directory/spawn | store/service/driver/coordinator/CLI guards |
| WU37 | history suite -> 3 passed | real temp SQLite/artifact chronology and tamper verification | reconciler module/test |
| WU38 | skill suite -> 3 passed | static contract audit | skill/operator docs |
| WU39 | combined 44 passed; real audit below | existing real producer evidence only; no strategy/gate rerun | productive auditor and audit artifact |

### Productive Reconciliation and Exact Audit

- Operation `3d22e37b-bccc-5333-a300-4ec5c83cec8b` is atomically
  `PRODUCT_REJECTED` / `TERMINAL` with one terminal row and receipt
  `02446f9eb847e41dd3cb5d94839fd95190d7a2626bd9e93aaf20c46e9948ff13`.
- Chronological authority is the earliest independently reverified productive
  WFO FAIL, gate 8, SHA
  `c4673e4fa3a687a04f5fb871fe8d090c2a8fc7654784eb3c9bcd66b36aa85100`.
- The requested WFO SHA
  `2ac6dedcb41d04caff08b89d21dfeb8eb6fc99bef0e5042b258f44ba04702391`
  reverified as `PRODUCTIVE` / `FAIL`: fold 0 OOS 2 trades / -0.001412%,
  fold 1 OOS 3 trades / -0.025405%, zero profitable OOS folds. It is preserved
  as historical non-authoritative evidence because it occurred after gate 8.
- Durable audit: `results/codex-paper-approval-clean-proof-v4/terminal-validation-audit.json`;
  `downstream_calls=0`. Reconciliation rerun returned the identical receipt and
  did not extend history. No strategies or gates were executed in WU34-WU39.

Final apply checks: 44 focused/regression tests passed, Ruff passed, compileall
passed. Typecheck is N/A because no configured typecheck command/mypy is
installed. Build was intentionally not run per repository policy.
## Status

`WU20-WU26.1 complete / productive fallback exhausted honestly` — the accepted
single max-four fallback round ran all four new Codex-authored candidates through
real cached SCREENING. Each produced zero accepted signals, so each was rejected
by independently persisted P0 shortlist exhaustion before Fresh/Campaign. The
round and root are durably `FALLBACK_EXHAUSTED`; no approval was fabricated and
`downstream_calls=0` throughout.

### Fallback TDD Cycle Evidence

| Unit | RED | GREEN | TRIANGULATE / REFACTOR |
|---|---|---|---|
| WU20 | Missing identity/store modules; rename/risk collision scenarios | lineage-wide independent content/semantic uniqueness | actual required/optional condition projection added; prose/risk excluded |
| WU21 | concurrent fourth, permanent ordinal, second-round refusal | one `BEGIN IMMEDIATE` allocator and atomic terminal closure | infra resumes same row; fourth rejection exhausts once |
| WU22 | provider, malformed JSON, traversal, semantic duplicate, linked-intent tests | immutable loader, schema v15 intent references, `fallback-admit`, Codex skill | failed migration resumed ordinal 1 without replenishment |
| WU23 | missing coordinator; corrupt/unlinked WFO | deterministic round IDs and exact WFO artifact/profile/cache/transition verification | one-action ticks and current-candidate resume |
| WU24 | changed vector/cross-candidate reuse | exact accepted-decision bindings | brief reuse separated from full PARAMETERS vector |
| WU25 | productive round had no candidate evidence | four cached SCREENING runs and append-only rejection receipts | all stopped at empty shortlist; Fresh/Campaign correctly not launched |

### Fallback Productive Evidence

| Ordinal | Candidate | Content / semantic identity | SCREENING result | Evidence class |
|---|---|---|---|---|
| 1 | `btc_absorption_cvd_oi_long_dense_v1` | `9ab4aab6...` / `b44cb90c...` | 0 signals; `empty_shortlist` | productive cached SCREENING |
| 2 | `btc_absorption_cvd_oi_short_dense_v1` | `45bfd9ac...` / `e4d9d490...` | 0 signals; `empty_shortlist` | productive cached SCREENING |
| 3 | `btc_absorption_dominance_oi_long_v1` | `d8eac41e...` / `b031f232...` | 0 signals; `empty_shortlist` | productive cached SCREENING |
| 4 | `btc_absorption_dominance_oi_short_v1` | `579e35ab...` / `1472aa9b...` | 0 signals; `empty_shortlist` | productive cached SCREENING |

Round `8d539bd6-b153-5070-902a-e8e0fa84606b`, authorization checkpoint
`044566b5-40b6-5e03-8c83-f5384ea466f4`, WFO receipt `c4673e4f...`, bundle
manifest `fb0f6452...`. Final state: `FALLBACK_EXHAUSTED`, winner `NULL`,
four permanent ordinals, zero downstream calls. No Fresh or Campaign evidence
exists for fallback candidates because none passed SCREENING.

### Fallback Verification

- Focused fallback + bundle/service/CLI suite: **28 passed** (one existing
  aiosqlite teardown warning).
- Codex skill: **2 passed**.
- New-file/full targeted Ruff: **passed**; legacy storage fatal-rule Ruff and
  `py_compile`: **passed**. No build was run by repository policy.
- Concurrency oracle: exactly one caller owns ordinal four.
- Vertical path observed: Codex bundle -> immutable admission -> real cached
  SCREENING -> milestone verifier -> durable productive rejection -> atomic
  exhaustion. Fresh/Campaign were not eligible, not injected, and not claimed.

### Fallback Work Unit Evidence

| Unit | Focused command/result | Runtime harness | Rollback boundary |
|---|---|---|---|
| WU20-21 | `pytest test_fallback_store.py` included in 16-pass fallback suite | temp SQLite duplicate/concurrent-fourth | fallback DDL and store methods |
| WU22 | `pytest test_fallback_bundle.py test_create_bitcoin_strategy_skill.py` green | productive `fallback-admit`, provider none | bundle/Generator ref/CLI/skill |
| WU23-24 | coordinator/approval suites green | current rejected DB verified WFO gate #8 and opened exact authorized round | coordinator/bindings |
| WU25 | four real cache workers, ~147-152s each | productive DB exhausted once, downstream 0 | authored bundle and fallback rows |

### Remaining fallback delivery

- WU26.2 Git/review/push/integration/archive/cleanup remains orchestrator-owned.
- Existing grouped WU14-WU19 checkboxes remain open because review/delivery and
  an approved Campaign outcome were not achieved; the original candidate failed
  WFO and all fallback candidates failed earlier at SCREENING.

`WU9-WU13 implemented / WU14-WU17 partial / WU18 productively failed at WFO` — bounded Campaign now imports the independently reverified seven-day Fresh generation as scoped REPLAY without spawning another IS replay. Additive profile/gate/stage-run persistence and bounded producer argv are partially implemented. The real bounded WFO used the sealed 2x(3/1/1/1) geometry and failed honestly: both OOS folds had zero trades and `oos_profitable_count=0`, so the candidate is durably `CANDIDATE_REJECTED`; sensitivity/scenarios/latency/OOS/approval were not run.
@@
`WU9-WU13 implemented / WU14-WU17 partial / WU18 productively failed at WFO` — bounded Campaign now imports the independently reverified seven-day Fresh generation as scoped REPLAY without spawning another IS replay. Additive profile/gate/stage-run persistence and bounded producer argv are partially implemented. The real bounded WFO used the sealed 2x(3/1/1/1) geometry and failed honestly: both OOS folds had zero trades and `oos_profitable_count=0`, so the candidate is durably `CANDIDATE_REJECTED`; sensitivity/scenarios/latency/OOS/approval were not run.

### TDD Cycle Evidence

| Unit | RED | GREEN | REFACTOR |
|---|---|---|---|
| WU13 | Import failure for missing `BoundedReplayWitnessGate`; scoped replay assertion | Focused driver/service/CLI suite 21 passed | Fresh verification isolated in gate; full_is branch retained |
| WU14 | Stage CAS threat coverage incomplete | Additive schema + running/superseded/complete productive rows | Partial; task remains unchecked |
| WU15 | Approved-capital/producer argv REDs | Real WFO exact bounded argv completed | WFO verdict FAIL prevents later stages |

### Work Unit Evidence

| Unit | Focused test | Runtime harness | Rollback boundary |
|---|---|---|---|
| WU13 | `.venv-nautilus/python -m pytest test_paper_approval_driver.py test_strategy_approval_service.py test_strategy_approval_cli.py -q` → 21 passed | Current CRIBADO operation imported Fresh receipt `e66022...` and reached REPLAY_PASSED with no IS spawn | Bounded gate, bridge artifact-dir field, driver profile branch |
| WU14 partial | Same 21-test focused suite | Productive replay run COMPLETE; WFO attempt 1 SUPERSEDED and attempt 2 COMPLETE | Additive schema/store stage-run methods |
| WU15 partial | Exact argv assertions plus focused suite | Real WFO: 4 native fold artifacts; verdict FAIL | Bounded WFO/robustness argv branch |

## WU9-WU12 TDD Cycle Evidence

| Task | Test file | Layer | Safety net | RED | GREEN | TRIANGULATE | REFACTOR |
|---|---|---|---|---|---|---|---|
| 6.1-6.3 | `test_execution_economics.py`, `test_price_evidence.py`, `test_signal_observations.py` | unit + temp-Parquet integration | 28/28 baseline | missing modules/ledger prices failed collection/assertions | exact boundary, lot-zero, buffered floor, coverage/hash checks pass | pass/fail envelopes and mutation paths | shared Decimal authority used by native YAML |
| 7.1-7.2 | `test_fresh_window.py`, `test_p0_5_coordinator.py`, `test_codex_strategy_bundle.py` | unit + SQLite integration | prior coordinator/bundle tests green | absent selector/preflight callback failed | anchor/coverage, pre-SCREENING ordering, sealed generation pass | no-signal/no-coverage and bounded/default paths | exclusive-end adapter isolated at launch |
| 8.1-8.2 | `test_fresh_recovery_storage.py`, `test_p0_5_fresh_artifacts.py` | SQLite + filesystem integration | existing artifact suite green | missing generation/checkpoint APIs failed | CAS chain, partial refusal, supersession and artifact chain pass | mutation, generation binding and complete coverage | checkpoints contain progress only; recovery replays from start |
| 9.1-9.2 | `test_paper_approval_driver.py` | Campaign SQLite integration | existing eight-state hard-stop test green | bounded fields absent | typed receipt persists as evidence-only | bounded evidence cannot satisfy missing replay artifact; full profile rejects bounded receipt | default full-IS behavior unchanged |

### Focused verification

- `python -m pytest ...` (10 focused files): **79 passed**; only existing deprecation/aiosqlite teardown warnings.
- `test_entry_fidelity_fixes.py` included in the 78-pass run.
- New-file Ruff check/format: **all passed**. Changed-file fatal Ruff rules and `compileall`: **passed**.
- Broader legacy determinism test is environment-blocked at collection because `Settings` requires Binance credentials; no credentials were requested or fabricated.
- Productive WU13 was deliberately not claimed: no new real seven-day replay was executed in this apply batch.

## WU9-WU12 Work Unit Evidence

| Unit | Focused result | Runtime harness | Rollback boundary |
|---|---|---|---|
| WU9 | economics/price/ledger suites pass | temp Parquet envelope + independent re-derivation | `execution/economics.py`, `data/price_evidence.py`, ledger/native sizing edits |
| WU10 | selector/coordinator/bundle suites pass | preflight-before-screen ordering and bounded dispatch over temp SQLite | selector, bundle preflight, coordinator/runtime bounded adapter |
| WU11 | recovery/artifact suites pass | interrupted generation superseded; new generation starts at sealed beginning | schema v14, checkpoint APIs, runner/API checkpoint wiring |
| WU12 | Campaign driver suite passes | bounded evidence-only row plus unchanged full-IS replay requirement | `BoundedStageInputs`, bridge receipt plumbing |
