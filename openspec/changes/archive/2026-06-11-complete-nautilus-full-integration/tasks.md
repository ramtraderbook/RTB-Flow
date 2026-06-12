# Tasks: B1 — promote-nautilus-native-default ✅ COMPLETED

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~320–380 (additions + deletions) |
| 400-line budget risk | Low |
| Chained PRs recommended | No |
| Suggested split | Single PR |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Low

---

## Phase 1: Config + CLI Defaults ✅

### 1.1 — TDD: Add failing test for native default in BacktestConfig

**File:** `backend_nautilus/tests/test_config_defaults.py` (new)

```python
# WRITE TEST FIRST
def test_backtest_config_defaults_to_nautilus_trade_fill():
    from backend_nautilus.backtest.config import BacktestConfig
    cfg = BacktestConfig(strategy_file="dummy.yaml")
    assert cfg.execution_mode == "nautilus_trade_fill"

def test_backtest_config_accepts_compat_fallback_explicitly():
    cfg = BacktestConfig(strategy_file="dummy.yaml", execution_mode="compat_fixed_slippage")
    assert cfg.execution_mode == "compat_fixed_slippage"
```

**Run:**
```bash
# From .venv-nautilus — tests live in backend_nautilus/tests/
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_config_defaults.py -v
```
Expected: **FAIL** (current default is `compat_fixed_slippage`).

### 1.2 — Implement: Change default in BacktestConfig

**File:** `backend_nautilus/backtest/config.py`

```python
# OLD (line 30):
execution_mode: ExecutionMode = "compat_fixed_slippage"

# NEW:
execution_mode: ExecutionMode = "nautilus_trade_fill"
```

### 1.3 — TDD: Add failing test for CLI default

**File:** `backend_nautilus/tests/test_cli_defaults.py` (new)

```python
# WRITE TEST FIRST
def test_cli_defaults_to_nautilus_trade_fill(tmp_path):
    from scripts.run_backtest_nautilus import _parse_args
    args = _parse_args(["--strategy", "test_strategy", "--from", "2026-03-10", "--to", "2026-03-10"])
    assert args.execution_mode == "nautilus_trade_fill"

def test_cli_rejects_allow_native_experimental():
    from scripts.run_backtest_nautilus import _parse_args
    import pytest
    with pytest.raises(SystemExit):
        _parse_args(["--strategy", "test", "--from", "2026-03-10", "--to", "2026-03-10",
                     "--allow-native-experimental"])
```

### 1.4 — Implement: Change CLI default + remove --allow-native-experimental

**File:** `scripts/run_backtest_nautilus.py`

| Location | Change |
|----------|--------|
| Line 150 `default="compat_fixed_slippage"` | Change to `"nautilus_trade_fill"` |
| Lines 149-154 help text | Update to remove "experimental" and mark `compat_fixed_slippage` as fallback |
| Lines 156-159 `--allow-native-experimental` | Remove entirely |
| Lines 161-164 `--force-native` | Remove (obsolete — native is now default) |
| Add new hard-reject block for failed native gates | See `_check_fidelity_gates()` section |

**Run:**
```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_cli_defaults.py -v
```
Expected: **PASS** after changes.

### 1.5 — Implement: Add hard-reject on failed native gates

**File:** `scripts/run_backtest_nautilus.py`

Add gate-check block after CLI parsing, before `_run_replay()`:

```python
def _check_native_gate_status() -> bool:
    """Return True if all gates passed. Hard-exit with code 1 if any failed."""
    # Check fidelity_gates_summary.json from prior run
    # For fresh replay, gates are run inline — this is for cache/replay paths
    ...

# In main(): after args parse, before engine init
if args.execution_mode == "nautilus_trade_fill":
    if not _check_native_gate_status():
        sys.exit(1)
```

---

## Phase 2: Strategy + Metrics Metadata Cleanup ✅

### 2.1 — TDD: Write failing test that asserts no native_experimental field in metrics

**File:** `backend_nautilus/tests/test_native_metrics_no_experimental.py` (new)

```python
def test_annotate_native_execution_metrics_omits_native_experimental():
    from scripts.run_backtest_nautilus import _annotate_native_execution_metrics
    metrics = {}
    _annotate_native_execution_metrics(
        metrics=metrics, all_trades=[], closed_trades_for_metrics=0
    )
    assert "native_experimental" not in metrics
    assert "native_warning" not in metrics
    assert "native_parity_status" not in metrics
    # Gate status fields remain
    assert "native_fill_model" in metrics

def test_native_mode_metrics_has_gate_status_passed():
    from scripts.run_backtest_nautilus import _annotate_native_execution_metrics
    metrics = {}
    _annotate_native_execution_metrics(
        metrics=metrics, all_trades=[], closed_trades_for_metrics=0
    )
    assert "gate_status" in metrics or metrics.get("result_class") in ("VALIDATED", "EXPERIMENTAL", "BLOCKED")
```

