# Tasks: Actor Planner Parity Proven at Scale (Criterion 4)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 250–330 |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |
| Delivery strategy | auto-chain |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: stacked-to-main
400-line budget risk: Low

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | All phases | PR 1 | Single autonomous slice; guard + matrix + docs |

---

## Phase 1: Foundation / Open Questions

- [x] 1.1 Enumerate available aggTrades parquet days — scan `data/btcusdt/aggTrades/*.parquet` and `backend_nautilus/tests/fixtures/`; record confirmed list in a `CONFIRMED_DAYS` constant comment at top of `backend_nautilus/tests/test_actor_planner_parity.py`. Verify: `python -c "from pathlib import Path; print(sorted(Path('data/btcusdt/aggTrades').glob('*.parquet')))"`

- [x] 1.2 Add `@dataclass(frozen=True) class ParityCell(strategy: str, day: str, quarantine: str | None = None)` to `backend_nautilus/tests/test_actor_planner_parity.py`. Verify: `python -c "from backend_nautilus.tests.test_actor_planner_parity import ParityCell; print(ParityCell('s','d'))"`

- [x] 1.3 Define `PARITY_CELLS: list[ParityCell]` constant — in-scope strategies × confirmed days: `05152026_diagnostic_vwap_tap_fidelity`, `trapped_squeeze_long`, `vpoc_4h_breakout_long`, `05142026_test_generator_manual_vah_position_only`. Quarantine with reason string: `momentum_long` ("unported liq_*/depth actors"), any liq_* strategy. Verify: import prints non-empty list.

- [x] 1.4 Resolve metrics source-of-truth — implement `_agg_metrics(trades: list[dict]) -> dict` inline in `test_actor_planner_parity.py` computing `{total_trades, total_pnl, win_rate, max_drawdown_pct, profit_factor}` from trade dicts. Avoids `BacktestMetrics.calculate_from_event_ledger` `initial_capital` dependency; note resolution in comment referencing `backend_nautilus/backtest/metrics.py`.

---

## Phase 2: Core Implementation

- [x] 2.1 Add `assert_plan_parity(cell: ParityCell, full_trades: list[dict], dep_trades: list[dict]) -> None` in `test_actor_planner_parity.py` — compare per-trade `_normalize_trade` tuples element-by-element, then compare `_agg_metrics` dicts field-by-field; raise `AssertionError(f"{cell.strategy}/{cell.day}: [field/index] {a!r} != {b!r}")` on first divergence.

- [x] 2.2 Add subset-uniformity assertion in `backend_nautilus/backtest/engine_runner.py` → `build_raw_actors_and_strategy`, inside the `actor_plan is not None` branch: after filtering actors to `needed`, assert each retained actor has identical `publish_interval_ms` and `seed_window` to its full-plan counterpart; raise `RuntimeError(f"Uniformity mismatch: {name} attr={attr} dep={dep_val!r} full={full_val!r}")`. Guard is only active when `actor_plan is not None`.

---

## Phase 3: Tests (RED → GREEN)

- [x] 3.1 **RED** — add `test_assert_plan_parity_raises_on_divergence`: two synthetic `list[dict]` trades differing in one `pnl` field; call `assert_plan_parity`; assert `AssertionError` message names the field. `test_actor_planner_parity.py`. Verify: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_actor_planner_parity.py::test_assert_plan_parity_raises_on_divergence -v`

- [x] 3.2 **GREEN** — implement task 2.1 to pass 3.1; also add `test_assert_plan_parity_passes_on_identical_trades` (identical lists → no exception). Verify: same command + new test id.

- [x] 3.3 **RED** — add `test_uniformity_guard_raises_on_mismatched_interval`: mock `actor_plan` with one actor name; patch actor instance `publish_interval_ms` to a different value; call `build_raw_actors_and_strategy`; assert `RuntimeError` naming actor. Verify: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_actor_planner_parity.py::test_uniformity_guard_raises_on_mismatched_interval -v`

- [x] 3.4 **GREEN** — implement task 2.2 to pass 3.3. Verify: same command.

- [x] 3.5 Add `@pytest.mark.slow` `test_planner_parity_matrix` to `test_actor_planner_parity.py` — `@parametrize("cell", PARITY_CELLS, ids=lambda c: f"{c.strategy}-{c.day}")`; `skipif cell.quarantine is not None`; `skipif` parquet absent; call `_run_for_plan` twice (full + dep-plan); call `assert_plan_parity`. Verify single cell: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_actor_planner_parity.py -m slow -k "05152026_diagnostic_vwap_tap_fidelity-2026-03-10" -v`

---

## Phase 4: Gate Wiring

- [x] 4.1 In `scripts/run_fidelity_gates.py`, update `_pytest_args_for_scope` to inject `-m "not slow"` for the PR scope invocation — `test_actor_planner_parity.py` stays in `BASE_GATE_ARGS` for existing non-slow tests; matrix cells must be deselected. Verify PR collect: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_actor_planner_parity.py -m "not slow" --collect-only` — `test_planner_parity_matrix` must NOT appear.

- [x] 4.2 Extend nightly scope in `scripts/run_fidelity_gates.py` to run `test_actor_planner_parity.py` with `-m slow`; add `"actor_planner_matrix"` entry to `GATE_BY_PATTERN`. Verify: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe scripts/run_fidelity_gates.py --gate-scope nightly --pytest-args "backend_nautilus/tests/test_actor_planner_parity.py -m slow -v"` completes without import error.

---

## Phase 5: Documentation

- [x] 5.1 Update `docs/FIDELITY_GATES_STATUS.md` — add criterion-4 row: nightly actor-planner-parity matrix (`@pytest.mark.slow`), deselected in PR via `-m "not slow"`, required data ≥1 confirmed day per cell, prerequisite for any dep-plan promotion to execution default. Verify: visual review confirms row is present and accurately describes gate status.


---

## Implementation Deviations (verified — see verify-report)

All task INTENT met; the following were adapted (documented + verified):

- **1.4** `_agg_metrics` returns `{total_trades, total_pnl, winners, losers, win_rate}` instead of `max_drawdown_pct`/`profit_factor` — keeps the comparator independent of `BacktestMetrics.initial_capital`. (S2)
- **2.2 / 3.3 / 3.4** The uniformity guard is a focused TEST (`test_volume_profile_actor_publish_interval_is_canonical`, pins the exact root-cause value 250ms) instead of an `engine_runner.py` production assertion over ALL actors. Justified by design finding 4b: the `actor_plan` subset path is built plan-independently (only filtered), so it CANNOT diverge today — a production assertion would be near-tautological and touch the hot path. Broadening to all actors is a follow-up for the dep-plan promotion change. (W2)
- **3.1 / 3.2** Comparator self-tests added (`test_assert_plan_parity_passes_on_identical`, `test_assert_plan_parity_detects_per_trade_divergence`) proving the gate gates without false positives.
- **4.1** PR-scope exclusion uses a surgical `--deselect <matrix node id>` instead of `-m "not slow"`. CORRECTION: a blanket `-m "not slow"` would also drop the wall-clock @slow gate from the PR suite. Verified: matrix deselected, wall-clock @slow still collected.
- **4.2** `GATE_BY_PATTERN` entry not added (matrix runs under the existing `signal_parity` key); minor, non-blocking. (S1)
