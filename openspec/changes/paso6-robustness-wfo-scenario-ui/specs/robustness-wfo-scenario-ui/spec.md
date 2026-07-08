# Robustness WFO + Scenario UI Specification

## Purpose

Feed + surfacing contract for the Paso 6B (WFO) and Paso 6C (Scenario)
robustness reports. Their math and CLI producers already exist; what is missing
is (1) an HTTP feed so the frontend can fetch them, and (2) three components that
render them, including the advisory `promotion_gate`. No new robustness metric is
defined here — the `WfoReport` (`familia_b_wfo/4`) and `ScenarioReport`
(`scenarios/2`) contracts are consumed as-is.

---

## Requirements

### Requirement: WFO HTTP Feed

The system MUST expose `POST /api/robustness/wfo/run`,
`GET /api/robustness/wfo/status/{job_id}`, and
`GET /api/robustness/wfo/result/{job_id}`, spawning `scripts/run_wfo_nautilus.py`
as a subprocess and serving the emitted `WfoReport` JSON. The lifecycle shape
MUST mirror the Familia A router: `/run` returns `{job_id, status:"running"}`,
`/status` returns `{job_id, status: running|done|error, returncode?, error?}`,
`/result` returns the parsed report and MUST 404 until the job is `done`.

#### Scenario: WFO run returns a job handle

- GIVEN a valid body with `strategy`, `from`, `to`
- WHEN `POST /api/robustness/wfo/run` is called
- THEN it returns `{job_id, status: "running"}` and spawns the WFO CLI subprocess

#### Scenario: WFO result is withheld until done

- GIVEN a WFO job whose subprocess is still running
- WHEN `GET /api/robustness/wfo/result/{job_id}` is called
- THEN it returns 404 with a "poll /status first" detail
- AND once the job is `done` the same call returns the parsed `WfoReport` JSON

#### Scenario: Missing required field is rejected

- GIVEN a body missing `strategy` (or `from`/`to`)
- WHEN `POST /api/robustness/wfo/run` is called
- THEN it returns HTTP 422 and no subprocess is spawned

### Requirement: Scenario HTTP Feed

The system MUST expose `POST /api/robustness/scenarios/run`,
`GET /api/robustness/scenarios/status/{job_id}`, and
`GET /api/robustness/scenarios/result/{job_id}`, spawning
`scripts/run_scenarios_nautilus.py` and serving the emitted `ScenarioReport`
JSON (which carries `promotion_gate`). The lifecycle shape MUST match the WFO
feed and the Familia A router.

#### Scenario: Scenario result carries the promotion gate

- GIVEN a completed scenario job
- WHEN `GET /api/robustness/scenarios/result/{job_id}` is called
- THEN it returns the parsed `ScenarioReport` including
  `promotion_gate`, `passed_count`, `failed_count`, and `scenarios[]`

### Requirement: Fidelity — No Cribado Cache in the WFO/Scenario Feed

WFO and Scenario runs validate strategy PnL and therefore MUST execute as fresh
Replay Nautilus (`nautilus_trade_fill`, `SimulatedExchange` fills). The
endpoints MUST NOT introduce any Cribado cache flag into the subprocess command.
This mirrors CLAUDE.md "Cribado NUNCA para PnL/WR" and the CLI scripts' own
rejection of `--use-nautilus-cache`.

#### Scenario: Built command carries no cache flag

- GIVEN the endpoint assembles the subprocess `cmd` for a run
- WHEN the `cmd` list is inspected
- THEN it contains NO `--use-nautilus-cache` (nor any other Cribado cache token)
- AND a test asserts this for both the WFO and Scenario feeds

### Requirement: Results-Root Path Scoping and Job Hygiene

The WFO and Scenario feeds MUST reuse the hardened subprocess-worker semantics of
the Familia A router: per-job output filenames written under a scratch directory
inside the configured results root, TOCTOU-safe resolved paths, background-watcher
task anchoring, and pruning that also deletes orphaned output/log files. Both
feeds SHOULD share one helper rather than re-deriving these guarantees.

#### Scenario: Two concurrent jobs do not collide

- GIVEN two runs launched against the same strategy/window
- WHEN each poll `/result/{job_id}`
- THEN each receives its OWN report (distinct per-`job_id` output file)

### Requirement: WFO Folds Table Rendering

