# Tasks: Codex Strategy to Paper Approval

## Review Workload Forecast

Estimate: 6,200\u20138,000 lines; strategy: `auto-chain`.

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: feature-branch-chain
400-line budget risk: High

### Terminal-Validation Work Units

| Unit | Goal / dependency | Focused test | Runtime harness | Rollback |
|---|---|---|---|---|
| WU34 | Evidence classifier; bounded path | `pytest backend_nautilus/tests/test_evidence_classifier.py` | real/injected/infra corpus | classifier |
| WU35 | Atomic terminal; 34 | `pytest backend_nautilus/tests/test_terminal_verdict_store.py` | conflicting-commit race | additive table |
| WU36 | Terminal guards; 35 | `pytest backend_nautilus/tests/test_terminal_guards.py` | terminal CLI probe | guard wiring |
| WU37 | History reconciliation; 34\u201336 | `pytest backend_nautilus/tests/test_terminal_history.py` | exhausted DB audit | reconciler |
| WU38 | Skill/docs; 36 | `pytest backend/tests/test_create_bitcoin_strategy_skill.py` | operator contract audit | skill/docs |
| WU39 | Productive verdict; 34\u201338 | prior suites | real candidate\u2192terminal | harness/evidence |
| WU40 | Delivery; 39 | repository gates | receipt audit | N/A process |

## Phase 1: Preserved and Superseded History

- [x] 1.1\u201310.2 Original persistence, admission, SCREENING/Fresh, economics, checkpoints, safety, replay witness.
- [x] 17.1\u201328.1 Historical fallback/revised contracts, ordinals, identities, approvals, canonical brief, and signal-role work remain compatible/readable.
- [ ] 11.1\u201316.4 Complete bounded Campaign stage CAS, real producers, typed gates, recovery, and productive single-candidate path.
- [x] 23.2, 28.2\u201330.2 **CANCELLED/SUPERSEDED:** no fallback delivery, revised admission, max4 search, or search-based verification after terminal-policy adoption.

## Phase 2: Evidence Classification and Atomic Terminal

- [ ] 31.1 **RED WU34:** classify allowlisted finalized/verified real producers as `PRODUCTIVE`; mocks, fixtures, injections, dry-runs as `INJECTED`; crashes, coverage/hash/verifier/binding failures as `INFRASTRUCTURE_ERROR`.
- [ ] 31.2 **GREEN WU34:** add `approval/evidence_classifier.py`; bind producer, argv, strategy/window/economics, cache, artifact, coverage, scope, and classification hashes.
- [ ] 32.1 **RED WU35:** test atomic approval/rejection, first-failing gate, same-receipt idempotency, conflicting verdict races, injected/infra refusal, and rollback on partial write.
- [ ] 32.2 **GREEN WU35:** add terminal table/operation columns in `campaign/schema.py`; implement sole `TerminalVerdictStore.commit()` transaction across Campaign/approval stores.

## Phase 3: Guards and Historical Reconciliation

- [ ] 33.1 **RED WU36:** after either terminal, refuse generation, substitution, allocation, fallback/revised admission, producer spawn, gate rerun, approval, mutation, and downstream dispatch; `resume/status` return receipt.
- [ ] 33.2 **GREEN WU36:** guard `approval/{service,paper_approval_driver}.py`, Campaign machine, CLI commands, coordinators, and adapters before writes/spawns.
- [ ] 34.1 **RED WU37:** test chronological earliest productive failure, tampered/nonproductive history, immutable later rows, same-binding infra recovery, and no candidate allocation.
- [ ] 34.2 **GREEN WU37:** add `approval/terminal_history.py`; reverify artifacts/transitions, seal earliest productive `PRODUCT_REJECTED`, otherwise append nonterminal infra receipt.

## Phase 4: Skill, Productive Audit, and Delivery

- [ ] 35.1 **RED WU38:** assert `skills/create-bitcoin-strategy/{SKILL.md,references/operator-contract.md}` defines honest dual terminals, same-binding recovery, no search/retry/launch recommendations, and evidence labels.
- [ ] 35.2 **GREEN WU38:** update skill, operator contract, CLI/status schemas, and audit output; retain legacy history reporting as non-authoritative.
- [ ] 36.1 **PRODUCTIVE WU39:** run one real bound candidate to first unchanged terminal; independently audit classification, evidence hashes, terminal row/receipt, immutable resume, and zero downstream calls.
- [ ] 36.2 Reconcile the existing exhausted database; prove earliest verified failure or exact infra recovery without extending its history.
- [ ] 37.1 **VERIFY WU40:** run focused suites, concurrency/classification oracle, lint/typecheck, vertical matrix, SDD verify; freeze and financial/fidelity review within budget.
- [ ] 37.2 Stage reviewed paths, conventional-commit units, push chain, integrate, archive specs against `origin/master`, then clean safely.
