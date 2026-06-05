# Proposal: Nautilus Fidelity Gates & CI Completion

## Intent

Phase 2 of the Nautilus roadmap has partial gates (determinism x3, per-indicator wall-clock tests, native event lifecycle) but lacks a unified wall-clock leak detector, signal parity gate, and CI/pre-commit blocker wiring. Without these, new contributors can introduce wall-clock leaks or actor planner regressions silently. This change hardens the remaining Phase 2 gates before cache/performance work (Phase 3).

## Scope

### In Scope
- Unified wall-clock leak detector (AST scan + monkeypatch) as a single pytest gate covering signals/, indicators/, backtest/ paths
- Signal parity gate: dependency-plan vs full-plan produces identical signals for representative strategies
- Gate wiring: pre-commit config + GitHub Actions CI workflow running gates as blockers
- Spec wording alignment: reconcile warning+allow semantics in execution spec vs hard-reject in fidelity spec

### Out of Scope
- Cache consolidation (Phase 3)
- Paper/live same-path replay (Phase 4)
- L2/depth fill modeling (Phase 5)
- Performance benchmarks or optimization
- New indicator development

## Capabilities

### New Capabilities

None — all gates reference existing spec requirements.

### Modified Capabilities
- `fidelity`: Add unified wall-clock leak detector requirement (consolidates per-indicator tests into one gate); add signal parity gate requirement (dependency-plan vs full-plan equivalence)
- `execution`: Align wording on experimental mode guardrails — clarify when `nautilus_trade_fill` transitions from warning+allow to hard-reject (gate pass = no warning, gate fail = reject)

## Approach

**PR 1 — Wall-clock leak detector (~150 lines)**
- Extend `test_no_wall_clock_backtest_paths.py` to cover signal decision paths (yaml_signal_strategy.py evaluate, market_mode, context_evaluator, trigger_evaluator) and backtest/replay paths
- Add monkeypatch-based runtime gate: run a bounded backtest with `time.time`/`datetime.now` patched to raise; assert no exception
- Consolidate allowlist from existing per-indicator tests into one authoritative list

**PR 2 — Signal parity gate (~120 lines)**
- New test `test_signal_parity_gate.py`: run diagnostic strategy with dependency-plan and full-plan on same bounded data
- Assert signal lists (type, timestamp, convergence score) are identical
- Assert missing-dependency detection raises before replay starts

**PR 3 — Gate wiring + spec alignment (~100 lines)**
- Create `.pre-commit-config.yaml` with `pytest -k "wall_clock or determinism or signal_parity"` as pre-push hook
- Create `.github/workflows/fidelity-gates.yml` running gates on PR to master
- Update fidelity/execution spec wording: clarify that gate pass removes experimental warning, gate fail triggers hard-reject

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/tests/test_no_wall_clock_backtest_paths.py` | Modified | Extend allowlist, add signal paths |
| `backend_nautilus/tests/test_signal_parity_gate.py` | New | Signal parity gate test |
| `.pre-commit-config.yaml` | New | Pre-push hook for fidelity gates |
| `.github/workflows/fidelity-gates.yml` | New | CI blocker workflow |
| `openspec/specs/fidelity/spec.md` | Modified | Wording alignment |
| `openspec/specs/execution/spec.md` | Modified | Guardrail wording alignment |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| Monkeypatch gate slows CI (>30s) | Low | Use bounded data (50k ticks max) |
| Allowlist grows unwieldy | Med | Document each exception with reason; review quarterly |
| Signal parity test needs real data | Low | Use synthetic bounded data + diagnostic strategy |

## Rollback Plan

Each PR is independent. Revert individual PRs without affecting others. Pre-commit/CI config removal is a single file delete.

## Dependencies

- Phase 1 archived (`nautilus-native-execution-cutover`) — prerequisite met
- Existing determinism x3 tests in `test_backtest_determinism.py` — no changes needed

## Success Criteria

- [ ] `pytest -k "wall_clock"` passes with zero violations outside allowlist
- [ ] `pytest -k "signal_parity"` passes: dependency-plan ≡ full-plan signals
- [ ] `pytest -k "determinism"` continues passing (no regression)
- [ ] CI workflow blocks PR when any gate fails
- [ ] Spec wording: experimental mode = warning when gates untested, hard-reject when gates tested-and-failed
