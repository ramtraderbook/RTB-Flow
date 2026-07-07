# Paper Session Control Specification

## Purpose

UI-driven lifecycle management for a single Nautilus paper (Sandbox) session.
Covers strategy listing, session start/stop, safety boundaries, and frontend control.
Preserved guardrails: `paper-execution` (SandboxExecutionClient fills) and
`paper-replay-parity` (paper==replay fill identity) are **unchanged**.

---

## Requirements

### Requirement: Strategy Listing

The system MUST expose available strategies via `GET /api/nautilus/live/strategies`.
It SHALL return YAML base-names from `backend/signals/strategies/`, sorted by mtime descending.
It MUST NOT spawn a subprocess or import nautilus code.

#### Scenario: Strategies present

- GIVEN `backend/signals/strategies/` contains one or more `*.yaml` files
- WHEN a client GETs `/api/nautilus/live/strategies`
- THEN HTTP 200 with a list of base-names sorted newest-first
- AND the response arrives without spawning any subprocess

#### Scenario: No strategies found

- GIVEN the strategies directory is empty
- WHEN a client GETs `/api/nautilus/live/strategies`
- THEN HTTP 200 with an empty list

---

### Requirement: Start Paper Session

The system MUST spawn a `.venv-nautilus` subprocess via `POST /api/nautilus/live/start` accepting `{strategy, capital?, leverage?, mode?}`. `mode` MUST be one of `paper` (default when omitted), `testnet`. `mode` MUST NEVER accept a value that arms mainnet execution (`real`, `mainnet`, or equivalent) — see the mainnet-refusal requirement below. For `mode=paper`, the spawned command MUST NOT contain `--testnet-exec` or `--real`/`--mainnet-exec`. For `mode=testnet`, the spawned command MUST contain `--testnet-exec` and MUST NOT contain `--real`/`--mainnet-exec`. The endpoint SHALL track the process in module-level (or per-session) state, launch a watcher task, remove any stale stop-file, and return the initial session status including the resolved `mode`.

(Previously: `mode` did not exist as a request field; every session started was implicitly `paper` and `--testnet-exec` was never appended by this endpoint.)

#### Scenario: Successful start — paper mode (default)

- GIVEN no session is running AND `NAUTILUS_VENV_PATH` is configured
- WHEN a client POSTs `/api/nautilus/live/start` with a valid strategy name and no `mode` field (or `mode: "paper"`)
- THEN a `.venv-nautilus` subprocess is spawned WITHOUT `--testnet-exec` and WITHOUT `--real`/`--mainnet-exec`
- AND the response reports `mode: "paper"`

#### Scenario: Successful start — testnet mode

- GIVEN no session is running AND `NAUTILUS_VENV_PATH` is configured
- WHEN a client POSTs `/api/nautilus/live/start` with `{"strategy": "...", "mode": "testnet"}`
- THEN a `.venv-nautilus` subprocess is spawned WITH `--testnet-exec` and WITHOUT `--real`/`--mainnet-exec`
- AND the response reports `mode: "testnet"`

#### Scenario: Testnet exclusion (hard boundary, paper mode)

- GIVEN a start request with `mode: "paper"` or no `mode` field
- WHEN the subprocess args are constructed
- THEN `--testnet-exec` is absent from the arg list in all code paths

---

### Requirement: Single Session Guard

The system MUST reject a second start if a session (any mode: paper or testnet) is already running.

#### Scenario: Duplicate start

- GIVEN a session is already running (paper or testnet)
- WHEN a client POSTs `/api/nautilus/live/start`
- THEN HTTP 409 with no subprocess spawned

---

### Requirement: Missing Venv Guard

The system MUST validate `NAUTILUS_VENV_PATH` before any spawn attempt.

#### Scenario: Venv not configured

- GIVEN `NAUTILUS_VENV_PATH` is absent or points to a non-existent path
- WHEN a client POSTs `/api/nautilus/live/start`
- THEN HTTP 400 before any subprocess is spawned