**Run:**
```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_native_metrics_no_experimental.py -v
```
Expected: **FAIL** (currently emits `native_experimental: True`, `native_warning`, `native_parity_status`).

### 2.2 — Implement: Remove native_experimental emission from _annotate_native_execution_metrics

**File:** `scripts/run_backtest_nautilus.py` (search for `_annotate_native_execution_metrics`)

Remove or comment out:
```python
# DELETE these lines from the function:
metrics["native_experimental"] = True
metrics["native_warning"] = "native is experimental"
# and the conditional block that sets native_parity_status = "experimental_not_parity_approved"
```

Keep: `native_fill_model`, `native_fee_model`, `native_avg_entry_fill_delta`, `native_avg_exit_fill_delta`, `native_total_trades_exported`, `native_closed_trades_for_metrics`, `native_open_trades` — these are diagnostic fields, not classification.

### 2.3 — TDD: Write failing test for report text without experimental labels

**File:** `backend_nautilus/tests/test_report_text_no_experimental.py` (new)

```python
def test_report_text_native_mode_has_no_experimental_label():
    from scripts.run_backtest_nautilus import _build_report_text
    report = _build_report_text(
        strategy_name="test", date_from="2026-03-10", date_to="2026-03-10",
        capital=500.0, leverage=5, slippage_pct=0.01, fees_pct=0.055,
        execution_mode="nautilus_trade_fill",
        metrics={"total_trades": 1, "win_rate": 50.0, "total_pnl": 1.0,
                 "total_pnl_pct": 0.2, "max_drawdown_pct": 0.1,
                 "profit_factor": 1.5, "sharpe_ratio": 0.5,
                 "avg_trade": 1.0, "max_win": 2.0, "max_loss": -1.0,
                 "trade_count": 1, "result_class": "VALIDATED",
                 "gate_status": "passed", "execution_mode": "nautilus_trade_fill"},
        trades=[], execution_seconds=1.0, error_msg=None
    )
    assert "experimental" not in report.lower()
    assert "native is experimental" not in report.lower()
```

**Run:**
```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_report_text_no_experimental.py -v
```
Expected: **FAIL** (report currently includes "Experimental" block).

### 2.4 — Implement: Update _build_report_text to remove experimental block

**File:** `scripts/run_backtest_nautilus.py` (search for `_build_report_text`)

Remove or replace the "Experimental — native execution" block. Keep result_class and gate_status display.

### 2.5 — Implement: Remove native_experimental emission from yaml_signal_strategy.py

**File:** `backend_nautilus/signals/yaml_signal_strategy.py`

Search for all places that set `native_experimental`, `native_warning`, `native_parity_status`. Remove or update to emit via diagnostics only (not classification fields).

```python
# SEARCH: grep -n "native_experimental\|native_warning\|native_parity_status" backend_nautilus/signals/yaml_signal_strategy.py
# REMOVE or update:
```

### 2.6 — Update existing tests that assert native_experimental=True

**Files:** `backend_nautilus/tests/test_run_backtest_nautilus.py` (lines 283-343), `backend_nautilus/tests/test_api_backtest.py` (lines 233-423)

These tests currently assert `native_experimental is True` and `native_parity_status == "experimental_not_parity_approved"`. Update to assert the field is absent or that `result_class` drives classification instead.

```python
# test_run_backtest_nautilus.py — update expectations:
# OLD: assert metrics["native_experimental"] is True
# NEW: assert "native_experimental" not in metrics
# OLD: assert metrics["native_parity_status"] == "experimental_not_parity_approved"
# NEW: assert metrics.get("result_class") in ("VALIDATED", "EXPERIMENTAL", "BLOCKED")

# test_api_backtest.py — update:
# OLD: assert data["native_experimental"] is True
# NEW: assert "native_experimental" not in data
```

---

## Phase 3: API Cleanup ✅

### 3.1 — TDD: Write failing tests for API default + field removal

**File:** `backend_nautilus/tests/test_api_native_default.py` (new)

```python
def test_run_request_body_without_allow_native_experimental_is_accepted(client, tmp_path):
    # allow_native_experimental field removed; body without it must not 400
    body = {
        "strategy": "diagnostic_vwap_tap_fidelity",
        "date_from": "2026-03-10",
        "date_to": "2026-03-10",
    }
    # Must not raise validation error
    resp = client.post(f"{_BASE}/run", json=body)
    assert resp.status_code in (200, 400)  # 400 only if strategy not found, not field

def test_run_response_excludes_native_experimental_field(client, tmp_path):
    # After change, response must not contain native_experimental
    ...
    assert "native_experimental" not in data
```

