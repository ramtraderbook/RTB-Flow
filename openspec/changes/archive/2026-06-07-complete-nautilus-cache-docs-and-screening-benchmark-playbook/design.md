# Design: Complete Nautilus Cache Docs and Screening Benchmark Playbook

**Change ID:** `complete-nautilus-cache-docs-and-screening-benchmark-playbook`  
**Phase:** SDD design  
**Type:** Documentation-only  
**Date:** 2026-06-06

---

## 1. Executive Summary

This design centralizes current Nautilus cache and benchmark guidance in `docs/NAUTILUS_BACKTESTER_USAGE.md`, marks older migration guidance as historical, and updates roadmap/status docs to reflect the completed strict Nautilus-native cache contract plus explicit API/UI `cache_mode` semantics.

The key operator invariant is repeated but not duplicated as full command blocks outside the usage guide:

> **Nautilus cache is SCREENING only. Final candidate validation requires fresh Nautilus replay with no cache flags.**

No runtime behavior, scripts, tests, API/UI implementation, trading math, or cache mechanics will change.

---

## 2. Design Inputs Read

- `openspec/config.yaml`
- `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/exploration.md`
- `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/proposal.md`
- `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/specs/nautilus-cache-docs-playbook/spec.md`
- `docs/NAUTILUS_BACKTESTER_USAGE.md`
- `docs/NAUTILUS_COMPLETION_PLAN.md`
- `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
- `docs/MIGRACION_NAUTILUS.md`
- `docs/INDICATOR_CACHE.md`
- Relevant implementation references for current docs accuracy:
  - `scripts/run_backtest_nautilus.py`
  - `scripts/build_cache_nautilus.py`
  - `backend_nautilus/api/backtest_routes.py`
  - `frontend/src/components/nautilus/NautilusPanel.jsx`
  - `backend_nautilus/backtest/cache.py`

---

## 3. Documentation Ownership Model

### Source-of-truth map

| Topic | Owner doc | Secondary docs behavior |
|---|---|---|
| Nautilus backtester CLI usage | `docs/NAUTILUS_BACKTESTER_USAGE.md` | Link/pointer only |
| Nautilus cache modes, paths, strictness, and trust class | `docs/NAUTILUS_BACKTESTER_USAGE.md` | Link/pointer only; may summarize invariant |
| Screening benchmark commands and expected metadata | `docs/NAUTILUS_BACKTESTER_USAGE.md` | Must not duplicate command matrix |
| Nautilus migration status and blockers | `docs/NAUTILUS_COMPLETION_PLAN.md` | Usage guide may link for status |
| Nautilus roadmap/phases | `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` | Completion plan may cross-link |
| Migration history | `docs/MIGRACION_NAUTILUS.md` | Historical/superseded for current operation |
| Legacy `backend/` indicator cache and Generator cache | `docs/INDICATOR_CACHE.md` | Must not describe Nautilus-native cache as legacy cache |
| Agent/project guardrail pointer | `CLAUDE.md` | Pointer only; no duplicated commands |

### Decision rationale

1. **Single detailed playbook prevents drift.** Commands, metadata, and cache mode semantics change more often than roadmap prose. Keeping them in one place lowers stale-doc risk.
2. **Historical migration docs should not be maintained as current truth.** `docs/MIGRACION_NAUTILUS.md` contains valuable history but stale operational statements; marking it historical is safer than partially refreshing it as a parallel guide.
3. **Legacy and Nautilus cache docs must remain physically and semantically distinct.** The directories and trust classes differ:
   - Nautilus-native: `data/nautilus_indicator_cache/btcusdt_precise`
   - Legacy bridge: `data/indicator_cache/btcusdt_precise`

---

## 4. Documentation Information Flow

```text
Operator / future agent
  |
  | needs commands, cache mode, expected metrics
  v
 docs/NAUTILUS_BACKTESTER_USAGE.md  <--- owns detailed playbook
  |        |        |
  |        |        +-- CLI flags: --use-nautilus-cache / --use-indicator-cache
  |        +----------- API: cache_mode none | nautilus_native | legacy
  +-------------------- UI: selector labels map to same cache_mode values

