# CVDActor Design — port-cvd-nautilus (Fase 1)

**Change:** `port-cvd-nautilus`
**Status:** Design
**Date:** 2026-05-19
**Dependencies:** proposal.md, spec.md

---

## 1. Executive Summary

`CVDActor` is a NautilusTrader `Actor` that wraps the legacy `CVDCalculator` (copied verbatim) and translates Nautilus events (TradeTick, Bar, TimeEvent) into the same calls the legacy `OrderFlowModule` issued in master. The calculator is the source of truth; the actor is glue. Output is a typed `CVDSnapshot` dataclass per (TF, bar close), exploded by a `RegistryAdapter` into 35 flat keys that match the master registry's contract. Parity is validated via an A/B harness that drives both pipelines from the same trade stream and asserts byte-exact equality on synthetic data and `< 1e-9` numeric diff on a real BTCUSDT day post-warmup.

Architectural stance: **the actor must be dumb, the calculator must not change.** Any divergence found in parity is necessarily a glue bug, not a math bug.

---

## 2. Component Diagram

```
                            ┌──────────────────────────────────┐
   Nautilus BacktestEngine  │            CVDActor              │
   ──────────────────────▶  │ (subclass of nautilus.Actor)     │
   TradeTick / Bar /        │                                  │
   TimeEvent / hist bars    │  on_start()                      │
                            │  ├─ subscribe TradeTick + 5 Bars │
                            │  ├─ schedule 3 TimeEvents        │
                            │  ├─ request_bars (warmup)        │
                            │  └─ init RegistryAdapter         │
                            │                                  │
                            │  on_historical_data(bars)   ─┐   │
                            │  handle_trade_tick(tick)    │   │     ┌──────────────────────┐
                            │  handle_bar(bar)            ├──▶│────▶│   CVDCalculator      │
                            │  on_time_event(event)       │   │     │ (copied verbatim,    │
                            │                             ─┘   │     │  pure Python, no     │
                            │  publish_data(CVDSnapshot)       │     │  Nautilus imports)   │
                            │  registry.set(flat_keys)         │     └──────────────────────┘
                            └─────────┬────────────────────────┘
                                      │
                                      ▼
                            ┌──────────────────────┐    ┌───────────────────────┐
                            │   RegistryAdapter    │    │   MessageBus          │
                            │  (in-mem dict stub)  │    │ (CVDSnapshot events)  │
                            └──────────────────────┘    └───────────────────────┘
                                      ▲                            ▲
                                      │                            │
                              ┌───────┴────────────────────────────┴────────┐
                              │           test_cvd_parity.py                │
                              │                                             │
                              │  drives both pipelines from same tick       │
                              │  stream → asserts equality                  │
                              │                                             │
                              │  ┌─────────────────┐   ┌──────────────────┐ │
                              │  │  Old:           │   │ New:             │ │
                              │  │ OrderFlowModule │   │ CVDActor in      │ │
                              │  │  .process_trade │   │ BacktestEngine   │ │
                              │  │  _sync          │   │                  │ │
                              │  └─────────────────┘   └──────────────────┘ │
                              └─────────────────────────────────────────────┘
```

---

## 3. Data Flow

### 3.1 `on_start()`
1. Subscribe `TradeTick[BTCUSDT-PERP.BINANCE]`.
2. Subscribe `Bar` for 5 BarTypes: `BTCUSDT-PERP.BINANCE-5-MINUTE-LAST-EXTERNAL`, `15-MINUTE`, `1-HOUR`, `4-HOUR`, `1-DAY`.
3. Schedule 3 recurring `TimeEvent`s with names `CVD_RESET_DAILY` (00:00 UTC daily), `CVD_RESET_WEEKLY` (Mon 00:00 UTC), `CVD_RESET_QUARTERLY` (Jan/Apr/Jul/Oct 1, 00:00 UTC).
4. For each TF, `self.request_bars(bar_type, limit=CVD_HISTORY_BARS[tf])` to seed warmup; mark `_pending_warmup_tfs = {5m,15m,1h,4h,1D}`.
5. Init `RegistryAdapter` (in-memory dict, injected via `__init__`).

### 3.2 `on_historical_data(bars: list[Bar])`
- Group by TF; for each, convert Bar → dict with keys `volume`, `taker_buy_base_vol` (computed from `bar.volume * taker_buy_ratio` — see §4.3 for the source of the ratio), `close`, `timestamp`.
- Call `cvd.seed_from_klines(tf, klines_dicts)`.
- Remove tf from `_pending_warmup_tfs`. When empty → `self.is_warmed_up = True`, log INFO.
- If zero bars returned for a TF: log WARNING, init that TF's CVD to 0, mark warmed (graceful degradation per §6).

