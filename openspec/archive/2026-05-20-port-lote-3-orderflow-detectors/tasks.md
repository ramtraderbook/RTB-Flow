# Tasks: port-lote-3-orderflow-detectors — Fase 2 Lote 3 (4 OrderFlow Detector Actors)

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 1 100–1 400 |
| 400-line budget risk | High |
| Chained PRs recommended | No |
| Suggested split | Single PR with size:exception (cohesive lote boundary) |
| Delivery strategy | single-pr |
| Chain strategy | size-exception |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: size-exception
400-line budget risk: High

> **size:exception approved** — this batch is a cohesive lote-bounded port of 4 detector Actors
> + 4 verbatim calculator copies + 4 parity test files. Splitting mid-lote would leave the
> RegistryAdapter wiring and sweep throttle invariants in an inconsistent state across PRs.

### Suggested Work Units

| Unit | Goal | Likely PR | Notes |
|------|------|-----------|-------|
| 1 | Phase A–E all together | PR 1 | single-pr with size:exception |

---

## Apply Instructions (MANDATORY for sdd-apply)

**Engram checkpoint protocol**: save `apply-progress` to engram
(`topic_key: sdd/port-lote-3-orderflow-detectors/apply-progress`) **after each full phase
completes**. Checkpoints after: Phase A done, Phase B done, Phase C done, Phase D done, Phase E
done. Credit-limit resilience — per-phase granularity is MANDATORY for safe resume.

**Read-only guard**: `C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend\` MUST show zero diff at all
times. All writes go to `C:\Users\ramir\Desktop\RTB-Flow-nautilus\backend_nautilus\`.

**Worktree layout** (new files only):

```
backend_nautilus/indicators/orderflow/
  imbalance.py          (verbatim copy — 1 import edit)
  imbalance_actor.py    (NEW)
  absorption.py         (verbatim copy — 1 import edit)
  absorption_actor.py   (NEW)
  trapped.py            (verbatim copy — 1 import edit)
  trapped_actor.py      (NEW)
  sweep.py              (verbatim copy — ZERO edits)
  sweep_actor.py        (NEW)
backend_nautilus/tests/
  test_imbalance_parity.py    (NEW)
  test_absorption_parity.py   (NEW)
  test_trapped_parity.py      (NEW)
  test_sweep_parity.py        (NEW)
```

**Critical sweep invariant (R-4)**: in `test_sweep_parity.py`, the old-path harness (master
calculator path) MUST gate `get_all_indicators` behind the same 250ms sim-time throttle that
master `module.py` (TRADE_PUBLISH_THROTTLE_S=0.25) applies. Without this gate, the harness
produces a different timeline than SweepActor and any parity assertion is meaningless.

---

## Phase A — Imbalance (bar-close, no wall-clock leak)

**Gate**: all pre-existing tests in `backend_nautilus/tests/` remain GREEN after every task.

- [x] A.1 Copy `backend/indicators/orderflow/imbalance.py` from master verbatim.
  - Destination: `backend_nautilus/indicators/orderflow/imbalance.py`
  - Header comment: `# Copied verbatim from master — source_hash: <sha256 first 12>`
  - Only edit: replace `from backend.config import TIMEFRAMES` with local `TIMEFRAMES` dict literal (5 keys, same values).
  - Verify: `from backend_nautilus.indicators.orderflow.imbalance import ImbalanceCalculator` imports cleanly.

- [x] A.2 Create `backend_nautilus/indicators/orderflow/imbalance_actor.py` — `ImbalanceActor(Actor)`.
  - `__init__`: instantiate `ImbalanceCalculator`; init `_bar_types` for 5 TFs.
  - `on_start`: subscribe trade ticks + bars for all 5 TFs.
  - `on_trade_tick(tick)`: build trade dict (`timestamp = tick.ts_event // 1_000_000`); call `_calc.add_trade(trade_dict)`.
  - `on_bar(bar)`: resolve tf; call `_calc.close_period(tf)`; call `_calc.get_all_indicators(tf)`; flat-loop `registry.set(k, v)` for all 16 keys + zone list; call `publish_data(ImbalanceSnapshot(...))`.
  - `ImbalanceSnapshot` dataclass: 16 flat numeric fields + `imbalance_zones_{tf}` field (`list[dict]`); 5 TFs = 80 registry keys.
  - ~110 LOC.