Secondary docs
  |
  +-- docs/NAUTILUS_COMPLETION_PLAN.md          status + blockers, link to usage
  +-- docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md roadmap + two-lane invariant, link to usage
  +-- docs/MIGRACION_NAUTILUS.md                historical notice, link to current docs
  +-- docs/INDICATOR_CACHE.md                   legacy-cache boundary, link to usage
  +-- CLAUDE.md                                 short pointer only
```

No code path is introduced or changed by this flow.

---

## 5. `docs/NAUTILUS_BACKTESTER_USAGE.md` Design

This is the primary edit and should become the detailed operator playbook.

### 5.1 Header / status update

Add or update near the top:

- State that this doc is the **current operator source of truth** for Nautilus backtester commands, cache modes, and screening benchmark playbook.
- State that cache-backed runs are `SCREENING`; fresh replay without cache flags is the validation path.

Suggested compact wording:

```md
**Source of truth:** This guide owns current Nautilus backtester CLI/API/UI usage, cache-mode semantics, and the screening benchmark playbook.
**Cache invariant:** Any cache-backed Nautilus result is `SCREENING`; validate finalists with fresh Nautilus replay and no cache flags.
```

### 5.2 CLI Arguments table update

Extend the current CLI table with the operational flags that exist in `scripts/run_backtest_nautilus.py`:

| Argument | Default | Design note |
|---|---|---|
| `--progress` | Off | Compact progress without debug logging |
| `--execution-mode` | `compat_fixed_slippage` | Choices: `compat_fixed_slippage`, `nautilus_trade_fill`, `nautilus_l2_fill`; L2 remains unsupported |
| `--allow-native-experimental` | Off | Deprecated compatibility flag; native mode uses explicit warnings |
| `--force-native` | Off | Suppresses native-mode warning banner for CI/automation |
| `--parity-report` | Off | Adds native-vs-compat diagnostics where available; must not imply parity approval |
| `--max-ticks` | `0` | Bounds ticks per day for smoke runs; no timing promises |
| `--use-catalog` | Off | Pre-converted catalog mode, if applicable |
| `--use-nautilus-cache` | Off | Nautilus-native cache; `SCREENING` only |
| `--cache-dir` | `data/nautilus_indicator_cache/btcusdt_precise` | Applies to `--use-nautilus-cache` |
| `--use-indicator-cache` | Off | Legacy indicator bridge; deprecated/compatibility screening |
| `--catalog-dir` | `data/nautilus_catalog/btcusdt` | Applies to `--use-catalog` |
| `--planner-mode` | `warn` | Choices: `strict`, `warn`, `compat` |

### 5.3 New/expanded section: `## Cache Modes and Trust Semantics`

Place this after `Result Classification` or replace the current short `Cache sources` subsection with a fuller table.

Required table:

| Operator choice | CLI | API `cache_mode` | UI label | Cache source in output | Default path | Result class | Trust |
|---|---|---|---|---|---|---|---|
| Fresh replay | no cache flags | `none` | `No cache (fresh replay)` | `none` / null | N/A | `VALIDATED` when gates pass | Validation path |
| Nautilus-native cache | `--use-nautilus-cache` | `nautilus_native` | `Nautilus-native cache (SCREENING only)` | `nautilus_native` | `data/nautilus_indicator_cache/btcusdt_precise` | `SCREENING` | Screening only; strict hard-fail on invalid/missing/stale cache |
| Legacy bridge | `--use-indicator-cache` | `legacy` | `Legacy indicator cache (bridge, deprecated)` | `legacy_indicator_bridge` | `data/indicator_cache/btcusdt_precise` | `SCREENING` | Deprecated compatibility screening |

Rules to state directly below the table:

1. `cache_mode='nautilus_native'` requires `execution_mode='compat_fixed_slippage'`.
2. Deprecated API field `use_indicator_cache=true` maps to `cache_mode='legacy'`, not Nautilus-native cache.
3. `use_indicator_cache=true` must not be combined with `cache_mode='nautilus_native'`.
4. Nautilus-native cache should hard-fail on missing/stale/invalid cache; docs must not promise silent fallback.
5. Fresh validation uses no cache flags and should report `cache_source=none` in `metrics.json` or `null` in API response.

### 5.4 Replace `## Benchmark Commands` with `## Screening Benchmark Playbook`