---

### Requirement: Graceful Stop via Stop-File

`POST /api/nautilus/live/stop` MUST write a stop-file and return `{status: "stop_requested"}`. The runner SHALL poll the stop-file and trigger its OWN graceful shutdown sequence (`node.stop → _save_state → recorder.flush → dispose`). The endpoint MUST NOT hard-kill the process. This applies identically regardless of session `mode` (paper or testnet); the mainnet live path is out of scope for this endpoint (see kill-switch/flatten-all below for the mainnet-safe stop mechanism).

#### Scenario: Stop requested while running

- GIVEN a session is running (any mode)
- WHEN a client POSTs `/api/nautilus/live/stop`
- THEN a stop-file is written
- AND the response is `{status: "stop_requested"}`
- AND the runner detects the stop-file and executes its graceful shutdown
- AND session state and LiveTradeRecorder data are preserved on exit

#### Scenario: Stop while not running

- GIVEN no session is running
- WHEN a client POSTs `/api/nautilus/live/stop`
- THEN HTTP 200 or 404 with no error (idempotent)

---

### Requirement: Stop-File Lifecycle

The system MUST ensure stop-files cannot ghost across sessions.

#### Scenario: Stale stop-file cleaned on start

- GIVEN a stop-file exists from a previous session
- WHEN a new start request is processed
- THEN the stop-file is removed before the subprocess is spawned

#### Scenario: Stop-file removed after graceful exit

- GIVEN the runner receives a stop-file signal
- WHEN the runner completes its graceful shutdown
- THEN the stop-file is removed
- AND the next start request proceeds without immediate shutdown

---

### Requirement: Session Status via Snapshot WS

Session state SHALL be observable through the existing
`logs/live_state_snapshot.json` → WS channel. No change to the monitoring mechanism.

#### Scenario: Running session

- GIVEN a paper session was successfully started
- WHEN the WS client reads the snapshot channel
- THEN the snapshot reports running state with a recent heartbeat

#### Scenario: Stopped session

- GIVEN the runner has completed graceful shutdown
- WHEN the WS client reads the snapshot channel
- THEN the snapshot reports `{"type":"offline"}`

---

### Requirement: Orphan Detection on Backend Restart

When the backend restarts and loses `_current_process`, session liveness MUST be
derivable from the snapshot (pid + heartbeat recency). The heartbeat recency
threshold MUST be a single shared constant consistent between
`backend_nautilus/api/live_routes.py` and `scripts/trading_supervisor.py`.
A stale running snapshot MUST NOT permanently block new starts.

#### Scenario: Stale snapshot after restart

- GIVEN the backend restarted and `_current_process` is null
- AND the snapshot contains a pid with an old heartbeat (beyond the shared recency threshold)
- WHEN a client POSTs `/api/nautilus/live/start`
- THEN the backend treats the session as not-running and allows the start
- OR provides a recovery stop path targeting the pid in the snapshot

#### Scenario: Heartbeat threshold consistency

- GIVEN both `live_routes.py` and `trading_supervisor.py` evaluate heartbeat recency
- WHEN either consumer reads the heartbeat timestamp from a snapshot
- THEN both use the same threshold constant (single source of truth)
- AND no divergence between the two consumers' alive/dead verdict exists

---

### Requirement: Frontend ControlBar

`NautilusLivePanel.jsx` MUST render a ControlBar with: strategy `<select>` (populated
from the strategies endpoint), a capital input, and Start/Stop buttons.
Buttons MUST be enabled/disabled according to session state.

#### Scenario: Idle state

- GIVEN no paper session is running
- WHEN the panel renders
- THEN the strategy select and capital input are enabled
- AND Start is enabled, Stop is disabled

#### Scenario: Running state

- GIVEN a paper session is running
- WHEN the panel renders
- THEN Start is disabled, Stop is enabled

