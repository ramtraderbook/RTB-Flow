# Tasks — SDD-3 / PR2: Record → Replay → Parity (WU 4.1/4.2/4.3)

> Change: `nautilus-paper-live-same-path` · Slice: PR2
> Capability: `paper-replay-parity`
> Delivery: single PR · stacked-to-main · strict_tdd · `.venv-nautilus` (Py3.14)
> Test runner: `C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/...`

---

## Dependency Graph

```
T1 (RED unit tests)
  └─→ T2 (GREEN LiveTradeRecorder impl)
         ├─→ T3 (wire run_live_nautilus.py)   ─┐
         └─→ T4 (author synthetic fixture)     ─┴─→ T5 (RED→GREEN parity gate)
```

T3 and T4 are **independent of each other** and can run in parallel after T2.
T5 must come after T4 (fixture required) and logically after T3 (wiring shapes the session path).

---

## Tasks

### T1 — [x] [RED] Write failing unit tests for `LiveTradeRecorder`

**Spec requirements**: REQ-1 (schema contract), REQ-3 (append-safe / gap-honest)
**Phase**: RED — tests MUST fail before T2 begins.
**Mode**: sequential, first task.

**File to create**: `backend_nautilus/tests/test_live_recorder.py`

Test cases (each must fail initially):
1. `test_schema_columns_and_dtypes` — feed synthetic TradeTick objects → call recorder flush → load via `DataLoader.load_agg_trades` → assert columns are exactly `[timestamp, price, quantity, is_buyer_maker]` with dtypes `[int64, float64, float64, bool]`.
2. `test_timestamp_is_embedded_exchange_ts` — assert stored `timestamp` equals `tick.ts_event // 1_000_000`; assert it does NOT equal a captured `time.time_ns() // 1_000_000` value inserted at tick reception.
3. `test_is_buyer_maker_aggressor_seller` — feed ticks with `aggressor_side == AggressorSide.SELLER` → assert `is_buyer_maker == True`; feed ticks with `aggressor_side == AggressorSide.BUYER` → assert `is_buyer_maker == False`.
4. `test_utc_day_bucket` — feed ticks spanning midnight UTC → assert rows split into two day files named `YYYY-MM-DD.parquet` by embedded ts date.
5. `test_append_safety` — flush twice within same day → assert final parquet contains rows from both flushes, monotonically non-decreasing by timestamp.
6. `test_reconnect_dup_dropped_by_trade_id` — insert same trade_id twice → assert only one row written; insert ticks with identical (ts, price, qty, side) but different trade_ids → assert BOTH rows written (value-dedup must NOT be used).

**Verification**: `.../.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_live_recorder.py -v` → all 6 tests FAIL (ImportError or assertion failure expected).

---

### T2 — [x] [GREEN] Implement `LiveTradeRecorder`

**Spec requirements**: REQ-1, REQ-2, REQ-3, REQ-4
**Phase**: GREEN — T1 tests must all PASS after this task.
**Mode**: sequential after T1.

**Files to create**:
- `backend_nautilus/live/__init__.py` (empty, if not present)
- `backend_nautilus/live/live_recorder.py`

**Implementation contract** (from ADR-006/007/008):

```python
class LiveTradeRecorder(Actor):
    def __init__(
        self,
        capture_root: str,           # e.g. "data/live_capture"
        symbol: str = "btcusdt",
        session_id: str | None = None,     # UTC start stamp; auto-generated if None
        buffer_size: int = 5000,
        periodic_flush_s: int = 60,
    ): ...
    def on_start(self): self.subscribe_trade_ticks(INSTRUMENT_ID)
    def on_trade_tick(self, tick: TradeTick): ...   # buffer only, non-blocking
    def on_stop(self): ...                          # final flush
    def flush(self): ...                            # write-then-clear + flush-lock
```

**Schema** (load-bearing — wrong names = silent replay failure):
| Column | dtype | Source |
|--------|-------|--------|
| `timestamp` | int64 | `tick.ts_event // 1_000_000` (ms) |
| `price` | float64 | `float(tick.price)` |
| `quantity` | float64 | `float(tick.size)` |
| `is_buyer_maker` | bool | `tick.aggressor_side == AggressorSide.SELLER` |

