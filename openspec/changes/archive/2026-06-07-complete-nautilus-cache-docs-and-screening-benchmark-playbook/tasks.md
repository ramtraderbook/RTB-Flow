# Tasks: Complete Nautilus Cache Docs and Screening Benchmark Playbook

**Change ID:** `complete-nautilus-cache-docs-and-screening-benchmark-playbook`  
**Type:** Documentation-only  
**Scope guard:** No code, tests, scripts, API/UI implementation, builds, runtime behavior, trading math, or cache mechanics changes.

## Review Workload Forecast

| Field | Value |
|-------|-------|
| Estimated changed lines | 220–390 if commands stay centralized; up to ~416 if optional banner/status prose expands |
| 400-line budget risk | Medium |
| Chained PRs recommended | No |
| Suggested split | Single PR; defer optional `docs/INDICATOR_CACHE.md` banner if projected diff nears 400 lines |
| Delivery strategy | single-pr |
| Chain strategy | pending |

Decision needed before apply: No
Chained PRs recommended: No
Chain strategy: pending
400-line budget risk: Medium

## 1. Proposal / Scope Confirmation

- [x] 1.1 Confirm the apply scope is strictly docs-only and limited to these candidate files: `docs/NAUTILUS_BACKTESTER_USAGE.md`, `docs/NAUTILUS_COMPLETION_PLAN.md`, `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`, `docs/MIGRACION_NAUTILUS.md`, optional `docs/INDICATOR_CACHE.md`, pointer-only `CLAUDE.md`, and OpenSpec artifacts under `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/`.
- [x] 1.2 Confirm forbidden paths remain untouched during apply: `backend/`, `backend_nautilus/`, `frontend/`, `scripts/`, `tests/`, `backend/tests/`, `backend_nautilus/tests/`, `data/`, `results/`, and `logs/`.
- [x] 1.3 Confirm binding decisions before editing: detailed commands live only in `docs/NAUTILUS_BACKTESTER_USAGE.md`; `docs/MIGRACION_NAUTILUS.md` is historical/superseded; `CLAUDE.md` is pointer-only; no speed/timing targets; no helper scripts.

## 2. Spec / Acceptance Mapping

- [x] 2.1 Map each requirement in `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/specs/nautilus-cache-docs-playbook/spec.md` to the target doc section before editing.
- [x] 2.2 Use `docs/NAUTILUS_BACKTESTER_USAGE.md` as the single source of truth for CLI/API/UI cache modes, paths, trust semantics, benchmark commands, and expected metadata.
- [x] 2.3 Keep secondary docs to status, historical treatment, or pointers only; do not duplicate benchmark command blocks outside `docs/NAUTILUS_BACKTESTER_USAGE.md`.

## 3. Design / Workload Checkpoint

- [x] 3.1 Read current target docs before editing: `docs/NAUTILUS_BACKTESTER_USAGE.md`, `docs/NAUTILUS_COMPLETION_PLAN.md`, `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`, `docs/MIGRACION_NAUTILUS.md`, `docs/INDICATOR_CACHE.md`, and `CLAUDE.md`.
- [x] 3.2 Estimate changed lines after drafting `docs/NAUTILUS_BACKTESTER_USAGE.md`; if the projected total exceeds 400 changed lines, stop and defer optional `docs/INDICATOR_CACHE.md` or non-essential roadmap prose.
- [x] 3.3 Preserve the design invariant in every touched file: Nautilus cache-backed runs are `SCREENING`; validation requires fresh Nautilus replay without cache flags.

## 4. Apply Phase — Documentation Updates

### 4.1 `docs/NAUTILUS_BACKTESTER_USAGE.md` primary playbook

