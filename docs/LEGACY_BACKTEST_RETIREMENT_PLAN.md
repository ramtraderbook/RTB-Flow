# Retire legacy replay without disturbing retained services

**Status: branch implementation and local final closure complete.** See the Delivered state at the bottom, including [Final closure / superseding acceptance](#final-closure--superseding-acceptance-ordinary-policy).
Owner follow-up authorizes installing independent Python environments and lockfile-based frontend `node_modules` solely inside `C:/Users/Administrator/Desktop/RTB-Flow-legacy-retirement`, using official public package sources and isolated cache/temp/data/logs with disk and resource limits. This supersedes only the original installation prohibition below; it does not authorize builds, global installs, shared writable environments, live-service changes, or deployment. Current task evidence is in `odd/tasks/legacy-backtester-retirement.md` in that worktree.
Retire old replay/backtesting execution, not `backend/`. First detach shared construction and imports; then refuse old execution entrypoints and remove only proven execution-only leaves.
The live backend/frontend/Hermes, dashboard tables and feeds, legacy indicators and SignalEngine, AI, research/probability, ingestion/history, and canonical Nautilus Replay/Cribado/live/Fleet remain unchanged.

## Authority and quick path

1. This planning session authorizes only this document and [the PI prompt](LEGACY_BACKTEST_RETIREMENT_PI_PROMPT.md). No implementation, tests, imports, builds, worktrees, commits, runtime probes, or service changes were authorized or performed.
2. Implementation authority begins only when the user hands that prompt to PI: local isolated implementation and scoped Conventional work-unit commits after the gates below, not deployment.
3. PI reads [CLAUDE.md](../CLAUDE.md), preserves the market-data boundary used by Hermes, establishes isolation, characterizes retained behavior, and proceeds through LB-01 to LB-07.
4. A genuinely blocking unknown means one focused question and STOP; the missing exact Hermes endpoint list alone is not one. Do not launch PI automatically or treat this document as approval to execute it.

**Excluded:** whole-backend deletion; UI migration; new detectors; Nautilus behavior changes; profitability evaluation; cache regeneration; deletion of data/results; production writes; trading; service cutover/restart; remote operations, push, PR creation, or merge.
The earlier **3-7 engineering days** is a rough estimate, not a commitment. Revise it after the actual caller, fixture, isolation, and delivery inventory.

## Baseline and evidence

Source inspection baseline: `master`, `822f91e94aad84b57356ddda169e6b714a3fea42`, in `C:/Users/Administrator/Desktop/RTB-Flow-v1.0`.
Existing untracked architecture documents and `odd/` are user-owned. Preserve them; do not stage, copy, clean, or repurpose them.
Line references describe this baseline and must be rechecked by symbol if it changes. Source inspection proves coupling, not service health or runtime parity.

| Evidence | What it establishes |
|---|---|
| [main.py:1513-1751](../backend/main.py#L1513), [router composition:1910-1928](../backend/main.py#L1910) | Live DB/clients, General/OrderFlow/Depth, SignalEngine, scheduler, recorders, AI and retained routers share this process. |
| [worker.py:240-249](../backend/generator/worker.py#L240), [replay.py:318-363](../backend/backtest/replay.py#L318) | Nautilus-only Generator still constructs `BacktestReplay` for its registry; `_setup_modules_full()` already raises, rather than constructing depth. |
| [backtest package](../backend/backtest/__init__.py) | Importing a shared submodule first executes eager imports of replay/simulator/metrics/report. |
| [routes.py:1930-2200](../backend/api/routes.py#L1930), [cache routes](../backend/api/cache_routes.py#L325) | Execution endpoints coexist with historical readers and data-availability; cache status is a metadata reader. |
| [LLM CLI](../scripts/llm_generator.py#L2022) | `auto-run` uses registry bootstrap; `cmd_submit` separately executes legacy replay. Do not remove the whole CLI. |
| [cache hash authority](../backend_nautilus/backtest/cache.py#L339), [Nautilus loader](../backend_nautilus/backtest/data_loader.py#L294) | Hash covers Nautilus source/config; raw-L2 reconstruction imports `backend.recorder.depth_l2_reconstructor`. |
| [frontend WS consumer](../frontend/src/hooks/useWebSocket.ts#L455) | Root dashboard consumes legacy market/indicator/signal messages; Nautilus views already have separate contracts. |
| [old deprecation notice](DEPRECATION_BACKEND_OLD.md#L58), [current usage](NAUTILUS_BACKTESTER_USAGE.md), [current status](NAUTILUS_STATUS.md) | Four-week paper and full trading-migration criteria concern whole-backend retirement, NOT this narrow scope. Do not import their broad parity claims into acceptance. |

### Dependency map

```text
backend.main -> live modules + SignalEngine + API/WS + AI + research + recorders  KEEP
Generator worker / CLI auto-run -> BacktestReplay._setup_modules              EXTRACT
catalog -> backend.backtest.indicator_availability                            KEEP
probability -> backend.backtest.data_loader; download_history -> downloader   KEEP
shared submodule import -> backtest.__init__ -> execution imports             DECOUPLE
old HTTP / CLI / audits -> replay -> simulator / metrics / report / old cache CONDITIONAL RETIRE
Nautilus loader -> backend.recorder; Nautilus routes -> retained backend      KEEP
Hermes -> backend market-data reads (owner clarification; exact transport unknown) KEEP
```

## Inventory: smallest defensible target

`RETIRE` below is a candidate, not permission to delete blindly. LB-01 must classify runtime, dynamic/string, CLI, test, type-only, and documentation references separately.
No surviving caller may be ignored because its file is called legacy. **An empty or deleted `backend/backtest/` is not an acceptance condition.**

| Class | Concrete surface | Treatment and reason |
|---|---|---|
| KEEP | `backend/main.py`, `api/ws_server.py`, `utils/indicator_scheduler.py`, `binance/`, `storage/`, `scripts/supervisor.py` | Live composition, dashboard production and service ownership; no rewiring. |
| KEEP | `backend/indicators/`, `signals/engine.py`, `signals/strategies/*.yaml`, shared validators/config | Live calculations, SignalEngine and shared strategy contracts, not old replay infrastructure. |
| KEEP | `backend/ai_analysis/`, `llm/`, `probability/`, `api/research_routes.py` | AI and probability remain independent retained features. |
| KEEP | `backend/recorder/`, `scripts/download_history.py` | Ingestion/history, AI/heatmap data and Nautilus raw-L2 reconstruction remain alive. |
| KEEP | `backend/backtest/data_loader.py::DataLoader` | Used by `probability/features/klines_spine.py:102`, `studies/seasonal.py:54` and data-availability; keep its namespace. |
| KEEP | `backend/backtest/data_downloader.py::DataDownloader` | Download-history and retained coverage rely on it; no move solely for naming. |
| KEEP | `backend/backtest/indicator_availability.py::check_indicators_available` | Used by `generator/llm_designer/indicator_catalog.py:521` and CLI validation; preserve behavior/import path. |
| EXTRACT | `replay.py::_setup_modules`, `_BacktestRESTStub`; `generator/worker.py`; `scripts/llm_generator.py::cmd_auto_run` | Move unchanged bootstrap into proposed `backend/registry_bootstrap.py`, callable without replay. Preserve tuple, module order, keys, flags and no-network stub. |
| EXTRACT | `backend/backtest/__init__.py` | Remove eager execution coupling before deleting classes. Inventory public imports; retain needed lightweight exports without introducing a generic factory or lazy-import framework. |
| RETIRE | `routes.py::_run_backtest_job`, `run_backtest`, `cancel_backtest` | Replace old execution with explicit refusal after client inventory; never reroute old arguments to Nautilus. |
| KEEP | `routes.py::get_backtest_data_availability`, `get_backtest_runs`, `get_backtest_run`, `get_backtest_trades` | Availability and historical readers survive, including DB schemas/data. `get_backtest_status` retains its no-job contract. |
| KEEP | `api/cache_routes.py::cache_status` (`GET /api/cache/status`) | Filename-based legacy-cache metadata reader, not a strategy consumer; do not confuse it with Nautilus cache status/build. |
| RETIRE | `scripts/run_backtest.py` execution and cache-build flags; `scripts/profile_cache_replay.py` | Explicit CLI refusal; retain `--help` and classify `--info` as a shared availability reader. Never build or delete old cache. |
| VERIFY FIRST | `scripts/llm_generator.py::cmd_submit` | Legacy replay is mixed with storage/provider work: refuse this execution subcommand before IO; keep start/status/results/auto-run and validation. |
| VERIFY FIRST | `scripts/audit_indicator_coverage.py`, `audit_indicator_edge.py`, `_repro_audit.py`; Nautilus tests `_ab_*`, `_dump_old_runner.py` | Legacy diagnostic consumers: inventory operator use, refuse obsolete execution, retain useful assertions/fixtures or replace their dependency. |
| RETIRE, conditional | `backend/backtest/replay.py::BacktestReplay`, `backend/execution/backtest_executor.py` | Delete only after extraction, refusal coverage and zero retained callers. Do not delete other executors. |
| RETIRE, conditional | `backend/backtest/simulator.py`, `metrics.py`, `report.py`, `config.py` | Assess EACH independently, including reporting readers and type imports; keep any file with surviving use. |
| RETIRE, conditional | `backend/backtest/indicator_cache.py` replay/build helpers | Remove execution-only helpers only after all callers/tests are classified; keep any required metadata/format reader. Never touch artifacts on disk. |
| VERIFY FIRST | `generator/llm_designer/iterator.py::_get_or_build_data_cache` and other apparent dead helpers | No cleanup by proximity; require caller evidence or leave unchanged. |
| KEEP | `backend_nautilus/` production, its `TradeSimulator`, replay/Cribado/live/Fleet, frontend production | Canonical engine and existing separate UI are not migration targets. Same-named simulators are NOT interchangeable. |

## Hard gates before implementation

### G1 - Preserve the existing market-data boundary

Owner clarification after planning: Hermes only obtains market data from this backend, described as GET or a similar read mechanism. Exact transport/endpoints are not independently verified; do not invent them or claim end-to-end verification.
Hermes is an independent external program, not an RTB-Flow component; its analysis and bot operations are outside this change. Do not inspect, modify, configure or migrate Hermes, or require its source/configuration as an implementation prerequisite. The RTB-Flow responsibility is to preserve its existing market-data delivery.
PI verifies the backend-side separation between retained market-data interfaces and old backtest execution. Existing GET routes include `/price`, `/metrics`, `/dom` and `/indicators/snapshot`; these are examples, not a verified Hermes subscription list.
Preserve ALL existing market API/WS interfaces, payload types, timestamps/timezones, units, null/warmup/freshness semantics, ordering and live data producers. Hermes itself is not a migration or investigation target.
An absent exact Hermes endpoint list alone is NOT a blocker when this protected boundary remains unchanged and backend-side fixtures cover retained behavior. Do not ask the owner to locate Hermes merely to begin isolated implementation.
STOP and ask one focused question only if a proposed retirement needs to change this boundary, a relevant dependency cannot safely be classified, or evidence contradicts the owner's stated market-data-only use.
Do not scan sibling private projects, inspect credentials, reuse authenticated sessions, or probe services. Use synthetic/sanitized backend contract fixtures with external IO stubbed; call them backend coverage, not observed Hermes end-to-end evidence. Other external access still requires separate authorization; the owner's later exception permits official PyPI/npm downloads solely to install independent worktree dependencies.

### G2 - A separate worktree is necessary, not sufficient

- Keep the current live checkout on its existing branch. No checkout/switch/reset/pull, index changes or startup scripts there.
- Verify the local baseline and choose a non-overlapping isolated destination/feature branch. Create the future worktree from that verified **local** commit, without fetch/pull; stop on unexplained drift.
- These two plan files start untracked and will not appear in a new worktree. Explicitly copy ONLY `docs/LEGACY_BACKTEST_RETIREMENT_PLAN.md` and `docs/LEGACY_BACKTEST_RETIREMENT_PI_PROMPT.md` from the live checkout to matching paths; compare their bytes. Do not copy `.env`, data, DB/WAL files, cache, logs, results, `odd/`, or unrelated documents.
- Inventory symlinks/junctions, absolute paths, shared environments and `__file__`/cwd-derived defaults before imports. Resolve every write target inside the isolated workspace or its dedicated temporary root.
- Pin isolated DB, cache, results, logs, ports, recorder destinations, session/PID/lock/process-control files. Use a fresh synthetic DB, not a naive copy of an open SQLite WAL database.
- Read-only input mounting is allowed only after proving every consumer makes no writes or locks there; prefer committed fixtures. No production data writes, cleanup, cache rebuilding or recorder startup.
- Use a sanitized child-process environment with placeholder keys, no inherited mainnet/testnet/LLM credentials, no `.env` loading, and blocked external IO. `setdefault` placeholders do NOT overwrite ambient credentials.
- Inspect inherited setup and commit hooks before invoking tools. If setup launches production services, stop and require a safe setup path. Install only required dependencies into independent isolated worktree environments from official public package sources; use the lockfile for frontend and inspect available disk/CPU before and during installation. Never install globally, copy credentials, use writable live dependencies, or run a build. Missing safe wheels or inadequate headroom remains a gate.
- No supervisor or production service start/stop/restart, process-wide kill, scheduler change, trading, or deployment. Only isolated fixture/test processes are allowed; stub service-control/provider boundaries, and require separate authorization for an actual service listener.

### G3 - Preserve cache identity

Read `_HASHED_INDICATOR_DIRS`, `_HASHED_SPECIFIC_FILES`, `CACHE_SCHEMA_VERSION` and config-field hashing in `backend_nautilus/backtest/cache.py`; do not rely on historical hash values.
The chosen plan targets **zero hashed production-file edits**, no Nautilus config/schema changes and no legacy indicator edits. Extract outside those surfaces.
Record the resolved input-file inventory and canonical hash before/after in the isolated environment; require equal hashes and unchanged hashed-source bytes.
Before any necessary hashed-file edit, STOP for owner authorization with exact files, affected cache-day inventory and invalidation cost. If inventory is unavailable, report unknown rather than zero. A running build never authorizes interference.
Do not execute `test_cache_config_hash_execution_only.py` unchanged: its helper writes real source and restores it later. Use fixture-copy tests such as `test_code_hash_coverage.py`, or obtain scoped approval for safe test adaptation first.

### G4 - Tests and delivery policy

Existing [openspec/config.yaml:58-65](../openspec/config.yaml#L58) explicitly declares `strict_tdd: true`; Engram project context #418 also records TDD, with older area/path details.
Carry the explicit **enabled** setting into this plan, not an inference from available tests. PI must recheck current effective project/session scope before source edits; missing/conflicting mode or unavailable runner is a pre-implementation gate. Do not run `sdd-init`.
With TDD enabled, observe RED for each intended behavior change before implementation, then GREEN and REFACTOR; characterization of already-retained behavior should pass on the baseline. Record commands and actual results, not inferred passes.
The old configured absolute Nautilus interpreter path is historical. Create and resolve an independent interpreter in the isolated workspace using the owner-authorized official-source dependency installation; do not borrow a sibling private checkout or shared writable environment.
Resolve the missing delivery-chain decision before the applicable commit gate (see Delivery). Read native review mode without changing the user-owned switch; use PI's actually supported policy/runtime binding, never a forced `codex` actor or fabricated receipt.

## Planned entrypoint contract

Inventory frontend, scripts and in-repo integrations for old execution callers; preserve all existing market-data interfaces for Hermes. Unknown callers matter when their potentially affected interface would change, not merely because an external consumer is absent from this repository.
The chosen minimum is **visible refusal stubs**, not silent HTTP 404s or automatic migration; physical removal of public entrypoints is a separate later decision.

| Surface | Planned result, after intake |
|---|---|
| `POST /api/backtest/run`, `POST /api/backtest/cancel` | Formerly dispatching requests receive HTTP 410 with a stable retirement `detail` and documentation pointer; no task/job, UUID allocation, DB/result/cache write, WS progress or subprocess. Preserve existing malformed-input validation and the already-retired full-mode rejection. |
| `GET /api/backtest/status` | Preserve the no-job `{"status":"idle"}` shape; no synthetic successful run. Historical `/runs` and availability remain unchanged. |
| Old execution CLI / `llm_generator submit` | Exit 2 with an actionable retirement message before storage/provider/replay/cache IO. Help and retained non-execution subcommands remain usable. |
| Generator `use_nautilus=false` / full legacy mode | Preserve existing explicit rejection, including persisted-worker error semantics; never revive `_setup_modules_full` or reinterpret depth as Cribado support. |
| Nautilus HTTP/CLI and all retained WS topics | Unchanged names, schemas, defaults and behavior; no automatic translation from old modes/options. |

`routes.py::_run_backtest_job` references `BacktestReplay` without an inspected import binding: a possible pre-existing static defect, NOT evidence that the old API currently works. Record baseline failures separately; do not repair old execution to retire it.

## Work units and dependencies

All units are **NOT STARTED**. These are planning checklists, not an implementation tracker or evidence of completion.
After intake and isolation, before the first source/test write, PI creates `odd/tasks/legacy-backtester-retirement.md` in the isolated worktree and its full Engram mirror `odd/legacy-backtester-retirement/tasks` under project `rtb-flow-v1.0`, following the repository ODD contract. Reference this design rather than duplicating it; include LB IDs, authorized scope, acceptance/checks, effective TDD/runner, per-unit inline/delegated route and trigger evidence, delivery forecast, progress, actual results and commit identities. Read back both writes and update after each verified unit; mark an unavailable mirror pending. Do not copy or modify the live checkout's existing `odd/` content, and do not create SDD state.
Dependency order: `LB-01 -> LB-02 -> LB-03 -> LB-04 -> LB-05 -> LB-06 -> LB-07`.
Each completed unit closes with a scoped local work-unit commit, keeping behavior, tests and operator documentation together; PI records start/end evidence, commit identity, exact checks, failures/skips and isolated rollback boundaries. Do not commit deliberately failing tests separately from their implementation.

### LB-01 - Resolve contracts, isolation and policy

- **Start -> finish:** owner-described market-data consumer and unverified resources -> documented protected backend boundary, execution-caller inventory, safe workspace and resolved TDD/interpreter/review/delivery gates.
- **Scope:** read all inventory surfaces; copy only the two approved docs into the isolated checkout; create the isolated ODD tracker/mirror and update this plan there. No production-code edits.
- **Checks:** G1-G4, baseline SHA/status, doc byte equality, resolved resource ownership, hashed-input inventory; no service probes.
- **Rollback:** abandon this isolated planning/setup unit; preserve the live checkout and all user-owned artifacts.

### LB-02 - Characterize retained contracts before extraction

- **Start -> finish:** unprotected boundaries -> baseline fixtures for registry, imports, backend market API/WS contracts, availability/history and Generator preparation.
- **Scope:** focused tests under `backend/tests/`, `backend/tests/generator/`, root `tests/`; narrowly scoped frontend/Nautilus tests only if needed (directory: `backend_nautilus/tests/`). No production behavior changes.
- **Checks:** baseline matrix below; fake Binance/LLM, scheduler/recorders/storage/process spawning; capture keys, types, units, ordering, null/warmup/freshness and no-write assertions. Plan dependency/refusal assertions here; their observed RED and implementation belong together in LB-03/04.
- **Rollback:** revert only new characterization fixtures/tests/docs in the isolated branch; retain a readable baseline evidence record.

### LB-03 - Extract registry construction and break eager imports

- **Start -> finish:** retained callers instantiate replay -> retained worker/CLI bootstrap with unchanged registry semantics and no replay import.
- **Scope:** proposed `backend/registry_bootstrap.py`, `backtest/replay.py`, `backtest/__init__.py`, `generator/worker.py`, `scripts/llm_generator.py`, corresponding tests/docs.
- **Checks:** RED dependency test -> GREEN; same module order, registry keys/metadata, stub and `_backtest_mode`; no network or initialization change; shared helper imports succeed with replay unavailable. Preserve full-mode rejection and Generator status/provenance checks.
- **Rollback:** revert this extraction as one coherent unit; legacy execution remains available in source until LB-04. No runtime reload.

### LB-04 - Refuse old execution while preserving readers

- **Start -> finish:** old HTTP/CLI can dispatch -> explicit retirement contract with zero job/write side effects.
- **Scope:** `backend/api/routes.py`, legacy CLI execution paths listed above, approved audit entrypoints, boundary tests and usage docs; keep mixed CLI helpers/readers.
- **Checks:** RED/GREEN refusal tests for all inventoried valid modes/cache flags; stub task creation, DB writes, subprocesses and WS progress; retained history/availability/help and canonical callers still pass.
- **Rollback:** revert refusal implementation/tests together in the isolated branch; no production deployment or job cancellation is implied.

### LB-05 - Remove only execution-only leaves

- **Start -> finish:** unreachable old engine internals -> a smaller source graph with every surviving import resolved.
- **Scope:** conditional RETIRE rows only, execution-specific tests and obsolete diagnostic bodies; never delete shared loader/availability namespaces or cached data/results.
- **Checks:** repeat caller inventory including dynamic refs; migrate shared fidelity/validation/indicator coverage before removing tests; keep `backend/tests/test_backtest_determinism.py` and other live-module assertions. Prove no retained caller imports removed symbols.
- **Rollback:** revert leaf deletions plus their test changes as a unit; if readers still need metrics/report/config/simulator, retain them and explain why.

### LB-06 - Verify retained systems in isolated harnesses

- **Start -> finish:** local units pass -> retained contract/fixture matrix executed with explicit scope and gaps; canonical cache hash unchanged.
- **Scope:** test harnesses/fixtures and evidence only; no Nautilus/indicator/frontend production changes to make checks pass.
- **Checks:** isolated imports and stubbed service bootstrap, backend market API/WS/schema fixtures, Generator preparation, research availability, canonical replay and Cribado fixture smoke, frontend contracts, baseline/final hash and protected-path audit. External Hermes execution is not required or claimed.
- **Rollback:** revert only isolated harness changes; a regression returns to its owning code unit, never to a production DB/order rewind. Stop for scope-changing fixes.

### LB-07 - Record delivery evidence and hand off without deployment

- **Start -> finish:** verified isolated work -> reviewable local commits/slice map, clear retained/removed inventory, rollback and pending operator decisions.
- **Scope:** this plan and narrowly relevant operational docs; scoped feature-branch commits with tests alongside behavior; no push/PR/merge/cutover.
- **Checks:** commit SHA/file lists and additions+deletions, actual native policy outcome, no unexpected files/resources touched, all pending/skipped checks disclosed.
- **Rollback:** revert only isolated code/docs commits in reverse dependency order; keep data and live processes untouched.

## Verification matrix - planned, NOT executed

Inspect each test and all imported setup before invoking it. Temporary fixtures, `python -B`, disabled pytest cache and subprocess bytecode controls reduce side effects; they do not guarantee isolation.
`pytest.ini` defaults only to `backend/tests`; root `tests/`, Nautilus and frontend require explicit runners. There is no claim of a full-suite pass from focused tests.

| Boundary | Existing test anchors | Additional required evidence |
|---|---|---|
| Shared loading/availability | `backend/tests/test_data_loader.py`, `test_data_downloader.py`, `test_indicator_availability.py` | All paths point to temporary fixtures; no downloader network. Import shared submodules with replay absent. |
| Retained indicator/SignalEngine semantics | `backend/tests/test_backtest_determinism.py`, `test_replay_trade_aware.py`, `test_ai_collector_registry_keys.py` | Preserve meaningful module assertions even when a filename says replay; same registry bootstrap output. |
| Generator | `backend/tests/generator/test_legacy_engine_retired.py`, `test_worker_guard_order.py`, `test_strategy_intent_prompt.py`; `tests/test_indicator_catalog_warmup_determinism.py` | Update mocks away from replay; prepare canonical worker and CLI auto-run with stubbed storage/provider/process IO, not real generation. |
| API/WS, market/Hermes | `backend/tests/test_ws_server.py`, `test_depth_l2_raw_routes.py`; frontend `src/hooks/useDepthHistory.test.jsx`, `src/stores/signalsStore.test.js` | Sanitized backend market-data and root dashboard fixtures; isolated startup with fake lifecycle resources. Preserve interfaces used by external readers without claiming Hermes end-to-end coverage or requiring its source. Existing tests alone do not prove all WS contracts. |
| Research/history | `backend/tests/test_research_routes_contract.py`, `test_probability_klines_primary.py`, `test_probability_calendar.py` | Data-availability and historical backtest GET schemas preserved; missing/stale data remains honest. |
| Canonical API/live/Fleet boundaries | `backend_nautilus/tests/test_api_backtest.py`, `test_registry_bridge.py`, `test_fleet_routes.py`; frontend `src/hooks/useNautilusSessionState.test.js`, `src/hooks/useFleetState.test.ts` | Stubbed router/import checks; no live node, orders or external connection. |
| Replay/Cribado | `backend_nautilus/tests/test_backtest_determinism.py`, `test_cache_contract.py`, `test_cache_signal_parity.py` | Pin committed fixture data; require native replay smoke and screening signal behavior, not PnL certification or live parity. No production cache regeneration. |
| Cache identity | `backend_nautilus/tests/test_code_hash_coverage.py` | This file mutates temporary copies; compare real canonical hashes read-only. Quarantine source-mutating hash tests until made safe with scoped approval. |
| Frontend consumers | `frontend/src/components/generator/NautilusScreening.test.jsx`, `frontend/src/pages/FleetPage.test.jsx` plus anchors above | Existing contracts remain unchanged; add fixture tests only, no UI migration or build. |

### Supported command shapes for the future isolated workspace

**NOT EXECUTED.** Run only after all isolation/intake gates, safe setup review and an existing interpreter/dependencies are resolved. `python` below means that resolved environment, not an arbitrary system interpreter.
Set `PYTHONDONTWRITEBYTECODE=1` for test children and `RTB_FLOW_FORCE_CI_FIXTURE_DATA=1` for the existing [fixture resolver](../backend_nautilus/tests/fixtures/fixture_data.py); neither is a universal data-write guard.
Set test-only `RTB_SUPERVISOR_LOGS_DIR` to a dedicated temporary location before collection; never alter the live supervisor environment. Redirect all remaining paths identified in G2.

```powershell
# Focused shared/retained baseline (inspect fixtures first).
python -B -m pytest -p no:cacheprovider backend/tests/test_data_loader.py backend/tests/test_indicator_availability.py backend/tests/test_backtest_determinism.py
python -B -m pytest -p no:cacheprovider backend/tests/generator/test_legacy_engine_retired.py backend/tests/generator/test_worker_guard_order.py
python -B -m pytest -p no:cacheprovider backend/tests/test_research_routes_contract.py backend/tests/test_probability_klines_primary.py
python -B -m pytest -p no:cacheprovider tests/test_indicator_catalog_warmup_determinism.py
# Existing Nautilus environment, only if this isolated path is verified available.
.venv-nautilus/Scripts/python.exe -B -m pytest -p no:cacheprovider backend_nautilus/tests/test_code_hash_coverage.py backend_nautilus/tests/test_cache_contract.py
.venv-nautilus/Scripts/python.exe -B -m pytest -p no:cacheprovider backend_nautilus/tests/test_backtest_determinism.py::TestBacktestDeterminism::test_native_smoke_determinism_x3
.venv-nautilus/Scripts/python.exe -B -c "from backend_nautilus.backtest.cache import _compute_hash_for_backend_nautilus; print(_compute_hash_for_backend_nautilus())"
# From isolated frontend/, with already-installed authorized dependencies.
npm test -- src/components/generator/NautilusScreening.test.jsx src/hooks/useFleetState.test.ts src/pages/FleetPage.test.jsx
```

Use the same fixed fixtures/config on the baseline and candidate. The native smoke runs replay subprocesses and writes temporary results: inspect child defaults, credentials, bytecode, funding inputs and output paths first. New contract/refusal tests need their exact commands recorded after creation, not invented now.
Full scopes documented in CLAUDE are `pytest`, `pytest tests`, Nautilus `-m pytest backend_nautilus/tests`, and frontend `npm test`. Before full suites, forecast time/CPU/RAM/disk and side effects once, protect live-service capacity, inventory source-mutating/network tests and pause if safe execution is not possible.
`scripts/run_full_nautilus_suite.py` guards against active cache builds and writes logs, but does NOT isolate every test; never invoke it unchanged merely because the guard exists. No build is allowed. Independent dependency installation is allowed only in the isolated worktree under the owner follow-up and its disk/resource constraints.

## Delivery, stop conditions and completion

Delivery default is **ask-on-risk**. Authored additions PLUS deletions will likely exceed 400 lines; exact totals await LB-01. Approximate 400 lines per work unit is advisory, not a reason to omit tests or invent abstractions.
Prospective slices: **A** retained characterization + bootstrap/eager-import decoupling (LB-02/03); **B** explicit execution refusal + client docs (LB-04); **C** proven leaf removal + retained verification/handoff (LB-05/06/07). LB-01 evidence accompanies the first slice.
Owner chose `feature-branch-chain` for local delivery: keep ordered work-unit commits on this isolated branch. If a coherent deletion cannot be sliced safely, request an explicit size exception rather than artificial fragmentation. No PR creation is authorized by that choice alone.
Use local feature-branch Conventional work-unit commits only, with tests/docs and rollback boundary; never AI attribution or `Co-Authored-By`. Do not stage user-owned untracked files. Record per-slice commits, actual changed lines and chosen strategy once resolved.
Honor native user-owned RDD mode and ordinary hooks/checks using PI-supported bindings. If enabled, follow returned native assessment/consent/gates for exact committed slices; if disabled, no review launch or reactivation. Missing tooling/authority is disclosed, never fabricated approval; do not change runtime/provider to bypass it.

**STOP** on a required change to the protected market-data boundary, contradictory evidence about consumer use, unsafe setup/paths/IO, missing interpreter or conflicting TDD, hashed-source edits/hash drift, unexpected affected shared callers, contract regression, unresolved delivery choice, review authority failure, or any requirement to change live services/Nautilus behavior. An unknown exact Hermes endpoint list alone is not a stop condition. Ask one focused question when genuinely blocked and wait; preserve state.
Rollback means reverting isolated code/tests/docs in dependency order, not deleting data, rolling back orders, changing DB schemas, cancelling production jobs, restarting services or switching the live checkout. If an accidental production side effect occurs, stop and report it; do not attempt an unauthorized corrective operation.

Completion requires: all retained contracts checked against sanitized fixtures; zero surviving callers of removed symbols; explicit refusal with zero execution side effects; shared namespace imports and Generator preparation working; canonical fixture checks and unchanged cache hash; scoped commits with actual evidence and all skips/failures visible.
An unavailable required check leaves a gate open, not a pass. No runtime parity, profitability, CPU/RAM/disk savings or live service-availability claims are authorized by this source-only plan or by isolated fixture results.
PI returns in Spanish: worktree/branch/base and commits; kept/extracted/retired files; exact checks/results; cache-hash comparison; backend market-data boundary evidence and any unverified external compatibility; protected-resource audit; unresolved gates; rollback boundary and next human decision. End with a handoff, **not** automatic merge, restart, deployment or service cutover.

---

## Delivered state (LB-07 — appended after implementation; the plan text above is the frozen contract, unaltered)

This section records what was actually delivered on `feat/legacy-backtester-retirement` in the isolated worktree `C:/Users/Administrator/Desktop/RTB-Flow-legacy-retirement` (base `master` `822f91e94aad84b57356ddda169e6b714a3fea42`). It reports branch evidence only; it makes no production or Hermes claim.

### Retired state on this branch

- Deleted modules: `backend/backtest/replay.py`, `simulator.py`, `metrics.py`, `report.py`, `config.py`, `indicator_cache.py` and `backend/execution/backtest_executor.py`.
- Retained in `backend/backtest/`: `data_loader.py` (`DataLoader`), `data_downloader.py`, `indicator_availability.py`, `retirement.py`, and the frozen `indicator_coverage.json` / `indicator_coverage_effective.json` (zero runtime readers; the Nautilus runner emits current coverage as `metrics["indicator_coverage"]`).
- `backend/registry_bootstrap.py` is the only registry construction path (`build_backtest_registry()`), semantically identical to the old `BacktestReplay._setup_modules()` (general then orderflow, `_backtest_mode=True`, no-network REST stub, no depth module).
- Refusal contract, single source `backend/backtest/retirement.py`: HTTP 410 with detail `{success:false, status:"retired", code:"legacy_backtest_retired", message, replacement:"scripts/run_backtest_nautilus.py"}` on `POST /api/backtest/run` and `POST /api/backtest/cancel`; `GET /api/backtest/status` keeps its no-job `{"status":"idle"}` shape (200); `scripts/run_backtest.py` prints the same JSON on stderr and exits 2 before any engine import/DB/log (`--help` and `--info` still work; `--build-cache`/`--build-cache-dir` no longer exist); `scripts/llm_generator.py submit` refuses the same way with exit 2 while `start-run`/`status`/`results`/`auto-run` keep working; the five legacy diagnostics (`audit_indicator_coverage.py`, `audit_indicator_edge.py`, `_repro_audit.py`, `profile_cache_replay.py`, `test_simulator_refactor.py`) are refusal stubs (exit 2), and `audit_indicator_edge.py` still exports the pure pandas `compute_per_strategy_metrics` because a canonical Nautilus test imports it.
- The legacy Indicator Stream Cache is a physically deleted subsystem: `DailyCacheBuilder`/`CacheBuilder`/`CacheReader`/`replay_strategy_from_cache` no longer exist. `GET /api/cache/status` remains as a filename-counting metadata reader (`coverage_method=filename_estimate`).
- Unchanged on this branch: the canonical Nautilus engine (`backend_nautilus/`), Cribado cache, Replay Nautilus, live/paper/testnet/mainnet lanes, the AI module, recorders, SignalEngine, indicators, frontend and the Hermes-facing market API/WS. Canonical Cribado cache hash stayed `1a8f1ee455456b3e` with zero hashed sources edited.

### Commit chain (local work-unit commits, oldest first)

`82263d0` → `2bb014f` → `64fae2d` → `53f1bfe` → `8a6b482` → `a95d922` → `a04a1c2` → `1030831` → `efdf2c6` → `f848cd7` → `24754f0` → `ad42d1b` → `e3b3ea5` → `6254578` (LB-07 operator docs) → `44910eb` (delivery record closure) → `9d440ad` (generator test credential isolation) → `a47395d` → `60f60b8` (evidence records) → `c7c3a70` (scoped final fix+docs).

Full SHAs and per-unit rollback boundaries are recorded in `odd/tasks/legacy-backtester-retirement.md` in this worktree.

### Plan-vs-checkout corrections found during implementation

The plan was written from the live baseline's prose, and several named surfaces do not exist in this checkout. Implementation followed the measured surface:

- The plan names `POST /api/backtest/run-async`, `GET /api/backtest/stream`, `GET /api/backtest/status/{task_id}`, `DELETE /api/backtest/cancel/{task_id}` and a `BacktestRequest` schema. None exist here (`rg` finds no such routes or schema). The real surface is `POST /backtest/run` (all-Query params), `GET /backtest/status` (no path param) and `POST /backtest/cancel` (no path param).
- The plan names `replay._replay_range`, `_load_range_parallel`, `_load_agg_trades_for_range`, `_build_symbol_paths`, `_set_async_kline_fetcher` and `_current_bucket_ts`. None exist; LB-03/LB-05 worked from the actual `replay.py` symbols before deletion.
- The plan names `scripts/audit_backtest_parity.py`, `audit_exit_order_fidelity.py`, `compare_backtest_engines.py` and `compare_three_way.py`. None exist in `scripts/`; no parity scripts were retired or needed retirement.

### Self-caught deviation, corrected

Commit `a04a1c2` (LB-04) wrongly retired `GET /api/backtest/status` with 410, contradicting the plan's inventory row ("preserve the no-job `{"status":"idle"}` shape"). Commit `f848cd7` restores the 200 `{"status":"idle"}` contract with no job-state access, and the refusal test was re-pointed (RED observed as `410 != 200`). Run/cancel keep their 410.

### Verification observed on the branch (source: `odd/tasks/legacy-backtester-retirement.md`, LB-06 matrix)

- `pytest backend/tests -q` → **2247 passed, 0 skipped** (168s).
- `pytest tests -q` → **614 passed, 1 skipped, 6 failed**; the 6 are pre-existing `ANTHROPIC_API_KEY` credential failures reproduced identically on the clean base.
- Canonical anchors (determinism, cache contract, cache signal parity, code hash coverage, registry bridge, api backtest, fleet routes) → **153 passed**.
- Frontend contracts (6 files) → **64 passed**.
- `pytest backend_nautilus/tests --collect-only -q` → **5991 before and 5991 after** the ad-hoc A/B tool neutralization (no canonical test lost).
- Canonical Cribado hash recomputed after the whole branch: **`1a8f1ee455456b3e`**, identical to the LB-01 baseline; zero hashed production paths in the branch diff.

### Pending operator decisions

1. The 6 `tests/test_llm_nautilus_dispatch.py` failures need an ambient `ANTHROPIC_API_KEY` (not allowed in the isolated environment) or a migration to a stubbed provider — a scope change left to the owner.
2. The five ad-hoc A/B tools under `backend_nautilus/tests/` (`_ab_*`, `_dump_old_runner.py`) hardcode `C:/Users/ramir/...` paths and are non-runnable on this machine; deleting them is an owner decision because they live inside the canonical tree.
3. Native review could not run for the whole-branch candidate: the provider returned `lens_context_budget_exceeded` (terminal per the review contract). Reducing candidate scope or running per-slice reviews is the owner's call.
4. No push, PR, merge, deployment or service cutover was performed or authorized by this delivery.

> The four items above are historical as written at their time. They are corrected by the **Final closure / superseding acceptance** below, which reflects the current branch state; the text above is kept unaltered as history.

### Final closure / superseding acceptance (ordinary policy)

Review mode: clone-local RDD OFF by explicit owner choice (global ON). Native approval is **no longer requested** for this closure; the earlier native-review failures were superseded, not passed, no native approval was invented, and the JD budget was not restarted. Acceptance is ordinary policy: applicable isolated tests plus the standalone independent Judgment Day below.

Corrections to the pending decisions above:

1. The 6 root `tests/test_llm_nautilus_dispatch.py` credential failures are **FIXED** by the `9d440ad` test mock (provider seam). The root suite stands at **620 passed, 1 skipped** — reused evidence, that tree unchanged since.
2. Native approval is no longer requested or required for this closure (see review-mode note above).
3. The ad-hoc canonical A/B artifacts under `backend_nautilus/tests/` — six `_ab_*.py` scripts, `_dump_old_runner.py`, and the six `_dump_*`/`_instr_*`/`_signals_*` JSON samples (13 tracked files) — were **deleted** by the owner-authorized LB-08 work unit. No replacement stubs were created and recovery is via Git; the historical pending-deletion note above stays as history and is superseded by this line.
4. Frontend contracts **64 passed** and fixed-fixture Nautilus anchors **153 passed** are unchanged candidate evidence, **not rerun now** — no changes to those trees since the prior runs.

Standalone independent Judgment Day (initial complete diff, base `822f91e..60f60b8`):

- Judge A `mujbwx0r-1-tyz8`: two INFO WARNING findings, JD-A-001 and JD-A-002. Judge B `mujbx9iz-2-7ubc`: one HIGH finding, JD-B-001.
- JD-B-001 was reproducible pre-fix: an explicit `--collect-only` run of the retired simulator harness script returned `INTERNALERROR` with exit 3, separately confirmed.
- Owner authorized the main guard and its test only. Round 1 of max 2 changed `scripts/test_simulator_refactor.py` and added `backend/tests/test_retired_simulator_harness.py` (commit `c7c3a70980a5808080ca539da3a19db36c5602fc`).
- Rejudgment: both Judge B (earlier) and Judge A (now), independently and scoped to the fix, returned `{resolutions:[{id:JD-B-001,outcome:verified}]}`.

Fresh isolated verification (this closure only):

- `.venv-nautilus/Scripts/python.exe -B -m pytest -p no:cacheprovider backend/tests -q` → **2248 passed, 0 skipped, 2 warnings**, exit 0.
- `scripts/test_simulator_refactor.py` with explicit `--collect-only` → **0 items, exit 5**, without `INTERNALERROR` (pytest "no tests collected"; not a PASS).
- Direct CLI invocation → **exit 2** with JSON `code: legacy_backtest_retired`.
- Canonical Cribado hash **1a8f1ee455456b3e** unchanged; protected paths not modified.

Not run and not claimed: full Nautilus suite, live Hermes, external paper/real, visual QA. No build, push, merge, deployment or cache regeneration was performed.

Rollback: `git revert` of the final work-unit commit(s) on this branch only; for full rollback revert the earlier chain in reverse order (see LB-07). No history rewrite; older evidence in this plan stays as written at its time.