- [x] A.3 Create `backend_nautilus/tests/test_imbalance_parity.py`.
  - `test_synthetic_byte_exact`: `_gen_trades(5000, seed=1337)` through ImbalanceActor + master ImbalanceCalculator; assert every numeric key diff == 0.0 (byte-exact).
  - `test_real_day_parity`: 2026-03-10 aggTrades; compare all 16×5 numeric keys post-15:00 UTC; max abs diff < 1e-9.
  - `test_zone_parity`: same real-day run; compare `imbalance_zones_5m` element-wise — sort zones by `price`, assert each float field ≤ 1e-9.
  - `test_empty_zone_edge`: replay bars with no trades; assert `imbalance_zones_5m` is `[]` (not None, not crash).
  - Run tests — GREEN before Phase B.
  - ~110 LOC.

**Engram checkpoint after Phase A** (`topic_key: sdd/port-lote-3-orderflow-detectors/apply-progress`).

---

## Phase B — Absorption (bar-close + klines seed, no wall-clock leak)

- [x] B.1 Copy `backend/indicators/orderflow/absorption.py` from master verbatim.
  - Destination: `backend_nautilus/indicators/orderflow/absorption.py`
  - Header comment: `# Copied verbatim from master — source_hash: <sha256 first 12>`
  - Only edit: replace `from backend.config import TIMEFRAMES` with local dict literal.
  - Verify import: `from backend_nautilus.indicators.orderflow.absorption import AbsorptionCalculator`.

- [x] B.2 Create `backend_nautilus/indicators/orderflow/absorption_actor.py` — `AbsorptionActor(Actor)`.
  - `__init__`: instantiate `AbsorptionCalculator`; init `_data_dir`; init `_bar_types` for 5 TFs.
  - `on_start`: subscribe trade ticks + bars; call `_seed_from_klines()` (MUST complete before replay starts).
  - `_seed_from_klines()`: load parquet klines; filter rows with `open_time < replay_start_ns // 1_000_000`; call `_calc.seed_from_klines(tf, klines)` per TF — seeds `_history` only, never `_current`. NO vectorized injection (intentional omission; documented).
  - `on_trade_tick(tick)`: build trade dict; call `_calc.add_trade(trade_dict)`.
  - `on_bar(bar)`: resolve tf; call `_calc.close_period(tf)`; `get_all_indicators(tf)`; flat-loop registry.set; `publish_data(AbsorptionSnapshot(...))`.
  - `AbsorptionSnapshot` dataclass: 13 fields × 5 TFs = 65 registry keys.
  - ~120 LOC.

- [x] B.3 Create `backend_nautilus/tests/test_absorption_parity.py`.
  - `test_synthetic_byte_exact`: `_gen_trades(5000, seed=1337)`; assert every numeric key diff == 0.0.
  - `test_real_day_parity`: 2026-03-10; compare 65 keys post-15:00 UTC; max abs diff < 1e-9.
  - `test_seed_no_double_count`: seed N klines bars; replay 1 bar identical to last seeded bar; assert `_history[tf]` length == N+1 (not N+2).
  - `test_seed_under_min_bars`: seed < 5 bars for 5m; assert percentile stat keys are None (no crash, percentile guard).
  - Run tests — GREEN before Phase C.
  - ~100 LOC.

**Engram checkpoint after Phase B** (`topic_key: sdd/port-lote-3-orderflow-detectors/apply-progress`).

---

## Phase C — Trapped (bar-close + bar_index aging + 1 wall-clock leak)

- [x] C.1 Copy `backend/indicators/orderflow/trapped.py` from master verbatim.
  - Destination: `backend_nautilus/indicators/orderflow/trapped.py`
  - Header comment: `# Copied verbatim from master — source_hash: <sha256 first 12>`
  - Only edit: replace `from backend.config import TIMEFRAMES` with local dict literal.
  - Verify import: `from backend_nautilus.indicators.orderflow.trapped import TrappedCalculator`.