- [x] 4.1.1 Add or refresh a top-level source-of-truth note stating this guide owns Nautilus backtester CLI/API/UI cache-mode semantics and the screening benchmark playbook.
- [x] 4.1.2 Update the CLI arguments table to include current operational flags: `--execution-mode`, `--planner-mode`, `--max-ticks`, `--use-nautilus-cache`, `--cache-dir`, `--use-indicator-cache`, `--force-native`, and `--parity-report`.
- [x] 4.1.3 Add a cache modes/trust semantics table covering fresh replay, Nautilus-native cache, and legacy bridge with CLI flag, API `cache_mode`, UI label, output `cache_source`, default path, `result_class`, and trust level.
- [x] 4.1.4 State native cache rules explicitly: `cache_mode=nautilus_native` uses `data/nautilus_indicator_cache/btcusdt_precise`, is `SCREENING` only, requires compatible execution mode, and hard-fails on missing/stale/invalid cache instead of silently falling back.
- [x] 4.1.5 State legacy bridge rules explicitly: `--use-indicator-cache` / `cache_mode=legacy` uses `data/indicator_cache/btcusdt_precise`, reports `cache_source=legacy_indicator_bridge`, is deprecated compatibility screening, and is not native validation.
- [x] 4.1.6 Replace or expand benchmark content into a `Screening Benchmark Playbook` section with commands and expected metadata for fidelity gates, native cache dry-run, native cache build, native cache evaluation, legacy bridge evaluation, fresh compat replay, fresh native replay, and determinism/parity gates.
- [x] 4.1.7 Ensure every cache-backed expected result says `result_class=SCREENING`, and fresh replay expected results say no cache flags plus `cache_source=none` or API null/no-cache provenance.
- [x] 4.1.8 Document native cache `cache_stats` expectations: requested/validated dates, cache directory, code hash, actor plan hash, execution mode, `validation_status=valid`, and `result_usage=SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED`.
- [x] 4.1.9 Update API request/response docs to use `cache_mode=none|nautilus_native|legacy`, optional `cache_dir`, response `result_class`, response `cache_source`, response `cache_stats`, and deprecated `use_indicator_cache=true` mapping to legacy bridge.
- [x] 4.1.10 Update UI flow docs so cache selector labels map to the same API modes and mark cache-backed selections as screening-only.
- [x] 4.1.11 Remove or reword any Nautilus benchmark speed/timing target in this playbook; if prior durations are mentioned, label them non-normative observations only.

### 4.2 `docs/NAUTILUS_COMPLETION_PLAN.md` status refresh

- [x] 4.2.1 Update cache status to show strict Nautilus-native cache contract is done for manual/bounded `SCREENING`, with final validation still requiring fresh replay.
- [x] 4.2.2 Update API/UI status to show explicit `cache_mode=none|nautilus_native|legacy` is done and deprecated boolean compatibility maps to legacy bridge.
- [x] 4.2.3 Keep unresolved blockers visible: same-path paper/live, planner parity, L2/depth, mass batch or Generator integration, and stable benchmark targets.
- [x] 4.2.4 Add a concise pointer to `docs/NAUTILUS_BACKTESTER_USAGE.md` for current cache commands, API/UI cache-mode semantics, and screening benchmark workflow.

### 4.3 `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` roadmap refresh

- [x] 4.3.1 Split cache work into completed strict native cache contract/API clarity and pending batch/performance/Generator work.
- [x] 4.3.2 Mark legacy cache bridge as retained/deprecated compatibility screening, not a native validation path.
- [x] 4.3.3 Preserve the two-lane invariant: Lane A cache-backed `SCREENING`; Lane B fresh replay validation.
- [x] 4.3.4 Remove or replace current acceptance language that sets speed targets such as fixed `<15 min` goals; describe reproducible benchmark reports as future work instead.
- [x] 4.3.5 Update pointers so `docs/NAUTILUS_BACKTESTER_USAGE.md` is the current backtester/cache playbook and `docs/MIGRACION_NAUTILUS.md` is historical context.

### 4.4 `docs/MIGRACION_NAUTILUS.md` historical/superseded treatment

