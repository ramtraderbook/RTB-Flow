# Campaign library execution

`execute_library` composes the existing library step and campaign driver. It requires an existing database, explicit linked identities, staging/results paths, authored examples, a full-day IS smoke window, per-process run and cleanup budgets, a caller clock, and `max_steps`. The returned status describes progress or a stop; it is not a promotion decision. No approval is supplied by this service. Parameter approval remains an operator checkpoint, including when the approved JSON is `{}` and its timestamp is zero. YAMLs without a top-level `parameters` mapping cannot prove parameter derivation from YAML.

Smoke and semantic examples use fresh replay namespaces; tests with injected runners are not financial evidence. Post-mint processing delegates to `CampaignDriver`, including its one-look OOS authority, and stops no later than `APPROVED_FOR_PAPER`; it does not execute paper, testnet or real trading. Existing WFO verdict exit/report contracts remain unchanged. Default `StageInputs` result roots are redirected to the explicit `results_root`; explicitly supplied artifact paths remain existing driver inputs and are not represented as freshly generated. Callers must provide trustworthy appropriately bound evidence; absent external scenario/latency evidence is not manufactured.

Durable stage runs arbitrate cross-process ownership for spawning stages; JobManager ownership itself remains local. Process budgets and the step count are not a global wall-clock deadline. Cleanup uncertainty remains failure. The current implementation repeats the library runner's deterministic staging-name derivation; both implementations currently match, but a future change could drift. The service, public CLI run/resume path, read-only API, and Campaigns UI each have isolated verification. The UI also has synthetic browser checks at desktop and mobile widths. The composed seam is covered by `test_campaign_cli_api_composed.py`: the public CLI imports a YAML, creates the campaign, runs one step and resumes with a second call, and the read API then serves executions, pages, results, library, the byte-exact YAML export and the candidate reports from the same owned database. It runs no Replay and reaches only `STATIC_VALIDATED`, so it proves that the terminal workflow and the read views agree, not a full pipeline run or a financial result. Delivery readiness remains separate from these proofs.

Integration checks now exercise the service with the real driver/OOS gate and real bounded Windows processes. Synthetic prerequisites are seeded through the public store CAS; this is not a full financial pipeline run. Missing OOS evidence leaves the look unconsumed; a valid bound receipt consumes it once, and resume does not repeat it. Missing scenario/latency evidence returns `INCONCLUSIVE` and stops the service. Process completion alone is insufficient: exit zero without a report is a completed job but a blocked gate; report-producing nonzero exits retain the existing gate-specific semantics. Cancellation observes actual synthetic leaf death; an injected cleanup uncertainty remains an error without repeating native termination.

## Web console

`POST /api/campaigns/{campaign_id}/candidates/{candidate_id}/run` starts or resumes a linked candidate and returns 202 with `job_id`. Supply `max_steps` (1–20), positive `run_timeout_s` (at most 86400), `cleanup_timeout_s` (at most 3600), `staging_root`, `examples`, `smoke_from` and `smoke_to` (ordered ISO dates); `actor` defaults to `web-operator`. Optional stage evidence paths use the CLI names with underscores. All supplied paths must resolve inside the configured results root. All campaign mutations require `X-RTB-Campaign-Action: 1` and `Content-Type: application/json` with a JSON object body; freeze requires `{}`. If `Origin` is present it must match the Lab CORS allowlist (`http://localhost:5173`, `http://127.0.0.1:5173`, `http://localhost:3000`). When configured, `RTB_LIVE_API_TOKEN` is required via `X-RTB-Live-Token` or Bearer; otherwise the socket peer and Host must both be loopback (localhost, 127.0.0.1 or ::1). Lab disables proxy-header rewriting. Reads need no token.

The CLI owns all process deadlines; the web runner passes `run_timeout_s` and `cleanup_timeout_s` unchanged as per-process budgets. The outer Windows job provides containment, not a practical invocation deadline: its API requires a finite timeout, so it uses a sentinel of `1e100` seconds. Its cleanup budget is `cleanup_timeout_s + 60` seconds. The web job dies with the Lab process via kill-on-close. Supply optional `dsr_min` (finite probability 0–1) and `sensitivity_n_trials` (integer at least 2) for sensitivity, matching the CLI. Path validation rejects links and reparse points in supplied paths and directory trees, with a 100,000-entry inspection limit. Inputs must remain unchanged after validation; this check does not protect against concurrent filesystem replacement.