Centralize all detailed benchmark commands here. This section should include commands and expected metadata only; no elapsed-time or speed targets.

Proposed structure:

```md
## Screening Benchmark Playbook

### Playbook rules
- Use the Nautilus venv Python explicitly.
- Cache-backed runs are SCREENING only.
- Do not compare cache modes without checking `result_class`, `cache_source`, and `cache_stats`.
- No speed target is defined yet; collect metadata first.

### 1. Fidelity gates
[command + expected metadata]

### 2. Native cache build dry-run
[command + expected metadata]

### 3. Native cache build for screening
[command + expected metadata]

### 4. Native cache evaluation (`SCREENING`)
[command + expected metadata]

### 5. Legacy bridge evaluation (`SCREENING`, deprecated)
[command + expected metadata]

### 6. Fresh compat replay (`VALIDATED` baseline)
[command + expected metadata]

### 7. Fresh native replay (`VALIDATED` or `EXPERIMENTAL` depending gates)
[command + expected metadata]

### 8. Determinism and parity gates
[quick/cache gate command + long/on-demand gate command]
```

Use the exact commands and expected metadata from the proposal. Required expected metadata highlights:

- Native cache eval:
  - `result_class=SCREENING`
  - `cache_source=nautilus_native`
  - `cache_stats` includes requested/validated dates, cache directory, code hash, actor plan hash, execution mode, `validation_status=valid`, and `result_usage=SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED`
- Legacy bridge eval:
  - `result_class=SCREENING`
  - `cache_source=legacy_indicator_bridge`
- Fresh replay:
  - no cache flags
  - `cache_source=none` in `metrics.json` or null in API response

Remove or reword current timing promises such as `~15-30s` in the benchmark section. If any duration appears outside the playbook, frame it as non-normative prior observation only, not an acceptance target.

### 5.5 Comparison / when-to-use section

Update the existing legacy-vs-Nautilus table and guidance:

- Keep legacy `backend/` cache as useful for current Generator/legacy workflows.
- Add Nautilus-native cache as bounded/manual `SCREENING` workflow.
- Make `Nautilus fresh replay` the validation path for finalists.
- Do not state or imply Nautilus-native cache is integrated into mass Generator sweeps yet.

### 5.6 Troubleshooting cache section update

The current troubleshooting text says stale cache is ignored and fresh replay is forced. That conflicts with strict native cache expectations.

Replace with split behavior:

- **Nautilus-native cache:** strict key (`date + symbol + code_hash + actor_plan_hash + execution_mode`); missing/stale/invalid requested cache must fail clearly for `--use-nautilus-cache`.
- **Fresh replay:** run without cache flags if the operator wants validation or recovery from cache errors.
- **Legacy bridge:** deprecated compatibility screening; do not use its behavior to infer native cache strictness.

### 5.7 API section update

In `Using from the Frontend (Fase 4a)`, add an API request cache subsection with:

```json
{
  "strategy": "05152026_diagnostic_vwap_tap_fidelity",
  "date_from": "2026-03-10",
  "date_to": "2026-03-12",
  "execution_mode": "compat_fixed_slippage",
  "planner_mode": "warn",
  "cache_mode": "nautilus_native",
  "cache_dir": "data/nautilus_indicator_cache/btcusdt_precise"
}
```

Field table:

| Field | Values | Notes |
|---|---|---|
| `cache_mode` | `none`, `nautilus_native`, `legacy` | Explicit source-of-truth selector |
| `cache_dir` | path or omitted | Only applies to `nautilus_native`; ignored otherwise |
| `use_indicator_cache` | boolean | Deprecated; maps to `legacy` |

Response metadata table:

| Field | Meaning |
|---|---|
| `result_class` | `VALIDATED`, `SCREENING`, `EXPERIMENTAL`, `BLOCKED` |
| `cache_source` | `nautilus_native`, `legacy_indicator_bridge`, or null/no-cache |
| `cache_mode` | Resolved API request mode |
| `cache_dir` | Resolved native cache directory, if any |
| `cache_stats` | Native/legacy cache provenance and validation metadata |
| `warnings` | Includes deprecation warnings for compatibility fields |

