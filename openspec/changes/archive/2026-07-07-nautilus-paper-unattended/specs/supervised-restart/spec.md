# Supervised Auto-Restart Specification

> Capability: supervised-restart — generic multi-node crash detection and restart with
> per-process isolation
>
> Change: nautilus-paper-unattended · Stream B (PR2b)
>
> Source: `openspec/changes/nautilus-paper-unattended/specs/supervised-restart/spec.md`
>
> Dependency: Stream C (position-reconciliation) MUST land with or before Stream B.
> Auto-restarting without reconciliation multiplies state divergence.
>
> Re-scope note (2026-06-23): original spec described a single-strategy `paper_supervisor.py`.
> The operator correctly flagged that design as a smell (one supervisor per purpose, can't run
> N strategies concurrently). This spec now describes the generic N-process model implemented
> as `scripts/trading_supervisor.py`.

## Purpose

Define what MUST be true after Stream B lands: a generic trading supervisor manages a LIST of
long-running strategy nodes, one OS process per strategy (paper or real). Each node is supervised
independently (per-process crash isolation). A crashed node is automatically restarted with
per-node exponential backoff while all sibling nodes continue uninterrupted. An intentional stop
signaled by the node's per-session stop-file is never restarted. Heartbeat liveness is
WS-independent (written by `_PublisherThread` every 500 ms regardless of WS connectivity).
Position reconciliation (Stream C) executes inside each restarted node before the signal engine
resumes.

---

## Operating Model

- **Supervisor A** (`scripts/supervisor.py`) remains UNTOUCHED — it manages backend, frontend,
  and depth-recorder 24/7.
- **Trading supervisor** (`scripts/trading_supervisor.py`) manages a list of strategy nodes.
  When running paper, both supervisors run concurrently: A for infra, trading supervisor for
  strategy nodes.
- **Node files** are per-session (PR2a): `logs/sessions/<session_id>/{state.json,
  snapshot.json, stop.request, gaveup.json}`.  The supervisor always passes `--session-id`
  to each node so files never collide.
- The supervisor is **execution-agnostic**: a node spec may carry `--testnet-exec` or future
  real flags in `extra_args`. Real execution (Step 5) is BLOCKED in the current build — only
  paper nodes are expected.

---

## REQUIREMENTS

### Requirement: N-node concurrent supervision with per-process crash isolation

The supervisor MUST manage a list of node specs, spawning one process per spec. Each node is
tracked independently in its own state object. A node crashing, restarting, or halting MUST NOT
affect the supervision of any sibling node.

#### Scenario: One node crashes while siblings keep running

- GIVEN two or more strategy nodes are supervised concurrently
- AND one node process exits unexpectedly
- WHEN the supervisor detects the crash in its next tick
- THEN ONLY the crashed node enters RESTARTING state with a backoff delay
- AND all sibling nodes continue in RUNNING (or STARTING) state uninterrupted
- AND the supervisor does NOT exit until ALL nodes reach a terminal state

---

### Requirement: Crashed Node Is Detected and Restarted with Per-Node Backoff

The supervisor MUST detect a crash via per-session heartbeat liveness. Liveness is determined by
reading `logs/sessions/<session_id>/snapshot.json` (`heartbeat_ts` field). A node is declared
crashed when:

- **Hard crash**: `child.poll() is not None` (process exited) AND per-session stop-file absent.
- **Hang**: child is alive but `heartbeat_ts` is older than `HEARTBEAT_STALE_S` (45 s, chosen
  within the 30–45 s design range; see WS-independence constraint below). Then the child is
  killed and crash declared.

A startup grace period (`STARTUP_GRACE_S = 30 s`) prevents killing a node that has not yet
written its first snapshot.

#### Scenario: Hard crash detected — restart after backoff[0]

- GIVEN a strategy node exits unexpectedly (crash, OOM, exception)
- AND the node's per-session stop-file does NOT exist
- WHEN the supervisor's next tick finds `child.poll() is not None`
- THEN the supervisor logs the crash with exit code
- AND schedules a restart after `BACKOFF_SEQUENCE[0]` (5 s) for that node
- AND starts the new process using `.venv-nautilus` Python with `--session-id`

