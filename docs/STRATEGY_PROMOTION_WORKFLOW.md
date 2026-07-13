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

**Purpose:** Prove the strategy has edge on real historical aggTrades data via
the canonical Nautilus execution path.

**Gate:** `result_class=VALIDATED` in `metrics.json`. This means:
- No cache flags used (`cache_source=none`).
- Fidelity gates pass: determinism ×3, no wall-clock leak detected.
- `gate_status=passed` in `metrics.json`.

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
clean baseline. This is a **documented pre-paper check, NOT server-enforced**
(no change to `generator_routes.py` — `_classify_result`,
`save_strategy_to_production`, `record_fresh_promotion` are untouched by
this gate). It is a manual promotion instrument, same category as Step 2b.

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

### Two-supervisor model

Two independent supervisors run concurrently during unattended paper trading:

| Supervisor | Script | What it manages | Runs under |
|---|---|---|---|
| **Supervisor A** (infra) | `scripts/supervisor.py` | backend, frontend, depth-recorder — 24/7 infrastructure | system Python |
| **Trading supervisor** | `scripts/trading_supervisor.py` | Strategy nodes (one OS process per strategy) | system Python; spawns children under `.venv-nautilus` |

They are completely independent. A crash in a strategy node never affects Supervisor A, and vice versa.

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
2. Set in `.env`:
   ```
   BINANCE_FUTURES_TESTNET_API_KEY=<key>
   BINANCE_FUTURES_TESTNET_API_SECRET=<secret>
   TESTNET_EXEC_ENABLED=true
   TESTNET_EXEC_DRY_RUN=false
   ```
   > NEVER use mainnet keys for these variables.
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

**Run:**
```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_live_nautilus.py --strategy <name> --testnet-exec
```
`--testnet-exec` auto-implies `--testnet`. Without the flag, the paper
(Sandbox) path is byte-for-byte unchanged.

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
| `max_leverage` | 5× | Leverage guard |

Kill-switch behavior: when `session_start_equity - current_equity ≥ max_daily_loss_usdt`,
`enabled` flips to `False` and latches for the session. `allow_exit` returns `True`
after a trip to allow flattening a losing position.

**Hard safety guarantees:**
- `assert_testnet_safe()` is called before `TradingNode` build. If the resolved
  environment is not TESTNET, the process exits with code 2 before any node is built.
- API keys never appear in any log line or traceback.
- `LiveRiskEngineConfig` backstop: `max_order_submit_rate=5/00:00:01`,
  `max_notional_per_order BTCUSDT-PERP.BINANCE: 500 USDT`. `bypass` is never `True`.

**Known caveats:**
- `demo-fapi.binance.com` may reject `reduce_only` exits. Set
  `TESTNET_USE_REDUCE_ONLY=false` in `.env` if exits are rejected.
- Mid-trade restart / position reconciliation after crash is out of scope (WU 4.5).

**Blocker:** Smoke checklist incomplete. Any log showing mainnet environment
detection causes a hard exit and must be resolved before proceeding.

**Reference:** `docs/NAUTILUS_BACKTESTER_USAGE.md` — "Testnet Execution (WU 4.5 / SDD-4)".
Spec: `openspec/specs/testnet-execution-safety/spec.md`.

---

## Step 5 — Real (Mainnet Capital)

**Status: BUILT, hard-gated OFF.** (`openspec/changes/paso8-real-execution-cockpit/`)

Building this lane did **not** unblock real capital by itself. Sustained-testnet
evidence AND an explicit, multi-step operator enable are still required before any
mainnet order can be submitted. What changed: the mainnet execution path (CLI flag,
gate chain, evidence artifact, reconciliation, read-only cockpit) now exists in code,
but every default keeps it inert.