`WfoFoldsTable.tsx` MUST render each `WfoReport.folds[]` row with `fold_id`,
`is_window`/`oos_window`, key IS and OOS metrics (`total_pnl_pct`,
`sharpe_ratio`, `win_rate`, `max_drawdown_pct`), `decay_pct`, and per-fold
`dsr`, plus a report-level verdict badge (`PASS`/`WARNING`/`FAIL`) and a summary
of `median_decay_pct` and `oos_profitable_count`. The component MUST render the
report's `verdict` verbatim (it MUST NOT recompute it). All fields MUST be
null-safe (null/NaN → `—`), and numbers MUST use the European format.

#### Scenario: Verdict is rendered from the report

- GIVEN a `WfoReport` with `verdict: "WARNING"`
- WHEN `WfoFoldsTable` renders
- THEN a WARNING badge is shown using `VERDICT_COLORS` (not a recomputed value)

#### Scenario: Null metric renders a dash

- GIVEN a fold whose `oos_metrics.sharpe_ratio` is null
- WHEN the row renders
- THEN the cell shows `—`, never `"null"`

### Requirement: Client-Side Param-Sensitivity Heatmap

`SensitivityHeatmap.tsx` MUST derive a param-stability view CLIENT-SIDE from
`WfoReport.folds[].candidate_params` (and/or chosen `params`), one row per
parameter (a 1D grid), coloring each param by how tightly its chosen value
clusters across folds/trials (e.g. coefficient of variation → color scale). It
MUST NOT be a what-if cross-product. When `candidate_params` is empty/absent
across all folds (fixed-param run), it MUST show an honest empty-state instead of
a misleading blank/zero grid.

#### Scenario: Stable param reads green, unstable reads red

- GIVEN a param whose chosen value is nearly constant across folds
- WHEN the heatmap renders
- THEN that param's cell reads as stable (green end of the scale)
- AND a param with high across-fold dispersion reads as unstable (red end)

#### Scenario: Fixed-param run shows an empty-state

- GIVEN every fold has empty `candidate_params`
- WHEN `SensitivityHeatmap` renders
- THEN it shows a "no param search — fixed params" empty-state and no grid

### Requirement: Scenario Stress Table with Advisory Promotion Gate

`ScenarioStressTable.tsx` MUST render each `ScenarioReport.scenarios[]` row with
`name`, `fees_multiplier`, `slippage_multiplier`, `retention_pct`,
`degradation_pct`, `sign_flipped`, and `passed`, plus a header badge showing
`promotion_gate` (`ROBUST`/`CAUTION`/`REJECT`/`INCONCLUSIVE`) with
`passed_count`/`failed_count`. The `promotion_gate` MUST be surfaced as a
read-only PRE-PAPER ADVISORY with an interpretation line — it MUST NOT trigger
any server-side or client-side promotion-blocking behavior.

#### Scenario: Gate is advisory, not enforcing

- GIVEN a `ScenarioReport` with `promotion_gate: "REJECT"`
- WHEN `ScenarioStressTable` renders
- THEN a REJECT advisory badge + interpretation line is shown
- AND no promotion/paper/testnet action is blocked or disabled by the component

#### Scenario: Inconclusive gate uses a neutral color

- GIVEN `promotion_gate: "INCONCLUSIVE"` (non-positive baseline or no trades)
- WHEN the badge renders
- THEN it uses the neutral `INCONCLUSIVE` color from `VERDICT_COLORS`
  (deliberately NOT red — "can't tell", not "rejected")

### Requirement: RobustnessPanel Tab Switch Preserving Familia A

`RobustnessPanel.tsx` MUST present a tab switch (Familia A | WFO | Scenarios),
each tab owning its own launch form and poll loop that mirrors the existing
Familia A fetch/poll state-machine. The existing Familia A tab MUST retain its
current behavior unchanged.

#### Scenario: Familia A behavior is unchanged

- GIVEN the Familia A tab
- WHEN a run is launched and polled
- THEN it behaves exactly as before this change (regression test green)

#### Scenario: Switching tabs mounts the right feed

- GIVEN the panel is on the WFO tab
- WHEN the user switches to the Scenarios tab
- THEN the Scenario launch form + poll loop is shown, targeting
  `/api/robustness/scenarios/*`