`GET /api/campaigns/jobs/{job_id}` and `GET /api/campaigns/jobs?campaign_id=ID` expose the in-memory job registry. Only one job per campaign/candidate can run in this process (409 otherwise). Status is queued, running, done, error or timeout; exit codes are retained verbatim: 0 means invocation returned, 2 error, 3 busy, 4 preflight blocked. The last stdout JSON object is the result; logs live under `results/campaign_web_jobs/`. Web job history disappears on restart; durable stage runs remain the authority. Release-run, release-screening, paper, testnet and real execution are not exposed by this console.

## Read-only preflight

`run_campaign.py preflight --db PATH --campaign-id ID --candidate-id ID [--stage cribado|replay|wfo|sensitivity|scenarios|latency|oos|approved_for_paper]` prints a JSON readiness report, exiting 0 when ready or 4 when blocked. IS aggTrades coverage is required for spawning IS stages; Cribado also requires a compatible cache and rejects SCREENING-only strategies. Depth requires fresh Replay Nautilus and remains non-promotable. OI under-seeding and an absent funding table are advisory. Unknown blocking checks fail closed. Cache build commands are informational; preflight never builds. OOS coverage is deferred to the one-look gate and no OOS dates are revealed.

`run` performs preflight once before its first post-mint spawning IS stage and returns `PREFLIGHT_BLOCKED` with the report and exit 4 if blocked; it does not create a stage-run or spawn that stage. There is no skip flag.

## Durable stage runs

Runs are SPAWNING, RUNNING, COMPLETE, FAILED, RELEASED or ABANDONED. Claims report `acquired`, `in_progress`, `spawn_ambiguous`, `orphan_child_running`, `deadline_exceeded`, `identity_unknown` or `already_complete`. Lease expiry alone never reclaims work: recovery requires proof that both owner and recorded child identities are gone. A dead owner during SPAWNING remains ambiguous; a live orphan or unknown identity blocks retry. Windows identity probing is psutil-free. PASS/FAIL finish COMPLETE; INCONCLUSIVE/ENGINE_ERROR finish FAILED and are retryable. BUSY returns exit 3. On cancellation or an uncaught exception, a spawned job is disposed only after its manager confirms tree cleanup: confirmed cleanup marks FAILED, while uncertainty marks `cleanup_unconfirmed`. Death of the recorded wrapper alone is not proof that its payload tree is gone. The default JobManager only terminates the immediate process, so its `cancelled` status is not tree-cleanup confirmation; the bounded library manager explicitly declares that capability.

An unconfirmed cancellation cleanup marks owned active runs `cleanup_unconfirmed`, preventing automatic reclaim even if the recorded process identities later disappear. A bounded producer timeout is retryable only when tree cleanup was confirmed; cleanup uncertainty remains fail-closed. For JobManager jobs, relative output paths are recorded and read against the child process's project-root working directory, not the caller's working directory; absolute output paths retain their location. After owner and child death are proven, a valid matching output can be recovered without a second spawn.

Inspect with `run_campaign.py jobs --db PATH [--candidate-id ID]`; heartbeat age uses the script's wall clock. After independently confirming no child remains, use `run_campaign.py release-run --db PATH --run-id ID --confirm-no-child`. Release requires a proven dead owner and records the operator assertion; refusal exits 2. The driver defaults to the frozen caller timestamp; a caller can inject a wall clock for advancing heartbeat and deadline timestamps.

## Verification scope

The existing focused modules are `test_campaign_run_cli.py`, `test_campaign_library_execution_integration.py`, and `test_campaign_read_api.py` under `backend_nautilus/tests/`. Run them only with the Nautilus environment, frozen source, isolated HOME/cwd/temp paths and owned temporary databases/artifacts, with pytest plugin autoload disabled, `--noconftest` and `-p no:cacheprovider`. Do not use the shared/default database or productive Replay as a verification shortcut. Those tests cover their respective boundaries; `test_campaign_cli_api_composed.py` covers the seam between them and runs under the same isolation rules.

