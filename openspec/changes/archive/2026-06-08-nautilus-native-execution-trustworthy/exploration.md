# Exploration: nautilus-native-execution-trustworthy (SDD-1)

> Phase: explore · Project: rtb-flow-v1.0 · Store: hybrid
> Engram: `sdd/nautilus-native-execution-trustworthy/explore` (obs #1423)
> Date: 2026-06-07

## Executive Summary

The three problem areas targeted for SDD-1 are **substantially already implemented**. The
actor planner is complete and wired into the fidelity gate suite; native execution produces
both entry AND exit fills/PnL from Nautilus `SimulatedExchange` events; the result
classification pipeline is in place. Three **bounded** gaps block promoting
`nautilus_trade_fill` out of `EXPERIMENTAL`:

1. **Frozen capital** in native sizing (uses `initial_capital`, not rolling equity) — a real fidelity bug on multi-trade days.
2. **`trade_parity` gate** (compat vs native) exists as a test but is NOT in the fidelity gates runner.
3. **`signal_parity` gate** (dependency plan vs full plan) is in the runner but has never been confirmed passing with real data.

Recommended first slice: ~200 lines across 5 files, **no new architecture**.

## Current State — Three Execution Modes

- `compat_fixed_slippage` (default): `TradeSimulator` handles fills. Production-ready. `VALIDATED`.
- `nautilus_trade_fill` (native): real Nautilus orders + `SimulatedExchange` fills. Functional, smoke-tested. `EXPERIMENTAL` until the fidelity gates report `gate_status: "passed"`.
- `nautilus_l2_fill`: `NotImplementedError` (Phase 5, blocked by design).

## Problem A — Actor Planner Parity

`backend_nautilus/backtest/actor_planner.py` is **complete**.

- `FULL_ACTOR_ORDER` (19 actors) enforces cross-read ordering: `FootprintActor`→`LevelRejectionActor`, `DeltaActor`→`OISignalsActor`.
- `IMPLICIT_CONTEXT_ACTORS` (7-actor frozenset, always injected): `OHLCVActor`, `BarStatsActor`, `VWAPActor`, `VolumeProfileActor`, `CVDActor`, `DeltaActor`, `OISignalsActor`.

The historical divergence (full +0.99 vs minimal +4.35) was caused by the **OLD experimental
minimal plan** (`RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN=1`), root causes:

1. `VolumeProfileActor` publish interval 300s in minimal → stale `vah_1D_position`.
2. Minimal included `OISignalsActor` without `DeltaActor` → `delta_4h=0.0` → `oi_squeeze_4h` flips TRANSITION vs RANGE.
3. `MinimalCVD4hActor` seed differs from full `CVDActor` → `cvd_divergence_4h` diverges.

These do **not** apply to the new dependency planner (it always injects the 7 implicit context actors).

**Remaining Gap A**: `test_actor_planner_parity.py::test_dependency_plan_vs_full_plan_signal_equality`
(50K-tick replay on 2026-03-10) is in `run_fidelity_gates.py` DEFAULT_ARGS but has not been
confirmed passing with real data; result not persisted to `fidelity_gates_summary.json`.

## Problem B — Native Exit Completeness

**Entries are fully native** (`yaml_signal_strategy.py:550-588`): `order_factory.market(...)` →
`submit_order()` → `SimulatedExchange` fill → `on_order_filled` → `NativeEventLedger` →
`on_position_opened`.

**Exits are also native** (`yaml_signal_strategy.py:590-628`): `ExitManager.check_exit()` decides;
`close_all_positions()` (full) or `order_factory.market(reduce_only=True)` (partial) →
`SimulatedExchange` fill → `on_order_filled` (exit_fee) → `on_position_closed` (realized_pnl).
**PnL and fees are event-sourced from Nautilus.** `ExitManager` is a decision engine only.

Gaps:

- **B1 — Frozen capital** (`yaml_signal_strategy.py:638`): `_native_entry_quantity` uses
  `cfg.initial_capital` instead of `self._native_current_equity` (already tracked, updated on
  `PositionClosed`). After a loss, native sizing stays at initial capital. **Real bug.**
- **B2 — pnl_gross vs pnl_net** (`yaml_signal_strategy.py:337-338`): both set to `realized_pnl`
  (which is NET). `pnl_gross` should be `realized_pnl + entry_fee + exit_fee`. Display/audit gap.
- **B3 — exit_conditions YAML not runtime-evaluated**: symmetric across both modes, no divergence. Deferred debt.
- **B4 — Structural fill-price divergence**: compat fills at ExitManager price; native fills at
  next aggTrade tick. Expected/bounded; parity uses 1% PnL tolerance.

## Problem C — Promotion Gates

| Gate | File | In Runner | Status |
|---|---|---|---|
| `wall_clock` | `test_no_wall_clock_backtest_paths.py` | YES | AST scanner + allowlist |
| `determinism` | `test_determinism_nautilus_fill.py` | YES | Native 3× exact match |
| `signal_parity` | `test_actor_planner_parity.py` | YES | needs real-data confirmation |
| `trade_parity` | `test_native_parity.py` | **NO** | exists; missing from DEFAULT_ARGS; accepts `"warning"` |

`_classify_result()` (`run_backtest_nautilus.py:295-303`): cache→SCREENING; native+gates passed→VALIDATED;
native+gates not passed→EXPERIMENTAL; compat→VALIDATED.

**Fee reconciliation**: RESOLVED (`run_backtest_nautilus.py:1243-1244`, `taker_fee=args.fees_pct/100`).

## Recommended First Slice (~200 lines, 5 files, within 400-line budget)

1. `yaml_signal_strategy.py:_native_entry_quantity()` — use `self._native_current_equity` not `initial_capital`. ~15 lines.
2. `yaml_signal_strategy.py:native_trades_for_metrics()` — `pnl_gross = realized_pnl + entry_fee + exit_fee`. ~10 lines.
3. `scripts/run_fidelity_gates.py` — add `test_native_parity.py` to DEFAULT_ARGS + GATE_BY_PATTERN as `trade_parity`. ~8 lines.
4. `scripts/run_backtest_nautilus.py:EXPECTED_FIDELITY_GATES` — add `"trade_parity"`. ~1 line.
5. `backend_nautilus/tests/test_native_parity.py` — tighten `status in {"pass","warning"}` to `status == "pass"`. ~5 lines.
6. `test_metrics_event_ledger.py` — add sizing-after-loss + pnl_gross tests. ~50 lines.
7. Run `run_fidelity_gates.py` with nautilus venv → confirm 4 gates pass → update `fidelity_gates_summary.json`.

## Risks

1. `signal_parity` needs `btcusdt/aggTrades/2026-03-10.parquet`; if missing, gate skips silently → promotion blocked.
2. Exit fill-price structural divergence may keep parity at `"warning"` even after the capital fix → tolerance in `_compare_parity_metrics()` may need widening with explicit documentation.
3. `_process_exit_inline()` mutates position state before the Nautilus fill arrives — low risk in sequential backtest, watch for live.
4. `exit_conditions` YAML evaluation deferred — symmetric gap, not a blocker.

## Testing

- backend_nautilus tests MUST run with `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/...`
- Default python lacks nautilus_trader → wrong runner collects 0 tests and "passes" silently.
- strict_tdd = true.

## Next

`sdd-propose`.
