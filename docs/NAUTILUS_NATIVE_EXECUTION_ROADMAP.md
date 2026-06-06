# Nautilus Native Execution Roadmap

> **Decision:** Continue with NautilusTrader as the backbone. Do NOT rewrite from scratch.
> **Immediate priority:** Paper/live same-path gate (Phase 4) is the next blocking milestone after Phase 1–2 completion.
> **Last updated:** 2026-06-05

---

## 1. Why Nautilus, Not hftbacktest

| Concern | NautilusTrader | hftbacktest |
|---------|---------------|-------------|
| Role | **Backbone** — kernel, matching engine, replay, live trading | **Future reference** for L2/queue modeling |
| Kernel | Rust core + Python bindings, single-thread deterministic | Rust, event-driven, queue-position modeling |
| Backtest/live parity | Same kernel, same adapters, same strategy code | Backtest-only; no live trading path |
| Maturity | 7+ years, institutional use | Younger, research-focused |
| Fill model | L1/L2/L3 matching engine, configurable latency | Queue-position-aware fills (superior for HFT) |
| Decision | **Adopt as canonical engine** | **Study fill models later (Phase 5)** |

hftbacktest's queue-position modeling is valuable for scalping-grade fill fidelity. It will be referenced when implementing Phase 5 (L2/depth fills), not as a replacement.

---

## 2. Current Truth — Status Matrix

| Component | Status | Notes |
|-----------|--------|-------|
| Native backtest execution — `nautilus_trade_fill` | **DONE** | Fills/PnL from Nautilus `SimulatedExchange` events; CLI `--force-native` |
| Determinism & fidelity gates (Phase 2) | **DONE** | Triple-run determinism, wall-clock leak detector, gate summary env metadata |
| Gate summary environment metadata | **DONE** | Wrong-env summaries downgraded to `untested`; valid failed gates still block |
| Result classification contract | **DONE** | `VALIDATED` / `SCREENING` / `EXPERIMENTAL` / `BLOCKED` in `metrics.json` |
| API metadata passthrough | **DONE** | `result_class`, `gate_status`, `gate_metadata`, `cache_source` in response |
| UI confidence display | **DONE** | Badges and warnings in `NautilusPanel` (SCREENING/EXPERIMENTAL/untested) |
| Compat fixed-slippage baseline | **DONE** | `compat_fixed_slippage` preserved as regression bridge; parity tests pass |
| 19 indicator actors (Módulos 3.0/3.1/3.3) | **DONE** | Byte-exact parity; TechnicalIndicatorsActor (115 keys in 5 TFs) |
| Actor dependency planner | **PARTIAL** | Planner exists; minimal plan not parity-equivalent (divergence confirmed) |
| Cache consolidation (Phase 3) | **PARTIAL** | Two cache paths coexist; canonical cache is screening only |
| Paper/live same-path gate (Phase 4) | **PENDING** | Paper uses `TradeSimulator`; no exec client for live |
| L2/depth fill model (Phase 5) | **PENDING** | `nautilus_l2_fill` not implemented |
| Performance: full replay mass screening | **PENDING** | ~8.2s for 50k ticks; cache reduces but remains screening |

### What works today

- `backend_nautilus/` is canonical for backtesting and live paper trading.
- 19 indicator actors ported with byte-exact parity (Módulos 3.0/3.1/3.3).
- `YAMLSignalStrategy` evaluates signals inside Nautilus.
- **Two execution modes available:** `compat_fixed_slippage` (regression bridge) and `nautilus_trade_fill` (native — fills/PnL from `SimulatedExchange` events).
- CLI: `scripts/run_backtest_nautilus.py` — single-strategy, precise mode.
- Live: `scripts/run_live_nautilus.py` — TradingNode with 19 Actors + paper fills (via `TradeSimulator`).
- Actor dependency planner exists (`backend_nautilus/backtest/actor_planner.py`).
- Fidelity gates pass: determinism x3, no wall-clock leaks, gate summary with env metadata.
- Result classification contract: every `metrics.json` carries `result_class`, `gate_status`, `gate_metadata`, `cache_source`.

### What blocks migration-complete

| Gap | Impact | Evidence |
|-----|--------|----------|
| Paper live uses `TradeSimulator`, no exec client | Paper/live are not same-path as backtest | `run_live_nautilus.py` paper mode has no exec client |
| Two cache paths coexist | Drift risk; screening results can diverge from fresh replay | `cache.py` (canonical) vs `nautilus_cache.py` (legacy path) |
| Actor planner parity not proven at scale | Minimal plan diverges in PnL (2 trades: +0.99 vs +4.35) | `NAUTILUS_COMPLETION_PLAN.md` §Hallazgo nuevo |
| No L2/depth fill model | Scalping fill fidelity is theoretical | `nautilus_l2_fill` not implemented |
| Performance: ~8.2s for 50k ticks | Full replay too slow for mass screening | Exploration §2 |

### Migration-complete criteria

Migration is complete ONLY when ALL of these are true:

1. `YAMLSignalStrategy` submits Nautilus orders by default.
2. Fills/PnL come from `SimulatedExchange` / Nautilus events (native path exists but compat is default).
3. Paper/live use the same strategy + execution path as backtest.
4. Actor planner produces parity-equivalent plans (proven by tests).
5. Performance supports useful validation ranges without breaking fidelity.

---

## 3. Two-Lane Architecture

```text
┌─────────────────────────────────────────────────────────────────┐
│                    LANE A: FAST SCREENING                        │
│                                                                 │
│  aggTrades → Nautilus BacktestEngine (full actor plan)          │
│    → Bar/indicator snapshot at strategy boundaries              │
│    → Canonical DayCache/RangeCache (strict key)                 │
│    → Batch YAML evaluator over snapshots                        │
│    → Result label: SCREENING (not validated)                    │
│                                                                 │
│  Use: evaluate 100+ strategies over 100+ days                   │
│  Speed: target after Phase 3 cache consolidation                 │
│  Trust: screening only — candidates go to Lane B                │
└─────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────┐
│                   LANE B: FIDELITY VALIDATION                   │
│                                                                 │
│  aggTrades → Nautilus BacktestEngine (full/parity actor plan)   │
│    → YAMLSignalStrategy → submit_order()                        │
│    → SimulatedExchange                                          │
│    → OrderFilled / PositionOpened / PositionClosed events       │
│    → Metrics from Nautilus event ledger                         │
│    → Result label: VALIDATED                                    │
│                                                                 │
│  Use: final candidates, edge confirmation                       │
│  Speed: slower by design; current full-plan runs are validation  │
│  Trust: execution-grade — this is the truth                     │
└─────────────────────────────────────────────────────────────────┘
```

**Rule:** Cache results are screening results until Lane B promotes them. Never trust cache as final edge proof.

---

## 4. Phased Roadmap

### Phase 1: Nautilus-Native Execution Cutover ✅

**Goal:** `YAMLSignalStrategy` → `submit_order()` → `SimulatedExchange` → fills/PnL from Nautilus events.

**Status:** DONE as of 2026-06-05. All 6 work units complete.

- `nautilus_trade_fill` mode uses `--force-native` flag; produces `OrderFilled` → `PositionOpened` → `PositionClosed` events.
- `compat_fixed_slippage` remains default for regression bridge; parity tests pass.
- CLI: `--execution-mode nautilus_trade_fill` with `--force-native`.

---

### Phase 2: Event Ledger Metrics + Determinism/Fidelity Gates ✅

**Goal:** Metrics from Nautilus events. Triple-run determinism. Fidelity gates as CI blockers.

**Status:** DONE as of 2026-06-05. All 6 work units complete.

