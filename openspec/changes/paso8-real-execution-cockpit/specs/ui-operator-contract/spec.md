# Delta for UI Operator Contract

## ADDED Requirements

### Requirement: Cockpit Mode Selector With Real-Mode Hard Guard

The Nautilus live cockpit (`NautilusLivePage.tsx` / `NautilusLivePanel`) MUST render
a mode selector with three options: `paper`, `testnet`, `real`. Selecting `paper` or
`testnet` MUST behave as today (immediate Start availability, no extra
confirmation). Selecting `real` MUST NOT enable the Start action until the operator
has typed the literal string `CONFIRM` into a dedicated confirmation input. The
Start action for `real` mode MUST remain disabled while the confirmation text does
not exactly match `CONFIRM` (case-sensitive). Since the backend refuses `mode=real`
over HTTP (per `paper-session-control`), selecting `real` in the cockpit MUST
surface instructional copy directing the operator to the CLI mainnet launch path
rather than attempting to submit a real-mode start request.

#### Scenario: Paper/testnet modes require no extra confirmation

- GIVEN the operator selects `paper` or `testnet` in the mode selector
- WHEN the panel renders
- THEN the Start button is enabled/disabled purely based on existing session-state
  rules (no CONFIRM input shown)

#### Scenario: Real mode requires typed CONFIRM before any action is enabled

- GIVEN the operator selects `real` in the mode selector
- WHEN the panel renders
- THEN a CONFIRM text input appears and the "launch" action remains disabled
- AND typing anything other than the exact string `CONFIRM` keeps the action disabled

#### Scenario: Real mode never submits an HTTP start request

- GIVEN the operator has selected `real` and typed `CONFIRM`
- WHEN the operator attempts the launch action
- THEN the frontend does NOT POST `/api/nautilus/live/start` with `mode: "real"`
- AND the UI instead surfaces the CLI mainnet launch instructions (command +
  required env vars), since HTTP-based mainnet arming is refused by the backend

---

### Requirement: Danger State Styling for Real Mode

The cockpit MUST render a visually distinct "danger" state (per
`docs/FRONTEND_STYLE_GUIDE.md` semantic color conventions) whenever `real` mode is
selected, persisting for as long as `real` remains selected. This state MUST be
unmistakably different from the neutral/informational styling used for `paper` and
`testnet`.

#### Scenario: Real mode shows danger styling

- GIVEN the operator selects `real` in the mode selector
- WHEN the panel renders
- THEN the mode selector and surrounding controls use danger (red/warning) styling
  distinct from the paper/testnet neutral styling

#### Scenario: Switching away from real clears the danger state

- GIVEN `real` mode is selected and danger styling is shown
- WHEN the operator switches the mode selector to `paper` or `testnet`
- THEN the danger styling clears and the CONFIRM input disappears

---

### Requirement: Kill-Switch / Flatten-All Panic Button

The cockpit MUST render a persistent, always-visible "Flatten All" panic button
that calls `POST /api/nautilus/live/flatten` (per `paper-session-control`)
regardless of the currently selected mode selector value, as long as a session is
running. The button MUST be reachable without navigating away from the current
view and MUST NOT require any confirmation step beyond a single click (safety
action, not a trading action).

#### Scenario: Flatten-all button visible while a session runs

- GIVEN a session (any mode) is running
- WHEN the operator views the cockpit
- THEN the "Flatten All" button is visible and enabled

#### Scenario: Flatten-all button click triggers the endpoint immediately

- GIVEN a session is running with an open position
- WHEN the operator clicks "Flatten All"
- THEN `POST /api/nautilus/live/flatten` is called immediately with no intermediate
  confirmation dialog
- AND the UI shows an acknowledgement (e.g. toast) that the flatten signal was sent

#### Scenario: Flatten-all button disabled when no session is running

- GIVEN no session is running
- WHEN the operator views the cockpit
- THEN the "Flatten All" button is disabled (or hidden) — nothing to flatten

---

### Requirement: Risk-Limit Config and ExecutionGate/Account/Connection Status Panels

The cockpit MUST render read-only panels sourced from
`GET /api/nautilus/live/gate-status`, `GET /api/nautilus/live/account-status`, and
the existing connection/session status surface:
- **Gate live-status panel**: `enabled`, `dry_run`, `max_position_usdt`,
  `max_daily_loss_usdt`, `allowed_symbols`, `max_leverage`, and kill-switch
  tripped state.
- **Account/balance panel**: current balance/equity snapshot from the exec client.
- **Connection panel**: freshness/heartbeat indicator, consistent with existing
  `DataAgeBadge` conventions.

These panels MUST update on the existing WS/polling cadence and MUST NOT expose any
control that mutates gate state directly (mutation only happens via CLI arming or
the flatten-all action).

#### Scenario: Gate panel reflects tripped kill switch

- GIVEN the running session's gate has kill-switch-tripped (`enabled=False` after a
  daily-loss breach)
- WHEN the operator views the gate live-status panel
- THEN the panel shows `enabled: false` and a "kill switch tripped" indicator

#### Scenario: Account panel shows current balance

- GIVEN a running session with an active exec client
- WHEN the operator views the account/balance panel
- THEN the displayed balance/equity matches the value returned by
  `/api/nautilus/live/account-status`

#### Scenario: Status panels contain no mutating controls

- GIVEN any of the three status panels
- WHEN the operator interacts with the panel
- THEN no input, toggle, or button in the panel issues a request that changes gate
  `enabled`/`dry_run` state or arms mainnet execution
