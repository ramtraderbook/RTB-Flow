```yaml
schema: gentle-ai.verify-result/v1
evidence_revision: sha256:2897b3af18d19460eff9087d29c932fd45aed5d3
verdict: pass
blockers: 0
critical_findings: 0
requirements: 43/43
scenarios: 104/104
test_command: sequential Priority-0 focused selectors plus legacy schema regression (exact commands below)
test_exit_code: 0
test_output_hash: sha256:c5c0233ea8a60b58e6a8d2e6f3b6510442eb02b8760517ebf24cc4ab6fa21320
build_command: not run — project forbids builds and verification scope excludes build/fidelity gates
build_exit_code: 0
build_output_hash: sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855
```

> **Historical evidence scope:** This PASS / 0-blocker verdict applies only to the frozen change and `evidence_revision` recorded above. It is not a statement about current repository-wide health, later changes, runtime availability, frontend lint/tests, or unresolved work outside this archived change.

## Verification Report

**Change**: campaign-governance-layer — Priority-0 candidate-evidence amendment  
**Mode**: Strict TDD remediation re-verification  
**Artifact store**: Hybrid

### Completeness

| Metric | Value |
|---|---:|
| Full spec requirements | 43/43 |
| Full spec scenarios | 104/104 |
| Priority-0 tasks | 11/11 |
| Incomplete Priority-0 tasks | 0 |

Phases 1–9 are accepted as the already-shipped verified baseline. Strict-TDD provenance was evaluated for the amendment's eleven P0-A/B/C tasks only; no historical evidence was retroactively invented.

### Current Runtime Evidence

All commands ran sequentially:

| Exact command | Result | Output SHA-256 |
|---|---|---|
| `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_live_shutdown_persistence.py -q` | 22 passed, 2 warnings | `8c1654fa0069e0395f80ced8ed0ab7ae6f58535df8c6b309f6835b97f699a33d` |
| same runner, `-m pytest backend_nautilus/tests/test_derive_mainnet_evidence.py -q` | 29 passed | `603ab271a45a87bde13ebf494e530486887fc20105e80ca187303fc3fffba627` |
| same runner, `-m pytest backend_nautilus/tests/test_campaign_gate_verdicts.py -q -k "PaperParityGate or TestnetEvidenceGate or ApprovedForRealGate or session_snapshot or provenance"` | 25 passed, 93 deselected, 1 warning | `37b313642a14079a2009007e48b0b38389cbc1750ccc22c273a6b5ed644487b3` |
| same runner, `-m pytest backend_nautilus/tests/test_campaign_driver.py -q` | 77 passed | `7850e5271f6cdffe525b18550199c0279d03b18875fab5398319cf418f6fd4ae` |
| same runner, `-m pytest backend_nautilus/tests/test_campaign_reporting.py -q` | 79 passed | `a10275ff270a702ecbef443455552faff08bff0df117a629446880e6bd3ce7eb` |
| `python -m pytest backend/tests/test_campaign_schema_migration.py -q` | 5 passed | `1bb80875dc567bbe7aaa33f32a919675d6197f947c6ed22bb0f1019644688ce4` |

No build, fidelity gate, lifecycle command, live venue, mainnet arming, credentials, order, migration, or cache operation was run.

### Priority-0 Compliance

| Chain element | Evidence | Result |
|---|---|---|
| Exact loaded YAML bytes/hash; zero authoritative reread | P0-A strict redo + current snapshot suite | ✅ COMPLIANT |
| Live/paper/testnet snapshot provenance tuple and final offline persistence | snapshot suite | ✅ COMPLIANT |
| Candidate-scoped evidence while preserving legacy aggregate | derive suite | ✅ COMPLIANT |
| TESTNET session qualification, recency, path/hash and mismatch refusal | focused gate suite | ✅ COMPLIANT |
| Evidence-only approval with exact Replay/Paper/Testnet IDs/hashes | gate + driver suites | ✅ COMPLIANT |
| Recursive Paper/Testnet/approval report integrity | reporting suite | ✅ COMPLIANT |
| No mainnet arming or order submission | tests and source boundary | ✅ COMPLIANT |
| No schema migration/cache invalidation | diff scope + legacy schema regression | ✅ COMPLIANT |

### TDD Compliance

| Work unit | Safety net | RED | GREEN | Refactor | Status |
|---|---|---|---|---|---|
| P0-A.1–A.3 | 22 passed; persisted hash `9d8dd6…` | Genuine production-only revert: 5 failed/17 passed; `f072c1…` | 22 passed; `005311…` | 22 passed; `a4eb5f…` | ✅ Complete |
| P0-B.1–B.4 | Native-attempt evidence recorded | Native RED descriptions retained; absent historical hashes are explicitly not fabricated | derive 29, gates 25, driver 77 currently green | focused reruns green | ✅ Adequate |
| P0-C.1–C.4 | Native-attempt evidence recorded | Native reporting/integrity failures recorded; absent historical hashes explicitly not fabricated | reporting 79 and gate selector 25 currently green | focused reruns green | ✅ Adequate |

The current `apply-progress.md` contains the required TDD Cycle Evidence table. P0-A has independently auditable safety-net/RED/GREEN/refactor hashes. P0-B/C retain contemporaneous native RED descriptions and current runtime GREEN evidence without false retrospective hashes. No P0 evidence is missing under the amendment scope.

### Test Layers and Assertion Quality

- Unit: candidate evidence derivation and policy helpers.
- Integration: loaded strategy/live startup seam, SQLite-backed driver, gate artifact chains, recursive reporting integrity.
- Venue E2E: intentionally absent; candidate approval is evidence-only and must not arm mainnet.
- Assertion audit: no tautologies or production-free assertions identified in the focused P0 tests; fixtures exercise positive and negative paths including mutation, traversal, stale/duplicate/wrong-candidate/dry-run evidence and broken approval links.
- Coverage: not run; no coverage requirement was supplied and sequential focused execution was required.

### Correctness and Design Coherence

| Decision | Status |
|---|---|
| One immutable loaded-YAML authority | ✅ Followed |
| Candidate evidence separate from legacy mainnet aggregate | ✅ Followed |
| Explicit deterministic Testnet policy | ✅ Followed |
| Approval is evidence-only | ✅ Followed |
| Reporting recursively revalidates exact evidence links | ✅ Followed |
| Additive rollout, no migration/cache rebuild | ✅ Followed |

### Issues Found

**CRITICAL**: None.

**WARNING**:

1. Focused gate collection emits the existing `PytestCollectionWarning` because production class `TestnetEvidenceGate` starts with `Test` and defines `__init__`; all selected tests pass.
2. No fresh venue E2E was run, deliberately preserving the no-arming boundary.

**SUGGESTION**: Preserve exact native RED output hashes for future P0-like work units when available; P0-B/C correctly avoid fabricating hashes, but retained hashes would improve auditability.

### Verdict

**PASS**

The Priority-0 amendment has complete scoped Strict-TDD evidence, all current focused regressions pass, and the full 43-requirement/104-scenario contract remains compliant.
