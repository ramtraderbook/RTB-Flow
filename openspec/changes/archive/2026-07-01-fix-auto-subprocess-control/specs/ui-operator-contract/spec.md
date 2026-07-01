# Delta for UI Operator Contract

## ADDED Requirements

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
