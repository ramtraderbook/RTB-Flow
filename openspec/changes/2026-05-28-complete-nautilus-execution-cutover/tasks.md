# Tasks: Complete Nautilus Execution Cutover

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~900-1200 total across all units |
| 400-line budget risk | High |
| Chained PRs recommended | Yes |
| Suggested split | PR 1 → PR 2 → PR 3 → PR 4 |
| Delivery strategy | ask-always |
| Chain strategy | stacked-to-main |

**Decision needed before apply**: Yes
**Chained PRs recommended**: Yes
**Chain strategy**: stacked-to-main
**400-line budget risk**: High

---

## Work Units (PR Chain)

### PR/Unit 1 — Actor Planner completion + determinism foundation

**Goal**: Finish PR/Unit 3 open tasks; add determinism test for native path.

**Base branch**: `main`

- [x] 1.1 Write dependency manifest JSON into backtest result metadata (`ResultMetadata.actor_dependencies`) — file: `backend_nautilus/backtest/actor_planner.py`
- [x] 1.2 Add `test_actor_planner_parity.py`: full-plan vs dependency-plan produces identical signals for same YAML in compat mode
- [ ] 1.3 Add `test_determinism_nautilus_fill.py`: triple-run on 1d window with `nautilus_trade_fill` mode produces bit-exact trades/metrics (gate: PR 2 first)

**Verification commands**:
```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_actor_planner_parity.py -v
```

**Out of scope**: exit handling, order creation, L2, UI, cache.

---

### PR/Unit 2 — Nautilus-native execution path (merged PR/Units 4+5)

**Goal**: `YAMLSignalStrategy` converts signals → Nautilus orders; fills/PnL from Nautilus events; ExitManager drives all exit types via closing orders. Single coherent deliverable.

**Base branch**: `main` (stacked-to-main; after PR 1 merges)

- [x] 2.1 Add `execution_mode` to `BacktestConfig`: `compat_fixed_slippage` (default) | `nautilus_trade_fill` | `nautilus_l2_fill`. File: `backend_nautilus/backtest/config.py`
- [x] 2.2 Implement `nautilus_trade_fill` signal→order path in `YAMLSignalStrategy`: submit `MarketOrder` with deterministic qty from sizing; store signal→order ID correlation. File: `backend_nautilus/strategies/yaml_signal_strategy.py`
- [x] 2.3 Add `on_order_filled`, `on_position_opened`, `on_position_changed`, `on_position_closed` handlers; build trade/PnL from Nautilus events only. File: same as 2.2
- [x] 2.4 Convert ExitManager decisions to Nautilus closing orders in `nautilus_trade_fill` mode: TP1 partial (reduce-only), TP2/full close, SL close, trailing, max-hold, exit-condition, end-of-data force-close. Low-before-high-close ordering preserved. File: `backend_nautilus/strategies/yaml_signal_strategy.py` / `backend_nautilus/signals/exit_manager.py`
- [x] 2.5 Add `test_native_order_creation.py`: unit tests for sizing, order submission, client ID correlation
- [x] 2.6 Add `test_exit_lifecycle.py`: SL, TP1+TP2, low-first precedence, force close via Nautilus orders
- [x] 2.7 Add result metadata warning when `nautilus_trade_fill` mode is used (experimental label)
- [x] 2.8 Add `test_fill_order_correspondence.py`: every Nautilus fill references a strategy-submitted order; no orphan fills

**Verification commands**:
```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_native_order_creation.py backend_nautilus/tests/test_exit_lifecycle.py backend_nautilus/tests/test_fill_order_correspondence.py -v
```

**Out of scope**: L2 fill mode, live trading, UI wiring, indicator cache, performance benchmarks.

---

### PR/Unit 3 — Fidelity gates (PR/Unit 6)

**Goal**: Determinism gate, trade parity gate, no wall-clock gate. One green gate before declare partial completion.

**Base branch**: `main` (stacked-to-main; after PR 2 merges)

