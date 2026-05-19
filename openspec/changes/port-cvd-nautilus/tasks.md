# Tasks: Port CVD to NautilusTrader (Fase 1)

**Change:** `port-cvd-nautilus`
**Date:** 2026-05-19
**Delivery strategy:** single-pr

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | ~620 (additions only — new files) |
| 400-line budget risk | Medium |
| Chained PRs recommended | No |
| Suggested split | Single PR — cohesive pilot, reviewable as a whole |
| Delivery strategy | single-pr |
| Chain strategy | size-exception (pilot accepted) |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: Medium

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | All 15 tasks | PR 1 | Single cohesive pilot — ~620 LOC across 6 new files |

---

## Phase 1: Foundation / Infrastructure

- [x] Task 1: Create `backend_nautilus/` skeleton — `__init__.py` at root, `indicators/__init__.py`, `indicators/orderflow/__init__.py`, `registry/__init__.py`, `tests/__init__.py`. Create `requirements-nautilus.txt` with `nautilus_trader==1.227.0`, `pytest>=8.0`, `pyarrow>=15.0`, `pandas>=2.0`. Done when `python -c "import backend_nautilus"` succeeds from worktree root.

- [x] Task 2: Copy `backend/indicators/orderflow/cvd.py` from master verbatim to `backend_nautilus/indicators/orderflow/cvd.py`. Replace `from backend.config import TIMEFRAMES` with a local constant dict `TIMEFRAMES = {"5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1D": 86400}`. Add header comment: `# Copied from master @ <commit-hash>. Only change: removed backend.config import.`. Done when `python -c "from backend_nautilus.indicators.orderflow.cvd import CVDCalculator"` runs without error.

- [x] Task 3: Create `backend_nautilus/registry/adapter.py` — `RegistryAdapter` class with `__init__(self)` (in-memory `dict`), `set(key: str, value: float | str | list) -> None`, `get(key: str) -> float | str | list | None` (returns `None` on miss), `set_snapshot(tf: str, snapshot) -> None` (explodes CVDSnapshot into 7 flat keys: `cvd_{tf}`, `cvd_change_{tf}`, `cvd_direction_{tf}`, `cvd_divergence_{tf}`, `cvd_divergence_bars_ago_{tf}`, `cvd_divergence_strength_{tf}`, `cvd_history_{tf}`). Done when unit-importable.

- [x] Task 4: Define `CVDSnapshot` `@customdataclass` in `backend_nautilus/indicators/orderflow/cvd_actor.py` (top of file, before actor class) — fields: `instrument_id: InstrumentId`, `timeframe: str`, `ts_event: int`, `ts_init: int`, `cvd: float`, `cvd_change: float`, `cvd_direction: int`, `cvd_divergence: bool`, `cvd_divergence_bars_ago: int`, `cvd_divergence_strength: float`, `cvd_history: list[dict]`. Done when `CVDSnapshot.__doc__` or `dataclass_fields` accessible.

---

## Phase 2: Core Implementation

- [x] Task 5: Implement `CVDActor.__init__` and `on_start` in `backend_nautilus/indicators/orderflow/cvd_actor.py` — `__init__` accepts `config: dict` and `registry: RegistryAdapter`; `on_start` subscribes `TradeTick[BTCUSDT-PERP.BINANCE]` + 5 `BarType` objects (5m/15m/1h/4h/1D), schedules 3 `TimeEvent`s at UTC anchors (daily 00:00, weekly Mon 00:00, quarterly Jan/Apr/Jul/Oct 00:00), calls `_request_warmup()`. Done when actor instantiates in test harness without Nautilus kernel error.

- [x] Task 6: Implement `handle_trade_tick` — day-crossing daily-reset fallback (check UTC date vs `self._last_date`), then convert tick: `ts_event_ms = tick.ts_event // 1_000_000`, `is_buyer_maker = (tick.aggressor_side == AggressorSide.SELLER)`, build legacy-dict `{"quantity": float(tick.size), "price": float(tick.price), "is_buyer_maker": is_buyer_maker, "timestamp_ms": ts_event_ms}`, call `self._cvd_calc.add_trade(trade_dict)`. Done when polarity test (Task 10) passes.

- [x] Task 7: Implement `handle_bar` — identify TF from `bar.bar_type`; derive `period_start_ms = int(bar.ts_event // 1_000_000) - TIMEFRAMES[tf] * 1000`; call `self._cvd_calc.close_period(tf, period_start_ms / 1000)`; build `CVDSnapshot` from calculator state; call `self.publish_data(snapshot)` and `self._registry.set_snapshot(tf, snapshot)`. Done when snapshot appears in registry after synthetic bar.

