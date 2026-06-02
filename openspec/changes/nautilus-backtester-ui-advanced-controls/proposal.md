# Proposal: Nautilus Backtester UI — Advanced Controls

## Intent

The Nautilus backtester CLI supports advanced flags (`execution_mode`, `planner_mode`, `max_ticks`, `use_indicator_cache`, `allow_native_experimental`) that the UI does not expose. Users must drop to CLI to use native execution modes, dependency-aware planning, cache acceleration, or smoke-test tick limits. This blocks daily workflow and makes the UI a second-class citizen after the Nautilus cutover.

## Scope

### In Scope
- Backend: extend `RunBody` model + cmd builder to pass 5 new optional flags to subprocess
- Backend: validate that `nautilus_trade_fill` requires `allow_native_experimental=true`; return 400 otherwise
- Backend: return `validation_status`, `actor_plan.warning`, `cache_stats`, `execution_mode` in result metadata
- Frontend: collapsible "Advanced" section in `NautilusPanel` with controls for the 5 flags
- Frontend: red experimental banner when `execution_mode` is native; yellow warning banner for `actor_plan.warning`
- Frontend: cache stats badge in results panel
- Tests: API param validation, subprocess cmd building, frontend warning rendering

### Out of Scope
- Zustand store changes (local `useState` only)
- 3-day cache parity build UI (remains CI/manual CLI — ~30-45 min, not daily use)
- `--use-catalog`, `--catalog-dir`, `--symbol` flags (low demand, can follow)
- Backend legacy (`backend/`) changes
- `--info` flag endpoint (separate follow-up)

## Capabilities

### New Capabilities
- `nautilus-ui-advanced-controls`: Expose CLI-level execution_mode, planner_mode, max_ticks, use_indicator_cache, allow_native_experimental in the UI with progressive disclosure and safety gates

### Modified Capabilities
- `execution`: Requirements unchanged; this change adds UI surface area only, no spec-level behavior change

## Approach

**Minimal slice** — ~250-350 lines total (backend + frontend + tests). No Zustand, no new endpoints, no backend legacy touch.

### Backend (`backtest_routes.py`)
1. Extend `RunBody` with 5 optional fields: `execution_mode` (default `compat_fixed_slippage`), `planner_mode` (default `warn`), `max_ticks` (default None), `use_indicator_cache` (default false), `allow_native_experimental` (default false).
2. Validate: if `execution_mode` is native and `allow_native_experimental` is false → 400 error with clear message.
3. Append corresponding `--execution-mode`, `--planner-mode`, `--max-ticks`, `--use-indicator-cache`, `--allow-native-experimental` to subprocess cmd.
4. Parse `validation_status`, `actor_plan`, `cache_stats`, `execution_mode` from result JSON and include in `/result` response.

### Frontend (`NautilusPanel.jsx`)
1. Collapsible `<details>` section labeled "Advanced" below the existing config fields.
2. Controls: `<select>` for execution_mode (3 options), `<select>` for planner_mode (3 options), `<input number>` for max_ticks (placeholder: empty = no limit), `<label+checkbox>` for use_indicator_cache, `<label+checkbox>` for allow_native_experimental (disabled unless execution_mode is native).
3. Red banner `<div>` when `execution_mode` !== `compat_fixed_slippage`: "Experimental — native execution not parity-approved".
4. Yellow banner when result contains `actor_plan.warning`.
5. Cache stats badge: "Cache: {days_cached}/{total} days" or "Cache: nautilus_native ({elapsed}s)".

### Safety Gates
- Native mode checkbox auto-enables `allow_native_experimental`; selecting native mode without the flag returns API error.
- Heavy 3-day parity gate shown as static warning text + docs link, not as a UI action.
- All new controls default to current behavior (compat mode, warn planner, no cache, no tick limit).

## Affected Areas

| Area | Impact | Description |
|------|--------|-------------|
| `backend_nautilus/api/backtest_routes.py` | Modified | Extend RunBody, cmd builder, result metadata passthrough |
| `frontend/src/components/nautilus/NautilusPanel.jsx` | Modified | Add Advanced section, banners, cache badge |
| `backend_nautilus/tests/test_api_backtest.py` | Modified | New test cases for param validation and cmd building |

## Risks

| Risk | Likelihood | Mitigation |
|------|------------|------------|
| User selects native mode without understanding experimental status | Medium | Red banner + API gate requiring explicit `allow_native_experimental` |
| `use_indicator_cache` returns stale results after code changes | Low | Backend already emits warnings; frontend displays them via `cache_stats` |
| API passes invalid flag combinations to CLI | Low | Validate on backend before subprocess launch; return 400 for bad combos |
| Review budget exceeded (~250-350 lines target, 400 max) | Low | Keep frontend local-state, no new files, minimal test surface |

## Rollback Plan

1. Remove new fields from `RunBody` (defaults keep existing behavior).
2. Remove Advanced section JSX from `NautilusPanel.jsx`.
3. Remove new test cases from `test_api_backtest.py`.
4. No migration, no state, no DB changes — pure additive removal.

## Dependencies

- CLI script (`scripts/run_backtest_nautilus.py`) already supports all flags — no CLI changes needed.
- Result JSON from subprocess already contains `validation_status`, `actor_plan`, `cache_stats`.

## Success Criteria

- [ ] UI exposes `execution_mode`, `planner_mode`, `max_ticks`, `use_indicator_cache`, `allow_native_experimental`
- [ ] Selecting `nautilus_trade_fill` without `allow_native_experimental` returns 400
- [ ] Red experimental banner renders in results when `execution_mode` is native
- [ ] `actor_plan.warning` displays as yellow banner in results
- [ ] Cache stats badge shows in results panel
- [ ] All existing tests pass (no regression)
- [ ] New tests cover: native mode gate, cmd flag passthrough, warning banner rendering
- [ ] Advanced section collapsed by default (no cognitive overhead for basic users)