Update API tests note from `11 smoke tests` to the current count if still true at apply time (`44/44` per exploration/Slice B evidence). If uncertain during apply, state generically: “API cache-mode smoke tests live in `backend_nautilus/tests/test_api_backtest.py`.”

### 5.8 UI flow update

In `Frontend flow`, add one step in advanced settings:

- Select **Cache Mode**:
  - `No cache (fresh replay)` → validation path.
  - `Nautilus-native cache (SCREENING only)` → API `cache_mode=nautilus_native`; optional cache directory field appears.
  - `Legacy indicator cache (bridge, deprecated)` → API `cache_mode=legacy`.

Mention UI guardrail:

- Nautilus-native cache is incompatible with non-`compat_fixed_slippage` execution mode and should display a warning.

---

## 6. `docs/NAUTILUS_COMPLETION_PLAN.md` Design

Update status, not detailed commands.

### 6.1 Status table additions/edits

Add or refine rows:

| Área | Estado | Confianza |
|---|---|---|
| Nautilus-native indicator cache | **DONE for manual SCREENING** — strict key/path, separate from legacy cache; final validation still fresh replay | Media-alta for screening contract |
| API/UI cache mode clarity | **DONE** — explicit `cache_mode=none|nautilus_native|legacy`; deprecated boolean maps to legacy | Alta |
| Mass batch / Generator via Nautilus cache | **PENDING** | Media/pendiente |
| Stable benchmark targets | **PENDING** — playbook records commands/metadata only, no speed target yet | Pendiente |

Keep existing rows for paper/live, planner parity, L2/depth, and native execution blockers.

### 6.2 Performance section update

In `### 5. Performance después de fidelity`, replace generic future phrasing with:

- Strict Nautilus-native cache exists for manual/bounded screening.
- Legacy cache bridge remains deprecated compatibility screening.
- Pending work is mass batch/generator integration and stable performance benchmark targets.
- Finalists always go through fresh Nautilus replay.

### 6.3 Add pointer to playbook

Add a short pointer near the status or performance section:

```md
Para comandos actuales de cache Nautilus-native, `cache_mode` API/UI y benchmark de screening, ver `docs/NAUTILUS_BACKTESTER_USAGE.md`.
```

Do not duplicate commands here.

---

## 7. `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` Design

Update roadmap truth while preserving two-lane architecture.

### 7.1 Status matrix refinement

Replace the single ambiguous `Cache consolidation (Phase 3) | PARTIAL | Two cache paths coexist...` row with more precise rows:

| Component | Status | Notes |
|---|---|---|
| Strict Nautilus-native cache contract | **DONE** | Physically distinct path, strict key, `SCREENING` only |
| API/UI cache-mode clarity | **DONE** | `cache_mode=none|nautilus_native|legacy`; UI selector maps to API |
| Legacy cache bridge | **RETAINED / DEPRECATED** | Compatibility screening only; not native cache validation |
| Nautilus mass batch / Generator integration | **PENDING** | Future screening workflow |
| Stable performance targets | **PENDING** | No speed target in current playbook |

### 7.2 Current blockers table update

Replace “Two cache paths coexist” as a migration blocker with a more accurate statement:

- Legacy bridge is retained for compatibility and can confuse operators if docs are stale.
- Native strict cache is available for screening, but mass batch/generator integration and stable performance targets remain pending.

### 7.3 Phase 3 work-unit table redesign

Change Phase 3 from a code-removal-oriented table to completed vs pending documentation/status:

| Work Unit | Description | Status |
|---|---|---|
| 3.1 | Strict Nautilus-native cache key/path/invalidation contract | DONE |
| 3.2 | Nautilus cache builder for manual/chunked screening | DONE for manual screening |
| 3.3 | Cache-vs-fresh parity gates for strict cache | DONE / on-demand gate |
| 3.4 | API/UI explicit cache mode | DONE |
| 3.5 | Mass batch evaluator over Nautilus snapshots | PENDING |
| 3.6 | Generator integration with Nautilus-native cache | PENDING |
| 3.7 | Stable benchmark targets from reproducible measurements | PENDING |
| 3.8 | Further retire/quarantine deprecated cache compatibility paths | PENDING / follow-up |

Remove the acceptance target `100 strategies × 6 months evaluates in <15 min` from current acceptance language. Replace with:

> Acceptance for future mass screening requires reproducible benchmark reports and fresh replay promotion gates. No speed target is set by the current docs-only playbook.

### 7.4 Pointers table update

Update `Migration Master Doc` row:

- Purpose: “Historical migration context; superseded for current cache/backtester operation.”

Update `Backtester Usage` row:

- Purpose: “Current CLI/API/UI cache-mode contract and screening benchmark playbook.”

---

## 8. `docs/MIGRACION_NAUTILUS.md` Historical/Superseded Treatment

This doc should not be fully refreshed. It should be explicitly marked historical and guarded against stale cache/frontend claims.

### 8.1 Top banner

Add immediately after the title block or before section 1:

```md
> **Documento histórico / superseded (2026-06-06):** Este archivo conserva el contexto de la migración original. No es la fuente actual para operar el backtester Nautilus, cache Nautilus-native, API/UI `cache_mode` ni benchmark de screening.
>
> Fuentes actuales:
> - Uso operativo, cache modes y benchmark: `docs/NAUTILUS_BACKTESTER_USAGE.md`
> - Estado real de migración y blockers: `docs/NAUTILUS_COMPLETION_PLAN.md`
> - Roadmap vivo: `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
>
> Las secciones antiguas pueden mencionar estados como “sin indicator cache” o frontend diferido; tratarlas como historia salvo que coincidan con las fuentes actuales anteriores.
```

### 8.2 Status line adjustment

Change the header `Estado:` line to include historical context, for example:

```md
**Estado histórico al 2026-05-26:** ...
**Estado actual:** Superseded para operación actual; ver fuentes actuales arriba.
```

### 8.3 Stale no-cache statement handling

In `### Limitaciones actuales`, replace or annotate the bullet:

Current stale bullet:

```md
4. **Sin indicator cache** — ... El Nautilus engine no lo tiene aún. Para batch evaluation masiva, usar el viejo.
```

Design replacement:

```md
4. **Histórico — cache Nautilus:** al 2026-05-26 este documento decía que Nautilus no tenía indicator cache. Ese estado fue superseded. Para el contrato actual de Nautilus-native cache (`SCREENING`), legacy bridge y validación fresh replay, ver `docs/NAUTILUS_BACKTESTER_USAGE.md`.
```

Do not add benchmark commands here.

---

## 9. Optional `docs/INDICATOR_CACHE.md` Legacy Banner

If this file is touched, add only a short banner near the top and avoid broader edits.

Suggested text:

```md
> **Scope:** This page documents the legacy `backend/` Indicator Stream Cache used by `scripts/build_cache_incremental.py` and Generator workflows. Nautilus-native cache is separate (`data/nautilus_indicator_cache/btcusdt_precise`), `SCREENING` only, and documented in `docs/NAUTILUS_BACKTESTER_USAGE.md`.
```

Do not remove legacy performance tables or Generator instructions in this docs-only slice unless they are directly wrong for legacy cache.

---

## 10. `CLAUDE.md` Pointer-Only Wording

Add a short pointer near the Nautilus command section or Indicator Stream Cache section. Do not duplicate commands.

Suggested wording:

```md
# Nautilus cache / screening benchmark
Para cache Nautilus-native y benchmark de screening, usar `docs/NAUTILUS_BACKTESTER_USAGE.md` (sección “Screening Benchmark Playbook”). Regla: toda corrida Nautilus con cache es `SCREENING`; finalistas se validan con fresh Nautilus replay sin flags de cache. No duplicar comandos acá.
```

This satisfies the pointer-only rule and avoids creating a second command source of truth.

---

## 11. No-Code / Docs-Only Guardrail

Allowed files for apply:

- `docs/NAUTILUS_BACKTESTER_USAGE.md`
- `docs/NAUTILUS_COMPLETION_PLAN.md`
- `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
- `docs/MIGRACION_NAUTILUS.md`
- `docs/INDICATOR_CACHE.md` (optional banner only)
- `CLAUDE.md` (short pointer only)
- OpenSpec artifacts under `openspec/changes/complete-nautilus-cache-docs-and-screening-benchmark-playbook/`

Forbidden in apply:

- `backend/`
- `backend_nautilus/`
- `frontend/`
- `scripts/`
- `tests/` or `backend/tests/` or `backend_nautilus/tests/`
- Any generated data/cache/results/log files
- Build commands
- Helper scripts
- API/UI/runtime implementation changes

---

## 12. Review Workload Forecast and Duplication Control

Forecast changed lines:

| File | Forecast | Duplication control |
|---|---:|---|
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | 140–230 | Owns all detailed commands |
| `docs/NAUTILUS_COMPLETION_PLAN.md` | 25–55 | Status only; pointer to usage guide |
| `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` | 40–80 | Roadmap/status only; pointer to usage guide |
| `docs/MIGRACION_NAUTILUS.md` | 15–35 | Historical banner + stale bullet treatment |
| `CLAUDE.md` | 3–8 | Pointer only |
| `docs/INDICATOR_CACHE.md` | 0–8 | Optional banner only |

Expected total: **~223–416 changed lines**. To stay within the 400-line review budget:

1. Keep full benchmark commands only in `docs/NAUTILUS_BACKTESTER_USAGE.md`.
2. Use one-line or short-paragraph pointers elsewhere.
3. Prefer replacing stale roadmap rows over adding long new subsections.
4. If the apply diff exceeds 400 changed lines, include a review note explaining why and consider deferring the optional `docs/INDICATOR_CACHE.md` banner.

---

## 13. Verification Plan

No builds and no runtime tests are required for this docs-only change.

### 13.1 File-scope verification

Before returning from apply/verify, inspect changed files and ensure all are docs/OpenSpec only:

```bash
git diff --name-only
```

Expected files must be limited to the allowed docs/OpenSpec list above.

### 13.2 Consistency checks with ripgrep

Use `rg` checks, not build/test commands:

```bash
rg -n "SCREENING|VALIDATED|cache_source|cache_mode|nautilus_native|legacy_indicator_bridge" \
  docs/NAUTILUS_BACKTESTER_USAGE.md \
  docs/NAUTILUS_COMPLETION_PLAN.md \
  docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md \
  docs/MIGRACION_NAUTILUS.md \
  CLAUDE.md
```

Check for stale or conflicting claims:

```bash
rg -n "Sin indicator cache|no indicator cache|silently fall back|forces fresh replay|<15 min|15-30s|speed target" \
  docs/NAUTILUS_BACKTESTER_USAGE.md \
  docs/NAUTILUS_COMPLETION_PLAN.md \
  docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md \
  docs/MIGRACION_NAUTILUS.md
```

Expected:

- `Sin indicator cache` appears only as historical/superseded language, or not at all.
- No Nautilus playbook speed target is introduced.
- Native cache docs do not promise silent fallback.

### 13.3 Manual doc review checklist

- `docs/NAUTILUS_BACKTESTER_USAGE.md` contains all required playbook command categories.
- All cache-backed paths are called `SCREENING`.
- Fresh replay without cache flags is the validation path.
- Native and legacy cache directories are both present and not interchangeable.
- API docs mention `cache_mode=none|nautilus_native|legacy`.
- Deprecated `use_indicator_cache` maps to legacy bridge, not native cache.
- UI labels map to the API cache modes.
- `docs/MIGRACION_NAUTILUS.md` is clearly historical/superseded.
- `CLAUDE.md` has only a pointer, no command duplication.
- `docs/INDICATOR_CACHE.md`, if touched, stays legacy-scoped.

---

## 14. Rollout and Rollback

### Rollout

- Apply as a single docs-only change if forecast remains under review budget.
- No service restart, cache rebuild, data migration, or build is needed.

### Rollback

- Revert the docs commit(s).
- No runtime rollback is required.

---

## 15. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Cache output treated as final edge proof | High | Repeat `SCREENING` vs fresh replay validation in usage guide and pointers |
| Legacy bridge mistaken for Nautilus-native cache | High | Use exact `cache_mode`, `cache_source`, and path names |
| Review diff exceeds budget | Medium | Centralize playbook; defer optional banner if needed |
| Historical migration doc remains misleading | Medium | Top supersession banner + stale cache bullet treatment |
| Roadmap re-plans completed Slice A/B work | Medium | Split completed strict cache/API clarity from pending batch/generator/perf |
| Docs promise speed before measurements stabilize | Medium | Commands + metadata only; no speed target |