- Determinism x3 passes.
- Wall-clock leak detector active (monkeypatched `time.time`/`datetime.now`).
- Gate summary includes environment metadata (`nautilus_trader_available`, version, python_executable).
- Wrong-environment summaries downgraded to `untested` (won't block native execution).
- Valid failed gates still block native mode.

---

### Phase 3: Canonical Nautilus Cache Consolidation

**Goal:** One cache path. Fast batch screening of 100+ strategies.

| Work Unit | Description | Effort |
|-----------|-------------|--------|
| 3.1 | Remove `nautilus_cache.py` / `nautilus_cache_evaluator.py`; route all through `cache.py` | S |
| 3.2 | Implement `build_cache_incremental.py` equivalent for Nautilus (chunked replay, warmup) | L |
| 3.3 | Add cache-vs-fresh parity test: cached signals/trades match fresh replay | M |
| 3.4 | Add cache invalidation on code hash / actor plan hash / execution mode change | S |
| 3.5 | Wire cache into Generator pipeline (auto-detect, auto-fallback) | M |
| 3.6 | Document cache usage in `docs/INDICATOR_CACHE.md` (update existing) | S |

**Acceptance:** `build_cache_incremental.py` builds Nautilus cache for 6 months. 100 strategies × 6 months evaluates in <15 min. Parity gate blocks stale cache.

**Specs touched:** `openspec/specs/indicator-cache/spec.md` (requirements already exist).

---

### Phase 4: Paper/Live Same-Path Replay Gate

**Goal:** Recorded live market data replayed through backtest reproduces paper signals/orders.

| Work Unit | Description | Effort |
|-----------|-------------|--------|
| 4.1 | Record live market data to Nautilus `ParquetDataCatalog` format | M |
| 4.2 | Replay recorded data through `BacktestEngine` with same strategy + config | S |
| 4.3 | Add replay-vs-paper parity test: signals, orders, fills match | M |
| 4.4 | Wire paper trading to use `nautilus_trade_fill` (not TradeSimulator) | M |
| 4.5 | Add `nautilus_exec_client` for live testnet execution | L |
| 4.6 | Document paper→live promotion workflow | S |

**Acceptance:** Live-recorded data replayed through backtest reproduces paper signals within tolerance. Paper trading uses Nautilus fills. Live testnet execution works with same strategy code.

---

### Phase 5: L2/Depth + Queue Modeling (Future)

**Goal:** Scalping-grade fill fidelity inspired by hftbacktest's queue-position model.

| Work Unit | Description | Effort |
|-----------|-------------|--------|
| 5.1 | Study hftbacktest queue-position fill model | S |
| 5.2 | Implement L2 depth feed from `DepthHFRecorder` → Nautilus catalog | L |
| 5.3 | Implement `nautilus_l2_fill` execution mode with queue-position awareness | XL |
| 5.4 | Add latency model (inflight queue, configurable delay) | M |
| 5.5 | Add funding rate simulation for perps | S |
| 5.6 | Validate: scalping strategies with L2 fills vs L1 fills show expected slippage delta | M |

**Acceptance:** `nautilus_l2_fill` mode uses real depth data for fill simulation. Queue-position modeling produces realistic fill rates for scalping strategies. Funding rate affects PnL for multi-hour holds.

**Blocked by:** Phase 1-4 complete. Depth data availability for historical periods.

---

## 5. Acceptance Gates (All Phases)

| Gate | Phase | Frequency |
|------|-------|-----------|
| Determinism x3 | 2+ | Every PR touching backtest/signal/indicator code |
| No wall-clock leak | 2+ | Every PR |
| Signal parity (dep plan vs full plan) | 2+ | Every PR touching actor planner |
| Trade parity (compat vs legacy) | 2+ | Before promoting `nautilus_trade_fill` |
| Cache-vs-fresh parity | 3+ | Cache build + on-demand |
| Paper/replay parity | 4+ | Before promoting to live |

---

## 6. Review Workload Guard

Each phase's work units are designed to fit within the **400-line review budget**:

- **S (small):** <100 lines — single commit, one PR.
- **M (medium):** 100-300 lines — single commit or 2-commit PR.
- **L (large):** 300-400 lines — may need chained PR if scope creeps.
- **XL (extra):** >400 lines — MUST split into chained PRs via `auto-forecast` strategy.

If a work unit forecasts >400 lines, the SDD orchestrator will auto-slice into chained PRs using `chained_pr_strategy: auto-forecast`.

---

## 7. Explicit Non-Goals

| Non-Goal | Why |
|----------|-----|
| Rewrite from scratch | NautilusTrader is battle-tested; rewriting wastes the 19-actor port |
| Migrate to hftbacktest as engine | hftbacktest has no live trading path; it's a fill-model reference |
| Optimize full replay before execution fidelity | Correctness before speed; cache is screening, not truth |
| Trust cache as final edge proof | Cache is Lane A (screening); Lane B (validation) is the truth |
| Support multi-strategy concurrent in backtest | Documented divergence issue; per-strategy isolated is the norm |
| Port Módulo 3.2 (depth) for backtest fills | Deferred to Phase 5; not needed for execution cutover |

---

## 8. Pointers to Existing Artifacts

| Artifact | Path | Purpose |
|----------|------|---------|
| Exploration | `openspec/changes/complete-nautilus-fast-fidelity-pipeline/exploration.md` | Architecture analysis, two-lane recommendation |
| Nautilus Completion Plan | `docs/NAUTILUS_COMPLETION_PLAN.md` | Current state, migration criteria |
| Migration Master Doc | `docs/MIGRACION_NAUTILUS.md` | Full migration history, phase status |
| Backtester Usage | `docs/NAUTILUS_BACKTESTER_USAGE.md` | CLI reference |
| Execution Spec | `openspec/specs/execution/spec.md` | Requirements for native execution |
| Fidelity Spec | `openspec/specs/fidelity/spec.md` | Requirements for determinism/parity gates |
| Cache Spec | `openspec/specs/indicator-cache/spec.md` | Requirements for indicator cache |
| Actor Planner | `backend_nautilus/backtest/actor_planner.py` | Dependency-aware actor selection |
| YAML Strategy | `backend_nautilus/signals/yaml_signal_strategy.py` | Strategy interpreter (needs execution_mode) |
| Trade Simulator | `backend_nautilus/backtest/simulator.py` | Current compat baseline |
| Cache (canonical) | `backend_nautilus/backtest/cache.py` | Strict-key indicator cache |
| Cache (to remove) | `backend_nautilus/backtest/nautilus_cache.py` | Legacy cache path |

---

## 9. SDD Work Unit Summary

| Phase | Work Units | Total Effort | PR Count (est.) |
|-------|-----------|-------------|-----------------|
| Phase 1: Execution Cutover | 6 | ~150-250 lines | 1-2 PRs |
| Phase 2: Metrics + Gates | 6 | ~200-350 lines | 1-2 PRs |
| Phase 3: Cache Consolidation | 6 | ~400-600 lines | 2-3 PRs |
| Phase 4: Paper/Live Gate | 6 | ~400-600 lines | 2-3 PRs |
| Phase 5: L2/Queue Modeling | 6 | ~600-1000 lines | 3-4 PRs |
| **Total** | **30** | **~1750-2800 lines** | **9-14 PRs** |

Each work unit is a candidate SDD change with its own explore→propose→spec→design→tasks→apply→verify→archive cycle.