#### Scenario: Hang detected — kill and restart

- GIVEN a strategy node is alive (`child.poll() is None`)
- AND `heartbeat_ts` in the per-session snapshot is older than `HEARTBEAT_STALE_S` (45 s)
- AND the startup grace period has elapsed
- WHEN the supervisor's next tick reads the stale heartbeat
- THEN the supervisor kills the child process
- AND declares a crash and schedules a restart with per-node backoff

#### Scenario: Startup grace respected — new node not killed before first snapshot

- GIVEN a strategy node was just spawned
- AND the node has not yet written its first per-session snapshot (within 30 s)
- WHEN the supervisor ticks within the startup grace period
- THEN the supervisor does NOT declare a crash
- AND does NOT kill the child process

#### Scenario: Backoff sequence grows monotonically per node

- GIVEN a strategy node crashes repeatedly without stabilizing
- THEN restart delays follow `[5, 15, 45, 120, 300]` seconds (seconds; capped at 300 s)
- AND each per-node delay is at least as long as the previous for that node
- AND sibling nodes use their own independent backoff sequence

---

### Requirement: Per-Node Intentional Stop via Per-Session Stop-File

The presence of `logs/sessions/<session_id>/stop.request` for a node is the canonical
intentional-stop signal. When this file exists, the supervisor MUST mark that node STOPPED and
MUST NOT restart it. The node's own `_StopFileWatcherThread` (PR2a) handles graceful shutdown
inside the process; the supervisor observes the file and suppresses restart.

#### Scenario: Operator stops one node — sibling nodes unaffected

- GIVEN two strategy nodes A and B are running
- WHEN the operator creates `logs/sessions/<session_id_A>/stop.request`
- AND node A's `_StopFileWatcherThread` detects the file and the process exits
- THEN the supervisor marks node A as STOPPED
- AND does NOT restart node A
- AND node B continues running and being supervised normally

---

### Requirement: WS Reconnect Windows Do Not Trigger False Crash Declarations

The heartbeat (`heartbeat_ts` in the per-session snapshot) is written every 500 ms by
`_PublisherThread`, which reads in-memory state and is INDEPENDENT of WS connectivity — it
continues advancing throughout any WS reconnect. Therefore `HEARTBEAT_STALE_S` measures
**process liveness**, not market connectivity.  A WS reconnect (5–60 s) never freezes the
heartbeat; only a genuine process hang does.

The chosen threshold is `HEARTBEAT_STALE_S = 45 s` — within the 30–45 s design range, providing
safety margin above the 500 ms publish cadence + scheduling slack while remaining well below any
crash detection delay that matters operationally. This value is sufficient because heartbeat
advances WS-independently; exceeding the WS reconnect window is unnecessary.

#### Scenario: WS reconnects within 45 s — no false crash declared

- GIVEN a node is running with a WS reconnect in progress
- AND `_PublisherThread` keeps writing heartbeats (WS-independent)
- WHEN the supervisor polls during the reconnect window
- THEN heartbeat age remains below `HEARTBEAT_STALE_S`
- AND the supervisor does NOT declare a crash or schedule a restart

---

### Requirement: Per-Node Restart Ceiling — One Halts, Others Survive

The supervisor MUST track crash timestamps per node in a `CEILING_WINDOW_S` (1800 s, 30 min)
rolling window. When a node reaches `MAX_RESTARTS` (5) crashes within the window, that node
enters HALTED state. On halt:

- A CRITICAL log message is emitted for that node.
- A `logs/sessions/<session_id>/gaveup.json` marker is written with `{node, restarts,
  timestamps, last_exit_code, halted_at}`.
- The node is NOT restarted.
- ALL sibling nodes continue running unaffected.
- The supervisor loop continues until ALL nodes are terminal (STOPPED or HALTED).

#### Scenario: One node hits ceiling — supervisor keeps running for siblings

