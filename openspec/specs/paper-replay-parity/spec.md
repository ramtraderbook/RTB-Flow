# Paper-Replay-Parity Specification

> Capability: paper-replay-parity — side-car recorder + replay + structural parity gate
>
> Change: nautilus-paper-live-same-path · Scope: PR2 (WU 4.1/4.2/4.3)
>
> Source: `openspec/changes/archive/2026-06-10-nautilus-paper-live-same-path/specs/paper-replay-parity/spec.md` (merged 2026-06-10)
> Updated by: `nautilus-paper-native-same-path` (engram `sdd/nautilus-paper-native-same-path/spec`; hybrid merge 2026-06-12) — Replay-parity gate reinforced as acceptance for explicit native paper path (Phase 4 closure).

## Purpose

Define what MUST be true after PR2 lands: a paper session's live TradeTicks are captured to a separate parquet location in the existing DataLoader schema; that capture replays deterministically through `run_backtest_nautilus.py`; and a parity gate asserts STRUCTURAL equivalence (trade_count, direction, exit_reason exact; matched signal bar-window within ±1 bar) on synthetic/mocked data for CI.

---

## REQUIREMENTS

### Requirement: Recorder Writes DataLoader-Compatible Parquet

During a paper run, the side-car recorder MUST write live TradeTick data to a parquet file conforming exactly to the DataLoader contract:

| Column        | dtype   | Units                         |
|---------------|---------|-------------------------------|
| `timestamp`   | int64   | milliseconds since Unix epoch |
| `price`       | float64 | USDT                          |
| `quantity`    | float64 | BTC                           |
| `is_buyer_maker` | bool | —                             |

The `timestamp` value MUST be the embedded exchange TradeTick timestamp. Wall-clock time MUST NOT appear in any column value; it MAY be used for file naming/IO only.

#### Scenario: Recorded file loads cleanly via DataLoader

- GIVEN a completed paper session that wrote a capture file
- WHEN `DataLoader.load_agg_trades(date)` is called against the capture directory
- THEN the file loads without error with the four required columns at the specified dtypes
- AND no column value is sourced from wall-clock time

#### Scenario: Recorded timestamps are monotonically non-decreasing

- GIVEN a capture file written during a steady paper session
- WHEN the `timestamp` column is inspected
- THEN values are monotonically non-decreasing (embedded exchange order preserved)

---

### Requirement: Capture Writes to a Separate Path — Never Overwrites Historical Data

The recorder MUST write to a capture-specific directory separate from the canonical `data/btcusdt/aggTrades/` directory that holds downloaded historical data. The recorder MUST NOT write to, append to, or overwrite any file inside the canonical aggTrades directory. The capture directory MUST be configurable (e.g. via `live/config.py`) and MUST default to a clearly labeled path distinct from the canonical one (e.g. `data/btcusdt/aggTrades_paper_captures/` or with session ID as a subdirectory path).

#### Scenario: Recording never touches canonical aggTrades files

- GIVEN a paper run where a downloaded historical file exists at `data/btcusdt/aggTrades/2026-03-10.parquet`
- WHEN the recorder runs with session date 2026-03-10
- THEN `data/btcusdt/aggTrades/2026-03-10.parquet` is unchanged after the run
- AND captured data is written only to the separate capture directory

#### Scenario: Backtester can replay the capture via explicit path

- GIVEN a capture file written to the separate capture directory
- WHEN `run_backtest_nautilus.py` is invoked pointing at that directory via `--data-dir`
- THEN the backtester reads the capture and produces a signal/trade log

---

### Requirement: Recorder Is Append-Safe and Gap-Honest

Within a session window the recorder MUST append ticks without gaps under normal operation. On a stream gap (FreshnessTracker stale / WS reconnect) the recorder MUST record observed ticks honestly and MUST NOT backfill or fabricate ticks to bridge the gap. A gap in capture is a gap in replay.

#### Scenario: Normal session produces contiguous capture

- GIVEN a paper session with no stream interruptions
- WHEN the recorder flushes to parquet
- THEN the capture contains all observed ticks in emission order
- AND no synthetic or fabricated tick appears in the file

