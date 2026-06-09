# Nautilus Cache Docs Playbook Specification

## Purpose

Define the documentation contract for Nautilus cache usage, cache-mode trust semantics, and the screening benchmark playbook. This change is documentation-only and exists to prevent operators and future agents from treating cache-backed Nautilus screening output as validation-grade trading evidence.

## Requirements

### Requirement: Documentation-Only Scope Guard

The change MUST only modify documentation and OpenSpec artifacts. It MUST NOT modify runtime code, tests, scripts, API implementation, UI implementation, trading math, indicator math, strategy evaluation, order/fill semantics, paper/live execution, L2/depth behavior, or legacy `backend/` trading behavior.

#### Scenario: Documentation slice is reviewed

- GIVEN the change is prepared for review
- WHEN the changed files are inspected
- THEN all changed files MUST be documentation or OpenSpec artifacts
- AND no runtime, test, script, API, UI, or trading behavior file MUST be changed

#### Scenario: Helper script is considered

- GIVEN the benchmark playbook can be documented with existing commands
- WHEN implementation scope is evaluated
- THEN the change MUST NOT add a helper script or benchmark runner
- AND the playbook MUST remain a manual documentation workflow

### Requirement: Current Source-of-Truth Documentation

The documentation MUST identify `docs/NAUTILUS_BACKTESTER_USAGE.md` as the detailed operator source of truth for Nautilus backtester cache modes and screening benchmark commands. Secondary docs MUST point to that playbook instead of duplicating the full command set.

#### Scenario: Operator looks for cache benchmark instructions

- GIVEN an operator needs Nautilus cache screening benchmark instructions
- WHEN they consult the Nautilus documentation set
- THEN the detailed commands and expected metadata MUST be available in `docs/NAUTILUS_BACKTESTER_USAGE.md`
- AND roadmap, migration, project-guidance, or legacy-cache docs SHOULD link or point to that source instead of repeating the full playbook

#### Scenario: A secondary doc mentions Nautilus cache usage

- GIVEN a secondary documentation file mentions Nautilus cache workflows
- WHEN the mention includes operational guidance
- THEN it MUST direct readers to the current Nautilus usage playbook
- AND it MUST NOT introduce conflicting source-of-truth commands or cache semantics

### Requirement: Nautilus Cache Modes and Paths Documentation

The usage documentation MUST describe the supported Nautilus cache mode choices, their trust level, and their default paths. It MUST distinguish Nautilus-native cache from the legacy indicator cache bridge.

#### Scenario: Cache modes are documented

- GIVEN the operator reads the cache-mode section
- WHEN cache options are listed
- THEN the docs MUST name fresh replay with no cache, Nautilus-native cache, and legacy indicator bridge modes
- AND they MUST identify Nautilus-native cache as `nautilus_native`
- AND they MUST identify the legacy bridge as `legacy_indicator_bridge` or `cache_mode=legacy`

#### Scenario: Cache paths are documented

- GIVEN cache paths are documented
- WHEN the operator compares native and legacy cache storage
- THEN Nautilus-native cache MUST be documented under `data/nautilus_indicator_cache/btcusdt_precise`
- AND legacy indicator cache MUST be documented under `data/indicator_cache/btcusdt_precise`
- AND the docs MUST NOT imply that the two locations are interchangeable

#### Scenario: Native cache strictness is documented

- GIVEN a Nautilus-native cache evaluation is described
- WHEN missing, stale, or invalid cache artifacts are discussed
- THEN the docs MUST state that Nautilus-native cache evaluation hard-fails
- AND they MUST state that it does not silently fall back to fresh replay or legacy cache

### Requirement: SCREENING Versus VALIDATED Language

Documentation MUST consistently classify every cache-backed Nautilus result as `SCREENING` and MUST document fresh Nautilus replay without cache flags as the validation path. Cache-backed output MUST NOT be described as final edge proof.

#### Scenario: Native cache result is described

- GIVEN a successful `--use-nautilus-cache` run is documented
- WHEN expected results are listed
- THEN `result_class=SCREENING` MUST be included
- AND `cache_source=nautilus_native` MUST be included
- AND the docs MUST state that fresh Nautilus replay is required before treating a candidate as validated

#### Scenario: Legacy bridge result is described

- GIVEN a legacy bridge cache run is documented
- WHEN expected results are listed
- THEN `result_class=SCREENING` MUST be included
- AND `cache_source=legacy_indicator_bridge` MUST be included
- AND the docs MUST warn that the bridge is deprecated or compatibility screening, not native cache validation

#### Scenario: Fresh replay result is described

- GIVEN a fresh Nautilus replay command is documented with no cache flags
- WHEN expected results are listed
- THEN the docs MAY describe the result as `VALIDATED` when gates pass
- AND they MUST identify `cache_source=none` or null as the cache provenance
- AND they MUST NOT require cache artifacts for validation-grade replay

### Requirement: Benchmark Playbook Command Coverage

The Nautilus usage playbook MUST include benchmark commands and expected output metadata for the required screening and validation workflow. The playbook MUST include metadata expectations only and MUST NOT promise elapsed-time or speed targets.

#### Scenario: Required command categories are present

- GIVEN the playbook is reviewed
- WHEN command coverage is checked
- THEN it MUST include commands for fidelity gates, native cache build dry-run, native cache build for screening, native cache evaluation, legacy bridge evaluation, fresh compat replay, fresh native replay, and determinism/parity gates
- AND commands SHOULD use the Nautilus virtualenv path explicitly

#### Scenario: Native cache evaluation metadata is documented

