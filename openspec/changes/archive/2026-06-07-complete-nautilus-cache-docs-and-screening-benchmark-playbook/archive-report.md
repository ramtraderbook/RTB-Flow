# Archive Report: Complete Nautilus Cache Docs and Screening Benchmark Playbook

**Change ID:** `complete-nautilus-cache-docs-and-screening-benchmark-playbook`  
**Archived:** 2026-06-07  
**Type:** Documentation-only

## Status

**Archive status:** PASS.

The SDD change completed proposal, spec, design, tasks, apply, verify, and sync. It is ready to be moved to the OpenSpec archive.

## Product Documentation Updated

- `docs/NAUTILUS_BACKTESTER_USAGE.md`
- `docs/NAUTILUS_COMPLETION_PLAN.md`
- `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
- `docs/MIGRACION_NAUTILUS.md`
- `CLAUDE.md`

## Canonical Spec Synced

A new canonical documentation-contract spec was promoted:

```text
openspec/specs/nautilus-cache-docs-playbook/spec.md
```

## Key Outcomes

- `docs/NAUTILUS_BACKTESTER_USAGE.md` is the detailed source of truth for Nautilus cache modes and the screening benchmark playbook.
- Cache-backed Nautilus runs are documented as `SCREENING` only.
- Fresh Nautilus replay without cache flags is documented as the validation path.
- Nautilus-native cache and legacy indicator bridge paths/sources are explicitly distinct.
- API/UI documentation uses `cache_mode=none|nautilus_native|legacy`.
- `docs/MIGRACION_NAUTILUS.md` is marked historical/superseded for current operation.
- `CLAUDE.md` contains only a short pointer and invariant, not duplicated commands.
- Optional `docs/INDICATOR_CACHE.md` banner was deferred because the docs diff reached the review budget.

## Verification

Verification passed for documentation content. No builds, runtime tests, cache builders, backtests, frontend commands, or helper scripts were run because this was a docs-only slice.

## Scope Guard

No runtime files were changed. The slice did not modify backend, `backend_nautilus`, frontend, scripts, tests, data, results, logs, trading math, cache mechanics, order/fill behavior, paper/live execution, or L2/depth behavior.

## Review Budget

The tracked product documentation diff is slightly above the configured 400-line review budget. Chained PRs are not recommended because the change remains one coherent docs-only unit and optional follow-up work was deferred.

## Follow-ups

- Optional small docs follow-up: add a short `docs/INDICATOR_CACHE.md` banner clarifying that it describes the legacy `backend/` Indicator Stream Cache and points Nautilus-native cache readers to `docs/NAUTILUS_BACKTESTER_USAGE.md`.
- Optional spec hygiene follow-up: if desired, promote Slice B API/UI `cache_mode` docs into a dedicated canonical API/UI spec.