### 3.2 — Implement: Remove allow_native_experimental from API models and routes

**File:** `backend_nautilus/api/backtest_routes.py`

| Location | Change |
|----------|--------|
| Line 110 `allow_native_experimental: bool = False` in `RunRequest` | Remove field entirely |
| Line 127 `self.allow_native_experimental` | Remove from `__init__` |
| Line 160 `"allow_native_experimental": ...` | Remove from to_dict() |
| Lines 174-176 `native_experimental`, `native_parity_status` in `to_dict()` | Remove — classification via `result_class` + `gate_status` |
| Line 499 `allow_native_experimental: bool = False` | Remove from `RunRequestBody` |
| Line 623 `allow_native_experimental=body.allow_native_experimental` | Remove from `_build_cli_args()` |
| Line 674 `if body.allow_native_experimental:` | Remove block |
| Lines 838-840 `native_experimental`, `native_parity_status` in `_build_run_response()` | Remove |

Keep: `execution_mode`, `result_class`, `gate_status`, `cache_source` — these are the authoritative fields.

### 3.3 — Update test_api_backtest.py expectations for removed fields

**File:** `backend_nautilus/tests/test_api_backtest.py`

Update or remove tests that assert `native_experimental`, `native_parity_status` presence, `X-Native-Experimental` headers.

---

## Phase 4: UI Updates ✅

### 4.1 — TDD: Snapshot/visual checklist for UI changes

No automated component tests exist for `NautilusPanel.jsx`. Verify manually via checklist:

- [x] Execution mode selector defaults to `nautilus_trade_fill`
- [x] No "Experimental — native execution is not parity-approved" banner
- [x] No `allow native experimental` checkbox in ADVANCED section
- [x] `resultExecutionMode = "nautilus_trade_fill"` renders green (`ok` style) badge
- [x] `resultExecutionMode = "compat_fixed_slippage"` renders neutral/fallback badge
- [x] SCREENING banner preserved for cache results (regardless of mode)
- [x] Parity gate banner updated: no longer says "manual/CI"; references CI gate suite

### 4.2 — Implement: Update NautilusPanel.jsx execution mode selector default

**File:** `frontend/src/components/nautilus/NautilusPanel.jsx`

```javascript
// SEARCH: executionMode state initialization
// OLD:
const [executionMode, setExecutionMode] = useState('compat_fixed_slippage');
// NEW:
const [executionMode, setExecutionMode] = useState('nautilus_trade_fill');
```

### 4.3 — Implement: Remove experimental checkbox and danger banner

**File:** `frontend/src/components/nautilus/NautilusPanel.jsx`

Search for `allowNativeExperimental` state and remove:
- `allowNativeExperimental` state variable
- Checkbox in ADVANCED section rendering `allowNativeExperimental`
- Danger banner "Experimental — native execution is not parity-approved"

### 4.4 — Implement: Update execution mode badge styles

**File:** `frontend/src/components/nautilus/NautilusPanel.jsx`

```javascript
// OLD (line ~870): resultExecutionMode !== 'compat_fixed_slippage' → danger style
// NEW: resultExecutionMode === 'nautilus_trade_fill' → ok (green) style
//         resultExecutionMode === 'compat_fixed_slippage' → neutral fallback style
```

### 4.5 — Implement: Update parity gate banner text

**File:** `frontend/src/components/nautilus/NautilusPanel.jsx`

Search for the static parity gate warning (`S.banner('warn')` with "3-day parity gate is manual/CI") and replace with text referencing CI gate suite and gate status → result_class relationship.

---

## Phase 5: Documentation Updates ✅

### 5.1 — Update CLAUDE.md project status table

**File:** `CLAUDE.md`

In the project status table (Paso 5 Nautilus backtester row), update:
- Default execution mode: `compat_fixed_slippage` → `nautilus_trade_fill`
- Notes: add that native is default, compat is fallback, experimental metadata removed

### 5.2 — Update NAUTILUS_COMPLETION_PLAN.md status table

**File:** `docs/NAUTILUS_COMPLETION_PLAN.md`

Mark the following items as complete:
- `nautilus_trade_fill` functional → ✅
- `native_experimental` metadata removed → ✅
- Default execution mode promoted → ✅

Update "Next Actions" to reference B2-B4 follow-up changes.

### 5.3 — Update NAUTILUS_BACKTESTER_USAGE.md

**File:** `docs/NAUTILUS_BACKTESTER_USAGE.md`

