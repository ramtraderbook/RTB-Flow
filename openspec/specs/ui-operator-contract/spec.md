# UI Operator Contract Specification

## Purpose

Operator-facing defaults, labels, and warnings in the Nautilus backtest panel MUST reflect that `nautilus_trade_fill` is the canonical execution mode, `compat_fixed_slippage` is an explicit fallback, and cache results are SCREENING-grade regardless of execution mode.

## Requirements

### Requirement: Execution Mode Selector Default Is Native

The NautilusPanel execution mode selector MUST default to `nautilus_trade_fill`. The `compat_fixed_slippage` option MUST remain available but labeled as a fallback/baseline mode. `nautilus_l2_fill` MUST remain listed but hard-rejected at submission time.

#### Scenario: Fresh panel defaults to nautilus_trade_fill

- GIVEN a fresh NautilusPanel is rendered
- WHEN the execution mode selector is initialized
- THEN the selected value is `nautilus_trade_fill`; no experimental warning is shown for this default

#### Scenario: Compat mode labeled as fallback

- GIVEN the execution mode selector dropdown is rendered
- WHEN the operator views the options
- THEN `compat_fixed_slippage` is labeled "compat_fixed_slippage (fallback)" or with equivalent fallback indication

#### Scenario: L2 fill mode rejected at submission

- GIVEN the operator selects `nautilus_l2_fill`
- WHEN the run request is submitted
- THEN the API returns HTTP 400 or the CLI hard-rejects with "execution mode not supported for backtesting"

### Requirement: Native Experimental Banner Removed

The `allow native experimental` checkbox and the "Experimental — native execution is not parity-approved" danger banner MUST be removed from the NautilusPanel. These UI elements are no longer needed because `nautilus_trade_fill` is the default and its trustworthiness is conveyed via the `result_class` badge and gate status.

#### Scenario: Experimental checkbox absent

- GIVEN the NautilusPanel ADVANCED section is rendered
- WHEN the operator views the controls
- THEN the `allow native experimental` checkbox MUST NOT appear

#### Scenario: Native experimental danger banner absent

- GIVEN a `nautilus_trade_fill` execution mode is selected
- WHEN the operator views the ADVANCED section
- THEN no banner stating "Experimental — native execution is not parity-approved" or equivalent is shown; result trustworthiness is conveyed via `result_class` badge (VALIDATED/EXPERIMENTAL/BLOCKED)

### Requirement: Result Execution Mode Badge Reflects Default Correctly

The `execution_mode` badge in the results section MUST show the actual execution mode used. When `resultExecutionMode` is `nautilus_trade_fill`, the badge MUST render as `ok` style (green), not `danger` style (red). When `resultExecutionMode` is `compat_fixed_slippage`, the badge MUST render with a neutral or informational style indicating fallback.

#### Scenario: Native execution mode shows green badge

- GIVEN a completed result with `execution_mode = "nautilus_trade_fill"` and `result_class = "VALIDATED"`
- WHEN the result section is rendered
- THEN the execution mode badge uses the `ok` (green) style; no experimental warning banner appears below it

#### Scenario: Compat execution mode shows fallback badge

- GIVEN a completed result with `execution_mode = "compat_fixed_slippage"`
- WHEN the result section is rendered
- THEN the execution mode badge uses a neutral/informational style (not green/danger) and includes a fallback label

### Requirement: SCREENING Banner Preserved and Cache-Agnostic

The SCREENING warning banner MUST continue to appear for `result_class = "SCREENING"` results regardless of execution mode. The banner MUST instruct the operator to validate candidates with fresh replay before claiming edge. This requirement explicitly preserves the existing SCREENING semantics in the new native-default context.

#### Scenario: Native mode + cache shows SCREENING banner

- GIVEN a result with `execution_mode = "nautilus_trade_fill"` and `result_class = "SCREENING"` and `cache_source = "nautilus_native"`
- WHEN the result section is rendered
- THEN the SCREENING warning banner appears with text instructing validation via fresh replay

#### Scenario: Compat mode + cache shows SCREENING banner

- GIVEN a result with `execution_mode = "compat_fixed_slippage"` and `result_class = "SCREENING"` and `cache_source = "legacy_indicator_bridge"`
- WHEN the result section is rendered
- THEN the SCREENING warning banner appears

### Requirement: Parity Gate Banner Updated

The static parity gate warning at the bottom of the ADVANCED section MUST be updated from "3-day parity gate is manual/CI" to reflect that the parity gate is now part of the automated CI gate suite (B1 deliverable). The warning text MUST indicate that gate status determines `result_class`.

#### Scenario: Parity gate banner references CI gate suite

- GIVEN the ADVANCED section is rendered
- WHEN the operator views the section
- THEN the banner text references the CI parity gate suite and links result classification to gate status; the text does NOT say parity is "manual"

### Requirement: Pause/Resume Controls Hidden for AUTO Runs

The frontend Generator UI MUST hide or disable pause/resume controls for an AUTO run and MUST surface the backend's honest-reject error (from `generator-run-control`) if a pause/resume action is attempted or the backend rejects it.

#### Scenario: Pause/resume controls absent for an active AUTO run

- GIVEN an AUTO run is active and its progress panel is rendered
- WHEN the operator views the run controls
- THEN pause and resume controls MUST NOT appear (or MUST render disabled with a tooltip/label indicating AUTO does not support pause/resume)

#### Scenario: Pause/resume controls remain available for MANUAL runs

- GIVEN a MANUAL run is active
- WHEN the operator views the run controls
- THEN pause and resume controls appear and function as before this change (unaffected by the AUTO-only restriction)

