# Exploration: complete-nautilus-full-integration

## Current State

The RTB-Flow-v1.0 NautilusTrader migration is **partially complete**. Nautilus already provides the kernel, clock, and dispatch; however, the execution economic path still bifurcates between `TradeSimulator` (compat mode) and native Nautilus `SimulatedExchange` events. The migration is NOT considered complete per CLAUDE.md until `YAMLSignalStrategy` sends Nautilus orders and fills/PnL come from `SimulatedExchange` events natively.

### Already Completed (Archived SDD Changes)

| Change | What It Delivered | Archive Date |
|--------|-------------------|--------------|
| `2026-06-05-complete-nautilus-professional-backtester-foundation` | Result classification (VALIDATED/SCREENING/EXPERIMENTAL/BLOCKED), gate summary hardening, cache semantics clarity, benchmark baseline docs | 2026-06-05 |
| `2026-06-03-nautilus-native-execution-cutover` | `nautilus_trade_fill` mode functional, equity from events, determinism x3, parity gate, removed `--allow-native-experimental` requirement | 2026-06-03 |
| `2026-06-04-nautilus-fidelity-gates-ci-completion` | Fidelity gates CI-ready, determinism tests, wall-clock leak detector | 2026-06-04 |
| `2026-06-05-nautilus-fidelity-ci-data-provisioning` | CI fixture data provisioning for gates | 2026-06-05 |
| `2026-06-06-complete-nautilus-cache-consolidation-and-screening-benchmarks` | Nautilus-native cache for screening, strict key schema, benchmark playbook | 2026-06-06 |
| `2026-06-07-complete-nautilus-api-ui-cache-mode-clarity` | API `cache_mode` field (none/nautilus_native/legacy), UI cache controls, hard-fail semantics | 2026-06-07 |
| `2026-06-08-nautilus-native-execution-trustworthy` | Native fill trust layer, orphan fill detection, fee reconciliation | 2026-06-08 |
| `2026-06-09-nautilus-screening-speed-benchmarks` | Benchmark targets, amortization measurements, determinism verification | 2026-06-09 |
| `2026-06-10-nautilus-testnet-execution-readiness` | Testnet execution scaffold, ExecutionGate, safety defaults, smoke checklist | 2026-06-10 |
| `2026-06-10-nautilus-paper-live-same-path` | Paper/live same path wiring, LiveTradeRecorder, replay parity operator run | 2026-06-10 |
| `2026-06-11-nautilus-paper-ui-control` | UI controls for paper/live mode, rehydration, status polling | 2026-06-11 |
| `2026-06-11-nautilus-generator-integration` | Generator integration with Nautilus backend dispatch | 2026-06-11 |

### Active OpenSpec Changes (Overlapping/Blocking)

| Change | Status | Overlap with `complete-nautilus-full-integration` |
|--------|--------|---------------------------------------------------|
| `nautilus-backtester-ui-advanced-controls` | Active (proposal.md exists) | UI advanced controls for execution_mode, planner_mode, cache_mode — **subset of full integration UI work** |
| `optimize-nautilus-replay-performance` | Active | Performance optimization — **orthogonal but touches engine_runner** |
| `profile-nautilus-tick-dispatch-performance` | Active | Profiling — **orthogonal** |
| `throttle-nautilus-registry-publications` | Active | Registry throttling — **orthogonal** |

**Assessment:** The active changes are all narrow slices. `nautilus-backtester-ui-advanced-controls` is the only one that overlaps with full integration, and it is a UI-only subset that could be absorbed into a larger integration change.

## Detailed Status Assessment

### 1. Default Backtest Execution Mode

**Status:** `compat_fixed_slippage` is still the default. `nautilus_trade_fill` is functional but requires `--force-native` or `--execution-mode nautilus_trade_fill`.

**Evidence:** `scripts/run_backtest_nautilus.py` line 149: `default="compat_fixed_slippage"`. The CLI explicitly warns when native mode is selected without gates passed.

### 2. `nautilus_trade_fill`