For presentation and read-only endpoint contracts, see [Campaigns views](CAMPAIGN_READ_VIEWS.md), [execution/results API](CAMPAIGN_EXECUTIONS_API.md), and [library/export API](CAMPAIGN_LIBRARY_API.md).

## Strategy approval admission and resume

The separate `run_codex_strategy_approval.py start` requires an existing Campaign candidate in the same database with the exact YAML hash; missing or mismatched bindings exit 2 without an operation, receipt or staged file. Its `resume` returns committed terminal receipts unchanged, asks for `approve` when awaiting the owner, and reports `BLOCKED` when stage plan, producer, input binding and artifact path are unavailable. It does not launch work or claim progress.

## Start or resume from the CLI

Use the Nautilus Python environment and an existing linked candidate. Repeating the same command resumes its persisted state; it does not create another candidate or approve parameters.

```bash
"$NAUTILUS_PYTHON" -B scripts/run_campaign.py run \
  --db "$CAMPAIGN_DB" --config-id "$CONFIG_ID" \
  --campaign-id "$CAMPAIGN_ID" --candidate-id "$CANDIDATE_ID" \
  --staging-root "$STAGING_ROOT" --results-root "$RESULTS_ROOT" \
  --examples "$EXAMPLES_JSON" --smoke-from "$IS_FROM" --smoke-to "$IS_TO" \
  --run-timeout-s "$RUN_TIMEOUT_S" --cleanup-timeout-s "$CLEANUP_TIMEOUT_S" \
  --max-steps "$MAX_STEPS" --actor "$ACTOR" --ts-ms "$NOW_MS"
```

Paths resolve from the invocation directory before entering the service. Smoke dates are inclusive full UTC dates (`YYYY-MM-DD`) inside IS; authored semantic examples retain their half-open windows. `--ts-ms` is the explicit metadata timestamp reused for this bounded invocation, not exchange sim-time. Supply a current timestamp when resuming. `--actor` is a label, not authenticated-human proof.

Optional existing evidence: `--cribado-results-dir`, `--replay-results-dir`, `--oos-results-dir`, `--wfo-json-path`, `--robustness-json-path`, `--scenarios-results-root`, and `--latency-results-root`. These inputs are not represented as newly generated or financially certified. Scenarios/latency default to the explicit results root; absent evidence stops rather than being manufactured. Warning/caution acceptance remains off.

For sensitivity, provide the actual `--sensitivity-n-trials` when a new robustness run needs it, and an explicitly chosen `--dsr-min` probability in `[0,1]`. No trial count or financial threshold is invented; missing required stage configuration still refuses. NaN/infinite/out-of-range thresholds and nonpositive trial counts are rejected before effects.

Exit `0` means an invocation returned progress JSON, **not** that the strategy passed: inspect `status` and `state`, including `BLOCKED` and `AWAITING_APPROVAL`. Invocation/configuration errors retain exit `2` and stderr. Parameter approval remains the separate `approve-parameters` operator command; `run` never supplies it and never executes paper/testnet/real trading. Process budgets plus `max_steps` are not a global wall-clock deadline.

## Timeouts and identities

When the semantic step exceeds `--run-timeout-s`, `run` returns `BLOCKED` with `error: "step timed out"` and persists no gate attempt; repeat the command to retry. A smoke replay that exceeds the budget is recorded as a smoke `ENGINE_ERROR` attempt with reason `smoke replay timed out`, and `run` returns `BLOCKED`. Timeout errors never repeat the command line, because that line can carry a reserved window as `--from/--to`: bounded jobs store `Subprocess timed out after N seconds`, and an unconfirmed cleanup caused by an expired wait reads `owned process cleanup unconfirmed: process did not exit within the cleanup budget`.

`import-yaml` rejects a brief whose `timeframe` is not non-blank text (`invalid brief`) before opening the database; an unsupported `symbol` was already refused. `create` rejects campaign or candidate IDs that contain `/` or `\\`, or that are `.` or `..` (`invalid campaign or candidate identity`): the per-candidate report routes cannot address them.