| Section | Change |
|---------|--------|
| CLI default | Update `--execution-mode` help to show `nautilus_trade_fill` as default, `compat_fixed_slippage` as fallback |
| Remove `--allow-native-experimental` from documented flags | Remove from flags table |
| Remove `--force-native` from documented flags | Remove from flags table |
| Execution modes table | Update default column to `nautilus_trade_fill` |
| Parity gate section | Update to reference automated CI gate suite (B1 deliverable), not manual/CI |
| Result class section | Update to explain native default + compat fallback classification |

---

## Phase 6: New Parity CI Gate Test ✅

### 6.1 — Implement: test_parity_ci_gate.py

**File:** `backend_nautilus/tests/test_parity_ci_gate.py` (new)

This is the **B1 deliverable** that satisfies the fidelity spec's automated parity requirement.

```python
"""Automated compat-vs-native structural parity — B1 promotion gate.

Runs both execution modes on the same 1-day dataset with diagnostic_vwap_tap_fidelity
strategy and asserts trade_count, direction sequence, exit_reason, and PnL within 1%.
Requires .venv-nautilus. Skips if nautilus_trader or fixture data unavailable."""

import pytest
import subprocess
import json
import os

# Uses the same fixture data as test_run_backtest_nautilus.py
TEST_STRATEGY = "diagnostic_vwap_tap_fidelity"
TEST_DAY = "2026-03-10"
TEST_RANGE = f"--from {TEST_DAY} --to {TEST_DAY}"

def test_parity_trade_count_exact_match(tmp_path):
    """Native and compat produce exactly the same trade count on 1-day test."""
    # Run compat
    result_compat = _run_backtest(execution_mode="compat_fixed_slippage", tmp_path=tmp_path)
    # Run native
    result_native = _run_backtest(execution_mode="nautilus_trade_fill", tmp_path=tmp_path)
    
    assert result_compat["trade_count"] == result_native["trade_count"], \
        f"Trade count mismatch: compat={result_compat['trade_count']} native={result_native['trade_count']}"

def test_parity_direction_sequence_exact_match(tmp_path):
    """Direction sequence (LONG/SHORT) is identical between modes."""
    ...

def test_parity_exit_reason_exact_match(tmp_path):
    """Exit reason per trade is identical between modes."""
    ...

def test_parity_pnl_within_1_percent(tmp_path):
    """PnL per trade matches within 1% tolerance."""
    ...
```

**Run:**
```bash
# From .venv-nautilus
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
    backend_nautilus/tests/test_parity_ci_gate.py -v
```

**CI integration:** Add to CI pipeline after `pytest backend_nautilus/tests/` in `.github/workflows/`.

---

## Phase 7: Rollback Reference (NOT implementation tasks — do not count toward completion)

> These are reference items only. Rollback was not needed. B1 passed verify with all implementation tasks complete.
> Archive status should reflect actual implementation completion, not unchecked rollback stubs.

- 7.1 Revert `backend_nautilus/backtest/config.py` line 30 default to `compat_fixed_slippage`
- 7.2 Revert `scripts/run_backtest_nautilus.py` CLI default + restore `--allow-native-experimental` + `--force-native`
- 7.3 Restore `native_experimental`, `native_warning`, `native_parity_status` emission in `scripts/run_backtest_nautilus.py` and `yaml_signal_strategy.py`
- 7.4 Restore `allow_native_experimental` field and headers in `backend_nautilus/api/backtest_routes.py`
- 7.5 Revert `NautilusPanel.jsx` default, restore experimental checkbox and danger banner
- 7.6 Revert docs to prior state

---

## Implementation Order

```
1. Phase 1 (config.py + CLI) — foundation, no other files depend on this
2. Phase 2 (strategy metrics) — affects run_backtest_nautilus.py output contract
3. Phase 3 (API) — depends on Phase 1 CLI changes (same execution_mode default propagates)
4. Phase 4 (UI) — depends on Phase 3 API response shape
5. Phase 5 (docs) — document the completed state
6. Phase 6 (parity CI test) — verification gate, run after all code changes
7. Phase 7 (rollback) — only if something breaks
```

---

## Follow-Up Changes (Out of Scope for B1)

| Change | Purpose |
|--------|---------|
| B2: `nautilus-automated-parity-gates` | 30-day expanded parity, performance CI targets, auto-rerun compat baseline |
| B3: `nautilus-mass-batch-generator-integration` | Route Generator mass batch through Nautilus-native cache |
| B4: `nautilus-testnet-automation` | Automated testnet smoke checklist, CI gate |
| B5: `nautilus-real-capital-readiness` | Mainnet guards, position reconciliation, operator enable (blocked until testnet sustained PnL) |