**Status:** Functional and smoke-tested. NOT yet default.

**What works:**
- Native `MarketOrder` submission via `submit_order()` in `YAMLSignalStrategy`
- `on_order_filled`, `on_position_opened`, `on_position_changed`, `on_position_closed` event handlers
- `NativeEventLedger` records order/position/commission events
- Equity snapshots from `realized_pnl` (net of commissions)
- `_native_entry_quantity()` uses rolling equity (matches TradeSimulator behavior)
- ExecutionGate integration for testnet safety

**What is incomplete:**
- `--parity-report` does NOT auto-run a compat baseline rerun (it records native metrics only; compat rerun is manual/CI)
- Metrics extraction from native events is functional but parity-approved vs compat is not automated
- `nautilus_trade_fill` still emits `native_experimental=True` in metrics (line 679 of `yaml_signal_strategy.py`)

### 3. `compat_fixed_slippage` / TradeSimulator

**Status:** Default and production-ready. Deterministic, parity-tested against legacy.

**Evidence:** `YAMLSignalStrategy.on_start()` wires `TradeSimulator` when `execution_mode == "compat_fixed_slippage"`. The simulator is the same code used in legacy backtester. All metrics flow through `BacktestMetrics.calculate()`.

### 4. Paper/Live TradingNode + SandboxExecutionClient

**Status:** Paper (Sandbox) is functional. Live testnet execution is scaffolded but not fully validated.

**What works:**
- `scripts/run_live_nautilus.py` runs a `TradingNode` with `SandboxExecutionClient` (paper)
- `LiveTradeRecorder` captures live ticks to `data/live_capture/`
- FreshnessTracker + OI REST polling in live mode
- Paper/replay parity operator run documented (CI gate exists)

**What is incomplete:**
- Testnet execution (`--testnet-exec`) requires operator smoke checklist completion; no automated confirmation
- `BinanceLiveExecClientFactory` is wired but real testnet session validation is manual
- Mid-trade restart / position reconciliation after crash: out of scope per WU 4.5

### 5. Testnet Execution Readiness

**Status:** Scaffolded, safety-gated, but not yet promoted.

**Evidence:** `docs/NAUTILUS_BACKTESTER_USAGE.md` lines 692-763. `ExecutionGate` defaults: `enabled=False`, `dry_run=True`, `max_position_usdt=500`, `max_daily_loss_usdt=50`. `assert_testnet_safe()` hard-exits if environment is not testnet.

**Blocker:** The operator smoke checklist (6 items) must be completed manually. No automated CI gate confirms real testnet order submission.

### 6. Cache Modes

| Mode | Status | Notes |
|------|--------|-------|
| `none` (fresh replay) | ✅ Functional | Validation path. `result_class=VALIDATED` when gates pass. |
| `nautilus_native` | ✅ Functional | Screening only. Hard-fail on missing/stale cache. Strict key schema. |
| `legacy` | ✅ Functional but deprecated | Legacy indicator bridge. `result_class=SCREENING`. |

**Evidence:** `scripts/run_backtest_nautilus.py` lines 1120-1188 (native cache), 1189-1291 (legacy cache). `backend_nautilus/backtest/nautilus_cache_evaluator.py` implements the native cache evaluation.

### 7. Result Classification

**Status:** Fully implemented.

| Class | Trigger | Promotable? |
|-------|---------|-------------|
| `VALIDATED` | Fresh replay, no cache, gates passed | Yes |
| `SCREENING` | Any cache path used | No |
| `EXPERIMENTAL` | `nautilus_trade_fill` with gates untested | No |
| `BLOCKED` | Gate failed or unsupported mode | No |

**Evidence:** `scripts/run_backtest_nautilus.py` `_classify_result()` lines 295-303. `metrics.json` includes `result_class`, `gate_status`, `gate_metadata`, `cache_source`.

### 8. Planner/Full Actor Parity

**Status:** Full canonical plan is default. Minimal VAH plan is experimental and NOT parity-equivalent.