- [x] 3.1 Determinism triple-run: `test_determinism_nautilus_fill.py` (from PR 1) must pass ×3 on 1d window with `nautilus_trade_fill`
- [x] 3.2 Trade parity: `compat_fixed_slippage` mode matches `TradeSimulator` within tolerances (entry/exit ±1 bar, price ±0.01%, PnL ±0.1%, count exact). Fix `test_trade_parity.py` timeout if needed — split into per-day runs or increase timeout with reason
- [x] 3.3 No wall-clock gate: audit `process_trade_sync`, indicator modules, signal engine — no `time.monotonic()` or `datetime.now()` in decision paths; use `BaseIndicatorModule._now_ms()`
- [x] 3.4 Nautilus event sanity: `test_fill_order_correspondence.py` from PR 2 plus no overlapping opposing positions check
- [x] 3.5 Save `docs/FIDELITY_GATES_STATUS.md` with pass/fail for each gate + evidence references

**Verification commands**:
```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_trade_parity.py backend_nautilus/tests/test_no_wall_clock_backtest_paths.py backend_nautilus/tests/test_determinism_nautilus_fill.py backend_nautilus/tests/test_fill_order_correspondence.py -v
```

**Out of scope**: L2, indicator cache production hardening, performance benchmarks, live/paper.

---

### PR/Unit 4 — Indicator cache stabilization (deferred)

**Goal**: Incremental build, parity verification, cache key schema. After correctness gates green.

**Base branch**: `main` (stacked-to-main; after PR 3 merges)

- [ ] 4.1 Stabilize Nautilus catalog conversion workflow
- [ ] 4.2 Add cache key schema: date + symbol + code hash + actor plan hash + execution mode
- [ ] 4.3 Add `test_cache_parity.py`: cache vs fresh replay at 1e-10 tolerance; run on 3 representative days
- [ ] 4.4 Add cache invalidation on code hash change + warning
- [ ] 4.5 Add `test_incremental_build.py`: idempotent re-run, only missing dates built
- [ ] 4.6 Document cache invalidation and when safe to use

**Verification commands**:
```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_cache_parity.py backend_nautilus/tests/test_incremental_build.py -v
```

**Out of scope**: L2 fill mode, live trading, real-money execution.

---

## Phase Summary

| PR | Focus | Files touched | Estimated lines |
|----|-------|---------------|-----------------|
| PR 1 | Actor planner completion + determinism base | `actor_planner.py`, new tests | ~150 |
| PR 2 | Native execution path (entry + exit merged) | `config.py`, `yaml_signal_strategy.py`, `exit_manager.py`, new tests | ~400 |
| PR 3 | Fidelity gates | new tests + `docs/FIDELITY_GATES_STATUS.md` | ~200 |
| PR 4 | Indicator cache stabilization | `cache.py`, new tests + docs | ~250 |

Total: ~1000 lines. Chained PRs required. 400-line budget enforced per PR.

---

## Deferred to follow-up change

- L2 fill mode (`nautilus_l2_fill`) — requires depth history coverage audit
- Performance benchmarks (1d/4d/30d/100d) — after correctness gates green
- Live/paper trading path — after fidelity gates pass
- Physical removal of `backend/` legacy — out of scope for this change
- Módulo 3.2 full depth indicator port — deferred unless L2 scaffolding requires it

---

## Stop conditions

Stop and report instead of continuing if:

- Nautilus-native orders cannot reproduce deterministic fills on trade ticks.
- Actor planner drops a dependency that changes signals/trades.
- A test requires loosening tolerance to hide a real divergence.
- Hidden daemon state changes test behavior and cannot be isolated.
- Any change would require killing supervisor/backend/frontend without user approval.
- Trade parity gate times out after fixing — indicates deeper architectural issue.

---

## Notes on PR chain strategy

**stacked-to-main** chosen because:
- Each PR is independently verifyable before next begins.
- Rollback scope is minimal: one PR at a time.
- RTB-Flow's CI is not yet established; fast iteration favored.
- Feature branch chain adds unnecessary tracker PR overhead for 4 focused units.

If during implementation a PR exceeds 400 lines, split that PR before opening for review. Do not merge oversized PRs.
