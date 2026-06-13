# Fidelity Gates Status

Current status of the Nautilus fidelity gates after B1 promotion and B2 characterization work.

## Quick path

1. Run `python scripts/run_fidelity_gates.py --gate-scope pr` for the fast PR blocker path.
2. Run `python scripts/run_fidelity_gates.py --gate-scope nightly` for the slower characterization path.
3. Read `results/fidelity_gates_summary.json` for gate outcomes and, for nightly runs, `results/parity_characterization/<run-date>.json` for the characterization report.

## Scope split

| Scope | Purpose | Blocking semantics | Current status |
|---|---|---|---|
| `pr` | Fast PR-focused fidelity blocker on fixture-safe coverage | Hard-blocks on selected gate failures | Active |
| `nightly` | Adds 3-day × 2-strategy characterization and writes a JSON report | Hard-blocks on structural parity failures; PnL divergence stays diagnostic-only | Active, but broad verification is still pending for task 3.4 |

## PR scope (`--gate-scope pr`)

The PR scope stays intentionally fast and CI-friendly. It runs the selected fidelity gates on fixture-safe data and remains the merge blocker path.

### What `pr` is for

- catch determinism, wall-clock, trade-parity, and event-sanity regressions quickly;
- keep runtime short enough for PR feedback;
- avoid broad local-data characterization in routine CI.

### Important B2 note

The current B2 PR second-strategy target is `05142026_test_generator_manual_vah_position_only`, not `momentum_long`.

`momentum_long` is deferred to future full/depth fixture support because Nautilus precise mode currently lacks its required depth/liquidation indicators and the precise fixture yielded zero trades.

## Nightly scope (`--gate-scope nightly`)

The nightly scope keeps the same hard structural expectations as PR scope, then adds multi-day characterization.

### What nightly adds

- 3 contiguous local days;
- 2 strategies:
  - `05152026_diagnostic_vwap_tap_fidelity`
  - `05142026_test_generator_manual_vah_position_only`
- explicit `untested` cells when local aggTrades data is missing;
- JSON artifact output at `results/parity_characterization/<run-date>.json`;
- **actor-planner parity matrix** (`test_actor_planner_parity.py::test_planner_parity_matrix`, `@slow`):
  asserts the dependency plan == the full 19-actor plan BYTE-EXACT (per-trade tuples + aggregate
  metrics) per (strategy, day) cell. Deselected from the PR gate by node id (nightly-only). A
  skipped cell (missing day data) is NOT a pass. The full plan remains the executed canonical
  default; this gate is the prerequisite proof for any future dependency-plan promotion.

## Hard-blocking vs diagnostic semantics

| Area | Policy |
|---|---|
| Structural parity | Hard-blocking. Trade-count, direction sequence, timestamp/order sanity, and mapped exit-reason semantics must hold. |
| PnL / win-rate divergence | Diagnostic-only. Different fill models are expected to diverge economically. |
| Missing local nightly data | Report as `status: "untested"`, `reason: "missing_data"`; do not silently pass. |

Why PnL is diagnostic-only: `compat_fixed_slippage` uses a fixed slippage model, while `nautilus_trade_fill` uses real aggTrade fills. Structural parity proves behavioral fidelity; PnL equality would be a false gate.

## Characterization report schema

Nightly writes `results/parity_characterization/<run-date>.json`.

### Top-level shape

```json
{
  "run_date": "YYYY-MM-DD",
  "gate_scope": "nightly",
  "report_path": "results/parity_characterization/YYYY-MM-DD.json",
  "grid": {
    "days": ["YYYY-MM-DD", "YYYY-MM-DD", "YYYY-MM-DD"],
    "strategies": [
      "05152026_diagnostic_vwap_tap_fidelity",
      "05142026_test_generator_manual_vah_position_only"
    ]
  },
  "cells": [],
  "aggregate": {
    "by_strategy": {},
    "by_day": {},
    "overall": {}
  }
}
```

### Cell shape

```json
{
  "day": "YYYY-MM-DD",
  "strategy": "05142026_test_generator_manual_vah_position_only",
  "status": "passed",
  "reason": null,
  "structural_parity": {
    "trade_count_ok": true,
    "direction_sequence_ok": true,
    "timestamp_order_sane": true,
    "exit_reasons_ok": true
  },
  "pnl_divergence": {
    "median_pct": 0.0,
    "p95_pct": 0.0,
    "max_pct": 0.0,
    "sign_flip_rate": 0.0
  }
}
```

### Untested cell example

```json
{
  "day": "YYYY-MM-DD",
  "strategy": "05152026_diagnostic_vwap_tap_fidelity",
  "status": "untested",
  "reason": "missing_data"
}
```

## Current validation status

- Focused B2 verification passed for the updated parity-related test modules.
- Broad task-3.4 verification is still pending because the full `run_fidelity_gates.py --gate-scope pr` / `--gate-scope nightly` commands were not both completed in the current bounded slice.
- The nightly command is the known slow path and needs an explicit timeout/runtime budget.

## Notes

- Structural parity remains the promotion gate; characterization broadens evidence, not economic-equality requirements.
- This B2 work is characterization only. It does not imply B4/B5 testnet or real-capital readiness.
- No tolerance loosening was introduced for structural assertions.