#### Scenario: Stop in progress

- GIVEN the user clicked Stop
- WHEN the stop request is sent
- THEN a "stopping..." indicator is shown
- AND the UI waits until the WS snapshot reports offline before returning to idle

---

### Requirement: Fidelity and Safety Preservation

Paper sessions spawned via the ControlBar MUST use the native `SandboxExecutionClient` fills unchanged. No code path from these endpoints MAY reach testnet or real execution.

#### Scenario: Paper fill integrity

- GIVEN a strategy executing in a paper session started via the UI
- WHEN a trade is filled
- THEN the fill originates from `SandboxExecutionClient` (Sandbox mode)
- AND the fill behavior is identical to a session started via CLI without `--testnet-exec`

---

### Requirement: HTTP Refuses Any Mode That Arms Mainnet Execution

`POST /api/nautilus/live/start` MUST validate `mode` against an explicit allow-list (`paper`, `testnet`). Any `mode` value requesting mainnet/real execution (`real`, `mainnet`, or any other value not in the allow-list) MUST be rejected with HTTP 400 or 403 BEFORE any subprocess is spawned. No request body field, query parameter, or header combination MAY cause `--real`/`--mainnet-exec` to be appended to the spawned command. This endpoint is the sole HTTP entrypoint for session launch; mainnet arming remains reachable only via direct CLI invocation of `run_live_nautilus.py` per `mainnet-execution-safety`.

#### Scenario: mode=real is refused

- GIVEN a client POSTs `/api/nautilus/live/start` with `{"strategy": "...", "mode": "real"}`
- WHEN the request is processed
- THEN the backend responds HTTP 400/403 and no subprocess is spawned

#### Scenario: mode=mainnet is refused

- GIVEN a client POSTs `/api/nautilus/live/start` with `{"strategy": "...", "mode": "mainnet"}`
- WHEN the request is processed
- THEN the backend responds HTTP 400/403 and no subprocess is spawned

#### Scenario: No field combination can inject --real

- GIVEN any combination of request body fields on `/api/nautilus/live/start`
- WHEN the backend constructs the subprocess argv
- THEN `--real` and `--mainnet-exec` are never present in the constructed argv for any request processed by this endpoint

---

### Requirement: Kill-Switch / Flatten-All Endpoint

The system MUST expose `POST /api/nautilus/live/flatten` (or equivalent) that, for the currently running session (any mode, including mainnet sessions launched via CLI and monitored through the same status surface), signals an immediate flatten-all-positions request to the running process — independent of and faster than the graceful stop-file path. The endpoint MUST work regardless of session mode and MUST NOT itself require re-arming any gate (it is a safety action, not a trading action). The endpoint MUST return quickly with an acknowledgement that the flatten signal was delivered; actual position closure is confirmed asynchronously via the snapshot/WS channel.

#### Scenario: Flatten-all while a session is running

- GIVEN a session (paper, testnet, or mainnet) is running with an open position
- WHEN a client POSTs `/api/nautilus/live/flatten`
- THEN the backend signals the running process to flatten all open positions immediately
- AND the response acknowledges the request without waiting for position closure
- AND the snapshot/WS channel subsequently reflects the flattened state

#### Scenario: Flatten-all while no session is running

- GIVEN no session is running
- WHEN a client POSTs `/api/nautilus/live/flatten`
- THEN the backend responds HTTP 200 or 404 with no error (idempotent, no-op)

#### Scenario: Flatten-all does not require gate re-arming

- GIVEN a mainnet session whose `ExecutionGate` has kill-switch-tripped (`enabled=False` after a daily-loss breach)
- WHEN a client POSTs `/api/nautilus/live/flatten`
- THEN the flatten action still reaches the running process and triggers `allow_exit`-permitted closing orders (per `mainnet-execution-safety` gate semantics), even though new entries remain blocked
