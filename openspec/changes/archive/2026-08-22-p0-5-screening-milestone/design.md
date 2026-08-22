# Design: P0-5 Screening-Bounded Generator Milestone

## Technical Approach

Keep orchestration beside existing Generator admission, SQLite, and iteration in `backend/`; keep fresh classification canonical in `backend_nautilus/`. The coordinator ends at a verification port; signal/fill semantics remain unchanged.

## Architecture Decisions

| Decision | Choice | Rejected | Rationale |
|---|---|---|---|
| Admission | Server maps milestone body plus defaults/catalog to `StrategyRequest`, then seals | Client request; second LLM | Callers cannot omit authority; prose never sets economics |
| State | Additive SQLite v13 tables, append-only evidence, state-version CAS | UI state; `fitness_json` mutation | Restart-safe, auditable, idempotent |
| Priority | `ScreeningEvidence` key: eligible, cleanliness, coverage, signal count, diversity fingerprint, strategy identity | `FitnessEvaluator` score | Financial estimates cannot influence membership/order |
| Fresh authority | Versioned manifest and atomic completion verified from disk | `_RUNS`; UI promotion | Survives restart; independently verifiable |
| Units | Canonical binding uses capital e8 integer and fraction-rate ppb integers | Float equality; mixed percent/fraction | Exact comparison across current APIs |
| Safety | Coordinator exposes no downstream port/import | Campaign reuse | Makes the MVP boundary structural, not conventional |

## Data Model and Contracts

Migration v13 adds:

- `generator_milestones(run_id PK, state, state_version, next_rank, shortlist_sha256, validated_candidate_id, lease_owner, lease_until, terminal_reason)`.
- `screening_shortlist(run_id, rank, strategy_id, yaml_sha256, evidence_json, priority_key_json, PK(run_id,rank), UNIQUE(run_id,strategy_id))`.
- `fresh_validation_attempts(attempt_id PK, run_id, rank, attempt_no, status, expected_binding_json, nautilus_run_id, artifact_dir, receipt_json, receipt_sha256, timestamps, UNIQUE(run_id,rank,attempt_no))`.
- `validated_candidates(candidate_id PK, run_id UNIQUE, strategy_id, attempt_id UNIQUE, status CHECK status='VALIDATED', receipt_sha256, created_at)`.

New `POST /api/generator/llm/milestones` accepts brief and Generator controls, never `strategy_request`; existing manual endpoints remain separate. The assembler stores exact instruction, trimmed brief, validated controls, catalog-supported modules, automatic mode, and run-derived idempotency. Generator fee fractions are direct; `slippage_pct` and fresh fee percentages divide by 100 before ppb conversion. Non-representable values fail.

Fresh directories contain canonical request, YAML, manifest, metrics, fidelity artifacts, and atomically renamed completion JSON. Receipts hash bindings and artifacts; `_RUNS` is observability only.

`expected_binding_json` fixes schema, intent/run/strategy identities, YAML hash, dates, normalized economics, `cache_mode=none`, execution/planner modes, and fidelity-gate hash.

## Sequence

```mermaid
sequenceDiagram
  Client->>Generator API: POST NL + controls
  Generator API->>SQLite: intent + milestone (atomic)
  Coordinator->>Iterator: generate distinct YAMLs
  Iterator->>Nautilus worker: semantic-valid candidates
  Nautilus worker->>SQLite: SCREENING evidence
  Coordinator->>SQLite: immutable shortlist
  loop ordered candidates
    Coordinator->>Fresh service: bound no-cache native run
    Fresh service-->>Artifacts: manifest + completion
    Coordinator->>Verifier: read artifacts, verify binding
    Verifier->>SQLite: receipt + CAS outcome
  end
  Coordinator-->>Client: VALIDATED or exhausted
```

## Composition and File Changes

| Path | Change |
|---|---|
| `backend/api/generator_routes.py`, `backend/main.py` | Milestone start/status and lifespan recovery composition |
| `backend/generator/strategy_intent.py`, new `request_assembler.py` | Server assembly and canonical binding |
| `backend/generator/storage.py` | v13 schema, transactions, leases, CAS |
| new `backend/generator/milestone_coordinator.py`, `screening_priority.py` | Recovery state machine and safe ranking |
| `backend/generator/llm_designer/iterator.py` | Stop/feedback on semantic and screening evidence, never finance |
| `backend_nautilus/generator/nautilus_batch_worker.py` | Emit cleanliness, coverage, entry-signal count |
| `backend_nautilus/api/backtest_routes.py`, new `fresh_run_artifacts.py` | Durable manifest/completion and artifact verifier |
| `frontend/src/hooks/useGenerator.ts`, Generator components; `scripts/llm_generator.py` | Submit/observe server lifecycle; render persisted shortlist |

## Error, Concurrency, and Restart

`BEGIN IMMEDIATE`, leases, and `state_version` CAS allow one owner. Wall-clock serves only operations, never rank/replay. Recovery first reconciles completion; live processes are observed, never relaunched; unverifiable PID identity fails closed. Corrupt bindings reject candidates. Bounded infrastructure retries append attempts before advancing. Receipt, candidate, and `VALIDATED` commit atomically; CAS losers reload. Exhaustion terminates without downstream calls.

## Productive Feasibility Matrix

| Requirement | Producer | Persistence | Verifier | Proof |
|---|---|---|---|---|
| NL intent | API assembler | intent + milestone | hash reload | real SQLite API test |
| YAML/semantics | provider + iterator | iterations/strategies | semantic + canonical loader | injected provider; real-provider smoke labelled |
| SCREENING | Nautilus worker | strategy/evidence | integrity checks | real cache smoke |
| Shortlist | coordinator | immutable rows/hash | recomputed key/hash | restart determinism oracle |
| Fresh | canonical subprocess | artifacts + attempts | disk verifier | real aggTrades smoke |
| VALIDATED | coordinator CAS | receipt/candidate | binding re-read | restart/concurrency integration |
| Boundary | coordinator | rejected audit | dependency/call spy | zero-call test |

## Testing Strategy

Unit RED tests cover assembly, units, finance invariance, ties, and tampering. SQLite integration covers migration, admission, leases, CAS, restart, sequence, exhaustion, and duplicate completion. Productive smoke uses real cache/aggTrades and canonical subprocess; seam and provider evidence remain separate. Repeated hashes prove fidelity without wall-clock leakage.

## Threat Matrix

| Boundary | Applicability | Safe/failure behavior and RED test |
|---|---|---|
| Documentation-like paths | N/A | No executable classification |
| Git repository selection | N/A | No Git operations |
| Commit state | N/A | No Git operations |
| Push state | N/A | No Git operations |
| PR commands | N/A | No PR automation |
| Nautilus subprocess/artifacts | Applicable | Fixed argv/interpreter/cwd and server-owned result root; reject traversal, shell metacharacters, PID mismatch, symlink escape, partial/tampered artifacts; RED tests cover each |

## Migration / Rollout

Apply additive v13 idempotently, backfill no legacy rows, and gate only the new milestone endpoint. Rollback disables it while retaining readable evidence and manual flows.

## Open Questions

None.