**Evidence:** `docs/NAUTILUS_COMPLETION_PLAN.md` lines 133-142: full plan vs minimal VAH diverged (PnL +0.99 vs +4.35 on 1 day). Minimal VAH is behind `RTB_NAUTILUS_EXPERIMENTAL_MINIMAL_PLAN=1`. `backend_nautilus/backtest/actor_planner.py` exists with manifest and tests.

**Blocker:** No generic planner that produces parity-equivalent results to full plan. The advisory dependency plan exists but is not used for runtime.

### 9. Performance/Benchmark Status

**Status:** Baseline measured but not yet stable targets.

**Evidence:** `docs/NAUTILUS_BACKTESTER_USAGE.md` lines 178-194. Measured 2026-06-09: 20 strategies × 2 days = 1.22s (0.031 s/strat/day). 8.2× speedup vs fresh replay at bounded tick count. Determinism: PASS (bit-identical metrics hashes).

**Missing:** 100×30d cell not yet measured. No automated CI benchmark gate.

### 10. UI Controls and Warnings

**Status:** Functional but advanced controls are in an active separate change.

**What exists:**
- `NautilusPanel.jsx` with Saved Strategy / YAML Direct tabs
- Cache mode selector (`none`, `nautilus_native`, `legacy`)
- Execution mode selector (`compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`)
- Result class badges (VALIDATED=green, SCREENING=yellow, BLOCKED=red)
- Experimental banners for native mode
- Actor plan warning display
- Cache stats badge

**What is in active change `nautilus-backtester-ui-advanced-controls`:**
- `planner_mode` selector
- `max_ticks` input
- `allow_native_experimental` checkbox
- Better validation gates

## What Remains for "Complete"

Per CLAUDE.md and `docs/NAUTILUS_COMPLETION_PLAN.md`, the migration is complete when:

1. **Strategy generates Nautilus orders** — ✅ DONE (`submit_order` in `nautilus_trade_fill`)
2. **Fills/PnL come from Nautilus `SimulatedExchange`** — ✅ DONE (event ledger + equity snapshots)
3. **Paper/live use the same strategy path** — ✅ DONE (same `YAMLSignalStrategy` + `execution_mode`)
4. **Indicators selected by planner or full plan with parity proven** — ⏳ PARTIAL (full plan default; planner parity not proven)
5. **Performance validates useful ranges without breaking fidelity** — ⏳ PARTIAL (screening cache works; mass batch not integrated)
6. **Default execution mode is `nautilus_trade_fill`** — ❌ NOT DONE (still `compat_fixed_slippage`)
7. **Real capital path (Step 5) ungated** — ❌ NOT DONE (deliberately blocked)

**Additional gaps not in the completion criteria but required for production confidence:**
- Automated compat-vs-native parity gate (currently manual/operator)
- Mass batch / Generator integration over Nautilus cache (not just individual backtests)
- Benchmark targets as CI gates (not just measured once)
- Paper/live parity automated CI (not just operator run)
- Testnet smoke checklist automated (not just manual)

## Approaches

### Approach A: Single Large Change

Promote `nautilus_trade_fill` to default, remove experimental flags, integrate all remaining gaps (mass batch, benchmark CI, automated parity gates, testnet automation), and declare migration complete.

- **Pros:** Clean milestone, one SDD cycle, clear "done" signal.
- **Cons:** Very large (~800+ lines), high review risk, long implementation time, single failure blocks everything.
- **Effort:** High.

### Approach B: Chained Changes (Recommended)

Break into 4-5 sequential, reviewable changes:

1. **Change B1: `promote-nautilus-native-default`** — Make `nautilus_trade_fill` default, remove `compat_fixed_slippage` as default, update CLI warnings, update docs. Keep compat as fallback.
2. **Change B2: `nautilus-automated-parity-gates`** — Automate compat-vs-native parity comparison in CI, add `parity_report` auto-rerun, add gate to block promotion if parity diverges.
3. **Change B3: `nautilus-mass-batch-generator-integration`** — Integrate Generator mass batch over Nautilus-native cache, add benchmark targets as CI gates.
4. **Change B4: `nautilus-testnet-automation`** — Automate testnet smoke checklist, add CI gate for testnet order submission.
5. **Change B5: `nautilus-real-capital-readiness`** — Unblock Step 5 (real capital) with mainnet guards, position reconciliation, explicit operator enable.