**Key implementation rules**:
- Capture path: `{capture_root}/{SESSION}/btcusdt/aggTrades/YYYY-MM-DD.parquet` — NEVER `data/btcusdt/aggTrades/`.
- Day-bucket by UTC date of embedded ts (same pattern as `depth_hf_recorder._write_parquet`).
- Flush pattern: write-then-clear with a `_flush_lock` so periodic and on_stop flush never race.
- Parquet write offloaded via `ThreadPoolExecutor` (off the engine thread — ADR-007).
- Reconnect dedup: bounded `_seen_trade_ids: set[int]` with eviction when size exceeds `buffer_size * 2` (or a `deque` maxlen approach); drop only exact trade_id repeats.
- Rows sorted ascending by `timestamp` on write.

**Verification**: `.../.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_live_recorder.py -v` → all 6 tests PASS.

---

### T3 — [x] Wire `LiveTradeRecorder` into `scripts/run_live_nautilus.py`

**Spec requirements**: REQ-2 (SAFETY — default session path), REQ-3 (on_stop flush lifecycle)
**Phase**: implementation (no test of its own; T2 unit tests cover recorder behavior).
**Mode**: sequential after T2; parallel with T4.

**File to modify**: `scripts/run_live_nautilus.py`

**Changes**:
1. Import `LiveTradeRecorder` from `backend_nautilus.live.live_recorder`.
2. Instantiate the recorder before `node.start()`:
   ```python
   recorder = LiveTradeRecorder(capture_root="data/live_capture")
   node.trader.add_actor(recorder)
   ```
3. In the shutdown `finally` block (before `node.dispose()`), call `recorder.flush()` to ensure the in-memory buffer is flushed even on a SIGINT/crash path.
4. Log the session capture path at INFO level so the operator knows where to find the capture for replay.

