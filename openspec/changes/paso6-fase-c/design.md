# Design: Paso 6 Fase C — Stress Scenarios (fee-shock + slippage-×5)

## Technical Approach

Add `backend_nautilus/analysis/scenarios/` as a sibling of `wfo/`. It **reuses the WFO
guarded seam verbatim**: the runner calls `fold_runner.run_segment` directly with modified
`fees_pct` / `slippage_pct` kwargs — it does NOT re-implement `_build_replay_argv`, the
subprocess launch, or the read-back. Baseline + N scenarios = N+1 fresh
`nautilus_trade_fill` replays. `report.py` is a pure verdict function. A CLI mirrors
`run_wfo_nautilus.py` / `latency_stress_sweep.py`. The verdict is **emitted, not
server-enforced** (documented in the ladder as Step 2c).

## Dependency direction (inward)

```
scripts/run_scenarios_nautilus.py
        │  (orchestration, I/O, argparse)
        ▼
scenarios/runner.py ──uses──► wfo/fold_runner.run_segment  (guarded argv + read-back)
        │                              │
        ▼                              ▼
scenarios/report.py (pure)      wfo/contracts.SegmentMetrics, WfoError
        │                              ▼
scenarios/contracts.py ──────► analysis/loader.load_run, stdlib
```
`scenarios/` imports SegmentMetrics + WfoError from `wfo.contracts` and `run_segment` from
`wfo.fold_runner`. Nothing in `wfo/` is modified.

## Key Decision 1 — Reuse `run_segment`, NOT `_build_replay_argv`