### 3.3 `handle_trade_tick(tick: TradeTick)`
1. **Day-crossing check (fallback for daily reset only):** if `floor(tick.ts_event_ms / 86400000) > self._last_day_ms`, call `cvd.reset_daily()`, update `_last_day_ms`. Live-mode safety net; in backtest with deterministic TimeEvents, this should be a no-op.
2. Build legacy trade dict:
   ```python
   {
       "price": float(tick.price),
       "quantity": float(tick.size),
       "is_buyer_maker": tick.aggressor_side == AggressorSide.SELLER,
       "timestamp": tick.ts_event // 1_000_000,  # ns → ms
   }
   ```
3. Call `cvd.add_trade(trade_dict)`.

### 3.4 `handle_bar(bar: Bar)`
1. Resolve `tf` from `bar.bar_type` (lookup in cached `{bar_type: "5m"}` dict).
2. `period_start_ms = bar.ts_event // 1_000_000 - TIMEFRAMES[tf] * 1000` (Nautilus uses bar **close** as ts_event; legacy wants bar **open**).
3. `cvd.close_period(tf, period_start_ms)`.
4. Build snapshot:
   ```python
   indicators = cvd.get_all_indicators(tf)  # dict of 7 keys
   snap = CVDSnapshot(
       tf=tf,
       ts_event=bar.ts_event,
       cvd=indicators[f"cvd_{tf}"],
       cvd_change=indicators[f"cvd_change_{tf}"],
       direction=indicators[f"cvd_direction_{tf}"],
       divergence=indicators[f"cvd_divergence_{tf}"],
       divergence_bars_ago=indicators[f"cvd_divergence_{tf}_bars_ago"],
       divergence_strength=indicators[f"cvd_divergence_{tf}_strength"],
       history=tuple(indicators[f"cvd_history_{tf}"]),
   )
   self.publish_data(DataType(CVDSnapshot, metadata={"tf": tf}), snap)
   self._registry.set_snapshot(snap)   # explodes into 7 flat keys
   ```

### 3.5 `on_time_event(event: TimeEvent)`
Dispatch by `event.name`:
- `CVD_RESET_DAILY` → `cvd.reset_daily()` + bump `_last_day_ms`
- `CVD_RESET_WEEKLY` → `cvd.reset_weekly()`
- `CVD_RESET_QUARTERLY` → `cvd.reset_quarterly()`

---

## 4. Conversions & Contracts

### 4.1 Timestamps
| From | To | Formula |
|---|---|---|
| `tick.ts_event` (ns) | `timestamp_ms` (legacy) | `ts // 1_000_000` |
| `bar.ts_event` (close, ns) | `period_start_ms` (legacy open) | `(ts // 1_000_000) - TIMEFRAMES[tf]*1000` |
| `TimeEvent.ts_event` (ns) | n/a | only used for dispatch, not stored |

