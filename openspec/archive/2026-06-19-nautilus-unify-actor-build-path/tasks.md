# Tasks: nautilus-unify-actor-build-path

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~140 (PR1 ~30 + PR2 ~110) |
| 400-line budget risk | Low |
| Chained PRs recommended | Yes (pre-planned: 2-PR stacked-to-main) |
| Suggested split | PR1 (test gate) → PR2 (structural + test adapt) |
| Delivery strategy | auto-chain |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Branch |
|------|------|-----------|--------|
| 1 | Install S2 CI gate (test-only, ~30 lines) | PR1 | `test/nautilus-actor-order-live-gate` (base: master) |
| 2 | Canonical builder extension + thin wrapper + test adapt (~110 lines) | PR2 | `refactor/nautilus-unify-live-actor-builder` (base: PR1) |

---

## PR1 — Phase 1: S2 Test Gate

**File**: `backend_nautilus/tests/test_actor_order_c1.py` only (R1.6).  
**Gate**: `.venv-nautilus python -m pytest backend_nautilus/tests/test_actor_order_c1.py`

- [ ] 1.1 Add `test_actors_list_subsequence_matches_full_actor_order`. Body step 1: `source = RUN_LIVE.read_text(encoding="utf-8")`; call `_extract_list_body(source, "actors_list")` → comma-split into ordered var names. **Spec**: R1.2.
- [ ] 1.2 Build var→class map: `re.findall(r'(?m)^\s*(\w+)\s*=\s*(\w+Actor)\s*\(', source)` → `dict`. Assert every extracted var resolves (fail loud with unresolved var). **Spec**: R1.3; ADR-3 (prevents false-green — S1 regex returns `[]` on instance-var bodies).
- [ ] 1.3 `live_class_order = [varmap[v] for v in ordered_vars]`; assert `live_class_order == list(FULL_ACTOR_ORDER)` (exact equality, not subsequence — live always builds all 19, ADR-2). Failure message shows both lists + first divergence (symmetric with S1). **Spec**: R1.4, R1.5.
- [ ] 1.4 Run gate: confirm S2 green on current `run_live_nautilus.py`; confirm S1, T1.9-T1.12 remain green. **Spec**: R1.7, INV-5.

---

## PR2 — Phase 2: Canonical Builder Extension

**Files**: `engine_runner.py`, `run_live_nautilus.py`, `test_actor_order_c1.py` (ADR-7).  
**Gate**: all five test files listed below.

- [ ] 2.1 `backend_nautilus/backtest/engine_runner.py` — add `execution_mode: str | None = None` to `build_raw_actors_and_strategy` (~line 793). Replace inline `getattr(backtest_config, "execution_mode", …)` with `exec_mode = execution_mode if execution_mode is not None else getattr(backtest_config, "execution_mode", "compat_fixed_slippage")`. Backtest callers pass nothing → None → getattr → byte-identical. **Spec**: R2.2; ADR-4; closes silent live exec-mode regression.
- [ ] 2.2 Same function, `OITrackerActor` instantiation (~line 860): change arg to `date_from_ms=(0 if live_mode else replay_start_ms)`. Add inline comment: "live seeds all OI history for warmup; backtest seeds from replay start." **Spec**: R2.1, INV-4; ADR-5.
- [ ] 2.3 `scripts/run_live_nautilus.py`, `_build_actors_and_strategy` (~lines 1471-1588): DELETE per-actor instantiation block + `actors_list` literal (~120 lines). Replace with ~10-line wrapper body calling `build_raw_actors_and_strategy(registry=registry, data_dir=data_dir, instrument_id=instrument_id, replay_start_ms=now_ms, strategies_dir=strategies_dir, backtest_config=sim_config, live_mode=live_mode, verbose=verbose, actor_plan=None, execution_mode=execution_mode)`. Keep function signature unchanged (call site 1038 untouched). **Spec**: R2.3; ADR-1.
- [ ] 2.4 **SAME COMMIT as 2.3** — `test_actor_order_c1.py`, transform S2 test: drop "parse actors_list + exact equality" assertion; replace with delegation assertion — inspect `_build_actors_and_strategy` source body for a call to `build_raw_actors_and_strategy(` containing `live_mode=True` and `actor_plan=None`. **Spec**: S2.6; ADR-7 (prevents chain going red when actors_list literal is deleted).
- [ ] 2.5 **SAME COMMIT as 2.3** — same test file, transform/remove T1.12 (`footprint < level_rej` ordering in live list). Ordering now guaranteed by S1 on canonical `actor_factories`; remove T1.12 or repoint to delegation assertion with a comment citing S1+T1.11. **Spec**: ADR-7.
- [ ] 2.6 Add a test (or keep existing) asserting live default `execution_mode` resolves to `"nautilus_trade_fill"` — verify the wrapper passes `execution_mode=live_config.execution_mode` explicitly and the default value is `"nautilus_trade_fill"`. **Spec**: R2.2, S2.3.

---

## PR2 — Phase 3: Gate Verification

- [ ] 3.1 `.venv-nautilus python -m pytest backend_nautilus/tests/test_actor_order_c1.py` — all tests (transformed S2, T1.12) green. **Spec**: R2.4, INV-5.
- [ ] 3.2 `.venv-nautilus python -m pytest backend_nautilus/tests/test_backtest_determinism.py` — green (bit-exact). **Spec**: INV-2, S2.7.
- [ ] 3.3 `.venv-nautilus python -m pytest backend_nautilus/tests/test_actor_planner_parity.py` — green (`actor_plan_hash` stable → zero cache invalidation). **Spec**: INV-1, S2.5.
- [ ] 3.4 `.venv-nautilus python -m pytest backend_nautilus/tests/test_signal_parity.py backend_nautilus/tests/test_parity_real_day.py` — green (end-to-end parity). **Spec**: INV-2.

---

## Parallel vs Sequential

- Tasks 1.1-1.3: sequential within PR1 (single function body).
- Task 1.4: gate, depends on 1.1-1.3.
- Tasks 2.1-2.2: can run in parallel (same file, different functions).
- Tasks 2.3-2.5: MUST be a single commit (delete actors_list + adapt tests atomically).
- Task 2.6: can follow 2.3 independently.
- Tasks 3.1-3.4: parallel (independent test files).

## Critical Dependency

Task 2.4 + 2.5 MUST land in the same commit as 2.3. If 2.3 commits without 2.4-2.5, the PR1 S2 test breaks and the chain goes red. This is the primary bottleneck risk.