- [x] C.2 Create `backend_nautilus/indicators/orderflow/trapped_actor.py` — `TrappedActor(Actor)`.
  - `__init__`: instantiate `TrappedCalculator`; init `_bar_types` for 5 TFs.
  - `on_start`: subscribe trade ticks + bars for all 5 TFs.
  - `on_trade_tick(tick)`: build trade dict (`timestamp = tick.ts_event // 1_000_000`); call `_calc.add_trade(trade_dict)`.
  - `on_bar(bar)`: resolve tf; call `_calc.close_period(tf)`; for 5m/15m/1h also call `_calc.snapshot_window(tf, now_ts_s=bar.ts_event / 1e9)` — sim-time injection (fixes trapped:188 leak); call `_calc.get_all_indicators(tf)`; flat-loop registry.set with `_{tf}` suffix keys; `publish_data(TrappedSnapshot(...))`.
  - `TrappedSnapshot` dataclass: 17 fields × 5 TFs = 85 registry keys (all `_{tf}` suffixed).
  - ~115 LOC.

- [x] C.3 Create `backend_nautilus/tests/test_trapped_parity.py`.
  - `test_synthetic_byte_exact`: `_gen_trades(5000, seed=1337)`; assert every `_{tf}` key diff == 0.0.
  - `test_real_day_parity`: 2026-03-10; compare all 85 keys post-15:00 UTC; max abs diff < 1e-9.
  - `test_bar_index_aging`: feed `MAX_BARS_AGE + 1` bars for 5m; assert oldest trapped entry is evicted (count decreases).
  - `test_wall_clock_leak` **(HARD GATE)**: monkeypatch `time.time` → raises `AssertionError("wall-clock leak")`; replay ≥36h slice spanning 2026-03-10 UTC day boundary; assert NO AssertionError during any `on_trade_tick` or `on_bar` call. Tests trapped:188 fix.
  - Run tests — GREEN before Phase D.
  - ~120 LOC.

**Engram checkpoint after Phase C** (`topic_key: sdd/port-lote-3-orderflow-detectors/apply-progress`).

---

## Phase D — Sweep (tick-driven publish, 250ms sim-time throttle, 2 wall-clock leaks)

- [x] D.1 Copy `backend/indicators/orderflow/sweep.py` from master verbatim — ZERO edits.
  - Destination: `backend_nautilus/indicators/orderflow/sweep.py`
  - Header comment: `# Copied verbatim from master — ZERO edits (no backend.config import needed)`
  - No import replacements needed (sweep.py has no `backend.config` dependency).
  - Verify import: `from backend_nautilus.indicators.orderflow.sweep import SweepCalculator`.

- [x] D.2 Create `backend_nautilus/indicators/orderflow/sweep_actor.py` — `SweepActor(Actor)`.
  - Module constants: `SWEEP_PUBLISH_THROTTLE_MS = 250`, `SWEEP_ANALYZE_INTERVAL_MS = 25`, `SWEEP_ACTIVE_WINDOW_MS = 30_000`.
  - `__init__`: instantiate `SweepCalculator`; init `_bar_types` for 5m/15m/1h; init `_last_publish_ms: int = 0`.
  - `on_start`: subscribe trade ticks + bars for 5m/15m/1h only.
  - `on_trade_tick(tick)`:
    - `now_ms = tick.ts_event // 1_000_000` (sim-time ms).
    - If `now_ms - _last_publish_ms < SWEEP_PUBLISH_THROTTLE_MS`: return early (throttle gate).
    - Else: call `_calc.get_all_indicators(now_ts_ms=now_ms)` (fixes sweep:298 leak); flat-loop registry.set for all 32 flat keys; `publish_data(SweepSnapshot(...))`; `_last_publish_ms = now_ms`.
    - Also call `_calc.add_trade(trade_dict)` per tick regardless of throttle (detection always runs).
  - `on_bar(bar)`: resolve tf (5m/15m/1h); call `_calc.snapshot_window(tf, now_ts_s=bar.ts_event / 1e9)` (fixes sweep:214 leak).
  - `SweepSnapshot` dataclass: 32 flat keys (no `_{tf}` suffix — sweep is flat).
  - ~120 LOC.