### 4.2 AggressorSide → is_buyer_maker (CRITICAL — polarity inversion is the #1 risk)
| Nautilus | Meaning | is_buyer_maker | Sign of delta |
|---|---|---|---|
| `AggressorSide.BUYER` | aggressive buy (taker buy) | `False` | `+qty` |
| `AggressorSide.SELLER` | aggressive sell (taker sell) | `True` | `-qty` |
| `AggressorSide.NO_AGGRESSOR` | unknown (shouldn't occur on Binance aggTrade) | log WARNING + treat as `True` (conservative) |

Validated by scenario 2 (polarity smoke test) BEFORE running parity tests.

### 4.3 Warmup from Nautilus Bars
Nautilus' `Bar` exposes `volume` and `close` but NOT `taker_buy_base_vol`. Two options:
- **(A)** Inject the ratio externally — e.g. read Binance kline parquet directly in `on_historical_data` (legacy did this).
- **(B)** Extend the data ingestion to load klines with `taker_buy_base_vol` as a custom data type.

**Decision: (A)** — for Fase 1 the actor falls back to reading the same Binance kline parquet that master used (path injected via config), and ignores `bar.volume` from Nautilus historical data. This keeps parity exact because the source bytes are identical to master's seed. Document this as a Fase-1 wart; Fase 2 should add a proper Binance kline data adapter to Nautilus.

### 4.4 Public types stay float
All seven CVD outputs remain `float | str | None` (strings for `direction`/`divergence`/`strength`). No `Decimal`, no `Price`/`Quantity` Nautilus types in the snapshot payload — the legacy contract is float arithmetic and we will not change it inside Fase 1.

---

## 5. Tick/Bar Ordering at Identical `ts_event` (RESOLVED CONCERN #1)

Per Nautilus kernel phase order in backtest: **`Exchange.process_data → Strategy/Actor.handle_data → Settlement`**. Bars are closed AFTER the last tick of the period. Empirically (Fase 0 PoC + Nautilus docs §"Backtest determinism"), when a `TradeTick.ts_event == BarType.close_ts`, the tick is delivered to `handle_trade_tick` **before** `handle_bar` is invoked for that close.

**Design assumption (documented):** for tick T and bar B with `T.ts_event == B.close_ts`, T is included in B. The legacy system uses the same convention (`bar_close_ts` is exclusive lower-bound for the next period). **Parity scenario 5** explicitly tests this with one synthetic trade at `ts == bar.close - 1ns`, `== bar.close`, and `== bar.close + 1ns`, and asserts the first two land in the closing bar, the third in the next.

If this assumption breaks under Nautilus version upgrade, scenario 5 will fail loudly. No silent drift possible.

---

## 6. Warmup Failure Mode (RESOLVED CONCERN #2)

**Decision: graceful degradation in Fase 1, with a `strict_warmup: bool = False` config knob.**

Rationale:
- Backtest CI environments may not always have klines REST data mounted; failing loud here turns parity testing into an environment-config problem.
- Legacy behavior was also graceful (`seed_from_klines` swallowed exceptions per-kline). Parity demands we preserve that semantics.
- A clear `WARNING: CVD warmup for {tf} got 0 bars, initializing to zero` log line + a future strict-mode knob is the right tradeoff: visible signal, no crash.

Future: when integrated with live execution (Fase 6), set `strict_warmup=True` so an uninit indicator doesn't silently produce zero-delta divergences.

---

## 7. Weekly/Quarterly Reset Reliability (RESOLVED CONCERN #3)

**Decision: in-handler fallback for daily only. Weekly/quarterly rely on TimeEvent alone. Documented as a Fase-6 gap.**

Rationale:
- Backtest TimeEvent delivery is deterministic in Nautilus (kernel schedules events in order with ticks).
- The daily in-handler check is cheap (one int compare per tick) and protects against a real bug class: legacy lived with this safety net for live mode. Keeping it for daily preserves behavioral parity with master.
- Weekly/quarterly equivalents would require tracking "last ISO week" and "last quarter", adding state for a benefit that is zero in backtest and small in live. Defer.
- Document explicitly: **Fase 6 (live) must revisit weekly/quarterly fallback before going live.** Listed in design's open-questions handoff.

---

## 8. A/B Test Harness Design

### 8.1 Old path
```python
from backend.indicators.orderflow.module import OrderFlowModule
ofm = OrderFlowModule(backtest_mode=True)
asyncio.run(ofm.initialize())          # seeds via legacy klines REST
ofm._seed_delta_from_klines(...)       # already covered in initialize
for trade in trade_stream:
    ofm.process_trade_sync(trade)
    if bar_close_at(trade.ts):
        ofm.on_period_close_sync(tf, {}, period_start)
        old_snapshots[(tf, period_start)] = dict(ofm._indicators)  # snapshot
```

### 8.2 New path
```python
from backend_nautilus.indicators.orderflow.cvd_actor import CVDActor
engine = BacktestEngine(config=...)
actor = CVDActor(config=CVDActorConfig(...))
engine.add_actor(actor)
engine.add_data(trade_ticks)           # converted from same trade_stream
engine.add_data(bars_5m, bars_15m, ...) # generated from same ticks
new_snapshots = {}
engine.msgbus.subscribe(CVDSnapshot,
    lambda snap: new_snapshots.setdefault((snap.tf, snap.ts_event), snap))
engine.run()
```

### 8.3 Comparison
```python
for (tf, ts), old in old_snapshots.items():
    new = new_snapshots[(tf, ts)]
    for key in ["cvd", "cvd_change", "direction", "divergence",
                "divergence_bars_ago", "divergence_strength"]:
        if isinstance(old[f"{key}_{tf}"], float):
            assert abs(old - new) < 1e-9, f"{tf}.{key} diverges at {ts}"
        else:
            assert old == new, f"{tf}.{key} string mismatch at {ts}"
    # history: list-of-dicts, compare per-element
```

### 8.4 Streams
- **Synthetic:** `_gen_trades(5000, seed=1337)` reused verbatim from `backend/tests/test_backtest_determinism.py`. Trade stream spans ≥ 25h to cover daily + weekly reset crossings (test will pin a Monday boundary into the synthetic window).
- **Real day:** **2026-03-10** (Tuesday — avoids weekly reset noise on first parity run). Path: `data/btcusdt/aggTrades/2026-03-10.parquet`. Cut-point: first bar close at or after `15:00 UTC` (after warmup of all 5 TFs is provably complete — 1D needs the most history).

---

## 9. File Layout

```
RTB-Flow-nautilus/
└── backend_nautilus/
    ├── __init__.py
    ├── indicators/
    │   ├── __init__.py
    │   └── orderflow/
    │       ├── __init__.py
    │       ├── cvd_calculator.py    # copied verbatim from master/backend/indicators/orderflow/cvd.py
    │       │                        # ONLY edit: remove `from backend.config import TIMEFRAMES`,
    │       │                        # replace with local constant dict (zero behavior change)
    │       └── cvd_actor.py         # NEW — Nautilus Actor glue
    ├── registry/
    │   ├── __init__.py
    │   └── adapter.py               # NEW — RegistryAdapter stub
    └── tests/
        ├── __init__.py
        ├── conftest.py              # fixtures: synthetic trade stream, parquet loader
        └── test_cvd_parity.py       # NEW — A/B harness
```

Master `backend/` is untouched (NFR-3).

---

## 10. Architectural Risks (final, with mitigations)

| # | Risk | Mitigation | Owner |
|---|---|---|---|
| R1 | Polarity inversion (AggressorSide → is_buyer_maker) | Scenario 2 smoke test runs BEFORE parity tests; 4 alternating trades expected CVD = +0.65 | apply phase |
| R2 | Tick/bar ordering at identical ts_event diverges from assumption | Scenario 5 covers ±1ns + exact-equal; failure is loud | apply phase |
| R3 | Warmup imprecision (klines vs aggTrades) | Parity assertions start at first bar close ≥ 15:00 UTC on chosen real day; cut-point hardcoded in test | design |
| R4 | **NEW**: `CVDCalculator` copy drift from master during long migration | CI lint job (Fase 2) diffs `backend_nautilus/.../cvd_calculator.py` vs master modulo the TIMEFRAMES import; for Fase 1 the manual diff is the gate | tasks phase |
| R5 | **NEW**: `request_bars` returns Nautilus `Bar`s lacking `taker_buy_base_vol` | §4.3 decision: read Binance klines parquet directly in `on_historical_data` for Fase 1; Fase 2 adds a proper data adapter | apply phase |
| R6 | Weekly/quarterly TimeEvent delay in live | Deferred to Fase 6; explicitly documented as known gap | future |

---

## 11. Open Questions Resolved Inline

| Q | Decision | Why |
|---|---|---|
| Copy or import `CVDCalculator`? | **Copy** | Boundary is explicit; master can refactor without breaking the port; one-time diff cost is small. |
| `RegistryAdapter` thread-safe? | **No** (Fase 1) | Nautilus kernel is single-threaded in backtest. Document for Fase 2 when live ingestion threading appears. |
| Location of legacy calculator copy? | `backend_nautilus/indicators/orderflow/cvd_calculator.py` (not `_legacy/`) | Cut-over plan = rename `backend_nautilus → backend`; keeping the calculator under its natural path avoids a second rename. Proposal mentioned `_legacy/` — we override. |
| `CVDSnapshot` typed dataclass or raw dict? | **Typed via `@customdataclass`** | Catches schema drift at construction; serializable on MessageBus; spec FR-4 requires it. |

---

## 12. Handoff to `sdd-tasks`

Tasks must cover, in order:
1. Scaffold `backend_nautilus/` package structure.
2. Copy `CVDCalculator` (single import edit only); verify legacy unit tests still pass against the copy.
3. Implement `RegistryAdapter` stub with `set_snapshot(snap)` exploding into 7 flat keys + `get(key)`.
4. Implement `CVDSnapshot` (`@customdataclass`).
5. Implement `CVDActor`: `on_start`, `handle_trade_tick` (with polarity scenario unit test), `handle_bar`, `on_time_event`, `on_historical_data`.
6. Implement `test_cvd_parity.py`: 10 scenarios from spec, ordered (smoke → ordering → warmup → reset → synthetic parity → real parity).
7. Wire pytest target into CI gate.

All file paths are absolute relative to `C:\Users\ramir\Desktop\RTB-Flow-nautilus\`.
