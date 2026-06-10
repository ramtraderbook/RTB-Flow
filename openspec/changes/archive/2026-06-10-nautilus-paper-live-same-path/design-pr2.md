# Design — SDD-3 / PR2: Record → Replay → Parity (WU 4.1/4.2/4.3)

> Phase: design · Change: `nautilus-paper-live-same-path` (SDD-3) · Slice: PR2
> Store: hybrid · Engram `sdd/nautilus-paper-live-same-path/design-pr2`
> Builds on PR1 (Sandbox native fills, merged). Settings: strict_tdd · `.venv-nautilus` (Py3.14) · ~200-250 line budget · stacked-to-main

## Technical Approach

A side-car **Nautilus Actor** (`LiveTradeRecorder`) subscribes to the live `TradeTick` stream inside the paper `TradingNode`, buffers each tick's **embedded exchange timestamp + price + size + aggressor**, and flushes to a parquet file in the EXACT schema the replay already consumes. The capture lands in an ISOLATED session subtree (never the downloaded-history dir). Replay is the EXISTING `run_backtest_nautilus.py --data-dir <session-root>` with zero new replay code. A pytest gate compares the paper trade log vs the replay trade log structurally. CI runs the gate on a frozen synthetic fixture; a real live capture is a documented operator step.

## CRITICAL schema correction (load-bearing)

The proposal stated the columns as `qty` / `isBuyerMaker`. **That is wrong.** The authoritative replay readers — `engine_runner._replay` (`row.quantity`, `row.is_buyer_maker`) and `catalog_helpers.trade_ticks_from_df` (same) — read these EXACT names. The recorder MUST write:

| Column | dtype | Source |
|--------|-------|--------|
| `timestamp` | int64 | `TradeTick.ts_event` (ns) `// 1_000_000` → ms. Embedded exchange time. |
| `price` | float64 | `float(tick.price)` |
| `quantity` | float64 | `float(tick.size)` |
| `is_buyer_maker` | bool | `tick.aggressor_side == AggressorSide.SELLER` (inverse of `trade_ticks_from_df`) |

Sorted ascending by `timestamp`. Writing `qty`/`isBuyerMaker` would make replay silently fail (AttributeError or wrong agg). Recorder unit test asserts these names/dtypes via `DataLoader.load_agg_trades`.

## Architecture Decisions

### ADR-006 — Capture via a Nautilus Actor subscribed to TradeTick
**Choice**: `LiveTradeRecorder(Actor)`; `on_start` → `self.subscribe_trade_ticks(INSTRUMENT_ID)`; `on_trade_tick` appends to an in-memory buffer; registered via `node.trader.add_actor()` in `run_live_nautilus.py`.
**Alternatives**: tap `BinanceDataClient` raw WS; a separate WS reader thread.
**Rationale**: the Actor receives the SAME `TradeTick` objects the indicator actors consume, so we persist exactly what drove the signals, and we read the embedded `ts_event` (never arrival/wall-clock). Lifecycle is kernel-managed (subscribe/flush). Raw-WS taps risk capturing a different object or arrival time → fidelity leak.

### ADR-007 — Non-blocking flush mirroring `depth_hf_recorder`
**Choice**: buffer in a list; periodic flush (timer/threshold) offloads the parquet write off the engine thread (executor), plus a final flush on `on_stop`. Reuse depth_hf's **write-then-clear** + flush-lock so a failed write keeps rows buffered (no silent loss) and periodic/shutdown flushes never race the same file.
**Alternatives**: synchronous parquet write inside `on_trade_tick` (stalls the message bus); pure asyncio task.
**Rationale**: matches the project's proven recorder pattern; keeps the hot decision path I/O-free.