| Criterion | Status |
|-----------|--------|
| Sustained testnet performance over meaningful sample | Operator must establish (evidence artifact, see below) |
| Drawdown / risk-limit config reviewed and signed off | Operator must establish (`MAINNET_MAX_*` env vars) |
| Mid-trade restart / position reconciliation logic | ✅ Implemented — `_reconcile_real_state` (sibling of `_reconcile_paper_state`) |
| Mainnet execution client wired and smoke-tested (CI, no network) | ✅ Implemented — `backend_nautilus/tests/test_mainnet_execution_gate.py`, `test_reconcile_real_state.py` |
| Explicit operator enable (separate from testnet enable) | ✅ Implemented — `MAINNET_EXEC_ENABLED`/`MAINNET_EXEC_DRY_RUN`, strictly separate from `TESTNET_*` |

### Arming path (CLI-only — HTTP can never arm mainnet)

Mainnet execution is reached exclusively via a local CLI invocation of
`scripts/run_live_nautilus.py` combined with operator-set environment variables.
No FastAPI endpoint accepts a parameter that arms mainnet mode: `POST
/api/nautilus/live/start` only accepts `mode: "paper"` (default, no flag appended)
or `mode: "testnet"` (`--testnet-exec` appended); any other `mode` value
(`"real"`, `"mainnet"`, etc.) is refused with HTTP 400/422 before any subprocess
is spawned.

**CLI flags** (`scripts/run_live_nautilus.py`):
- `--real` / `--mainnet-exec` — aliases, both set `dest=mainnet_exec`. Mutually
  exclusive with `--testnet-exec` (`parser.error` if both are set).
- `--confirm-mainnet <token>` — must match `MAINNET_CONFIRM_TOKEN` env var, or the
  process hard-exits with code 2 before building any `TradingNode`.
- `--session-id <id>` — **REQUIRED** for the mainnet lane. Without it the runner
  refuses to start: `_resolve_session_paths` falls back to the legacy singleton
  files (shared with the default paper session) when `--session-id` is absent,
  and mainnet state/snapshot/kill-switch files must never collide with paper's.
  Paper/testnet may still omit it (backward-compat).

**Env vars** (`backend_nautilus/live/config.py` + `run_live_nautilus.py`):
- `MAINNET_EXEC_ENABLED` (default `false`) — master off-switch.
- `MAINNET_EXEC_DRY_RUN` (default `true`) — logs intent only; `false` is required
  for actual submission.
