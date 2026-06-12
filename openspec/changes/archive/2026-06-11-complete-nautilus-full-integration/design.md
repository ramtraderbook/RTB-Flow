# Design: Promote Nautilus Native Default (B1)

## Current-State Architecture

`scripts/run_backtest_nautilus.py` is the canonical CLI and is invoked by `backend_nautilus/api/backtest_routes.py`; the UI posts to that API from `frontend/src/components/nautilus/NautilusPanel.jsx`. Today `BacktestConfig`, CLI, API run model, and UI default to `compat_fixed_slippage`, which routes fills/PnL through `TradeSimulator`. `nautilus_trade_fill` already submits Nautilus `MarketOrder`s from `YAMLSignalStrategy`, consumes `SimulatedExchange` order/fill/position events, and computes native ledger metrics, but the CLI/API/UI still mark it experimental (`native_experimental`, parity headers, warnings, `allow_native_experimental`).

## Target-State Architecture for B1

Fresh replay defaults to `nautilus_trade_fill`; `compat_fixed_slippage` becomes an explicit fallback/baseline. Native runs never silently fall back to compat: failed gates hard-exit before replay, unsupported `nautilus_l2_fill` remains hard-rejected, and missing/untested gates classify as `EXPERIMENTAL` unless the spec-owner chooses stricter pre-run blocking. Cache-backed runs remain `SCREENING`; current Nautilus-cache evaluator cannot produce native exchange events from snapshots, so B1 must keep cache incompatibility explicit rather than auto-downgrading execution mode.

```text
CLI/UI/API request
  -> BacktestConfig(execution_mode=nautilus_trade_fill default)
  -> gate check / no silent fallback
  -> YAMLSignalStrategy.submit_order()
  -> Nautilus SimulatedExchange events
  -> NativeEventLedger + metrics classification
```

## Architecture Decisions

| Decision | Choice | Alternatives considered | Rationale |
|---|---|---|---|
| Default execution | Set defaults in `BacktestConfig`, CLI parser, API model, and UI state to `nautilus_trade_fill` | CLI-only default | Avoid split-brain defaults across entry points. |
| Compat fallback | Keep `compat_fixed_slippage` selectable and label it fallback/baseline | Remove compat | Needed for rollback and parity comparison. |
| Experimental flag | Remove CLI flag, API field plumbing, status metadata, response headers, and UI checkbox/banner | Keep deprecated no-op | No-op flags preserve misleading trust semantics. |
| Classification | `result_class`, `gate_status`, `cache_source`, `execution_mode` are authoritative | Native-specific booleans | One contract works across CLI/API/UI/docs. |
| Cache + native | Hard-reject unsupported combinations; never auto-select compat | Silent fallback to compat | Fidelity rule forbids hidden execution-path changes. Native cache mass workflow is B3. |

## File Changes

| File | Action | Description |
|---|---|---|
| `backend_nautilus/backtest/config.py` | Modify | Default `execution_mode` to `nautilus_trade_fill`. |
| `scripts/run_backtest_nautilus.py` | Modify | Parser default/help, remove `--allow-native-experimental`, remove warning+`--force-native` dependency where obsolete, hard-reject failed native gates, remove `reconciliation`, refactor result classification, preserve parity report override. |
| `backend_nautilus/signals/yaml_signal_strategy.py` | Modify | Keep native diagnostics; ensure no experimental classification fields are emitted through native metrics helpers. |
| `backend_nautilus/api/backtest_routes.py` | Modify | API default native, remove `allow_native_experimental`, remove native experimental headers/status/result fields, keep explicit 400 for unsupported L2/cache-native mismatch. |
| `frontend/src/components/nautilus/NautilusPanel.jsx` | Modify | Default native selector, fallback label for compat, remove experimental checkbox/banners, style native badge green and compat informational, update parity gate banner. |
| `backend_nautilus/tests/test_*.py` | Modify/Create | Update expectations; add B1 parity smoke test. |
| `docs/NAUTILUS_BACKTESTER_USAGE.md`, `docs/NAUTILUS_COMPLETION_PLAN.md`, `CLAUDE.md` | Modify | Document native default, explicit compat fallback, no silent fallback, and B2+ remaining work. |

## Interfaces / Contracts

CLI/API accepted modes stay: `compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`. `allow_native_experimental` is removed; CLI should reject it as unknown, API must not let it affect selection and should prefer Pydantic `extra='forbid'` if compatible with current FastAPI/Pydantic version. Metrics contract:

```json
{"execution_mode":"nautilus_trade_fill","gate_status":"passed","result_class":"VALIDATED","cache_source":null}
```

## Testing Strategy

| Layer | What to Test | Approach |
|---|---|---|
| Unit | Defaults, parser/API removal, classification | Strict TDD: write failing tests first; update `test_native_order_creation.py`, API tests, native metrics tests. |
| Integration | Default fresh replay uses native fills | Nautilus venv tests over `diagnostic_vwap_tap_fidelity`; skip only when `nautilus_trader` or required fixture data is unavailable outside the Nautilus venv. |
| Fidelity | Compat-vs-native structural parity | New `backend_nautilus/tests/test_parity_ci_gate.py`: same day/data, exact trade count/direction/exit_reason, PnL per trade within 1%. |
| UI | Default/banners/badges/request body | Component tests if existing harness supports it; otherwise API-level assertions plus manual visual checklist. |

## Rollback Plan

Revert default constants to `compat_fixed_slippage`, restore deprecated metadata/headers only if consumers break, and revert UI default/banners. No data/cache schema migration is required.

## PR / Review Slicing

B1 should remain **one PR** if implementation stays near the forecasted 300-380 changed lines. Work-unit commits: tests+CLI/API, UI, docs. If the diff exceeds 400 lines, split docs/UI into a second stacked PR; no `size:exception` recommended.

## Out of Scope (B2+)

- B2: 30-day/expanded automated parity gates and performance CI targets.
- B3: Generator mass batch over Nautilus-native cache and native-cache execution semantics.
- B4: automated testnet smoke validation.
- B5/future: real capital readiness, reconciliation after restart, L2/depth fill modeling, actor planner parity promotion.

## Open Questions

- [ ] Should missing/untested gates hard-reject native default runs, or remain `EXPERIMENTAL` for local development? Specs currently distinguish failed gates from missing gates.
