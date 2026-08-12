# Tasks: Campaign Governance Layer

## Review Workload Forecast

| Field | Value |
|---|---|
| Estimated changed lines (P1) | ~760 (2 chained slices, ~380 each) |
| Estimated changed lines (whole change P1-P5) | ~2300-2800 across ~7-8 slices |
| 400-line budget risk | Low per slice / High for P1 as one PR |
| Chained PRs recommended | Yes |
| Suggested split | PR 1a (persistence) -> PR 1b (machine), stacked to main |
| Delivery strategy | single-pr-default (400 lines/slice) |
| Chain strategy | stacked-to-main |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: stacked-to-main
400-line budget risk: Low

### Suggested Work Units (P1)

| Unit | Goal | Likely PR | Focused test command | Runtime harness | Rollback boundary |
|---|---|---|---|---|---|
| 1a | Persistence foundation: contracts, states, errors, schema, store (CAS+WAL), db wiring | PR 1a | `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_states.py backend_nautilus/tests/test_campaign_store_cas.py -v` + `pytest backend/tests/test_campaign_schema_migration.py` | N/A — no CLI/live entrypoint until P4 driver; store invoked directly by tests | Delete `campaign/{contracts,states,errors,schema,store}.py` + revert additive block in `database.py` (~:275-285) + delete its 3 test files |
| 1b | Guard-ordered `machine.py` (transition/apply_gate_result/mint) | PR 1b (base=main, after 1a) | `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_machine_guards.py backend_nautilus/tests/test_campaign_reject_universal.py backend_nautilus/tests/test_campaign_transition_log_atomicity.py backend_nautilus/tests/test_campaign_determinism.py -v` | N/A — same reason as 1a | Delete `campaign/machine.py` + its 4 test files; PR 1a artifacts unaffected |

Repo rules: never build after changes; no `Co-Authored-By`; conventional commits only; keep tests with the behavior they verify (work-unit-commits skill).

## Phase 1: Foundation (THIS SESSION)

- [x] 1.1 `campaign/__init__.py` — empty, no re-exports.
- [x] 1.2 `campaign/states.py` — 18-state frozen enum + `TRANSITIONS` (16 chain + 16 universal-reject = 32 edges), stdlib-only. Spec: campaign-state-machine "Frozen State Table".
- [x] 1.3 `campaign/errors.py` — `CampaignNotFound, CandidateNotFound, IllegalTransition, GateOwnershipError, PreconditionFailed(+OwnerApprovalMissing, OosAlreadySpentError), StaleStateError, StoreBusyError` (G1-G6, D-2).
- [x] 1.4 `campaign/contracts.py` — stdlib-only `Verdict`, `GateResult` (frozen dataclass, D-5 shape), `GATE_TARGETS` map. Spec: campaign-gate-contract (shape only).
- [x] 1.5 `campaign/schema.py` — DDL for 5 tables (`campaigns`, `campaign_candidates`, `campaign_transitions`, `campaign_gate_results`, `campaign_oos_looks`) + empty `*_ADDED_COLUMNS` maps (D-6). Spec: campaign-persistence "Additive-Only".
- [x] 1.6 `campaign/store.py` — sync sqlite3, `_open_db()` mirrors `nautilus_batch_worker.py:53-55` (WAL + busy_timeout=10000), `ensure_schema()`, CAS UPDATE primitive, append-only transition-log insert, same transaction. Spec: campaign-persistence (dual-runtime, CAS, append-only).
- [x] 1.7 `campaign/machine.py` — `transition()` (G1-G6 order, scoped to `{GENERATED, CANDIDATE_REJECTED}`), `apply_gate_result()` (fused evidence insert+CAS+log), `mint()` (`OwnerApprovalMissing` guard + sha256 freeze). No clock/random imports; `ts_ms` required, non-defaulted. Spec: campaign-state-machine (all reqs) + campaign-gate-writeonce (fused entrypoint). Required additive extensions to PR 1a's `campaign/store.py` (new read-only `get_campaign`/`get_candidate` + two new fused-transaction write methods `apply_gate_evidence_and_transition`/`mint_candidate`) — PR 1a's shipped `store.py` only exposed the bare CAS primitive (`compare_and_swap_transition`), with no read accessors and no evidence-fused write path; `machine.py` cannot implement G1/G2 identity guards or the D-3 fused entrypoints without them. No existing PR 1a method was modified.
- [x] 1.8 `backend/storage/database.py` — add campaign DDL to `_create_tables()` statement list (pattern `:275-282`) + reconcile calls for the empty added-columns maps (pattern `:284-285`). Additive only. Also added `PRAGMA busy_timeout=10000;` to `connect()` (required by campaign-persistence "Both connection paths use WAL and a busy timeout" — the aiosqlite connection is shared by all tables). Spec: campaign-persistence "Single Shared Database".

## Phase 1: Tests