- [x] 4.4.1 Add a prominent historical/superseded banner near the top explaining this file is not the current source for Nautilus backtester/cache/API/UI operation.
- [x] 4.4.2 Point readers to `docs/NAUTILUS_BACKTESTER_USAGE.md`, `docs/NAUTILUS_COMPLETION_PLAN.md`, and `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` for current guidance.
- [x] 4.4.3 Correct or annotate stale “Sin indicator cache” / “no Nautilus cache” statements so readers understand those claims are historical and superseded.
- [x] 4.4.4 Do not add benchmark commands to this historical document.

### 4.5 Optional `docs/INDICATOR_CACHE.md` boundary note

- [x] 4.5.1 Deferred by 4.5.3 because the projected diff reached the review budget; no banner was added to `docs/INDICATOR_CACHE.md` in this slice.
- [x] 4.5.2 Deferred by 4.5.3; Nautilus-native cache readers are pointed to `docs/NAUTILUS_BACKTESTER_USAGE.md` from the touched Nautilus docs instead.
- [x] 4.5.3 If projected diff nears 400 changed lines, skip this optional file and leave it for a follow-up docs slice.

### 4.6 `CLAUDE.md` pointer-only update

- [x] 4.6.1 Add only a short pointer near the Nautilus backtest or cache guidance directing agents/operators to `docs/NAUTILUS_BACKTESTER_USAGE.md` for the screening benchmark playbook.
- [x] 4.6.2 Include the invariant in one sentence: any Nautilus cache run is `SCREENING`; finalists require fresh Nautilus replay without cache flags.
- [x] 4.6.3 Do not duplicate benchmark commands, metadata matrices, or long cache-mode tables in `CLAUDE.md`.

## 5. Verify Phase — Read/Ripgrep Only, No Builds

- [x] 5.1 Use `read` on each touched file to manually confirm scope and wording: `docs/NAUTILUS_BACKTESTER_USAGE.md`, `docs/NAUTILUS_COMPLETION_PLAN.md`, `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`, `docs/MIGRACION_NAUTILUS.md`, optional `docs/INDICATOR_CACHE.md`, and `CLAUDE.md`.
- [x] 5.2 Run this consistency command to confirm required terms appear in the expected docs:

```bash
rg -n "SCREENING|VALIDATED|cache_source|cache_mode|nautilus_native|legacy_indicator_bridge" docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md CLAUDE.md
```

- [x] 5.3 Run this stale-claim command and review every hit for historical/superseded context or removal:

```bash
rg -n "Sin indicator cache|no indicator cache|silently fall back|forces fresh replay|<15 min|15-30s|speed target" docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md docs/INDICATOR_CACHE.md
```

- [x] 5.4 Run this command to confirm detailed benchmark commands are centralized in the usage guide and not duplicated in secondary docs:

```bash
rg -n "scripts/run_fidelity_gates.py|scripts/build_cache_nautilus.py|scripts/run_backtest_nautilus.py" docs/NAUTILUS_BACKTESTER_USAGE.md docs/NAUTILUS_COMPLETION_PLAN.md docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md docs/MIGRACION_NAUTILUS.md CLAUDE.md docs/INDICATOR_CACHE.md
```

- [x] 5.5 Use `read` to verify `CLAUDE.md` contains only a pointer and no full benchmark command blocks.
- [x] 5.6 Use `read` to verify `docs/MIGRACION_NAUTILUS.md` has the historical/superseded banner before stale operational content.
- [x] 5.7 Do not run builds, runtime tests, helper scripts, cache builders, backtests, or frontend commands for this docs-only change.

## 6. Archive / Sync Phase

- [x] 6.1 Update this `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/tasks.md` checklist as tasks are completed during apply/verify.
- [x] 6.2 Before archive, ensure the implementation summary names all touched docs and confirms no runtime files changed.
- [x] 6.3 Archive/sync the OpenSpec change only after docs verification passes and any required review decision is resolved.
- [x] 6.4 If Engram memory tools are available in the apply/verify session, save the completed tasks/progress under topic key `sdd/complete-nautilus-cache-docs-and-screening-benchmark-playbook/tasks`.