- GIVEN the native cache evaluation command is documented
- WHEN expected output is listed
- THEN the docs MUST require successful output to include `result_class=SCREENING`, `cache_source=nautilus_native`, requested and validated dates, cache directory, code hash, actor plan hash, execution mode, `validation_status=valid`, and `result_usage=SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED`

#### Scenario: Benchmark speed target is proposed

- GIVEN the playbook includes benchmark commands
- WHEN expected results are documented
- THEN the docs MUST NOT introduce elapsed-time, throughput, or speed targets
- AND any prior timing note, if included, MUST be clearly framed as an observation rather than an acceptance target

### Requirement: API and UI Cache Mode Documentation

The documentation MUST describe the API and UI cache-mode contract using explicit `cache_mode` semantics. It MUST explain `none`, `nautilus_native`, and `legacy`, and it MUST clarify the deprecated boolean compatibility behavior.

#### Scenario: API request documentation is reviewed

- GIVEN the API request example or field table is reviewed
- WHEN cache configuration is described
- THEN it MUST document `cache_mode` values `none`, `nautilus_native`, and `legacy`
- AND it MUST document `cache_dir` where relevant
- AND it MUST state that deprecated `use_indicator_cache` compatibility maps to the legacy bridge rather than Nautilus-native cache

#### Scenario: API response documentation is reviewed

- GIVEN API response metadata is documented
- WHEN a cache-backed response is described
- THEN it MUST include result class and cache source semantics
- AND it MUST distinguish `nautilus_native`, `legacy_indicator_bridge`, and no-cache responses

#### Scenario: UI selector documentation is reviewed

- GIVEN the UI cache selector is documented
- WHEN selector options are explained
- THEN the docs MUST map UI choices to the same cache modes used by the API
- AND they MUST describe cache-backed choices as screening-only

### Requirement: Roadmap and Completion Status Accuracy

Nautilus roadmap and completion documentation MUST reflect that strict Nautilus-native cache contract and explicit API/UI cache-mode clarity are complete, while remaining migration blockers stay visible.

#### Scenario: Completion plan is reviewed

- GIVEN `docs/NAUTILUS_COMPLETION_PLAN.md` is updated
- WHEN cache status is inspected
- THEN it MUST show strict Nautilus-native cache contract and API/UI explicit cache mode as completed work
- AND it MUST keep unresolved blockers visible, including same-path paper/live, planner parity, L2/depth, mass batch or Generator integration, and stable benchmark targets

#### Scenario: Native execution roadmap is reviewed

- GIVEN `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` is updated
- WHEN cache work is described
- THEN it MUST separate completed cache contract/API clarity from pending batch, performance, or Generator work
- AND it MUST preserve the two-lane invariant of cache-backed `SCREENING` and fresh replay validation

### Requirement: Historical Migration Document Treatment

`docs/MIGRACION_NAUTILUS.md` MUST be marked historical or superseded for current Nautilus backtester/cache operation. It MUST point readers to current source-of-truth docs rather than being maintained as a parallel live operational guide.

#### Scenario: Migration document is opened

- GIVEN a reader opens `docs/MIGRACION_NAUTILUS.md`
- WHEN they look for current Nautilus backtester or cache guidance
- THEN the document MUST clearly indicate that it is historical or superseded for current cache operation
- AND it MUST point to `docs/NAUTILUS_BACKTESTER_USAGE.md` and `docs/NAUTILUS_COMPLETION_PLAN.md`

#### Scenario: Stale no-cache statement exists

- GIVEN the migration document contains older claims that Nautilus has no indicator cache or should use only legacy batch evaluation
- WHEN the document is updated
- THEN those claims MUST be removed, corrected, or covered by a supersession note that prevents operator confusion

### Requirement: CLAUDE Pointer-Only Rule

`CLAUDE.md` MUST contain at most a short pointer to the Nautilus screening benchmark playbook and MUST NOT duplicate the detailed command sequence.

#### Scenario: Project guidance is updated

- GIVEN `CLAUDE.md` is changed for this slice
- WHEN the Nautilus cache or benchmark guidance is reviewed
- THEN it MUST point readers to `docs/NAUTILUS_BACKTESTER_USAGE.md`
- AND it MUST NOT duplicate the full benchmark command set or expected metadata matrix

### Requirement: Legacy Indicator Cache Documentation Boundary

If `docs/INDICATOR_CACHE.md` is changed, it MUST preserve its legacy-cache scope and MUST clarify that Nautilus-native cache is documented in the Nautilus usage playbook.

#### Scenario: Legacy cache doc is touched

- GIVEN `docs/INDICATOR_CACHE.md` is modified
- WHEN its scope is reviewed
- THEN it MUST identify the documented cache as the legacy `backend/` indicator cache and Generator workflow
- AND it MUST point Nautilus-native cache readers to `docs/NAUTILUS_BACKTESTER_USAGE.md`
- AND it MUST NOT describe legacy cache as Nautilus-native cache

### Requirement: Review Workload Control

The documentation update SHOULD stay within the configured review budget by centralizing detailed benchmark content in the usage playbook and using concise pointers or status updates elsewhere. If the budget is exceeded, the change MUST include a clear review rationale.

#### Scenario: Review size is within budget

- GIVEN the completed docs-only change is ready for review
- WHEN changed lines are estimated
- THEN the change SHOULD stay at or below the configured 400 changed-line review budget
- AND duplicated benchmark command blocks outside `docs/NAUTILUS_BACKTESTER_USAGE.md` SHOULD be avoided

#### Scenario: Review size exceeds budget

- GIVEN the completed docs-only change exceeds the configured review budget
- WHEN it is prepared for review
- THEN the change MUST explain why the extra documentation is necessary
- AND it SHOULD identify whether splitting into a follow-up documentation slice would reduce review risk