- [x] Task 8: Implement `on_time_event` — dispatch by `event.name` to `_reset_daily()` (resets `_cvd[5m]` and `_cvd[15m]`), `_reset_weekly()` (resets `_cvd[1h]`), `_reset_quarterly()` (resets `_cvd[4h]` and `_cvd[1D]`). Update `self._last_date` in daily reset. Done when daily reset test (Task 14) passes.

- [x] Task 9: Implement `on_historical_data` warmup — read Binance klines parquet directly from `data/btcusdt/klines_1m/` for each TF (NOT Nautilus `Bar`), derive `taker_buy = taker_buy_base_vol`, compute CVD seed `sum(taker_buy - (volume - taker_buy))` per bar within TF period, set `self._cvd_calc._cvd[tf]`. Set `self._is_warmed_up[tf] = True`. Log `WARNING` if parquet missing or zero bars; proceed with zero-init (graceful, `strict_warmup=False`). Done when warmup test (Task 15) passes.

---

## Phase 3: Testing / Verification

- [x] Task 10: Write `backend_nautilus/tests/test_cvd_parity.py` — `test_polarity_smoke`: create 4 `TradeTick` objects alternating `AggressorSide.BUYER`/`SELLER` (qty=0.1, 0.2, 0.05, 0.3), feed to `handle_trade_tick`, close a synthetic 5m bar, assert `registry.get("cvd_5m")` == `(0.1 - 0.2 + 0.05 - 0.3)` == `-0.35`. Run: `pytest backend_nautilus/tests/test_cvd_parity.py::test_polarity_smoke`. Must be GREEN before proceeding.

- [x] Task 11: Write `test_synthetic_parity` in same file — generate 5000 trades with `_gen_trades(n=5000, seed=1337)` (use identical generator logic from master's existing parity tests, include ≥1 daily and ≥1 weekly boundary crossing), drive `OrderFlowModule.process_trade_sync` AND `CVDActor.handle_trade_tick + handle_bar` from same stream, capture all 35 registry keys at each bar close, assert byte-exact equality. Run: `pytest backend_nautilus/tests/test_cvd_parity.py::test_synthetic_parity`.

- [x] Task 12: Write `test_real_day_parity` in same file — pin date `2026-03-10` (Tuesday), load aggTrades parquet from `data/btcusdt/aggTrades/2026-03-10.parquet`, find cut-point = first 15m bar close ≥ 15:00 UTC, replay both systems from 00:00 (with warmup for CVDActor), compare all 35 keys post-cut-point, assert `max(abs(nautilus_val - legacy_val)) < 1e-9` for floats and strict `==` for strings. Run: `pytest backend_nautilus/tests/test_cvd_parity.py::test_real_day_parity`.

- [x] Task 13: Write `test_perf_one_day` in same file — load `2026-03-10.parquet`, replay full day through `CVDActor` only (no comparison overhead), assert wall time `< 5.0s`. Run: `pytest backend_nautilus/tests/test_cvd_parity.py::test_perf_one_day`.

- [x] Task 14: Write `test_daily_reset` in same file — create tick stream spanning 23:59:59 to 00:00:01 UTC boundary, verify `cvd_5m` and `cvd_15m` reset to 0 after crossing (via either TimeEvent or day-crossing fallback in `handle_trade_tick`), verify `cvd_1h`, `cvd_4h`, `cvd_1D` unchanged. Run: `pytest backend_nautilus/tests/test_cvd_parity.py::test_daily_reset`.

- [x] Task 15: Write `test_warmup_graceful` in same file — two sub-cases: (a) stub klines parquet with 10 synthetic bars, assert `_is_warmed_up["5m"]` == True and `_cvd_calc._cvd["5m"]` != 0 post-warmup; (b) pass empty/missing parquet path, assert WARNING logged, `_is_warmed_up["5m"]` == True (graceful), `_cvd_calc._cvd["5m"]` == 0. Run: `pytest backend_nautilus/tests/test_cvd_parity.py::test_warmup_graceful`.

---

## Phase 4: Cleanup / Documentation

- [ ] Task 16: Verify `backend/` is untouched — run `git diff HEAD -- backend/` from worktree root, assert zero output. Commit all new files under `backend_nautilus/` and `openspec/` with message: `feat(nautilus): port CVD indicator as pilot (Fase 1)`.