| Option | Tradeoff | Decision |
|--------|----------|----------|
| Call `run_segment(..., fees_pct=base*mult, slippage_pct=base*mult)` | Inherits BOTH guardrails (argv #1 + read-back #2) + stale-file cross-check + SegmentMetrics in ONE call; zero duplication | **CHOSEN** |
| Rebuild argv via `_build_replay_argv` in scenarios | Duplicates the subprocess/read-back logic → guards can drift | Rejected |
| Extend `_build_replay_argv` to thread `--maker-fees-pct` | Mutates a frozen Familia-B seam + its guard tests | Rejected — see Risks |

The multipliers flow into the SAME `_build_replay_argv` (always `nautilus_trade_fill` +
`--mode precise`, `--use-nautilus-cache` un-injectable) and the SAME read-back
(`execution_mode`/`validation_status`/strategy-window identity). Fee-shock stresses the
**taker `--fees-pct` only** in this slice (that is what `run_segment` threads); maker-fee
threading is deferred (Risks).

## Key Decision 2 — Fail-closed via WfoError → ScenarioError

`run_segment` HARD-RAISES `WfoError` on any non-VALIDATED / stale / fidelity violation. The
runner catches `WfoError` and re-raises `ScenarioError` (its own type, mirror of `WfoError`,
explicit `raise` — never `assert`), aborting the whole run. This is **strictly more
fail-closed** than Step 2b's per-cell continue: a non-VALIDATED stressed cell can never
produce a false `ROBUST`. No verdict is emitted on abort. (Rejected: parsing WfoError message
strings to continue-and-mark — fragile, would duplicate the read-back.)

## Key Decision 3 — Verdict math (named constants in `report.py`)

```
FEE_SHOCK_MULTIPLIER   = 2.0   # taker fee ×2 (funding/tier regime shift)
SLIPPAGE_MULTIPLIER    = 5.0   # slippage ×5 (Step-2b-class adverse stress)
RETENTION_FLOOR        = 0.50  # inherited from Step 2b RETENTION_MIN
RETENTION_ROBUST       = 0.80  # high band for a clean ROBUST
```
Metric axis = **net `total_pnl`** (mirrors Step 2b `_degradation`).
- `retention_pct = stressed_pnl / baseline_pnl` (baseline > 0 only).
- `degradation_pct = (stressed_pnl - baseline_pnl) / abs(baseline_pnl)`.
- `sign_flipped = (baseline_pnl > 0) and (stressed_pnl <= 0)`.
- Per-scenario `passed = (not sign_flipped) and (retention_pct >= RETENTION_FLOOR)`.

`promotion_gate` (fail-closed):
| Condition | Verdict |
|-----------|---------|
| baseline 0 trades OR baseline `total_pnl <= 0` | **INCONCLUSIVE** (no edge to stress) |
| ANY scenario `sign_flipped` OR `retention < RETENTION_FLOOR` | **REJECT** |
| ALL scenarios `retention >= RETENTION_ROBUST` (no flip) | **ROBUST** |
| otherwise (all ≥ floor, ≥1 in [0.50,0.80)) | **CAUTION** |

Justification: 50% floor = proven Step 2b policy; 80% band flags edges that survive but
bleed materially under cost — the exact "fee bump turns +5% into −1%" case Paso 6 targets.

## Data Contracts (`contracts.py`)

- `ScenarioSpec(name: str, fees_multiplier: float, slippage_multiplier: float)` — resolved to
  concrete `fees_pct = base*fees_multiplier`, `slippage_pct = base*slippage_multiplier` at run
  time (one axis stressed per spec; the other multiplier = 1.0).
- `ScenarioResult(name, fees_multiplier, slippage_multiplier, baseline_metrics: SegmentMetrics,
  stressed_metrics: SegmentMetrics, degradation_pct, retention_pct, sign_flipped, passed)`.
- `ScenarioRunIdentity(strategy, date_from, date_to, capital, leverage, baseline_fees_pct,
  baseline_slippage_pct)`.
- `ScenarioReport(schema_version="scenarios/1", generated_at, run, scenarios: list[ScenarioResult],
  passed_count, failed_count, promotion_gate: str, inconclusive: bool)`.
- `class ScenarioError(Exception)`.

JSON: `dataclasses.asdict` + `json.dump(indent=2, sort_keys=True, default=str)`; all numeric
values cast `float()/int()` before dataclass construction (numpy→python, byte-determinism —
`run_segment` already casts).

## File Changes

| File | Action | Description |
|------|--------|-------------|
| `backend_nautilus/analysis/scenarios/__init__.py` | Create | package marker |
| `backend_nautilus/analysis/scenarios/contracts.py` | Create | 4 dataclasses + `ScenarioError`, `SCHEMA_VERSION="scenarios/1"` |
| `backend_nautilus/analysis/scenarios/runner.py` | Create | `run_baseline`+`run_scenario` via `run_segment`; WfoError→ScenarioError; output dirs `baseline/`,`fee_shock/`,`slippage_5x/` |
| `backend_nautilus/analysis/scenarios/report.py` | Create | pure `build_report(baseline, results, identity)`→verdict |
| `scripts/run_scenarios_nautilus.py` | Create | argparse CLI, dry-run+estimate+confirm, `scenarios.json`+`SUMMARY.md`, exit codes |
| `backend_nautilus/analysis/scenarios/tests/…` | Create | mocked-subprocess + verdict tests |
| `docs/STRATEGY_PROMOTION_WORKFLOW.md` | Modify | add **Step 2c**; update ladder ASCII (line 24) |

## Output dirs

`results/scenarios_<run_id>/{baseline,fee_shock,slippage_5x}/`. Deterministic, KEPT for audit
(like WFO fold dirs) — **no rmtree needed**; `run_segment`'s stale-file identity read-back
already protects a reused dir. (`_scoped_rmtree` pattern only applies if we ever clean tmp
trials — we don't.)

## CLI

Mirror `run_wfo_nautilus.py`: `--strategy --from --to --capital --leverage --slippage-pct
--fees-pct --fee-multiplier(2.0) --slippage-multiplier(5.0) --symbol --data-dir
--strategies-dir --seconds-per-day --fixed-overhead-s --timeout-safety --output --dry-run
--yes --verbose`. Estimate `= (N+1) * (fixed_overhead_s + days*seconds_per_day)`. Confirm gate,
then `scenarios.json` + ASCII `SUMMARY.md`. Exit codes: **ROBUST=0, REJECT=1, arg-error=2,
INCONCLUSIVE=3, CAUTION=4** (CAUTION nonzero so CI flags it for human review).

## Testing Strategy

| Layer | What | Approach |
|-------|------|----------|
| Unit | verdict boundaries ROBUST/CAUTION/REJECT/INCONCLUSIVE, sign-flip, 0-trade/≤0 baseline | call `report.build_report` with synthetic `SegmentMetrics` — no subprocess |
| Unit | determinism | same inputs → byte-identical `scenarios.json` |
| Integration | fidelity guard #1 | mock ONLY `subprocess.run`; capture argv; assert every scenario argv has `nautilus_trade_fill` and NEVER `--use-nautilus-cache` (real `_build_replay_argv`) |
| Integration | fidelity guard #2 | mock writes `metrics.json` with wrong strategy/date OR `validation_status!="VALIDATED"` → assert `ScenarioError` raised (fail-closed) |
| Integration | fee/slippage multipliers | assert resolved `--fees-pct`/`--slippage-pct` == base×multiplier in captured argv |

Mock ONLY `subprocess.run` (writes fake trades/metrics/equity.json into `output_dir`) so real
`_build_replay_argv` + real read-back + real `load_run` run per scenario and mocks cannot
drift. All writes to `tmp_path`.

## Ladder doc integration

Add **`## Step 2c — Stress Scenarios (Finalists Only)`** immediately after Step 2b, same
format: purpose, run command, exit-code table, verdict rule (2.0×/5.0× multipliers, 50%/80%
bands), and an explicit note it is a **documented pre-paper check, NOT server-enforced**
(no `generator_routes.py` change). Update the ladder ASCII at line 24 to insert
`[2c] STRESS ─── GATE: fee-shock + slippage-×5 (no sign flip, retention ≥ 50%)`.

## Ordering (for tasks)

1. `contracts.py` → 2. `report.py` (+ verdict tests) → 3. `runner.py` (+ mocked-subprocess
guard tests) → 4. `run_scenarios_nautilus.py` (+ dry-run/exit-code tests) → 5.
`STRATEGY_PROMOTION_WORKFLOW.md`.

## Risks / Open

- **Maker-fee not stressed.** `run_segment` threads only taker `--fees-pct`; threading
  `--maker-fees-pct` would mutate the frozen `_build_replay_argv` signature + its guard tests.
  Deferred; documented as a non-goal-for-now. Only taker fee ×2 in this slice.
- **Stricter than Step 2b.** Non-VALIDATED stressed cell aborts the run (no partial report)
  vs Step 2b's continue-and-mark — intentional, maximally fail-closed.
- **Thresholds (2.0×, 5.0×, 0.50, 0.80)** are starting policy; calibrate against a real
  robust-vs-fragile pair (as Step 2b was) in a follow-up.
- Vol-spike out of scope (fidelity — no aggTrade synthesis). Latency = Step 2b, referenced.

## Migration / Rollout

No migration. Additive module + CLI + doc. No frontend, no `generator_routes.py` change.
```
