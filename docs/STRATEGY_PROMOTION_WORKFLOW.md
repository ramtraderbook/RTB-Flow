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

**Run (compat baseline — also VALIDATED, promotable):**
```bash
C:/Users/ramir/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe \
    scripts/run_backtest_nautilus.py \
    --strategy <name> \
    --from YYYY-MM-DD --to YYYY-MM-DD \
    --execution-mode compat_fixed_slippage
```

**Blocker:** Any of the following blocks promotion:
- `result_class=SCREENING` (cache was used) — see Step 2.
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

**Status: BLOCKED — deliberately gated, not yet built.**

This step is not missing by accident. Real capital deployment requires criteria
that go beyond what WU 4.5 provides:

| Criterion | Status |
|-----------|--------|
| Sustained testnet performance over meaningful sample | Operator must establish |
| Drawdown / risk-limit config reviewed and signed off | Operator must establish |
| Mid-trade restart / position reconciliation logic | Not implemented (out of WU 4.5 scope) |
| Mainnet execution client wired and smoke-tested | Not implemented |
| Explicit operator enable (separate from testnet enable) | Not implemented |

When the time comes to implement Step 5, it will require:
1. A separate `MAINNET_EXEC_ENABLED` flag (never share with testnet vars).
2. Its own `assert_mainnet_safe()` guard.
3. Tighter position and loss caps sized for real risk tolerance.
4. Sustained testnet PnL evidence over ≥N sessions (N to be defined).

Until all of the above are built and confirmed, pointing any key set at mainnet
while using the `--testnet-exec` path will hard-exit with code 2.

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
