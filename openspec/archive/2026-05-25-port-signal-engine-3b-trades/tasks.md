# Tasks: port-signal-engine-3b-trades — Fase 3b TRADES parity

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~1850 (verbatim copies ~1420 import-only + ~430 hand-written glue/tests) |
| 400-line budget risk | High |
| Chained PRs recommended | No |
| Suggested split | single-pr size:exception (verbatim copies are import-only diffs; net logical diff ≈ 430 LOC) |
| Delivery strategy | single-pr |
| Chain strategy | size-exception |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: High

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | All 11 tasks (A–E) | PR 1 (size:exception) | Verbatim copies justify exception; logical diff ≈ 430 LOC |

---

## Phase A — Verbatim Copies (Foundation)

- [ ] A.1 Create `backend_nautilus/backtest/__init__.py` (empty). Worktree path: `RTB-Flow-nautilus/backend_nautilus/backtest/__init__.py`.
- [ ] A.2 Copy `backend/backtest/config.py` (master, READ-ONLY) → `backend_nautilus/backtest/config.py`. Import edits only: remove any import that references `backend.*` (BacktestConfig is a pure dataclass; no master imports should remain). Verify: `python -c "from backend_nautilus.backtest.config import BacktestConfig"` exits 0.
- [ ] A.3 Copy `backend/backtest/simulator.py` (master) → `backend_nautilus/backtest/simulator.py`. Import edits only: replace any `from backend.` prefix with `from backend_nautilus.`. Verify: `python -c "from backend_nautilus.backtest.simulator import TradeSimulator, SimulatedTrade"` exits 0.
- [ ] A.4 Copy `backend/signals/exit_manager.py` (master) → `backend_nautilus/signals/exit_manager.py`. Import edits: replace `from backend.` → `from backend_nautilus.`; DROP `FreshnessTracker` import entirely (same pattern as `trigger_evaluator.py`; pass `freshness_tracker=None` call sites already expect None). Verify: `python -c "from backend_nautilus.signals.exit_manager import ExitManager, OpenPosition, ExitSignal"` exits 0.

**Engram checkpoint after Phase A** — save apply-progress: phases A complete, import tests green.

---

## Phase B — ohlcv_5m Verification Gate

- [ ] B.1 Create `backend_nautilus/tests/test_ohlcv_5m_extremes.py`. Test function: `test_ohlcv_5m_low_high_match_numpy_extremes`. Logic: replay one real aggTrades day via OHLCVActor (or equivalent), collect `ohlcv_5m_low`/`ohlcv_5m_high` from registry per 5-min segment boundary; compare vs `numpy_price_arr[s:e].min()` / `.max()`. Assert `abs(registry_val - numpy_val) < 1e-9` for every segment. Test MUST pass (green) before Phase C starts — this is the gate.

**Engram checkpoint after Phase B** — save apply-progress: ohlcv_5m gate green.

---

## Phase C — Position Gate + Exit Loop Integration

- [ ] C.1 Add `_current_position: Optional[OpenPosition] = None` field and `_sim: TradeSimulator` instantiation in `YAMLSignalStrategy.on_start()`. Import `BacktestConfig`, `TradeSimulator`, `OpenPosition` from `backend_nautilus.*`. File: `backend_nautilus/signals/yaml_signal_strategy.py`.
- [ ] C.2 Add top-level position gate to `_evaluate()`: `if self._current_position is not None: return`. Add in-loop break: after each strategy entry candidate, `if self._current_position: break`. Satisfies FR-POS-1, FR-POS-2.
- [ ] C.3 Implement exit loop in `on_bar(5min)` BEFORE `_evaluate()`. Shape:
  ```
  if self._current_position:
      for (price, ts) in [(seg_low, ts_first), (seg_high, ts_last), (seg_close, ts_last)]:
          self._sim.on_price_update(price, ts)
          self._check_exit_at_price(price, ts)
          if self._current_position is None:
              break
  ```
  Prices sourced from registry keys `ohlcv_5m_low`, `ohlcv_5m_high`, `ohlcv_5m_close` (NOT Nautilus bar OHLC). Satisfies FR-EXIT-1, FR-PRICE-1.
