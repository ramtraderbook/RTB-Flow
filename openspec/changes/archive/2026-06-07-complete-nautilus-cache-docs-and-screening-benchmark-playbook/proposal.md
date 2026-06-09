# Proposal: Complete Nautilus Cache Docs and Screening Benchmark Playbook

**Change ID:** `complete-nautilus-cache-docs-and-screening-benchmark-playbook`  
**Type:** Documentation-only  
**Status:** Proposed  
**Date:** 2026-06-06

## Intent

Align the Nautilus documentation with the current cache and benchmark reality after the prior cache consolidation and API/UI cache-mode work.

The goal is to prevent operators and future agents from confusing:

- Nautilus-native cache screening runs with final validation;
- legacy indicator cache bridge runs with Nautilus-native cache runs;
- historical migration notes with current source-of-truth docs.

This proposal adds a concise operator playbook for cache screening benchmarks while preserving the core fidelity rule: **cache output is SCREENING only; fresh Nautilus replay is required before treating any strategy result as validation-grade evidence.**

## Problem statement

The current implementation and OpenSpec cache contract are ahead of several operator-facing docs.

From exploration:

- Slice A made Nautilus-native cache strict, physically distinct, and `SCREENING`-only.
- Slice B exposed explicit API/UI `cache_mode`: `none | nautilus_native | legacy`.
- Fresh Nautilus replay remains the validation path.
- Several docs still use older language around generic indicator cache, no Nautilus cache, boolean cache controls, or incomplete API/UI support.

This creates a false-confidence risk: an operator may run a fast cache-backed screening flow, misread it as validated edge, and move a strategy forward without the required fresh Nautilus replay.

## Current-state truth to document

The docs should consistently reflect these facts:

1. `backend_nautilus/` is canonical for new backtest/paper/live work.
2. Nautilus-native cache lives separately from the legacy cache:
   - Nautilus-native: `data/nautilus_indicator_cache/btcusdt_precise`
   - Legacy indicator cache: `data/indicator_cache/btcusdt_precise`
3. Nautilus-native cache is strict and should hard-fail on missing/stale/invalid cache, not silently fallback.
4. Any cache-backed Nautilus result is `SCREENING`.
5. Final validation requires fresh Nautilus replay with no cache flags.
6. Legacy bridge evaluation is deprecated/compatibility screening and must be named as `legacy_indicator_bridge`, not implied to be native Nautilus cache.
7. API/UI docs should use `cache_mode` semantics instead of generic or boolean cache wording.
8. `docs/MIGRACION_NAUTILUS.md` should be treated as historical/superseded, not a live source of truth.

## Scope

### Primary documentation updates

Update these docs as the main source of truth for this slice:

1. `docs/NAUTILUS_BACKTESTER_USAGE.md`
   - Make this the single detailed operator playbook.
   - Update CLI flag table with current operational flags:
     - `--execution-mode`
     - `--planner-mode`
     - `--max-ticks`
     - `--use-nautilus-cache`
     - `--cache-dir`
     - `--use-indicator-cache`
     - `--force-native`
     - `--parity-report`
   - Add cache-mode semantics across CLI/API/UI.
   - Add benchmark playbook commands and expected metadata.
   - Update API request/response examples for `cache_mode` / `cache_dir`.
   - Update API smoke-test count if currently stale.

2. `docs/NAUTILUS_COMPLETION_PLAN.md`
   - Refresh cache status to show strict Nautilus-native cache contract and API/UI explicit cache mode are done.
   - Keep remaining migration blockers visible: same-path paper/live, planner parity, L2/depth, mass batch/generator integration, stable benchmark targets.

3. `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md`
   - Split completed cache contract/API clarity from pending batch/performance/generator work.
   - Preserve the two-lane invariant:
     - Lane A: cache-backed `SCREENING`.
     - Lane B: fresh replay validation.
   - Point to the benchmark playbook in `docs/NAUTILUS_BACKTESTER_USAGE.md`.

### Secondary documentation decisions

1. `docs/MIGRACION_NAUTILUS.md`
   - Mark as historical/superseded for current Nautilus backtester/cache operation.
   - Point readers to:
     - `docs/NAUTILUS_BACKTESTER_USAGE.md`
     - `docs/NAUTILUS_COMPLETION_PLAN.md`
   - Avoid fully refreshing it as a parallel live source of truth.

2. `docs/INDICATOR_CACHE.md`
   - Optional, if cheap: add a short legacy banner clarifying that the doc describes the legacy `backend/` indicator cache and Generator workflow, while Nautilus-native cache is documented elsewhere.

3. `CLAUDE.md`
   - Add only a short pointer to the Nautilus screening benchmark playbook.
   - Do not duplicate full commands there.

## Explicit non-goals

This change must remain strictly docs-only.

Out of scope:

- Helper scripts or benchmark runner scripts.
- Code changes in `backend/`, `backend_nautilus/`, API routes, frontend, or scripts.
- Test changes.
- Build commands.
- Indicator math changes.
- Strategy evaluation changes.
- Order, fill, slippage, native execution, paper/live, or L2/depth changes.
- Generator integration with Nautilus-native cache.
- Removing legacy bridge support.
- Making cache-backed results `VALIDATED`.
- Adding elapsed-time or speed targets before stable local measurements exist.
- Promoting Slice B API/UI cache-mode spec to canonical OpenSpec if that would expand the docs-only slice; it may be noted as a follow-up.

## Benchmark playbook content

Add the playbook primarily to `docs/NAUTILUS_BACKTESTER_USAGE.md`.

The playbook should include commands and expected output metadata only. It should not promise speed or timing targets until stable local benchmark measurements exist.

Use the Nautilus virtualenv explicitly in commands:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe
```

### 1. Fidelity gates

Document command:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_fidelity_gates.py
```

Expected:

- Exit code `0`.
- `fidelity_gates_summary.json` written.
- `GATE_PASS all`.
- `nautilus_trader_available=true`.

### 2. Native cache build dry-run

Document command:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/build_cache_nautilus.py \
  --from 2026-03-10 --to 2026-03-12 \
  --chunk-days 3 --warmup-days 0 \
  --dry-run
```

Expected:

- Shows cache path `data/nautilus_indicator_cache/btcusdt_precise`.
- Shows validation key fields including `symbol`, `execution_mode`, `code_hash`, and `actor_plan_hash`.
- Creates no cache files.

### 3. Native cache build for screening

Document command:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/build_cache_nautilus.py \
  --from 2026-03-10 --to 2026-03-12 \
  --chunk-days 3 --warmup-days 0
```

Expected:

- Cache artifacts written under `data/nautilus_indicator_cache/btcusdt_precise`.
- Output prints validation key.
- Cache uses `compat_fixed_slippage` and the full canonical actor plan unless docs identify a later supported variant.

### 4. Native cache evaluation (`SCREENING`)

Document command:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-12 \
  --execution-mode compat_fixed_slippage \
  --use-nautilus-cache
```

Expected:

- Exit code `0` only if all requested cache days are present and valid.
- `metrics.json` includes:
  - `result_class=SCREENING`
  - `cache_source=nautilus_native`
  - `cache_stats` with requested/validated dates, cache dir, code hash, actor plan hash, execution mode, `validation_status=valid`, and `result_usage=SCREENING_ONLY_FRESH_NAUTILUS_REPLAY_REQUIRED`.
- Missing/stale/invalid native cache hard-fails rather than silently falling back.

### 5. Legacy bridge evaluation (`SCREENING`, deprecated bridge)

Document command:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-12 \
  --use-indicator-cache
```

Expected:

- Uses `data/indicator_cache/btcusdt_precise`.
- `metrics.json` includes:
  - `result_class=SCREENING`
  - `cache_source=legacy_indicator_bridge`
- Warn that this bridge is deprecated/compatibility screening and is not native cache validation.

### 6. Fresh compat replay (`VALIDATED` baseline)

Document command:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-10 \
  --execution-mode compat_fixed_slippage \
  --max-ticks 10000
```

Expected:

- No cache flags.
- `result_class=VALIDATED`.
- `cache_source=none` or null in API response.
- Compatibility baseline only; not final proof of native paper/live parity.

### 7. Fresh native replay (`VALIDATED` or `EXPERIMENTAL` depending gates)

Document command:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe \
  scripts/run_backtest_nautilus.py \
  --strategy 05152026_diagnostic_vwap_tap_fidelity \
  --from 2026-03-10 --to 2026-03-10 \
  --execution-mode nautilus_trade_fill \
  --force-native \
  --max-ticks 10000 \
  --parity-report
```

Expected:

- No cache flags.
- `cache_source=none`.
- `native_fills_count >= 1` when trades occur.
- `result_class=VALIDATED` if gates passed, otherwise `EXPERIMENTAL` for untested gates; failed gates should block.

### 8. Determinism and parity gates

Document quick/cache gate command:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_cache_contract.py \
  backend_nautilus/tests/test_cache_parity.py::test_cache_roundtrip_preserves_snapshots_with_strict_tolerance \
  backend_nautilus/tests/test_cache_parity.py::test_cache_reader_matches_fresh_snapshot_replay_at_1e10 \
  backend_nautilus/tests/test_determinism_nautilus_fill.py \
  -q --tb=short
```

Document long/on-demand gate separately:

```bash
C:/Users/ramir/Desktop/RTB-Flow-nautilus/.venv-nautilus/Scripts/python.exe -m pytest \
  backend_nautilus/tests/test_backtest_determinism.py -q --tb=short
