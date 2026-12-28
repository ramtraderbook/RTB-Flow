# Strategy Promotion Workflow — Paper to Live

> **Project rule #1 (inviolable):** If the backtester lies, everything downstream is smoke.
> This promotion ladder exists to enforce that invariant at every step.

A strategy cannot touch real capital until it survives every rung of this ladder.
Each gate is a hard stop, not a recommendation.

---

## The Ladder

```
  aggTrades (historical)
        │
        ▼
  [1] BACKTEST ──── GATE: result_class=VALIDATED + fidelity gates pass
        │
        │  SCREENING only: never promote directly from cache
        ▼
  [2] SCREENING ─── GATE: finalists must be re-run as fresh replay before Step 3
        │
        ▼
  [2b] LATENCY ──── GATE: finalist survives latency stress (no sign flip, PnL retention ≥ 50% at conservative tier)
       STRESS
        │
        ▼
  [2c] STRESS ────── GATE: fee-shock + slippage-×5 (no sign flip, retention ≥ 50%)
        │
        ▼
  [3] PAPER ──────── GATE: paper/replay parity gate passes (structural match)
        │
        ▼
  [4] TESTNET ─────── GATE: automated smoke test (backend_nautilus/tests/test_testnet_smoke.py via nautilus-testnet-smoke-gate or fidelity gates) passes (or skips cleanly when no keys)
        │
        ▼
  [5] REAL ──────────── BLOCKED — deliberately gated; criteria documented below
```

---

## Step 1 — Backtest (Fresh Nautilus Replay)