- [x] D.3 Create `backend_nautilus/tests/test_sweep_parity.py`.
  - `test_synthetic_byte_exact`: `_gen_trades(5000, seed=1337)`; assert every flat key diff == 0.0.
  - `test_real_day_parity` **(R-4 MANDATORY)**: 2026-03-10 aggTrades; **old-path harness (master SweepCalculator) MUST gate `get_all_indicators` behind the same 250ms sim-time throttle** (`now_ms - last_ms >= 250`) before comparing with SweepActor output — without this gate timeline diverges and comparison is meaningless; compare all 32 keys post-15:00 UTC; max abs diff < 1e-9.
  - `test_30s_decay`: feed burst of trades that trigger sweep detection; advance sim-time by exactly 30_000ms; call `get_all_indicators(now_ts_ms=...)`; assert `sweep_detected` is False (exclusive boundary: `elapsed >= 30_000` → False per spec FR-SW-2).
  - `test_wall_clock_leak_298` **(HARD GATE)**: monkeypatch `time.time` → raises `AssertionError("wall-clock leak")`; replay ≥36h slice spanning UTC day boundary; assert NO AssertionError during any `on_trade_tick` call (covers sweep:298 fix in `get_all_indicators`).
  - `test_wall_clock_leak_214` **(HARD GATE)**: same monkeypatch; assert NO AssertionError during any `on_bar` call (covers sweep:214 fix in `snapshot_window`).
  - `test_window_expiry_at_boundary`: sweep event at T; next `get_all_indicators` at exactly T+30_000ms → `sweep_detected` False; at T+29_999ms → True.
  - Run tests — GREEN before Phase E.
  - ~140 LOC.

**Engram checkpoint after Phase D** (`topic_key: sdd/port-lote-3-orderflow-detectors/apply-progress`).

---

## Phase E — Closeout

- [x] E.1 Verify master worktree clean: `git diff master -- backend/` MUST output nothing (NFR-3).
  - If any diff found: revert unintended changes before proceeding.

- [x] E.2 Full test suite run: `pytest backend_nautilus/tests/ -v`.
  - All test files (including pre-existing Lote 1/2 tests + 4 new parity tests) MUST be GREEN.
  - Capture total pass count; record in apply-progress.

- [x] E.3 Performance gate (NFR-5): single-Actor 1-day backtest < 5s wall-time per Actor.
  - Use `test_perf_one_day` pattern from existing parity tests as template.
  - If any Actor > 5s: escalate before merging — do NOT optimize silently.

- [x] E.4 Update `openspec/changes/port-lote-3-orderflow-detectors/tasks.md` checkboxes to reflect completion status.

**Final Engram apply-progress save after Phase E** (status: complete, `topic_key: sdd/port-lote-3-orderflow-detectors/apply-progress`).

---

## Key Invariants (apply MUST enforce)

| # | Rule | Verified by |
|---|------|-------------|
| I-1 | `sweep.py` has ZERO edits (no `backend.config` import needed) | D.1 import verify |
| I-2 | SweepActor publishes from `on_trade_tick` (not `on_bar`) | `test_synthetic_byte_exact` cadence |
| I-3 | 250ms sim-time throttle gates publish, NOT detection (`add_trade` runs every tick) | D.2 logic; `test_real_day_parity` R-4 harness |
| I-4 | Old-path harness in `test_sweep_parity.py` uses same 250ms gate (R-4) | `test_real_day_parity` note |
| I-5 | `snapshot_window` called with `bar.ts_event / 1e9` (sweep:214, trapped:188 fixes) | two `test_wall_clock_leak_*` gates |
| I-6 | `get_all_indicators(now_ts_ms=now_ms)` in SweepActor.on_trade_tick (sweep:298 fix) | `test_wall_clock_leak_298` |
| I-7 | 30s window boundary is exclusive: `elapsed >= 30_000` → False | `test_30s_decay` + `test_window_expiry_at_boundary` |
| I-8 | Absorption klines seed filters `open_time < replay_start` (no double-count) | `test_seed_no_double_count` |
| I-9 | Absorption vectorized injection OMITTED — intentional, documented | code comment in absorption_actor.py |
| I-10 | TrappedActor registry keys carry `_{tf}` suffix (FR-TR-1) | parity key names |
| I-11 | Zero changes to `C:\Users\ramir\Desktop\RTB-Flow-v1.0\backend\` | E.1 git diff gate |
