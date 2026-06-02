# Design: Nautilus Backtester UI — Advanced Controls

## Technical Approach

Expose the most useful Nautilus CLI controls through the existing `/api/nautilus/backtest/run` flow and `NautilusPanel` local state. The change is additive: defaults preserve today's compat path, advanced controls are hidden by default, and native execution stays explicitly gated. No legacy `backend/`, Zustand, DB, or new endpoint changes are required.

## Architecture Decisions

| Area | Choice | Alternatives considered | Rationale |
|------|--------|--------------------------|-----------|
| UI state | Keep `useState` in `NautilusPanel.jsx` | Zustand slice or persisted presets | Matches current component pattern and protects the 400-line review budget. |
| Advanced controls | Collapsed `<details>` below Parameters | Always-visible fields | Progressive disclosure keeps normal daily runs simple. |
| Native execution | API rejects native modes unless `allow_native_experimental=true` | Let CLI fail or silently fallback | API-level 400 gives faster, safer feedback; fallback would violate fidelity. |
| Heavy parity gate | Docs/manual/CI tier only | Add 3-day gate button to UI | 30–45 min gate is not a daily workflow; UI should launch normal backtests, not long certification jobs. |
| Result metadata | Surface metadata from `metrics.json` via existing `/result` | New metadata endpoint | Existing output already contains the fields; no new lifecycle surface needed. |

## Data Flow

```text
NautilusPanel local state
  └─ POST /api/nautilus/backtest/run
       └─ RunBody validation + safe argv list
            └─ scripts/run_backtest_nautilus.py --progress [advanced flags]
                 └─ results/.../metrics.json
                      └─ GET /runs/{id}/result → banners/badges
```

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/api/backtest_routes.py` | Modify | Extend `RunBody`, validate advanced values, append CLI flags, expose result metadata. |
| `frontend/src/components/nautilus/NautilusPanel.jsx` | Modify | Add Advanced section, local field state, request mapping, warnings and badges. |
| `frontend/src/pages/NautilusPage.jsx` | No change expected | Existing error boundary and page wrapper are sufficient. |
| `backend_nautilus/tests/test_api_backtest.py` | Modify | Add API validation and argv passthrough tests. |
| `frontend/src/components/nautilus/NautilusPanel.test.jsx` | Create if budget allows | Test advanced payload and warning rendering with mocked fetch. |

## Interfaces / Contracts

### `RunBody` additions

Defaults MUST preserve current behavior:

```python
execution_mode: str = "compat_fixed_slippage"
planner_mode: str = "warn"
max_ticks: Optional[int] = None
use_indicator_cache: bool = False
allow_native_experimental: bool = False
```

Validation rules:
- `execution_mode` MUST be one of `compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`.
- `planner_mode` MUST be one of `strict`, `warn`, `compat`.
- `max_ticks` MAY be omitted/`None`; when present it MUST be `>= 1` and maps to CLI `--max-ticks <n>`.
- `nautilus_trade_fill` and `nautilus_l2_fill` MUST return HTTP 400 unless `allow_native_experimental` is true. `nautilus_l2_fill` may still fail in CLI as not implemented; API must not silently downgrade.

Subprocess argv mapping stays list-based, never shell-string-based:
- Always append `--execution-mode <execution_mode>` and `--planner-mode <planner_mode>`.
- Append `--max-ticks <n>` only when provided.
- Append `--use-indicator-cache` only when true.
- Append `--allow-native-experimental` only when true.

`GET /runs/{id}/result` SHOULD expose top-level convenience metadata copied from `metrics`: `execution_mode`, `validation_status`, `actor_plan`, `cache_stats`. Keep `metrics` unchanged for compatibility.

## Frontend Design

Add local state: `executionMode`, `plannerMode`, `maxTicks`, `useIndicatorCache`, `allowNativeExperimental`. Defaults mirror API. The Advanced section renders selects, number input, and checkboxes; native-mode checkbox is only relevant for non-compat execution. Show:
- red banner when selected/result execution mode is native: experimental, not parity-approved;
- validation badge when result `validation_status` exists and is not `VALIDATED`;
- yellow warning banner for `result.actor_plan.warning`;
- cache badge from `cache_stats.cache_mode`, `elapsed_s`, or cached/total day fields if present.

## Testing Strategy

| Layer | What to Test | Approach |
|-------|--------------|----------|
| API unit/integration | Invalid enum values, native gate, `max_ticks` bounds | FastAPI `TestClient`, mocked data/strategy checks. |
| API subprocess | Safe argv passthrough for all flags | Mock `subprocess.Popen`, inspect `call_args[0][0]`; assert no shell string. |
| Frontend | Payload mapping and banners | Add Vitest test only if remaining review budget permits; otherwise verify manually and defer. |

## Migration / Rollout

No migration required. Rollout is additive and default-off for advanced behavior. Rollback removes the new `RunBody` fields, Advanced JSX, metadata convenience fields, and new tests.

## Risks and Review Forecast

- Native modes can be mistaken for production-ready: mitigated by API gate and red banner.
- Cache warnings may vary by CLI path: display best-effort metadata without blocking.
- Rough review workload: backend 80–120 lines, frontend 140–200 lines, tests 80–140 lines. Total likely 300–460 lines; if frontend tests push over 400, split tests or defer them to a second slice.

## Open Questions

- None blocking. Treat 3-day parity as manual/CI documentation or future separate action, not part of this UI slice.
