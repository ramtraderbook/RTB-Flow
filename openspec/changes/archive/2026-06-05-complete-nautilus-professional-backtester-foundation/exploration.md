# Exploration: Complete Nautilus Professional Backtester Foundation

**Date:** 2026-06-05
**Mode:** SDD interactive, artifacts in OpenSpec + Engram
**Scope:** foundation slice for completing NautilusTrader migration as a professional, deterministic, paper/live-faithful backtester.

---

## 1. Goal

Finish the NautilusTrader incorporation without relying on chat memory or ad-hoc fixes. The foundation slice must establish the durable truth, gates, and next implementation boundaries for a backtester that is:

- faithful to paper/live execution paths;
- deterministic across repeated runs;
- clear in UI/API about whether a result is screening, experimental, or validated;
- fast enough for strategy screening without confusing cache output with final edge proof;
- tested by explicit fidelity, performance, cache, API, and UI gates.

---

## 2. Current Truth Snapshot

### 2.1 What is already functional

| Area | Current state | Evidence |
|------|---------------|----------|
| Nautilus CLI | `scripts/run_backtest_nautilus.py` runs single-strategy precise backtests | `--info` shows 471 aggTrade days available, `2025-01-01 -> 2026-04-15` |
| Compat execution | `compat_fixed_slippage` runs via current simulator compatibility path | Smoke run succeeded, 1 trade, exit 0 |
| Native execution | `nautilus_trade_fill` runs through native order/fill event ledger | Smoke run succeeded, 1 trade, `native_fills_count=2`, exit 0 |
| Fidelity gates | Gates pass when run with Nautilus venv | `7 passed in 114.71s` with `.venv-nautilus` |
| API | Backtest API validates/runs advanced controls | `python -m pytest backend_nautilus/tests/test_api_backtest.py -q` -> 33 passed |
| UI route | `/nautilus` exists and uses `NautilusPanel` | `frontend/src/pages/NautilusPage.jsx` |
| Live monitor UI | `/nautilus/live` exists and reads snapshot WS/REST | `frontend/src/pages/NautilusLivePage.jsx`, `backend_nautilus/api/live_routes.py` |
| Advanced UI controls | UI exposes `executionMode`, `plannerMode`, `maxTicks`, cache flag, native flag | `frontend/src/components/nautilus/NautilusPanel.jsx` |
| CI data fixtures | Tiny fixture data exists for gates without local `data/` | `backend_nautilus/tests/fixtures/data/` |

### 2.2 What is not migration-complete

| Gap | Why it matters | Evidence |
|-----|----------------|----------|
| Native is not default | Final engine is not promoted as normal operating path | `BacktestConfig.execution_mode = "compat_fixed_slippage"`; CLI default same |
| Paper/live same-path incomplete | Paper still not proven equivalent to backtest native execution | `backend_nautilus/live/config.py` says no exec clients, paper mode via `TradeSimulator` |
| L2 fills not implemented | Scalping fill fidelity remains incomplete | `run_backtest_nautilus.py` hard-fails `nautilus_l2_fill` |
| Cache paths are confusing | `--use-nautilus-cache` and `--use-indicator-cache` coexist; canonical vs legacy not obvious in UI | CLI has both flags; API only appends `--use-indicator-cache` from `use_indicator_cache` |
| Cache may not be final-grade | `scripts/build_cache_nautilus.py` builds one end-of-day snapshot per day in current code, while professional screening likely needs bar-boundary event stream parity | Builder code captures a final daily `RegistrySnapshot`, despite docs describing 5m bar snapshots |
| Roadmap docs stale | Human/operator can make wrong decisions | `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` still lists Phase 1/2 as original gaps, despite archived changes |
| Gate summary poisoning | Wrong Python run can write failed summary and block native mode later | Observed: default `python scripts/run_fidelity_gates.py` failed on `ModuleNotFoundError: nautilus_trader`, wrote failed `fidelity_gates_summary.json`; deleting/overwriting fixed it |
| UI validation semantics stale | Older tasks expected native mode to require `allow_native_experimental`; current API auto-passes `--force-native` for `nautilus_trade_fill` | `backend_nautilus/api/backtest_routes.py` accepts native and appends `--force-native` |
| Frontend regression not fully automated | UI may render but lacks enough automated coverage for professional workflow | Existing task `nautilus-backtester-ui-advanced-controls` left manual visual check unchecked |

---

## 3. Important Existing Artifacts

| Artifact | Status | Notes |
|----------|--------|-------|
| `openspec/changes/archive/2026-06-03-nautilus-native-execution-cutover/` | Archived | Native event ledger, metrics, determinism tests; PASS with warnings |
| `openspec/changes/archive/2026-06-04-nautilus-fidelity-gates-ci-completion/` | Archived | Fidelity gate runner + CI/pre-push; PASS with warnings |
| `openspec/changes/archive/2026-06-05-nautilus-fidelity-ci-data-provisioning/` | Archived | Fixture data provisioning; PASS |
| `openspec/changes/optimize-nautilus-replay-performance/` | Active/partial | Improved startup/replay but performance smoke target not fully met |
| `openspec/changes/throttle-nautilus-registry-publications/` | Active/reverted | Prototype was correct but slower; do not revive blindly |
| `openspec/changes/nautilus-backtester-ui-advanced-controls/` | Active/mostly done | Backend/UI/tests done; manual frontend visual check still open |
| `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` | Stale | Must become source-of-truth again or point to new status matrix |
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | Partially current | Has native/cache notes, but UI/cache naming still needs clarification |
| `docs/MIGRACION_NAUTILUS.md` | Stale in places | Still says paper fills via TradeSimulator and older status; must be reconciled |