- [ ] C.4 Implement `_check_exit_at_price(price, ts)`: calls `pos.update_extremes(price)` → `exit_manager.check_exit(pos, price, context, ts)` → if `ExitSignal` returned: `sim.on_exit_signal(exit_signal)` + `_process_exit_inline(exit_signal)`. Satisfies FR-EXIT-2, FR-SIM-1.
- [ ] C.5 Implement `_process_exit_inline(exit_signal)` (sync, no DB): full close (`close_pct >= 100`) → `_current_position = None`; partial TP1 → `pos.remaining_pct -= close_pct`, `pos.tp1_hit = True`. Satisfies FR-POS-3.
- [ ] C.6 Wire entry: after LONG/SHORT signal emitted, call `self._sim.on_signal(signal)` + `self._current_position = OpenPosition.from_signal(signal, exit_config)`. Satisfies FR-POS-3 entry leg.
- [ ] C.7 Add `on_stop()` override: `self._sim.force_close_all(self._sim.current_price, self._last_eval_ms)`. Satisfies FR-SIM-1 force-close.

**Engram checkpoint after Phase C** — save apply-progress: position gate + exit loop wired.

---

## Phase D — A/B Harness + Unit Tests

- [ ] D.1 Create `backend_nautilus/tests/test_trade_parity.py`. Test function: `test_ab_trade_history_matches_master`. Logic: run OLD path (master `BacktestReplay` subprocess over one day, collect `result["trades"]`); run NEW path (strategy `._sim.trade_history` after same day replay). Pair by `(entry_time, direction)`. Assertions: `len` equal; per-pair — `exit_reason` exact, `exit_time` ±300 s, `pnl` ±0.001%, `exit_price` ±0.01; TP1 = 2 SimulatedTrades with `is_partial=True`, both legs paired.
- [ ] D.2 Signal A/B re-run (existing 3a harness): confirm signal count NEW == OLD, 0 extra LONG/SHORT after position gate. Satisfies FR-PAR-1.
- [ ] D.3 Unit tests in `backend_nautilus/tests/test_exit_scenarios.py`. Functions:
  - `test_sl_hit`: SL price reached in seg_low → exit_reason="stop_loss", position cleared.
  - `test_tp1_partial_then_tp2`: TP1 partial (2 legs, is_partial flags), then TP2 full close.
  - `test_exit_order_low_first_sl_beats_tp`: bar where both SL and TP touched → SL wins (low processed first).
  - `test_force_close_on_stop`: on_stop with open position → force_close_all called, trade recorded.

**Engram checkpoint after Phase D** — save apply-progress: A/B trade parity green, unit tests green.

---

## Phase E — Closeout

- [ ] E.1 Run `git diff master -- backend/` from worktree root; assert output is empty. Satisfies invariant: master `backend/` untouched.
- [ ] E.2 Run full backend_nautilus test suite: `pytest backend_nautilus/tests/` — all green, including 3a signal parity tests (byte-exact) + Phase B ohlcv gate + Phase D trade A/B + unit tests.
- [ ] E.3 Update `openspec/changes/port-signal-engine-3b-trades/tasks.md` checkboxes to reflect completed state.

**Engram checkpoint after Phase E** — final apply-progress with all phases complete.

---

## Spec Coverage Matrix

| Requirement | Tasks |
|-------------|-------|
| FR-COPY-1 (verbatim copies) | A.2, A.3, A.4 |
| FR-POS-1 (top-level gate) | C.2 |
| FR-POS-2 (in-loop break) | C.2 |
| FR-POS-3 (position lifecycle) | C.5, C.6 |
| FR-EXIT-1 (3-price order, exit before evaluate) | C.3 |
| FR-EXIT-2 (ExitManager priority, FT=None) | C.4, A.4 |
| FR-PRICE-1 (registry ohlcv_5m, no bar OHLC) | B.1, C.3 |
| FR-SIM-1 (TradeSimulator integration, force-close) | C.1, C.4, C.7 |
| FR-PAR-1 (signal A/B 0 extras) | D.2 |
| FR-PAR-2 (trade A/B tolerances + TP1 2-leg) | D.1 |

## Apply Instructions

1. Work phases A → B → C → D → E in order. Do NOT start Phase C before Phase B gate is green.
2. After each phase, call `mem_save` with `topic_key: sdd/port-signal-engine-3b-trades/apply-progress`, `project: rtb-flow-v1.0` — MERGE with any existing progress, do NOT overwrite.
3. All reads of master source files are READ-ONLY (`C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend\`). All writes go to worktree (`C:\Users\ramir\Desktop\RTB-Flow-nautilus\`).
4. Delivery: single-pr size:exception. verbatim copies carry import-only diffs; logical net new ~430 LOC.
5. Exit price source is ALWAYS registry `ohlcv_5m_low`/`ohlcv_5m_high`/`ohlcv_5m_close`. NEVER `bar.low`/`bar.high` from Nautilus Bar object.
6. Exit order is hardcoded: low → high → close (LOW FIRST so SL beats TP within same bar).
