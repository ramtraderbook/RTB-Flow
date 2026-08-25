# Design: Codex Strategy to Paper Approval

## Technical Approach

Treat this as product-path validation, not candidate search. One content-bound candidate follows the existing provider-free bundle, P0-5, Fresh, and bounded Campaign. A new terminal authority atomically records the first productive outcome: `APPROVED_FOR_PAPER` only after the unchanged final gate passes, otherwise `PRODUCT_REJECTED` at the first unchanged gate `FAIL`. Process, verification, data, or code failures stay nonterminal and resume only the same hashes. Both product outcomes complete the engineering objective and launch nothing.

## Architecture Decisions

| Choice | Rationale | Rejected |
|---|---|---|
| `TerminalVerdictStore.commit()` is the sole terminal writer and shares the Campaign SQLite transaction. It consumes an independently verified `GateResult`, inserts the terminal receipt, updates the operation, and seals candidate/operation in one commit. | No gap can leave a rejection recorded but still searchable. | Driver-side state inference after separate writes. |
| `EvidenceClassifier` emits `PRODUCTIVE`, `INJECTED`, or `INFRASTRUCTURE_ERROR`. Only `PRODUCTIVE` may reach the terminal writer. | Fixtures prove code paths, not product outcomes. | Trusting directory presence, exit code, or caller labels. |
| Terminal guards run before every command, allocation, producer spawn, gate evaluation, approval, or downstream adapter. `resume`/`status` return the immutable receipt; mutating commands fail without writes. | The first honest outcome ends search. | Fallback, revised-round, or gate retries after a verdict. |
| Nonterminal recovery retains candidate, YAML, brief, economics, windows, profile, stage plan, and input hashes exactly. Completed verified stages are reused; interrupted Fresh creates a generation over the same sealed window; a failed producer stage reruns its same input. | Fixes infrastructure without changing the product question. | Candidate substitution or evidence fabrication. |

## Flow

```text
Codex bundle -> StrategyIntent -> semantic/economics -> cached SCREENING
 -> shortlist -> cache-free Fresh -> bounded Campaign gates
        gate PASS -> next unchanged gate
        productive gate FAIL -> PRODUCT_REJECTED + terminal seal
        infra/code/verification failure -> error receipt -> same-binding resume
        final approval PASS -> APPROVED_FOR_PAPER + terminal seal
terminal resume -> receipt only; downstream_calls=0
```

Fresh remains `screening-signal-trailing-7d/v1`, cache-free, native, and fully replayed after interruption; daily checkpoints are observational. Campaign reuses its verified witness for REPLAY, then runs real WFO `k=2,is=3,oos=1,purge=1,embargo=1,optimize=false`, sensitivity seed 42/1000, cache-free scenarios/latency, and leading-seven-day one-look OOS. Existing gate thresholds and verdict semantics do not change.

## Evidence and Terminal Contract

`PRODUCTIVE` requires an allowlisted real producer, exact argv/strategy/window/economics hashes, expected cache mode, successful artifact finalization, independent content/coverage verification, and no mock, fixture, injection, or dry-run marker. `INJECTED` is persisted for tests but cannot transition product state. `INFRASTRUCTURE_ERROR` covers subprocess failure, missing/corrupt evidence, raw-coverage gaps, verifier exceptions, code defects, and stale/conflicting bindings; it appends an error receipt with stage/input hashes and no domain verdict.

Add `strategy_approval_terminal_verdicts(operation_id PRIMARY KEY,candidate_id,verdict,rejecting_gate_id,gate_result_id,evidence_sha256,yaml_sha256,brief_sha256,windows_sha256,economics_sha256,evidence_profile,terminal_at_ms,downstream_calls,receipt_sha256)` and additive operation columns `terminal_receipt_sha256`, `terminal_at_ms`. The canonical receipt includes all columns, stage scope, producer/cache metadata, `full_is_performance_claim=false` for bounded evidence, and literal `downstream_calls=0`. A uniqueness constraint plus CAS makes same-receipt retries idempotent and conflicting verdicts impossible.

## Existing Exhausted History

Migration never reopens or extends a round. For the current exhausted operation, `TerminalHistoryReconciler` traverses original/fallback/revised candidate gate rows chronologically, re-verifies artifacts and transition links, and seals the earliest `PRODUCTIVE` `FAIL` as `PRODUCT_REJECTED`. Later search artifacts remain append-only history but cannot influence or replace that verdict. If no failure can be productively verified, it records `INFRASTRUCTURE_ERROR` and permits recovery only for the already bound candidate/stage; no new candidate is allocated.

`fallback_bundle.py`, `fallback_coordinator.py`, `governed_brief.py`, `revised_round_bundle.py`, related tables, and their readers remain for database and import compatibility. They are not deleted or rewritten. After terminalization, `fallback-admit`, `revised-admit`, allocation APIs, and coordinator entrypoints are guarded and unreachable for productive orchestration. Existing rows remain reportable as historical, non-authoritative search attempts.

## Files and Vertical Feasibility

Modify `approval/{contracts,service,store,paper_approval_driver}.py`, `campaign/{schema,store,machine}.py`, `scripts/run_codex_strategy_approval.py`, and the Codex skill; add `approval/{evidence_classifier,terminal_history}.py`. Producers remain Generator/Nautilus/Campaign; shared SQLite persists; artifact verifiers independently verify; integration and productive tests observe the terminal row and process-spawn spy.

## Testing

Strict TDD covers productive/injected/infra classification, atomic PASS/FAIL sealing, conflicting verdict races, first-failure ordering, same-binding recovery, Fresh replay generations, terminal guards on every command, exhausted-history reconciliation, fallback/revised compatibility, unchanged gates, bounded/full-IS typing, immutable resume, and structural/runtime zero downstream calls. Productive E2E is successful with either honest terminal verdict.

## Threat Matrix

| Boundary | Applicability / safe failure / RED test |
|---|---|
| Documentation-like paths | Applicable: fixed `.py` allowlist; reject executable docs. |
| Git repository selection | N/A: no Git selector. |
| Commit state | N/A: no commit operation. |
| Push state | N/A: no push operation. |
| PR commands | N/A: no PR automation. |
| Argv/TOCTOU/downstream | Applicable: arrays and pre-use hashes; mutation, duplicate-spawn, post-terminal work, and zero-launch RED tests. |

## Migration / Rollback

All DDL is additive; no historical row is deleted or relabeled. Rollback disables orchestration and leaves P0-5 at `VALIDATED`; terminal receipts remain readable and authoritative. `full_is` contracts remain compatible.

## Open Questions

None.
