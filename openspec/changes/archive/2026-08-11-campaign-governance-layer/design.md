# Design Delta: Priority-0 Candidate Evidence Chain

## Technical Approach and Scope Reconciliation

Close the documented provenance prerequisite without changing trading, fills, indicators, or mainnet arming. The additive/read-only proposal also recorded that paper/testnet artifacts lacked candidate/YAML binding (`proposal.md:128-130,219-220`). Priority-0 now requires it, so the smallest amendment stamps identity in the existing session producer and derives candidate evidence from those snapshots. This completes the campaign capability; it does not replace repository smoke or `logs/mainnet_evidence.json`.

## Architecture Decisions

| Decision | Choice and rationale |
|---|---|
| One loaded YAML authority | Add immutable `LoadedStrategy {strategies, raw_bytes, sha256, file_stem, yaml_name}` in `strategy_loader.py`. The live runner reads once and parses those bytes; later path reads are never authoritative. |
| Minimal consumer churn | Add optional keyword-only preloaded inputs, retaining path fallbacks outside live. `_check_live_feed_coverage`/`_layering_actor_needed` use `LoadedStrategy.strategies` (`run_live_nautilus.py:753-800,903-947`); receipt checks use its SHA-256 instead of `_sha256_file` (`:198-310,478-530`); strict preflight validates it; `YAMLSignalStrategyConfig.preloaded_strategies` prevents the `on_start` reread at `yaml_signal_strategy.py:607-612`. |
| Campaign launch identity | Add paired optional `--campaign-id`/`--candidate-id`; verify ownership and minted hash through `CampaignStore` before `node.run()`. Unbound sessions remain monitorable but ineligible. |
| Separate candidate evidence | Add independent candidate output to `derive_mainnet_evidence.py`, preserving current mainnet output (`_derive_entry:132-221`). Retain snapshot path/hash and the provenance tuple. |
| Deterministic policy | `TestnetEvidencePolicy(min_sessions, max_age_days)` has no defaults. Recency uses `GateContext.now_ms`, distinct session IDs, and inclusive `[now_ms-days×86400000, now_ms]`. |
| Approval is evidence only | `ApprovedForRealGate` links exact Replay/Paper/Testnet gate-result IDs and hashes. It never imports arming functions, changes environment, launches mainnet, or submits orders. |

## Data Flow

```text
YAML bytes ── parse+hash once ──> LoadedStrategy ──> all startup consumers
 minted row ── verify tuple ─────────────────────────> snapshot.json
 Replay PASS ──> Paper PASS ──> candidate testnet artifact ──> Testnet PASS
      └──────────── exact evidence IDs + tuple ───────────────> APPROVED_FOR_REAL
```

`_PublisherThread` stamps `campaign_id`, `candidate_id`, existing `strategy`, and `strategy_yaml_sha256` on every snapshot, including final offline persistence (`run_live_nautilus.py:2737-2803,3374-3417,3525-3538`).

`TestnetEvidenceGate` counts only offline TESTNET, enabled, non-dry-run sessions with a CLOSED trade, matching tuple, and recency. For each reference it constrains the path beneath the sessions root, reads once, verifies SHA-256 against `snapshot_sha256`, then parses those bytes. Invalid evidence contributes zero; insufficient proof is `INCONCLUSIVE`. PnL is diagnostic.

## Reporting Integrity Seam

Extend `campaign/reporting.py` instead of trusting stored PASS rows (`_recompute_verdict:260-524`; `build_candidate_status_report:630-748`):

- **Paper:** persist replay/snapshot paths, hashes, and tuple; re-hash both and re-derive structural parity. Drift raises `ReportIntegrityError`.
- **Testnet:** re-hash the candidate artifact and every snapshot; reapply provenance, distinctness, recency, and persisted policy.
- **Approved for real:** resolve exact referenced Replay/Paper/Testnet row IDs, require PASS, one tuple, and successful integrity checks. Never substitute latest rows.

Call `_verify_candidate_evidence_chain(store, ...)` before `_recompute_verdict`; set `integrity_checked=True` only after artifact and link verification.

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/signals/{strategy_loader.py,yaml_signal_strategy.py}` | Modify | Single-read strategy seam |
| `scripts/run_live_nautilus.py` | Modify | Reuse loaded object; stamp provenance |
| `scripts/derive_mainnet_evidence.py` | Modify | Separate candidate evidence output |
| `backend_nautilus/campaign/gates/live_gates.py` | Modify | Harden Paper; implement Testnet/approval |
| `backend_nautilus/campaign/{driver.py,contracts.py,reporting.py}` | Modify | Policy wiring, dispatch, integrity re-derivation |
| `backend_nautilus/tests/test_{live_shutdown_persistence,derive_mainnet_evidence,campaign_gate_verdicts,campaign_driver,campaign_reporting}.py` | Modify | RED coverage |

## Testing Strategy

- Exact-byte tests mutate the YAML after loading and prove every consumer and snapshot retains the original object/hash; spies prove zero live-path rereads.
- Gate tests cover snapshot hash mismatch, traversal, old snapshots, dry-run/stale/duplicate/wrong candidate, and exact recency/minimum boundaries.
- Reporting tests mutate Paper/Testnet files after PASS, swap latest rows, break approval references, and require `ReportIntegrityError`; a complete chain renders without touching mainnet state.

## Threat Matrix

| Boundary | Applicability | Response / RED test |
|---|---|---|
| Documentation-like paths | N/A — no executable classification | — |
| Git repository selection | N/A — no Git operations | — |
| Commit state | N/A — no index operations | — |
| Push state | N/A — no push operations | — |
| PR commands | N/A — no PR automation | — |
| Process integration | Applicable | Validate paired campaign identity before `node.run()`; constrain referenced snapshots to the sessions root and re-hash before use. Local artifacts are not signatures; privileged filesystem writers remain trusted. |

## Migration / Rollout

No data migration or cache rebuild. Old snapshots remain monitorable but promotion-ineligible (`INCONCLUSIVE`, never false PASS). Rollback restores path-based optional fallbacks and fail-closed Testnet; tables, trading configuration, and mainnet arming remain unchanged.

## Open Questions

None.