- `MAINNET_MAX_POSITION_USDT` (default `100`, vs testnet's `500`).
- `MAINNET_MAX_DAILY_LOSS_USDT` (default `25`, vs testnet's `50`).
- `MAINNET_MAX_LEVERAGE` (default `3`, vs testnet's `20`).
- `MAINNET_USE_REDUCE_ONLY` (default `true`).
- `MAINNET_EVIDENCE_PATH` (default `logs/mainnet_evidence.json`).
- `MAINNET_MIN_TESTNET_SESSIONS` (default `20` — operator-set; the gate never
  pins this number in code, it only reads whatever the operator configures).
- `MAINNET_CONFIRM_TOKEN` — no default; operator must set it explicitly.
- Real keys: `BINANCE_API_KEY` / `BINANCE_API_SECRET` (read only in the mainnet
  branch, never falling back to `BINANCE_FUTURES_TESTNET_*`). A startup
  mis-provisioning guard aborts if any `BINANCE_FUTURES_TESTNET_*` value equals
  the resolved mainnet key/secret.

### Canonical 5-gate fail-closed chain (3 inside `assert_mainnet_safe`, 2 at the call site)

This is the canonical framing for this project — other docs/code comments saying
"4 gates", or describing the confirm-token check as living inside
`assert_mainnet_safe`, are describing an earlier/inconsistent wording; the
`execution_gate.py` module docstring is the code-level source of truth.

**Gates 1-3 — pure config checks INSIDE `assert_mainnet_safe(environment,
evidence_path, min_sessions)`** (`backend_nautilus/live/execution_gate.py`), called
immediately before `TradingNode` build in the mainnet branch:

1. `environment` resolves to `LIVE`/mainnet (not `TESTNET`, not `None`) — else `sys.exit(2)`.
2. `MAINNET_EXEC_ENABLED == "true"` — else `sys.exit(2)`.
3. `validate_mainnet_evidence(evidence_path, min_sessions)` returns `True` — reads the
   JSON evidence artifact at `MAINNET_EVIDENCE_PATH` (schema:
   `{"sessions": [{"net_pnl_usdt": float, "ended_at": str, "mode": "testnet"}, ...]}`).
   Only sessions with `"mode": "testnet"` are counted (a `"mainnet"`/`"backtest"`/missing
   `mode` entry is rejected outright — this gate accepts sustained TESTNET track record
   only). Requires `net_positive_count >= max(MAINNET_MIN_TESTNET_SESSIONS, 1)`.
   `MAINNET_MIN_TESTNET_SESSIONS <= 0` is treated as a mis-configuration and NEVER
   auto-passes. Missing file, malformed JSON, wrong `mode`, or insufficient sessions →
   `sys.exit(2)`.

**Gates 4-5 — enforced at the runner call site (`scripts/run_live_nautilus.py`), NOT
inside `assert_mainnet_safe`, strictly after gates 1-3 pass:**

4. `check_mainnet_confirm_token(args.confirm_mainnet, MAINNET_CONFIRM_TOKEN)` — a
   constant-time comparison (`hmac.compare_digest`) that returns `False` (never `True`)
   if either value is missing/empty. Mismatch or missing token → `sys.exit(2)` before
   any client is built.
5. `MAINNET_EXEC_DRY_RUN` handling: unless explicitly `"false"`, the gate stays
   `dry_run=True` (zero orders) — a safe pass-through, not an exit. Only
   `MAINNET_EXEC_DRY_RUN=false` arms real order submission.

No gate failure ever logs `BINANCE_API_KEY`/`BINANCE_API_SECRET` values — only
which gate failed.

### Operator runbook (once genuinely ready)

1. Run sustained testnet sessions and record each one's outcome into
   `logs/mainnet_evidence.json` as `{"sessions": [{"net_pnl_usdt": ..., "ended_at": ..., "mode": "testnet"}, ...]}`.
   The operator decides how many sessions constitute "sustained" via
   `MAINNET_MIN_TESTNET_SESSIONS` — the gate does not impose a number.
2. Set `MAINNET_EXEC_ENABLED=true`, `MAINNET_MAX_POSITION_USDT`,
   `MAINNET_MAX_DAILY_LOSS_USDT`, `MAINNET_MAX_LEVERAGE`, `MAINNET_CONFIRM_TOKEN`,
   `BINANCE_API_KEY`/`BINANCE_API_SECRET` in the environment (never in a committed file).
3. Set `MAINNET_EXEC_DRY_RUN=false` only once ready to submit real orders.
4. Run `run_live_nautilus.py --real --confirm-mainnet <token> --session-id <unique-id> ...`
   (or `--mainnet-exec`, same flag). `--session-id` is REQUIRED for mainnet — the
   process refuses to start without it (see CLI flags above).
5. **Restart reconciliation is FAIL-CLOSED, not resume.** On a mainnet restart,
   `_reconcile_real_state` attempts a portfolio read BEFORE `node.run()` — at that
   point Nautilus has not yet run venue/account reconciliation, so the read is not
   a trustworthy signal of the true exchange state. Consequently:
   - **Any persisted open position on restart** (mid-trade restart) makes the
     runner **refuse to arm**: it raises `RealReconciliationRefusedError`, logs a
     CRITICAL, writes a best-effort diagnostic snapshot
     (`status: "reconciliation_refused"`, `reason`, `persisted_position`,
     `portfolio` state) to the session's snapshot file, and hard-exits with
     `sys.exit(2)` — all strictly before `node.run()`.
   - The same anomaly (no persisted position but the unreliable pre-run read
     reports OPEN) also refuses to arm.
   - The ONLY case that arms automatically is a genuinely clean fresh start (no
     persisted position, pre-run read flat).
   - The operator must manually flatten/verify the real position on the exchange
     (or start a fresh session) before the node may arm again.
   - **Real mid-trade resume** (a trustworthy post-`node.run()` venue
     reconciliation) is a documented **Step-5 follow-up**, not implemented today.

**Fidelity note:** this lane is a no-op in backtest — never imported/instantiated
during `BacktestEngine` runs, same category as the testnet exit-rejection
mechanism. Determinism (`pytest backend/tests/test_backtest_determinism.py`) is
unaffected.

**Still NOT validated:** the lane existing does not mean real capital is
ready. Sustained-testnet evidence and deliberate operator arming (steps 1-3
above) remain mandatory gates outside of what code alone can enforce.

### Known limitations — read before you arm real capital

None of these block the gated-off module from shipping — they are honest gaps to
close/review before flipping `MAINNET_EXEC_ENABLED=true` with real money:

- **`account_status.connected` is kernel liveness, not per-socket venue health.**
  The publisher reads `node.is_running` (Nautilus kernel liveness) as the
  `connected` signal — it is NOT a per-socket check of the Binance venue
  connection. During a WS reconnect window the snapshot can report `connected`
  while the underlying market/exec data is stale. Cross-check with the
  snapshot's own freshness/heartbeat fields, don't trust `connected` alone.
- **`balance`/`equity` and the daily-loss kill-switch baseline are the
  strategy's INTERNAL ledger, not a real-account query.** They come from the
  strategy's own accounting (native trade ledger / paper capital tracking), not
  from a live Binance account-balance API call. Fees, funding payments, and
  partial-fill slippage on the real exchange can diverge from this internal
  number over time. Querying the real account balance directly is a Step-5
  follow-up, not implemented today.
- **The FastAPI live API has NO authentication and must never be bound beyond
  loopback.** `mode=testnet` over HTTP can still spawn a real testnet-market-data
  session (see `_ALLOWED_START_MODES` in `live_routes.py`); only mainnet arming
  is HTTP-unreachable (CLI + `--confirm-mainnet` only). Exposing this API beyond
  `127.0.0.1` would let an unauthenticated caller start/stop/flatten sessions.
- **`logs/mainnet_evidence.json` is operator-curated, not independently
  verified.** `validate_mainnet_evidence` only validates shape/`mode`/count — it
  has no cryptographic tie to real recorded testnet sessions. An operator (or a
  bug) could hand-edit the file to satisfy the gate. Deriving it programmatically
  from `logs/sessions/*/snapshot.json` is a recommended hardening, not implemented
  today.
- **Real mid-trade restart reconciliation is refuse-to-arm, not resume** (see the
  runbook step above) — any real position open when the process crashes/restarts
  requires manual operator intervention before the node can arm again.

**Reference:** `docs/NAUTILUS_STATUS.md` §4.3. Spec:
`openspec/changes/paso8-real-execution-cockpit/specs/mainnet-execution-safety/spec.md`.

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

**IMPORTANT — LIVE is NOT flipped:** the flip above covers **BACKTEST only**.
`YAMLSignalStrategy` still pins `_native_bracket_exits=False` when
`config.live_mode=True`, unconditionally, regardless of
`BacktestConfig.native_bracket_exits` — the LIVE path (paper/testnet/real) stays
on the legacy bar-close heuristic until the owner separately validates native
brackets against real paper fills (Default B, see `docs/NAUTILUS_STATUS.md`).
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
> `native_bracket` PnL as equivalent to what the LIVE path (which is pinned to
> `bar_close_heuristic` regardless of the backtest flag) will actually produce.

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