**Invariant check**: confirm no existing code in `run_live_nautilus.py` writes to `data/btcusdt/aggTrades/`. If found, flag as a bug (out of this PR's scope but must not be silently bypassed).

**Verification** (manual, not CI): `python scripts/run_live_nautilus.py --help` runs without import error; startup log shows expected capture path.

---

### T4 — [x] Author synthetic capture fixture

**Spec requirements**: REQ-6 (CI runs on synthetic data — no live network)
**Phase**: fixture authoring (infrastructure for T5).
**Mode**: sequential after T2 (schema must be stable); parallel with T3.

**Files to create**:
```
backend_nautilus/tests/fixtures/live_capture/
    btcusdt/
        aggTrades/
            2026-06-10.parquet      ← synthetic ticks
    expected_trades.json            ← frozen expected trade list
```

**Fixture spec**:
- `2026-06-10.parquet`: ~200-400 synthetic ticks spread across 3 complete 5m bars (bar 0, 1, 2 anchored at e.g. 08:00–08:15 UTC).  Schema: `[timestamp(int64), price(float64), quantity(float64), is_buyer_maker(bool)]`.
- Tick distribution must be sufficient for the strategy under test (e.g. `momentum_long` or a dedicated minimal test strategy) to emit at least 2 trades — one per direction or two in the same direction — across bars, so the bar-window assertion is exercisable.
- `expected_trades.json`: frozen list of dicts matching the shape of `native_trades_for_metrics()` output (`direction`, `entry_time_ns`, `exit_reason`, ...) — produced by running the replay harness once on the fixture and serializing the result. Once frozen, this file is NOT regenerated automatically; changes require explicit authorship (preserves determinism).

**Authoring approach**:
1. Write a one-off helper script (e.g. `scripts/gen_parity_fixture.py`) to generate the parquet with known prices/sizes that trigger signal conditions.
2. Run it once under `.venv-nautilus` against the replay harness; capture stdout trade list.
3. Serialize to `expected_trades.json`.
4. Delete or archive the helper script after the fixture is stable (fixture files are committed; generator script is not required in CI).

**Verification**: `DataLoader.load_agg_trades("2026-06-10")` (pointing at fixture dir) loads cleanly; replay harness produces ≥2 trades when run on the fixture.

---

### T5 — [x] [RED→GREEN] Write and pass parity gate test

**Spec requirements**: REQ-5 (parity gate), REQ-6 (CI synthetic, no network, not collected by default pytest)
**Phase**: RED → GREEN in one task (the test file IS the gate implementation; no separate production code).
**Mode**: sequential after T4.

**File to create**: `backend_nautilus/tests/test_paper_parity.py`

**RED sub-step**: Write the test with all assertions. On first run (before expected_trades.json is finalized), some assertions may fail due to structural divergence — that is the RED state.

**GREEN sub-step**: Align `expected_trades.json` with actual replay output for the fixture (one-time freeze), then confirm all assertions pass.

**Test structure**:

```python
# Must NOT be collected by default pytest (backend/tests scope)
# Ensure conftest or pytest.ini excludes backend_nautilus/tests from default run
# or mark: pytestmark = pytest.mark.nautilus

def test_paper_replay_parity():
    fixture_dir = "backend_nautilus/tests/fixtures/live_capture"
    expected = load_json("backend_nautilus/tests/fixtures/expected_trades.json")
    actual = run_replay_on_fixture(fixture_dir, ...)  # engine_runner harness

    assert len(actual) == len(expected), f"trade_count mismatch: {len(actual)} != {len(expected)}"
    for i, (a, e) in enumerate(zip(actual, expected)):
        assert a["direction"] == e["direction"], f"direction mismatch at trade {i}"
        assert a["exit_reason"] == e["exit_reason"], f"exit_reason mismatch at trade {i}"
        bar_a = a["entry_time_ns"] // 300_000_000_000
        bar_e = e["entry_time_ns"] // 300_000_000_000
        assert abs(bar_a - bar_e) <= 1, f"bar-window mismatch at trade {i}: {bar_a} vs {bar_e}"
        # PnL and tick-level timestamps are NOT asserted (by design)
```

**Invariant checks**:
- `trade_count` equality checked BEFORE per-trade assertions (fails fast on structural divergence).
- ±1 tolerance scope comment: "absorbs last-tick-of-bar boundary jitter only — never widen to hide missing/flipped/differently-exited trades."
- Test marked to NOT run under default `pytest` (standard venv, `testpaths = backend/tests`).

**Verification**: `.../.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_paper_parity.py -v` → PASSES. Default `pytest` (standard venv) → test NOT collected.

---

## Spec-to-Task Traceability

| Spec Requirement | Tasks |
|-----------------|-------|
| REQ-1: Recorder writes DataLoader-compatible parquet | T1, T2 |
| REQ-2: Capture writes to separate path — never overwrites historical data | T2, T3 |
| REQ-3: Recorder is append-safe and gap-honest | T1, T2 |
| REQ-4: Replay through existing backtester is deterministic | T2 (recorder schema determinism); T5 (gate asserts it) |
| REQ-5: Parity gate asserts structural bar-granularity equivalence | T5 |
| REQ-6: CI gate runs on synthetic data — no live network required | T4, T5 |

---

## Review Workload Forecast

| Metric | Estimate |
|--------|----------|
| `live_recorder.py` (new) | ~120 lines |
| `test_live_recorder.py` (new) | ~100 lines |
| `run_live_nautilus.py` (edit) | ~20 lines |
| `test_paper_parity.py` (new) | ~80 lines |
| Fixture files (parquet + JSON) | not counted as code |
| **Total Python lines** | **~320 lines** |
| 400-line budget risk | **Low** |
| Chained PRs recommended | **No** |
| Decision needed before apply | **No** |

**Verdict**: single PR, Low risk. No split required. `size:exception` not needed.

---

## Non-Goals (do NOT implement in this PR)

- PR1 fill path (`PaperExecutionClient`, `SandboxLiveExecClientFactory`, `_native_ledger`)
- WU 4.5 testnet execution client; WU 4.6 promotion doc
- Depth/L2 recording (Phase 5)
- Nautilus catalog format (`StreamingFeatherWriter` / `ParquetDataCatalog`)
- Exact PnL parity assertion
- Real capital or production deployment
- Real live network capture — this is a documented operator step, NOT a CI task
