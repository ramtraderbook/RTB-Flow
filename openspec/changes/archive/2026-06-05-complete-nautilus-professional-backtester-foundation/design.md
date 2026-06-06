# Design: Complete Nautilus Professional Backtester Foundation

**Change ID:** `complete-nautilus-professional-backtester-foundation`
**Date:** 2026-06-05
**Scope:** metadata/docs/gate foundation only; no trading math or fill-model changes.

---

## 1. Design Goals

1. Make current Nautilus migration status honest and durable.
2. Prevent wrong-environment fidelity gate summaries from blocking or misleading native execution.
3. Add a backend-owned result classification contract that CLI/API/UI can display consistently.
4. Clarify cache semantics as screening, not final edge validation.
5. Preserve current trading behavior exactly.

---

## 2. Non-Goals

- Do not change indicator calculations.
- Do not change signal evaluation.
- Do not change position sizing.
- Do not change native order submission/fill ledger logic.
- Do not make `nautilus_trade_fill` the default.
- Do not implement paper/live same-path.
- Do not implement L2/depth fills.
- Do not rewrite cache architecture.

---

## 3. Architecture Overview

### Current relevant flow

```text
scripts/run_fidelity_gates.py
  -> pytest selected gate files
  -> writes fidelity_gates_summary.json

scripts/run_backtest_nautilus.py
  -> get_gate_status()
  -> optionally blocks native if gate_status == failed
  -> runs fresh replay or cache path
  -> writes metrics.json/trades.json/equity.json/report.txt

backend_nautilus/api/backtest_routes.py
  -> launches run_backtest_nautilus.py subprocess
  -> reads metrics.json
  -> returns result to frontend

frontend/src/components/nautilus/NautilusPanel.jsx
  -> renders execution mode, validation status, cache badge, metrics
```

### Target foundation flow

```text
run_fidelity_gates.py
  -> collect_env_metadata()
  -> pytest gates
  -> write summary with env metadata

run_backtest_nautilus.py
  -> get_gate_status()
      -> ignore/downgrade non-Nautilus or legacy summaries to UNTESTED
      -> preserve valid failed summaries as FAILED
  -> classify_result()
      -> SCREENING / VALIDATED / EXPERIMENTAL / BLOCKED
  -> write metrics.json with result_class + gate metadata

API result endpoint
  -> pass through result_class + gate/reconciliation + actor_plan/cache_stats

UI
  -> render result class badge and warnings
```

---

## 4. Fidelity Gate Summary Hardening

### 4.1 Environment metadata collector

Add a helper in `scripts/run_fidelity_gates.py`:

```python
def _environment_metadata() -> dict:
    ...
```

Returns:

```json
{
  "python_executable": "...",
  "python_version": "3.14.3 ...",
  "nautilus_trader_available": true,
  "nautilus_trader_version": "1.227.0",
  "generated_at_utc": "2026-06-05T...Z",
  "cwd": "C:/Users/.../RTB-Flow-v1.0"
}
```

Implementation notes:

- Import `nautilus_trader` inside a `try/except`.
- Version resolution should be defensive:
  - `getattr(nautilus_trader, "__version__", None)` first;
  - fallback to `importlib.metadata.version("nautilus_trader")` if available;
  - omit or set `null` if unknown.
- This is reporting-only. Wall-clock timestamp is acceptable because it does not affect strategy decisions.

### 4.2 Summary schema

Existing fields remain:

```json
{
  "gate_status": "passed|failed|untested",
  "failed_gates": [],
  "untested_gates": [],
  "command": [...],
  "returncode": 0
}
```

Add env fields at top-level for simple consumption:

```json
{
  "python_executable": "...",
  "python_version": "...",
  "nautilus_trader_available": true,
  "nautilus_trader_version": "...",
  "generated_at_utc": "...",
  "cwd": "..."
}
```

Top-level avoids nested parsing churn in existing tests.

---

## 5. Robust `get_gate_status()`

Modify `scripts/run_backtest_nautilus.py::get_gate_status()`.

### 5.1 Resolution rules

| Input summary | Output |
|---------------|--------|
| Missing file | `untested` |
| Invalid JSON | `untested`, with `error` |
| No `nautilus_trader_available` field | `untested`, with `warning="summary_missing_environment_metadata"` |
| `nautilus_trader_available=false` | `untested`, with `warning="summary_generated_without_nautilus_trader"` |
| Valid metadata + failed gates | `failed`, preserve failed gates |
| Valid metadata + passed | `passed` |
| Valid metadata + skipped/untested | `untested`, preserve untested gates |

