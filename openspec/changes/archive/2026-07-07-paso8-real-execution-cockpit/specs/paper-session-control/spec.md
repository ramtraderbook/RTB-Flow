# Delta for Paper Session Control

## MODIFIED Requirements

### Requirement: Start Paper Session

The system MUST spawn a `.venv-nautilus` subprocess via `POST /api/nautilus/live/start`
accepting `{strategy, capital?, leverage?, mode?}`. `mode` MUST be one of `paper`
(default when omitted), `testnet`. `mode` MUST NEVER accept a value that arms
mainnet execution (`real`, `mainnet`, or equivalent) — see the mainnet-refusal
requirement below. For `mode=paper`, the spawned command MUST NOT contain
`--testnet-exec` or `--real`/`--mainnet-exec`. For `mode=testnet`, the spawned
command MUST contain `--testnet-exec` and MUST NOT contain `--real`/`--mainnet-exec`.
The endpoint SHALL track the process in module-level (or per-session) state, launch
a watcher task, remove any stale stop-file, and return the initial session status
including the resolved `mode`.
(Previously: `mode` did not exist as a request field; every session started was
implicitly `paper` and `--testnet-exec` was never appended by this endpoint.)

#### Scenario: Successful start — paper mode (default)

- GIVEN no session is running AND `NAUTILUS_VENV_PATH` is configured
- WHEN a client POSTs `/api/nautilus/live/start` with a valid strategy name and no
  `mode` field (or `mode: "paper"`)
- THEN a `.venv-nautilus` subprocess is spawned WITHOUT `--testnet-exec` and WITHOUT
  `--real`/`--mainnet-exec`
- AND the response reports `mode: "paper"`

#### Scenario: Successful start — testnet mode

- GIVEN no session is running AND `NAUTILUS_VENV_PATH` is configured
- WHEN a client POSTs `/api/nautilus/live/start` with `{"strategy": "...", "mode": "testnet"}`
- THEN a `.venv-nautilus` subprocess is spawned WITH `--testnet-exec` and WITHOUT
  `--real`/`--mainnet-exec`
- AND the response reports `mode: "testnet"`

#### Scenario: Testnet exclusion (hard boundary, paper mode)

- GIVEN a start request with `mode: "paper"` or no `mode` field
- WHEN the subprocess args are constructed
- THEN `--testnet-exec` is absent from the arg list in all code paths

---

### Requirement: Single Session Guard

The system MUST reject a second start if a session (any mode: paper or testnet) is
already running.

#### Scenario: Duplicate start

- GIVEN a session is already running (paper or testnet)
- WHEN a client POSTs `/api/nautilus/live/start`
- THEN HTTP 409 with no subprocess spawned

---

### Requirement: Graceful Stop via Stop-File

`POST /api/nautilus/live/stop` MUST write a stop-file and return
`{status: "stop_requested"}`. The runner SHALL poll the stop-file and trigger its OWN
graceful shutdown sequence (`node.stop → _save_state → recorder.flush → dispose`).
The endpoint MUST NOT hard-kill the process. This applies identically regardless of
session `mode` (paper or testnet); the mainnet live path is out of scope for this
endpoint (see kill-switch/flatten-all below for the mainnet-safe stop mechanism).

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

## ADDED Requirements

### Requirement: HTTP Refuses Any Mode That Arms Mainnet Execution

`POST /api/nautilus/live/start` MUST validate `mode` against an explicit allow-list
(`paper`, `testnet`). Any `mode` value requesting mainnet/real execution (`real`,
`mainnet`, or any other value not in the allow-list) MUST be rejected with HTTP
400 or 403 BEFORE any subprocess is spawned. No request body field, query
parameter, or header combination MAY cause `--real`/`--mainnet-exec` to be
appended to the spawned command. This endpoint is the sole HTTP entrypoint for
session launch; mainnet arming remains reachable only via direct CLI invocation of
`run_live_nautilus.py` per `mainnet-execution-safety`.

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
- THEN `--real` and `--mainnet-exec` are never present in the constructed argv for
  any request processed by this endpoint

---

### Requirement: Kill-Switch / Flatten-All Endpoint

The system MUST expose `POST /api/nautilus/live/flatten` (or equivalent) that, for
the currently running session (any mode, including mainnet sessions launched via
CLI and monitored through the same status surface), signals an immediate
flatten-all-positions request to the running process — independent of and faster
than the graceful stop-file path. The endpoint MUST work regardless of session mode
and MUST NOT itself require re-arming any gate (it is a safety action, not a trading
action). The endpoint MUST return quickly with an acknowledgement that the flatten
signal was delivered; actual position closure is confirmed asynchronously via the
snapshot/WS channel.

#### Scenario: Flatten-all while a session is running

- GIVEN a session (paper, testnet, or mainnet) is running with an open position
- WHEN a client POSTs `/api/nautilus/live/flatten`
- THEN the backend signals the running process to flatten all open positions
  immediately
- AND the response acknowledges the request without waiting for position closure
- AND the snapshot/WS channel subsequently reflects the flattened state

#### Scenario: Flatten-all while no session is running

- GIVEN no session is running
- WHEN a client POSTs `/api/nautilus/live/flatten`
- THEN the backend responds HTTP 200 or 404 with no error (idempotent, no-op)

#### Scenario: Flatten-all does not require gate re-arming

- GIVEN a mainnet session whose `ExecutionGate` has kill-switch-tripped
  (`enabled=False` after a daily-loss breach)
- WHEN a client POSTs `/api/nautilus/live/flatten`
- THEN the flatten action still reaches the running process and triggers
  `allow_exit`-permitted closing orders (per `mainnet-execution-safety` gate
  semantics), even though new entries remain blocked

---

### Requirement: ExecutionGate, Account, Balance, and Connection Status Endpoints

The system MUST expose read-only status endpoints for the current session:
`GET /api/nautilus/live/gate-status` (gate `enabled`/`dry_run`/caps/kill-switch
state), `GET /api/nautilus/live/account-status` (account/balance snapshot from the
exec client), and the existing connection/session state surface MUST report
freshness (last-heartbeat) for all modes including mainnet. These endpoints MUST
NOT accept any parameter capable of mutating gate state, arming mainnet, or
submitting an order — they are read-only.

#### Scenario: Gate status reflects current session state

- GIVEN a running session with a mainnet gate `enabled=True, dry_run=True`
- WHEN a client GETs `/api/nautilus/live/gate-status`
- THEN the response includes `enabled: true`, `dry_run: true`, and the configured
  caps (`max_position_usdt`, `max_daily_loss_usdt`, `allowed_symbols`, `max_leverage`)

#### Scenario: Account status reflects balance snapshot

- GIVEN a running session with an active exec client
- WHEN a client GETs `/api/nautilus/live/account-status`
- THEN the response includes the latest known account balance/equity snapshot
  sourced from the exec client (not a mutated or fabricated value)

#### Scenario: Status endpoints are read-only

- GIVEN any status endpoint in this requirement
- WHEN a client sends a request with a body/query field attempting to set
  `enabled=true`, `dry_run=false`, or arm mainnet
- THEN the field is ignored; no gate state changes as a result of a GET to a
  status endpoint