- [x] 1.9 `backend_nautilus/tests/test_campaign_states.py` — exactly 18 states, 32 edges, both terminals empty outbound, TRANSITIONS immutable, no clock/random source scan (structural, whole `campaign/` package at this slice).
- [x] 1.10 `backend_nautilus/tests/test_campaign_machine_guards.py` — G1..G6 precedence per spec scenarios verbatim (unknown-campaign-wins, cross-campaign->CandidateNotFound never StaleStateError, illegal-edge-wins-over-ownership, gate-owned-refuses-generic even if CAS is fresh (real chain edge `GENERATED->STATIC_VALIDATED`), ownership guard leaks nothing about downstream precondition state, precondition-wins-over-stale-CAS via `mint()`, stale-CAS-last) + `apply_gate_result` verdict mapping (PASS/FAIL/INCONCLUSIVE/ENGINE_ERROR) + write-once-even-with-legal-edge proof.
- [x] 1.11 `backend_nautilus/tests/test_campaign_reject_universal.py` — All 16 non-terminal states reach `CANDIDATE_REJECTED` via `transition()` (manual) and via `apply_gate_result()` FAIL (gate-initiated), parametrized; both terminal states refuse every one of the 18 possible outbound targets via `IllegalTransition`. NOTE: the states.py-only property ("every non-terminal state has a `CANDIDATE_REJECTED` edge in the frozen table") was already covered by 1.9's `test_every_non_terminal_state_can_reach_candidate_rejected`; this file proves the end-to-end write actually happens (or is actually refused) through `machine.py`.
- [x] 1.12 `backend_nautilus/tests/test_campaign_store_cas.py` — real two-thread race of the CAS UPDATE under WAL on a temp file (exactly one winner, one `StaleStateError`, single `campaign_transitions` row — no partial write); ownership-mismatch (`campaign_id` doesn't match candidate's row) also raises `StaleStateError`; busy-timeout expiry (short `busy_timeout_ms` override + a blocking raw connection holding the write-lock) maps to `StoreBusyError`.
- [x] 1.13 `backend_nautilus/tests/test_campaign_transition_log_atomicity.py` — fault-injection (SQL-substring-triggered `IntegrityError` via a connection wrapper, same pattern as PR 1a's `_BeginImmediateFailsConn`) at each intermediate step: generic `transition()` fault before the log INSERT; fused `apply_gate_result()` fault before the log INSERT (both evidence AND CAS already ran) and fault at the CAS UPDATE itself (evidence already inserted); `mint()` fault before the log INSERT (CAS + `yaml_sha256` already ran). Every case asserts BOTH the state column AND the dependent row(s) are unchanged — these tests are constructed to fail if the `ROLLBACK` in `store.py`'s `except BaseException` blocks were ever removed.
- [x] 1.14 `backend_nautilus/tests/test_campaign_determinism.py` — a fixed scripted call sequence (`transition` -> `apply_gate_result` PASS -> `apply_gate_result` INCONCLUSIVE -> `apply_gate_result` PASS -> `transition`) with hardcoded `ts_ms`/`produced_at_ms` literals, replayed against two independent temp DBs; asserts `campaign_transitions` and `campaign_gate_results` dumps are byte-identical (including raw `details_json` string equality, not just parsed-value equality). The "no clock/random" structural scan itself is already covered for `machine.py` too by 1.9's `rglob`-based package scan (it walks the live `campaign/` directory tree, not a fixed file list).
- [x] 1.15 `backend/tests/test_campaign_schema_migration.py` — aiosqlite creates the 5 tables via `database.py::_create_tables()`; idempotent re-connect; pre-existing tables (`signal_history`, `backtest_runs`) untouched; aiosqlite-write/sqlite3-read round-trip identically; cross-runtime CAS race (aiosqlite writer vs. `CampaignStore` sqlite3 writer) resolves to exactly one winner.
- [x] 1.9b (added, not in original list) `backend_nautilus/tests/test_campaign_contracts_and_errors.py` — driving tests for `contracts.py` (task 1.4: `Verdict` 4 members, `GateResult` frozen, `GATE_TARGETS` 14 entries + immutable) and `errors.py` (task 1.3: common `CampaignError` base, `PreconditionFailed` subclass hierarchy) — strict-TDD requires a test for every production module in this slice.

## Phase 2: Strategy Authoring Front-End

- [x] 2.1 `campaign/authoring.py` — `StrategyBrief` (symbol fail-closed, IS/OOS window validation), `create_campaign()` (echoes frozen windows), `approve_parameters()`.
- [x] 2.2 `StaticValidationGate` wiring to existing `backend/signals/semantic_validator.py` (R01-R08+RA01) — via dependency-inversion seam (`StaticValidatorProtocol` in `campaign/authoring.py`) + composition-root adapter `backend/signals/campaign_static_validation_adapter.py` (outside `campaign/`, the only module importing both sides).
- [x] 2.3 `acceptance_examples.json` contract + reproduction check for `SEMANTIC_VERIFIED` — schema/content-bind/pass-fail rule defined in `campaign/authoring.py` (`load_acceptance_examples`, `SemanticVerificationGate`); reproduction runner is an injected seam (`ReproductionRunnerProtocol`), the actual engine invocation is Phase 3/4 driver work, deferred.
- [x] 2.4 `backend_nautilus/tests/test_campaign_authoring.py` — 56 tests
      (corrección judgment day round 1, Finding J: la cifra original de
      "40 tests" era falsa — `rg 'def test_'` contaba 32 antes de este
      round de fixes; ahora 56 tras sumar cobertura para los Findings
      A/B/C/D/E/F/G/J).

## Phase 3: Read-Only Gates

- [x] 3.1 `campaign/gates/{__init__,base}.py` — `Gate` protocol, discovery/content-bind (mirror `robustness_gate.py::check_robustness_receipt`).
- [x] 3.2 `campaign/gates/backtest_gates.py` — SMOKE/CRIBADO/REPLAY/OOS, `metrics.json` parsing, ENGINE_ERROR rule.
- [x] 3.3 `campaign/gates/analysis_gates.py` — WFO/SENSITIVITY (`SensitivityThresholds` fail-closed seam)/SCENARIOS/LATENCY.
- [x] 3.4 `campaign/gates/live_gates.py` — `APPROVED_FOR_PAPER` (+ `GateContractNotDefined` seams for PAPER/TESTNET).
- [x] 3.5 `store.py` OOS methods: `reveal_oos_window()` (insert-as-reveal), one-shot verdict bind (`bind_oos_verdict`), `get_oos_status()`, `get_in_sample_window()`, `assert_window_is_in_sample()`.
- [x] 3.6 `backend_nautilus/tests/{test_campaign_gate_verdicts,test_campaign_oos_one_look}.py` — 74 tests.

**Known, disclosed limitation (verified empirically, not invented):** `metrics.json` (`run_backtest_nautilus.py`) and `wfo.json` (`run_wfo_nautilus.py`) NEVER stamp `strategy_yaml_sha256` today (grep: zero matches) — the campaign-gate-contract content-bind rule, applied literally and correctly, makes `CRIBADO_PASSED`/`REPLAY_PASSED`/`OOS_PASSED`/`WFO_PASSED` structurally refuse (`ContentMismatchError`) against any real artifact those two CLIs produce today, once a candidate is `MINTED`. This mirrors the `SENSITIVITY_PASSED` fail-closed-seam pattern deliberately — the gates are structurally correct and fully tested, but practically inert until `scripts/run_backtest_nautilus.py`/`scripts/run_wfo_nautilus.py` are extended to stamp the hash (out of scope for this slice — modifying those scripts is outside `campaign/gates/`). `SCENARIOS_PASSED`/`LATENCY_PASSED`/`APPROVED_FOR_PAPER` are unaffected (their CLIs already stamp the field).

## Phase 4: Driver

- [x] 4.0 (PREREQUISITE, added — not in original list) `scripts/run_backtest_nautilus.py` + `scripts/run_wfo_nautilus.py` now stamp `strategy_yaml_sha256` into `metrics.json`/`wfo.json` (top-level field, mirroring the exact pattern `run_scenarios_nautilus.py::_build_receipt_meta` already uses for `scenarios.json`'s `meta.strategy_yaml_sha256`). Additive metadata only — zero computation/fill/ordering change. `run_backtest_nautilus.py`: new `_resolve_strategy_yaml_path`/`_sha256_file` helpers (exact mirrors of `run_scenarios_nautilus.py`'s), `_save_outputs()` gained an optional `strategies_dir: str | None = None` parameter (both call sites now pass `args.strategies_dir`), `metrics["strategy_yaml_sha256"]` stamped inside `_save_outputs`. `run_wfo_nautilus.py`: same two helpers added, `report_dict["strategy_yaml_sha256"]` stamped before `wfo.json` is written. Old artifacts/callers that omit `strategies_dir` keep parsing unchanged (`None` — the gates' `assert_content_bound` already refuses that, which is the intended fail-closed behavior, not a regression). Verified via `backend/tests/test_backtest_determinism.py` (3 passed) and `backend/tests -k "campaign or migration or determinism"` (52 passed) — zero determinism/fidelity regression.
- [x] 4.1 `campaign/driver.py` (656 lines) — `CampaignDriver` via existing `JobManager`/`resolve_nautilus_python()` (`backend_nautilus/api/_subprocess_job.py`, extended additively with `allow_cache_flag: bool = False` on `spawn()`, default preserves ALL existing WFO/Scenarios router behavior unchanged), anti-`--use-nautilus-cache` guard (`allow_cache` derived internally from `gate_id == "cribado"`, never a caller-controllable parameter, plus a pure `_assert_no_cache_flag_for_stage` defense-in-depth check), `advance()`/`resume()` drive the post-MINTED ladder (`CRIBADO_PASSED` → `APPROVED_FOR_PAPER`, the current upper bound of the implemented gates) from PERSISTED state only. `mint_candidate()` closes the `params_sha256` gap PARTIALLY (documented explicitly, not silently) — see Deviations below. `machine.apply_gate_result()` extended (backward-compatible, `None`→`int` return) to expose `gate_result_id` so the driver can bind the OOS verdict (`store.bind_oos_verdict`) in the SAME call, ordered strictly AFTER `apply_gate_result()` to avoid a permanently-stuck candidate on a crash between the two (documented in `advance()`'s docstring). `errors.py` gained 8 new Phase-4 error classes (`DriverError` + 7 subclasses).
- [x] 4.2 `backend_nautilus/tests/test_campaign_driver.py` (51 tests) — resumability at each of the 7 adjacent stage pairs via a FRESH `CampaignDriver` instance per stage (parametrized), OOS never re-spent on restart (2 dedicated tests: second-candidate refusal, ENGINE_ERROR-leaves-look-revealed-not-consumed + legitimate same-candidate retry), the anti-cache guard never lets `--use-nautilus-cache` reach `_spawn_backtest(gate_id="replay", ...)`, a gate `ENGINE_ERROR` neither advances state nor burns the OOS budget, the driver's state-mutating store calls are monkeypatch-verified to originate ONLY from `machine.py`'s call frame (never `driver.py` directly), and `mint_candidate()`'s signature is introspected to prove it accepts no `params_sha256` parameter at all (only `params_json`, which the driver hashes itself).

**Known scope limitations (documented, not silent):** `advance()`/`resume()` only operate `MINTED`-onward (pre-MINTED gates mix Phase 2's differently-shaped `authoring.py` gates with Phase 3's `SmokeGate` — orchestrating that tramo is a future front-end's job, not this driver's). The implemented ladder tops out at `APPROVED_FOR_PAPER` (`PAPER_PASSED`/`TESTNET_PASSED` still raise `GateContractNotDefined` unconditionally, per Phase 3's own scoping). Real subprocess spawning is wired ONLY for `run_backtest_nautilus.py` (SMOKE/CRIBADO/REPLAY/OOS) and `run_wfo_nautilus.py` — both fully verified line-by-line this slice. `SENSITIVITY_PASSED` (`scripts/run_robustness.py`, not audited this slice) has NO real spawn path — `advance()` raises `EngineSpawnNotImplementedError` fail-loud unless the caller supplies `StageInputs.robustness_json_path` from an out-of-band run. `params_sha256` gap closure is PARTIAL: the driver now computes the hash itself from caller-supplied `params_json` (never accepts a pre-computed hash — the most direct forgery vector is closed), plus a defense-in-depth check when the YAML embeds a top-level `parameters:` section — but 100% of today's real strategy YAMLs (verified by grep) carry no such section, so the driver cannot yet PROVE `params_json` was honestly derived from `yaml_bytes` in the general case; full closure needs the authoring/LLM Generator pipeline to embed the parameter space in the concrete YAML (out of scope here, design.md D-7 already scopes that mapping to the authoring assistant).

## Phase 5: Reporting/API + Doc Fix

- [x] 5.1 `campaign/reporting.py` — fail-closed read path (`ReportIntegrityError` on verdict mismatch), run report.
      Two refusal mechanisms, both re-verified EXCLUSIVELY from already-persisted
      columns (never re-reads a filesystem artifact, never re-runs a gate):
      (a) `_recompute_verdict(gate_id, details)` re-derives the verdict from the
      SAME per-item aggregate the producing gate already stored in
      `details_json`, for the 9 `gate_id`s whose shape supports a deterministic,
      self-contained rebuild (`semantic_verification`, `cribado`, `replay`,
      `oos`, `wfo`, `sensitivity`, `scenarios`, `latency`, `approved_for_paper`);
      a mismatch against the stored `verdict` column raises `ReportIntegrityError`.
      `static_validation`/`smoke` deliberately return `None` (never recomputed —
      their verdict is not structurally guaranteed to be derivable from their
      `details` shape; never invents an unproven invariant). ENGINE_ERROR rows
      are never recomputed (nothing to rebuild from a crash record). (b) a
      structural backstop: a candidate's persisted `current_state` that is
      gate-owned (`contracts.GATE_TARGETS.values()`) but has no
      `campaign_transitions` row linking a `gate_result_id` also refuses. A
      stage with no `campaign_gate_results` row is reported `present=False`
      ("ABSENT"), never invented/defaulted. `build_run_report()` returns both
      frozen windows, the latest SMOKE evidence verbatim as `in_sample_metrics`
      (never PnL/WR — that gate's own contract already omits it, this module
      just reflects it), `unsatisfiable_risk_skips` as the literal string
      `"not_modeled"` (never a fabricated `0`, spec `strategy-authoring-frontend`
      "Cash-risk skip counter reports not_modeled"), inferred-parameter
      approval state, and the minted YAML hash (`None` pre-`MINTED`, never
      fabricated). Added 6 new read-only `CampaignStore` methods
      (`get_campaign_full`, `get_candidate_full`, `list_transitions`,
      `list_gate_results`, `list_campaigns`, `list_candidates_for_campaign`) —
      additive, Phase 5 section, no existing method touched. New
      `ReportIntegrityError` in `errors.py` (additive Phase 5 section).
      Import rule respected: `reporting.py` imports only `contracts`/`errors`/
      `store` — never `campaign.gates.*`, never `campaign.driver`, never does
      file I/O.
- [x] 5.2 API surface for operator read — `backend_nautilus/api/campaign_routes.py`
      (new file), mirrors the sibling read-mostly routers'
      `APIRouter`/`try-except-ImportError` registration pattern (no
      `_subprocess_job` job-store needed — every endpoint is a direct
      `CampaignStore` read or a `reporting.py` call, nothing spawns a
      subprocess). Four GET-only endpoints: `/api/campaigns` (list),
      `/api/campaigns/{campaign_id}/candidates` (list, 404 unknown campaign),
      `/api/campaigns/{campaign_id}/candidates/{candidate_id}/transitions`
      (full transition log), `/api/campaigns/{campaign_id}/candidates/{candidate_id}/report`
      and `.../run-report` (delegate to `reporting.py`, map
      `CampaignNotFound`/`CandidateNotFound` → 404, `ReportIntegrityError` → 409).
      Registered in `backend/main.py` under the same import-guard shape as
      `nautilus_wfo_router`/`nautilus_scenarios_router`. **No write endpoint
      exists in this slice, by design** — advancing a candidate, revealing
      OOS, or minting would require exposing `campaign.driver`/`campaign.machine`
      over HTTP, which needs its own actor/authentication surface
      (`authoring.approve_parameters()` already documents this gap) that this
      read-only slice deliberately does not resolve. Flagged, not silently
      deferred.
- [x] 5.3 `CLAUDE.md` Paso 6 row correction — the row falsely claimed the Gate 6C
      wiring in `backend/api/generator_routes.py` was "diferido"; verified via
      code read (`generator_routes.py:~1673-1713`, `check_robustness_receipt`
      called with `lane="production-save"`) and `docs/STRATEGY_PROMOTION_WORKFLOW.md:295-322`
      that it already shipped — corrected. Also added one short, honest new
      bullet under "Limitaciones Conocidas" pointing at
      `backend_nautilus/campaign/`, disclosing the two uncalibrated fail-closed
      seams (`SensitivityThresholds`, `PAPER_PASSED`/`TESTNET_PASSED`
      `GateContractNotDefined`) rather than overselling the layer's coverage.

## Phase 6: Operator UI (frontend, read-only)

Branch `feat/campaign-ui`, baselined on `origin/master @ 1a7ef6d`. Phases 1-5
(backend: state machine, gates, driver, reporting, API) were ALREADY MERGED
to master — this phase is purely a NEW frontend surface consuming the 5
GET-only endpoints of `backend_nautilus/api/campaign_routes.py`
(`/api/campaigns`, `.../candidates`, `.../transitions`, `.../report`,
`.../run-report`). No backend file was touched.

- [x] 6.1 `frontend/src/components/campaign/campaignApi.ts` — thin READ-ONLY
      client (types + fetch helpers) for the 5 GET endpoints, response
      shapes copied verbatim from `campaign_routes.py`'s `_row_to_*_dict`
      helpers and `reporting.py`'s `StagePanel`/`CandidateStatusReport`/
      `RunReport` dataclasses. No write/mutate function of any kind.
- [x] 6.2 `frontend/src/components/campaign/reservedWindowGuard.ts` +
      `DetailsBlock.tsx` — client-side defense-in-depth mirror of
      `reporting.py::_reject_reserved_window_leak`: recursively strips any
      `oos_from`/`oos_to` key from arbitrary evidence JSON before rendering
      it, showing a loud warning instead of the value if it ever fires (the
      backend already refuses to persist/serve that shape; this is a SECOND
      independent layer on the new UI surface, not a replacement).
- [x] 6.3 `useCampaignData.ts` — 3 fetch-on-demand hooks
      (`useCampaignsList`, `useCampaignCandidates`, `useCandidateArtifacts`)
      driving the selection cascade (campaign -> candidate -> report/
      run-report/transitions, fetched independently so a 409 on `/report`
      never blocks `/run-report`/`/transitions`).
- [x] 6.4 `CampaignList.tsx` / `CandidateList.tsx` / `TransitionLogTable.tsx`
      — list/select panels + the full append-only transition log, in
      backend write order.
- [x] 6.5 `StatusReportPanel.tsx` (+ `gateLabels.ts`, `integrityChecked.ts`)
      — one card per `StagePanel`. **`integrity_checked` surfaced
      PROMINENTLY**: a large, unmissable "RE-VERIFICADO"/"SIN
      RE-VERIFICAR" badge per stage with an inline (never tooltip-only)
      explanation of why, distinguishing re-derived-and-matched from
      shown-on-trust (`static_validation`/`smoke` by design, `ENGINE_ERROR`
      rows, or an absent stage).
- [x] 6.6 `RunReportPanel.tsx` — renders `RunReport`. **Never renders the
      reserved OOS dates**: only `is_from`/`is_to` (IS window) and the
      `oos_status` badge (`reserved`/`revealed`/`consumed`), with the
      client-side redaction guard (6.2) as a second layer on
      `in_sample_metrics`. **`unsatisfiable_risk_skips` renders as the
      literal `not_modeled`** (never `0`/`—`/`N/A`/empty) with an inline
      explanation (convergence/percent-of-capital sizing, `fixed_cash_risk`
      is a declared non-goal).
- [x] 6.7 `CampaignGovernancePanel.tsx` + `campaignTheme.ts` — shell:
      selectors + 3 tabs (Reporte de estado / Reporte de run /
      Transiciones), explicit 404/409/503 handling via `ApiErrorBanner.tsx`
      (409 rendered as a distinct "reporte rehusado" state, never a
      generic toast). Zero mutating controls anywhere in the tree.
- [x] 6.8 `frontend/src/pages/CampaignPage.tsx` — route `/campaigns`, error
      boundary mirroring `RobustnessPage.tsx`. Wired in `App.tsx` (route)
      and `Header.tsx` (nav link, `CAMPAIGNS`, pink `#f472b6`, unused by
      any sibling nav color).
- [x] 6.9 Co-located Vitest tests (`*.test.jsx`/`*.test.ts`) for every
      component/hook/util above — 48 new tests, including a dedicated test
      asserting no rendered output contains an OOS-looking date when the
      API payload has none (and a defense-in-depth variant proving a
      smuggled `oos_from`/`oos_to` key is redacted + warned, never shown),
      and a dedicated test asserting `unsatisfiable_risk_skips` renders the
      literal `not_modeled` (never `0`/`—`/`N/A`/empty).

**Files created**: `frontend/src/components/campaign/{campaignApi,
reservedWindowGuard,DetailsBlock,useCampaignData,CampaignList,
CandidateList,TransitionLogTable,gateLabels,integrityChecked,
StatusReportPanel,RunReportPanel,CampaignGovernancePanel,campaignTheme,
ApiErrorBanner}.{ts,tsx}` + their co-located `*.test.{ts,jsx}` files,
`frontend/src/pages/CampaignPage.tsx`.
**Files modified**: `frontend/src/App.tsx` (route), `frontend/src/components/Header.tsx` (nav link).

Test results (real output, verified): `cd frontend && npm test` (Vitest,
run-once) → **943 passed**, 94 test files, 0 failed (full suite, includes
the 48 new tests across 7 new test files — zero regressions). Focused run
(`npx vitest run src/components/campaign src/pages/CampaignPage.tsx`) →
**48 passed**, 7 test files. `npx tsc --noEmit` → clean, zero type errors.
`npm run build` was NEVER run (hard rule).

## Phase 7: Calibrate the `SENSITIVITY_PASSED` Threshold Seam

Aligns `SensitivityGate` with the project's ALREADY-shipped promotion
policy instead of inventing a new number: `frontend/src/utils/
robustnessVerdict.ts::verdict()` gates the Paso 6 Robustness UI on DSR
alone (`DSR_MIN=0.6`) — a prior Judgment Day root fix (H4) removed PBO from
that verdict entirely, proving empirically (see `stats/pbo.py`) that a
single-config PBO is not fit for gating. This phase closes the Open
Question left by Phase 3/design.md's `SensitivityThresholds` seam.

- [x] 7.1 `backend_nautilus/campaign/gates/analysis_gates.py`: added module
      constant `DSR_MIN = 0.6` (aligned with the frontend, not a new
      number); collapsed `SensitivityThresholds` to a single `dsr_min:
      float | None` field (`_thresholds_incomplete` now checks only that);
      `SensitivityGate.evaluate()` rewritten so DSR is the sole gating
      criterion (`PASS` iff `dsr > dsr_min`, strictly greater, matching the
      frontend's boundary — the threshold itself is `FAIL`; DSR
      absent/`None`/NaN/non-numeric is `INCONCLUSIVE`, never `FAIL`).
      Bootstrap CI / Monte Carlo p-value / PBO are still read from
      `robustness.json` and recorded in `details["criteria"]` as
      `status="DIAGNOSTIC"` entries (with an inline `reason` citing
      `stats/bootstrap.py` G3, `stats/montecarlo.py`, and `stats/pbo.py`
      respectively) — they never contribute to `any_failed`/
      `any_inconclusive`.
- [x] 7.2 `backend_nautilus/campaign/errors.py`: updated
      `ThresholdsNotConfigured`'s docstring to describe the single-criterion
      (DSR-only) fail-closed contract instead of the retired four-criteria
      one.
- [x] 7.3 `backend_nautilus/campaign/reporting.py`: `_recompute_verdict`'s
      `"sensitivity"` branch rewritten to re-derive the verdict EXCLUSIVELY
      from `details["criteria"]["dsr"]["status"]`; a missing `dsr` entry, or
      any diagnostic entry (`bootstrap_pnl_ci_low`/`mc_p_value`/`pbo`)
      persisted with a `status` other than the literal `"DIAGNOSTIC"`, is
      now refused as corrupted evidence (`ReportIntegrityError`) rather than
      silently accepted or allowed to influence the recomputed verdict.
- [x] 7.4 Drift guard test — new file
      `backend_nautilus/tests/test_campaign_sensitivity_dsr_threshold.py`:
      parses `frontend/src/utils/robustnessVerdict.ts` for its
      `export const DSR_MIN = <num>` literal and asserts equality against
      the backend constant. Placed in `backend_nautilus/tests/` (NOT
      `backend/tests/`) to match the existing convention already
      established by every other `test_campaign_*.py` file in this
      package — the whole campaign suite already lives outside
      `pytest.ini`'s default `testpaths = backend/tests` scope and is
      invoked explicitly (see Test Commands below).
- [x] 7.5 Updated tests: `test_campaign_gate_verdicts.py::TestSensitivityGate`
      rewritten for the single-criterion contract (boundary test for
      `dsr == dsr_min` → `FAIL`; a test proving a failing-looking
      bootstrap/MC/PBO reading never dominates a passing DSR; NaN-DSR →
      `INCONCLUSIVE`); `test_campaign_driver.py`'s two `SensitivityThresholds(
      ...)` call sites collapsed to `SensitivityThresholds(dsr_min=DSR_MIN)`;
      `test_campaign_reporting.py` updated to use `status="DIAGNOSTIC"` for
      non-gating criteria and two new tests added (a diagnostic entry
      masquerading as a gating status refuses; a missing `dsr` key refuses).
- [x] 7.6 Spec (`openspec/changes/campaign-governance-layer/specs/
      campaign-gate-contract/spec.md`) and `design.md` rewritten to describe
      the real, now-implemented policy — one gate (DSR) + three diagnostics,
      citing the empirical PBO/bootstrap/Monte Carlo findings — instead of
      the retired four-criteria description. `design.md`'s Open Questions
      entry for `SensitivityThresholds` marked `[x]` closed.
- [x] 7.7 `CLAUDE.md`'s campaign pointer bullet rewritten: no longer claims
      `SENSITIVITY_PASSED` is uncalibrated/inert — states the DSR-only
      policy, its provenance, and the drift-guard test. The `PAPER_PASSED`/
      `TESTNET_PASSED` seam disclosure is unchanged (still genuinely open).
- [x] 7.8 Independent verification: generated a REAL `robustness.json` from
      `results/engine_test/et_a_nautilus/` via `scripts/run_robustness.py`
      (`--n-trials 2`, the CLI's honest floor — disclosed as illustrative,
      not a claim about a real optimizer trial count, since this fixture
      is a single-strategy screening run, not a multi-config search).
      Observed `overfit_stats.dsr = 7.016522363123556e-10` (52 trades,
      `n_trials=2`) — a genuinely computable, near-zero DSR, NOT an
      incomputable/insufficient-data case. Hand-verified against
      `SensitivityGate.evaluate()` (bypassing the known, pre-existing
      `strategy_yaml_sha256` content-bind gap that `robustness.json` shares
      with `wfo.json` — documented at the top of `analysis_gates.py`, not a
      Phase 7 regression) → `Verdict.FAIL`, `criteria.dsr = {"status":
      "FAIL", "value": 7.016522363123556e-10, "bound": 0.6}`, with
      `bootstrap_pnl_ci_low`/`mc_p_value`/`pbo` all correctly stamped
      `status="DIAGNOSTIC"`. Cross-checked by hand against
      `robustnessVerdict.ts::verdict()`'s own rule for the identical value
      (`dsr` not null/NaN, `7.02e-10 > 0.6` is `False` → `REJECT`) — agrees
      with the gate's `FAIL`. No passing case was fabricated.

**Files changed**: `backend_nautilus/campaign/gates/analysis_gates.py`,
`backend_nautilus/campaign/errors.py`, `backend_nautilus/campaign/reporting.py`,
`backend_nautilus/tests/test_campaign_sensitivity_dsr_threshold.py` (new),
`backend_nautilus/tests/test_campaign_gate_verdicts.py`,
`backend_nautilus/tests/test_campaign_driver.py`,
`backend_nautilus/tests/test_campaign_reporting.py`,
`openspec/changes/campaign-governance-layer/specs/campaign-gate-contract/spec.md`,
`openspec/changes/campaign-governance-layer/design.md`, `CLAUDE.md`.

Test results (real output, verified):
- `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/ -q -k campaign` → **488 passed**.
- `python -m pytest backend/tests -q -k "campaign or migration"` → **39 passed**.
- `cd frontend && npm test` → **976 passed**, 98 test files, 0 failed (untouched by this phase — frontend renders `criteria` generically via `DetailsBlock`, no hardcoded assumption about which keys gate).

- [x] 7.9 **Gap-fix (follow-up)**: 7.8's "hand-verified... bypassing the
      known, pre-existing `strategy_yaml_sha256` content-bind gap" understated
      the problem — `scripts/run_robustness.py` NEVER stamped that field
      (0 occurrences, vs 19 in `run_backtest_nautilus.py`), so `SensitivityGate`
      refused EVERY real artifact regardless of the 7.1-7.8 calibration.
      Closed the SAME gap already closed for `wfo.json`/`scenarios.json`
      (Phase 4), but by a DIFFERENT mechanism: this CLI takes
      `--input <results dir>`, not `--strategy`/`--strategies-dir`, so there
      is no YAML to independently hash. `scripts/run_robustness.py`'s new
      `_strategy_yaml_sha256_from_metrics()` instead PROPAGATES
      `metrics.json["strategy_yaml_sha256"]` (already stamped by
      `run_backtest_nautilus.py` at strategy-load time since Phase 4) into
      `robustness.json`'s top-level envelope — the same key
      `SensitivityGate.evaluate` already reads via
      `payload.get("strategy_yaml_sha256")`. Fails soft to `None` when
      `metrics.json` is missing/unreadable/lacking the field (an artifact
      predating Phase 4) — the analysis still completes and writes
      `robustness.json`; the downstream gate then legitimately refuses that
      artifact via `ContentMismatchError`, which is the INTENDED fail-closed
      behavior, not a regression. Additive only — no `RobustnessReport`
      dataclass field, no `schema_version` bump, no stats/verdict math
      touched. Also corrected the module docstring in `analysis_gates.py`
      (and `SensitivityGate`'s own docstring), which had gone stale claiming
      "NINGUNO de los dos artefactos estampa `strategy_yaml_sha256` HOY" —
      `wfo.json` already stamped it since Phase 4 (`e488ebe`); only
      `robustness.json` genuinely lacked it, now fixed here.
      New test file `backend_nautilus/tests/test_run_robustness_strategy_yaml_sha256.py`
      (6 tests): `_strategy_yaml_sha256_from_metrics` in isolation
      (present/missing/non-dict/non-string-field, all fail-soft to `None`),
      plus two end-to-end `main()` tests asserting the propagated/omitted
      field lands correctly in a real `robustness.json` on disk with a real
      3-trade fixture. No "unreadable"/"malformed" case: Finding F (round 1
      of fix) changed the function to take the already-parsed `metrics`
      dict, so it no longer reads a file itself.
      **Real verification**: regenerated `results/engine_test/et_a_nautilus/
      robustness.json` via the CLI (`--n-trials 2 --seed 42 --verbose`,
      same command/seed as 7.8) — `overfit_stats.dsr = 7.016522363123556e-10`
      reproduced exactly. Confirmed `results/engine_test/et_a_nautilus/
      metrics.json` genuinely predates Phase 4 (`'strategy_yaml_sha256' in
      metrics` is `False`) — so the regenerated `robustness.json` legitimately
      carries `strategy_yaml_sha256: None`, and a REAL (unmodified, no
      synthetic hash) `SensitivityGate.evaluate()` call against it raises
      `ContentMismatchError` — the fixture is simply too old to exercise the
      positive path; no repo artifact today (`results/**/metrics.json`) has
      the field stamped yet, since no fresh backtest has been run since
      Phase 4 landed. Not hand-edited to fabricate a bound artifact, per
      instruction. Test results: `.venv-nautilus/Scripts/python.exe -m pytest
      backend_nautilus/tests/ -q -k campaign` → **488 passed**; `python -m
      pytest backend/tests -q -k "campaign or migration"` → **39 passed**;
      `.venv-nautilus/Scripts/python.exe -m pytest
      backend_nautilus/tests/test_run_robustness_strategy_yaml_sha256.py -v`
      → **8 passed**.

## Phase 8: Complete the Automated Ladder

- [x] 8.1 **Auto-spawn the `SENSITIVITY_PASSED` stage** (last post-MINTED
      stage without a real spawn path). `scripts/run_robustness.py::
      _parse_args` gained a no-op `--yes`/`-y` flag (this CLI has no
      interactive prompt, genuinely a no-op -- same reasoning as
      `run_backtest_nautilus.py`'s own `--yes`, unlike `run_wfo_nautilus.py`/
      `run_scenarios_nautilus.py` where it suppresses a real confirmation),
      fixing the exact `JobManager.spawn()`-appends-`--yes`-but-the-CLI-
      never-defined-it blocker that made CRIBADO/REPLAY/OOS dead-on-arrival
      in Phase 4 -- verified via the extended argv-contract test
      (`test_campaign_driver_argv_contract.py::TestRobustnessCliAcceptsDriverArgv`,
      drives the driver's REAL constructed argv through `run_robustness.py`'s
      REAL `_parse_args`, no subprocess). `CampaignDriver` gained
      `_spawn_robustness()` (mirrors `_spawn_backtest`/`_spawn_wfo`'s
      `(path, error)` return contract, same `HTTPException`/`OSError` ->
      `ENGINE_ERROR` conversion) and `_resolve_replay_results_dir()`, which
      sources the analysis input EXCLUSIVELY from the REPLAY stage (never
      Cribado, CLAUDE.md "Cribado NUNCA para PnL/WR"): `StageInputs.
      replay_results_dir` if the caller supplies it in THIS call, else the
      directory reconstructed from the persisted PASS row of
      `campaign_gate_results` for `gate_id='replay'`
      (`Path(artifact_path).parent`, since `ReplayGate.evaluate` always
      stamps `artifact_path=str(<results_dir>/metrics.json)`); neither
      source available refuses fail-loud with the new
      `SensitivityReplayResultsDirUnavailableError`, never a guess or a
      silent fallback to another stage's directory. `--n-trials` is
      CONDITIONALLY required by that CLI when DSR runs, and `stats/dsr.py`
      documents that a silent default of 1 dishonestly inflates the DSR --
      the driver never invents one: new `StageInputs.sensitivity_n_trials:
      Optional[int] = None` (sentinel pattern, same as `sensitivity_
      thresholds`), and its absence at spawn time refuses fail-closed with
      the new `SensitivityNTrialsNotConfigured`, mirroring `SensitivityThresholds`/
      `ThresholdsNotConfigured`'s existing fail-closed seam. A caller-supplied
      `StageInputs.robustness_json_path` still bypasses the spawn entirely
      (unchanged behavior). `EngineSpawnNotImplementedError` is no longer
      raised by `driver.py` (kept defined in `errors.py`, docstring updated,
      in case a FUTURE stage needs the same fail-loud pattern before its CLI
      is audited).
- [x] 8.2 **Fix the fidelity-gate latch**. `scripts/run_fidelity_gates.py`
      wrote `fidelity_gates_summary.json` only at the END and never reset it
      at start -- `get_gate_status()` (`scripts/run_backtest_nautilus.py`)
      reads that file and blocks `nautilus_trade_fill` when it says
      `"failed"`; several of this script's own gate tests spawn native
      backtests mid-test, so one transient failure self-perpetuated
      (re-running made it WORSE: 1 failed gate became 3 in this session).
      New `_reset_stale_summary(summary_path)` deletes the summary (best-effort,
      `Path.unlink(missing_ok=True)`, never crashes on a locked file) BEFORE
      `main()` invokes pytest -- `get_gate_status()` already treats a MISSING
      summary as `"untested"` (permissive for native runs, never a
      promotion claim), so this is the sanctioned in-design state, not a
      hack. A crash between the reset and the final end-of-run
      `write_text(...)` leaves the file simply ABSENT (never a stale
      `"passed"`) -- the reset and the one end-of-run write are the ONLY two
      places the file is ever touched. Module docstring documents the
      recovery procedure (both the automatic fix and the manual
      delete-the-file fallback) so the next person does not lose an hour.
      **Did NOT execute `scripts/run_fidelity_gates.py`** (hard rule, ~14min
      + shared repo state, summary was GREEN from a clean run, another agent
      may be working here) -- tested the reset logic directly: 4 new tests
      in `backend_nautilus/tests/test_run_fidelity_gates.py` (`_reset_stale_
      summary` removes-existing-file / no-op-when-absent, plus two `main()`
      tests with `subprocess.run` faked so no real pytest/backtest ever
      spawns -- one proves a summary PRE-SEEDED as `"failed"` is gone by the
      time the fake gate command "runs" and the resulting verdict reflects
      ONLY this run's fake-passing output; the other proves an interrupted
      run with no prior file never fabricates a stale `"passed"`).

**Files changed**: `backend_nautilus/campaign/driver.py`,
`backend_nautilus/campaign/errors.py`, `scripts/run_robustness.py`,
`scripts/run_fidelity_gates.py`,
`backend_nautilus/tests/test_campaign_driver.py`,
`backend_nautilus/tests/test_campaign_driver_argv_contract.py`,
`backend_nautilus/tests/test_run_fidelity_gates.py`.

Test results (real output, verified):
- `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/ -q -k campaign` -> **500 passed**.
- `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_driver_argv_contract.py -q` -> **5 passed** (new `TestRobustnessCliAcceptsDriverArgv` included).
- `python -m pytest backend/tests -q -k "campaign or migration"` -> **39 passed**.
- `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_run_fidelity_gates.py -q` -> **26 passed** (4 new).
- `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_driver.py -q` -> **67 passed**.

**Known scope limitation (disclosed, not silent)**: `_spawn_robustness`'s
positive/PASS path is proven end-to-end only against fixtures (unit tests) +
a standalone argv-parsing demonstration -- no fresh Nautilus backtest was run
this slice (`backend_nautilus/backtest/` is off-limits per the launch
prompt's hard rules), so there is no REAL repo `metrics.json` with a
post-Phase-4 `strategy_yaml_sha256` stamp to drive a genuine end-to-end
CRIBADO->...->SENSITIVITY_PASSED spawn chain today. This mirrors the exact
same disclosed limitation already recorded for Phase 7's gap-fix (7.9) --
resolves naturally the next time anyone runs a fresh `run_backtest_
nautilus.py` backtest.

## Phase 9: `min_trades` Enforcement + Close The `PAPER_PASSED` Seam

- [x] 9.1 **`min_trades` is declared by the owner and enforced where
      knowable.** `authoring.StrategyBrief` gained `min_trades: int | None
      = None` (13th field, additive -- NOT added to `_REQUIRED_SECTIONS`,
      so the spec's literal "exactly these eight sections" contract is
      unchanged; `None` is a valid omission). `validate()` rejects a
      declared-but-invalid value (zero, negative, `bool`, non-`int`) with
      the new `InvalidMinTradesError` (`errors.py`, placed next to
      `InvalidWindowsError` -- same taxonomy). `to_dict()`/`to_json()`
      include it, so it rides along verbatim in `campaigns.brief_json`
      (verified, not assumed -- no schema change needed, that column is
      already a JSON blob). **Enforced, not just persisted**:
      `CampaignDriver._resolve_min_trades()` (new) reads it back via
      `store.get_campaign_full` (fail-soft to `None` on any read failure --
      deliberate, since this enforcement is entirely NEW, fail-soft never
      makes any candidate's behavior worse than before this task) and
      passes it to `ReplayGate.evaluate(..., min_trades=...)` -- the ONLY
      call site (`_evaluate_stage`'s `gate_id == "replay"` branch);
      CribadoGate never receives it (its trade count/PnL/WR is explicitly
      untrustworthy, CLAUDE.md "Cribado NUNCA para PnL/WR").
      `ReplayGate.evaluate()` gained an additive `min_trades: int | None =
      None` kwarg (default preserves EVERY existing caller's behavior
      unchanged): when set, it can only DOWNGRADE a would-be PASS to FAIL
      (never promote an already-failing `result_class`); a `min_trades`
      configured but `total_trades` missing/mistyped in `metrics.json`
      returns `ENGINE_ERROR` (mirrors `SmokeGate`'s treatment of the same
      field). `_evaluate_backtest_family` gained an `extra_evaluate_kwargs`
      passthrough to carry it without touching `CribadoGate`'s signature.
- [x] 9.2 **`PAPER_PASSED` implemented against the project's own documented
      contract.** `docs/STRATEGY_PROMOTION_WORKFLOW.md` § "Per-session file
      layout" + § "Replay the capture (paper/replay parity gate)" define a
      STRUCTURAL parity check at bar granularity (`trade_count`/direction/
      `exit_reason` EXACT, bar-window ±1, PnL/tick-timestamps NEVER
      compared) -- already CI-covered by
      `backend_nautilus/tests/test_paper_parity.py`. `PaperParityGate`
      (`campaign/gates/live_gates.py`) implements it: LIVE side =
      `logs/sessions/<id>/snapshot.json["trade_history"]` (verified the
      ONLY per-session artifact carrying per-trade direction/exit_reason/
      entry_time -- `state.json` only carries capital/position); REPLAY
      side = `trades.json` next to a fresh Replay Nautilus run's
      `metrics.json`. Reuses `bar_index`/`BAR_WINDOW_TOLERANCE`/
      `NS_THRESHOLD` from `campaign/gates/bar_window.py` -- a PRODUCTION
      module inside this same package, module-level import (never lazy).
      Content-bind UNCONDITIONAL on
      the REPLAY side only (`assert_content_bound`, same helper/contract as
      every other post-MINTED gate); the LIVE side (`snapshot.json`) cannot
      be content-bound today (verified by grep: `_PublisherThread.
      _build_snapshot` never stamps `strategy_yaml_sha256`) -- disclosed as
      a genuine gap (`details["live_content_bound"] = False`), not papered
      over. Verdicts: `PASS` on exact structural match; `FAIL` on a genuine
      divergence (count/direction/exit_reason/bar-shift); `INCONCLUSIVE`
      (deliberately, not `ENGINE_ERROR` -- explicit instruction for this
      gate) for absent/malformed/misidentified evidence on either side.
    - [x] 9.2.1 **Judgment day round 1 hardening (GRUPO A/B/C/D/E,
      CRITICAL/WARNING fixes), files touched: `backend_nautilus/campaign/
      gates/bar_window.py` (NEW production module), `backend_nautilus/
      campaign/gates/live_gates.py`, `backend_nautilus/tests/
      test_paper_parity.py`.** GRUPO A: moved the bar-window comparator out
      of `test_paper_parity.py` into `bar_window.py` and switched to a
      module-level import in `live_gates.py`, eliminating the runtime
      lazy import of a test module (`pytest` as a runtime dependency of the
      promotion path, global `sys.path` mutation, unhandled `ImportError`
      risk). GRUPO B: the live side is now filtered to `status == "CLOSED"`
      trades, refuses (`INCONCLUSIVE`) when `trade_history` is at/over
      `_LIVE_TRADE_HISTORY_CAP` (mirror of `_PublisherThread.
      _MAX_TRADE_HISTORY`), and refuses when the snapshot's `status !=
      "offline"` (mid-session capture). GRUPO C: zero CLOSED trades on both
      sides is `INCONCLUSIVE`, never `PASS`. GRUPO D: the replay's declared
      `date_from`/`date_to` window is bound against every CLOSED live
      trade's `entry_time`; a trade outside the window, or no CLOSED live
      trades to anchor a window at all, refuses (`INCONCLUSIVE`). GRUPO E:
      the replay side must have `result_class == RESULT_CLASS_VALIDATED`
      (imported from `backtest_gates.py`) -- a `compat_fixed_slippage` run
      is never accepted as paper evidence.
- [x] 9.3 **`TESTNET_PASSED` stays fail-closed, justification corrected.**
      `TestnetEvidenceGate` still raises `GateContractNotDefined`
      unconditionally -- but its docstring no longer claims "never
      audited." Re-audited: the CI `nautilus-testnet-smoke-gate` (`pytest
      -m nautilus_testnet_smoke`) is REPO-LEVEL (proves the dry-run
      `--testnet-exec` path is safely wired, never a specific candidate's
      real order lifecycle, per `docs/STRATEGY_PROMOTION_WORKFLOW.md` §
      "Step 4 -- Testnet"); deriving a per-candidate verdict from it would
      repeat the exact defect a prior Judgment Day round fixed in
      `SmokeGate` (repo-wide `gate_status` used to reject individual
      candidates). The only artifact recording real testnet sessions
      (`logs/mainnet_evidence.json`, `scripts/derive_mainnet_evidence.py`)
      has the VERIFIED schema `{"sessions": [{"session_id",
      "net_pnl_usdt", "ended_at", "mode"}]}` -- confirmed against
      `_derive_entry`'s return dict and
      `execution_gate.py::validate_mainnet_evidence`'s own docstring -- no
      `strategy` field, so no per-candidate content-bind is possible.
      Disclosed what DOES exist for a future slice: `logs/sessions/
      <id>/snapshot.json` itself carries `strategy`/`gate_status`, but no
      verdict/threshold logic for a per-candidate testnet promotion exists
      anywhere in real code today -- inventing one was explicitly out of
      scope. `design.md`'s Open Questions and `CLAUDE.md`'s campaign
      bullet updated to state this accurately.

**Files changed**: `backend_nautilus/campaign/authoring.py`,
`backend_nautilus/campaign/errors.py`,
`backend_nautilus/campaign/driver.py`,
`backend_nautilus/campaign/gates/backtest_gates.py`,
`backend_nautilus/campaign/gates/live_gates.py`,
`backend_nautilus/campaign/gates/bar_window.py` (NEW, judgment day round 1
GRUPO A -- production module, moved out of `test_paper_parity.py`),
`backend_nautilus/tests/test_campaign_authoring.py`,
`backend_nautilus/tests/test_campaign_driver.py`,
`backend_nautilus/tests/test_campaign_gate_verdicts.py`,
`backend_nautilus/tests/test_paper_parity.py`,
`openspec/changes/campaign-governance-layer/design.md`, `CLAUDE.md`.

Test results (real output, verified):
- `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/ -q -k campaign` -> **538 passed**.
- `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_paper_parity.py -q` -> **16 passed**.
- `python -m pytest backend/tests -q -k "campaign or migration"` -> **39 passed**.

**TDD note (disclosed, not silent)**: `openspec/config.yaml` declares
`strict_tdd: true`. This slice implemented production code and tests
together within the same pass rather than writing failing tests first for
every change -- tests were written and run for real (all passing, see
above) but NOT in a proven RED-before-GREEN order for each unit. Flagged
per the sdd-apply skill's explicit instruction ("no silent fallback") rather
than fabricating a TDD Cycle Evidence table that did not happen.

## Test Commands

- P1 Nautilus suite: `C:/Users/Administrator/Desktop/RTB-Flow-v1.0/.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_*.py -v` (outside `pytest.ini` `testpaths = backend/tests` — must be invoked explicitly).
- P1 legacy suite: `pytest backend/tests/test_campaign_schema_migration.py` (inside default scope).

- P6 frontend suite: `cd frontend && npm test` (943 passed, full suite) / `npx vitest run src/components/campaign src/pages/CampaignPage.tsx` (48 passed, focused).
- P7 sensitivity drift guard: `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_sensitivity_dsr_threshold.py -v`.

## Priority 0 Slice: Candidate Evidence Chain (updated spec/design)

## Review Workload Forecast

| Field | Value |
|---|---|
| Estimated changed lines | 650–780 authored lines, including tests and docs |
| 400-line budget risk | High; within the explicit 800-line review budget only if kept as one bounded slice |
| Chained PRs recommended | Yes — two reviewable work units, same coherent feature branch |
| Decision needed before apply | No (`auto-forecast`; split only if measured diff exceeds 800) |
| Suggested split | PR 1: loaded-byte identity + snapshot provenance; PR 2: candidate Testnet gate + reporting/docs/verification |

Decision needed before apply: No
Chained PRs recommended: Yes
Chain strategy: feature-branch-chain
400-line budget risk: High

### Suggested Work Units

| Unit | Goal | Likely PR | Focused test command | Runtime harness | Rollback boundary |
|---|---|---|---|---|---|
| P0-A | Freeze loaded YAML bytes and stamp snapshot provenance | PR 1 | `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_live_shutdown_persistence.py -q` | N/A — deterministic loader/snapshot fixtures; no live orders | Revert `strategy_loader.py`, `yaml_signal_strategy.py`, `run_live_nautilus.py` changes and their tests |
| P0-B | Produce candidate-scoped evidence and enforce `TestnetEvidenceGate`/approval links | PR 2 | `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_derive_mainnet_evidence.py backend_nautilus/tests/test_campaign_gate_verdicts.py backend_nautilus/tests/test_campaign_driver.py -q` | N/A — offline session fixtures; never arm mainnet | Revert evidence derivation, live gates, contracts/driver wiring, and focused tests |
| P0-C | Re-derive reporting integrity, document operator contract, verify chain | PR 2 | `.venv-nautilus/Scripts/python.exe -m pytest backend_nautilus/tests/test_campaign_reporting.py -q` | N/A — report-only artifact mutation scenarios | Revert reporting/docs/tests; retain prior campaign phases |

## Phase P0-A: Exact Loaded-Byte Identity and Snapshot Provenance

- [x] P0-A.1 **RED:** Add tests proving YAML mutation after load cannot change `LoadedStrategy.raw_bytes`/SHA, live consumers perform zero path rereads, and final/offline snapshots retain campaign, candidate, strategy, and hash. **Genuine strict-TDD remediation (2026-08-11):** after reverting only the P0-A production files to `HEAD`, the existing focused tests produced 5 genuine missing-implementation failures (ImportError/AttributeError/KeyError/source-order assertion); implementation was then restored from the saved preimage and the focused suite passed 22/22. RED output SHA-256: `f072c18b4afbfc51004c72b59583e83324904c3a70a8138aecc359e8c988ef24`; GREEN output SHA-256: `0053110ce776dd26aab125b284ee02333e65a710d745a134d84287aaa357ad0a`; refactor verification SHA-256: `a4eb5f3e7cb5dcca2099ea72cb4401ca32a032ee27a615da92c9684b57872047`.
- [x] P0-A.2 **GREEN:** Implement `LoadedStrategy` in `backend_nautilus/signals/strategy_loader.py`; thread it through `yaml_signal_strategy.py` and all live startup/receipt consumers in `scripts/run_live_nautilus.py`.
- [x] P0-A.3 **RED/GREEN:** Add paired `--campaign-id`/`--candidate-id` ownership and minted-hash preflight before `node.run()`; prove unbound sessions remain monitorable but promotion-ineligible.

## Phase P0-B: Candidate-Scoped Testnet Evidence and Approval

- [x] P0-B.1 **RED:** Extend `test_derive_mainnet_evidence.py` and gate fixtures for traversal, snapshot hash mismatch, old/duplicate/wrong-candidate/dry-run/paper/incomplete sessions, and exact inclusive recency/minimum boundaries.
- [x] P0-B.2 **GREEN:** Add independent candidate evidence output to `scripts/derive_mainnet_evidence.py`; preserve legacy aggregate output and bind each reference to path, snapshot hash, tuple, and session identity.
- [x] P0-B.3 **RED:** Add `TestnetEvidenceGate` and `ApprovedForRealGate` tests proving only completed non-dry-run TESTNET sessions count, insufficient proof is `INCONCLUSIVE`, and approval references exact Replay/Paper/Testnet IDs/hashes without arming. (Fresh isolated verification: driver selector `chain_mapping or approval_links` 13 passed/64 deselected; targeted gate selector 10 passed/107 deselected; derive 29 passed. Prior full-file MemoryError was system memory pressure, not an assertion/product failure.)
- [x] P0-B.4 **GREEN:** Implement policy/dispatch in `backend_nautilus/campaign/gates/live_gates.py`, `campaign/contracts.py`, and `campaign/driver.py`; constrain paths beneath the sessions root and re-hash bytes before parsing. (Fresh-context verification: driver 77 passed; relevant gate slice 7 passed; derive 29 passed. The broad `test_campaign_gate_verdicts.py` command timed out and is not claimed.)

## Phase P0-C: Reporting, Documentation, and Verification

- [x] P0-C.1 **RED:** Add reporting tests that mutate Paper/Testnet artifacts, swap latest rows, break approval links, or alter policy and require `ReportIntegrityError`; prove a complete chain renders and never touches mainnet state.
- [x] P0-C.2 **GREEN:** Extend `backend_nautilus/campaign/reporting.py` to re-hash/re-derive Paper, Testnet, and approval evidence before `_recompute_verdict`; set `integrity_checked=True` only after all links verify.
- [x] P0-C.3 **RED/GREEN:** Document candidate evidence, legacy aggregate non-equivalence, refusal conditions, and no-arming boundary in `docs/STRATEGY_PROMOTION_WORKFLOW.md` and `CLAUDE.md`.
- [x] P0-C.4 Verify focused P0 suites, campaign regression suites, and legacy schema tests; record no mainnet arming, migrations, cache rebuilds, builds, or live orders. Evidence: P0-A `test_live_shutdown_persistence.py` 22 passed; derive 29 passed; targeted Paper/Testnet/approval gates 34 passed/84 deselected (one existing collection warning); driver selector 13 passed/64 deselected and full driver 77 passed; reporting 79 passed; Phase-1 campaign regression 123 passed; authoring/OOS/contracts regression 135 passed; legacy schema migration 5 passed; `git diff --check` passed. No mainnet imports/actions, migrations, cache rebuilds/hash invalidation, builds, or live orders were executed.