---

## 4. Upstream NautilusTrader Reference

The user provided the full upstream repository:

`https://github.com/nautechsystems/nautilus_trader`

This should be treated as authoritative reference for:

- BacktestEngine / SimulatedExchange patterns;
- TradingNode and live adapter execution paths;
- Binance execution/data clients;
- ParquetDataCatalog usage;
- fill models, latency models, L2/L3 data handling;
- safe transition from backtest to sandbox/live.

No code should be invented around Nautilus internals without first checking upstream docs/source/examples when the task touches these areas.

---

## 5. Foundation Slice Recommendation

The first approved SDD change should be deliberately small enough to finish and verify:

**Change ID:** `complete-nautilus-professional-backtester-foundation`

### Include now

1. **Truth/status docs**
   - Update roadmap and completion plan to match current code and archived SDD work.
   - Add an explicit professional-backtester status matrix.

2. **Gate summary hardening**
   - Add metadata to `fidelity_gates_summary.json`: Python executable, Python version, Nautilus import availability/version if possible, cwd, generated_at.
   - Make `run_backtest_nautilus.py get_gate_status()` ignore or downgrade summaries generated without `nautilus_trader` availability.
   - Add tests for wrong-env/stale-summary behavior.

3. **Execution/result classification clarity**
   - Normalize labels: `SCREENING`, `VALIDATED`, `EXPERIMENTAL`, `BLOCKED`.
   - Ensure metrics/API/UI expose this consistently.

4. **Cache naming/semantics audit**
   - Do not rewrite cache yet.
   - Clarify UI/API distinction between legacy cache bridge and Nautilus-native cache.
   - Decide next SDD change scope for cache consolidation.

5. **Benchmark baseline command set**
   - Add or document reproducible benchmark commands for fresh replay, native replay, cache path, and UI/API launches.

### Exclude now

- Paper/live execution rewrite.
- Testnet/real Binance execution.
- L2/depth fill model.
- Large cache architecture replacement.
- Changing default execution mode to native before foundation gates are hardened.

---

## 6. Candidate Requirements for Proposal/Spec

1. The system MUST not let a failed gate summary from a wrong Python environment block native mode as if it were a valid failed fidelity gate.
2. Every Nautilus backtest result MUST expose a clear result class: `SCREENING`, `VALIDATED`, `EXPERIMENTAL`, or `BLOCKED`.
3. Documentation MUST distinguish fresh Nautilus replay validation from cache-based screening.
4. UI MUST display execution mode, result class, gate status, actor plan status, and cache mode without ambiguous wording.
5. The foundation change MUST keep `compat_fixed_slippage` behavior backward-compatible.
6. The foundation change MUST preserve deterministic gates and must not introduce wall-clock decision leaks.

---

## 7. Risks

| Risk | Mitigation |
|------|------------|
| Scope creep into paper/live and L2 | Keep this slice foundation-only; create follow-up SDD changes |
| Cache confusion causes false edge confidence | Label cache outputs as `SCREENING` until fresh replay validates |
| Native promotion too early | Do not make native default until paper/replay parity is complete |
| Wrong-env gate summary blocks work again | Harden summary metadata and validation in this slice |
| UI claims stronger validation than backend guarantees | Backend should emit authoritative metadata; UI only renders it |
| Upstream Nautilus patterns missed | For later execution/live/L2 changes, explicitly inspect upstream repo examples/docs before design |

---

## 8. Verification Strategy for Foundation Slice

Minimum gates:

```bash
# API route behavior
python -m pytest backend_nautilus/tests/test_api_backtest.py -q

# Gate summary behavior (new tests expected)
python -m pytest backend_nautilus/tests/test_run_fidelity_gates.py backend_nautilus/tests/test_run_backtest_nautilus.py -q

# Nautilus fidelity gates with correct venv
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe scripts/run_fidelity_gates.py
```

Optional/manual UI smoke after implementation:

```bash
# Existing project instruction says do not build. Use dev/manual smoke only if user approves active servers.
# Open /nautilus and verify labels/advanced controls/status metadata render correctly.
```

---

## 9. Open Questions for Proposal

1. Should `nautilus_trade_fill` remain opt-in until paper/replay parity, or become UI-recommended but not default?
   - Recommendation: UI-recommended, not default yet.
2. Should cache UI expose both cache modes or only a single safe abstraction?
   - Recommendation: one UI label: `Use cache for screening`, backend decides safe path and reports actual cache source.
3. Should stale/wrong-env gate summaries be ignored (`untested`) or hard-failed?
   - Recommendation: treat as `untested` with warning, not `failed`, unless tests actually ran under a valid Nautilus environment.
4. Should this foundation change update active older SDD task files?
   - Recommendation: no; reference them as historical/partial and create a new source-of-truth status matrix.

---

## 10. Explore Verdict

Proceed to `proposal` for `complete-nautilus-professional-backtester-foundation`.

The first implementation slice should not touch paper/live internals or L2. It should make the system honest, auditable, and resistant to known operational mistakes before larger migration work continues.