- GIVEN three strategy nodes A, B, C are supervised
- AND node A crashes MAX_RESTARTS times within CEILING_WINDOW_S
- WHEN the supervisor declares node A HALTED
- THEN nodes B and C continue running and being supervised normally
- AND `gaveup.json` is written for node A
- AND `TradingSupervisor.all_terminal()` returns False (B and C still live)
- AND the supervisor does NOT exit

#### Scenario: Stable run resets per-node backoff and crash counter

- GIVEN a node has crashed and been restarted
- AND the node runs with fresh heartbeats for >= STABLE_RESET_S (120 s)
- WHEN the supervisor observes the stable window elapsed
- THEN the per-node backoff index is reset to 0
- AND the per-node crash timestamp list is cleared
- AND the full restart budget and initial backoff are available for the next crash

---

### Requirement: Supervisor Uses `.venv-nautilus` Python — Never `compat_fixed_slippage`

All node processes MUST be spawned using the `.venv-nautilus` Python binary. The command MUST
include `--session-id <id>`. The command MUST NEVER include `--execution-mode
compat_fixed_slippage` — this is a hard fidelity constraint. If `extra_args` contains
`--execution-mode compat_fixed_slippage`, the supervisor MUST strip it and log a warning.

#### Scenario: Spawned command uses venv Python and passes session-id

- GIVEN the supervisor restarts a crashed node
- WHEN the process is spawned
- THEN the first argument is the `.venv-nautilus` Python binary path
- AND `--session-id <id>` appears in the command
- AND `compat_fixed_slippage` does NOT appear anywhere in the command

---

### Requirement: Supervisor Is Importable Under System Python (No nautilus_trader Dependency)

`scripts/trading_supervisor.py` MUST NOT import `nautilus_trader` or any package that requires
the nautilus venv. It uses only Python stdlib (`subprocess`, `json`, `time`, `logging`,
`argparse`). This allows the supervisor to be started under the system Python without activating
the nautilus venv — the spawned children use the venv internally.

---

## Hard Constraints (Non-Negotiable)

1. **C before or with B**: Stream C (position reconciliation) MUST be implemented and executes
   inside each restarted node before `_evaluate()` begins. Restarting without reconciliation
   is forbidden.

2. **Per-session stop-file takes absolute precedence**: if a node's `stop.request` exists, the
   supervisor MUST NOT restart that node regardless of heartbeat state or crash counter.

3. **Liveness threshold measures process liveness, not WS connectivity**: `_PublisherThread`
   writes the heartbeat every 500 ms independent of WS state, so WS reconnects never freeze it.
   The threshold MUST exceed publisher jitter but does NOT need to exceed the WS reconnect window.
   Chosen: `HEARTBEAT_STALE_S = 45 s`.

4. **Backoff is monotonically non-decreasing per node**: each consecutive restart delay MUST be
   ≥ the previous one for that node. Independent per-node sequences.

5. **Fidelity preserved on restart**: supervisor MUST NOT pass `--execution-mode
   compat_fixed_slippage`. Each restarted node uses `nautilus_trade_fill` (native path).

6. **Tests under .venv-nautilus**: supervisor behavior tests run under `.venv-nautilus` and are
   NOT collected by default `pytest` (`testpaths = backend/tests`). No real subprocess calls,
   no wall-clock sleeps — injected clock and mock processes.

7. **One halts — others survive**: HALTED state for one node MUST NOT cause the supervisor to
   exit or affect sibling nodes.

---

## Non-Goals (out of Stream B scope)

- Managing backend, frontend, or depth-recorder (those remain under `scripts/supervisor.py`).
- Real-capital node execution (Step 5 BLOCKED — only paper/testnet nodes expected now).
- WS-staleness handling inside the paper node (`FreshnessTracker` is already implemented).
- UI for supervisor status (PR2c — deferrable).
- Alerting integrations beyond log output (Telegram, email, etc.).
- `resume_tracking` reconciliation policy: intentionally unimplemented. The Sandbox
  `SimulatedExchange` always boots flat; a resumed position would have no backing Nautilus
  `Position` object, causing silent PnL divergence. See `_reconcile_paper_state` docstring
  in `scripts/run_live_nautilus.py`.