### 5.2 Rationale

A failed summary generated under Python without Nautilus is not a failed fidelity gate. It is an invalid gate run. Treating it as `untested` is safer than blocking native mode as if determinism/fidelity actually failed.

Valid failed gates still block native execution.

### 5.3 Returned shape

Extend current returned dict with optional metadata:

```python
{
    "gate_status": "untested",
    "failed_gates": [],
    "untested_gates": [...],
    "warning": "summary_generated_without_nautilus_trader",
    "python_executable": "...",
    "nautilus_trader_available": False,
}
```

Do not require every caller to consume new fields.

---

## 6. Result Classification Contract

### 6.1 Constants

Add simple constants in `scripts/run_backtest_nautilus.py` near helper functions:

```python
RESULT_VALIDATED = "VALIDATED"
RESULT_SCREENING = "SCREENING"
RESULT_EXPERIMENTAL = "EXPERIMENTAL"
RESULT_BLOCKED = "BLOCKED"
```

No new enum dependency needed.

### 6.2 Helper

Add:

```python
def _classify_result(*, execution_mode: str, used_cache: bool, gate_status: dict) -> str:
    ...
```

Rules for this slice:

| Condition | Class |
|-----------|-------|
| any cache path used | `SCREENING` |
| `execution_mode == "nautilus_trade_fill"` and gates passed | `VALIDATED` |
| `execution_mode == "nautilus_trade_fill"` and gates not passed | `EXPERIMENTAL` |
| `execution_mode == "compat_fixed_slippage"` and no cache | `VALIDATED` for compatibility baseline |
| unsupported mode rejected | no metrics; CLI prints explicit block |

Note: compat `VALIDATED` here means the run is a deterministic compatibility baseline, not final native paper/live proof. Docs/UI copy should avoid implying it is final real-execution validation.

### 6.3 Metrics fields

Add fields to `metrics` before writing output:

```json
{
  "result_class": "VALIDATED|SCREENING|EXPERIMENTAL|BLOCKED",
  "gate_status": "passed|failed|untested",
  "gate_metadata": {...},
  "cache_source": "none|nautilus_native|legacy_indicator_bridge"
}
```

`cache_stats` already exists in cache paths; keep it. Add `cache_source` to `cache_stats` too if easy.

### 6.4 Placement in runner

There are multiple output branches in `run_backtest_nautilus.py`:

- Nautilus cache path (`args.use_nautilus_cache`)
- legacy indicator cache path (`args.use_indicator_cache`)
- fresh replay path

Create one small metadata helper and call it in each branch immediately before `_write_outputs()` or before report rendering.

Example:

```python
def _annotate_result_class(metrics, *, execution_mode, used_cache, cache_source, gate_status):
    metrics["result_class"] = _classify_result(...)
    metrics["gate_status"] = gate_status.get("gate_status")
    metrics["gate_metadata"] = gate_status
    metrics["cache_source"] = cache_source
```

This reduces duplicated logic.

---

## 7. API Passthrough

Modify `backend_nautilus/api/backtest_routes.py::get_run_result()`.

Current code extracts:

- `execution_mode`
- `validation_status`
- `actor_plan`
- `cache_stats`

Add passthrough:

- `result_class`
- `gate_status`
- `gate_metadata`
- `cache_source`

API should never compute stronger labels. It should use metrics values if present, with safe defaults only for backward compatibility.

Suggested response fields:

```python
{
  "execution_mode": execution_mode,
  "result_class": metrics.get("result_class"),
  "gate_status": metrics.get("gate_status"),
  "gate_metadata": metrics.get("gate_metadata"),
  "cache_source": metrics.get("cache_source"),
  ...
}
```

---

## 8. UI Changes

Modify `frontend/src/components/nautilus/NautilusPanel.jsx`.

### 8.1 Derived state

Add derived variables near existing result metadata:

```js
const resultClass = result?.result_class || m.result_class
const gateStatus = result?.gate_status || m.gate_status
const cacheSource = result?.cache_source || m.cache_source || cacheStats?.cache_source
```

### 8.2 Badges

Render a badge for `resultClass` next to execution mode and validation status.

Color mapping:

| Class | Style |
|-------|-------|
| `VALIDATED` | ok |
| `SCREENING` | warn/info |
| `EXPERIMENTAL` | danger/warn |
| `BLOCKED` | danger |

Reuse existing `S.tag()` and `S.banner()` styles to avoid UI framework changes.

### 8.3 Warnings

Add banners:

- `SCREENING`: "Cache screening result — validate candidates with fresh Nautilus replay before claiming edge."
- `EXPERIMENTAL`: "Experimental result — not fully promoted for edge validation."
- `gateStatus === 'untested'`: "Fidelity gates untested for this result."
- Preserve existing native execution warning, but avoid duplicate wording if `resultClass` already covers it.

### 8.4 Cache label

If `cacheSource` exists, show it in cache badge:

- `Cache: nautilus_native`
- `Cache: legacy_indicator_bridge`
- Existing `cacheStats` day counts remain.

---

## 9. Documentation Updates

### 9.1 `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`

Update current truth section:

- Phase 1 native execution: largely complete for backtest native event ledger.
- Phase 2 gates: complete with CI fixture provisioning.
- Phase 3 cache: partial; cache remains screening.
- Phase 4 paper/live same-path: pending.
- Phase 5 L2/depth: pending.

Add a short status matrix.

### 9.2 `docs/NAUTILUS_COMPLETION_PLAN.md`

Replace stale "fills/PnL still uses TradeSimulator" absolute statements with nuanced current state:

- compat mode uses `TradeSimulator`;
- native backtest mode uses Nautilus event ledger;
- live paper still uses simulator/no exec client;
- migration complete requires paper/live same-path.

### 9.3 `docs/NAUTILUS_BACKTESTER_USAGE.md`

Add:

- result classification definitions;
- gate summary env warning;
- cache source definitions;
- benchmark baseline commands.

### 9.4 `CLAUDE.md`

Only adjust if the status table still contradicts current state. Keep concise.

---

## 10. Tests

### 10.1 Gate runner tests

Extend `backend_nautilus/tests/test_run_fidelity_gates.py`:

- summary includes env metadata;
- `_gate_result` unchanged for pass/fail/skip;
- optional direct test for `_environment_metadata()` shape, with flexible version assertions.

### 10.2 Gate status tests

Extend `backend_nautilus/tests/test_run_backtest_nautilus.py`:

- wrong-env summary -> `untested` + warning;
- legacy summary without env metadata -> `untested` + warning;
- valid failed summary -> `failed`;
- valid passed summary -> `passed`;
- invalid JSON -> `untested`.

### 10.3 Result classification tests

Add tests for `_classify_result()` and/or `_annotate_result_class()`:

- cache -> `SCREENING`;
- fresh native + passed -> `VALIDATED`;
- fresh native + untested -> `EXPERIMENTAL`;
- fresh compat -> `VALIDATED`.

### 10.4 API tests

Extend existing API result metadata test in `test_api_backtest.py` to include:

- `result_class`;
- `gate_status`;
- `gate_metadata`;
- `cache_source`.

### 10.5 UI tests

If keeping this slice small, add no new Vitest unless the JSX change becomes non-trivial. Manual visual check remains acceptable only if backend tests cover metadata. If touching many UI branches, add a focused `NautilusPanel` render test in a follow-up UI-specific SDD change.

---

## 11. Verification Commands

```bash
python -m pytest backend_nautilus/tests/test_api_backtest.py -q
python -m pytest backend_nautilus/tests/test_run_fidelity_gates.py backend_nautilus/tests/test_run_backtest_nautilus.py -q
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe scripts/run_fidelity_gates.py
```

Do not run a build.

---

## 12. Review Workload Forecast

Estimated changed lines:

| Area | Estimate |
|------|----------|
| gate summary + status helpers | 60-100 |
| result metadata/classification | 50-90 |
| API passthrough | 10-25 |
| UI badges/warnings | 30-60 |
| tests | 100-160 |
| docs | 120-220 |

Total likely: **370-650 lines** depending doc size.

Recommendation:

- Keep one SDD change, but split implementation into reviewable commits/slices.
- If code diff exceeds 400 before docs, commit code/tests separately from docs or use chained PR strategy.

---

## 13. Safety Notes

- `generated_at_utc` and benchmark elapsed times are allowed wall-clock uses because they are reporting-only.
- Do not read gate status inside indicator/strategy decision paths.
- UI must be a renderer of backend metadata, not an authority that upgrades confidence.
- Keep default execution mode unchanged.