### ADR-008 — SAFETY: isolated session capture path, never `data/btcusdt/aggTrades/`
**Choice**: write to `data/live_capture/<SESSION>/btcusdt/aggTrades/YYYY-MM-DD.parquet`, where `<SESSION>` = UTC start stamp (e.g. `20260609T2210Z`). Replay points at it with `--data-dir data/live_capture/<SESSION>` — the UNCHANGED `DataLoader._get_dir(symbol, "aggTrades")` resolves correctly because the subtree mirrors the project layout.
**Alternatives**: write directly to `data/btcusdt/aggTrades/` (proposal's literal path).
**Rationale**: `data/btcusdt/aggTrades/` holds 69 days of downloaded history. A partial live capture there would CLOBBER real data. Isolation makes the recorder physically incapable of touching history.
- **Day boundary**: bucket rows by UTC date of embedded ts (same as depth_hf `_write_parquet`); crossing midnight just opens the next day's file in the session dir.
- **Gap/reconnect**: record observed ticks honestly — a capture gap is a replay gap, NEVER backfilled. Guard ONLY reconnect re-deliveries by a bounded in-memory `seen trade_id` set (Binance agg id), dropping exact id repeats before write. Do NOT `drop_duplicates` on the 4 value columns — legitimate same-(ts,price,qty,side) ticks exist.
- Never clobber: the recorder is the sole writer of its session subtree.

### ADR-009 — Replay is the existing CLI, zero new code (WU 4.2)
**Choice**: `run_backtest_nautilus.py --strategy <S> --from/--to <captured days> --data-dir data/live_capture/<SESSION> --execution-mode nautilus_trade_fill`. Output trades JSON in `results/`.
**Rationale**: reusing the SAME `DataLoader` + replay loop the backtester already trusts is what makes parity meaningful; a new load path would undermine the proof. Caveat (operator-only): a real e2e replay also needs warmup seeds (oi_history/klines) — the synthetic CI gate sidesteps this; document a merged/symlinked data_dir for the real run.

### ADR-010 — Structural-first parity gate + frozen synthetic fixture
**Choice**: `test_paper_parity.py` compares an ordered paper trade list vs the replay trade list (both shaped like `native_trades_for_metrics()`: `direction`, `entry_time`, `exit_reason`, ...). Assertions:
- `trade_count` EXACT;
- direction sequence (LONG/SHORT) EXACT;
- `exit_reason` per trade EXACT;
- per matched trade, bar-window agrees within **±1** 5m bar: `bar = entry_time_ns // 300_000_000_000`, assert `|bar_paper − bar_replay| ≤ 1`;
- PnL, fill price, and tick timestamp are NOT asserted.
**Synthetic fixture** (CI determinism, no socket): a small crafted `fixtures/live_capture/btcusdt/aggTrades/YYYY-MM-DD.parquet` (~hundreds of ticks over a couple 5m bars) plus a frozen `expected_trades.json`. The gate replays the fixture through the engine_runner replay harness and asserts structural parity vs the frozen expected list. ±1 absorbs ONLY last-tick-of-bar boundary jitter; it is NEVER widened to mask a missing/flipped/differently-exited trade.
**Rationale**: encodes the bar-granularity philosophy verbatim; deterministic and CI-safe; the real-capture run is the operator step.

## Data Flow

    Binance WS ─→ TradingNode ─→ TradeTick ─┬─→ indicator Actors ─→ YAMLSignalStrategy ─→ Sandbox fills ─→ native ledger ─┐
                                            └─→ LiveTradeRecorder ─→ buffer ─→ parquet (session subtree)                  │
                                                                                   │                                     ▼
                                            run_backtest_nautilus (--data-dir session) ─→ replay trades ──→ PARITY GATE ←┘
                                                                                                    (count/dir/exit EXACT, bar ±1)

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/live/live_recorder.py` | Create | `LiveTradeRecorder(Actor)`: subscribe TradeTick, buffer embedded ts, non-blocking flush, isolated session path, reconnect-dup guard. |
| `scripts/run_live_nautilus.py` | Modify | Instantiate recorder, `node.trader.add_actor(recorder)`, final flush in shutdown `finally` (before `node.dispose`). |
| `backend_nautilus/tests/test_live_recorder.py` | Create | Unit: feed synthetic ticks → flush → `DataLoader` loads it; assert columns/dtypes, embedded-ts (not wall-clock), is_buyer_maker mapping, UTC day-bucketing, append-safety, reconnect-dup dropped. |
| `backend_nautilus/tests/test_paper_parity.py` | Create | Gate: replay frozen fixture → structural parity vs `expected_trades.json`. |
| `backend_nautilus/tests/fixtures/live_capture/...` | Create | Synthetic capture parquet + frozen expected trades. |

## Interfaces / Contracts

```python
class LiveTradeRecorder(Actor):
    def __init__(self, capture_root: str, symbol: str = "btcusdt",
                 session_id: str | None = None, buffer_size: int = 5000,
                 periodic_flush_s: int = 60): ...
    def on_start(self): self.subscribe_trade_ticks(INSTRUMENT_ID)
    def on_trade_tick(self, tick: TradeTick):
        # ts_ms = tick.ts_event // 1_000_000  (embedded exchange time)
        # is_buyer_maker = tick.aggressor_side == AggressorSide.SELLER
        ...
    def on_stop(self): ...        # final flush
    # parquet columns: timestamp(int64 ms), price(f64), quantity(f64), is_buyer_maker(bool)
```

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit | recorder schema + embedded ts | feed synthetic TradeTicks → flush → `DataLoader.load_agg_trades`; assert names/dtypes, ts==embedded (not wall-clock), aggressor mapping, day-bucket, append, dedup |
| Gate | paper↔replay structural parity | replay frozen fixture → assert count/direction/exit_reason EXACT + bar ±1; assert PnL/tick-ts NOT required |
| (manual) | real e2e capture | operator runs paper session, replays capture, runs gate — documented, not CI |

All under `.venv-nautilus`; strict_tdd (failing test first).

## Migration / Rollout

No data migration. New isolated capture dir. No change to PR1 fill path, signal/indicator logic, or `DataLoader`/replay. Recorder is additive; absence = no capture (zero-touch rollback by not adding the actor).

## Open Questions

- [ ] Real e2e replay warmup seeds (oi_history/klines) for the capture day — resolved for CI via synthetic fixture; document merged data_dir for the operator run (tasks).
- [ ] Confirm Binance live `TradeTick.trade_id` is stable across reconnect for the dedup guard; if not, fall back to honest record-all (gap-faithful).