- **Pros:** Reviewable per change (~200-400 lines each), parallelizable where independent, lower risk, incremental validation.
- **Cons:** More SDD overhead, takes longer end-to-end, requires orchestrator discipline.
- **Effort:** Medium per slice, High overall.

### Approach C: Minimal Promotion + Deferred

Promote `nautilus_trade_fill` to default NOW, remove experimental metadata, and defer everything else (mass batch, testnet automation, real capital) to future work.

- **Pros:** Fastest path to "default native", reduces code complexity immediately.
- **Cons:** Leaves significant gaps (mass batch still on legacy, testnet manual, no real capital path). Docs would need to be honest about remaining debt.
- **Effort:** Low.

## Recommendation

**Approach B (Chained Changes)** is recommended. The gaps are real and independent; bundling them into one change creates review and validation risk that violates the project's fidelity-first principles.

**Specific recommendation:**
- Start with **B1: `promote-nautilus-native-default`** — this is the most impactful single slice.
- Parallelize **B2: `nautilus-automated-parity-gates`** with B1 if teams are available (they touch different files).
- Defer B5 (real capital) until testnet has sustained PnL evidence (per `docs/STRATEGY_PROMOTION_WORKFLOW.md`).

## Risks

1. **Native default promotion without automated parity** risks hiding fill-model divergence. Mitigation: B1 should include at least one deterministic parity test that runs in CI.
2. **Mass batch / Generator still on legacy cache** means the primary hunt-for-edge workflow is not yet native. Mitigation: B3 is critical before claiming "canonical" for screening.
3. **Testnet manual validation** means the ladder from backtest → paper → testnet is not fully automated. Mitigation: B4 should add a CI testnet smoke gate (dry-run against demo-fapi).
4. **Actor planner parity** is unproven. Full plan works but is slower. Mitigation: Do not promote minimal plan until parity is proven; keep full plan default.
5. **Performance for long ranges** is untested beyond 2 days. Mitigation: B2/B3 should include a 30-day benchmark gate.

## Unknowns

- Exact PnL divergence between native and compat on a 30-day range (only 1-day measured).
- Whether `nautilus_trade_fill` works correctly with all exit types (partial TP1, trailing, context invalidation) — only basic exit paths tested.
- Generator mass batch performance on Nautilus cache vs legacy cache (not measured).
- Testnet actual order rejection behavior for reduce-only exits (documented caveat but not systematically tested).

## First-Slice Boundaries

If starting with **B1: `promote-nautilus-native-default`**:

**In scope:**
- Change CLI default `--execution-mode` to `nautilus_trade_fill`
- Remove `native_experimental` metadata from metrics (keep event tracking)
- Update `NautilusPanel.jsx` default and banners
- Update docs (`CLAUDE.md`, `NAUTILUS_COMPLETION_PLAN.md`, `NAUTILUS_BACKTESTER_USAGE.md`)
- Add CI gate: native determinism ×3 + at least one parity check (auto-rerun compat baseline)
- Keep `compat_fixed_slippage` as explicit fallback option

**Out of scope:**
- Mass batch / Generator integration
- Testnet automation
- Real capital path
- Actor planner parity (keep full plan default)
- L2 fill modeling

**Estimated lines:** ~250-350 (CLI + API + UI + docs + tests).

---

## Ready for Proposal

**Yes** — but recommend splitting into chained changes rather than one `complete-nautilus-full-integration` monolith.

If the orchestrator wants a single change name, the scope should be narrowed to **"Promote Nautilus native fills to default + parity CI gates"** (B1+B2), with explicit follow-up changes for mass batch, testnet automation, and real capital.

---

*Artifact generated by SDD explore phase for `complete-nautilus-full-integration`.*
*Date: 2026-06-11*