```

Expected:

- Long determinism gate is not part of the quick benchmark loop.
- If noting prior timing, phrase it as prior observation only, not a stable target.

## Affected areas

- Operator documentation for Nautilus backtesting.
- Roadmap/status documentation for Nautilus migration.
- Agent-facing project guidance in `CLAUDE.md`, pointer only.
- Optional legacy cache documentation banner.

No runtime behavior, API contract, UI implementation, trading math, or tests should be affected.

## Acceptance criteria

- `docs/NAUTILUS_BACKTESTER_USAGE.md` clearly documents current CLI/API/UI cache modes and trust semantics.
- Benchmark playbook includes commands plus expected metadata for:
  - fidelity gates;
  - native cache dry-run/build;
  - native cache eval;
  - legacy bridge eval;
  - fresh compat replay;
  - fresh native replay;
  - determinism/parity gates.
- Every cache-backed Nautilus path is described as `SCREENING`, never final validation.
- Fresh Nautilus replay with no cache flags is documented as the validation path.
- `docs/NAUTILUS_COMPLETION_PLAN.md` and `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` reflect completed strict cache contract and API/UI cache-mode clarity while preserving remaining migration blockers.
- `docs/MIGRACION_NAUTILUS.md` is marked historical/superseded and points to the current Nautilus docs.
- `CLAUDE.md` contains only a short pointer to the detailed playbook, not duplicated commands.
- `docs/INDICATOR_CACHE.md` either remains untouched or gets only a short legacy-vs-Nautilus banner.
- No code, tests, scripts, API, UI, build, or runtime files are changed.
- No elapsed-time/speed targets are introduced.

## Risks and mitigations

| Risk | Impact | Mitigation |
|---|---|---|
| Cache results treated as final edge proof | High — can create real-money false confidence | Repeat `SCREENING` vs fresh replay validation in usage docs and playbook expected outputs. |
| Legacy bridge confused with Nautilus-native cache | High | Use exact names: `nautilus_native`, `legacy_indicator_bridge`, `cache_mode=legacy`, and separate directories. |
| Docs duplicate commands across too many files and drift again | Medium | Keep full playbook only in `docs/NAUTILUS_BACKTESTER_USAGE.md`; use pointers elsewhere. |
| Historical migration doc remains misleading | Medium | Mark `docs/MIGRACION_NAUTILUS.md` as historical/superseded instead of trying to maintain it as current truth. |
| Review size exceeds budget | Medium | Avoid duplicating the playbook; prefer short status/pointer updates in secondary docs. |
| API/UI cache-mode spec canonical sync expands scope | Low/Medium | Treat as follow-up unless it is a tiny docs-only pointer and does not block this slice. |

## Rollback plan

Because this is docs-only, rollback is simple:

1. Revert the documentation commit(s) for this change.
2. Restore prior text in the affected docs.
3. No data migration, cache rebuild, service restart, or trading-system rollback is required.

## Success criteria

This change succeeds when an operator can read the Nautilus docs and correctly answer:

- Which cache mode am I using?
- Is this result `SCREENING` or validation-grade?
- Which directory should the selected cache mode use?
- What metadata should I expect in `metrics.json` / API responses?
- Which fresh replay command should I run before trusting a candidate?
- Which docs are current source of truth and which migration docs are historical?

## Review workload forecast

Expected changed-line budget: **~190–390 lines**.

Likely distribution:

| File | Forecast |
|---|---:|
| `docs/NAUTILUS_BACKTESTER_USAGE.md` | 120–220 lines |
| `docs/NAUTILUS_COMPLETION_PLAN.md` | 20–50 lines |
| `docs/NAUTILUS_NATIVE_EXECUTION_ROADMAP.md` | 30–70 lines |
| `docs/MIGRACION_NAUTILUS.md` | 10–30 lines |
| `CLAUDE.md` | 3–10 lines |
| `docs/INDICATOR_CACHE.md` | 0–15 lines |

Keep the detailed benchmark playbook centralized to stay under the 400 changed-line review budget.

## Likely follow-ups

- Promote or sync Slice B API/UI `cache_mode` behavior into a canonical OpenSpec domain spec if needed.
- Add a benchmark runner script only if operators repeatedly misuse the manual playbook.
- Add stable elapsed-time/speed benchmark targets after collecting reproducible local measurements.
- Integrate Nautilus-native cache into future mass batch / Generator workflows.
- Retire or further quarantine stale migration docs once newer Nautilus docs are fully established.

## Proposal question round

Interactive proposal questions were already answered by the user before this proposal was written. Resulting decisions:

1. `docs/MIGRACION_NAUTILUS.md` should be marked historical/superseded, not maintained as live truth.
2. `CLAUDE.md` should receive only a short pointer, not duplicated commands.
3. Slice B API/UI canonical spec sync may be a follow-up and must not block this docs-only slice.
4. Benchmark playbook should include commands and expected metadata only, with no timing/speed targets yet.
5. Scope is strictly docs-only: no helper scripts, code, tests, API, UI, or script changes.
