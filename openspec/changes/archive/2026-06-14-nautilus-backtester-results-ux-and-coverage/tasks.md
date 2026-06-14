# Tasks: Nautilus Backtester Results UX & Test Coverage

**Change:** `nautilus-backtester-results-ux-and-coverage`
**Delivery:** 2 work-unit commits to `master` (no GitHub PRs — solo repo).
**Spec refs:** C1 (per-trade table), C2 (export), C3 (breakdowns), B (vitest coverage).

---

## Review Workload Forecast

| Metric | Value |
|---|---|
| Estimated changed lines | ~520–620 |
| 400-line budget risk | **Medium-High** |
| Chained PRs recommended | **Yes** (split per commits below) |
| Decision needed before apply | **Yes — resolved: 2 work-unit commits** |

---

## COMMIT 1 — Features (C1 + C2 + C3 + metrics.py + export util + util test)

All tasks in this commit are sequential (each builds on the previous file or import).

---

### TASK 1.1 [x] — `backend_nautilus/backtest/metrics.py`: add `avg_pnl` to `by_market_mode`
**Spec:** C3 — by-market-mode table includes `avg_pnl` when present.
**File:** `C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend_nautilus\backtest\metrics.py`
**DONE: sha 6510eb7**

---

### TASK 1.2 [x] — `frontend/src/utils/exportNautilus.js`: create export util
**Spec:** C2 — client-side Blob export, no backend call.
**File:** `C:\Users\ramir\Desktop\RTB-Flow-v1.0\frontend\src\utils\exportNautilus.js` *(new file)*
**DONE: sha 6510eb7**

---

### TASK 1.3 [x] — `frontend/src/utils/exportNautilus.test.jsx`: unit tests for export util
**Spec:** C2 scenarios (CSV header, rows, empty array, JSON export).
**File:** `C:\Users\ramir\Desktop\RTB-Flow-v1.0\frontend\src\utils\exportNautilus.test.jsx` *(new file)*
**DONE: 11/11 pass. sha 6510eb7**

---

### TASK 1.4 [x] — `frontend/src/components/nautilus/NautilusPanel.jsx`: wire results UX
**Spec:** C1 (trades table), C2 (export buttons), C3 (breakdowns).
**File:** `C:\Users\ramir\Desktop\RTB-Flow-v1.0\frontend\src\components\nautilus\NautilusPanel.jsx`
**DONE: sha 6510eb7**

---

## COMMIT 2 — Component Tests (Workstream B)

Tasks 2.1–2.6 are complete; all tests pass.

---

### TASK 2.1 [x] — `RollingMetricsBar.test.jsx`
**Spec:** B — baseline Vitest coverage, pure presentational.
**File:** `C:\Users\ramir\Desktop\RTB-Flow-v1.0\frontend\src\components\nautilus\RollingMetricsBar.test.jsx` *(new)*
**DONE: sha 123a844**

---

### TASK 2.2 [x] — `SignalLog.test.jsx`
**Spec:** B — baseline Vitest coverage, local state for expand.
**File:** `C:\Users\ramir\Desktop\RTB-Flow-v1.0\frontend\src\components\nautilus\SignalLog.test.jsx` *(new)*
**DONE: sha 123a844**

---

### TASK 2.3 [x] — `TradesDetailTable.test.jsx`
**Spec:** B — medium complexity; virtualizer mock required.
**File:** `C:\Users\ramir\Desktop\RTB-Flow-v1.0\frontend\src\components\nautilus\TradesDetailTable.test.jsx` *(new)*
**DONE: sha 123a844**

---

### TASK 2.4 [x] — `OHLCChart.test.jsx`
**Spec:** B — recharts jsdom width=0 workaround.
**File:** `C:\Users\ramir\Desktop\RTB-Flow-v1.0\frontend\src\components\nautilus\OHLCChart.test.jsx` *(new)*
**DONE: sha 123a844**

---

### TASK 2.5 [x] — `NautilusPanel.test.jsx`
**Spec:** B (component coverage) + C1/C2/C3 integration assertions.
**File:** `C:\Users\ramir\Desktop\RTB-Flow-v1.0\frontend\src\components\nautilus\NautilusPanel.test.jsx` *(new)*
**DONE: sha 123a844**

---

### TASK 2.6 [x] — `NautilusLivePanel.test.jsx`
**Spec:** B — WS hook mock required.
**File:** `C:\Users\ramir\Desktop\RTB-Flow-v1.0\frontend\src\components\nautilus\NautilusLivePanel.test.jsx` *(new)*
**DONE: sha 123a844**

---

## Verification (Final)

### After Commit 1:
- Backend: 29 passed, 3 skipped (pre-confirmed).
- Frontend: 38/38 pass.

### After Commit 2:
- Frontend: 89/89 pass (full suite, 10 test files).

---

## Status: COMPLETE

All tasks 1.1–2.6 are checked and complete. Both commits (6510eb7, 123a844) are integrated into master.