**Campaign dual exit gate:** Until native bracket parity is proven on testnet, live defaults to bar-close exits. Campaign candidates must pass both fresh Replay and WFO under native brackets and `--legacy-bar-exits`, with separately sealed, verified evidence. Each stage therefore runs twice per candidate; later stages refuse without dual proof. Other lanes retain their own gates. See [Campaign pipeline](CAMPAIGN_PIPELINE.md#dual-exit-model-validation).

**Campaign OOS policy:** New parameter approvals declare the versioned template `{"campaign_oos_policy":{"version":1,"min_trades":10,"min_total_pnl_haircut_exclusive":0}}`, bound into the approved parameter hash. The policy key is reserved and prohibited in strategy YAML parameters; legacy strategy parameters named `oos` remain unchanged. After fidelity PASS, OOS needs ≥10 trades and positive `total_pnl_haircut`; fewer trades is INCONCLUSIVE, non-positive PnL is FAIL, and malformed metrics are ENGINE_ERROR. The policy is verified before reveal. Historical approvals without it retain their existing behavior until reapproval; no historical rows are rewritten. See [Campaign pipeline](CAMPAIGN_PIPELINE.md#replay-and-oos-verdicts).

**Purpose:** Prove the strategy has edge on real historical aggTrades data via
the canonical Nautilus execution path.

**Gate:** `result_class=VALIDATED` in `metrics.json`. This means:
- No cache flags used (`cache_source=none`).
- Fidelity gates pass: determinism ×3, no wall-clock leak detected.
- `gate_status=passed` in `metrics.json`.

**Generator replay approval (operator filters).** For a strategy produced by the
Generator, `VALIDATED` only proves Replay fidelity. `POST
/api/generator/strategies/{id}/promote` additionally re-applies the owning run's
operator filters (profit factor, drawdown, trades, win rate, ...) to this Replay's
metrics and stores `fitness_json.replay_approval` with verdict `APPROVED` or
`REJECTED` and one observed/required check per filter. Cribado may pre-filter
candidates on approximate metrics, but this full-window Replay is the only source of
"approved"; a `REJECTED` verdict blocks `POST /strategies/{id}/save`. It fails
closed (`REPLAY_APPROVAL_UNAVAILABLE`, nothing recorded) when the filters or the
Replay evidence are missing. The robustness receipt gate (Step 2c / gate 6C) is
separate and unchanged. See `docs/LLM_GENERATOR.md` § "Aprobación por Replay de
ventana completa".

**H2 note (zero-latency baseline):** `--latency-ms` defaults to `0.0`, so a
Step 1 `VALIDATED` run is normally produced at the zero-latency fidelity
baseline (`metrics["zero_latency_baseline"]=true`) — optimistic, not a
promotion credential by itself. The Step 2b latency-sweep tooling below
should read this flag; it is MANDATORY before promotion, it is not being
rebuilt here.

**Run (fresh native replay — promotable):**
```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy <name> \
    --from YYYY-MM-DD --to YYYY-MM-DD \
    --execution-mode nautilus_trade_fill \
    --force-native \
    --parity-report
```

**Run (compat baseline — NOT promotable, debug/baseline lane only):**
```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy <name> \
    --from YYYY-MM-DD --to YYYY-MM-DD \
    --execution-mode compat_fixed_slippage
```
`compat_fixed_slippage` fills via `TradeSimulator` (a fills model *inside*
Nautilus, portable of legacy logic — it is not the Legacy engine), not the
`SimulatedExchange`. Per ADR-2 it always classifies as `result_class=COMPAT`
(`scripts/run_backtest_nautilus.py::_classify_result`), never `VALIDATED`, and
`record_fresh_promotion` (`backend/api/generator_routes.py`) hard-gates on
`execution_mode=nautilus_trade_fill` + `result_class=VALIDATED` — a COMPAT run
can never satisfy that gate. Use it only for debugging/baseline comparison,
never as evidence for promotion.

**Blocker:** Any of the following blocks promotion:
- `result_class=SCREENING` (cache was used) — see Step 2.
- `result_class=COMPAT` — `compat_fixed_slippage` fills via `TradeSimulator`,
  a baseline/debug lane, never promotable — see above.
- `result_class=EXPERIMENTAL` — native execution without confirmed gate pass.
- `result_class=BLOCKED` — gate failure or unsupported mode.
- `gate_status=failed` — determinism or wall-clock leak detected.

**Fidelity gates (run separately):**
```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_fidelity_gates.py
```
Expected: exit code 0, `GATE_PASS all`, `nautilus_trader_available=true`.

**Reference:** `docs/NAUTILUS_BACKTESTER_USAGE.md` — sections
"Result Classification" and "Screening Benchmark Playbook § Steps 6–8".

---

## Step 2 — Screening (Cache / Mass-Batch)

**Purpose:** Fast filter over many candidate strategies before committing to
full replays. Lane A of the two-lane architecture.

**Generator (default path):** AUTO/MANUAL/LLM runs use Nautilus Cribado by default
(`use_nautilus=true` since `ed2ed5b`). Results are `SCREENING`; promote only after
"Validate fresh" (fresh replay → `VALIDATED` lineage). See `docs/NAUTILUS_BACKTESTER_USAGE.md` § PR3.

**Rule (inviolable):** Cache-backed results are `SCREENING` only.
A `SCREENING` result is a signal to investigate, never a promotion credential.
For maker YAMLs, Cribado ignores execution and reports entry signals only, not
maker PnL, win rate or fills. Lab shows the execution-ignored note and signal
count instead of financial metrics. Validate the original execution settings in
fresh Replay; Generator-bound maker validation uses `cross`.

**Enforcement (code-level, not just convention):** the no-shortcut rule is enforced
server-side and fails closed at three layers, so no UI action or client call can
promote a `SCREENING` result directly:

| Layer | Guard | Where |
|-------|-------|-------|
| Classification | `used_cache=True` → `SCREENING` is the **first** branch, before any `VALIDATED` path | `scripts/run_backtest_nautilus.py::_classify_result` |
| Production save | Refuses a `SCREENING` row without a recorded `promoted_to_nautilus_run_id`; fails closed on any read error | `backend/api/generator_routes.py::save_strategy_to_production` |
| Promote → VALIDATED | The referenced fresh run must be `status=done` + `cache_mode=none` + `execution_mode=nautilus_trade_fill` + `result_class=VALIDATED`, and pass an **identity** gate (same YAML fingerprint) and **window** gate (same dates). `result_class` is read server-side from the run's own `metrics.json`, never from the client body | `backend/api/generator_routes.py::record_fresh_promotion`, `backend_nautilus/api/backtest_routes.py::get_run_validation_state` |

Locked by tests: `backend/tests/generator/test_promote_validated_gate.py` (rejects
`SCREENING`/`EXPERIMENTAL`/`BLOCKED`/`None`, identity mismatch, window mismatch,
fail-closed) and `backend/tests/generator/test_cribado_migration.py` (production-save
gate). Changing any of these guards must keep these tests green.

**Build cache, then screen:**
```bash
# Build Nautilus-native cache for the date range
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/build_cache_nautilus.py \
    --from 2026-03-10 --to 2026-03-12 \
    --chunk-days 3 --warmup-days 0

# Screen with cache
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy <name> \
    --from 2026-03-10 --to 2026-03-12 \
    --execution-mode compat_fixed_slippage \
    --use-nautilus-cache
```

Expected: `result_class=SCREENING`, `cache_source=nautilus_native`,
`result_usage=SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED`.

**Blocker:** Never proceed to Step 3 with a `SCREENING` result.
Finalists MUST be re-run as fresh Nautilus replay (no cache flags) before
claiming edge or moving to paper.

**Reference:** `docs/NAUTILUS_BACKTESTER_USAGE.md` — "Cache Modes and Trust
Semantics" and "Screening Benchmark Playbook". Architecture context:
`docs/NAUTILUS_STATUS.md` — "Arquitectura de dos carriles".

---

## Step 2b — Latency Stress (Finalists Only)

**Purpose:** The zero-latency baseline is optimistic — a signal fired at sim-time T
fills at T, as if the wire had no delay and the triggering liquidity were still
resting. A scalping/intraday edge that only survives at latency 0 is a mirage that
dies on real fills. Before a finalist touches paper it MUST survive realistic wire
latency.

**Applies to:** finalists with a `VALIDATED` fresh replay (Step 1). Screening
(Step 2) is exempt — the Cribado cache is never latency-stressed and its venues
never receive a `LatencyModel`.

**Run (fresh native replay across a latency sweep, no cache):**
```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/latency_stress_sweep.py \
    --strategy <name> \
    --from YYYY-MM-DD --to YYYY-MM-DD \
    --latencies 0,30,80 \
    --capital 500
```
Output: `results/latency_stress/<strategy>_<from>_<to>/SUMMARY.md` (degradation
table + verdict) and `summary.json`. See `docs/NAUTILUS_BACKTESTER_USAGE.md` §
"Latency Stress Sweep (promotion playbook)".

**Exit code contract (for CI/automation — no need to parse `SUMMARY.md`):**

| Exit code | Meaning |
|---|---|
| `0` | PASS — passes the latency gate at the conservative tier |
| `1` | FAIL — sign flip or PnL retention below policy at the conservative tier |
| `2` | Argument error — e.g. `--latencies` missing `0`, missing a latency `> 0`, or missing a latency `>= CONSERVATIVE_TIER_MS` (50 ms default). The sweep never runs. |
| `3` | INCONCLUSIVE — baseline produced 0 trades or non-positive net PnL; there is no positive edge to stress, so no PASS/FAIL verdict can be trusted |

`--latencies` must ALWAYS include `0` (the baseline) AND at least one latency
`>= CONSERVATIVE_TIER_MS`. A sweep entirely below the conservative tier (e.g.
`--latencies 0,30` with the 50 ms default) is rejected up front (exit `2`)
rather than silently judging the verdict at the lower tier — a promotion-grade
PASS must never be quietly downgraded to weaker evidence.

**Gate (judged at the conservative tier — the run at/above 50 ms; 80 ms with the
default sweep):** a finalist PASSES only when, versus the zero-latency baseline:
- **No sign flip** — net PnL stays positive, and
- **PnL retention ≥ 50 %** of the zero-latency net PnL.

**Blocker:**
- A **sign flip** at the conservative tier — the edge is latency-manufactured. Do
  not promote.
- **PnL retention < 50 %** at the conservative tier — the edge is too latency-
  fragile for honest fills. Do not promote without an explicit, documented
  exception.
- A **0-trade baseline** → the sweep is `INCONCLUSIVE`, not a pass. Choose a window
  where the strategy actually trades before claiming latency robustness.
- Any sweep cell that is not `result_class=VALIDATED` / `cache_source=none` /
  `gate_status=passed` is flagged NOT promotable and cannot count toward the gate.

**Calibration evidence** (the threshold is a policy, exercised on both a robust and
a fragile exit path so the gate is proven to discriminate, not just to pass):

| Strategy | Thesis / exit model | Trades | PnL retention @80ms | Sign flip | Verdict |
|----------|---------------------|--------|---------------------|-----------|---------|
| `05142026_test_generator_manual_vah_position_only` | VAH position, 15m · `bar_close_heuristic` | 23 | 99.8 % | no | PASS (latency-robust) |
| `05142026_vah_daily_breakout_long` | RANGE breakout, 15m, tight 1 % SL · `bar_close_heuristic` | 14 | 100.2 % | no | PASS (latency-robust) |
| `05152026_diagnostic_vwap_tap_fidelity` | intrabar SL/TP · **`--native-bracket-exits`** | 13 | **9.0 %** | no | **FAIL (latency-fragile)** |

The gate discriminates cleanly, and the split is by **exit model**, not by entry
thesis:

- **`bar_close_heuristic` → latency-robust.** This exit model is the
  unconditional default on the LIVE path (paper/testnet/real, pinned
  regardless of any backtest flag). In the BACKTEST it is NOT the default —
  the backtest default is native bracket exits
  (`native_bracket_exits=True`, `backend_nautilus/backtest/config.py:43`,
  ADR-0009); the two 15m examples above ran with `bar_close_heuristic` in
  the backtest (via `--legacy-bar-exits` or a pre-ADR-0009 run), which is
  precisely why they are useful as the latency-robust calibration case here.
  SL/TP are decided at the 5m
  bar close, so latency cannot make a fill miss a fleeting intrabar touch. Entries
  are market orders whose fill price barely moves in 80 ms on a liquid instrument;
  trade count is identical across latencies. Both 15m strategies keep ≈ 100 % of PnL
  → the gate does not punish robust strategies.
- **`--native-bracket-exits` (intrabar tick order) → latency-fragile.** Here SL/TP
  fill on the real tick that touches the level, so an 80 ms delay fills them later
  and worse. Same 13 trades and same 61.5 % win-rate, but PnL collapses from +5.32 %
  to +0.48 % (retention **9 %**) and profit factor from 2.87 to 1.17 — the loss is
  entirely in **exit fill price**, exactly what the gate must catch. It correctly
  **fails**.

This is why the exit-model flip (Step below) must be validated against real fills:
the bracket path's fidelity claim lives in fill price, and fill price is precisely
what latency and real microstructure move most. The retention floor + hard sign-flip
block, judged at a conservative tier, passes the robust cases and fails the fragile
one — the discrimination the gate exists to provide.

For a staged Campaign candidate, pass `--strategies-dir <staging-dir>`; the same directory is forwarded to each Replay and binds the receipt hash. This option cannot be combined with `--skip-existing`; use fresh cells.

**Reference:** `docs/NAUTILUS_BACKTESTER_USAGE.md` — "Latency Stress Sweep".
Helper: `scripts/latency_stress_sweep.py`. Latency isolation: `backend_nautilus/backtest/latency.py`.

**Receipt content-binding (R4 hardening — R-05):** every `summary.json` this
sweep writes now stamps `meta.strategy_yaml_sha256` (sha256 of the strategy
YAML's exact bytes at sweep time, resolved from `backend/signals/strategies/
<strategy>.yaml`/`.yml`). `run_live_nautilus.py::_check_latency_receipt`
(consumed by Step 3 and Step 4 below) compares this against the CURRENT
strategy YAML's hash at gate time and rejects a receipt whose strategy config
was edited after the sweep ran — a receipt earned against an old YAML no
longer silently validates a new one. Receipts written before this field
existed (no `strategy_yaml_sha256`) are accepted without content-binding
(back-compat).

**Receipt freshness strictness (R4 hardening — L-mtime):** a receipt's
"produced at" timestamp prefers `meta.generated_at`; only OLD receipts
lacking that field fall back to the `summary.json` file's mtime (a weaker,
`touch`/`git checkout`/copy-renewable timestamp) — and doing so now ALWAYS
logs a loud warning. Set `LATENCY_RECEIPT_REQUIRE_GENERATED_AT=1` to reject
such generated_at-less receipts outright instead of trusting mtime at all
(default OFF, back-compat).

---

## Step 2c — Stress Scenarios (Finalists Only)

**Purpose:** Reruns a finalist's `VALIDATED` baseline replay under adverse
execution-cost conditions — a fee-shock (taker `--fees-pct` ×2, e.g. a
funding/tier regime shift) and a slippage stress (`--slippage-pct` ×5,
Step-2b-class adverse move) — and compares each stressed replay against the
clean baseline. **Gate 6C (implemented): the verdict IS launch-enforced.**
`scripts/run_live_nautilus.py` refuses to start a PAPER or `--testnet-exec`
session unless an acceptable, non-expired, content-bound Fase C receipt
(`promotion_gate=ROBUST`, or `CAUTION` with `ROBUSTNESS_GATE_ACCEPT_CAUTION=1`)
exists for the strategy — see `_check_robustness_receipt` and
`docs/ROBUSTNESS_PROMOTION_GATE_6C_DESIGN.md`.

**Server-side belt-and-braces (Generator route, since
`2026-07-17-robustness-gate-6c-generator-wiring`):** the receipt-checking
logic was extracted into a shared, stdlib-only module
(`backend_nautilus/live/robustness_gate.py::check_robustness_receipt`) and
wired into `POST /strategies/{id}/save`
(`generator_routes.py::save_strategy_to_production`), inserted immediately
after the existing Change-3 `SCREENING_PRODUCTION_GATE` and before the YAML
write. Policy is **strict-on-evidence, defer-on-absence** — NOT a full
fail-closed mirror of the launcher, because Step 2c's own sweep resolves the
strategy YAML from `backend/signals/strategies` (its default
`--strategies-dir`), which for a Generator strategy only exists AFTER this
very save; a strict fail-closed-on-absence route gate would deadlock the
promote → save → sweep 2b/2c → paper ladder:
- A FRESH, content-bound receipt whose verdict fails the policy (REJECT/
  INCONCLUSIVE always; CAUTION unless `ROBUSTNESS_GATE_ACCEPT_CAUTION=1`) →
  the save is HARD-BLOCKED with `422 PROMOTION_ROBUSTNESS_REJECTED`.
- Absence, staleness, or a hash-mismatched receipt (the NORMAL pre-sweep
  state) → the save proceeds. The response preserves `"robustness":
  "unvalidated"` and adds `"robustness_reason"`: `"no_receipt"` when no
  receipt/evidence exists, or `"stale_or_unbound"` when evidence exists but
  is stale or does not bind to the YAML. These cases log WARNING.
  `ImportError` from the gate also proceeds with `"robustness":
  "unvalidated"` and `"robustness_reason": "gate_unavailable"`, but logs
  ERROR. `record_fresh_promotion` and `_classify_result` remain untouched.
- An acceptable (ROBUST, or accepted CAUTION) receipt → the save proceeds
  with `"robustness": "validated"` and omits `"robustness_reason"`.
- No server-side escape hatch. `scripts/run_live_nautilus.py` remains the
  sole fail-closed authority for the paper/testnet-exec lanes — this route
  wiring is defense-in-depth, not a replacement.
Step 2c remains a manual instrument for producing the receipt, same category
as Step 2b, but the receipt it produces is no longer advisory at EITHER the
live launcher OR (for known-bad, current evidence) the Generator save route.

**Applies to:** finalists with a `VALIDATED` fresh replay (Step 1), same
scope as Step 2b. Reuses the WFO guarded seam (`wfo/fold_runner.run_segment`)
verbatim — every scenario is a fresh `nautilus_trade_fill` replay, never
Cribado cache.

**Calibration note:** the fitness/ranking `execution_haircut` (native runs
only — see `docs/NAUTILUS_BACKTESTER_USAGE.md`) defaults to `--slippage-pct
0.01` (2 bps roundtrip). This is a **provisional, uncalibrated floor**, not a
measured venue statistic — it should be replaced by the measured ADVERSE-p95
from `scripts/compare_fills_vs_backtest.py` once real paper/testnet fill
sessions exist to calibrate against.

**Run (baseline + fee-shock + slippage-×5, all fresh native replays):**
```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_scenarios_nautilus.py \
    --strategy <name> \
    --from YYYY-MM-DD --to YYYY-MM-DD \
    --capital 500 --yes
```
Output: `results/scenarios_<strategy>_<from>_<to>_fee_x<mult>_slip_x<mult>/scenarios.json`
(machine-readable, directory name reflects the ACTUAL multipliers used) and
`SUMMARY.md` (degradation table + verdict).

**Exit code contract (for CI/automation — no need to parse `SUMMARY.md`):**

| Exit code | Meaning |
|---|---|
| `0` | ROBUST — all scenarios retain ≥ 80 % of baseline net PnL, no sign flip |
| `1` | REJECT — a **legitimate verdict**: a scenario sign-flips or retains < 50 % of baseline net PnL |
| `2` | Argument error — the CLI never runs (missing/invalid args, non-positive `--fee-multiplier`/`--slippage-multiplier`, malformed or inverted `--from`/`--to`) |
| `3` | INCONCLUSIVE — baseline produced 0 trades or non-positive net PnL |
| `4` | CAUTION — no hard fail, but at least one scenario retains between 50 % and 80 % of baseline net PnL |
| `5` | **Abort** — a `ScenarioError` was raised (baseline/subprocess failure, subprocess timeout, a non-`VALIDATED`/wrong-`execution_mode` stressed cell on read-back, the stale-artifact/read-back guard inherited from `wfo/fold_runner.run_segment`) **or** the operator declined the `[y/N]` confirmation prompt (including an EOF, e.g. non-interactive stdin with no `--yes`): NOT a verdict either way, the run itself never produced (or never attempted) a trustworthy result. Distinct from `1` (REJECT) so CI can tell "the edge failed the stress test" / "the operator said no" apart from "the stress test itself could not run" |

**Gate:** a finalist is judged on net `total_pnl` for each scenario versus
baseline:
- **ROBUST** — every scenario keeps ≥ 80 % of baseline net PnL, no sign flip.
- **CAUTION** — no sign flip and no scenario below the 50 % floor, but at
  least one scenario is in the `[50 %, 80 %)` band — the edge survives but
  bleeds materially under stressed costs.
- **REJECT** — any scenario sign-flips (net PnL ≤ 0), or any scenario
  retains < 50 % of baseline. If any stressed cell is not `VALIDATED` on
  read-back (fail-closed — a non-VALIDATED cell can never produce a false
  ROBUST) the whole run **aborts with no partial report** instead (exit
  code `5`, not a REJECT verdict — stricter than Step 2b's
  continue-and-mark).

**Campaign CLI:** `scripts/run_campaign.py run --accept-scenarios-caution` is an
explicit operator opt-in for a fresh, content-bound CAUTION receipt. The flag must
be spelled in full; abbreviations are rejected. The gate
records the choice in `details.accept_caution_opt_in`; it never changes the
50 % floor or 80 % ROBUST threshold. Without the flag the opt-in is false.
Advancing from `SCENARIOS_PASSED` to latency does not re-evaluate scenarios,
so repetition is not needed for that step. Later `approved_for_paper` does
re-evaluate scenarios: repeat the flag on that invocation if accepting CAUTION,
and provide the applicable scenarios results root. This is not live arming.

**Blocker:**
- A **sign flip** under fee-shock or slippage-×5 — the edge is a cost-regime
  mirage. Do not promote.
- **Retention < 50 %** under either scenario — the edge is too cost-fragile
  for a fee/slippage regime shift. Do not promote without an explicit,
  documented exception.
- A **0-trade or non-positive baseline** → `INCONCLUSIVE`, not a pass. Choose
  a window/strategy that actually trades with a positive zero-stress edge.
  The runner skips all stressed replays as soon as it detects this (early-out
  right after the baseline replay) — it never burns the fee-shock/slippage
  replay hours on a run that is already known to be INCONCLUSIVE.

**Note:** only the taker `--fees-pct` is stressed in this slice (`run_segment`
threads only that parameter); maker-fee stress is deferred (see design doc
Risks). Thresholds (2.0×, 5.0×, 50 %, 80 %) are starting policy, mirroring
Step 2b's calibrated 50 % floor.

For a staged Campaign candidate, pass `--strategies-dir <staging-dir>` and `--work-root <replay-work-dir>` to select the YAML and replay artifacts directory. Without `--work-root`, the existing `results/scenarios_<run_id>/` default remains.

**Reference:** `backend_nautilus/analysis/scenarios/` (contracts/runner/report).
Helper: `scripts/run_scenarios_nautilus.py`.

### WFO CLI (`scripts/run_wfo_nautilus.py`) — Exit Code Contract

The Walk-Forward Optimization (Familia B) CLI follows the same semantic
exit-code convention as Step 2c's Stress Scenarios CLI above (`PASS`/
`WARNING`/`FAIL` distinct from a run-abort, distinct from an argparse
error):

| Exit code | Meaning |
|---|---|
| `0` | PASS — `oos_profitable_count >= 2` and `median_decay_pct > -0.40` (and, with `--optimize`, the fold-min DSR is `> 0.6` and no fold's DSR was incomputable) |
| `1` | FAIL — a **legitimate verdict**: `oos_profitable_count < 1` or `median_decay_pct <= -0.60` |
| `2` | Argument error — the CLI never runs (missing/invalid args, malformed or inverted `--from`/`--to`, etc.) |
| `4` | WARNING — no hard fail, but the decay/profitability thresholds are between PASS and FAIL, **or** (`--optimize` only) the fold-min DSR is `<= 0.6`, **or** a would-be PASS was downgraded because at least one fold's DSR was incomputable (`dsr_incomplete`) — an honest downgrade, never silently treated as a clean PASS. A base FAIL stays FAIL (exit `1`); `dsr_incomplete` only downgrades a would-be PASS. |
| `5` | **Abort** — a `WfoError` was raised (subprocess/fidelity failure, subprocess timeout, a non-`VALIDATED`/wrong-`execution_mode` segment on read-back, the stale-artifact/read-back guard in `wfo/fold_runner.run_segment`, `nautilus_trader` not importable by this interpreter) **or** the operator declined the `[y/N]` confirmation prompt (including an EOF, e.g. non-interactive stdin with no `--yes`): NOT a verdict either way. Distinct from `1` (FAIL) so CI can tell "the fold could not run" / "the operator said no" apart from "the strategy failed the walk-forward test" |

**Reference:** `backend_nautilus/analysis/wfo/` (contracts/fold_runner/optimizer/report).
Helper: `scripts/run_wfo_nautilus.py`.

---

## Step 3 — Paper (Live Data, Native Fills, Unattended)

**Purpose:** Run the strategy against real live market data, fills via
Nautilus `SimulatedExchange` (same engine as backtest). Then replay the
captured live ticks back through the backtester and verify structural parity.

### Maker paper (diagnostic fills only)

YAML `execution.entry_order: limit` is a post-only LIMIT. The strategy clock
requests cancellation after `entry_timeout_seconds`; the strategy neither
reprices the order nor replaces it with a MARKET entry. Only confirmed fills
consume the signal's daily slot and cooldown. A new trade waits for the prior
maker cycle's orders, position and ledger to reconcile.

Paper starts a stock NautilusTrader 1.231.0 Sandbox: it matches live Binance
aggTrades (`trade_execution=True`, `bar_execution=False`) directly in the L1
simulated book, without the paired size-bearing quotes of fresh Replay.
The default fill model can fill on touch, with no queue-position or liquidity
consumption model. A trade updates one side of the book, so the opposite side
can be stale. Startup warns about this for maker YAMLs. These fills may be
optimistic: paper is useful for wiring and lifecycle checks, **not** to prove
maker fill rates, partial sizes, paired-quote parity or PnL. Use fresh maker
Replay (`cross`, compare `touch`) and inspect individual testnet fills before
relying on a fill-rate or transaction-cost claim.

For `evaluation.mode: interval` / `on_change` paper runs the Sandbox book is fed
by the **real quote stream only**: `trade_execution=False`, and the sandbox
execution client drops `TradeTick` events before they reach the simulated
venue. Trades still drive the strategy, but they cannot advance the L1
stale-guard clock and make real quotes be skipped as stale. A live intrabar
entry is submitted at the decision trade when the real quote book is not older
than that trade (and not more than 1 s ahead in exchange time), and otherwise
waits for the next fresh quote/trade event; it is never submitted from a stale
burst. Bar-close paper keeps its existing trade-fed venue configuration
unchanged. A live killed FOK may log `Cannot cancel an order with INITIALIZED`
while OrderAccepted is still queued; it ends canceled with no position, fee,
cooldown or daily count.

**API exposure requirement (paper and testnet):** if `BACKEND_HOST` is not a
loopback host, configure a non-empty `RTB_LIVE_API_TOKEN` before starting the
backend. The startup warning is advisory only; the token protects the mutating
live endpoints when supplied. Keep the backend on loopback when no token is
configured.

### Two-supervisor model

In split mode, Data and Lab run separately; live bots are independent of both.
For startup and operations see [`OPERATIONS_RUNBOOK.md`](OPERATIONS_RUNBOOK.md).
The following supervisors can run concurrently during unattended paper trading:

| Supervisor | Script | What it manages | Runs under |
|---|---|---|---|
| **Supervisor A** (infra) | `scripts/supervisor.py` | backend, frontend, depth-recorder — 24/7 infrastructure | system Python |
| **Trading supervisor** | `scripts/trading_supervisor.py` | Strategy nodes (one OS process per strategy) | system Python; spawns children under `.venv-nautilus` |

The trading supervisor is independent of both Data and Lab. A crash in a strategy node never affects Supervisor A, and vice versa.

### Running N strategies in paper (unattended)

**Single strategy (manual, one terminal):**
```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_live_nautilus.py --strategy <name> --session-id <id>
```

**Multiple strategies (unattended, via trading supervisor):**
```bash
# Inline --node flags (repeat for each strategy)
python scripts/trading_supervisor.py \
    --node strategy=momentum_long,session_id=ml_001 \
    --node strategy=squeeze_breakout,session_id=sb_001

# Or with a YAML config file
python scripts/trading_supervisor.py --config logs/paper_nodes.yaml
```

Config file format (`logs/paper_nodes.yaml`):
```yaml
nodes:
  - strategy: "momentum_long"
    session_id: "ml_001"
  - strategy: "squeeze_breakout"
    session_id: "sb_001"
    extra_args: ["--capital", "500"]
```

The supervisor runs under system Python (no `nautilus_trader` import). It spawns each node with
`.venv-nautilus`. Logs to `logs/trading_supervisor.log`.

### Per-session file layout

Each node with a `--session-id` writes its files to an isolated directory:

```
logs/sessions/<session-id>/
    state.json        # persisted capital + position (written on graceful shutdown)
    snapshot.json     # live state snapshot written every 500 ms (heartbeat, capital, position, trades)
    stop.request      # create this file to request a graceful stop for this node only
    gaveup.json       # written when the ceiling is hit (5 crashes / 30 min)
```

**Backward-compat:** a node started without `--session-id` uses the legacy singleton paths
(`logs/live_paper_state.json`, `logs/live_state_snapshot.json`, `logs/live_paper_stop.request`)
so the existing FastAPI single-session API keeps working.

Multi-session paper detail (heartbeats, state, trades) uses REST polling endpoints on each
node's snapshot; `/ws/nautilus/live` is the legacy singleton WebSocket and does not carry
per-session data.  For multi-node paper, use the per-session REST API or the supervisor
CLI (`scripts/trading_supervisor.py status`).

### Stopping nodes

| Goal | Action |
|---|---|
| Stop one node gracefully | `echo "" > logs/sessions/<id>/stop.request` (or `New-Item logs/sessions/<id>/stop.request` on PowerShell) |
| Stop the legacy singleton node | `POST /api/nautilus/live/stop` (FastAPI) or create `logs/live_paper_stop.request` |
| Stop all nodes immediately | Ctrl+C the trading supervisor process |

A node that detects `stop.request` performs a graceful shutdown (saves state, flushes recorder, disposes node) and does NOT restart. The supervisor marks it `STOPPED`.

### Crash detection and restart behavior

The trading supervisor monitors each node independently:

| Event | Detection | Action |
|---|---|---|
| Hard crash | `process.poll() is not None` + no stop-file | restart with exponential backoff (5s → 15s → 45s → 120s → cap 300s) |
| Hang | `snapshot.json heartbeat_ts` stale > 45 s (WS-independent) | kill process + restart with backoff |
| Intentional stop | `stop.request` file present | mark `STOPPED`, never restart |
| Ceiling hit | 5 crashes in 30-minute rolling window | mark node `HALTED`, write `gaveup.json`, other nodes continue |

If a live process dies with an open position, the native stop stays at Binance
(proved on testnet). The order is: stop the bot, look at the venue read-only,
and flatten if needed (see `docs/REAL_OPERATION_GUIDE.md`).

The heartbeat staleness threshold (45 s) measures process liveness, not WS connectivity. The
`_PublisherThread` writes `snapshot.json` every 500 ms regardless of WebSocket state, so a WS
reconnect (5–60 s) never triggers a false restart.

**When `gaveup.json` is present**, the node has exceeded its restart ceiling. The file contains
the strategy name, session ID, restart timestamps, and exit codes. Inspect it before re-enabling
the node. Other strategy nodes continue running unaffected.

### Multi-session live view (FastAPI + UI)

`GET /api/nautilus/live/sessions` — discover all running / halted sessions by scanning
`logs/sessions/*/snapshot.json` and the legacy singleton. Returns a lightweight list
(session_id, strategy, status, heartbeat_ts, capital, pnl_pct, position).

`GET /api/nautilus/live/sessions/{session_id}/state` — full snapshot for one session.
`session_id=_legacy` returns the singleton snapshot.

The frontend `SessionSelector` component lists all sessions; selecting one shows its live detail
panel. The single-session view is unchanged when no per-session nodes are running.

### Position reconciliation on restart (flat-restart policy)

On every startup (including auto-restarts after a crash), the strategy runs an explicit
reconciliation step before the first `_evaluate()` call:

1. Read crash-recovery state from `snapshot.json` (written every 500 ms — survives crashes).
   Fall back to `state.json` (graceful-shutdown only — stale-flat after a crash).
2. Query the Nautilus portfolio (always **flat** — Sandbox `SimulatedExchange` boots flat with fresh
   `starting_balances`; position state does not survive a process restart).
3. Apply policy:

| Persisted position | Portfolio | Policy | Result |
|---|---|---|---|
| None | Flat | fresh start | no-op |
| Non-None | Flat (mismatch) | **flat-restart** | `ABANDONED_ON_RESTART` ledger marker, capital preserved, all state flags cleared |
| None | Open (anomaly) | flat-restart (safe) | same as above |
| Non-None | Matches portfolio | resume | position tracking resumed (not reachable in production Sandbox) |

**Why flat-restart is the only safe policy:** the Sandbox cannot back a phantom position (it has
no persistence). A resumed position would produce inert reduce-only exit orders and silent PnL
divergence — the exact failure this step exists to prevent.

The `reconciliation` field in the next `snapshot.json` write records the outcome.
`ABANDONED_ON_RESTART` trades are excluded from promotion statistics.

**Capital continuity:** the persisted *realized* capital is preserved across restarts. Unrealized
PnL of an abandoned position is never credited.

### Exit-order rejection handling (A')

If a live exit order is rejected or denied (e.g., `demo-fapi.binance.com` rejects `reduce_only`
exits), the strategy re-asserts `close_all_positions` up to `_MAX_EXIT_REJECTION_RETRIES = 3`
times. After the ceiling: a `CRITICAL` log is emitted and the pending-exit flag is left set (the
position state remains honest — no silent clear). The strategy stops trading until an operator
intervenes.

**Operators should watch for `CRITICAL` log lines containing "exit rejection ceiling"** — they
indicate a position may be open with no active exit order. This mechanism is a no-op in backtest
(proven by determinism tests).

### Replay the capture (paper/replay parity gate)

The `LiveTradeRecorder` side-car captures live TradeTicks to:
```
data/live_capture/<SESSION>/btcusdt/aggTrades/YYYY-MM-DD.parquet
```

```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --data-dir data/live_capture/<SESSION> \
    --from <YYYY-MM-DD> --to <YYYY-MM-DD> \
    --strategy <same_strategy_name>
```

> **Seeded-indicator caveat:** The capture directory contains only the captured
> aggTrades. Actors that require historical seed data (VWAP, CVD, BarStats,
> VolumeProfile, OI) start zero-seeded if no klines/OI data is present, producing
> structurally different decisions — a false divergence or false parity that hides
> real bugs. For strategies that depend on seeded indicators, ensure the session
> date's klines and OI history are also available under `--data-dir`.

**Parity gate (STRUCTURAL, bar granularity):**

| Property | Rule |
|----------|------|
| `trade_count` | EXACT match |
| Direction sequence (LONG/SHORT) | EXACT match per trade |
| `exit_reason` per trade | EXACT match per trade |
| Matched signal bar-window | ±1 bar tolerance (boundary jitter only) |
| PnL / tick-level timestamps | NOT compared (WS jitter is non-deterministic) |

A ≥2-bar shift, a flipped direction, or a different `exit_reason` is a real
divergence and must be investigated before promotion.

**CI gate:** `backend_nautilus/tests/test_paper_parity.py` covers the comparison
logic on a synthetic 200-tick fixture. The operator run above is the only path
that proves a real live session and its replay agree.

**Blocker:** Paper signals or orders that do not reproduce on replay at bar
granularity. The ±1 bar tolerance MUST NOT be widened to hide `trade_count`,
direction, or `exit_reason` divergence.

**Reference:** `docs/NAUTILUS_BACKTESTER_USAGE.md` — "Replay-Parity Verification".
Spec: `openspec/specs/paper-replay-parity/spec.md`.

---

## Step 4 — Testnet (Binance Testnet, Real Orders, Demo Capital)

**Purpose:** Route strategy orders to Binance USD-M Futures TESTNET via the
`BinanceLiveExecClientFactory`. Same strategy code as all prior steps.

**Automated gate (primary / promotion-blocking, R03, post-jd-fix):** The CI
nautilus-testnet-smoke-gate (run_fidelity_gates.py --include-testnet-smoke or
direct `pytest -m nautilus_testnet_smoke`) invokes the *production*
`--testnet-exec` path under *forced* `TESTNET_EXEC_DRY_RUN=true` + tiny caps.
It proves: `assert_testnet_safe` passed, `ExecutionGate` was injected with the
env values (enabled/dry_run/caps), R02 safety, and (via harness-supplied
synthetic strings) emission of the R01 checklist observables.

**It does NOT exercise real order submission, Nautilus position lifecycle
callbacks (`on_position_*` from actual fills), or `realized_pnl` from a real
close.** Those require a manual/ad-hoc operator run with
`TESTNET_EXEC_DRY_RUN=false` + live testnet market data that produces a signal
(and valid keys that survive connect).

The old phrasing "Real order lifecycle (submit → fill → close), fake money"
applies only to manual verification. The automated blocking gate is the
synthetic dry_run reachability + emission check.

**Prerequisites:**
1. Provision Binance Futures testnet keys at `demo-fapi.binance.com`.
2. Configure the variables `BINANCE_FUTURES_TESTNET_API_KEY`,
   `BINANCE_FUTURES_TESTNET_API_SECRET`, `TESTNET_EXEC_ENABLED` and
   `TESTNET_EXEC_DRY_RUN` in the process environment (never commit values, and
   never use mainnet keys for these variables). Follow
   `docs/REAL_OPERATION_GUIDE.md` for the operator sequence (dry run first).
3. A passing, non-expired Step 2b latency-stress receipt for this strategy
   under `results/latency_stress/` (R4 hardening — M-latency-0). This is now
   an **ENFORCED prerequisite**, not paper-only: `run_live_nautilus.py`'s
   `_check_latency_receipt` gate runs for `--testnet-exec` exactly as it does
   for the paper lane, and REFUSES to start (fail-closed, `sys.exit(2)`) with
   no passing receipt on record. The receipt is content-bound to the strategy
   YAML's exact bytes (`meta.strategy_yaml_sha256`) — a receipt earned before
   a post-sweep YAML edit is rejected, forcing a fresh Step 2b run. Diagnostic
   sessions may bypass with `--allow-latency-unvalidated` (loudly logged,
   never used for a promotion-grade testnet run). See Step 2b above for the
   `LATENCY_RECEIPT_REQUIRE_GENERATED_AT` strict flag.
4. A fresh, content-bound Fase C robustness receipt (`promotion_gate=ROBUST`,
   or `CAUTION` only with `ROBUSTNESS_GATE_ACCEPT_CAUTION`) from
   `scripts/run_scenarios_nautilus.py --yes`; `--testnet-exec` enforces the
   same Gate 6C as paper. Diagnostic sessions may bypass with
   `--allow-robustness-unvalidated`.
5. `--testnet-exec` requires a dedicated `--session-id`, and an armed startup
   refuses a venue that is not flat (see the flatten tool in the operator
   guide). Supervised testnet accepts `interval`/`on_change` and
   `limit_fok`/`limit_ioc` with native brackets (automatic for intrabar;
   refused without them); the supervised testnet sessions passed on
   2026-12-25. Unattended use is not recommended until T17 of
   `odd/tasks/event-trading-live.md` is verified. Mainnet shares the same protection and accepts them only with `MAINNET_NATIVE_PROTECTION_ENABLED=true` (false by default, fail-closed; the same five gates remain; depth stays refused; HTTP and supervisor never set it nor arm mainnet).

**Run:**
```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_live_nautilus.py --strategy <name> --testnet-exec --session-id <unique-id>
```
`--testnet-exec` auto-implies `--testnet`. Without the flag, the paper
(Sandbox) path is byte-for-byte unchanged by that flag.

**Maker on testnet:** Binance USD-M maps the strategy's post-only GTC LIMIT
entry to `GTX`. In Default B, `execution.tp_order: limit_post_only` places
reduce-only post-only TP orders sized to confirmed exposure, with at most one
plain reduce-only LIMIT retry on a post-only rejection. SL, trailing and the
other exits remain bar-close. `--native-brackets` opts paper/testnet into
native SL/TP; on Binance a maker `STOP_MARKET` size change requires cancel
acknowledgment before replacement. The bar-close SL backstop uses only
post-fill prices in the LIMIT entry bar. A resize is not atomic, and the old
stop does not fully cover the increased size intrabar. These cases require
per-order testnet verification. Maker execution refuses
`TESTNET_USE_REDUCE_ONLY=false`.

An order can fill before its timeout cancellation arrives. If a GTX submission
returns an unknown status, the session keeps the entry slot, looks up the
original client order ID and cancels any confirmed resting remainder. An
explicit venue submission refusal is terminal, even after an unknown-status
alert. A lookup can clear an entry that was never accepted locally only if
Binance returns `-2013` for that ID after submission has finished and the
receive window plus one second has elapsed. Other lookup errors, missing
reports, and rejected cancels do not clear it. A flat position with only
protective orders outstanding stays pending after flatten; the watcher does
not retry those cancels. Check the exchange if the order cannot be reconciled
or the process stops unexpectedly. A final live snapshot
can contain `OPEN` ledger rows and `maker_cycle_undrained: true`; neither is
proof that the venue is flat.

Every armed testnet or mainnet startup, including MARKET-only strategies,
refuses open orders (including conditional orders), open positions, or an
unreadable venue state for the symbol, even with a flat local snapshot. This
is not an account lock: don't share that venue account and symbol with another
trading process or manual orders during the session.

**Manual operator reference (ad-hoc / debug / real-lifecycle verification only)** —
the authoritative *promotion* gate is the automated test (R03 +
backend_nautilus/tests/test_testnet_smoke.py + nautilus-testnet-smoke-gate in CI).
The automated gate exercises the prod `--testnet-exec` path under dry_run + synthetic
harness observables; it does not perform real submission or observe real
Nautilus/ExecutionGate lifecycle.

Run the automated smoke via CI or:
  C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_testnet_smoke.py -q -m nautilus_testnet_smoke
(under .venv-nautilus or GHA python with nautilus; skips green when absent).

| # | Check (manual/ad-hoc real-lifecycle reference only; automated gate is synthetic dry_run reachability + emission) |
|---|-------|
| 1 | Console shows `ExecutionGate injected: enabled=True dry_run=False` |
| 2 | After a signal fires, `[native] LONG/SHORT entry submitted` appears in logs |
| 3 | `on_position_opened` event is logged |
| 4 | Strategy exits (or Ctrl+C — exit gate allows flatten after kill-switch trip) |
| 5 | `on_position_closed realized_pnl=...` is logged (non-null) |
| 6 | `strategy.native_orphan_fills` is empty |

**Gate:** The automated smoke (gate injection + R02 safety + synthetic R01 emission under dry_run) passes (or skips cleanly). The table above is manual reference for real-lifecycle ad-hoc runs only. Real submission remains manual/ad-hoc.

**ExecutionGate defaults (safety layer — modify deliberately):**

| Guard | Default | Meaning |
|-------|---------|---------|
| `enabled` | `False` | Master off-switch — no orders sent until set to `true` |
| `dry_run` | `True` | Logs intent only; no submission even if enabled |
| `max_position_usdt` | 500 USDT | Maximum notional per order |
| `max_daily_loss_usdt` | 50 USDT | Session loss cap; kill-switch latches when breached |
| `allowed_symbols` | `BTCUSDT-PERP.BINANCE` | Symbol whitelist |
| `max_leverage` | 20× (`TESTNET_MAX_LEVERAGE`) | Leverage guard |

Kill-switch behavior: the daily loss limit is shared by the whole UTC day and
account lane through the persistent loss ledger: realized results with fees
plus the open loss, not the venue balance. A restart or a new session id does
not reset the day's budget. On breach `enabled` flips to `False` and new entries
are blocked; `allow_exit` stays `True` so a losing position can be flattened.
The limit blocks entries; it does not close an open position by itself.

**Hard safety guarantees:**
- `assert_testnet_safe()` is called before `TradingNode` build. If the resolved
  environment is not TESTNET, the process exits with code 2 before any node is built.
- API keys never appear in any log line or traceback.
- `LiveRiskEngineConfig` backstop: `max_order_submit_rate=5/00:00:01`,
  `max_notional_per_order BTCUSDT-PERP.BINANCE: 500 USDT`. `bypass` is never `True`.

**Known caveats:**
- `demo-fapi.binance.com` may reject `reduce_only` exits. Set
  `TESTNET_USE_REDUCE_ONLY=false` in `.env` if exits are rejected.
- Restart with a persisted or ambiguous position is fail-closed: the runner
  refuses to arm rather than resuming mid-trade; verify/flatten with
  `scripts/flatten_venue.py` (see `docs/REAL_OPERATION_GUIDE.md`).

**Blocker:** Smoke checklist incomplete. Any log showing mainnet environment
detection causes a hard exit and must be resolved before proceeding.

**Reference:** `docs/NAUTILUS_BACKTESTER_USAGE.md` — "Testnet Execution (WU 4.5 / SDD-4)".
Spec: `openspec/specs/testnet-execution-safety/spec.md`.

---

## Step 5 — Real (Mainnet Capital)

**Guía del operador:** [`docs/REAL_OPERATION_GUIDE.md`](REAL_OPERATION_GUIDE.md)
(español, pasos exactos, alertas, rechazos y remedial). Este documento es la
referencia del ladder; no dupliques la guía.

**Status: BUILT, hard-gated OFF.** (`openspec/changes/archive/2026-07-07-paso8-real-execution-cockpit/`)

Building this lane did **not** unblock real capital by itself. Sustained-testnet
evidence AND an explicit, multi-step operator enable are still required before any
mainnet order can be submitted. What changed: the mainnet execution path (CLI flag,
gate chain, evidence artifact, reconciliation, read-only cockpit) now exists in code,
but every default keeps it inert.

| Criterion | Status |
|-----------|--------|
| Sustained testnet performance over meaningful sample | Operator must establish (evidence artifact, see below) |
| Drawdown / risk-limit config reviewed and signed off | Operator must establish (`MAINNET_MAX_*` env vars) |
| Restart reconciliation | ✅ Fail-closed — refuses to arm on any persisted or ambiguous position (does not resume mid-trade); verify/flatten with `scripts/flatten_venue.py` |
| Mainnet execution client wired and smoke-tested (CI, no network) | ✅ Implemented — `backend_nautilus/tests/test_mainnet_execution_gate.py`, `test_reconcile_real_state.py` |
| Explicit operator enable (separate from testnet enable) | ✅ Implemented — `MAINNET_EXEC_ENABLED`/`MAINNET_EXEC_DRY_RUN`, strictly separate from `TESTNET_*` |

### Arming mechanism (fuente única: `docs/NAUTILUS_STATUS.md` §4.3)

> El detalle completo de los **5 gates fail-closed** (3 dentro de `assert_mainnet_safe`,
> 2 en el call site de `run_live_nautilus.py`), las **env vars `MAINNET_*`** (defaults,
> separación estricta MAINNET_*/TESTNET_*), los **CLI flags** (`--real`/`--mainnet-exec`,
> `--confirm-mainnet`, `--session-id` requerido), el requisito **CLI-only** (HTTP nunca puede
> armar mainnet) y la **reconciliación fail-closed** vive en `docs/NAUTILUS_STATUS.md` §4.3
> (fuente única). No duplicar acá para evitar drift.

Lo que importa para el **ladder de promoción** en este paso: mainnet solo se alcanza vía CLI
local con env vars del operador (ningún endpoint HTTP arma mainnet), y armar el carril requiere,
además de todos los defaults invertidos, evidencia sostenida de testnet más un enable manual
multi-paso. Ver el runbook secuencial abajo.

**Intrabar event strategies — available in backtest, paper and supervised real
testnet; mainnet closed:** `evaluation.mode: interval` and `on_change`
(including `limit_fok`/`limit_ioc`) run in Replay Nautilus, in paper and in
supervised testnet with the same strategy code; paper (and simulated
`--testnet`, which uses testnet market data with Sandbox/SimulatedExchange
fills; API `mode=testnet` appends only `--testnet`) always enables native
bracket exits for those modes and the runner logs it. Real order submission on
testnet (`--testnet-exec`, every argparse abbreviation and supervisor path)
accepts `interval`/`on_change` and `limit_fok`/`limit_ioc` only with native
brackets (automatic for intrabar; without them it rejects with exit 2 before
any network or node work). The supervised testnet sessions passed on
2026-12-25; unattended use is not recommended until T17 of
`odd/tasks/event-trading-live.md` is verified. `bar_close` on `--testnet-exec`
is unchanged.
Protection faults are visible in the snapshot/API (bounded `owner.faults`,
per-session count and last fault under
`protection_faults`/`protection_fault_count`/`protection_fault_last`, one
CRITICAL per position). They subscribe to the real quote stream;
stops/targets never fill from a price preceding entry and FOK/IOC never wait for
a paired quote. Intrabar paper feeds the Sandbox book from the real quote stream
only (trades still drive the strategy but do not advance the simulated book
clock); the strategy submits at the decision trade when that book is not older
than the decision, never from a stale burst. After a TP1 partial the live stop
is resized to the confirmed remainder for all intrabar entry types. Mainnet
(`--real`/`--mainnet-exec`) shares the same protection builder as testnet and
accepts `interval`/`on_change`, `limit_fok`/`limit_ioc` and `--native-brackets`
only when `MAINNET_NATIVE_PROTECTION_ENABLED=true` (false by default,
fail-closed); with it false every refusal stays as before (exit 2 before
network/node work), and with it true the same five gates still apply. Depth
actors remain SCREENING-only and are rejected outside paper as documented in
the operator guide. Testnet restart with a persisted
open position still refuses to arm (fail-closed reconciliation); paper Sandbox
boots flat. Session snapshots/API listings include `evaluation_mode`,
`evaluation_interval_seconds`, `entry_order`, `entries_killed`, and per-entry
records/logs include decision/submit/fill times and prices for Replay
comparison. `bar_close` live behavior/subscriptions are unchanged.

**Maker on mainnet:** `execution.entry_order: limit` uses Binance `GTX`
through the same five gates. Nothing in the YAML enables real orders;
`MAINNET_EXEC_DRY_RUN` still defaults to true. Default B remains in force:
`--native-brackets` and `execution.tp_order: limit_post_only` exit with code 2
before connecting; the latter is not yet validated on testnet. Mainnet maker
requires reduce-only exits. Before building an armed maker node, the runner
also checks venue orders and positions directly: a resting GTX order can
survive a process crash even when the last saved position was flat. Maker
support is implemented, but no empirical testnet or mainnet maker validation
was performed for this change. Paper diagnostics and mocked adapter behavior
do not replace order-by-order venue evidence or any of the five gates.

### Operator runbook (once genuinely ready)

### Candidate evidence is not a mainnet arming authorization

Campaign `PAPER_PASSED` and `TESTNET_PASSED` evidence is candidate-bound: it
records the minted YAML hash, campaign/candidate IDs, and exact artifact hashes.
The legacy `logs/mainnet_evidence.json` remains an aggregate operational input;
it cannot substitute for candidate evidence, and candidate evidence cannot
substitute for the mainnet gate chain. Reporting refuses (`ReportIntegrityError`)
when a referenced artifact changes, an approval link does not resolve to its exact
passing evidence row, or persisted policy/evidence cannot be re-derived. An
`APPROVED_FOR_REAL` report is evidence-only: it never arms mainnet, changes env,
starts a process, or submits an order.

Follow the sequential operator steps in
[`docs/REAL_OPERATION_GUIDE.md`](REAL_OPERATION_GUIDE.md). The short version:

1. Run real testnet sessions (`--testnet-exec --session-id <id>`) and derive the
   evidence artifact from their snapshots — **never hand-write it**:
   `python scripts/derive_mainnet_evidence.py --sessions-dir logs/sessions --out logs/mainnet_evidence.json`.
   Only finished (`status=offline`) testnet sessions whose snapshot proves
   `mode=testnet`, `gate_status.enabled=true`, `gate_status.dry_run=false`,
   `execution_venue=binance_testnet`, a non-empty `session_id` and at least one
   `CLOSED` trade with venue `entry_order_id`/`exit_order_id` count; plain
   `--testnet` simulated fills and old snapshots never count. The artifact has
   fields `session_id`, `net_pnl_usdt`, `ended_at`, `mode`, `execution_venue`
   and `venue_order_ids`. `MAINNET_MIN_TESTNET_SESSIONS` sets the required count
   (default 20; non-positive fails closed) and `MAINNET_EVIDENCE_MAX_AGE_DAYS`
   bounds recency (default 30 days).
2. Put `MAINNET_EXEC_ENABLED`, `MAINNET_MAX_POSITION_USDT`,
   `MAINNET_MAX_DAILY_LOSS_USDT`, `MAINNET_MAX_LEVERAGE`, `MAINNET_CONFIRM_TOKEN`,
   `BINANCE_API_KEY` and `BINANCE_API_SECRET` in the process environment (never
   in a committed file), and earn fresh content-bound latency and robustness
   receipts for the exact YAML; mainnet refuses the `--allow-*-unvalidated`
   escape hatches.
3. Keep `MAINNET_EXEC_DRY_RUN` at its default for the first run (dry run, zero
   orders); switch it to its real-execution value only once ready to submit.
4. Run `.venv-nautilus/Scripts/python.exe scripts/run_live_nautilus.py --strategy <name> --real --confirm-mainnet <token> --session-id <unique-id> --leverage <n>`
   (`--mainnet-exec` is the same flag). `--session-id` is REQUIRED and
   `--leverage` must not exceed `MAINNET_MAX_LEVERAGE` (default 3). Check the
   venue is flat first with `scripts/flatten_venue.py` (add `--mainnet` to read
   the real venue).
5. **Restart reconciliation is FAIL-CLOSED, not resume.** On a mainnet restart
   the runner refuses to arm on any persisted position, anomaly, unverifiable
   recovery state, same-UTC-day kill-switch trip, or vanished position whose
   realized result is unknown (until `--declare-daily-result <USDT>` records it
   in the UTC-day ledger). Verify/flatten the venue with
   `scripts/flatten_venue.py --mainnet` and fix the state before retrying. A
   fresh session id does not reset the shared UTC-day/account daily-loss ledger.
   Full mechanism → `docs/NAUTILUS_STATUS.md` §4.3 and
   `docs/REAL_OPERATION_GUIDE.md`.

**Fidelity note:** this lane is a no-op in backtest — never imported/instantiated
during `BacktestEngine` runs, same category as the testnet exit-rejection
mechanism. Determinism (`pytest backend/tests/test_backtest_determinism.py`) is
unaffected.

**Still NOT validated:** the lane existing does not mean real capital is
ready. Sustained-testnet evidence and deliberate operator arming (steps 1-3
above) remain mandatory gates outside of what code alone can enforce.

### Known limitations — read before you arm real capital

> Consultar la tabla **Implementado vs. pendiente antes de armar capital real** en
> `docs/NAUTILUS_STATUS.md` §4.3 (fuente única). Ya existen lectura de saldo del venue con
> fallback explícito, guards de API y generación/validación de evidencia testnet.
> Eso **no** valida la operación real: el kill-switch conserva el marco del ledger interno,
> la reanudación mid-trade sigue restringida y la evidencia/configuración operativas deben
> verificarse. No reabrir esas implementaciones como ausentes ni interpretar su existencia
> como permiso de arming. Mantener los detalles en la fuente única para evitar divergencias.

**Reference:** `docs/NAUTILUS_STATUS.md` §4.3. Spec:
`openspec/changes/archive/2026-07-07-paso8-real-execution-cockpit/specs/mainnet-execution-safety/spec.md`.

---

## Native Bracket Exits — Default-Flip Criterion

`--native-bracket-exits` (Option A) replaces the `bar_close_heuristic` exit model
with native reduce-only SL/TP1/TP2 orders that fill **intrabar in true tick
order**. This flip has ALREADY HAPPENED for **BACKTEST**: since ADR-0009 (PR
#138), `native_bracket_exits` is the **default `True`** — the code computes
`native_bracket_exits = not args.legacy_bar_exits`, so `--legacy-bar-exits` is now
the opt-**out** (reverts to the old `bar_close_heuristic`), not the other way
around. See `docs/NAUTILUS_STATUS.md` §"Exits intrabar nativos" and
`docs/NAUTILUS_BACKTESTER_USAGE.md`.

**GROUP F/G1 (judgment-day, kept as historical criteria — already satisfied for
the BACKTEST flip):** the flip was a fidelity claim — that intrabar tick-order
resolution matches how real fills behave — validated against the criteria below
before being made the backtest default:

| # | Criterion | Evidence |
|---|-----------|----------|
| 1 | Backtest-internal gates green | Determinism ×3 bit-identical in bracket mode; `run_fidelity_gates.py` passes; Cribado `code_hash` unchanged |
| 2 | **Structural parity** paper↔replay in bracket mode | Capture a paper/testnet session with `native_bracket_exits` enabled live; replay its aggTrades with `--native-bracket-exits`; `trade_count`, direction, and `exit_reason` match exactly, matched bar within ±1 (Step 3 gate, run in bracket mode) |
| 3 | **Exit-resolution parity** (the bracket-specific claim) | For every trade whose exit was an intrabar SL/TP touch, the `exit_reason` chosen by replay equals the one the **real** fill chose — i.e., when SL and TP are both reachable in the same bar, replay picks the same leg the venue filled |
| 4 | **Fill-price fidelity vs TESTNET** | On testnet (real matching engine, not the paper Sandbox), replay intrabar SL/TP fill prices are within tolerance of the real testnet fills over a meaningful sample. Paper (Sandbox) proves structure; **testnet proves price** |
| 5 | Sample size | ≥ N intrabar SL/TP exits across ≥ M sessions |

**IMPORTANT — LIVE default is NOT flipped:** the flip above covers **BACKTEST
default only**. `YAMLSignalStrategy` initializes `_native_bracket_exits=False`
in live mode, regardless of `BacktestConfig.native_bracket_exits`; `--native-brackets`
is the paper/testnet opt-in for bar-close strategies. Exception: intrabar
`evaluation.mode: interval`/`on_change` strategies always use native brackets in
paper/testnet (automatic, logged) because there is no bar-close exit alternative
inside the bar; mainnet accepts those modes only with `MAINNET_NATIVE_PROTECTION_ENABLED=true` (the same five gates remain). Default B remains the bar-close
model for SL and other exits; maker paper/testnet may opt into a resting
post-only TP without changing the SL model. See `docs/NAUTILUS_STATUS.md` for
the default-flip criteria.
Historical backtest baselines shifted when the backtest flip landed; any
finalist promoted BEFORE the flip must be re-baselined under the new exit model
before its PnL is trusted again. Any strategy validated under bracket mode
records `exit_model` in its results.

**Latency interaction:** unlike `bar_close_heuristic`, bracket exits ARE
latency-sensitive — an 80 ms delay can miss a fleeting intrabar SL/TP touch. Re-run
the Step 2b latency sweep with `--native-bracket-exits` on any finalist promoted
under bracket mode; that is the exit-path stress the bar-close model cannot exercise.

**Reference:** `openspec/changes/archive/2026-07-07-native-intrabar-bracket-exits/` (tasks 6.1/6.3,
verify-report), `docs/NAUTILUS_BACKTESTER_USAGE.md` — "Latency Stress Sweep" and the
`--native-bracket-exits` row.

> **Promotion checklist item — do not skip:** before promoting a finalist,
> read `metrics["exit_model"]` from its `metrics.json` (`"native_bracket"` vs
> `"bar_close_heuristic"`). A `native_bracket` backtest PnL is NOT live-faithful
> by itself — it is validated only up to criteria 1-3 above (paper structural
> parity); criterion 4 (testnet fill-price fidelity) is what would make it
> live-faithful, and per Default B that gate is still open. Do not treat a
> `native_bracket` PnL as equivalent to what the default live bar-close
> path will actually produce.

---

## Anti-Patterns (Never Do These)

| Anti-pattern | Why it breaks the guarantee |
|---|---|
| Promoting a `SCREENING` / cache result to paper or live | `SCREENING` means "interesting candidate," not "has edge." Cache optimizes for speed, not for fidelity. |
| Skipping the paper parity gate | Structural divergence between paper and replay means the backtest edge is not reproducible live. |
| Widening the ±1 bar tolerance to hide divergence | Tolerance covers bar-boundary jitter only. Widening it hides real bugs. |
| Enabling testnet exec without confirming dry-run=false first | Silent no-op looks like a working run; smoke checklist item 1 catches this. |
| Setting `TESTNET_EXEC_ENABLED=true` before reviewing ExecutionGate limits | Default limits are conservative but may not match the strategy's actual risk profile. |
| Using mainnet API keys for testnet variables | `assert_testnet_safe()` will hard-exit, but using mainnet credentials anywhere near this code path is unacceptable. |
| Treating backtest PnL as realized profit | Backtest edge + paper parity is evidence, not money. Edge must survive testnet fills. |
| Promoting a finalist to paper without a latency stress sweep | Zero-latency fills are optimistic; an edge that only survives at latency 0 dies on real fills (Step 2b). |

---

## Quick Reference — Result Classes

| Class | Promotable? | When it appears |
|-------|-------------|-----------------|
| `VALIDATED` | Yes — to Step 3 | Fresh replay, no cache, fidelity gates pass |
| `SCREENING` | No — re-run as fresh replay first | Any cache path (`nautilus_native` or `legacy`) |
| `EXPERIMENTAL` | No — confirm gate status first | `nautilus_trade_fill` with gates untested |
| `BLOCKED` | No — investigate gate failure | Gate `failed` or unsupported mode |

---

## Related Docs

| Doc | What it covers |
|-----|----------------|
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | CLI reference, cache modes, screening benchmark playbook, parity verification, testnet section |
| `docs/NAUTILUS_STATUS.md` | Status matrix, two-lane architecture, phase roadmap, fidelity gates, migration-complete criteria |
| `openspec/specs/paper-replay-parity/spec.md` | Structural parity gate requirements and scenarios |
| `openspec/specs/testnet-execution-safety/spec.md` | ExecutionGate, kill-switch, and safety guarantees spec |
| `openspec/specs/execution/spec.md` | Native Nautilus execution requirements |
| `openspec/specs/fidelity/spec.md` | Determinism and wall-clock gate requirements |
| `CLAUDE.md` — Fidelity section | The inviolable fidelity rule and its anti-patterns |


## Paper live depth (T5/S7) is not promotion evidence

For paper `interval`/`on_change` strategies, `--allow-screening-depth-live`
extends to all twelve Module 3.2 depth actors, fed from the session public book
(raw 100 ms + recorder-identical 1 s `$100` bucketed snapshots with mark price).
The flag is an operator acknowledgment only: depth remains SCREENING-only and
non-promotable, testnet/mainnet reject the eleven non-Layering actors even with
the flag (existing Layering behavior outside paper unchanged), and gaps,
reseed, disconnect/stale/REST failure and lag hold/clear keys and block entries
until a valid book (`depth_feed` in snapshot/API). Paper results driven by
depth still require a fresh Replay Nautilus and the normal promotion ladder;
this feed does not provide VALIDATED evidence, live/replay parity proof or
mainnet readiness.