#### Scenario: Backend reject surfaced if pause is attempted on AUTO

- GIVEN `useGenerator.js`'s `pauseRun` calls `POST /pause` for an AUTO run and the backend returns the honest-reject error
- WHEN the response is received
- THEN the UI surfaces a clear, non-crashing message indicating pause is unsupported for AUTO runs (no silent failure, no unhandled rejection)

---

## Nautilus Live Cockpit Requirements

### Requirement: Cockpit Mode Selector With Real-Mode Hard Guard

The Nautilus live cockpit (`NautilusLivePage.tsx` / `NautilusLivePanel`) MUST render a mode selector with three options: `paper`, `testnet`, `real`. Selecting `paper` or `testnet` MUST behave as today (immediate Start availability, no extra confirmation). Selecting `real` MUST NOT enable the Start action until the operator has typed the literal string `CONFIRM` into a dedicated confirmation input. The Start action for `real` mode MUST remain disabled while the confirmation text does not exactly match `CONFIRM` (case-sensitive). Since the backend refuses `mode=real` over HTTP (per `paper-session-control`), selecting `real` in the cockpit MUST surface instructional copy directing the operator to the CLI mainnet launch path rather than attempting to submit a real-mode start request.

#### Scenario: Paper/testnet modes require no extra confirmation

- GIVEN the operator selects `paper` or `testnet` in the mode selector
- WHEN the panel renders
- THEN the Start button is enabled/disabled purely based on existing session-state rules (no CONFIRM input shown)

#### Scenario: Real mode requires typed CONFIRM before any action is enabled

- GIVEN the operator selects `real` in the mode selector
- WHEN the panel renders
- THEN a CONFIRM text input appears and the "launch" action remains disabled
- AND typing anything other than the exact string `CONFIRM` keeps the action disabled

#### Scenario: Real mode never submits an HTTP start request

- GIVEN the operator has selected `real` and typed `CONFIRM`
- WHEN the operator attempts the launch action
- THEN the frontend does NOT POST `/api/nautilus/live/start` with `mode: "real"`
- AND the UI instead surfaces the CLI mainnet launch instructions (command + required env vars), since HTTP-based mainnet arming is refused by the backend

---

### Requirement: Danger State Styling for Real Mode

The cockpit MUST render a visually distinct "danger" state (per `docs/FRONTEND_STYLE_GUIDE.md` semantic color conventions) whenever `real` mode is selected, persisting for as long as `real` remains selected. This state MUST be unmistakably different from the neutral/informational styling used for `paper` and `testnet`.

#### Scenario: Real mode shows danger styling

- GIVEN the operator selects `real` in the mode selector
- WHEN the panel renders
- THEN the mode selector and surrounding controls use danger (red/warning) styling distinct from the paper/testnet neutral styling

#### Scenario: Switching away from real clears the danger state

- GIVEN `real` mode is selected and danger styling is shown
- WHEN the operator switches the mode selector to `paper` or `testnet`
- THEN the danger styling clears and the CONFIRM input disappears

---

### Requirement: Kill-Switch / Flatten-All Panic Button

The cockpit MUST render a persistent, always-visible "Flatten All" panic button that calls `POST /api/nautilus/live/flatten` (per `paper-session-control`) regardless of the currently selected mode selector value, as long as a session is running. The button MUST be reachable without navigating away from the current view and MUST NOT require any confirmation step beyond a single click (safety action, not a trading action).

#### Scenario: Flatten-all button visible while a session runs

- GIVEN a session (any mode) is running
- WHEN the operator views the cockpit
- THEN the "Flatten All" button is visible and enabled

#### Scenario: Flatten-all button click triggers the endpoint immediately

- GIVEN a session is running with an open position
- WHEN the operator clicks "Flatten All"
- THEN `POST /api/nautilus/live/flatten` is called immediately with no intermediate confirmation dialog
- AND the UI shows an acknowledgement (e.g. toast) that the flatten signal was sent

#### Scenario: Flatten-all button disabled when no session is running

- GIVEN no session is running
- WHEN the operator views the cockpit
- THEN the "Flatten All" button is disabled (or hidden) — nothing to flatten

---

### Requirement: Risk-Limit Config and ExecutionGate/Account/Connection Status Panels

The cockpit MUST render read-only panels sourced from `GET /api/nautilus/live/gate-status`, `GET /api/nautilus/live/account-status`, and the existing connection/session status surface:
- **Gate live-status panel**: `enabled`, `dry_run`, `max_position_usdt`, `max_daily_loss_usdt`, `allowed_symbols`, `max_leverage`, and kill-switch tripped state.
- **Account/balance panel**: current balance/equity snapshot from the exec client.
- **Connection panel**: freshness/heartbeat indicator, consistent with existing `DataAgeBadge` conventions.

These panels MUST update on the existing WS/polling cadence and MUST NOT expose any control that mutates gate state directly (mutation only happens via CLI arming or the flatten-all action).

#### Scenario: Gate panel reflects tripped kill switch

- GIVEN the running session's gate has kill-switch-tripped (`enabled=False` after a daily-loss breach)
- WHEN the operator views the gate live-status panel
- THEN the panel shows `enabled: false` and a "kill switch tripped" indicator

#### Scenario: Account panel shows current balance

- GIVEN a running session with an active exec client
- WHEN the operator views the account/balance panel
- THEN the displayed balance/equity matches the value returned by `/api/nautilus/live/account-status`

#### Scenario: Status panels contain no mutating controls

- GIVEN any of the three status panels
- WHEN the operator interacts with the panel
- THEN no input, toggle, or button in the panel issues a request that changes gate `enabled`/`dry_run` state or arms mainnet execution