#### Scenario: Stream gap produces an honest gap in capture

- GIVEN a paper session where the WS reconnects after a 30-second gap
- WHEN the recorder writes the capture
- THEN the `timestamp` column shows a gap matching the disconnection window
- AND no ticks are inserted to fill the gap period

#### Scenario: Reconnect duplicates are deduplicated by trade_id, not value columns

- GIVEN a stream reconnection where the same trade (same trade_id) is re-delivered
- WHEN the recorder receives the duplicate tick
- THEN the recorder drops the duplicate (seen trade_id set)
- AND ticks with identical (timestamp, price, quantity, side) but different trade_ids are BOTH recorded (value-dedup is NOT used)

---

### Requirement: Replay Through Existing Backtester Is Deterministic

A capture file replayed through `run_backtest_nautilus.py` (same strategy, same config) MUST produce an identical signal/trade log on every execution. No wall-clock source MAY influence replay output.

#### Scenario: Same capture replayed twice produces identical results

- GIVEN a valid capture parquet file and a strategy config
- WHEN `run_backtest_nautilus.py` is run twice over the same date range
- THEN both runs produce a bit-identical signal/trade log
- AND trade_count, direction sequence, exit_reason, and PnL are equal across runs

---

### Requirement: Replay-Parity Gate Is Acceptance for Native Paper Path
The parity gate + live_recorder MUST be treated as automated proof that paper capture replayed via `run_backtest_nautilus` (same YAML/capital/leverage) yields exact `trade_count`, direction seq, `exit_reason` seq; signal bars within ±1. Gate now also proves explicit native default preserves fidelity.

(Previously: validated recorder/replay only.)

#### Scenario: 1-day seeded paper + replay gate passes
- GIVEN 1-day seeded paper native run → live_capture
- WHEN replayed via run_backtest_nautilus (same YAML/capital/leverage)
- THEN gate: exact count/dir/exit_reason; bars ≤±1
- AND `pytest .../test_paper_smoke.py -q` (under .venv-nautilus) passes

(Carried: recorder contract, separate capture path, gap-honest, replay determinism, CI synthetic, hard constraints.)

---

### Requirement: CI Gate Runs on Synthetic Data — No Live Network Required

The parity gate MUST be runnable in CI using synthetic/mocked captured data. No live WebSocket connection or real Binance API call MUST be required. A full live end-to-end capture run is a documented operator step, not a CI requirement.

#### Scenario: Gate passes in an offline environment

- GIVEN synthetic capture and expected-trade fixtures with no network dependency
- WHEN the parity gate runs under `.venv-nautilus` (Python 3.14)
- THEN the gate completes and passes without any external network call

#### Scenario: Gate is not collected by the default pytest invocation

- GIVEN the default `pytest` invocation (standard venv, testpaths = backend/tests)
- WHEN pytest collects tests
- THEN `backend_nautilus/tests/test_paper_parity.py` is NOT collected

---

## Hard Constraints (Non-Negotiable)

1. **Fidelity inviolable**: the parity gate is the PROOF that paper == replay at bar granularity. ±1 bar absorbs ONLY last-tick-of-bar boundary jitter. It MUST NEVER be widened to hide trade_count / direction / exit_reason divergence.

2. **No wall-clock in decision path**: recorder `timestamp` column MUST use embedded exchange timestamps. Wall-clock is allowed ONLY for file naming/IO.

3. **No PR1 changes**: this capability MUST NOT modify `PaperExecutionClient`, `SandboxLiveExecClientFactory`, `_native_ledger`, or any signal/indicator logic.

4. **Tests require nautilus venv**: `test_paper_parity.py` MUST run under `.venv-nautilus` (Python 3.14) and MUST NOT be collected by default pytest.

---

## Non-Goals (out of PR2 scope)

- PR1 fill path (done and merged).
- WU 4.5 real/testnet execution client; WU 4.6 promotion doc.
- Depth/L2 recording (Phase 5).
- Nautilus catalog format (`StreamingFeatherWriter` / `ParquetDataCatalog`).
- Exact PnL parity assertion.
- Real capital or production deployment.
